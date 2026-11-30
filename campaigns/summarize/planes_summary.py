"""Summarise the planes route-count sweep (campaigns/sweep.sh lists/planes/planes-bmp.list): per-leaf
route changes (BMP), CPU, memory and correctness for one move of every host, against the model
4 x hosts per plane x spines per plane.

usage: python3 planes_summary.py [RESULTS_FILE]   (default $OUT/planes-bmp-results.txt)
Prints one JSON row per run (results/planes/planes_measured.json holds a saved copy)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import capstone_paths  # noqa: E402
import result_lists  # noqa: E402

RESULTS = Path(sys.argv[1]) if len(sys.argv) > 1 else capstone_paths.OUT / 'planes-bmp-results.txt'
rows = []
for result in result_lists.read(RESULTS):
    kv = result['fields']
    run = capstone_paths.RUNS / str(result['run'])
    P, S, L, H = (int(kv[k]) for k in ('planes', 'spines', 'leaves', 'hosts'))
    row = dict(label=result['label'], planes=P, spines_per_plane=S // P, leaves_per_plane=L // P, hosts=H,
               model=4 * (H // P) * (S // P), status=result_lists.pytest_status(result['text']))
    try:
        churn = json.loads((run / 'injected_churn.json').read_text())
        counts = json.loads((run / 'inject_count.json').read_text())
    except (OSError, ValueError) as e:
        row['error'] = str(e)
        rows.append(row)
        continue
    leaves = churn['leaves']
    w0 = next(w for w in churn['waves'] if w['wave'] == 0)
    c0 = next(c for c in counts if c['wave'] == 0)
    br = c0['by_router']
    per_leaf = [br.get(n + '_advertise', 0) + br.get(n + '_withdraw', 0) for n in leaves]
    mean = lambda xs: sum(xs) / len(xs)
    spines = [n for n in w0['cpu'] if n.startswith('spine')]
    fv = churn.get('final_verify') or {}
    row.update(
        routes_per_leaf=round(mean(per_leaf)), routes_min=min(per_leaf), routes_max=max(per_leaf),
        updates_per_leaf=round(mean([w0['updates_by_router'][n] for n in leaves]), 1),
        leaf_bgpd_cpu=round(mean([w0['cpu'][n]['bgpd'] or 0 for n in leaves]), 2),
        leaf_zebra_cpu=round(mean([w0['cpu'][n]['zebra'] or 0 for n in leaves]), 2),
        spine_bgpd_cpu=round(mean([w0['cpu'][n]['bgpd'] or 0 for n in spines]), 2),
        converge_s=w0.get('converge_seconds'), learn_s=next(w for w in churn['waves'] if w['wave'] == -1).get('converge_seconds'),
        session_drops=sum(w.get('session_drops', 0) for w in churn['waves']),
        leaf_bgpd_rss_mb=round(mean([(w0['rss_kb'][n] or {}).get('bgpd') or 0 for n in leaves]) / 1024, 1),
        all_correct=fv.get('all_correct'), foreign=fv.get('foreign_entries'), undecodable=c0.get('undecodable'))
    rows.append(row)
print(json.dumps(rows, indent=1))
