"""Regression checks for mixed VXLAN/bridge notifications; no lab required.

Run: python3 -m unittest discover -s tests/topotests/bgp_evpn_capstone/unit
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from evpn_monitor import FdbHistory


def event(vtep, **changes):
    record = dict(observer='leaf1', mac='00:00:00:00:00:11', ifindex=12,
                  master=8, vlan=None, vni=1000, flags=18,
                  interface='vni1000', operation='update', remote_vtep=vtep)
    record.update(changes)
    return record


class FdbHistoryTests(unittest.TestCase):
    def test_bridge_notifications_do_not_create_returns(self):
        history = FdbHistory()
        # Real trace: destination-bearing flags=18 followed by flags=2 without
        # a destination, in the SAME self/master context. Neither is a return.
        for vtep in ('10.0.0.1', '10.0.0.2', '10.0.0.3'):
            self.assertFalse(history.update(event(vtep)))
            self.assertFalse(history.update(event(None, flags=2)))
            self.assertFalse(history.update(event(None, flags=16)))

    def test_actual_remote_return_survives_delete_and_flag_updates(self):
        history = FdbHistory()
        self.assertFalse(history.update(event('10.0.0.1')))
        self.assertFalse(history.update(event(None, flags=2)))
        self.assertFalse(history.update(event('10.0.0.1', operation='delete')))
        self.assertFalse(history.update(event('10.0.0.2')))
        self.assertFalse(history.update(event('10.0.0.2')))
        self.assertTrue(history.update(event('10.0.0.1')))

    def test_different_observers_and_tables_do_not_mix(self):
        history = FdbHistory()
        history.update(event('10.0.0.1'))
        self.assertFalse(history.update(event('10.0.0.2', observer='leaf2')))
        self.assertFalse(history.update(event('10.0.0.2', master=9)))
        self.assertFalse(history.update(event('10.0.0.2', flags=4)))
        self.assertFalse(history.update(event('10.0.0.1')))

    def test_gap_resets_return_history(self):
        history = FdbHistory()
        history.update(event('10.0.0.1'))
        history.update(event('10.0.0.2'))
        history.clear('leaf1')
        self.assertFalse(history.update(event('10.0.0.1')))


if __name__ == '__main__':
    unittest.main()
