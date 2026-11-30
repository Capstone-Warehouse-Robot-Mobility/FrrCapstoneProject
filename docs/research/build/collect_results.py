"""Collect the churn-reduction runs into one JSON file for the research figures.

usage: python3 collect_results.py [RESULTS_FILE] > results.json
  RESULTS_FILE  default $OUT/churn-reduction-results.txt, written by
                campaigns/sweep.sh campaigns/lists/research/churn-reduction.list

For each design: route changes per leaf (BMP-counted advertisements plus withdrawals), UPDATEs per
leaf, convergence seconds and bgpd CPU for the move of every robot (wave 0). The saved copy is
results/research/churn_reduction_measured.json.
"""
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
import capstone_paths  # noqa: E402
import result_lists  # noqa: E402

NAMES = {'today': 'Today', 'evpn2': 'EVPN to 2 spines', 'shared-rd': 'Shared RD', 'both': 'Both'}
results = Path(sys.argv[1]) if len(sys.argv) > 1 else capstone_paths.OUT / 'churn-reduction-results.txt'

runs = {}
for result in result_lists.read(results):
    if 'passed' not in result['text'] or not result['run']:
        continue
    design = result['label'].removesuffix('-r2')
    run = capstone_paths.RUNS / result['run']
    churn = json.loads((run / 'injected_churn.json').read_text())
    wave = next(w for w in churn['waves'] if w['wave'] == 0)
    count = next(c for c in json.loads((run / 'inject_count.json').read_text()) if c['wave'] == 0)['by_router']
    leaves = churn['leaves']
    runs.setdefault(design, []).append(dict(
        run=result['run'],
        changes=sum(count.get(leaf + '_advertise', 0) + count.get(leaf + '_withdraw', 0) for leaf in leaves) / len(leaves),
        updates=wave['updates_received'], conv_s=wave['converge_seconds'], cpu_s=wave['bgpd_cpu_seconds']))

rows = []
for design, name in NAMES.items():
    if design in runs:
        rs = runs[design]
        rows.append(dict(name=name, n=len(rs), runs=[r['run'] for r in rs],
                         **{k: statistics.mean(r[k] for r in rs) for k in ('changes', 'updates', 'conv_s', 'cpu_s')},
                         **{k + '_all': [r[k] for r in rs] for k in ('changes', 'updates', 'conv_s', 'cpu_s')}))
json.dump(dict(rows=rows), sys.stdout, indent=1)
