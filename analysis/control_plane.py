"""Conservative replay of exact MAC+IP Loc-RIB evidence.

Counts are received BMP records, not wire UPDATE counts. Loc-RIB best paths
are per RD; they do not prove the imported per-VNI MAC winner or forwarding.

The output separates three buckets so a slow generator or a slow observer is
not misreported as a slow control plane:

- overhead.generator: scheduling lag and achieved versus requested move rate
- overhead.observer: collector pipeline lag, BMP delivery lag and gaps
- control_plane: BGP propagation, remote kernel FDB install and convergence
"""
from bgp_decode import route_key
from experiment_results import percentile


def _stage(name, values, expected):
    return dict(name=name, unit='ms', median_ms=percentile(values, .5),
                p95_ms=percentile(values), measured=len(values), expected=expected)


def analyze(meta, records):
    hosts = {h['host']: h for h in meta['hosts']}
    by_mac = {h.get('mac'): h for h in meta['hosts'] if h.get('mac')}
    leaves = meta['observers']
    vteps = meta.get('vteps', {})
    started_monotonic = meta.get('started_monotonic')
    moves, current, table = [], {}, {}
    last_sequence = {}
    epoch = {}
    gaps = 0
    lag = []
    delivery_lag = []
    seen_bmp = False
    seen_fdb = False
    for r in sorted(records, key=lambda r: (r['elapsed'], r.get('sequence', 0))):
        t, kind = r['elapsed'], r['kind']
        host = r.get('host')
        if kind == 'fdb' and host is None:
            host = by_mac.get(r.get('mac'), {}).get('host')
        if kind == 'move' and r.get('phase') == 'started':
            if host in current:
                current[host]['closed'] = True
            m = dict(move_id=r['move_id'], host=host, old_leaf=r.get('old_leaf'),
                     new_leaf=r.get('new_leaf'), start=t, attached=None, closed=False,
                     gap=False, failed=False, advertisements=0, withdrawals=0,
                     sequence_regressions=0, path_reversals=0, sequences=set(),
                     receipts={}, candidate={}, old_keys=set(), old_withdrawn=None,
                     convergence_ms=None, state_confirmations={}, bestpath_confirmations={},
                     remote=[], scheduled_elapsed=None, scheduling_delay_ms=None,
                     announcement_started=None, announcement_finished=None, stimulus_sent=None,
                     local_receipt=None, remote_fdb_install={})
            scheduled = r.get('scheduled_monotonic')
            if scheduled is not None and started_monotonic is not None:
                m['scheduled_elapsed'] = scheduled - started_monotonic
                m['scheduling_delay_ms'] = max(0, (t - m['scheduled_elapsed']) * 1000)
            # Require evidence that a previously local MAC+IP route disappeared.
            for (observer, key), value in table.items():
                if observer == m['old_leaf'] and value.get('host') == host and value.get('next_hop') == vteps.get(m['old_leaf']) and value.get('ip') == hosts.get(host, {}).get('ip'):
                    m['old_keys'].add(key)
            moves.append(m)
            current[host] = m
        m = current.get(host)
        if kind == 'move' and m and m['move_id'] == r.get('move_id'):
            phase = r.get('phase')
            if phase == 'attached': m['attached'] = t
            if phase == 'announcement_started': m['announcement_started'] = t
            if phase == 'stimulus_sent': m['stimulus_sent'] = t
            if phase == 'announcement_finished': m['announcement_finished'] = t
            if phase in ('failed', 'skipped'): m['failed'] = True
        if kind == 'fdb':
            seen_fdb = True
            if m and m['attached'] is not None and not r.get('baseline') and r.get('operation') == 'update':
                observer = r.get('observer')
                entry = by_mac.get(r.get('mac'))
                if (observer in leaves and observer != m['new_leaf'] and entry
                        and entry['host'] == m['host'] and r.get('remote_vtep') == vteps.get(m['new_leaf'])
                        and observer not in m['remote_fdb_install']):
                    m['remote_fdb_install'][observer] = t
        if kind == 'state' and m and r.get('source') == 'mac' and m['attached'] is not None:
            state = r.get('state', {})
            observer = r.get('observer')
            began = r.get('sample_started_elapsed', t)
            correct = (state.get('type') == 'local' if observer == m['new_leaf'] else
                       state.get('type') == 'remote' and state.get('remoteVtep') == vteps.get(m['new_leaf']))
            if observer in leaves and began >= m['attached'] and correct and not state.get('isDuplicate'):
                m['state_confirmations'][observer] = t
            else:
                m['state_confirmations'].pop(observer, None)
        if kind == 'state' and m and r.get('source') == 'bestpath' and m['attached'] is not None:
            state = r.get('state', {})
            observer = r.get('observer')
            correct = (state.get('local') is True if observer == m['new_leaf'] else
                       state.get('local') is False and state.get('nexthops') == [vteps.get(m['new_leaf'])])
            if observer in leaves and r.get('sample_started_elapsed', t) >= m['attached'] and correct:
                m['bestpath_confirmations'][observer] = t
            else:
                m['bestpath_confirmations'].pop(observer, None)
        if kind == 'health' and r.get('status') in ('gap', 'error', 'paused') and r.get('source') != 'fdb':
            gaps += 1
            for active in current.values(): active['gap'] = True
        if kind != 'rt2' or r.get('source') != 'bmp' or r.get('observer') not in leaves:
            continue
        seen_bmp = True
        observer = r['observer']
        if observer in epoch and epoch[observer] != r.get('epoch', 0):
            gaps += 1
            for active in current.values(): active['gap'] = True
        epoch[observer] = r.get('epoch', 0)
        if r.get('pipeline_lag_ms') is not None: lag.append(r['pipeline_lag_ms'])
        if r.get('delivery_lag_ms') is not None: delivery_lag.append(r['delivery_lag_ms'])
        key = route_key(r)
        if r.get('operation') == 'withdraw':
            table.pop((observer, key), None)
        else:
            table[observer, key] = r
        if not m or m['closed']:
            continue
        field = 'advertisements' if r.get('operation') == 'advertise' else 'withdrawals'
        m[field] += 1
        h = hosts.get(host, {})
        # Count all RT-2 activity, but time one well-defined MAC+IP route.
        if not h.get('ip') or r.get('ip') != h['ip'] or r.get('mac') != h.get('mac'):
            continue
        if r.get('operation') == 'withdraw':
            if observer == m['old_leaf'] and key in m['old_keys']:
                m['old_keys'].remove(key)
                if not m['old_keys']: m['old_withdrawn'] = t
            if m['candidate'].get(observer, (None,))[0] == key:
                m['candidate'].pop(observer, None)
                m['state_confirmations'].pop(observer, None)
                m['bestpath_confirmations'].pop(observer, None)
        else:
            seq = r.get('mobility_sequence', 0)  # RFC 7432: absent community = 0
            m['sequences'].add(seq)
            skey = (observer, key)
            previous = last_sequence.get(skey)
            if previous is not None and seq < previous: m['sequence_regressions'] += 1
            last_sequence[skey] = seq
            if r.get('next_hop') == vteps.get(m['new_leaf']) and not r.get('filtered'):
                identity = (key, seq, r.get('next_hop'))
                m['receipts'].setdefault(identity, {}).setdefault(observer, t)
                m['candidate'][observer] = identity
                if observer == m['new_leaf'] and m['local_receipt'] is None:
                    m['local_receipt'] = t
            elif observer in m['candidate']:
                m['path_reversals'] += 1
                m['candidate'].pop(observer, None)
                m['state_confirmations'].pop(observer, None)
                m['bestpath_confirmations'].pop(observer, None)
        candidates = m['candidate']
        if (m['convergence_ms'] is None and m['attached'] is not None
                and m['old_withdrawn'] is not None and all(o in candidates for o in leaves)
                and len(set(candidates.values())) == 1 and t >= m['attached']):
            m['convergence_ms'] = (t - m['attached']) * 1000

    samples = []
    install_samples = []
    for m in moves:
        # Require the exact NLRI, mobility sequence and next hop at both ends.
        for observer in leaves:
            if observer == m['new_leaf']:
                continue
            pairs = [(receipts[m['new_leaf']], receipts[observer])
                     for receipts in m['receipts'].values()
                     if m['new_leaf'] in receipts and observer in receipts]
            pair = min(pairs, default=None)
            value = (pair[1] - pair[0]) * 1000 if pair else None
            valid = not m['gap'] and not m['failed'] and value is not None and value >= 0
            point = dict(observer=observer, delay_ms=value if valid else None,
                         received=pair[1] if pair else None,
                         outcome='measured' if valid else 'unknown', install_ms=None)
            fdb_t = m['remote_fdb_install'].get(observer)
            if (not m['gap'] and not m['failed'] and fdb_t is not None
                    and m['attached'] is not None and fdb_t >= m['attached']):
                point['install_ms'] = (fdb_t - m['attached']) * 1000
                install_samples.append(point['install_ms'])
            m['remote'].append(point)
            if valid:
                samples.append(value)
        if m['gap'] or m['failed']:
            m['convergence_ms'] = None
        m['attachment_ms'] = ((m['attached'] - m['start']) * 1000
                              if m['attached'] is not None and m['attached'] >= m['start'] else None)
        m['announcement_ms'] = ((m['announcement_finished'] - m['announcement_started']) * 1000
                                if m['announcement_finished'] is not None and m['announcement_started'] is not None
                                and m['announcement_finished'] >= m['announcement_started'] else None)
        m['local_export_ms'] = ((m['local_receipt'] - m['attached']) * 1000
                                if m['local_receipt'] is not None and m['attached'] is not None
                                and m['local_receipt'] >= m['attached'] else None)
        m['propagation_p95_ms'] = percentile([p['delay_ms'] for p in m['remote'] if p['delay_ms'] is not None])
        m['install_p95_ms'] = percentile([p['install_ms'] for p in m['remote'] if p['install_ms'] is not None])
        verified = (m['convergence_ms'] is not None and
                    all(o in m['state_confirmations'] and o in m['bestpath_confirmations'] for o in leaves))
        m['full_convergence_upper_ms'] = max(m['convergence_ms'], (max(list(m['state_confirmations'].values()) + list(m['bestpath_confirmations'].values())) - m['attached']) * 1000) if verified else None
        m['sequences'] = sorted(m['sequences'])
        for name in ('receipts', 'candidate', 'old_keys', 'remote_fdb_install', 'scheduled_elapsed', 'local_receipt'):
            m.pop(name, None)
    moves.sort(key=lambda m: m['move_id'])
    expected = len(moves) * max(0, len(leaves) - 1)
    convergence = [m['convergence_ms'] for m in moves if m['convergence_ms'] is not None]
    full = [m['full_convergence_upper_ms'] for m in moves if m['full_convergence_upper_ms'] is not None]
    metric_p95 = percentile(samples)
    install_p95 = percentile(install_samples)
    budget = meta.get('experiment', {}).get('route_budget_ms', 250)

    scheduling = [m['scheduling_delay_ms'] for m in moves if m['scheduling_delay_ms'] is not None]
    attachment = [m['attachment_ms'] for m in moves if m['attachment_ms'] is not None]
    announcement = [m['announcement_ms'] for m in moves if m['announcement_ms'] is not None]
    local_export = [m['local_export_ms'] for m in moves if m['local_export_ms'] is not None]

    experiment = meta.get('experiment', {})
    requested = (experiment['active'] / experiment['interval']
                 if experiment.get('active') and experiment.get('interval') else None)
    completed = sum(not m['failed'] for m in moves)
    duration = experiment.get('cycles', 0) * experiment.get('interval', 0) or None
    if moves and duration:
        finishes = [m['announcement_finished'] if m['announcement_finished'] is not None else m['start']
                    for m in moves]
        duration = max(duration, max(finishes) - min(m['start'] for m in moves))
    achieved = completed / duration if completed and duration else (0.0 if moves else None)

    stages = dict(
        scheduling=_stage('Scheduled → move start (generator lag)', scheduling, len(moves)),
        attachment=_stage('Move start → attached (local learning)', attachment, len(moves)),
        announcement=_stage('Announcement (bounded ARP learning window)', announcement, len(moves)),
        local_export=_stage('Attached → local RT-2 (BGP export)', local_export, len(moves)),
        propagation=_stage('Local → remote RT-2 (BGP propagation)', samples, expected),
        install=_stage('Attached → kernel FDB (forwarding state)', install_samples, expected),
        convergence=_stage('Attached → all-leaf matching RIB', convergence, len(moves)),
    )
    stages['propagation']['collected'] = seen_bmp
    stages['install']['collected'] = seen_fdb

    return dict(
        target=dict(ms=budget, exceeded=sum(v > budget for v in samples), measured=len(samples), unknown=expected - len(samples)),
        full_convergence=dict(measured=len(full), expected=len(moves), p95_ms=percentile(full)),
        moves=moves,
        metric=dict(name='Exact MAC+IP local-to-remote BMP receipt delay', unit='ms',
                    median_ms=percentile(samples, .5), p95_ms=metric_p95,
                    maximum_ms=max(samples, default=None), measured=len(samples), expected=expected,
                    unavailable=expected - len(samples)),
        convergence=dict(measured=len(convergence), expected=len(moves), p95_ms=percentile(convergence),
                         basis='Attachment to all-leaf matching Loc-RIB receipts and old-local withdrawal; imported per-VNI best path is not verified'),
        pipeline_p95_ms=percentile(lag), collection_gaps=gaps,
        stages=stages,
        overhead=dict(
            generator=dict(scheduling_p95_ms=percentile(scheduling), started_moves=len(moves),
                           completed_moves=completed,
                           requested_moves_per_second=requested, achieved_moves_per_second=achieved),
            observer=dict(pipeline_p95_ms=percentile(lag), collection_gaps=gaps,
                          bmp_delivery_lag_p95_ms=percentile(delivery_lag)),
        ),
        control_plane=dict(
            propagation_p95_ms=metric_p95,
            install_p95_ms=install_p95,
            convergence_p95_ms=percentile(convergence),
            full_convergence_p95_ms=percentile(full),
        ),
        thresholds=[dict(ms=n, count=sum(v <= n for v in samples), expected=expected)
                    for n in (100, 250, 500, 1000, 2000)],
        log_check=dict(status='unavailable', reason='No correlated bgpd best-path log evidence was saved; millisecond observer noise is unbounded.'),
    )
