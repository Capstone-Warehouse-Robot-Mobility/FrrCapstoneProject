#!/usr/bin/env python3
"""Run reproducible scale points sequentially with fresh topologies.

Run as root inside the lab container from the topotests directory. Example:
  python3 bgp_evpn_capstone/campaigns/robots/run_sweep.py --robots 8 16 32 \
      --intervals 10 5 2 --repeats 3 --profiles reference full

Keep reference capture enabled in every profile to compare incremental monitor
cost. The shared capture itself still has a cost; this is not a zero-overhead
baseline. Stop a sweep on infrastructure/test failure, not on a measured delay.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

SUITE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SUITE))
import capstone_paths  # noqa: E402,F401
from experiment import Experiment  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--robots', type=int, nargs='+', default=[8])
    parser.add_argument('--intervals', type=float, nargs='+', default=[10])
    parser.add_argument('--leaves', type=int, default=4)
    parser.add_argument('--spines', type=int, default=2)
    parser.add_argument('--active', type=int)
    parser.add_argument('--cycles', type=int, default=5)
    parser.add_argument('--recovery', type=float, default=30)
    parser.add_argument('--deadline', type=float, default=2)
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--profiles', nargs='+', choices=['reference','bmp','fdb','bmp_fdb','state','full'], default=['full'])
    parser.add_argument('--pattern', choices=['staggered','burst'], default='burst')
    parser.add_argument('--mobility', choices=['prewired', 'namespace'], default='prewired')
    parser.add_argument('--no-capture', action='store_true')
    parser.add_argument('--seed', type=int, default=1)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run inside the lab container with sudo -E')
    if not 1 <= args.repeats <= 100:
        parser.error('repeats must be 1..100')
    root = Path(os.environ.get('EVPN_MONITOR_OUTPUT', '/tmp/capstone-monitor'))
    root.mkdir(parents=True, exist_ok=True)
    plans = []
    for n in args.robots:
        for interval in args.intervals:
            for repeat in range(args.repeats):
                # Alternate profile order to reduce systematic order effects.
                profiles = args.profiles if repeat % 2 == 0 else list(reversed(args.profiles))
                for profile in profiles:
                    plans.append(Experiment.parse(dict(robots=n, active=args.active or n, leaves=args.leaves, spines=args.spines,
                        cycles=args.cycles, interval=interval, recovery=args.recovery, deadline=args.deadline,
                        pattern=args.pattern, mobility=args.mobility, profile=profile, seed=args.seed+repeat, capture=not args.no_capture)))
    for i, plan in enumerate(plans, 1):
        print(f'Experiment {i}/{len(plans)}: {json.dumps(plan.as_dict())}', flush=True)
        env = dict(os.environ, CAPSTONE_EXPERIMENT=json.dumps(plan.as_dict()), ENABLE_LIVE_ROUTE_GRAPH='false', MOBILITY_HOLD_SECONDS='0')
        with (root / 'sweep-pytest.log').open('a') as log:
            result = subprocess.run([sys.executable, '-m', 'pytest', '-s', str(SUITE / 'test_evpn_capstone.py')],
                                    env=env, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            raise SystemExit(f'Lab test failed; inspect {root / "sweep-pytest.log"}')
    from analyze_sweep import load_runs, aggregate, compare, write_summary, render
    runs = load_runs(root)
    if runs:
        comparison = compare(aggregate(runs))
        write_summary(root, comparison)
        print(render(comparison))
    print(f'Results saved under {root}; open /experiments in the UI.')


if __name__ == '__main__':
    main()
