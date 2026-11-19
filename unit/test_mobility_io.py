"""Exercise socket ownership, failure propagation, and learning timestamps."""
import errno
from pathlib import Path
import socket
import struct
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mobility_io import (BR_STATE_DISABLED, BR_STATE_FORWARDING, LinkControl, MobilityIO,
                         attach_arp_reply_filter, namespace_socket, attr)
from experiment_results import Assessment


class LocalNode:
    popen = staticmethod(subprocess.Popen)


def arp_frame(opcode, target_ip):
    return (b'\xff' * 6 + b'\x02' * 6 + b'\x08\x06' +
            struct.pack('!HHBBH', 1, 0x0800, 6, 4, opcode) + b'\x00' * 16 +
            socket.inet_aton(target_ip))


class ArpFilterTests(unittest.TestCase):
    ip = '45.0.1.5'

    def deliver(self, receiver, sender, frame):
        "Return the frame if the kernel filter delivered it."
        sender.send(frame)
        receiver.setblocking(False)
        try:
            return receiver.recv(65535)
        except BlockingIOError:
            return None

    def test_kernel_delivers_only_this_robots_arp_reply(self):
        # A real kernel filter on a Unix datagram pair; no root or topology needed.
        receiver, sender = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        with receiver, sender:
            attach_arp_reply_filter(receiver, self.ip)
            reply = arp_frame(2, self.ip)
            self.assertEqual(self.deliver(receiver, sender, reply), reply)
            self.assertIsNone(self.deliver(receiver, sender, arp_frame(2, '45.0.1.6')))
            self.assertIsNone(self.deliver(receiver, sender, arp_frame(1, self.ip)))
            self.assertIsNone(self.deliver(receiver, sender, arp_frame(1, '45.0.1.6')))

    def test_filter_offsets_match_reply_parser(self):
        # A frame the filter accepts must also reach the fields reply_matches reads.
        frame = arp_frame(2, self.ip)
        self.assertEqual(frame[20:22], b'\x00\x02')
        self.assertEqual(frame[38:42], socket.inet_aton(self.ip))
        self.assertEqual(len(frame), 42)

    def test_mobility_io_filters_each_robot_socket(self):
        pairs = [socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM) for _ in range(2)]
        hosts = {'robot5': dict(ip='45.0.1.5'), 'robot6': dict(ip='45.0.1.6')}
        try:
            with patch('mobility_io.namespace_socket', side_effect=[p[0] for p in pairs]):
                io = MobilityIO(MagicMock(), hosts, [], 'br1000')
            for (host, spec), (_, sender) in zip(hosts.items(), pairs):
                reply = arp_frame(2, spec['ip'])
                self.assertEqual(self.deliver(io.arp[host], sender, reply), reply)
                other = '45.0.1.6' if host == 'robot5' else '45.0.1.5'
                self.assertIsNone(self.deliver(io.arp[host], sender, arp_frame(2, other)))
        finally:
            for pair in pairs:
                pair[0].close()
                pair[1].close()

    def test_refused_filter_fails_setup_and_closes_sockets(self):
        sock = MagicMock()
        sock.setsockopt.side_effect = OSError('refused')
        with patch('mobility_io.namespace_socket', return_value=sock):
            with self.assertRaisesRegex(OSError, 'refused'):
                MobilityIO(MagicMock(), {'robot5': dict(ip='45.0.1.5')}, [], 'br1000')
        sock.close.assert_called_once()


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

    def test_prewired_make_before_break_opens_new_path_first_and_breaks_later(self):
        import threading
        io = MobilityIO.__new__(MobilityIO)
        io.mode, io.handover, io.hold = 'prewired', 'mbb', 0.05
        io.pending, io.pending_lock = {}, threading.Lock()
        io.tgen = MagicMock()
        io.active = {'robot1': 'old'}
        io.links = {name: MagicMock() for name in ('old', 'new')}
        io.ports = {'old': {'robot1': 11}, 'new': {'robot1': 12}}
        io.bridges = {'new': 7, 'old': 6}
        events = []
        io.links['new'].set_port_state.side_effect = lambda *a: events.append('new-up')
        io.links['old'].set_port_state.side_effect = lambda *a: events.append('old-down')
        with patch('handover.block_towards', side_effect=lambda *a: events.append('block-old')), \
                patch('handover.unblock_towards', side_effect=lambda *a: events.append('unblock-old')):
            io.move('robot1', 'old', 'new', lambda h, phase: events.append(phase))
            # Make first: the new path is open and the robot stops talking to the old leaf;
            # the old port is still open, so in-flight traffic can still reach the robot.
            self.assertEqual(events, ['new-up', 'attached', 'access_ready', 'block-old', 'detached'])
            self.assertEqual(io.active['robot1'], 'new')
            io.links['old'].set_port_state.assert_not_called()
            # Break after the hold time.
            io.pending['robot1'][0].join(2)
            self.assertEqual(events[-2:], ['old-down', 'unblock-old'])
            io.links['old'].set_port_state.assert_called_once_with(11, BR_STATE_DISABLED)
            self.assertEqual(io.pending, {})
            # Moving again before a break is due breaks the earlier path first.
            io.hold = 60
            io.move('robot1', 'new', 'old', lambda h, phase: None)
            events.clear()
            io.move('robot1', 'old', 'new', lambda h, phase: events.append(phase))
            self.assertLess(events.index('old-down') if 'old-down' in events else -1, events.index('new-up'))
            io.finish_breaks()
            self.assertEqual(io.pending, {})

    def test_prewired_break_before_make_and_failure_leaves_new_path_off(self):
        io = MobilityIO.__new__(MobilityIO)
        io.mode = 'prewired'
        io.active = {'robot1': 'old'}
        io.links = {name: MagicMock() for name in ('old', 'new')}
        io.ports = {'old': {'robot1': 11}, 'new': {'robot1': 12}}
        io.bridges = {'new': 7}
        events = []
        io.links['old'].set_port_state.side_effect = lambda *a: events.append('old-down-ack')
        io.links['old'].port_state.return_value = BR_STATE_DISABLED
        io.links['new'].set_port_state.side_effect = lambda *a: events.append('new-up-ack')
        io.move('robot1', 'old', 'new', lambda h, phase: events.append(phase))
        self.assertLess(events.index('old-down-ack'), events.index('new-up-ack'))
        self.assertLess(events.index('detached'), events.index('attached'))
        self.assertEqual(io.active['robot1'], 'new')
        io.links['old'].set_port_state.assert_called_once_with(11, BR_STATE_DISABLED)
        io.links['new'].set_port_state.assert_called_once_with(12, BR_STATE_FORWARDING)
        # The silent detach must not touch either link's admin state.
        io.links['old'].request.assert_not_called()
        io.links['new'].request.assert_not_called()
        # A successful ACK with an unexpectedly active old port must fail closed.
        io.active['robot1'] = 'old'
        io.links['old'].port_state.return_value = BR_STATE_FORWARDING
        io.links['new'].set_port_state.reset_mock()
        with self.assertRaisesRegex(RuntimeError, 'still enabled'):
            io.move('robot1', 'old', 'new', lambda *a: None)
        io.links['new'].set_port_state.assert_not_called()
        self.assertIsNone(io.active['robot1'])
        # An old-port failure must likewise never activate a second link.
        io.active['robot1'] = 'old'
        io.links['old'].set_port_state.side_effect = OSError('down failed')
        with self.assertRaises(OSError):
            io.move('robot1', 'old', 'new', lambda *a: None)
        io.links['new'].set_port_state.assert_not_called()

    def test_port_state_request_is_af_bridge_setlink(self):
        sock = MagicMock()
        control = LinkControl(sock)
        sock.recvmsg.return_value = (struct.pack('=IHHIIi', 20, 2, 0, 1, 0, 0), None, 0, None)
        control.set_port_state(11, BR_STATE_DISABLED)
        sent = sock.send.call_args[0][0]
        _, kind, _, _, _ = struct.unpack_from('=IHHII', sent)
        family, _, _, index, _, _ = struct.unpack_from('=BBHiII', sent, 16)
        self.assertEqual((kind, family, index), (19, socket.AF_BRIDGE, 11))
        self.assertEqual(sent[32:], attr(12 | 0x8000, attr(1, b'\x00')))

    def test_prewired_setup_rejects_port_forwarding_on_wrong_leaf(self):
        info = attr(5, attr(1, b'\x03'))
        attrs = {10: struct.pack('=I', 7), 18: attr(4, b'bridge\0') + info}
        self.assertEqual(LinkControl.parse_port_state(attrs), BR_STATE_FORWARDING)
        self.assertIsNone(LinkControl.parse_port_state({}))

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
