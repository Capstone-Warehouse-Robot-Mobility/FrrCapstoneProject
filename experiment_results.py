"""Evidence-based assessment of sampled FRR state, plus CSV export.

A first correct sample is an upper bound on response time. A previous incorrect
sample supplies the lower bound. Crossing a deadline between samples is unknown,
not a failure. BMP and FDB are deliberately not substituted for Zebra MAC state.
"""
import csv
import json
import math
from pathlib import Path


def percentile(values, fraction=.95):
    values = sorted(v for v in values if v is not None and math.isfinite(v))
    return values[max(0, math.ceil(len(values)*fraction)-1)] if values else None


class Assessment:
    def __init__(self, meta):
        self.meta = meta
        self.moves = {}
        self.current = {}
        self.alerts = {}
        self.gaps = 0
        self.dad = set()
        self.ended = False
        self.last_time = 0

    def ingest(self, r):
        self.last_time = max(self.last_time, r['elapsed'])
        kind = r['kind']
        if kind == 'health' and r.get('status') in ('gap', 'error', 'paused'):
            self.gaps += 1
            for move in self.current.values():
                move['gap'] = True
            self.alerts['coverage'] = dict(level='unknown', message='Collection interrupted; affected timings are unknown.')
        if kind == 'experiment' and r.get('phase') == 'ended':
            self.ended = True
        if kind == 'move':
            self._move(r)
        if kind == 'state' and r.get('source') in ('mac', 'ip'):
            state = r.get('state', {})
            if state.get('isDuplicate') is True:
                self._dad(r)
            if r.get('source') == 'mac':
                self._state(r)
        if kind == 'dad_event':
            self._dad(r)

    def _dad(self, r):
        key = (r.get('observer'), r.get('mac'), r.get('ip') if r.get('source') == 'ip' else None)
        self.dad.add(key)
        self.alerts['dad/' + str(key)] = dict(level='warning', message=(
            f"DAD flagged {r.get('ip') or r.get('mac')} on {r.get('observer')}. "
            'Check the recorded freeze policy; this alone does not establish overload.'))

    def _move(self, r):
        key = (r.get('move_id'), r['host'])
        phase = r['phase']
        if phase in ('started', 'skipped'):
            if len(self.moves) >= 100000:
                self.alerts['limit'] = dict(level='unknown', message='Analysis move limit reached; use the raw journal.')
                return
            old = self.current.pop(r['host'], None)
            if old:
                old['superseded'] = True
            scheduled = r.get('scheduled_monotonic')
            move = dict(move_id=r.get('move_id'), host=r['host'], old_leaf=r.get('old_leaf'),
                        new_leaf=r.get('new_leaf'), started=r['elapsed'], stimulus=None,
                        scheduling_delay_ms=max(0, (r['monotonic']-scheduled)*1000) if scheduled else None,
                        skipped=phase == 'skipped', failed=False, gap=False, superseded=False, samples={})
            self.moves[key] = move
            if phase == 'started':
                self.current[r['host']] = move
            else:
                self.alerts['generator'] = dict(level='warning', message='The generator missed scheduled moves; requested load was not achieved.')
        move = self.moves.get(key)
        if not move:
            return
        if phase == 'announcement_started':
            move['stimulus'] = r['elapsed']
        if phase == 'failed':
            move['failed'] = True

    def _state(self, r):
        move = self.current.get(r.get('host'))
        if not move or move['stimulus'] is None:
            return
        start = r.get('sample_started_elapsed', r['elapsed'])
        if start < move['stimulus']:
            return
        state = r.get('state', {})
        if state.get('availability') != 'available':
            return
        expected = self.meta.get('vteps', {}).get(move['new_leaf'])
        correct = (state.get('type') == 'local' if r['observer'] == move['new_leaf'] else
                   state.get('type') == 'remote' and state.get('remoteVtep') == expected)
        sample = move['samples'].setdefault(r['observer'], dict(lower_ms=0, upper_ms=None, returned=False))
        if correct and sample['upper_ms'] is None:
            sample['upper_ms'] = max(0, (r['elapsed']-move['stimulus'])*1000)
        elif not correct:
            if sample['upper_ms'] is not None:
                sample['returned'] = True
                self.alerts['return/' + r['host'] + '/' + r['observer']] = dict(
                    level='warning', message=f"{r['observer']} reported a different location after matching {r['host']}, without another scheduled move.")
            else:
                sample['lower_ms'] = max(sample['lower_ms'], (start-move['stimulus'])*1000)

    def rows(self):
        deadline = self.meta.get('experiment', {}).get('deadline', 2) * 1000
        for move in self.moves.values():
            for observer in self.meta['observers']:
                sample = move['samples'].get(observer, {})
                lower, upper = sample.get('lower_ms'), sample.get('upper_ms')
                if move['skipped'] or move['failed']:
                    outcome = 'generator_miss'
                elif move['gap']:
                    outcome = 'observation_gap'
                elif lower is not None and lower > deadline:
                    outcome = 'late'
                elif upper is not None and upper <= deadline:
                    outcome = 'within_deadline'
                elif upper is not None:
                    outcome = 'deadline_between_samples'
                else:
                    outcome = 'superseded_unobserved' if move['superseded'] else 'not_observed'
                yield dict(run_id=self.meta['run_id'], move_id=move['move_id'], host=move['host'],
                           observer=observer, old_leaf=move['old_leaf'], new_leaf=move['new_leaf'],
                           stimulus_elapsed=move['stimulus'], lower_ms=lower, upper_ms=upper,
                           outcome=outcome, scheduling_delay_ms=move['scheduling_delay_ms'],
                           unexpected_return=sample.get('returned', False))

    def summary(self):
        counts, upper = {}, []
        for row in self.rows():
            counts[row['outcome']] = counts.get(row['outcome'], 0) + 1
            if row['outcome'] not in ('observation_gap', 'generator_miss') and row['upper_ms'] is not None:
                upper.append(row['upper_ms'])
        known = counts.get('within_deadline', 0) + counts.get('late', 0)
        unknown = sum(counts.values()) - known - counts.get('generator_miss', 0)
        moved = [m for m in self.moves.values() if m['stimulus'] is not None]
        settings = self.meta.get('experiment', {})
        duration = settings.get('cycles', 0) * settings.get('interval', 0)
        if moved and duration:
            duration = max(duration, max(m['stimulus'] for m in moved)-min(m['started'] for m in self.moves.values()))
        alerts = list(self.alerts.values())[-50:]
        if counts.get('late'):
            alerts.insert(0, dict(level='problem', message=f"{counts['late']} leaf/move observations prove state was late beyond the configured deadline."))
        if unknown:
            alerts.append(dict(level='unknown', message=f'{unknown} leaf/move outcomes cannot be classified at the available sampling resolution.'))
        return dict(run_id=self.meta['run_id'], experiment=settings, ended=self.ended,
                    started_utc=self.meta.get('started_utc'), output=self.meta.get('output'),
                    build=self.meta.get('build'), counts=counts, known=known, unknown=unknown,
                    late_fraction=counts.get('late', 0)/known if known else None,
                    sampled_response_p95_upper_ms=percentile(upper),
                    sampled_response_median_upper_ms=percentile(upper, .5),
                    scheduled_moves=len(self.moves), announced_moves=len(moved),
                    generator_misses=sum(m['skipped'] or m['failed'] for m in self.moves.values()),
                    scheduling_p95_ms=percentile([m['scheduling_delay_ms'] for m in self.moves.values()]),
                    actual_moves_per_second=len(moved)/duration if duration else None,
                    dad_entities=len(self.dad), collection_gaps=self.gaps, alerts=alerts,
                    qualification='unqualified', last_elapsed=self.last_time)


