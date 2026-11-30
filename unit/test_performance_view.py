"""Dashboard timing must exclude preparation, retain unknowns, and tail safely."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from performance_view import PerformanceStore


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        meta = dict(run_id='0123456789ab', hosts=[dict(host='robot1', home_leaf='leaf1')],
                    observers=['leaf1', 'leaf2', 'leaf3'], vteps={'leaf2':'10.0.0.2'},
                    experiment=dict(deadline=2, active=1, interval=1, cycles=1))
        (self.path/'run.json').write_text(json.dumps(meta))
        self.journal = self.path/'observations.jsonl'
        self.journal.touch()
        self.store = PerformanceStore()

    def event(self, kind, elapsed, **fields):
        with self.journal.open('a') as stream:
            stream.write(json.dumps(dict(kind=kind, elapsed=elapsed, monotonic=elapsed, **fields))+'\n')

    def baseline(self):
        for phase, t in [('started', 1), ('detached', 1.1), ('attached', 2),
                         ('stimulus_sent', 5), ('announcement_finished', 5.1)]:
            self.event('move', t, host='robot1', move_id=1, old_leaf='leaf1', new_leaf='leaf2', phase=phase)

    def advertise(self, observer, t):
        self.event('rt2', t, source='bmp', operation='advertise', host='robot1',
                   observer=observer, next_hop='10.0.0.2', ip='45.0.1.1')

    def test_route_delay_excludes_preparation_and_counts_missing_remote(self):
        self.baseline()
        self.advertise('leaf2', 5.2)
        self.advertise('leaf1', 5.3)
        data = self.store.read(self.path)
        self.assertAlmostEqual(data['metric']['p95_ms'], 100)
        self.assertEqual(data['metric']['measured'], 1)
        self.assertEqual(data['metric']['unavailable'], 1)
        self.assertEqual(data['summary']['counts']['late'], 1)
        self.assertEqual(data['hosts'][0]['home_leaf'], 'leaf1')
        self.assertEqual(data['moves'][0]['phases']['detached'], 1.1)

    def test_partial_lines_wait_and_incremental_reads_do_not_duplicate(self):
        self.baseline()
        self.advertise('leaf2', 5.2)
        line=json.dumps(dict(kind='rt2',elapsed=5.3,source='bmp',operation='advertise',ip='45.0.1.1',
                            host='robot1',observer='leaf1',next_hop='10.0.0.2'))
        with self.journal.open('a') as stream: stream.write(line[:20])
        self.assertEqual(self.store.read(self.path)['metric']['measured'], 0)
        with self.journal.open('a') as stream: stream.write(line[20:]+'\n')
        self.assertEqual(self.store.read(self.path)['metric']['measured'], 1)
        self.assertEqual(self.store.read(self.path)['metric']['measured'], 1)
        self.journal.write_text('')
        self.assertEqual(self.store.read(self.path)['metric']['expected'], 0)

    def test_interrupted_run_can_replay_without_claiming_completion(self):
        self.baseline()
        self.event('health', 6, status='ended')
        result = self.store.read(self.path)
        self.assertTrue(result['ended'])
        self.assertEqual(result['phase'], 'interrupted')
        self.assertFalse(result['summary']['ended'])

    def test_negative_collection_order_is_unknown_not_zero(self):
        self.baseline()
        self.advertise('leaf1', 5.1)
        self.advertise('leaf2', 5.2)
        result=self.store.read(self.path)
        self.assertEqual(result['metric']['negative_timing'], 1)
        self.assertIsNone(result['metric']['p95_ms'])
        self.assertIsNone(result['moves'][0]['remote'][0]['delay_ms'])


if __name__ == '__main__':
    unittest.main()
