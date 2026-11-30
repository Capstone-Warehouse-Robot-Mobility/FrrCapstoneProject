"""Summarise sustained-move planes runs (campaigns/sustained.sh lists/planes/planes.list or planes-ctl.list):
moves keep coming whether or not the fabric has caught up, then a final per-robot check.

usage: python3 planes_stuck_summary.py [RESULTS_FILE]   (default $OUT/planes-results.txt)
Reads the result list and each run's injected_churn.json and final-verify files. Prints one
JSON row per run: robots left wrong at the end, achieved move rate, how busy each leaf's bgpd was,
and the catch-up time after the last wave.
"""
import ast
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import capstone_paths  # noqa: E402
import result_lists  # noqa: E402

RESULTS = Path(sys.argv[1]) if len(sys.argv) > 1 else capstone_paths.OUT / 'planes-results.txt'


def stuck_robots(path):
    """Distinct hosts with a wrong remote entry on some leaf (final-verify-remote.txt)."""
    hosts = set()
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    for line in lines[1:]:
        if not line.startswith('('):
            break  # the per-host detail that follows the list
        hosts.add(ast.literal_eval(line)[1])
    return len(hosts)


rows = []
for result in result_lists.read(RESULTS):
    kv, parts = result['fields'], result['text'].split()
    run = capstone_paths.RUNS / (result['run'] or '-')
    P, S, L, H = (int(kv[k]) for k in ('planes', 'spines', 'leaves', 'hosts'))
    row = dict(label=result['label'], planes=P, spines_per_plane=S // P, leaves_per_plane=L // P, hosts=H,
               routers=S + L + P, offered_moves_s=float(kv['rate']), run=run.name,
               status=' '.join(f'{a} {b.rstrip(",")}' for a, b in zip(parts, parts[1:]) if b.rstrip(',') in ('passed', 'failed'))
               + ''.join(f' {p}' for p in parts if p in ('LOW-MEMORY', 'TIME-LIMIT')))
    try:
        churn = json.loads((run / 'injected_churn.json').read_text())
    except (OSError, ValueError) as error:
        row['error'] = str(error)
        rows.append(row)
        continue
    total = churn.get('churn') or {}
    leaves = churn['leaves']
    seconds = total.get('seconds')
    busy = [(total['cpu'][n]['bgpd'] or 0) / seconds for n in leaves] if seconds else []
    fv = churn.get('final_verify') or {}
    final = churn['waves'][-1]
    row.update(
        moves=total.get('moves'), churn_s=seconds,
        achieved_moves_s=round(total['moves'] / seconds, 1) if seconds else None,
        leaf_bgpd_busy_mean=round(sum(busy) / len(busy), 3) if busy else None,
        leaf_bgpd_busy_max=round(max(busy), 3) if busy else None,
        catch_up_s=final.get('converge_seconds'), caught_up=final.get('converge_seconds') is not None,
        session_drops=total.get('session_drops'),
        stuck_robots=stuck_robots(run / 'final-verify-remote.txt'),
        wrong_entries=fv.get('remote_wrong'), home_wrong=fv.get('home_wrong'),
        foreign_entries=fv.get('foreign_entries'), all_correct=fv.get('all_correct'))
    rows.append(row)
print(json.dumps(rows, indent=1))
