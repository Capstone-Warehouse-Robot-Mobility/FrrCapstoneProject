#!/usr/bin/env python3
"""Build the artifact's data files from the sweep (rows.json from extract.py, helper-cost.json).

Writes, next to this script:
  runs.json        one row per run: measured RT-2/s per router role, normalised to 6 moves/min, state
  projection.json  {rows, meta}: RT-2/s per router at 1k..50k robots for the best designs and plain EVPN
  groups50k.json   {rows, meta}: RT-2/s per anchor at 50,000 robots for 1..50 anchor groups
  helper.json      {rows, meta}: flush helper cost per size (CPU, memory, delay)

Leaf-hop test only (every move changes leaf). Model (6 moves per robot per minute, R robots, ratios fixed as in the sweep):
  roams/s M = R/10; leaf moves/s = M (leaf hop) or f(R) x M (floor walk); spines S = R/1000;
  robot leaves L = R/250; groups G = R/1000 (sweep ratio); planes P = S.
  Each design's RT-2 per leaf move comes from the measured runs (median of the normalised ratio), so the
  projection is the measured cost per move times the move rate. f(R) is the harness's own access-point
  model (ap_grid.APGrid.crossing_fraction) at each floor size.
"""
import json
import statistics as st
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIMIT = 25000
F = {1000: 0.1323, 2000: 0.1602, 4000: 0.186, 8000: 0.1989, 16000: 0.21, 50000: 0.2192}  # crossing model
NAMES = {
    'plain': 'Plain EVPN (today)',
    'planes': 'Multi-plane',
    'anchor': 'Anchors via spine filters, break-before-make',
    'rr-anchor': 'Anchors as route servers, break-before-make',
    'rr-late': 'Anchors as route servers, disconnect 0.5 s late',
    'rr-miss': 'Anchors as route servers, 1% of disconnects missed',
    'floor-spine': 'Anchors via spine filters, floor neighbours, 3 s timeout',
    'rr-floor': 'Anchors as route servers, floor neighbours, 3 s timeout',
    'rr-flush': 'Anchors as route servers, flush helper',
    'rr-flush-1': 'Same as above, single anchor per group',
    'l2update': 'Layer-2 update',
}
BEST = ['rr-anchor', 'rr-flush', 'anchor', 'planes']
ORDER = list(NAMES)


def target_leaf_moves(r):
    if r['pattern'] == 'hop':
        return r['robots'] / 10
    return F[r['robots']] * r['robots'] / 10 if r['design'] != 'planes' else None


