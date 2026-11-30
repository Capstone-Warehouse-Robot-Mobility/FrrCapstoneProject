"""Aggregate sweep runs into a profile comparison with reported variability.

Reads run directories under EVPN_MONITOR_OUTPUT (default /tmp/capstone-monitor)
and produces, for every workload (robots/leaves/interval/pattern):

- the control-plane response and load metrics from results.json,
- per-daemon (bgpd/zebra) and collector CPU/RSS from resources.csv,
- FRR query cost and collection gaps,
- the difference of each monitoring profile against the `reference` profile.

The first CPU sample per process is always excluded (it has no valid delta).
All averages are across repeats of the same workload; nothing is a single run.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from experiment_results import percentile


def _float(value):
    try:
        return float(value) if value not in ('', None) else None
    except (TypeError, ValueError):
        return None


def _int(value):
    try:
        return int(value) if value not in ('', None) else None
    except (TypeError, ValueError):
        return None


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _process_stats(rows, process):
    cpu = [_float(r['cpu_percent']) for r in rows if r.get('process') == process]
    rss = [_int(r['rss_bytes']) for r in rows if r.get('process') == process]
    return dict(
        cpu_mean=mean(cpu),
        cpu_p95=percentile(cpu, 0.95),
        rss_mean=mean(rss),
        rss_max=max(rss) if rss else None,
    )


def load_run(directory):
    """Return one run's compact stats, or None when required files are absent."""
    directory = Path(directory)
    meta_path, results_path, resources_path = (directory / 'run.json',
                                               directory / 'results.json',
                                               directory / 'resources.csv')
    if not (meta_path.is_file() and results_path.is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text())
        summary = json.loads(results_path.read_text())
    except (OSError, ValueError):
        return None
    settings = meta.get('experiment', {})
    resources = []
    if resources_path.is_file():
        try:
            with resources_path.open(newline='') as stream:
                resources = list(csv.DictReader(stream))
        except (OSError, csv.Error):
            resources = []
    queries = [_float(r['query_ms']) for r in resources if r.get('query_ms') not in ('', None)]
    host_cpu = [_float(r['host_cpu_percent']) for r in resources if r.get('host_cpu_percent') not in ('', None)]
    host_steal = [_float(r['host_steal_percent']) for r in resources if r.get('host_steal_percent') not in ('', None)]
    capture = summary.get('capture') or {}
    return dict(
        run_id=meta.get('run_id'),
        profile=settings.get('profile'),
        workload=dict(
            robots=settings.get('robots'), active=settings.get('active'),
            leaves=settings.get('leaves'), cycles=settings.get('cycles'),
            interval=settings.get('interval'), pattern=settings.get('pattern'),
            mobility=settings.get('mobility', 'legacy'),
        ),
        seed=settings.get('seed'),
        response_p95_upper_ms=summary.get('sampled_response_p95_upper_ms'),
        response_median_upper_ms=summary.get('sampled_response_median_upper_ms'),
        late_fraction=summary.get('late_fraction'),
        scheduled_moves=summary.get('scheduled_moves'),
        announced_moves=summary.get('announced_moves'),
        generator_misses=summary.get('generator_misses'),
        actual_moves_per_second=summary.get('actual_moves_per_second'),
        collection_gaps=summary.get('collection_gaps'),
        qualification=summary.get('qualification'),
        propagation_p95_ms=capture.get('propagation_p95_ms'),
        rt2_observations=capture.get('rt2_observations'),
        processes={p: _process_stats(resources, p) for p in ('bgpd', 'zebra', 'collector')},
        query_count=len(queries),
        query_ms_mean=mean(queries),
        query_ms_p95=percentile(queries, 0.95),
        host_cpu_mean=mean(host_cpu),
        host_steal_mean=mean(host_steal),
    )


def load_runs(root):
    root = Path(root)
    if not root.is_dir():
        return []
    runs = []
    for path in sorted(root.glob('*/results.json')):
        stats = load_run(path.parent)
        if stats:
            runs.append(stats)
    return runs


def _key(stats):
    workload = stats['workload']
    return tuple(workload[k] for k in ('robots', 'active', 'leaves', 'cycles', 'interval', 'pattern', 'mobility'))


def aggregate(runs):
    """Group runs by workload, then profile, preserving repeat variability."""
    groups = {}
    for run in runs:
        groups.setdefault(_key(run), {}).setdefault(run['profile'], []).append(run)
    return groups


def _mean_field(runs, field):
    return mean([r.get(field) for r in runs])


def _mean_process(runs, process, field):
    return mean([r['processes'][process].get(field) for r in runs])


