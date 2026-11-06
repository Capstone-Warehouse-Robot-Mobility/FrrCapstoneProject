"""Binned run data for the control-plane graphs, built only from saved artifacts.

Every series is aligned to the start of the workload. A value of None means not
measured in that bin. It is never zero, so missing evidence cannot look healthy.
"""
import json
import math
import threading
from collections import OrderedDict
from pathlib import Path

from experiment_results import Assessment, percentile

LOAD_DELIVERED_FRACTION = .95
UNSEQUENCED_LIMIT_FRACTION = .01
THREADS = ('bgpd', 'zebra', 'zebra_dplane')


def _rounded(value, digits=1):
    return None if value is None else round(value, digits)


def _bin_size(duration):
    return max(1, math.ceil(duration / 300))


def _trust(summary):
    requested = summary.get('requested_moves_per_second')
    achieved = summary.get('actual_moves_per_second')
    checks = []

    def check(key, label, passed, detail):
        status = 'unknown' if passed is None else 'pass' if passed else 'fail'
        checks.append(dict(id=key, label=label, status=status, detail=detail))

    delivered = None
    if requested and achieved is not None and summary.get('ended'):
        delivered = achieved >= LOAD_DELIVERED_FRACTION * requested and not summary.get('generator_misses')
    check('load', 'Load delivered', delivered,
          f'{achieved:.1f} of {requested:.1f} moves/s' if requested and achieved is not None else 'Run not finished')
    lag = summary.get('bmp_pipeline_lag_p95_ms')
    no_routes = lag is None and summary.get('bmp_reliable') is False
    check('observer', 'Observer kept up', summary.get('bmp_reliable'),
          f'BMP lag P95 {lag:.0f} ms' if lag is not None
          else 'No BMP routes received' if no_routes else 'BMP not collected in this profile')
    missing = summary.get('moves_without_mobility_sequence')
    moves = summary.get('completed_moves') or 0
    registered = None if missing is None or not moves else missing <= UNSEQUENCED_LIMIT_FRACTION * moves
    if missing is not None:
        detail = f'{moves - missing} of {moves} moves'
    elif no_routes:
        detail = 'No BMP routes received'
    elif summary.get('bmp_reliable') is False:
        detail = 'Unreliable: the BMP collector fell behind'
    else:
        detail = 'Not measured in this profile'
    check('mac_moves', 'Registered as MAC moves', registered, detail)
    gaps = summary.get('collection_gaps')
    check('gaps', 'No data gaps', None if gaps is None else gaps == 0, f'{gaps or 0} gaps')
    return checks


def _in_progress(starts, finishes, count, start, size):
    """Average number of moves started but not yet finished during each bin."""
    events = sorted([(t, 1) for t in starts] + [(t, -1) for t in finishes], key=lambda e: (e[0], -e[1]))
    area = [0.0] * count
    level = position = 0
    now = start
    for i in range(count):
        edge = start + (i + 1) * size
        while position < len(events) and events[position][0] < edge:
            moment = max(events[position][0], now)
            area[i] += level * (moment - now)
            now = moment
            level += events[position][1]
            position += 1
        area[i] += level * (edge - now)
        now = edge
    return [round(value / size, 1) for value in area]


