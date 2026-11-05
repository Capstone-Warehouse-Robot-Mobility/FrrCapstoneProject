"""Incremental, artifact-only data for the control-plane dashboard.

Local-to-remote BMP receipt differences exclude attachment/ARP preparation but
include differences in observer delivery. They are not internal BGP timers.
"""
import json
import threading
from collections import OrderedDict

from experiment_results import Assessment, percentile
from control_plane import analyze
from log_crosscheck import crosscheck


class PerformanceStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.runs = OrderedDict()

    def read(self, directory):
        meta_path = directory / 'run.json'
        journal = directory / 'observations.jsonl'
        meta = json.loads(meta_path.read_text())
        stat = journal.stat()
        identity = (str(directory), stat.st_ino, meta_path.stat().st_mtime_ns)
        key = meta['run_id']
        with self.lock:
            entry = self.runs.get(key)
            if entry is None or entry['identity'] != identity or stat.st_size < entry['offset']:
                entry = dict(identity=identity, offset=0, assessment=Assessment(meta),
                             records=[], phases={}, phase='building', invalid=0, closed=False)
                self.runs[key] = entry
            self.runs.move_to_end(key)
            while len(self.runs) > 4:
                self.runs.popitem(last=False)
            with journal.open('rb') as stream:
                stream.seek(entry['offset'])
                while True:
                    position = stream.tell()
                    line = stream.readline()
                    if not line or not line.endswith(b'\n'):
                        entry['offset'] = position
                        break
                    try:
                        record = json.loads(line)
                        if record.get('kind') == 'move':
                            phases = entry['phases'].setdefault((record['move_id'], record['host']), {})
                            phases[record['phase']] = record['elapsed']
                        if record.get('kind') == 'health' and record.get('status') == 'ended':
                            entry['closed'] = True
                        if record.get('kind') == 'experiment':
                            entry['phase'] = record.get('phase', entry['phase'])
                        entry['assessment'].ingest(record)
                        entry['records'].append(record)
                    except (ValueError, KeyError, TypeError):
                        entry['invalid'] += 1
            view = build_view(meta, entry)
            if entry.get('diagnostic_offset') != entry['offset']:
                entry['diagnostics'] = analyze(meta, entry['records'])
                entry['diagnostic_offset'] = entry['offset']
            diagnostics = entry['diagnostics']
            diagnostics['log_check'] = crosscheck(directory, meta, diagnostics['moves'])
            view['diagnostics'] = diagnostics
            view['stages'] = diagnostics.get('stages', {})
            view['overhead'] = diagnostics.get('overhead', {})
            view['control_plane'] = diagnostics.get('control_plane', {})
            indexed = {(m['move_id'], m['host']): m for m in diagnostics['moves']}
            for move in view['moves']:
                match = indexed.get((move['move_id'], move['host']))
                if not match:
                    continue
                move['remote'] = match.get('remote', move.get('remote', []))
                for field in ('scheduling_delay_ms', 'attachment_ms', 'announcement_ms',
                              'local_export_ms', 'propagation_p95_ms', 'install_p95_ms',
                              'convergence_ms'):
                    move[field] = match.get(field)
            if all(h.get('mac') and h.get('ip') for h in meta['hosts']):
                view['metric'] = diagnostics['metric']
            return view


def build_view(meta, entry):
    assessment = entry['assessment']
    rows = list(assessment.rows())
    by_move = {}
    samples = []
    invalid_timing = 0
    for row in rows:
        value = row['local_to_remote_bmp_ms']
        usable = (row['outcome'] not in ('observation_gap', 'generator_miss')
                  and value is not None and value >= 0)
        if value is not None and value < 0:
            invalid_timing += 1
        if usable:
            samples.append(value)
        by_move.setdefault((row['move_id'], row['host']), []).append(dict(
            observer=row['observer'], delay_ms=value if usable else None,
            outcome=row['outcome']))
    moves = []
    homes = {h['host']: h.get('home_leaf') for h in meta['hosts']}
    for key, move in assessment.moves.items():
        homes[move['host']] = homes.get(move['host']) or move['old_leaf']
        phases = entry['phases'].get(key, {})
        remote = by_move.get(key, [])
        for point in remote:
            point['received'] = move['bmp'].get(point['observer'])
        moves.append(dict(move_id=move['move_id'], host=move['host'], old_leaf=move['old_leaf'],
                          new_leaf=move['new_leaf'], phases=phases, remote=remote,
                          local_received=move['local_bmp'], failed=move['failed'],
                          scheduling_delay_ms=move['scheduling_delay_ms']))
    moves.sort(key=lambda m: m['move_id'])
    observed_times = [t for m in moves for t in m['phases'].values()]
    observed_times += [r['received'] for m in moves for r in m['remote'] if r['received'] is not None]
    start = min((m['phases']['started'] for m in moves if 'started' in m['phases']), default=0)
    return dict(run_id=meta['run_id'], settings=meta.get('experiment', {}),
                started_utc=meta.get('started_utc'), phase='interrupted' if entry.get('closed') and not assessment.ended else entry['phase'],
                ended=assessment.ended or entry.get('closed', False),
                observers=meta['observers'], hosts=[dict(host=h['host'], home_leaf=homes[h['host']])
                                                    for h in meta['hosts'] if h['host'] != 'controller'],
                moves=moves, start=start, end=max(observed_times, default=start),
                elapsed=assessment.last_time, summary=assessment.summary(),
                metric=dict(name='Local-to-remote BMP receipt delay', unit='ms',
                            median_ms=percentile(samples, .5), p95_ms=percentile(samples),
                            maximum_ms=max(samples, default=None), measured=len(samples),
                            expected=len(rows), unavailable=len(rows)-len(samples),
                            negative_timing=invalid_timing), invalid_records=entry['invalid'])
