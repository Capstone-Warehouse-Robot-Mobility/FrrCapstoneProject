#!/usr/bin/env python3
"""One JSON row per run of the scaling sweep, from sustained.sh result files.

Usage: extract.py RESULTS_TXT [RESULTS_TXT ...] > rows.json   (run inside the frr-dev container)
RT-2 counts are what each router received, from its BMP route mirror (inject_count.json), over the
move waves only (not the initial learn or the settle wave), divided by the waves' real duration.
"""
import json
import os
import re
import sys

RUNS = os.environ.get('RUNS', '/tmp/capstone-inject')


def role(router, robot_leaves, final):
    if router.startswith('spine'):
        return 'spine'
    if router in robot_leaves:
        return 'leaf'
    return 'anchor' if final.get('anchors') else 'controller'


def row(line):
    m = re.match(r'### (\S+) planes=(\d+) spines=(\d+) leaves=(\d+) hosts=(\d+) rate=(\d+) .*? ([0-9a-f]{12}) (.*?) min MemAvailable (\d+) kB wall (\d+)s ?(.*)$', line)
    if not m:
        return None
    label, planes, spines, leaves, hosts, rate, run, pytest, mem, wall, status = m.groups()
    parts = re.sub(r'^sm\d*-', '', label).split('-', 2)
    if len(parts) < 3:
        return None
    pattern, scale, design = parts
    r = dict(label=label, pattern=pattern, scale=scale, design=design, planes=int(planes), spines=int(spines),
             robot_leaves=int(leaves), robots=int(hosts), roams_per_s=int(rate), run=run, pytest=pytest.strip(),
             min_mem_mb=int(mem) // 1024, wall_s=int(wall), status=status.strip() or 'ok')
    d = os.path.join(RUNS, run)
    try:
        j = json.load(open(os.path.join(d, 'injected_churn.json')))
        cpath = os.path.join(d, 'inject_count.json')
        counts = json.load(open(cpath)) if os.path.exists(cpath) else []
    except (OSError, ValueError) as e:
        r['error'] = str(e)
        return r
    final = j.get('final_verify') or {}
    robot_leaves = set(j.get('leaves') or [])
    waves = [w for w in j['waves'] if w['wave'] >= 0]
    moving = [w for w in waves if w.get('moves')]
    # Real duration of the move waves: first move wave start to the settle wave's start.
    starts = [w['started'] for w in waves if 'started' in w]
    secs = (starts[-1] - starts[0]) if len(starts) > 1 else len(moving)
    secs = max(secs, len(moving) * 1.0)
    partial = False
    if not moving:
        # A run stopped before it wrote its wave summary (out of memory): take the move waves that started
        # from the journal, each moving rate x period robots.
        js = []
        try:
            with open(os.path.join(d, 'observations.jsonl')) as journal:
                for line in journal:
                    if '"wave_start"' in line:
                        x = json.loads(line)
                        if x.get('wave', -1) >= 0:
                            js.append(x['monotonic'])
        except OSError:
            pass
        js.sort()
        if len(js) < 2:
            r['error'] = 'no move waves ran'
            return r
        moving = [dict(moves=int(rate))] * (len(js) - 1)
        secs, partial = js[-1] - js[0], True
    r['partial'] = partial
    r['move_waves'], r['move_seconds'] = len(moving), round(secs, 1)
    if j.get('ap', {}).get('waves'):
        inter = sum(w['inter_leaf'] for w in j['ap']['waves'])
        r['leaf_moves_per_s'] = round(inter / secs, 1)
    else:
        r['leaf_moves_per_s'] = round(sum(w['moves'] for w in moving) / secs, 1)
    per = {}
    for c in counts:
        if c['wave'] < 0 or c['wave'] >= len(moving):
            continue
        for k, v in c['by_router'].items():
            router = k.rsplit('_', 1)[0]
            per[router] = per.get(router, 0) + v
    routers = {}
    # Every router counts, including those that received no robot routes at all (0, not missing).
    every = set(per) | {f'spine{i}' for i in range(1, int(spines) + 1)} | robot_leaves
    try:
        every |= {p.name.split('.')[0] for p in __import__('pathlib').Path(d).glob('*.bmp.frames')}
    except OSError:
        pass
    for name in every:
        routers.setdefault(role(name, robot_leaves, final), []).append(per.get(name, 0) / secs)
    for kind in ('leaf', 'anchor', 'spine', 'controller'):
        v = routers.get(kind, [])
        r[f'{kind}_count'] = len(v)
        r[f'{kind}_rt2_avg'] = round(sum(v) / len(v), 1) if v else None
        r[f'{kind}_rt2_max'] = round(max(v), 1) if v else None
    r['fabric_rt2_per_s'] = round(sum(per.values()) / secs, 1)
    # Anchor state while robots move (every 5 s): robots that settled 3+ s ago, per anchor.
    samples = j.get('anchor_samples') or []
    if samples:
        last = max(s['wave'] for s in samples)
        r['live_samples'] = len({s['wave'] for s in samples})
        for k in ('right', 'stale', 'split', 'missing', 'settled'):
            r[f'live_{k}_total'] = sum(s[k] for s in samples)
            r[f'live_{k}_last'] = sum(s[k] for s in samples if s['wave'] == last)
        r['live_stale_max'] = max(s['stale'] + s['split'] for s in samples)
    r['final_all_correct'] = final.get('all_correct')
    r['final_remote_wrong'] = final.get('remote_wrong')
    r['final_home_wrong'] = final.get('home_wrong')
    r['final_foreign'] = final.get('foreign_entries')
    r['final_checks'] = final.get('checks')
    r['dad_flagged'] = sum((final.get('dad_macs') or {}).values()) if final.get('dad_macs') else 0
    r['backstop_used'] = j.get('backstop_used')
    r['missed_disconnects'] = j.get('missed_disconnects')
    f = os.path.join(d, 'bmp_flush.json')
    if os.path.exists(f):
        b = json.load(open(f))
        r['flush'] = {k: v for k, v in b.items() if not isinstance(v, (list, dict))}
    # BMP replay (bmp_replay.py): per role, overlaps where two leaves claimed a robot, the ambiguous ones
    # (sequence numbers tie, so the router cannot tell which is right), and stale/missing at the end.
    f = os.path.join(d, 'bmp_replay.json')
    if os.path.exists(f):
        rep = json.load(open(f))
        for kind in ('leaf', 'anchor', 'spine'):
            v = [x for x in rep.values() if x['role'] == kind]
            if not v:
                continue
            r[f'bmp_{kind}'] = dict(
                routers=len(v),
                overlaps=sum(x['dual_episodes'] for x in v),
                tied=sum(x.get('tied_episodes', 0) for x in v),
                tied_robot_s=round(sum(x.get('tied_robot_seconds', 0) for x in v), 2),
                tied_p50_ms=round(1000 * max((x.get('tied_p50_s') or 0) for x in v), 1),
                tied_p95_ms=round(1000 * max((x.get('tied_p95_s') or 0) for x in v), 1),
                tied_max_ms=round(1000 * max((x.get('tied_max_s') or 0) for x in v), 1),
                overlap_p50_ms=round(1000 * max((x.get('dual_p50_s') or 0) for x in v), 1),
                late_adverts=sum(x['late_adverts'] for x in v),
                stale_end=sum(x['stale_end'] for x in v),
                dual_end=sum(x['dual_end'] for x in v),
                missing_end=sum(x.get('missing_end', 0) for x in v))
    churn = j.get('churn') or {}
    rss = churn.get('rss_kb') or {}
    if rss:
        r['rss_total_mb'] = round(sum(sum(x for x in v.values() if x) for v in rss.values() if isinstance(v, dict)) / 1024)
    return r


rows = []
for path in sys.argv[1:]:
    for line in open(path):
        if line.startswith('###'):
            x = row(line.strip())
            if x:
                rows.append(x)
json.dump(rows, sys.stdout, indent=1)