COMMON = ['run_id', 'sequence', 'elapsed', 'utc', 'observer', 'source', 'host', 'mac', 'ip', 'vni']
FIELDS = {
    'moves': COMMON + ['move_id', 'phase', 'old_leaf', 'new_leaf', 'scheduled_monotonic', 'monotonic', 'error', 'reason'],
    'rt2': COMMON + ['operation', 'view', 'rd', 'esi', 'ethernet_tag', 'next_hop', 'mobility_sequence', 'source_timestamp', 'timestamp_precision_seconds', 'epoch', 'interface', 'direction'],
    'mac_dad': COMMON + ['sample_started_elapsed', 'availability', 'type', 'remoteVtep', 'intf', 'localSequence', 'remoteSequence', 'detectionCount', 'isDuplicate', 'isDuplicateAddrDetection', 'maxMoves', 'detectionTime', 'isDetectionFreeze', 'detectionFreezeTime', 'message'],
    'fdb': COMMON + ['operation', 'baseline', 'interface', 'ifindex', 'master', 'vlan', 'remote_vtep', 'flags', 'state', 'returned'],
    'resources': COMMON + ['process', 'pid', 'cpu_percent', 'rss_bytes', 'query_ms', 'queue_depth', 'host_cpu_percent', 'host_steal_percent'],
    'health': COMMON + ['status', 'detail', 'lost', 'epoch'],
}


class CsvOutputs:
    """One writer owns these buffered files; no fsync or per-event file opens."""
    def __init__(self, directory):
        self.files, self.writers = {}, {}
        for name, fields in FIELDS.items():
            stream = (Path(directory) / (name + '.csv')).open('w', newline='')
            self.files[name] = stream
            self.writers[name] = csv.DictWriter(stream, fields, extrasaction='ignore')
            self.writers[name].writeheader()

    def write(self, record):
        kind = record['kind']
        name = {'move': 'moves', 'state': 'mac_dad', 'dad_event': 'mac_dad',
                'resource': 'resources', 'query': 'resources'}.get(kind, kind)
        if name in self.writers:
            row = dict(record)
            if kind == 'state':
                row.update(record.get('state', {}))
            if kind == 'query':
                row['query_ms'] = record['duration_ms']
            self.writers[name].writerow(row)

    def flush(self):
        for stream in self.files.values():
            stream.flush()

    def close(self):
        for stream in self.files.values():
            stream.close()


def save_results(directory, assessment, final=False):
    directory = Path(directory)
    temporary = directory / 'results.json.tmp'
    temporary.write_text(json.dumps(assessment.summary(), indent=2))
    temporary.replace(directory / 'results.json')
    if final:
        fields = ['run_id', 'move_id', 'host', 'observer', 'old_leaf', 'new_leaf',
                  'stimulus_elapsed', 'lower_ms', 'upper_ms', 'outcome', 'scheduling_delay_ms', 'unexpected_return']
        with (directory / 'results.csv').open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            writer.writerows(assessment.rows())
