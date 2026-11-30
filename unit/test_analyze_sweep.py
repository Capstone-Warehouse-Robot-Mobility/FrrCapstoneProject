"""Regression checks for the sweep aggregator; no lab or router required."""
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
import analyze_sweep as analyzer


def write_run(root, run_id, profile, response_ms, bgpd_cpu, gaps, robots=8):
    directory = root / run_id
    directory.mkdir(parents=True)
    (directory / 'run.json').write_text(json.dumps(dict(
        run_id=run_id,
        experiment=dict(robots=robots, active=8, leaves=4, cycles=2, interval=10.0,
                        pattern='staggered', seed=1, profile=profile, capture=True))))
    (directory / 'results.json').write_text(json.dumps(dict(
        run_id=run_id, sampled_response_p95_upper_ms=response_ms, late_fraction=0.0,
        scheduled_moves=8, announced_moves=8, generator_misses=0,
        actual_moves_per_second=0.1, collection_gaps=gaps, qualification='unqualified',
        capture=dict(propagation_p95_ms=response_ms / 2, rt2_observations=20))))
    rows = [
        dict(process='bgpd', cpu_percent='', rss_bytes='100000', query_ms='', host_cpu_percent='', host_steal_percent=''),
        dict(process='bgpd', cpu_percent=str(bgpd_cpu), rss_bytes='110000', query_ms='', host_cpu_percent='', host_steal_percent=''),
        dict(process='zebra', cpu_percent='0.2', rss_bytes='50000', query_ms='', host_cpu_percent='', host_steal_percent=''),
        dict(process='collector', cpu_percent='0.3', rss_bytes='20000', query_ms='12', host_cpu_percent='1.0', host_steal_percent='0.0'),
        dict(process='collector', cpu_percent='0.4', rss_bytes='21000', query_ms='18', host_cpu_percent='2.0', host_steal_percent='0.0'),
    ]
    with (directory / 'resources.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['run_id', 'sequence', 'elapsed', 'utc', 'observer',
                                                    'source', 'host', 'mac', 'ip', 'vni', 'process', 'pid',
                                                    'cpu_percent', 'rss_bytes', 'query_ms', 'queue_depth',
                                                    'host_cpu_percent', 'host_steal_percent'])
        writer.writeheader()
        writer.writerows(rows)


class AnalyzeSweepTests(unittest.TestCase):
    def test_load_run_excludes_first_cpu_sample_and_sums_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_run(Path(tmp), 'aaaaaaaaaaaa', 'full', 120.0, 0.7, 1)
            run = analyzer.load_run(Path(tmp) / 'aaaaaaaaaaaa')
        self.assertEqual(run['processes']['bgpd']['cpu_mean'], 0.7)
        self.assertEqual(run['processes']['bgpd']['rss_max'], 110000)
        self.assertEqual(run['query_count'], 2)
        self.assertEqual(run['query_ms_mean'], 15.0)
        self.assertEqual(run['query_ms_p95'], 18.0)
        self.assertEqual(run['host_cpu_mean'], 1.5)

    def test_compare_reports_delta_from_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_run(root, 'aaaaaaaaaaaa', 'reference', 100.0, 0.4, 0)
            write_run(root, 'bbbbbbbbbbbb', 'reference', 110.0, 0.6, 0)
            write_run(root, 'cccccccccccc', 'full', 105.0, 0.9, 0)
            comparison = analyzer.compare(analyzer.aggregate(analyzer.load_runs(root)))
        key = 'r8_a8_l4_c2_i10.0_staggered'
        self.assertEqual(comparison[key]['reference']['response_p95_upper_ms'], 105.0)
        full = [p for p in comparison[key]['profiles'] if p['profile'] == 'full'][0]
        self.assertAlmostEqual(full['bgpd_cpu'], 0.9)
        self.assertAlmostEqual(full['delta']['bgpd_cpu'], 0.9 - 0.5)
        self.assertAlmostEqual(full['delta']['response_p95_upper_ms'], 105.0 - 105.0)

    def test_access_methods_are_never_averaged_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rid, method in [('aaaaaaaaaaaa', 'prewired'), ('bbbbbbbbbbbb', 'namespace')]:
                write_run(root, rid, 'bmp', 100, .5, 0)
                path = root / rid / 'run.json'
                meta = json.loads(path.read_text())
                meta['experiment']['mobility'] = method
                path.write_text(json.dumps(meta))
            comparison = analyzer.compare(analyzer.aggregate(analyzer.load_runs(root)))
            self.assertEqual(len(comparison), 2)

    def test_write_summary_creates_json_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_run(root, 'aaaaaaaaaaaa', 'reference', 100.0, 0.4, 0)
            write_run(root, 'cccccccccccc', 'full', 105.0, 0.9, 0)
            comparison = analyzer.compare(analyzer.aggregate(analyzer.load_runs(root)))
            analyzer.write_summary(root, comparison)
            self.assertTrue((root / 'sweep_summary.json').is_file())
            self.assertTrue((root / 'sweep_summary.csv').is_file())
            with (root / 'sweep_summary.csv').open(newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 2)
            self.assertIn('d_bgpd_cpu', rows[0])


if __name__ == '__main__':
    unittest.main()
