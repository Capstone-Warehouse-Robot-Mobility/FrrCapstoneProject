"""Test shared UI state and controls. Requires the visualizer dependencies."""
from pathlib import Path
import sys
import unittest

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
