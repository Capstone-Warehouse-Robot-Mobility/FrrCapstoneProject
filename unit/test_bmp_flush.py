"""BMP-driven flush of stale robot routes (scenarios/bmp_flush.py)."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from bmp_flush import Tracker, Watcher, _Tail, rd_origin  # noqa: E402

PREFIX = '02:42:00:'
MAC = '02:42:00:00:05:01'
VTEPS = {'leaf3': '10.0.0.3', 'leaf4': '10.0.0.4', 'leaf5': '10.0.0.5'}
LEAF_OF_IP = {ip: leaf for leaf, ip in VTEPS.items()}


def rd(leaf, index=2):
    ip = VTEPS[leaf]
    return '0001' + ''.join('{:02x}'.format(int(x)) for x in ip.split('.')) + '{:04x}'.format(index)


def route(op, leaf, seq=0, ip=None, peer=None, mac=MAC):
    event = dict(kind='update_rx', operation=op, rd=rd(leaf), mac=mac, ip=ip,
                 peer_id=peer or VTEPS[leaf])
    if op == 'advertise':
        event['mobility_sequence'] = seq
    return event


class TrackerTest(unittest.TestCase):
    def test_rd_origin_reads_the_router_id(self):
        self.assertEqual(rd_origin(rd('leaf4')), '10.0.0.4')
        self.assertIsNone(rd_origin('0000fde800000001'))

    def test_a_move_asks_the_old_leaf_to_drop_and_times_the_window(self):
        t = Tracker(LEAF_OF_IP, PREFIX)
        self.assertEqual(t.feed(route('advertise', 'leaf3', 0), 0.0), [])
        self.assertEqual(t.feed(route('advertise', 'leaf3', 0, ip='45.1.0.6'), 0.0), [])
        drops = t.feed(route('advertise', 'leaf4', 0), 1.0)
        self.assertEqual(drops, [(MAC, 'leaf3', (MAC, 'leaf3', 1), 'leaf4', (MAC, 'leaf4', 1))])
        t.feed(route('withdraw', 'leaf3'), 1.1)
        self.assertEqual(t.windows, [])      # leaf3 still advertises the MAC/IP route
        t.feed(route('withdraw', 'leaf3', ip='45.1.0.6'), 1.25)
        [w] = t.windows
        self.assertEqual((w['new'], w['old'], w['ms'], w['survivor']), ('leaf4', ['leaf3'], 250.0, 'leaf4'))
        self.assertFalse(w['new_wins'])      # equal numbers: the anchor may have kept leaf3

    def test_a_higher_number_means_the_anchor_switched_at_once(self):
        t = Tracker(LEAF_OF_IP, PREFIX)
        t.feed(route('advertise', 'leaf3', 4), 0.0)
        t.feed(route('advertise', 'leaf4', 5), 1.0)
        t.feed(route('withdraw', 'leaf3'), 1.01)
        self.assertTrue(t.windows[0]['new_wins'])

    def test_echoes_through_another_router_are_ignored(self):
        t = Tracker(LEAF_OF_IP, PREFIX)
        t.feed(route('advertise', 'leaf3', 0), 0.0)
        self.assertEqual(t.feed(route('advertise', 'leaf4', 0, peer='10.0.0.5'), 1.0), [])
        self.assertEqual(t.ignored, 1)

    def test_other_macs_are_ignored(self):
        t = Tracker(LEAF_OF_IP, PREFIX)
        self.assertEqual(t.feed(route('advertise', 'leaf3', mac='aa:bb:cc:00:00:01'), 0.0), [])
        self.assertEqual(t.holders, {})

    def test_a_return_to_the_old_leaf_gets_a_new_key(self):
        t = Tracker(LEAF_OF_IP, PREFIX)
        t.feed(route('advertise', 'leaf3'), 0.0)
        [(_, _, first, _, _)] = t.feed(route('advertise', 'leaf4'), 1.0)
        t.feed(route('withdraw', 'leaf3'), 1.1)
        [(_, old, _, _, _)] = t.feed(route('advertise', 'leaf3'), 2.0)   # back on leaf3: leaf4 is now stale
        self.assertEqual(old, 'leaf4')
        t.feed(route('withdraw', 'leaf4'), 2.1)
        [(_, _, again, _, _)] = t.feed(route('advertise', 'leaf4'), 3.0)
        self.assertNotEqual(first, again)


def frame(body, kind=6):
    return struct.pack('!BIB', 3, 6 + len(body), kind) + body


class TailTest(unittest.TestCase):
    def test_reads_frames_as_they_are_appended(self):
        with tempfile.TemporaryDirectory() as d:
            raw, side = Path(d) / 'leaf9.bmp', Path(d) / 'leaf9.bmp.frames'
            tail = _Tail(raw)
            self.assertEqual(tail.read(), [])
            with raw.open('ab') as r, side.open('a') as s:
                r.write(frame(b'one'))
                r.flush()
                s.write(json.dumps(dict(t=1.5)) + '\n')
                s.flush()
                self.assertEqual(tail.read(), [(6, b'one', 1.5)])
                r.write(frame(b'two', kind=0))
                r.flush()
                s.write(json.dumps(dict(t=2.0)))   # line not finished yet
                s.flush()
                self.assertEqual(tail.read(), [])
                s.write('\n')
                s.flush()
                self.assertEqual(tail.read(), [(0, b'two', 2.0)])
            tail.close()


class FakeLeaves:
    """ages: leaf -> {mac: seconds since last seen}; records drops."""

    def __init__(self, ages):
        self.table, self.dropped = ages, []

    def ages(self, leaf, macs):
        return {mac: self.table.get(leaf, {}).get(mac) for mac in macs}

    def drop(self, leaf, macs):
        self.dropped.append((leaf, macs))


def conflict(holders, newest, received=0.0):
    return dict(holders={leaf: (MAC, leaf, 1) for leaf in holders}, newest=newest, received=received,
                source=None, read=received)


class WatcherTest(unittest.TestCase):
    def watcher(self, d, leaves, conflicts):
        w = Watcher(d, {0: ['leaf9', 'leaf11']}, VTEPS, PREFIX, act=True, leaf_io=leaves)
        batches = [conflicts]
        w._collect = lambda: (1, batches.pop() if batches else {})
        return w

    def test_both_anchors_of_a_pair_name_the_same_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            w = Watcher(d, {0: ['leaf9', 'leaf11']}, VTEPS, PREFIX, act=True)
            seen = []
            for anchor in ('leaf9', 'leaf11'):
                tracker = w.trackers[anchor]
                tracker.feed(route('advertise', 'leaf3'), 0.0)
                seen += [frozenset((ok, nk)) for _, _, ok, _, nk in tracker.feed(route('advertise', 'leaf4'), 1.0)]
            self.assertEqual(len(seen), 2)
            self.assertEqual(len(set(seen)), 1)   # step() handles it once
            self.assertEqual(w.primary, {'leaf9'})

    def test_the_old_leaf_is_dropped_when_the_new_leaf_saw_the_robot_last(self):
        with tempfile.TemporaryDirectory() as d:
            leaves = FakeLeaves({'leaf3': {MAC: 8.0}, 'leaf4': {MAC: 0.1}})
            w = self.watcher(d, leaves, {MAC: conflict(['leaf3', 'leaf4'], 'leaf4')})
            w.step()
            self.assertEqual(leaves.dropped, [('leaf3', [MAC])])
            self.assertEqual((w.drops, w.kept_older), (1, 0))

    def test_a_robot_back_on_its_old_leaf_stays_there(self):
        with tempfile.TemporaryDirectory() as d:
            # Arrival order says leaf4 is newest, but leaf3 saw the robot more recently: it came back.
            leaves = FakeLeaves({'leaf3': {MAC: 0.05}, 'leaf4': {MAC: 0.3}})
            w = self.watcher(d, leaves, {MAC: conflict(['leaf3', 'leaf4'], 'leaf4')})
            w.step()
            self.assertEqual(leaves.dropped, [('leaf4', [MAC])])
            self.assertEqual(w.kept_older, 1)

    def test_nothing_is_dropped_when_only_one_leaf_still_holds_it(self):
        with tempfile.TemporaryDirectory() as d:
            leaves = FakeLeaves({'leaf4': {MAC: 0.1}})   # leaf3 already withdrew (floor neighbours)
            w = self.watcher(d, leaves, {MAC: conflict(['leaf3', 'leaf4'], 'leaf4')})
            w.step()
            self.assertEqual((leaves.dropped, w.nothing_to_drop), ([], 1))

    def test_a_conflict_seen_twice_is_handled_once(self):
        with tempfile.TemporaryDirectory() as d:
            leaves = FakeLeaves({'leaf3': {MAC: 8.0}, 'leaf4': {MAC: 0.1}})
            w = self.watcher(d, leaves, {MAC: conflict(['leaf3', 'leaf4'], 'leaf4')})
            w.step()
            w._collect = lambda: (1, {MAC: conflict(['leaf3', 'leaf4'], 'leaf4')})
            w.step()
            self.assertEqual(len(leaves.dropped), 1)


if __name__ == '__main__':
    unittest.main()
