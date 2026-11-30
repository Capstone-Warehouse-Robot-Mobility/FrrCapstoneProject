"""Re-analyse a stale-position run from its saved bridge-monitor logs with the current replay.
usage: python3 stale_replay.py <run dir> [cache dir]   writes <cache dir>/<run>/stale_replay.json"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import capstone_paths  # noqa: E402,F401
from injected_churn import stale_replay

run = Path(sys.argv[1])
cache = Path(sys.argv[2] if len(sys.argv) > 2 else '/tmp/capstone-ui-cache')
scenarios = json.loads((run / 'scenarios.json').read_text())
name = next(k for k in scenarios if k.startswith('stale'))
record = scenarios[name]
leaves = ['leaf1', 'leaf2', 'leaf3', 'leaf4']
vteps = {'leaf%d' % n: '10.0.0.%d' % n for n in range(1, 6)}
final = {int(k): v for k, v in json.loads(next(run.glob('bgpdump-stale-*/placement.json')).read_text()).items()}
waves = record['waves']
truth = {i: [(None, leaves[(leaves.index(at) - waves + k) % 4]) for k in range(1, waves + 1)] for i, at in final.items()}
initial = {i: leaves[(leaves.index(at) - waves) % 4] for i, at in final.items()}
logs = {leaf: run / 'fdb-monitor-{}.log'.format(leaf) for leaf in leaves}
end = max(p.stat().st_mtime for p in logs.values())
out = stale_replay(logs, leaves, vteps, initial, truth, record['period_s'], end)
out.pop('_stretches'); out.pop('_behind')
(cache / run.name).mkdir(parents=True, exist_ok=True)
(cache / run.name / 'stale_replay.json').write_text(json.dumps(out, indent=1))
print(run.name, record['hosts'], json.dumps(out))
