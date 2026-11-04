"""Read a loopback BMP session inside one router namespace; never enable debug.

Route monitoring is state-compressed and timestamp precision is implementation
dependent. A reconnect starts a fresh epoch and invalidates the previous view.
"""
import argparse
import json
from pathlib import Path
import socket
import struct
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=11019)
    parser.add_argument('--raw', type=Path, required=True)
    args = parser.parse_args()
    def emit(event):
        print(json.dumps(dict(monotonic=time.monotonic(), **event)), flush=True)
    for epoch in range(4):
        try:
            with socket.create_connection(('127.0.0.1', args.port), timeout=5) as sock, args.raw.open('ab') as raw:
                sock.settimeout(None)
                emit(dict(kind='health', source='bmp', status='connected', epoch=epoch))
                while True:
                    header = receive(sock, 6)
                    version, length, kind = struct.unpack('!BIB', header)
                    if version != 3 or not 6 <= length <= 1048576:
                        raise ValueError('Invalid BMP frame')
                    body = receive(sock, length-6)
                    received = time.monotonic()
                    raw.write(header + body)
                    for event in decode_bmp(kind, body):
                        event['received_monotonic'] = received
                        event['epoch'] = epoch
                        emit(event)
                    # MP_UNREACH AFI/SAFI with empty NLRI marks end of initial sync.
                    if kind == 0 and body[42:].endswith(b'\x80\x0f\x03\x00\x19\x46'):
                        emit(dict(kind='health', source='bmp', status='ready', epoch=epoch))
        except (OSError, ValueError) as error:
            emit(dict(kind='health', source='bmp', status='gap', detail=str(error), epoch=epoch))
            time.sleep(1)


if __name__ == '__main__':
    main()
