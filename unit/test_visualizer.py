"""Test shared UI state and controls. Requires the visualizer dependencies."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import visualizer_server as server
except ModuleNotFoundError:
    server = None


@unittest.skipIf(server is None, 'Install Flask and Flask-SocketIO, or run in the lab container')
class VisualizerTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()
        server.cache_monitor_event(dict(action='MONITOR_START', run_id='test', enabled=True,
                                       hosts=[], observers=[]))

    def test_page_and_assets_are_served(self):
        for path in ('/mac-dad', '/static/mac_dad.js', '/static/mac_dad.css'):
            with self.client.get(path) as response:
                self.assertEqual(response.status_code, 200)

    def test_control_rejects_stale_run_and_non_boolean(self):
        self.assertEqual(self.client.post('/monitor/control', json={'enabled': 'false'}).status_code, 400)
        self.assertEqual(self.client.post('/monitor/control', json={'run_id': 'old', 'enabled': False}).status_code, 409)
        self.assertEqual(self.client.post('/monitor/control', json={'run_id': 'test', 'enabled': False}).status_code, 200)
        self.assertFalse(self.client.get('/monitor/control').json['enabled'])

    def test_experiments_page_has_movement_controls_and_clean_graph(self):
        response = self.client.get('/experiments')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Route propagation', response.data)
        self.assertIn(b'Robot movement', response.data)
        self.assertIn(b'id="stop"', response.data)
        self.assertIn(b'id="scrub"', response.data)

    def test_stop_only_signals_dashboard_owned_process_group(self):
        proc=MagicMock(pid=12345)
        proc.poll.return_value=None
        with patch.object(server, 'experiment_process', proc), \
             patch.object(server, 'experiment_stopping', False), \
             patch.object(server.os, 'getpgid', return_value=12345), \
             patch.object(server.os, 'geteuid', return_value=0), \
             patch.object(server.os, 'killpg') as kill:
            self.assertEqual(self.client.post('/experiments/stop').status_code, 202)
            kill.assert_called_once_with(12345, server.signal.SIGINT)
        with patch.object(server, 'experiment_process', None), \
             patch.object(server.os, 'killpg') as kill:
            self.assertEqual(self.client.post('/experiments/stop').status_code, 409)
            kill.assert_not_called()

    def test_stopped_process_does_not_leave_dashboard_stuck_stopping(self):
        proc = MagicMock(returncode=2)
        proc.poll.return_value = 2
        with patch.object(server, 'experiment_process', proc), \
             patch.object(server, 'experiment_stopping', True), \
             patch.object(server, 'test_is_running', return_value=False), \
             patch.object(server, 'archive_roots', return_value=[]):
            data = self.client.get('/experiments/runs').json
            self.assertFalse(data['running'])
            self.assertFalse(data['stopping'])
            self.assertTrue(data['stopped'])

    def test_start_requests_a_separate_process_session(self):
        with patch.object(server, 'experiment_process', None), \
             patch.object(server, 'test_is_running', return_value=False), \
             patch.object(server.subprocess, 'Popen') as popen:
            result=self.client.post('/experiments/run', json=dict(profile='bmp',capture=False))
            self.assertEqual(result.status_code, 202)
            self.assertTrue(popen.call_args.kwargs['start_new_session'])
            self.assertIn('"pattern": "burst"', popen.call_args.kwargs['env']['CAPSTONE_EXPERIMENT'])

    def test_late_browser_gets_latest_state_without_new_collection(self):
        entry = dict(kind='state', run_id='test', observer='leaf1', host='host11', source='mac',
                     sequence=1, state={'isDuplicate': True})
        server.cache_monitor_event(dict(action='MONITOR_BATCH', run_id='test', records=[entry]))
        snapshot = self.client.get('/monitor/snapshot').json
        self.assertEqual(snapshot['state'][0]['state']['isDuplicate'], True)
        self.assertFalse(server.cache_monitor_event(dict(action='MONITOR_BATCH', run_id='old', records=[entry])))
        self.assertEqual(len(self.client.get('/monitor/snapshot').json['records']), 1)


if __name__ == '__main__':
    unittest.main()
