"""Control-plane assessment from BMP BGP RIB events, plus CSV export.

BMP advertises a robot's RT-2 route when a leaf's Loc-RIB installs it. The first
correct BMP advertisement after a move is an upper bound on BGP RIB convergence.
vtysh state sampling and kernel FDB are not used for the convergence verdict.
"""
import csv
import json
import math
from pathlib import Path

from experiment import BMP_PROFILES


def percentile(values, fraction=.95):
    values = sorted(v for v in values if v is not None and math.isfinite(v))
    return values[max(0, math.ceil(len(values)*fraction)-1)] if values else None


# Beyond this, late records can be credited to a robot's later move.
BMP_LAG_LIMIT_MS = 1000


class Assessment:
    def __init__(self, meta):
        self.meta = meta
        self.moves = {}
        self.by_host = {}
        self.current = {}
        self.alerts = {}
        self.gaps = 0
        self.dad = set()
        self.ended = False
        self.generator = None
        self.last_time = 0
        self.delivery_lags = []
        self.attached_leaf = {h['host']: h.get('home_leaf') for h in meta.get('hosts', [])}
        self.home_leaf = dict(self.attached_leaf)
        self.route_origin = {}
        self.unexplained_withdrawals = 0
        # Without BMP collection, an absent route is unmeasured rather than missing.
        self.collects_bmp = meta.get('experiment', {}).get('profile', 'full') in BMP_PROFILES
        self.workload_started = False
        self.bmp_pipeline_lags = []
        self.bmp_routes_seen = False
        # Workload window, by elapsed time: per-move cost counts only what moves caused.
        self.workload_start = self.workload_end = None
        self.mirror_routes = dict(advertise=0, withdraw=0)
        self.mirror_messages = set()
        self.bgpd_cpu_seconds = 0.0
        self.cpu_last = {}

    def ingest(self, r):
        self.last_time = max(self.last_time, r['elapsed'])
        kind = r['kind']
        if kind == 'health' and r.get('status') in ('gap', 'error', 'paused'):
            if r.get('source') == 'fdb':
                return
            self.gaps += 1
            for move in self.current.values():
                move['gap'] = True
            self.alerts['coverage'] = dict(level='unknown', message='Collection interrupted; affected timings are unknown.')
        if kind == 'experiment' and r.get('phase') == 'started':
            self.generator = r.get('generator')
            self.workload_started = True
            self.workload_start = r['elapsed']
        if kind == 'experiment' and r.get('phase') == 'ended':
            self.workload_end = r['elapsed']
            # Deferred BMP is decoded after the workload ends; until then routes are not missing, just pending.
            if not self.meta.get('bmp_deferred'):
                self.ended = True
        if kind == 'health' and r.get('status') == 'ended' and self.workload_end is not None:
            # "Run finished" follows the decode; an interrupted run never reached workload end.
            self.ended = True
        if kind == 'update_rx':
            self._mirrored(r)
        if kind == 'resource' and r.get('process') == 'bgpd':
            self._bgpd_cpu(r)
        if kind == 'move':
            self._move(r)
        if kind == 'rt2' and r.get('source') == 'bmp':
            self.bmp_routes_seen = True
            if r.get('delivery_lag_ms') is not None:
                self.delivery_lags.append(r['delivery_lag_ms'])
            if self.workload_started and r.get('pipeline_lag_ms') is not None:
                self.bmp_pipeline_lags.append(r['pipeline_lag_ms'])
            self._track_withdrawal(r)
            self._bmp(r)
        if kind == 'dad_event':
            self._dad(r)

    def _in_workload(self, elapsed):
        return (self.workload_start is not None and elapsed >= self.workload_start
                and (self.workload_end is None or elapsed <= self.workload_end))

    def _mirrored(self, r):
        # Every RT-2 route each router received, uncompressed, on bgpd's clock.
        if not self._in_workload(r['elapsed']):
            return
        self.mirror_routes['advertise' if r.get('operation') == 'advertise' else 'withdraw'] += 1
        self.mirror_messages.add((r.get('observer'), r.get('epoch'), r.get('message')))

    def _bgpd_cpu(self, r):
        # cpu_percent covers the interval since that router's previous sample.
        observer, t = r.get('observer'), r['elapsed']
        last, self.cpu_last[observer] = self.cpu_last.get(observer), t
        if last is not None and r.get('cpu_percent') is not None and self._in_workload(t):
            self.bgpd_cpu_seconds += r['cpu_percent'] / 100 * (t - last)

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
            if phase == 'started' and r.get('new_leaf'):
                self.attached_leaf[r['host']] = r['new_leaf']
            scheduled = r.get('scheduled_monotonic')
            move = dict(move_id=r.get('move_id'), host=r['host'], old_leaf=r.get('old_leaf'),
                        new_leaf=r.get('new_leaf'), started=r['elapsed'], stimulus=None, attached=None,
                        stimulus_sent=None, finished=None, local_bmp=None, local_sequence=None,
                        scheduling_delay_ms=max(0, (r['monotonic']-scheduled)*1000) if scheduled else None,
                        skipped=phase == 'skipped', failed=False, gap=False, superseded=False, bmp={})
            self.moves[key] = move
            if phase == 'started':
                self.current[r['host']] = move
                self.by_host.setdefault(r['host'], []).append(move)
            else:
                self.alerts['generator'] = dict(level='warning', message='The generator missed scheduled moves; requested load was not achieved.')
        move = self.moves.get(key)
        if not move:
            return
        if phase == 'announcement_started':
            move['stimulus'] = r['elapsed']
        if phase == 'stimulus_sent':
            move['stimulus_sent'] = r['elapsed']
        if phase == 'announcement_finished':
            move['finished'] = r['elapsed']
        if phase == 'attached':
            move['attached'] = r['elapsed']
        if phase == 'failed':
            move['failed'] = True

    def _track_withdrawal(self, r):
        # A leaf withdrawing its own route for a robot still attached to it means
        # the robot's IP was lost, for example by neighbor aging, not moved.
        if not r.get('ip') or self.ended:
            return
        key = (r.get('observer'), r.get('rd'), r.get('ethernet_tag'), r.get('mac'), r['ip'])
        if r.get('operation') == 'advertise':
            self.route_origin[key] = r.get('next_hop')
        elif r.get('operation') == 'withdraw':
            origin = self.route_origin.pop(key, None)
            leaf = self._leaf_at(r.get('host'), r['elapsed'])
            vtep = self.meta.get('vteps', {}).get(leaf)
            if vtep and origin == vtep and r.get('observer') == leaf:
                self.unexplained_withdrawals += 1

    def _leaf_at(self, host, elapsed):
        # Deferred BMP is ingested after every move, so the latest attachment
        # is the robot's final leaf. Use the leaf it was attached to when the
        # route changed instead.
        leaf = self.home_leaf.get(host)
        for move in self.by_host.get(host, []):
            if move['started'] <= elapsed:
                leaf = move['new_leaf']
        return leaf

    def _bmp(self, r):
        # A MAC-only route does not show that the moved robot's IP was learned.
        # Leave that outcome unknown instead of crediting it to the deadline.
        if r.get('operation') != 'advertise' or not r.get('ip'):
            return
        elapsed = r['elapsed']
        # Collector receipt may follow the next move's start. Match destination
        # before choosing the latest move, so that update still belongs to the
        # previous move. A future start cannot own an earlier received event.
        candidates = [move for move in self.by_host.get(r.get('host'), [])
                      if move['started'] <= elapsed
                      and self.meta.get('vteps', {}).get(move['new_leaf']) == r.get('next_hop')]

        if not candidates:
            return
        move = max(candidates, key=lambda candidate: candidate['started'])
        expected = self.meta.get('vteps', {}).get(move['new_leaf'])
        if not expected or r.get('next_hop') != expected:
            return
        if r['observer'] == move['new_leaf']:
            if move['local_bmp'] is None:
                move['local_bmp'] = elapsed
                move['local_sequence'] = r.get('mobility_sequence') or 0
            return
        if move['bmp'].get(r['observer']) is None:
            move['bmp'][r['observer']] = elapsed

    def rows(self):
        deadline = self.meta.get('experiment', {}).get('deadline', 2) * 1000
        for move in self.moves.values():
            for observer in self.meta['observers']:
                if observer == move['new_leaf']:
                    continue
                bmp_elapsed = move['bmp'].get(observer)
                bmp_ms = (max(0, (bmp_elapsed - move['attached']) * 1000)
                          if bmp_elapsed is not None and move.get('attached') is not None else None)
                if move['skipped'] or move['failed']:
                    outcome = 'generator_miss'
                elif move['gap']:
                    outcome = 'observation_gap'
                elif bmp_ms is None:
                    outcome = 'not_observed'
                elif bmp_ms <= deadline:
                    outcome = 'within_deadline'
                else:
                    outcome = 'late'
                yield dict(run_id=self.meta['run_id'], move_id=move['move_id'], host=move['host'],
                           observer=observer, old_leaf=move['old_leaf'], new_leaf=move['new_leaf'],
                           stimulus_elapsed=move['stimulus'], bmp_ms=bmp_ms,
                           stimulus_sent_elapsed=move['stimulus_sent'],
                           attach_to_stimulus_ms=((move['stimulus_sent']-move['attached'])*1000
                               if move['stimulus_sent'] is not None and move['attached'] is not None else None),
                           stimulus_to_bmp_ms=((bmp_elapsed-move['stimulus_sent'])*1000
                               if bmp_elapsed is not None and move['stimulus_sent'] is not None
                               and bmp_elapsed >= move['stimulus_sent'] else None),
                           local_to_remote_bmp_ms=((bmp_elapsed-move['local_bmp'])*1000
                               if bmp_elapsed is not None and move['local_bmp'] is not None else None),
                           outcome=outcome, scheduling_delay_ms=move['scheduling_delay_ms'])

    def summary(self):
        counts, upper = {}, []
        for row in self.rows():
            counts[row['outcome']] = counts.get(row['outcome'], 0) + 1
            if row['outcome'] not in ('observation_gap', 'generator_miss') and row['bmp_ms'] is not None:
                upper.append(row['bmp_ms'])
        known = counts.get('within_deadline', 0) + counts.get('late', 0)
        unknown = counts.get('not_observed', 0) + counts.get('observation_gap', 0)
        moved = [m for m in self.moves.values() if m['stimulus'] is not None]
        settings = self.meta.get('experiment', {})
        duration = settings.get('cycles', 0) * settings.get('interval', 0)
        if moved and duration:
            duration = max(duration, max(m['finished'] if m['finished'] is not None else m['stimulus'] for m in moved)-min(m['started'] for m in self.moves.values()))
        alerts = list(self.alerts.values())[-50:]
        if unknown and self.collects_bmp:
            alerts.append(dict(level='unknown', message=f'{unknown} leaf/move outcomes cannot be classified from BMP BGP RIB evidence.'))
        # Absence is only conclusive once the run ended with intact collection.
        unlearned = (sum(m['attached'] is not None and m['local_bmp'] is None
                         and not (m['failed'] or m['skipped'] or m['gap'])
                         for m in self.moves.values())
                     if self.ended and self.collects_bmp else None)
        unsequenced = (sum(m['local_bmp'] is not None and not m['local_sequence']
                           and not (m['failed'] or m['skipped'] or m['gap'])
                           for m in self.moves.values())
                       if self.ended and self.collects_bmp else None)
        lag_p95 = percentile(self.bmp_pipeline_lags) if self.collects_bmp else None
        bmp_reliable = None if lag_p95 is None else lag_p95 <= BMP_LAG_LIMIT_MS
        unexplained = self.unexplained_withdrawals if self.collects_bmp else None
        if bmp_reliable is False:
            # Late records get credited to the wrong move, so these counts would be false alarms.
            unlearned = unsequenced = unexplained = None
            alerts.insert(0, dict(level='unknown', message=f'The BMP collector fell behind (lag P95 {lag_p95/1000:.1f} s), so BMP timings and learning counts from this run are unreliable.'))
        elif self.ended and self.collects_bmp and moved and not self.bmp_routes_seen:
            # Counting zero problems from zero evidence would read as a clean run.
            bmp_reliable = False
            unlearned = unsequenced = unexplained = None
            alerts.insert(0, dict(level='problem', message='This run expected BMP routes but received none, so route results are missing.'))
        if unsequenced:
            alerts.append(dict(level='warning', message=f'{unsequenced} moves carried no EVPN mobility sequence, so they were not processed as MAC moves.'))
        if unlearned:
            alerts.append(dict(level='unknown', message=f'{unlearned} moves have no MAC+IP advertisement from the destination leaf; local IP learning is unconfirmed.'))
        if unexplained:
            alerts.insert(0, dict(level='problem', message=f'{unexplained} MAC+IP routes were withdrawn by the leaf hosting the robot without a move; check neighbor aging before interpreting this run.'))
        completed = sum(m['finished'] is not None for m in moved)
        per_move = lambda total: round(total / completed, 2) if completed and self.ended else None
        mirrored = self.meta.get('bmp_mirror') and self.ended
        delivered = completed if self.generator in ('namespace_sockets_v1', 'prewired_links_v1') else len(moved)
        achieved = delivered/duration if duration else None
        requested = settings.get('active', 0)/settings['interval'] if settings.get('interval') else None
        if self.ended and achieved is not None and requested and achieved < .95 * requested:
            alerts.append(dict(level='warning', message='Generator did not sustain the requested move rate; do not interpret this as a control-plane capacity test.'))
        return dict(run_id=self.meta['run_id'], experiment=settings, ended=self.ended,
                    started_utc=self.meta.get('started_utc'), output=self.meta.get('output'),
                    build=self.meta.get('build'), counts=counts, known=known, unknown=unknown,
                    late_fraction=counts.get('late', 0)/known if known else None,
                    sampled_response_p95_upper_ms=percentile(upper),
                    sampled_response_median_upper_ms=percentile(upper, .5),
                    bmp_delivery_lag_p95_ms=percentile(self.delivery_lags),
                    bmp_delivery_lag_median_ms=percentile(self.delivery_lags, .5),
                    scheduled_moves=len(self.moves), announced_moves=len(moved),
                    generator_misses=sum(m['skipped'] or m['failed'] for m in self.moves.values()),
                    scheduling_p95_ms=percentile([m['scheduling_delay_ms'] for m in self.moves.values()]),
                    actual_moves_per_second=achieved, requested_moves_per_second=requested,
                    completed_moves=completed, generator=self.generator,
                    moves_without_mac_ip=unlearned,
                    moves_without_mobility_sequence=unsequenced,
                    unexplained_withdrawals=unexplained,
                    bmp_pipeline_lag_p95_ms=lag_p95, bmp_reliable=bmp_reliable,
                    dad_entities=len(self.dad), collection_gaps=self.gaps, alerts=alerts,
                    bmp_mirror=bool(self.meta.get('bmp_mirror')),
                    bmp_deferred=bool(self.meta.get('bmp_deferred')),
                    mirror_rt2_advertisements=self.mirror_routes['advertise'] if mirrored else None,
                    mirror_rt2_withdrawals=self.mirror_routes['withdraw'] if mirrored else None,
                    mirror_update_messages=len(self.mirror_messages) if mirrored else None,
                    mirror_ads_per_move=per_move(self.mirror_routes['advertise']) if mirrored else None,
                    mirror_withdrawals_per_move=per_move(self.mirror_routes['withdraw']) if mirrored else None,
                    mirror_messages_per_move=per_move(len(self.mirror_messages)) if mirrored else None,
                    bgpd_cpu_seconds=round(self.bgpd_cpu_seconds, 3) if self.cpu_last else None,
                    bgpd_cpu_ms_per_move=per_move(self.bgpd_cpu_seconds * 1000) if self.cpu_last else None,
                    qualification='unqualified', last_elapsed=self.last_time)


