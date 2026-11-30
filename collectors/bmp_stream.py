"""Read a loopback BMP session inside one router namespace; never enable debug.

Route monitoring is state-compressed and timestamp precision is implementation
dependent. A reconnect starts a fresh epoch and invalidates the previous view.
"""
import argparse
import json
from pathlib import Path
import queue
import socket
import struct
import threading
import time

from bgp_decode import decode_update


def receive(sock, size):
    result = bytearray()
    while len(result) < size:
        block = sock.recv(size-len(result))
        if not block:
            raise ConnectionError('BMP session closed')
        result.extend(block)
    return bytes(result)


def decode_bmp(kind, body):
    if kind in (0, 1, 2, 3) and len(body) < 42:
        raise ValueError('Truncated BMP peer header')
    if kind == 0:
        peer_type, flags, _, _, _, _, sec, usec = struct.unpack('!BB8s16sI4sII', body[:42])
        if peer_type != 3:
            raise ValueError('Collector expects Loc-RIB monitoring only')
        timestamp = sec + usec / 1e6 if sec else None
        return [dict(kind='rt2', source='bmp', view='loc-rib', source_timestamp=timestamp,
                     timestamp_precision_seconds=1, filtered=bool(flags & 128), **r)
                for r in decode_update(body[42:])]
    if kind == 2:
        # Peer Down is a normal BGP neighbor transition, not a collector loss.
        return [dict(kind='health', source='bmp', status='peer_down', detail='BMP peer down (route view resyncs on peer up)')]
    if kind == 3:
        return [dict(kind='health', source='bmp', status='syncing', detail='BMP initial state synchronization')]
    if kind == 5:
        raise ConnectionError('BMP termination')
    return []


MIRROR_TLV_BGP_MESSAGE, MIRROR_TLV_INFO, MIRROR_INFO_LOST = 0, 1, 1


def decode_mirror(body):
    """Decode one Route Mirroring message (RFC 7854 4.7) into RT-2 receipts.

    Mirroring copies every BGP message a router receives, uncompressed. FRR
    stamps each copy with gettimeofday() when bgpd starts processing it, so
    source_timestamp has microsecond precision, unlike Loc-RIB monitoring.
    """
    if len(body) < 42:
        raise ValueError('Truncated BMP peer header')
    _, _, _, _, peer_as, peer_id, sec, usec = struct.unpack('!BB8s16sI4sII', body[:42])
    peer = dict(peer_as=peer_as, peer_id=socket.inet_ntoa(peer_id),
                source_timestamp=sec + usec / 1e6 if sec else None)
    events, offset = [], 42
    while offset + 4 <= len(body):
        tlv, length = struct.unpack_from('!HH', body, offset)
        value = body[offset + 4:offset + 4 + length]
        offset += 4 + length
        if len(value) < length:
            raise ValueError('Truncated mirroring TLV')
        if tlv == MIRROR_TLV_INFO and value[:2] == struct.pack('!H', MIRROR_INFO_LOST):
            events.append(dict(kind='health', source='bmp_mirror', status='gap',
                               detail='BMP mirror messages lost (buffer limit reached)'))
        elif tlv == MIRROR_TLV_BGP_MESSAGE:
            routes = decode_update(value)
            events += [dict(kind='update_rx', source='bmp_mirror', nlri=len(routes), **peer, **route)
                       for route in routes]
    return events


def is_end_of_rib(kind, body):
    # MP_UNREACH AFI/SAFI with empty NLRI marks end of initial sync.
    return kind == 0 and body[42:].endswith(b'\x80\x0f\x03\x00\x19\x46')


def capture_session(sock, raw, frames, epoch, emit):
    """Store each frame with its receipt time until the session ends.

    FRR stamps Route Monitoring with the route's uptime in whole seconds, so
    the receipt time written to the sidecar is the only millisecond timing.
    Decoding is deferred so this loop stays cheap under churn.
    """
    counts = dict(updates=0, locrib=0)
    state = dict(last_emit=time.monotonic(), last_change=None)

    def flush_counts(now):
        # Cheap live counters for the dashboard and the settle check, about once a second.
        if counts['updates'] or counts['locrib']:
            emit(dict(kind='bmp_rate', source='bmp', seconds=now - state['last_emit'],
                      last_change=state['last_change'], **counts))
            counts.update(updates=0, locrib=0)
        state['last_emit'] = now

    try:
        while True:
            header = receive(sock, 6)
            version, length, kind = struct.unpack('!BIB', header)
            if version != 3 or not 6 <= length <= 1048576:
                raise ValueError('Invalid BMP frame')
            body = receive(sock, length - 6)
            received = time.monotonic()
            raw.write(header + body)
            raw.flush()
            # Text sidecar: one line per frame, written after the frame it describes.
            frames.write(json.dumps(dict(t=received, epoch=epoch)) + '\n')
            frames.flush()
            if kind == 0:
                # Loc-RIB monitoring only fires when a route changes, never for keepalives.
                counts['locrib'] += 1
                state['last_change'] = received
            elif kind == 6 and body[42:44] == b'\x00\x00' and len(body) > 64 and body[64] == 2:
                # Mirrored BGP message whose type byte (after the 16-byte marker and length) is UPDATE.
                counts['updates'] += 1
            if received - state['last_emit'] >= 1:
                flush_counts(received)
            _after_frame(kind, body, epoch, emit)
    finally:
        flush_counts(time.monotonic())


