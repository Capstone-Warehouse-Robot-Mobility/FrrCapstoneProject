"""Filtered BGP capture and offline, bounded TCP reassembly.

Capture runs independently of the live UI. Decoding happens after movement has
stopped. Packet timestamps describe observation at an interface, not FRR's
decision time. Capture loss or ambiguous correspondence invalidates timing.
"""
import csv
import json
from pathlib import Path
import signal
import subprocess

from bgp_decode import decode_update, route_key
from experiment_results import percentile


WINDOW_LOOKBACK_SECONDS = 0.25


class TcpBgpStream:
    def __init__(self):
        self.next_seq = None
        self.pending = {}
        self.buffer = bytearray()
        self.gaps = 0

    def feed(self, seq, payload, syn=False):
        if syn:
            self.next_seq = (seq + 1) & 0xffffffff
            self.pending.clear()
            self.buffer.clear()
        if not payload:
            return []
        if self.next_seq is None:
            self.next_seq = seq
        delta = (seq - self.next_seq + 2**31) % 2**32 - 2**31
        if delta < 0:
            payload = payload[-delta:]
            seq = self.next_seq
        if not payload:
            return []  # TCP retransmission, not another BGP event.
        self.pending[seq] = payload
        if sum(map(len, self.pending.values())) + len(self.buffer) > 1048576:
            self.gaps += 1
            self.pending.clear()
            self.buffer.clear()
            self.next_seq = None
            return []
        while self.next_seq in self.pending:
            block = self.pending.pop(self.next_seq)
            self.buffer.extend(block)
            self.next_seq = (self.next_seq + len(block)) & 0xffffffff
        messages = []
        while len(self.buffer) >= 19:
            if self.buffer[:16] != b'\xff'*16:
                # Capture may begin mid-session. Never parse an arbitrary payload as BGP.
                pos = self.buffer.find(b'\xff'*16, 1)
                if pos == -1:
                    del self.buffer[:-15]
                    self.gaps += 1
                    break
                del self.buffer[:pos]
                self.gaps += 1
                continue
            size = int.from_bytes(self.buffer[16:18], 'big')
            if size < 19:
                raise ValueError('Invalid BGP stream length')
            if len(self.buffer) < size:
                break
            messages.append(bytes(self.buffer[:size]))
            del self.buffer[:size]
        return messages


class Capture:
    def __init__(self, tgen, directory, observers, peers):
        self.tgen, self.path, self.observers, self.peers = tgen, Path(directory), observers, peers
        self.processes = []
        self.points = {}

    def start(self):
        for observer in self.observers:
            node = self.tgen.net[observer]
            proc = node.popen(['ip', '-j', 'address', 'show'], stdout=subprocess.PIPE, text=True)
            addresses = json.loads(proc.communicate(timeout=5)[0])
            interfaces = list(self.peers[observer])
            local = [a['local'] for i in addresses if i['ifname'] in interfaces for a in i.get('addr_info', [])]
            self.points[observer] = dict(interfaces=interfaces, addresses=local)
            command = ['dumpcap', '-q', '-s', '0', '-B', '8', '-a', 'filesize:262144']
            for interface in interfaces:
                command += ['-i', interface, '-f', 'tcp port 179']
            command += ['-w', str(self.path / (observer + '.pcapng'))]
            log = (self.path / (observer + '.capture.log')).open('w')
            process = node.popen(command, stdout=subprocess.DEVNULL, stderr=log)
            self.processes.append((observer, process, log))
        (self.path / 'capture_points.json').write_text(json.dumps(self.points, indent=2))

    def stop(self):
        errors = []
        for observer, process, log in self.processes:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
            else:
                errors.append(observer + ': capture stopped before collection ended')
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                errors.append(observer + ': capture required forced shutdown')
            log.close()
            text = (self.path / (observer + '.capture.log')).read_text()
            # dumpcap writes final received/dropped counts on normal SIGINT.
            import re
            dropped = re.findall(r'(?:Dropped|dropped)\s*:?\s*(\d+)', text)
            if any(int(n) for n in dropped):
                errors.append(observer + ': capture reports dropped observations')
            if process.returncode not in (0, 130, -signal.SIGINT):
                errors.append(observer + ': capture exit ' + str(process.returncode))
        return errors