COMMON = ['run_id', 'sequence', 'elapsed', 'utc', 'observer', 'source', 'host', 'mac', 'ip', 'vni']
FIELDS = {
    'moves': COMMON + ['move_id', 'phase', 'old_leaf', 'new_leaf', 'scheduled_monotonic', 'monotonic', 'error', 'reason'],
    'rt2': COMMON + ['operation', 'view', 'rd', 'esi', 'ethernet_tag', 'next_hop', 'mobility_sequence', 'source_timestamp', 'delivery_lag_ms', 'timestamp_precision_seconds', 'pipeline_lag_ms', 'epoch', 'interface', 'direction'],
    'mac_dad': COMMON + ['sample_started_elapsed', 'availability', 'type', 'remoteVtep', 'intf', 'localSequence', 'remoteSequence', 'detectionCount', 'isDuplicate', 'isDuplicateAddrDetection', 'maxMoves', 'detectionTime', 'isDetectionFreeze', 'detectionFreezeTime', 'message'],
    'fdb': COMMON + ['operation', 'baseline', 'interface', 'ifindex', 'master', 'vlan', 'remote_vtep', 'flags', 'state', 'returned'],
    'resources': COMMON + ['process', 'pid', 'cpu_percent', 'rss_bytes', 'query_ms', 'queue_depth', 'host_cpu_percent', 'host_steal_percent'],
    'health': COMMON + ['status', 'detail', 'lost', 'epoch'],
    'update_rx': COMMON + ['peer', 'peer_as', 'peer_id', 'operation', 'rd', 'next_hop', 'mobility_sequence', 'source_timestamp', 'received_elapsed', 'message', 'nlri', 'epoch'],
    'thread_cpu': COMMON + ['process', 'pid', 'threads', 'waits'],
    'queues': COMMON + ['bgp_send_bytes', 'bgp_receive_bytes', 'dplane_depth', 'dplane_max', 'dplane_errors', 'dplane_query_ms', 'dplane_error'],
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
        from control_plane import analyze
        journal = directory / 'observations.jsonl'
        if journal.exists():
            records = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()]
            from log_crosscheck import crosscheck
            diagnostics = analyze(assessment.meta, records)
            diagnostics['log_check'] = crosscheck(directory, assessment.meta, diagnostics['moves'])
            (directory / 'control_plane.json').write_text(json.dumps(diagnostics, indent=2))
        fields = ['run_id', 'move_id', 'host', 'observer', 'old_leaf', 'new_leaf',
                  'stimulus_elapsed', 'bmp_ms', 'outcome', 'scheduling_delay_ms',
                  'stimulus_sent_elapsed', 'attach_to_stimulus_ms',
                  'stimulus_to_bmp_ms', 'local_to_remote_bmp_ms']
        with (directory / 'results.csv').open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            writer.writerows(assessment.rows())