def main():
    rows = json.load(open(HERE / 'rows.json'))
    runs = []
    for r in rows:
        if r.get('error'):
            continue
        a = r.get('bmp_anchor') or {}
        anchors = r.get('anchor_count') or 0
        achieved = r.get('leaf_moves_per_s') or 0
        tgt = target_leaf_moves(r)
        # Multi-plane's floor walk has its own floor per plane (bigger zones), so its target is what it ran.
        scale = (tgt / achieved) if (tgt and achieved) else 1.0
        status = r.get('status', 'ok')
        if status == 'LOW-MEMORY':
            end = 'Stopped: lab machine out of memory'
        elif r.get('final_all_correct'):
            end = 'Correct'
        else:
            end = 'Wrong at end'
        def norm(v):
            return None if v is None else round(v * scale, 1)
        runs.append({
            'run': r['run'], 'test': 'Leaf hop' if r['pattern'] == 'hop' else 'Floor walk',
            'key': r['design'], 'setting': NAMES.get(r['design'], r['design']),
            'best': r['design'] in BEST or r['design'] == 'plain', 'order': ORDER.index(r['design']),
            'robots': r['robots'], 'access_points': r['robots'] // 10, 'robot_leaves': r['leaf_count'],
            'spines': r['spine_count'], 'anchors': anchors, 'planes': r['planes'],
            'robot_leaves_per_spine': round(r['leaf_count'] / r['spine_count'], 1),
            'all_leaves_per_spine': round((r['leaf_count'] + anchors) / r['spine_count'], 1),
            'leaf_moves_per_s': achieved, 'rate_achieved_pct': round(100 / scale) if scale else None,
            'rt2_per_leaf': r.get('leaf_rt2_avg'), 'rt2_per_anchor': r.get('anchor_rt2_avg') if anchors else None,
            'rt2_per_spine': r.get('spine_rt2_avg'),
            'rt2_per_leaf_6pm': norm(r.get('leaf_rt2_avg')),
            'rt2_per_anchor_6pm': norm(r.get('anchor_rt2_avg')) if anchors else None,
            'rt2_per_spine_6pm': norm(r.get('spine_rt2_avg')),
            'ambiguous_p50_ms': a.get('tied_p50_ms') if anchors else None,
            'ambiguous_p95_ms': a.get('tied_p95_ms') if anchors else None,
            'wrong_at_end': r.get('final_remote_wrong'), 'left_on_old_leaf': r.get('final_foreign') or 0,
            'end_state': end,
        })
    runs = [x for x in runs if x['test'] == 'Leaf hop']  # the report shows the leaf-hop test only
    runs.sort(key=lambda x: (x['order'], x['robots']))
    json.dump(runs, open(HERE / 'runs.json', 'w'), indent=1)

    # Measured RT-2 per leaf move, per router role, for each design and test (normalised runs only).
    def per_move(key, test, field, per):
        vals = []
        for x in runs:
            if x['key'] == key and x['test'] == test and x[field] is not None and x['end_state'] != 'Stopped: lab machine out of memory':
                moves = x['leaf_moves_per_s'] * (100 / x['rate_achieved_pct'] if x['rate_achieved_pct'] else 1)
                d = per(x)
                if moves and d:
                    vals.append(x[field] / (moves / d))
        return round(st.median(vals), 3) if vals else None
    coef = {
        # plain: per leaf = c x spines x leaf moves  (c = 4 when every spine sends a copy)
        ('plain', 'leaf'): per_move('plain', 'Leaf hop', 'rt2_per_leaf_6pm', lambda x: 1 / x['spines']),
        # multi-plane: per leaf = c x (spines per plane) x leaf moves per plane, 1 spine per plane
        ('planes', 'leaf'): per_move('planes', 'Leaf hop', 'rt2_per_leaf_6pm', lambda x: x['planes']),
        # anchors: per anchor = c x leaf moves per group
        ('rr-anchor', 'anchor'): per_move('rr-anchor', 'Leaf hop', 'rt2_per_anchor_6pm', lambda x: max(1, x['anchors'] // 2)),
        ('rr-flush', 'anchor'): per_move('rr-flush', 'Leaf hop', 'rt2_per_anchor_6pm', lambda x: max(1, x['anchors'] // 2)),
        # spine filters: per anchor = c x spines x leaf moves per group
        ('anchor', 'anchor'): per_move('anchor', 'Leaf hop', 'rt2_per_anchor_6pm', lambda x: max(1, x['anchors'] // 2) / x['spines']),
    }
    proj = []
    for R in (1000, 2000, 4000, 8000, 16000, 50000):
        M, S, G, P = R / 10, R / 1000, R / 1000, R / 1000
        test, moves = 'Leaf hop', M
        proj += [
            dict(robots=R, test=test, key='plain', setting=NAMES['plain'], router='Robot leaf',
                 rt2_per_s=round(coef[('plain', 'leaf')] * S * moves)),
            dict(robots=R, test=test, key='planes', setting=NAMES['planes'], router='Robot leaf',
                 rt2_per_s=round(coef[('planes', 'leaf')] * (S / P) * moves / P)),
            dict(robots=R, test=test, key='rr-anchor', setting=NAMES['rr-anchor'], router='Anchor',
                 rt2_per_s=round(coef[('rr-anchor', 'anchor')] * moves / G)),
            dict(robots=R, test=test, key='rr-anchor', setting=NAMES['rr-anchor'], router='Robot leaf', rt2_per_s=0),
            dict(robots=R, test=test, key='rr-flush', setting=NAMES['rr-flush'], router='Anchor',
                 rt2_per_s=round(coef[('rr-flush', 'anchor')] * moves / G)),
            dict(robots=R, test=test, key='rr-flush', setting=NAMES['rr-flush'], router='Robot leaf', rt2_per_s=0),
            # spine filters: the anchor gets one copy from every spine
            dict(robots=R, test=test, key='anchor', setting=NAMES['anchor'], router='Anchor',
                 rt2_per_s=round(coef[('anchor', 'anchor')] * S * moves / G)),
            dict(robots=R, test=test, key='anchor', setting=NAMES['anchor'], router='Robot leaf', rt2_per_s=0),
        ]
    for p in proj:
        p['measured'] = any(x['key'] == p['key'] and x['test'] == p['test'] and x['robots'] == p['robots'] for x in runs)
        p['share_of_limit_pct'] = round(100 * p['rt2_per_s'] / LIMIT, 1)
    code = Path(__file__).read_text()
    meta = [dict(label='build_data.py', value=code, type='code', lang='python'),
            dict(label='Input', value='rows.json (65 lab runs, 1k-8k robots)')]
    json.dump(dict(rows=proj, meta=meta + [dict(label='Coefficients (RT-2 per leaf move)', value=json.dumps({f'{k[0]}/{k[1]}': v for k, v in coef.items()}))]),
              open(HERE / 'projection.json', 'w'), indent=1)

    # 50,000 robots: how many anchor groups (anchor pairs).
    R, M, S = 50000, 5000, 50
    grp = []
    for G in (1, 2, 4, 8, 16, 25, 50):
        for test, moves in (('Leaf hop', M),):
            for key, copies in (('rr-anchor', 1), ('anchor', S)):
                v = round(coef[('rr-anchor', 'anchor')] * copies * moves / G)
                grp.append(dict(groups=G, anchors=2 * G, test=test,
                                design='Route-server anchors' if key == 'rr-anchor' else 'Anchors via spine filters (50 spines)',
                                rt2_per_anchor=v, share_of_limit_pct=round(100 * v / LIMIT, 1),
                                robots_per_group=R // G))
    json.dump(dict(rows=grp, meta=meta), open(HERE / 'groups50k.json', 'w'), indent=1)

    # Flush helper cost per size (leaf-hop runs: the helper acts on every move).
    hc = json.load(open(HERE / 'helper-cost.json'))
    hrows = []
    for h in hc:
        if '-rr-flush' not in h['label'] or not h.get('delay_ms') or not h['label'].startswith('hop-'):
            continue
        pattern, size, design = h['label'].split('-', 2)
        base = next((b for b in hc if b['label'] == f'{pattern}-{size}-rr-anchor'), None)
        d = h['delay_ms']['total_ms']
        hrows.append(dict(robots=int(size[:-1]) * 1000, test='Leaf hop' if pattern == 'hop' else 'Floor walk',
                          anchors='single' if design.endswith('-1') else 'pair',
                          leaf_agents=h['agents'], agent_cpu_pct=round(100 * h['agent_cpu_s'] / h['seconds'], 1),
                          agent_mb=h['agent_rss_mb'],
                          extra_test_cpu_pct=round(100 * (h['test_cpu_s'] - base['test_cpu_s']) / h['seconds'], 1) if base else None,
                          drops=h['flush'].get('drops'), wrong_drops=h['flush'].get('wrong_drops'),
                          delay_p50_ms=d['p50'], delay_p90_ms=d['p90'], delay_p99_ms=d['p99'],
                          # where the typical (p50) delay goes: real work (ask both leaves, drop) vs the helper itself
                          work_ms=round(h['delay_ms']['check_ms']['p50'] + h['delay_ms']['drop_ms']['p50'], 1),
                          check_ms=h['delay_ms']['check_ms']['p50'], drop_ms=h['delay_ms']['drop_ms']['p50'],
                          read_ms=h['delay_ms']['read_ms']['p50'],
                          queue_ms=round(max(0, d['p50'] - h['delay_ms']['read_ms']['p50'] - h['delay_ms']['check_ms']['p50']
                                             - h['delay_ms']['drop_ms']['p50'] - (h['delay_ms']['bmp_ms'] or {}).get('p50', 0)), 1)))
    hrows.sort(key=lambda x: (x['test'], x['anchors'], x['robots']))
    json.dump(dict(rows=hrows, meta=[dict(label='Source', value='procmon.jsonl (/proc every 2 s) and bmp_flush.json per run')]),
              open(HERE / 'helper.json', 'w'), indent=1)
    print('coefficients', coef)
    print(len(runs), 'runs,', len(proj), 'projection rows,', len(grp), 'group rows,', len(hrows), 'helper rows')


if __name__ == '__main__':
    main()


def floor_neighbours():
    """floor.json: floor-walk runs (they need the access-point floor) of design 1 (break-before-make) and the
    floor-neighbour (make-before-break) settings, as measured, with the whole fabric's RT-2 rate."""
    rows = json.load(open(HERE / 'rows.json'))
    names = {'rr-anchor': 'Break-before-make (design 1)',
             'rr-floor': 'Floor neighbours, 3 s timeout',
             'rr-flush': 'Floor neighbours + flush helper',
             'rr-flush-1': 'Floor neighbours + flush helper, single anchor',
             'floor-spine': 'Floor neighbours via spine filters, 3 s timeout'}
    out = []
    for r in rows:
        if r['pattern'] != 'walk' or r['design'] not in names or r['robots'] > 4000:
            continue
        a = r.get('bmp_anchor') or {}
        out.append(dict(run=r['run'], key=r['design'], setting=names[r['design']], order=list(names).index(r['design']),
                        robots=r['robots'], leaf_moves_per_s=r['leaf_moves_per_s'], roams_per_s=r['roams_per_s'],
                        rt2_per_leaf=r.get('leaf_rt2_avg'), rt2_per_leaf_max=r.get('leaf_rt2_max'),
                        rt2_per_anchor=r.get('anchor_rt2_avg'), rt2_per_spine=r.get('spine_rt2_avg'),
                        rt2_fabric=r.get('fabric_rt2_per_s'),
                        ambiguous_p50_ms=a.get('tied_p50_ms'), ambiguous_p95_ms=a.get('tied_p95_ms'),
                        end_state='Correct' if r.get('final_all_correct') else 'Wrong at end'))
    out.sort(key=lambda x: (x['order'], x['robots']))
    json.dump(out, open(HERE / 'floor.json', 'w'), indent=1)
    print(len(out), 'floor-walk rows')


if __name__ == '__main__':
    floor_neighbours()
