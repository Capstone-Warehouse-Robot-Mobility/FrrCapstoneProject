"""Validate binary input and FRR replies without requiring router namespaces."""
from pathlib import Path
import socket
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fdb_listener import attributes, decode_fdb, messages
from evpn_monitor import selected_entry


def tlv(kind, value):
    data = struct.pack('=HH', len(value) + 4, kind) + value
    return data + b'\0' * (-len(data) % 4)


class MonitorDataTests(unittest.TestCase):
    def test_remote_fdb_attributes(self):
        header = struct.pack('=BBHiHBB', socket.AF_BRIDGE, 0, 0, 12, 2, 18, 0)
        data = header + tlv(2, bytes.fromhex('000000000011'))
        data += tlv(1, socket.inet_aton('10.0.0.2')) + tlv(5, struct.pack('=H', 10))
        entry = decode_fdb(data, {12: dict(interface='vni1000', master=8, vni=1000)},
                           {'00:00:00:00:00:11'})
        self.assertEqual(entry['remote_vtep'], '10.0.0.2')
        self.assertEqual((entry['vni'], entry['vlan'], entry['flags']), (1000, 10, 18))
        self.assertIsNone(decode_fdb(data, {}, {'00:00:00:00:00:12'}))

    def test_malformed_binary_is_rejected(self):
        with self.assertRaises(ValueError):
            attributes(struct.pack('=HH', 20, 2) + b'x')
        with self.assertRaises(ValueError):
            list(messages(struct.pack('=IHHII', 100, 28, 0, 0, 0)))

    def test_unknown_reply_is_not_healthy(self):
        self.assertEqual(selected_entry({}, 'mac')['availability'], 'unknown')
        for value in ([], {'error': 'Unsupported command'}):
            with self.assertRaises(ValueError):
                selected_entry(value, 'mac')

    def test_mac_and_ip_shapes_preserve_dad_flag(self):
        entry = dict(type='remote', remoteVtep='10.0.0.2', isDuplicate=True, detectionCount=5)
        self.assertTrue(selected_entry({'mac': entry}, 'mac')['isDuplicate'])
        self.assertEqual(selected_entry(entry, '45.0.0.11')['detectionCount'], 5)
        self.assertNotIn('isDuplicate', selected_entry({'type': 'local'}, 'mac'))


if __name__ == '__main__':
    unittest.main()
