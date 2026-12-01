#!/usr/bin/env python3
"""Summarize the access-point zoning campaign (lists/research/ap-zoning.list, mrai-latency.list).

usage: zoning_summary.py RESULTS_TXT RUNS_DIR [--json OUT]

Per run: robot roams per second and how many changed leaf, RT-2 routes per second each robot leaf and
each spine received (BMP mirror counts), routes per leaf-changing move, bgpd CPU, robots that
duplicate-address detection flagged, and whether every leaf was right at the end. Latency runs (wait
mode, from sweep.sh) report the time until every leaf forwarded the moved robots correctly.
"""
import json
from pathlib import Path
import re
import statistics
import sys

LIMIT = 25000  # RT-2 routes a production leaf processes per second


def load(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _samples(ch):
    """Mid-run anchor samples: share of settled robots an anchor routes wrongly (stale leaf, split or missing),
    worst anchor; and how often the two anchors of a pair disagree."""
    smp = ch.get('anchor_samples') or []
    last = max((x['wave'] for x in smp), default=None)
    mid = [x for x in smp if x['wave'] != last]
    fo = ch.get('failover') or {}
    if fo:  # the failed anchor is down on purpose between its fail and restore waves; its pair partner is what counts
        mid = [x for x in mid if not (x['anchor'] == fo['anchor'] and fo['fail_wave'] <= x['wave'] <= fo['restore_wave'] + 30)]
    out = dict(ageing_s=ch.get('ageing_s') or None)
    if mid:
        per = {}
        for x in mid:
            a = per.setdefault(x['anchor'], [0, 0, 0])
            a[0] += x['stale'] + x['split'] + x['missing']
            a[1] += x['settled']
            a[2] += x['stale']
        worst = max(per, key=lambda k: per[k][0] / max(1, per[k][1]))
        out['anchor_wrong_pct'] = round(100 * per[worst][0] / max(1, per[worst][1]), 2)
        out['anchor_stale_pct'] = round(100 * max(v[2] / max(1, v[1]) for v in per.values()), 2)
        by_wave = {}
        for x in mid:
            by_wave.setdefault((x['wave'], x['group']), []).append(x['right'])
        out['pair_disagree_samples'] = sum(1 for v in by_wave.values() if len(set(v)) > 1)
    fin = [x for x in smp if x['wave'] == last]
    if fin:
        out['anchor_wrong_end'] = sum(x['stale'] + x['split'] + x['missing'] for x in fin)
    fo = ch.get('failover')
    if fo:
        out['resync_s'] = fo.get('resync_s')
    return out


def run_row(line, runs):
    p = line.split()
    label = p[1]
    kv = dict(x.split('=', 1) for x in p if '=' in x)
    rid = next((x for x in p if re.fullmatch('[0-9a-f]{12}', x)), None)
    d = runs / rid if rid else None
    ch = load(d / 'injected_churn.json') if d else None
    if not ch:
        return dict(run=label, error='no result')
    counts = load(d / 'inject_count.json') or []
    churn = ch.get('churn') or {}
    measured = [w for w in ch['waves'] if w['wave'] >= 0 and w['moves']]
    secs = churn.get('seconds') or None
    ap = ch.get('ap') or {}
    inter = sum(w['inter_leaf'] for w in ap.get('waves', []))
    same = sum(w['same_leaf'] for w in ap.get('waves', []))
    per = {}
    for c in counts:
        if c['wave'] < 0:
            continue
        for k, v in c['by_router'].items():
            r = k.rsplit('_', 1)[0]
            per[r] = per.get(r, 0) + v
    leaves = list(ch['leaves'])  # a robot leaf with no BMP route counts received none
    per.update({l: per.get(l, 0) for l in leaves})
    anchors = sorted({a for names in (ch.get('anchor_sets') or {}).values() for a in names} |
                     set((ch.get('anchors') or {}).values()))
    anchors = [a for a in anchors if a in per]
    spines = sorted(r for r in per if r.startswith('spine'))
    cpu = churn.get('cpu') or {}

    def cpu_pct(names):
        vals = [(cpu.get(r) or {}).get('bgpd') for r in names]
        vals = [v for v in vals if v is not None]
        return round(100 * statistics.mean(vals) / secs, 1) if vals and secs else None

    v = ch.get('final_verify') or {}
    final = ch['waves'][-1] if ch['waves'] else {}
    leaf_total = statistics.mean(per[l] for l in leaves) if leaves else None
    row = dict(
        run=label, spines=int(kv.get('spines', 0)), layout=ap.get('layout', '-'),
        options=' '.join(x.replace('CAPSTONE_', '') for x in p if x.startswith('CAPSTONE_') and 'AP_GRID' not in x and 'AP_LAYOUT' not in x),
        seconds=secs, roams_per_s=round((inter + same) / secs, 1) if secs else None,
        leaf_moves_per_s=round(inter / secs, 1) if secs else None,
        crossing=round(inter / (inter + same), 3) if inter + same else None,
        rt2_per_s_leaf=round(leaf_total / secs) if secs and leaf_total is not None else None,
        rt2_per_leaf_move=round(leaf_total / inter, 2) if inter and leaf_total is not None else None,
        rt2_per_s_spine=round(statistics.mean(per[s] for s in spines) / secs) if secs and spines else None,
        rt2_per_spine_move=round(statistics.mean(per[s] for s in spines) / inter, 1) if inter and spines else None,
        anchors=len(anchors),
        rt2_per_s_anchor=round(max(per[a] for a in anchors) / secs) if secs and anchors else None,
        rt2_per_anchor_move=round(max(per[a] for a in anchors) / inter, 2) if inter and anchors else None,
        anchor_spread=round(max(per[a] for a in anchors) / max(1, min(per[a] for a in anchors)), 2) if anchors else None,
        anchor_bgpd_cpu_pct=cpu_pct(anchors),
        missed=sum(len(m['hosts']) for m in ch.get('missed_disconnects', [])),
        **_samples(ch),
        update_msgs=sum(c.get('update_messages', 0) for c in counts if c['wave'] >= 0),
        leaf_bgpd_cpu_pct=cpu_pct(leaves), spine_bgpd_cpu_pct=cpu_pct(spines),
        dad_flagged=sum((v.get('dad_macs') or {}).values()) if v else None,
        all_correct=v.get('all_correct'), remote_wrong=v.get('remote_wrong'), home_wrong=v.get('home_wrong'),
        final_converge_s=final.get('converge_seconds'),
        speak_stuck=final.get('speak_stuck'),
        apply_late_waves=sum(1 for w in measured if (w.get('apply_seconds') or 0) > 1.0),
    )
    if not secs:  # wait mode (latency runs): convergence per wave
        conv = [w['converge_seconds'] for w in ch['waves'] if w['wave'] >= 0 and w['moves']]
        row['converge_s'] = conv
        row['converge_median_s'] = statistics.median([c for c in conv if c is not None]) if any(c is not None for c in conv) else None
        row['leaf_moves'] = inter
    return row


def main(argv):
    results, runs = Path(argv[1]), Path(argv[2])
    rows = [run_row(line, runs) for line in results.read_text().splitlines() if line.startswith('### ')]
    if '--json' in argv:
        Path(argv[argv.index('--json') + 1]).write_text(json.dumps(rows, indent=1))
    cols = ['run', 'spines', 'anchors', 'roams_per_s', 'leaf_moves_per_s', 'crossing', 'rt2_per_s_leaf', 'rt2_per_leaf_move',
            'rt2_per_s_anchor', 'rt2_per_anchor_move', 'anchor_spread', 'rt2_per_s_spine', 'rt2_per_spine_move',
            'leaf_bgpd_cpu_pct', 'anchor_bgpd_cpu_pct', 'spine_bgpd_cpu_pct', 'dad_flagged', 'missed',
            'ageing_s', 'anchor_wrong_pct', 'anchor_stale_pct', 'pair_disagree_samples', 'anchor_wrong_end', 'resync_s',
            'all_correct', 'final_converge_s', 'converge_median_s']
    cols = [c for c in cols if any(c in r for r in rows)]
    table = [[str(r.get(c, '-')) for c in cols] for r in rows]
    w = [max(len(x) for x in [c] + [t[i] for t in table]) for i, c in enumerate(cols)]
    for t in [cols] + table:
        print('  '.join(x.ljust(w[i]) for i, x in enumerate(t)))


if __name__ == '__main__':
    main(sys.argv)
