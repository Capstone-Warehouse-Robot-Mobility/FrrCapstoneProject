"""Validate binary input and FRR replies without requiring router namespaces."""
from pathlib import Path
import socket
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from fdb_listener import (RTM_DELNEIGH, RTM_DELLINK, RTM_NEWLINK, RTM_NEWNEIGH, attributes,
                          decode_fdb, is_location_free, messages, update_links)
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

    def test_bridge_port_update_keeps_vxlan_details(self):
        name = tlv(3, b'vni1000\0')
        info = tlv(18, tlv(1, b'vxlan\0') + tlv(2, tlv(1, struct.pack('=I', 1000))))
        links = {}
        update_links(links, RTM_NEWLINK,
                     struct.pack('=BBHiII', socket.AF_UNSPEC, 0, 0, 12, 0, 0) + name + info)
        self.assertEqual(links[12]['vni'], 1000)
        # The kernel sends this for bridge ports; it has no link info.
        update_links(links, RTM_NEWLINK,
                     struct.pack('=BBHiII', socket.AF_BRIDGE, 0, 0, 12, 0, 0) + name)
        self.assertEqual(links[12]['vni'], 1000)
        update_links(links, RTM_DELLINK,
                     struct.pack('=BBHiII', socket.AF_UNSPEC, 0, 0, 12, 0, 0) + name)
        self.assertNotIn(12, links)

    def test_location_free_means_vxlan_update_without_destination(self):
        links = {12: dict(vni=1000), 13: dict(vni=None)}
        flag = dict(ifindex=12, remote_vtep=None)
        self.assertTrue(is_location_free(RTM_NEWNEIGH, flag, links))
        self.assertFalse(is_location_free(RTM_DELNEIGH, flag, links))
        self.assertFalse(is_location_free(RTM_NEWNEIGH, dict(ifindex=12, remote_vtep='10.0.0.2'), links))
        self.assertFalse(is_location_free(RTM_NEWNEIGH, dict(ifindex=13, remote_vtep=None), links))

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
