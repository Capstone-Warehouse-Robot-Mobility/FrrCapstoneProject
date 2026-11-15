#!/usr/bin/env python3
"""Rates from the proportional-fabric sweep (campaign/ratio.sh): one JSON line per run.

usage: ratio_analysis.py <ratio-results.txt> [<capstone-inject dir>]

For each run (S spines, L leaves, H robots, every robot moved one leaf once):
  learn  = wave -1, every leaf learns every robot from scratch
  move   = scenario bgp:none, every robot moves one leaf

RT2 counts are a model, not a counter: each robot is two type-2 routes (MAC and
MAC+IP), and every leaf receives each route once from every spine. A move
replaces both routes, so a leaf takes 2 advertisements and 2 withdrawals per
spine. The model is a floor: it ignores the copies leaves send each other
through the spines, which are dropped as AS-path loops.
"""
import ast
import csv
import json
import sys
from pathlib import Path


def main_thread_share(run_dir):
    """Share of leaf bgpd CPU spent on its main thread (the rest is mostly the I/O thread), from thread_cpu.csv."""
    tot = {}
    try:
        with open(run_dir / 'thread_cpu.csv') as f:
            for row in csv.DictReader(f):
                if row['process'] == 'bgpd' and row['observer'].startswith('leaf') and row['threads']:
                    for k, v in ast.literal_eval(row['threads']).items():
                        tot[k] = tot.get(k, 0) + (v or 0)
    except (OSError, ValueError, SyntaxError, KeyError):
        return None
    total = sum(tot.values())
    return round(tot.get('bgpd', 0) / total, 3) if total else None


def leaf_names(r):
    return [n for n in r['cpu'] if n.startswith('leaf')]


def peak_rate(progress, leaves):
    """Fastest stretch between two convergence samples, in remote FDB entries per leaf per second."""
    best = 0.0
    progress = [(0.0, 0, None)] + [tuple(p) for p in progress]
    for (t0, g0, _), (t1, g1, _) in zip(progress, progress[1:]):
        if t1 > t0:
            best = max(best, (g1 - g0) / (t1 - t0) / leaves)
    return best


def analyse(run_dir, spines, nleaves, hosts):
    churn = json.load(open(run_dir / 'injected_churn.json'))
    scen = json.load(open(run_dir / 'scenarios.json'))['bgp:none']
    learn = churn['waves'][0]
    mobile = churn['leaves']
    remote_per_leaf = hosts * (len(mobile) - 1) / len(mobile)
    leaf_cpu = [learn['cpu'][n]['bgpd'] or 0 for n in mobile]
    leaf_zcpu = [learn['cpu'][n]['zebra'] or 0 for n in mobile]
    spine_cpu = [v['bgpd'] or 0 for n, v in learn['cpu'].items() if n.startswith('spine')]
    rss = learn.get('rss_kb') or {}
    mean = lambda xs: round(sum(xs) / len(xs)) if xs else None
    learn_t = learn['converge_seconds']
    rt2_learn = 2 * hosts * spines            # routes each leaf receives while learning
    move_t = scen['kernel_correct_s']
    rt2_move = 4 * hosts * spines              # per leaf, per full move
    mcpu = [scen['bgpd_cpu_s'][n] for n in mobile]
    mspine = [v for n, v in scen['bgpd_cpu_s'].items() if n.startswith('spine')]
    mupd = [scen['updates_received'][n] for n in mobile]
    return dict(
        run=run_dir.name, spines=spines, leaves=nleaves, hosts=hosts,
        learn_s=learn_t, move_s=move_t,
        learn_fdb_per_leaf_s=round(remote_per_leaf / learn_t) if learn_t else None,
        learn_fdb_peak_per_leaf_s=round(peak_rate(learn['progress'], len(mobile))),
        learn_rt2_per_leaf_s=round(rt2_learn / learn_t) if learn_t else None,
        learn_rt2_per_bgpd_cpu_s=round(rt2_learn / (sum(leaf_cpu) / len(leaf_cpu))),
        learn_fdb_per_zebra_cpu_s=round(remote_per_leaf / (sum(leaf_zcpu) / len(leaf_zcpu))),
        learn_leaf_bgpd_cpu_s=round(sum(leaf_cpu) / len(leaf_cpu), 2),
        learn_spine_bgpd_cpu_s=round(sum(spine_cpu) / len(spine_cpu), 2),
        # Memory once every robot is learned; a leaf holds each route once per spine.
        paths_per_leaf=rt2_learn,
        leaf_bgpd_rss_kb=mean([rss[n]['bgpd'] for n in mobile if rss.get(n, {}).get('bgpd')]),
        leaf_zebra_rss_kb=mean([rss[n]['zebra'] for n in mobile if rss.get(n, {}).get('zebra')]),
        spine_bgpd_rss_kb=mean([v['bgpd'] for n, v in rss.items() if n.startswith('spine') and v.get('bgpd')]),
        move_fdb_per_leaf_s=round(hosts / move_t) if move_t else None,
        move_rt2_per_leaf_s=round(rt2_move / move_t) if move_t else None,
        move_rt2_per_bgpd_cpu_s=round(rt2_move / (sum(mcpu) / len(mcpu))),
        move_updates_per_leaf=round(sum(mupd) / len(mupd)),
        move_routes_per_update=round(rt2_move / (sum(mupd) / len(mupd)), 1),
        move_leaf_bgpd_cpu_s=round(sum(mcpu) / len(mcpu), 2),
        move_spine_bgpd_cpu_s=round(sum(mspine) / len(mspine), 2),
        # Share of the lab VM's 4 vCPUs that bgpd alone used during the move: near 1 means the
        # wall-clock time is set by the VM, not by any single router.
        move_vm_cpu_share=round(sum(scen['bgpd_cpu_s'].values()) / (4 * move_t), 2) if move_t else None,
        leaf_bgpd_main_thread_share=main_thread_share(run_dir),
        session_drops=sum(scen['session_drops'].values()),
        wrong_after=sum(len(v) for v in scen['kernel_wrong'].values()) if scen['kernel_wrong'] else 0,
    )


def main():
    results, base = sys.argv[1], Path(sys.argv[2] if len(sys.argv) > 2 else '/tmp/capstone-inject')
    for line in open(results):
        if not line.startswith('### '):
            continue
        parts = line.split()
        kv = dict(p.split('=') for p in parts if '=' in p)
        run = base / parts[5]
        try:
            row = analyse(run, int(kv['spines']), int(kv['leaves']), int(kv['hosts']))
        except Exception as error:  # noqa: a broken run is reported, not fatal
            row = dict(label=parts[1], run=parts[5], error=str(error))
        row['label'] = parts[1]
        print(json.dumps(row))


if __name__ == '__main__':
    main()
