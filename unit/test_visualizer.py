"""Test the lab UI server. Requires Flask."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
try:
    import visualizer_server as server
except ModuleNotFoundError:
    server = None


@unittest.skipIf(server is None, 'Install Flask, or run in the lab container')
class VisualizerTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()

    def test_pages_and_assets_are_served(self):
        self.assertEqual(self.client.get('/').headers['Location'], '/churn')
        for path in ('/churn', '/injected', '/static/churn.js', '/static/churn.css', '/static/injected.js', '/static/experiments.css'):
            with self.client.get(path) as response:
                self.assertEqual(response.status_code, 200, path)
        for path in ('/experiments', '/topology', '/mac-dad', '/bgp-faults'):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_topotest_endpoints_answer(self):
        self.assertEqual(self.client.post('/event', json={'action': 'RESET'}).status_code, 200)
        self.assertTrue(self.client.get('/monitor/control').json['enabled'])
        self.assertIsNone(self.client.get('/mobility/next').json['move'])




    def test_stop_only_signals_dashboard_owned_process_group(self):
        proc=MagicMock(pid=12345)
        proc.poll.return_value=None
        with patch.object(server, 'experiment_process', proc), \
             patch.object(server, 'experiment_stopping', False), \
             patch.object(server.os, 'getpgid', return_value=12345), \
             patch.object(server.os, 'geteuid', return_value=0), \
             patch.object(server.os, 'killpg') as kill:
            self.assertEqual(self.client.post('/injected/stop').status_code, 202)
            kill.assert_called_once_with(12345, server.signal.SIGINT)
        with patch.object(server, 'experiment_process', None), \
             patch.object(server.os, 'killpg') as kill:
            self.assertEqual(self.client.post('/injected/stop').status_code, 409)
            kill.assert_not_called()




    def test_churn_data_reads_saved_results(self):
        o = self.client.get('/churn/data').json
        for r in o['counts']:  # results/planes/planes_measured.json: BMP counts equal the formula
            self.assertEqual((r['routes_min'], r['routes_max']), (r['model'], r['model']), r['label'])
        self.assertEqual(len(o['rates']), 11)
        self.assertTrue(all(r['measured_vs_model'] >= 0.99 for r in o['rates'] if r['all_correct']))
        self.assertEqual([r['name'].split(' (')[0] for r in o['cuts']], ['Today', 'EVPN to 2 spines', 'Shared RD', 'Both'])

    def test_injected_run_rejects_bad_plane_settings(self):
        base = dict(hosts=2000, waves=1, spines=4, leaves=8, planes=2, count_routes=False)
        for change in (dict(planes=3), dict(spines=3), dict(leaves=6), dict(hosts=2004),
                       dict(planes=1, scenarios=['plane-down']), dict(scenarios=['reset']),
                       dict(scenarios=['plane-down'], waves=0), dict(anchor=True, scenarios=['plane-down']), dict(anchor_groups=2), dict(spines=8, leaves=8, planes=4, hosts=4000, scenarios=['flap'])):
            with patch.object(server.subprocess, 'Popen') as popen:
                response = self.client.post('/injected/run', json=dict(base, **change))
            self.assertEqual(response.status_code, 400, change)
            self.assertIn('error', response.json)
            popen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
