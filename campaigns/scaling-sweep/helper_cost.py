#!/usr/bin/env python3
"""Flush helper cost per run: leaf-agent CPU and memory (procmon.jsonl, matched to each run's time window),
test-process CPU against the same setting without the helper, and the helper's own delay breakdown
(bmp_flush.json). usage (in frr-dev): helper_cost.py RESULTS_TXT procmon.jsonl"""
import datetime, json, os, re, sys
RUNS = '/tmp/capstone-inject'
procs = [json.loads(l) for l in open(sys.argv[2]) if l.strip()]
def window(run):
    first = last = None
    with open(os.path.join(RUNS, run, 'observations.jsonl')) as f:
        for line in f:
            u = json.loads(line).get('utc')
            if u:
                t = datetime.datetime.fromisoformat(u).timestamp()
                first = first or t; last = t
    return first, last
out = []
for line in open(sys.argv[1]):
    m = re.match(r'### (\S+) .* ([0-9a-f]{12}) ', line)
    if not m:
        continue
    label, run = m.groups()
    try:
        a, b = window(run)
    except OSError:
        continue
    agents = [p for p in procs if p['kind'] == 'leaf_agent' and a - 60 <= p['start'] <= b + 5]
    tests = [p for p in procs if p['kind'] == 'pytest' and p['start'] <= a and p['last'] >= b - 30]
    r = dict(label=label, run=run, seconds=round(b - a), agents=len(agents),
             agent_cpu_s=round(sum(p['cpu_s'] for p in agents), 1),
             agent_rss_mb=round(sum(p['rss_peak_kb'] for p in agents) / 1024, 1),
             test_cpu_s=round(max((p['cpu_s'] for p in tests), default=0), 1))
    f = os.path.join(RUNS, run, 'bmp_flush.json')
    if os.path.exists(f):
        j = json.load(open(f))
        s = j.get('summary', j)
        r['flush'] = {k: s.get(k) for k in ('checks', 'flushes', 'drops', 'wrong_drops', 'backstop_used') if k in s}
        r['delay_ms'] = s.get('delay_ms')
    out.append(r)
json.dump(out, sys.stdout, indent=1)
