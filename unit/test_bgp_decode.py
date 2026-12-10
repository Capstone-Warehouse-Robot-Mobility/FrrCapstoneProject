"""EVPN RT-2 decoding from hand-built BGP UPDATEs (RFC 4271, 4760, 7432), plus a fuzz of malformed ones."""
from pathlib import Path
import random
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from bgp_decode import decode_update, route_key  # noqa: E402

RD = bytes.fromhex('0001c0a80001000a')  # type 1: 192.168.0.1:10
ESI = bytes(10)
MAC = bytes.fromhex('020000000101')


def rt2(ip=b'', vni=10100):
    body = RD + ESI + (0).to_bytes(4, 'big') + bytes([48]) + MAC + bytes([len(ip) * 8]) + ip
    body += vni.to_bytes(3, 'big')
    return bytes([2, len(body)]) + body


def attribute(code, value, flags=0x80):
    if len(value) > 255:
        return bytes([flags | 0x10, code]) + len(value).to_bytes(2, 'big') + value
    return bytes([flags, code, len(value)]) + value


def mp_reach(nlri, next_hop=bytes([10, 0, 0, 1])):
    return attribute(14, b'\x00\x19\x46' + bytes([len(next_hop)]) + next_hop + b'\x00' + nlri)


def mp_unreach(nlri):
    return attribute(15, b'\x00\x19\x46' + nlri)


def mobility(sequence, sticky=False):
    return attribute(16, b'\x06\x00' + bytes([int(sticky), 0]) + sequence.to_bytes(4, 'big'), 0xc0)


def update(*attributes):
    body = b'\x00\x00' + struct.pack('!H', sum(map(len, attributes))) + b''.join(attributes)
    return b'\xff' * 16 + struct.pack('!HB', 19 + len(body), 2) + body


class DecodeUpdate(unittest.TestCase):
    def test_mac_only_route(self):
        [route] = decode_update(update(mp_reach(rt2())))
        self.assertEqual(route['operation'], 'advertise')
        self.assertEqual(route['mac'], '02:00:00:00:01:01')
        self.assertIsNone(route['ip'])
        self.assertEqual((route['vni'], route['next_hop'], route['rd']), (10100, '10.0.0.1', RD.hex()))

    def test_mac_ip_routes_v4_and_v6(self):
        v6 = bytes.fromhex('fd000000000000000000000000000001')
        routes = decode_update(update(mp_reach(rt2(bytes([10, 1, 0, 7])) + rt2(v6))))
        self.assertEqual([r['ip'] for r in routes], ['10.1.0.7', 'fd00::1'])

    def test_mobility_sequence_and_sticky_bit(self):
        [route] = decode_update(update(mobility(42, sticky=True), mp_reach(rt2())))
        self.assertEqual((route['mobility_sequence'], route['sticky']), (42, True))

    def test_withdraw_carries_no_advertise_attributes(self):
        [route] = decode_update(update(mobility(7), mp_unreach(rt2())))
        self.assertEqual(route['operation'], 'withdraw')
        self.assertNotIn('mobility_sequence', route)

    def test_withdraw_and_advertise_of_a_route_share_a_key(self):
        [gone] = decode_update(update(mp_unreach(rt2(vni=1))))
        [back] = decode_update(update(mp_reach(rt2(vni=2))))
        self.assertEqual(route_key(gone), route_key(back))

    def test_extended_length_attribute(self):
        routes = decode_update(update(mp_reach(rt2() * 6)))  # MP_REACH over 255 bytes
        self.assertEqual(len(routes), 6)

    def test_other_route_types_and_families_are_skipped(self):
        type3 = bytes([3, 17]) + RD + bytes(9)
        ipv4_unicast = attribute(14, b'\x00\x01\x01\x04' + bytes(4) + b'\x00\x18\x0a\x00\x00')
        self.assertEqual(decode_update(update(mp_reach(type3), ipv4_unicast)), [])

    def test_non_update_messages_decode_to_nothing(self):
        keepalive = b'\xff' * 16 + struct.pack('!HB', 19, 4)
        self.assertEqual(decode_update(keepalive), [])

    def test_malformed_headers_are_rejected(self):
        good = update(mp_reach(rt2()))
        for bad in (good[:18], b'\x00' + good[1:], good + b'\x00'):
            with self.assertRaises(ValueError):
                decode_update(bad)


class Fuzz(unittest.TestCase):
    """A capture can hold anything; the decoder must reject bad bytes with ValueError, never crash."""

    def test_truncated_and_corrupted_updates_only_raise_value_error(self):
        rng = random.Random(4806)
        seeds = [update(mobility(3, True), mp_reach(rt2(bytes([10, 1, 0, 7])) + rt2())),
                 update(mp_unreach(rt2(bytes(16)))), update(mp_reach(rt2() * 6))]
        for _ in range(20000):
            message = bytearray(rng.choice(seeds))
            for _ in range(rng.randint(1, 4)):
                message[rng.randrange(19, len(message))] = rng.randrange(256)
            if rng.random() < 0.3:
                del message[rng.randrange(19, len(message)):]
            message[16:18] = struct.pack('!H', len(message))  # keep the header self-consistent
            try:
                decode_update(bytes(message))
            except ValueError:
                pass


if __name__ == '__main__':
    unittest.main()
