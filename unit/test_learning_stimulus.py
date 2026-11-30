"""Learning must be acknowledged, and bridge ports must be ready before stimulus."""
import json
from pathlib import Path
import socket
import struct
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
import announce
from move_readiness import wait_for_access_port


class LearningStimulusTests(unittest.TestCase):
    mac = '02:00:00:00:00:05'
    ip = '45.0.1.5'
    gateway = '45.0.0.1'

    def reply(self, target=None):
        address = bytes.fromhex(self.mac.replace(':', ''))
        return (address + b'\x00'*6 + b'\x08\x06' +
                struct.pack('!HHBBH', 1, 0x0800, 6, 4, 2) + b'\x00'*6 +
                socket.inet_aton(self.gateway) + address + socket.inet_aton(target or self.ip))

    def test_reply_must_match_gateway_robot_and_protocol(self):
        address = bytes.fromhex(self.mac.replace(':', ''))
        self.assertTrue(announce.reply_matches(self.reply(), address, self.ip, self.gateway))
        self.assertFalse(announce.reply_matches(self.reply('45.0.1.6'), address, self.ip, self.gateway))
        self.assertFalse(announce.reply_matches(b'', address, self.ip, self.gateway))

    def test_retries_after_lost_request_and_requires_reply(self):
        sock = MagicMock()
        sock.recv.side_effect = [socket.timeout(), self.reply(), self.reply()]
        with patch.object(announce.socket, 'socket') as factory:
            factory.return_value.__enter__.return_value = sock
            announce.announce(self.mac, self.ip, self.gateway)
        self.assertEqual(sock.send.call_count, 3)

    def test_successful_send_without_receipt_fails(self):
        sock = MagicMock()
        sock.recv.side_effect = socket.timeout()
        with patch.object(announce.socket, 'socket') as factory:
            factory.return_value.__enter__.return_value = sock
            with self.assertRaisesRegex(RuntimeError, 'unconfirmed'):
                announce.announce(self.mac, self.ip, self.gateway)
        self.assertEqual(sock.send.call_count, 3)

    def test_persistent_socket_drains_old_reply_and_timestamps_first_send(self):
        sock = MagicMock()
        # Discard a previous move's reply, then retry this move once.
        sock.recv.side_effect = [self.reply(), BlockingIOError(), socket.timeout(),
                                 self.reply(), self.reply()]
        sent = []
        result = announce.announce(self.mac, self.ip, self.gateway, sock=sock,
                                   on_send=sent.append)
        self.assertEqual(result['attempts'], 3)
        self.assertEqual(len(sent), 1)
        self.assertLessEqual(sent[0], result['acknowledged_monotonic'])
        sock.bind.assert_not_called()
        sock.close.assert_not_called()

    def test_gateway_reply_does_not_end_learning_before_remote_withdrawal(self):
        # Model a remote NOARP entry removed 250 ms after attachment. Every
        # request gets a gateway reply, but only a later request can learn IP.
        now = [0.0]
        sends = []
        learned = []
        def send(frame):
            sends.append(now[0])
            if now[0] >= .25:
                learned.append(frame)
            return len(frame)
        def sleep(seconds):
            now[0] += seconds
        sock = MagicMock()
        sock.send.side_effect = send
        sock.recv.side_effect = [BlockingIOError(), self.reply(), self.reply(), self.reply()]
        stamps = []
        with patch.object(announce.time, 'monotonic', side_effect=lambda: now[0]), \
             patch.object(announce.time, 'sleep', side_effect=sleep):
            result = announce.announce(self.mac, self.ip, self.gateway, sock=sock,
                                       on_send=stamps.append)
        self.assertEqual(sends, [0, .2, .4])
        self.assertEqual(len(learned), 1)
        self.assertEqual(stamps, [0])
        self.assertEqual(result['attempts'], 3)
        self.assertEqual(result['acknowledged_monotonic'], .4)

    def test_setup_priming_stops_at_first_reply(self):
        sock = MagicMock()
        sock.recv.side_effect = [BlockingIOError(), self.reply()]
        result = announce.announce(self.mac, self.ip, self.gateway, sock=sock, until_reply=True)
        self.assertEqual(sock.send.call_count, 1)
        self.assertEqual(result['attempts'], 1)

    def test_setup_priming_still_retries_lost_request(self):
        sock = MagicMock()
        sock.recv.side_effect = [BlockingIOError(), socket.timeout(), self.reply()]
        result = announce.announce(self.mac, self.ip, self.gateway, sock=sock, until_reply=True)
        self.assertEqual(sock.send.call_count, 2)
        self.assertEqual(result['attempts'], 2)

    def test_waits_for_bridge_forwarding_and_carrier(self):
        node = MagicMock()
        def link(state, flags):
            return json.dumps([dict(master='br1000', flags=flags,
                linkinfo={'info_slave_data': {'state': state}})])
        node.cmd_raises.side_effect = [link('disabled', ['UP']),
                                      link('forwarding', ['UP', 'LOWER_UP'])]
        with patch('move_readiness.time.sleep'):
            wait_for_access_port(node, 'robot5', 'br1000')
        self.assertEqual(node.cmd_raises.call_count, 2)

    def test_unready_port_is_generator_error(self):
        node = MagicMock()
        node.cmd_raises.return_value = '[]'
        with self.assertRaisesRegex(RuntimeError, 'did not become ready'):
            wait_for_access_port(node, 'robot5', 'br1000', timeout=0)


if __name__ == '__main__':
    unittest.main()