def compare(groups):
    """Return per-workload profile averages plus their delta from reference."""
    result = {}
    for key, profiles in sorted(groups.items()):
        reference = profiles.get('reference', [])
        ref = dict(
            response_p95_upper_ms=_mean_field(reference, 'response_p95_upper_ms'),
            late_fraction=_mean_field(reference, 'late_fraction'),
            bgpd_cpu=_mean_process(reference, 'bgpd', 'cpu_mean'),
            zebra_cpu=_mean_process(reference, 'zebra', 'cpu_mean'),
            collector_cpu=_mean_process(reference, 'collector', 'cpu_mean'),
            bgpd_rss=_mean_process(reference, 'bgpd', 'rss_mean'),
            zebra_rss=_mean_process(reference, 'zebra', 'rss_mean'),
            host_cpu=_mean_field(reference, 'host_cpu_mean'),
            host_steal=_mean_field(reference, 'host_steal_mean'),
            gaps=_mean_field(reference, 'collection_gaps'),
            repeats=len(reference),
        )
        workload = dict(zip(('robots', 'active', 'leaves', 'cycles', 'interval', 'pattern', 'mobility'), key))
        label = 'r{robots}_a{active}_l{leaves}_c{cycles}_i{interval}_{pattern}'.format(**workload)
        if workload['mobility'] != 'legacy':
            label += '_' + workload['mobility']
        rows = []
        for profile, runs in sorted(profiles.items()):
            base = dict(
                profile=profile,
                repeats=len(runs),
                response_p95_upper_ms=_mean_field(runs, 'response_p95_upper_ms'),
                late_fraction=_mean_field(runs, 'late_fraction'),
                actual_moves_per_second=_mean_field(runs, 'actual_moves_per_second'),
                generator_misses=_mean_field(runs, 'generator_misses'),
                propagation_p95_ms=_mean_field(runs, 'propagation_p95_ms'),
                bgpd_cpu=_mean_process(runs, 'bgpd', 'cpu_mean'),
                zebra_cpu=_mean_process(runs, 'zebra', 'cpu_mean'),
                collector_cpu=_mean_process(runs, 'collector', 'cpu_mean'),
                bgpd_rss=_mean_process(runs, 'bgpd', 'rss_mean'),
                zebra_rss=_mean_process(runs, 'zebra', 'rss_mean'),
                query_ms_mean=_mean_field(runs, 'query_ms_mean'),
                query_ms_p95=_mean_field(runs, 'query_ms_p95'),
                host_cpu=_mean_field(runs, 'host_cpu_mean'),
                host_steal=_mean_field(runs, 'host_steal_mean'),
                gaps=_mean_field(runs, 'collection_gaps'),
            )
            delta = {}
            for field in ('response_p95_upper_ms', 'late_fraction', 'bgpd_cpu', 'zebra_cpu',
                          'collector_cpu', 'bgpd_rss', 'zebra_rss', 'host_cpu', 'host_steal', 'gaps'):
                value, ref_value = base[field], ref.get(field)
                delta[field] = (value - ref_value) if (value is not None and ref_value is not None) else None
            rows.append(dict(base, delta=delta, reference=ref if profile == 'reference' else None))
        result[label] = dict(workload=workload, reference=ref, profiles=rows)
    return result


def write_summary(root, comparison):
    root = Path(root)
    comparison['generated_at'] = __import__('datetime').datetime.now().astimezone().isoformat()
    comparison['run_root'] = str(root)
    (root / 'sweep_summary.json').write_text(json.dumps(comparison, indent=2))
    rows = []
    for key, group in comparison.items():
        if key == 'generated_at' or key == 'run_root':
            continue
        workload = group['workload']
        for profile in group['profiles']:
            row = dict(workload)
            row.update({k: profile[k] for k in profile if k not in ('reference', 'delta')})
            for field, value in profile['delta'].items():
                row['d_' + field] = value
            rows.append(row)
    fields = ['robots', 'active', 'leaves', 'cycles', 'interval', 'pattern', 'mobility', 'profile',
              'repeats', 'response_p95_upper_ms', 'd_response_p95_upper_ms', 'late_fraction',
              'actual_moves_per_second', 'propagation_p95_ms', 'bgpd_cpu', 'd_bgpd_cpu',
              'zebra_cpu', 'd_zebra_cpu', 'collector_cpu', 'd_collector_cpu', 'bgpd_rss',
              'd_bgpd_rss', 'zebra_rss', 'd_zebra_rss', 'query_ms_mean', 'query_ms_p95',
              'host_cpu', 'd_host_cpu', 'host_steal', 'gaps', 'd_gaps']
    with (root / 'sweep_summary.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def _fmt(value, suffix='', digits=2):
    if value is None:
        return 'n/a'
    return f'{value:.{digits}f}{suffix}'


def render(comparison):
    lines = []
    for key, group in comparison.items():
        if key in ('generated_at', 'run_root'):
            continue
        w = group['workload']
        lines.append(f"workload robots={w['robots']} leaves={w['leaves']} interval={w['interval']}s "
                     f"pattern={w['pattern']} cycles={w['cycles']}")
        lines.append('  profile        respP95   dRespP95   bgpdCPU  dBgpdCPU  zebraCPU  dZebraCPU  collCPU  qP95   gaps  dGaps')
        for p in group['profiles']:
            d = p['delta']
            lines.append(f"  {p['profile']:<14} {_fmt(p['response_p95_upper_ms'], 'ms'):>8} "
                         f"{_fmt(d['response_p95_upper_ms'], 'ms', 1):>9} "
                         f"{_fmt(p['bgpd_cpu'], '%', 1):>7} {_fmt(d['bgpd_cpu'], '%', 1):>9} "
                         f"{_fmt(p['zebra_cpu'], '%', 1):>8} {_fmt(d['zebra_cpu'], '%', 1):>9} "
                         f"{_fmt(p['collector_cpu'], '%', 1):>7} {_fmt(p['query_ms_p95'], 'ms', 0):>6} "
                         f"{_fmt(p['gaps'], '', 1):>5} {_fmt(d['gaps'], '', 1):>6}")
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default=os.environ.get('EVPN_MONITOR_OUTPUT', '/tmp/capstone-monitor'))
    parser.add_argument('--quiet', action='store_true', help='write files without printing the report')
    args = parser.parse_args()
    root = Path(args.root)
    runs = load_runs(root)
    if not runs:
        print(f'No completed runs found under {root}')
        return 1
    comparison = compare(aggregate(runs))
    write_summary(root, comparison)
    if not args.quiet:
        print(render(comparison))
        print(f'\nWrote {root / "sweep_summary.json"} and {root / "sweep_summary.csv"} from {len(runs)} runs.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
