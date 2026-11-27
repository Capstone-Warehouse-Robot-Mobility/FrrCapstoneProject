"""Summarise a planes.sh rate sweep run with PROFILE=bmp (campaign/planes-rates.list).

usage: python3 campaign/planes_rate_summary.py [OUT]   (default ~/capstone-runs/planes-rates)

For every run: the RT-2 routes (advertisements + withdrawals) each robot leaf received per second,
and the routes still arriving after the moves stopped (backlog; in an overloaded run the per-second
rate is what the leaf managed to deliver, not the demand),
counted by BMP per one-second wave (inject_count.py), against the model 4 x spines per plane x
achieved moves/s / planes and against the hardware limit of 25,000 routes processed per second.
Prints one JSON row per run.
"""
import json
import re
import statistics
import sys
from pathlib import Path

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / 'capstone-runs' / 'planes-rates'
LIMIT = 25000  # RT-2 routes processed per second per leaf on the target hardware


def wave_starts(run):
    """Monotonic start time of every wave, from the run's journal."""
    starts = {}
    with (run / 'observations.jsonl').open() as journal:
        for line in journal:
            if '"wave_start"' in line:
                r = json.loads(line)
                starts[r['wave']] = r['monotonic']
    return starts


rows = []
for line in (OUT / 'planes-results.txt').read_text().splitlines():
    if not line.startswith('### '):
        continue
    parts = line.split()
    kv = dict(p.split('=', 1) for p in parts if '=' in p)
    run_id = next((p for p in parts if re.fullmatch(r'[0-9a-f]{12}', p)), None)
    run = OUT / 'runs' / str(run_id)
    P, S, L, H = (int(kv[k]) for k in ('planes', 'spines', 'leaves', 'hosts'))
    spp = S // P
    row = dict(label=parts[1], planes=P, spines_per_plane=spp, leaves=L, hosts=H, offered_moves_s=float(kv['rate']), run=run_id,
               ceiling_moves_s=LIMIT * P / (4 * spp))
    try:
        churn = json.loads((run / 'injected_churn.json').read_text())
        counts = {c['wave']: c for c in json.loads((run / 'inject_count.json').read_text())}
        starts = wave_starts(run)
    except (OSError, ValueError) as error:
        row['error'] = str(error)
        rows.append(row)
        continue
    leaves = churn['leaves']
    moving = sorted(w['wave'] for w in churn['waves'] if w['wave'] >= 0 and w['moves'])
    per_second, model_per_second = [], []
    for wave in moving:
        c, nxt = counts.get(wave), starts.get(wave + 1)
        if not c or nxt is None or wave not in starts:
            continue
        seconds = nxt - starts[wave]
        moves = next(w['moves'] for w in churn['waves'] if w['wave'] == wave)
        br = c['by_router']
        routes = [br.get(leaf + '_advertise', 0) + br.get(leaf + '_withdraw', 0) for leaf in leaves]
        per_second.append(statistics.mean(routes) / seconds)
        model_per_second.append(4 * spp * moves / P / seconds)
    # Routes still arriving after the moves stopped (the final wave): a leaf that fell behind.
    last = max(moving) if moving else None
    tail = counts.get(last + 1) if last is not None else None
    backlog = statistics.mean(tail['by_router'].get(leaf + '_advertise', 0) + tail['by_router'].get(leaf + '_withdraw', 0)
                              for leaf in leaves) if tail else None
    total = churn.get('churn') or {}
    fv = churn.get('final_verify') or {}
    final = churn['waves'][-1]
    busy = [(total['cpu'][leaf]['bgpd'] or 0) / total['seconds'] for leaf in leaves] if total.get('seconds') else []
    row.update(
        achieved_moves_s=round(total['moves'] / total['seconds'], 1) if total.get('seconds') else None,
        waves_counted=len(per_second),
        routes_per_leaf_s_median=round(statistics.median(per_second)) if per_second else None,
        routes_per_leaf_s_max=round(max(per_second)) if per_second else None,
        model_per_leaf_s=round(statistics.median(model_per_second)) if model_per_second else None,
        measured_vs_model=round(sum(per_second) / sum(model_per_second), 3) if model_per_second else None,
        share_of_limit=round(statistics.median(per_second) / LIMIT, 3) if per_second else None,
        demand_share_of_limit=round(statistics.median(model_per_second) / LIMIT, 3) if model_per_second else None,
        backlog_routes_per_leaf=round(backlog) if backlog is not None else None,
        leaf_bgpd_busy_max=round(max(busy), 3) if busy else None,
        catch_up_s=final.get('converge_seconds'), caught_up=final.get('converge_seconds') is not None,
        session_drops=total.get('session_drops'), wrong_entries=fv.get('remote_wrong'),
        all_correct=fv.get('all_correct'),
        undecodable=sum(c.get('undecodable', 0) for c in counts.values()))
    rows.append(row)
print(json.dumps(rows, indent=1))
