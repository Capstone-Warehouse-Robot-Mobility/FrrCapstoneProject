"""Exercise socket ownership, failure propagation, and learning timestamps."""
import errno
from pathlib import Path
import socket
import struct
import subprocess
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mobility_io import LinkControl, MobilityIO, namespace_socket, attr
from experiment_results import Assessment


class LocalNode:
    popen = staticmethod(subprocess.Popen)


class MobilityTests(unittest.TestCase):
    def test_descriptor_survives_helper_exit_and_queries_kernel(self):
        # Read-only RTNETLINK requires no root or test topology.
        with namespace_socket(LocalNode(), 'link') as sock:
            idx, flags, _ = LinkControl(sock).link('lo')
            self.assertGreater(idx, 0)
            self.assertTrue(flags & 8)  # IFF_LOOPBACK
            with self.assertRaises(OSError) as error:
                LinkControl(sock).link('missing-evpn')
            self.assertEqual(error.exception.errno, errno.ENODEV)

    def test_bridge_readiness_uses_slave_data_not_slave_kind(self):
        control = LinkControl(MagicMock())
        # Linux IFLA_INFO_SLAVE_KIND=4 is a string; SLAVE_DATA=5 is nested TLVs.
        info = attr(4, b'bridge\0') + attr(5, attr(1, b'\x03'))
        control.link = MagicMock(return_value=(12, 0x10001,
            {10: struct.pack('=I', 7), 18: info}))
        control.wait_ready('eth-robot1', 7, timeout=0)
        control.link.return_value = (12, 1, {10: struct.pack('=I', 7), 18: info})
        with self.assertRaisesRegex(RuntimeError, 'did not become ready'):
            control.wait_ready('eth-robot1', 7, timeout=0)

    def test_migration_precedes_attach_and_readiness(self):
        io = MobilityIO.__new__(MobilityIO)
        timeline = []
        io.mode = "namespace"
        io.tgen = MagicMock()
        io.links = {name: MagicMock() for name in ('old', 'new')}
        io.bridges = {'new': 7}
        io.links['old'].move_out.side_effect = lambda *a: timeline.append('migrate')
        io.links['new'].attach.side_effect = lambda *a: timeline.append('attach')
        io.links['new'].wait_ready.side_effect = lambda *a: timeline.append('ready')
        io.move('robot1', 'old', 'new', lambda h, p: timeline.append(p))
        self.assertEqual(timeline, ['migrate', 'detached', 'attach', 'attached', 'ready', 'access_ready'])
        timeline.clear()
        io.links['old'].move_out.side_effect = OSError('migration failed')
        with self.assertRaises(OSError):
            io.move('robot1', 'old', 'new', lambda h, p: timeline.append(p))
        self.assertEqual(timeline, [])

    def test_prewired_break_before_make_and_failure_leaves_new_path_off(self):
        io = MobilityIO.__new__(MobilityIO)
        io.mode = 'prewired'
        io.active = {'robot1': 'old'}
        io.links = {name: MagicMock() for name in ('old', 'new')}
        io.ports = {'old': {'robot1': 11}, 'new': {'robot1': 12}}
        io.bridges = {'new': 7}
        events = []
        io.links['old'].request.side_effect = lambda *a, **kw: events.append('old-down-ack')
        io.links['old'].link.return_value = (11, 0, {})
        io.links['new'].request.side_effect = lambda *a, **kw: events.append('new-up-ack')
        io.move('robot1', 'old', 'new', lambda h, phase: events.append(phase))
        self.assertLess(events.index('old-down-ack'), events.index('new-up-ack'))
        self.assertLess(events.index('detached'), events.index('attached'))
        self.assertEqual(io.active['robot1'], 'new')
        # A successful ACK with an unexpectedly active old port must fail closed.
        io.active['robot1'] = 'old'
        io.links['old'].link.return_value = (11, 1, {})
        io.links['new'].request.reset_mock()
        with self.assertRaisesRegex(RuntimeError, 'still enabled'):
            io.move('robot1', 'old', 'new', lambda *a: None)
        io.links['new'].request.assert_not_called()
        self.assertIsNone(io.active['robot1'])
        # An old-down failure must likewise never activate a second link.
        io.active['robot1'] = 'old'
        io.links['old'].request.side_effect = OSError('down failed')
        with self.assertRaises(OSError):
            io.move('robot1', 'old', 'new', lambda *a: None)
        io.links['new'].request.assert_not_called()

    def test_separate_stimulus_metrics_preserve_attachment_verdict(self):
        a = Assessment(dict(run_id='test', observers=['a', 'b'], vteps={'b': '10.0.0.2'},
                            experiment={'deadline': 2, 'cycles': 1, 'interval': 1, 'active': 1}))
        for phase, t in [('started', 1), ('attached', 2), ('announcement_started', 4),
                         ('stimulus_sent', 5), ('announcement_finished', 5.1)]:
            a.ingest(dict(kind='move', host='robot1', move_id=1, new_leaf='b',
                          phase=phase, elapsed=t, monotonic=t))
        for obs, t in [('b', 5.2), ('a', 5.3)]:
            a.ingest(dict(kind='rt2', source='bmp', operation='advertise', host='robot1',
                          observer=obs, next_hop='10.0.0.2', ip='45.0.1.1', elapsed=t))
        a.ingest(dict(kind='experiment', phase='ended', elapsed=6))
        row = next(a.rows())
        self.assertEqual(row['outcome'], 'late')
        self.assertAlmostEqual(row['bmp_ms'], 3300)
        self.assertAlmostEqual(row['attach_to_stimulus_ms'], 3000)
        self.assertAlmostEqual(row['stimulus_to_bmp_ms'], 300)
        self.assertAlmostEqual(row['local_to_remote_bmp_ms'], 100)
        self.assertAlmostEqual(a.summary()['actual_moves_per_second'], 1/4.1)
        self.assertTrue(any('requested move rate' in x['message'] for x in a.summary()['alerts']))


if __name__ == '__main__':
    unittest.main()