def decode_capture(path, observer, point):
    fields = ['frame.time_epoch', 'frame.interface_name', 'frame.interface_id', 'ip.src',
              'ipv6.src', 'ip.dst', 'ipv6.dst', 'tcp.srcport', 'tcp.dstport',
              'tcp.seq_raw', 'tcp.flags.syn', 'tcp.payload']
    command = ['tshark', '-n', '-r', str(path), '-Y', 'tcp', '-T', 'fields']
    for field in fields:
        command += ['-e', field]
    streams, records = {}, []
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        for line in process.stdout:
            row = dict(zip(fields, line.rstrip('\n').split('\t')))
            if not row.get('tcp.seq_raw'):
                continue
            src = row['ip.src'] or row['ipv6.src']
            dst = row['ip.dst'] or row['ipv6.dst']
            interface = row['frame.interface_name'] or point['interfaces'][int(row['frame.interface_id'])]
            key = (interface, src, dst, row['tcp.srcport'], row['tcp.dstport'])
            stream = streams.setdefault(key, TcpBgpStream())
            payload = bytes.fromhex(row.get('tcp.payload', '').replace(':', ''))
            for message in stream.feed(int(row['tcp.seq_raw']), payload, row['tcp.flags.syn'] == '1'):
                for route in decode_update(message):
                    records.append(dict(kind='rt2', source='capture', observer=observer,
                        interface=interface, direction='tx' if src in point['addresses'] else 'rx',
                        source_timestamp=float(row['frame.time_epoch']), **route))
        error = process.stderr.read()
        if process.wait():
            raise RuntimeError('tshark: ' + error)
    gaps = sum(s.gaps + bool(s.pending) + bool(s.buffer) for s in streams.values())
    return records, gaps


def analyze_captures(directory, meta, errors=()):
    """Join unambiguous RT-2 MAC+IP ads across leaf interfaces for each move.

    Multiple matching source ads on one path are ambiguous, not arbitrarily
    matched. Withdrawals remain in the exported evidence for inspection.
    """
    directory = Path(directory)
    points = json.loads((directory / 'capture_points.json').read_text())
    records, problems = [], list(errors)
    for observer, point in points.items():
        try:
            events, gaps = decode_capture(directory / (observer + '.pcapng'), observer, point)
            records.extend(events)
            if gaps:
                problems.append(f'{observer}: {gaps} incomplete or unsynchronized TCP streams')
        except (OSError, ValueError, RuntimeError) as error:
            problems.append(observer + ': ' + str(error))
    records.sort(key=lambda r: r['source_timestamp'])
    with (directory / 'packet_rt2.jsonl').open('w') as stream:
        for r in records:
            stream.write(json.dumps(dict(run_id=meta['run_id'], **r)) + '\n')
    with (directory / 'packet_rt2.csv').open('w', newline='') as stream:
        fields = ['observer', 'interface', 'direction', 'source_timestamp', 'operation', 'mac', 'ip', 'vni', 'rd', 'esi', 'ethernet_tag', 'next_hop', 'mobility_sequence']
        writer = csv.DictWriter(stream, fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(records)
    moves = []
    attached_by_id = {}
    with (directory / 'observations.jsonl').open() as stream:
        for line in stream:
            r = json.loads(line)
            if r['kind'] != 'move':
                continue
            if r.get('phase') == 'attached':
                attached_by_id[r['move_id']] = r['elapsed']
            elif r.get('phase') == 'announcement_started':
                moves.append(r)
    for move in moves:
        move['attached'] = attached_by_id.get(move['move_id'], move['elapsed'])
    results = []
    for index, move in enumerate(moves):
        begin = meta['started_utc'] + move['attached'] - WINDOW_LOOKBACK_SECONDS
        later = [m for m in moves[index+1:] if m['host'] == move['host']]
        end = meta['started_utc'] + later[0]['attached'] if later else float('inf')
        ads = [r for r in records if begin <= r['source_timestamp'] < end and
               r['operation'] == 'advertise' and r.get('mac') == move['mac'] and r.get('ip') == move['ip']]
        for observer in meta['observers']:
            if observer == move['new_leaf']:
                continue
            for interface in points.get(observer, {}).get('interfaces', []):
                sent = [r for r in ads if r['observer'] == move['new_leaf'] and r['direction'] == 'tx' and r['interface'] == interface]
                received = [r for r in ads if r['observer'] == observer and r['direction'] == 'rx' and r['interface'] == interface]
                candidates = [(tx, rx) for tx in sent for rx in received if route_key(tx) == route_key(rx)
                              and tx.get('mobility_sequence') == rx.get('mobility_sequence')
                              and rx['source_timestamp'] >= tx['source_timestamp']]
                status = 'observation_gap' if problems else 'matched' if len(candidates) == 1 else 'ambiguous' if candidates else 'not_observed'
                delay = (candidates[0][1]['source_timestamp']-candidates[0][0]['source_timestamp'])*1000 if status == 'matched' else None
                results.append(dict(run_id=meta['run_id'], move_id=move['move_id'], host=move['host'],
                                    source_leaf=move['new_leaf'], observer=observer, path=interface,
                                    status=status, propagation_ms=delay))
    with (directory / 'propagation.csv').open('w', newline='') as stream:
        fields = ['run_id', 'move_id', 'host', 'source_leaf', 'observer', 'path', 'status', 'propagation_ms']
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows(results)
    return dict(status='incomplete' if problems else 'decoded', errors=problems,
                rt2_observations=len(records), matched=len([r for r in results if r['status'] == 'matched']),
                unmeasured=len([r for r in results if r['status'] != 'matched']),
                propagation_p95_ms=percentile([r['propagation_ms'] for r in results]),
                timing='Software packet timestamps on one lab host; reception is not route installation.')