def build(meta, records):
    """Return the time series and trust checks for one run's journal records."""
    assessment = Assessment(meta)
    for record in records:
        assessment.ingest(record)
    summary = assessment.summary()
    records = sorted(records, key=lambda r: (r['elapsed'], r.get('sequence', 0)))
    phases = {r['phase']: r['elapsed'] for r in records if r['kind'] == 'experiment'}
    observers = meta['observers']
    vteps = meta.get('vteps', {})
    profile = meta.get('experiment', {}).get('profile', 'full')
    view = dict(run_id=meta['run_id'], settings=meta.get('experiment', {}), profile=profile,
                ended=summary['ended'], started_utc=meta.get('started_utc'),
                trust=_trust(summary), alerts=[a['message'] for a in summary['alerts']],
                summary=dict(completed_moves=summary['completed_moves'],
                             dad_entities=summary['dad_entities']))
    start = phases.get('started')
    if start is None:
        return dict(view, time=[], workload=None, series={})
    last = max((r['elapsed'] for r in records), default=start)
    end = phases.get('ended', last)
    size = _bin_size(end - start)
    count = max(1, math.ceil((end - start) / size) + 1)
    index = lambda t: min(count - 1, max(0, int((t - start) // size)))

    host_by_mac = {h.get('mac'): h['host'] for h in meta['hosts']}
    moves, current = [], {}
    churn_add, churn_withdraw, moves_started = [0] * count, [0] * count, [0] * count
    dad = [0] * count
    host_cpu = [None] * count
    thread_bins = {name: [None] * count for name in THREADS}
    process_bins = {'bgpd': [None] * count, 'zebra': [None] * count}
    socket_bins, dplane_bins = [None] * count, [None] * count
    seen = dict(bmp=False, fdb=False, threads=False, processes=False, sockets=False, dplane=False)

    for r in records:
        kind, t = r['kind'], r['elapsed']
        host = r.get('host') or host_by_mac.get(r.get('mac'))
        move = current.get(host)
        if kind == 'move':
            if r['phase'] == 'started':
                move = dict(start=t, new=r.get('new_leaf'), arp=None, attached=None, local=None, sequence=None,
                            routes={}, mac_routes={}, fdb={}, failed=False)
                moves.append(move)
                current[host] = move
                moves_started[index(t)] += 1
            elif move is not None:
                if r['phase'] == 'attached':
                    move['attached'] = t
                elif r['phase'] == 'stimulus_sent':
                    move['arp'] = t
                elif r['phase'] in ('failed', 'skipped'):
                    move['failed'] = True
        elif kind == 'rt2' and r.get('source') == 'bmp':
            seen['bmp'] = True
            if t >= start and r.get('observer') in observers:
                (churn_add if r.get('operation') == 'advertise' else churn_withdraw)[index(t)] += 1
            if (move is not None and r.get('operation') == 'advertise' and not r.get('ip')
                    and r.get('next_hop') == vteps.get(move['new']) and r.get('observer') in observers
                    and r.get('observer') != move['new']):
                move['mac_routes'].setdefault(r['observer'], t)
            if (move is not None and r.get('operation') == 'advertise' and r.get('ip')
                    and r.get('next_hop') == vteps.get(move['new'])):
                if r.get('observer') == move['new']:
                    if move['local'] is None:
                        move['local'] = t
                        move['sequence'] = r.get('mobility_sequence') or 0
                elif r.get('observer') in observers:
                    move['routes'].setdefault(r['observer'], t)
        elif kind == 'fdb':
            seen['fdb'] = True
            if (move is not None and r.get('operation') == 'update' and not r.get('baseline')
                    and r.get('remote_vtep') == vteps.get(move['new']) and r.get('observer') != move['new']):
                move['fdb'].setdefault(r.get('observer'), t)
        elif kind == 'dad_event':
            if t >= start:
                dad[index(t)] += 1
        elif t < start:
            continue
        elif kind == 'thread_cpu':
            seen['threads'] = True
            for name, percent in r.get('threads', {}).items():
                if name in thread_bins:
                    bins, i = thread_bins[name], index(t)
                    bins[i] = max(bins[i] or 0, percent)
        elif kind == 'resource':
            i = index(t)
            if r.get('process') in process_bins and r.get('cpu_percent') is not None:
                seen['processes'] = True
                process_bins[r['process']][i] = max(process_bins[r['process']][i] or 0, r['cpu_percent'])
            elif r.get('process') == 'collector' and r.get('host_cpu_percent') is not None:
                host_cpu[i] = max(host_cpu[i] or 0, r['host_cpu_percent'])
        elif kind == 'queues':
            seen['sockets'] = True
            i = index(t)
            socket_bins[i] = max(socket_bins[i] or 0, r.get('bgp_send_bytes', 0) + r.get('bgp_receive_bytes', 0))
            if r.get('dplane_depth') is not None:
                seen['dplane'] = True
                dplane_bins[i] = max(dplane_bins[i] or 0, r['dplane_depth'])

    route_delays = [[] for _ in range(count)]
    fdb_delays = [[] for _ in range(count)]
    disagreement = [[] for _ in range(count)]
    with_sequence, without_sequence = [0] * count, [0] * count
    starts, finished = [], dict(advertised=[], routes=[], fdb=[])
    for move in moves:
        remote = len([o for o in observers if o != move['new']])
        where = index(move['start'])
        starts.append(move['start'])
        if move['local'] is not None:
            finished['advertised'].append(move['local'])
            (with_sequence if move['sequence'] else without_sequence)[where] += 1
        if remote and len(move['routes']) == remote:
            finished['routes'].append(max(move['routes'].values()))
        if remote and len(move['fdb']) == remote:
            finished['fdb'].append(max(move['fdb'].values()))
        if move['arp'] is not None and not move['failed']:
            # The MAC route is what programs the FDB, so both lines track the same event.
            route_delays[where] += [(t - move['arp']) * 1000 for t in move['mac_routes'].values() if t >= move['arp']]
            fdb_delays[where] += [(t - move['arp']) * 1000 for t in move['fdb'].values() if t >= move['arp']]
        if len(move['fdb']) > 1:
            times = move['fdb'].values()
            disagreement[where].append((max(times) - min(times)) * 1000)

    def rate(values):
        return [round(value / size, 1) for value in values]

    def p95(groups):
        return [_rounded(percentile(group)) if group else None for group in groups]

    series = dict(moves_per_second=rate(moves_started), host_cpu=[_rounded(v) for v in host_cpu],
                  in_progress={})
    leaves = max(1, len(observers))
    if seen['bmp']:
        for stage in ('advertised', 'routes'):
            series['in_progress'][stage] = _in_progress(starts, finished[stage], count, start, size)
        series['route_delay'] = p95(route_delays)
        series['churn'] = dict(advertisements=[round(v / size / leaves, 1) for v in churn_add],
                               withdrawals=[round(v / size / leaves, 1) for v in churn_withdraw])
        series['mac_moves'] = dict(with_sequence=rate(with_sequence), without_sequence=rate(without_sequence))
    if seen['fdb']:
        series['in_progress']['fdb'] = _in_progress(starts, finished['fdb'], count, start, size)
        series['fdb_delay'] = p95(fdb_delays)
        series['disagreement'] = p95(disagreement)
    if seen['threads']:
        series['cpu'] = dict(kind='thread', lines=thread_bins)
    elif seen['processes']:
        series['cpu'] = dict(kind='process', lines=process_bins)
    if seen['sockets']:
        series['bgp_queue'] = socket_bins
    if seen['dplane']:
        series['dplane_queue'] = dplane_bins
    series['dad'] = dad
    workload_end = phases.get('recovery', end)
    return dict(view, bin_seconds=size, time=[i * size for i in range(count)],
                workload=[0, workload_end - start], route_budget_ms=meta.get('experiment', {}).get('route_budget_ms', 250),
                series=series)


class TimeseriesStore:
    """Build each run once per journal version, keeping only recent runs."""
    def __init__(self, size=4):
        self.lock = threading.Lock()
        self.size = size
        self.runs = OrderedDict()

    def read(self, directory):
        directory = Path(directory)
        journal = directory / 'observations.jsonl'
        stat = journal.stat()
        version = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        with self.lock:
            cached = self.runs.get(directory)
            if cached and cached[0] == version:
                self.runs.move_to_end(directory)
                return cached[1]
            meta = json.loads((directory / 'run.json').read_text())
            records = []
            with journal.open() as stream:
                for line in stream:
                    if line.endswith('\n'):
                        try:
                            records.append(json.loads(line))
                        except ValueError:
                            continue
            view = build(meta, records)
            self.runs[directory] = version, view
            self.runs.move_to_end(directory)
            while len(self.runs) > self.size:
                self.runs.popitem(last=False)
            return view


_points = {}


def load_curve_point(directory):
    """Summarize one finished run for the load graph, cached by its result files."""
    results, diagnostics = Path(directory) / 'results.json', Path(directory) / 'control_plane.json'
    try:
        version = (results.stat().st_mtime_ns, diagnostics.stat().st_mtime_ns)
    except OSError:
        return None
    cached = _points.get(results)
    if cached and cached[0] == version:
        return cached[1]
    try:
        run = json.loads(results.read_text())
        stages = json.loads(diagnostics.read_text()).get('stages', {})
    except (OSError, ValueError):
        return None
    settings = run.get('experiment') or {}
    achieved, requested = run.get('actual_moves_per_second'), run.get('requested_moves_per_second')
    point = None
    if run.get('ended') and achieved:
        missing = run.get('moves_without_mobility_sequence')
        measures_sequence = settings.get('profile') in ('bmp', 'bmp_fdb', 'full')
        moves = run.get('completed_moves') or 0
        point = dict(run_id=run.get('run_id'), robots=settings.get('robots'), active=settings.get('active'),
                     leaves=settings.get('leaves'), profile=settings.get('profile'),
                     started_utc=run.get('started_utc'), moves_per_second=round(achieved, 1),
                     route_ms=_rounded(run.get('sampled_response_p95_upper_ms')),
                     fdb_ms=_rounded(stages.get('install', {}).get('p95_ms')),
                     valid=bool(requested and achieved >= LOAD_DELIVERED_FRACTION * requested
                                and run.get('bmp_reliable') is not False and not run.get('collection_gaps')
                                and (not measures_sequence
                                     or (missing is not None and missing <= UNSEQUENCED_LIMIT_FRACTION * moves))))
    _points[results] = version, point
    return point