def _after_frame(kind, body, epoch, emit):
    if kind == 5:
        raise ConnectionError('BMP termination')
    if kind == 2:
        emit(dict(kind='health', source='bmp', status='peer_down',
                  detail='BMP peer down (route view resyncs on peer up)'))
    elif kind == 3:
        emit(dict(kind='health', source='bmp', status='syncing',
                  detail='BMP initial state synchronization'))
    if is_end_of_rib(kind, body):
        emit(dict(kind='health', source='bmp', status='ready', epoch=epoch))


def _capture_only(args):
    """Write raw frames plus a per-frame sidecar, without decoding routes."""
    frames_path = args.raw.with_name(args.raw.name + '.frames')

    def emit(event):
        print(json.dumps(dict(monotonic=time.monotonic(), **event)), flush=True)

    for epoch in range(4):
        try:
            with socket.create_connection(('127.0.0.1', args.port), timeout=5) as sock:
                sock.settimeout(None)
                emit(dict(kind='health', source='bmp', status='connected', epoch=epoch))
                with args.raw.open('ab') as raw, frames_path.open('a') as frames:
                    capture_session(sock, raw, frames, epoch, emit)
        except Exception as error:
            # Any fault must surface as a gap, never as a silently dead capture.
            emit(dict(kind='health', source='bmp', status='gap',
                      detail=f'{type(error).__name__}: {error}', epoch=epoch))
            time.sleep(1)


def iter_captured_frames(raw, frames):
    """Yield (kind, header, body, received, epoch) from a raw capture and sidecar."""
    for line in frames:
        line = line.strip()
        if not line:
            continue
        try:
            meta = json.loads(line)
        except ValueError:
            continue
        header = raw.read(6)
        if len(header) < 6:
            break
        version, length, kind = struct.unpack('!BIB', header)
        body = raw.read(length - 6)
        if len(body) < length - 6:
            break
        yield kind, header, body, meta.get('t'), meta.get('epoch', 0)


def decode_captured(raw_path, frames_path):
    """Replay a raw BMP capture into Loc-RIB RT-2 and mirrored-UPDATE events.

    Each event keeps its capture receipt time; mirror events also carry the
    index of the BMP message, so routes packed in one UPDATE count once.
    """
    events = []
    ready_epochs = set()
    with raw_path.open('rb') as raw, frames_path.open() as frames:
        for message, (kind, _, body, received, epoch) in enumerate(iter_captured_frames(raw, frames)):
            if is_end_of_rib(kind, body):
                ready_epochs.add(epoch)
            if received is None:
                continue
            if kind == 6:
                try:
                    mirrored = decode_mirror(body)
                except (ValueError, struct.error, IndexError):
                    continue
                for event in mirrored:
                    event.update(received_monotonic=received, epoch=epoch, message=message)
                events += mirrored
                continue
            if kind != 0:
                continue
            try:
                decoded = decode_bmp(kind, body)
            except (ValueError, struct.error):
                continue
            for event in decoded:
                if event.get('kind') != 'rt2':
                    continue
                event['received_monotonic'] = received
                event['epoch'] = epoch
                # Initial-sync routes carry old uptimes; only later ones show delivery.
                event['after_ready'] = epoch in ready_epochs
                events.append(event)
    return events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=11019)
    parser.add_argument('--raw', type=Path, required=True)
    parser.add_argument('--capture-only', action='store_true')
    args = parser.parse_args()
    if args.capture_only:
        _capture_only(args)
        return

    pending = queue.Queue(maxsize=8192)
    writer_failed = threading.Event()

    def emit(event):
        print(json.dumps(dict(monotonic=time.monotonic(), **event)), flush=True)

    def writer():
        try:
            with args.raw.open('ab') as raw:
                while True:
                    item = pending.get()
                    if item is None:
                        break
                    tag, *rest = item
                    if tag == 'event':
                        emit(rest[0])
                    else:
                        _, header, body, events, received, epoch = item
                        raw.write(header + body)
                        for event in events:
                            event['received_monotonic'] = received
                            event['epoch'] = epoch
                            emit(event)
        except Exception:
            writer_failed.set()

    threading.Thread(target=writer, daemon=True).start()

    def post(event):
        if writer_failed.is_set():
            raise ConnectionError('BMP writer failed')
        pending.put(('event', event))

    def post_frame(header, body, events, received, epoch):
        if writer_failed.is_set():
            raise ConnectionError('BMP writer failed')
        pending.put(('frame', header, body, events, received, epoch))

    for epoch in range(4):
        try:
            with socket.create_connection(('127.0.0.1', args.port), timeout=5) as sock:
                sock.settimeout(None)
                post(dict(kind='health', source='bmp', status='connected', epoch=epoch))
                while True:
                    header = receive(sock, 6)
                    version, length, kind = struct.unpack('!BIB', header)
                    if version != 3 or not 6 <= length <= 1048576:
                        raise ValueError('Invalid BMP frame')
                    body = receive(sock, length-6)
                    received = time.monotonic()
                    post_frame(header, body, decode_bmp(kind, body), received, epoch)
                    if is_end_of_rib(kind, body):
                        post(dict(kind='health', source='bmp', status='ready', epoch=epoch))
        except (OSError, ValueError) as error:
            if writer_failed.is_set():
                break
            post(dict(kind='health', source='bmp', status='gap', detail=str(error), epoch=epoch))
            time.sleep(1)
    try:
        pending.put_nowait(None)
    except queue.Full:
        pass


if __name__ == '__main__':
    main()
