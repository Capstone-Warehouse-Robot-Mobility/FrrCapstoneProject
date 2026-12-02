"""Access-point grid mobility (scenarios/ap_grid.py) and the MRAI option."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from ap_grid import APGrid  # noqa: E402

LEAVES = ['leaf{}'.format(i) for i in range(1, 9)]


class APGridTest(unittest.TestCase):
    def test_zoned_gives_each_leaf_one_square_block(self):
        g = APGrid(LEAVES, 16, 8, 'zoned')
        for leaf in LEAVES:
            cells = [c for c, l in g.owner.items() if l == leaf]
            xs, ys = {x for x, _ in cells}, {y for _, y in cells}
            self.assertEqual((len(cells), len(xs), len(ys)), (16, 4, 4))

    def test_every_layout_is_balanced(self):
        for layout in ('zoned', 'rows', 'random'):
            g = APGrid(LEAVES, 16, 8, layout)
            self.assertEqual({len(g.ports_of(l)) for l in LEAVES}, {16}, layout)

    def test_zoning_cuts_leaf_crossings(self):
        zoned = APGrid(LEAVES, 16, 8, 'zoned').crossing_fraction(20000)
        scattered = APGrid(LEAVES, 16, 8, 'random').crossing_fraction(20000)
        self.assertLess(zoned, 0.25)
        self.assertGreater(scattered, 0.8)

    def test_steps_stay_on_the_floor_and_move_one_cell(self):
        g = APGrid(LEAVES, 16, 8, 'zoned')
        cell = (0, 0)
        for _ in range(500):
            nxt = g.step(cell)
            self.assertIn(nxt, g.owner)
            self.assertEqual(abs(nxt[0] - cell[0]) + abs(nxt[1] - cell[1]), 1)
            cell = nxt

    def test_boundary_pairs_cross_leaves(self):
        g = APGrid(LEAVES, 16, 8, 'zoned')
        pairs = g.boundary_pairs()
        self.assertTrue(pairs)
        self.assertTrue(all(g.leaf(a) != g.leaf(b) for a, b in pairs))

    def test_port_names_fit_linux(self):
        g = APGrid(LEAVES, 64, 64, 'zoned')
        self.assertTrue(all(len(g.port(c)) <= 15 for c in g.owner))


class MraiConfigTest(unittest.TestCase):
    def _config(self, name, **env):
        from benchmark_topology import router_config
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            leaves = {'leaf1': dict(lo='10.0.0.1', l2vni=1000)}
            return router_config(name, leaves, {'spine1': '10.0.0.101'})
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_mrai_on_leaves_and_spines(self):
        self.assertIn('neighbor fabric advertisement-interval 2', self._config('leaf1', CAPSTONE_MRAI='2'))
        self.assertIn('neighbor fabric advertisement-interval 2', self._config('spine1', CAPSTONE_MRAI='2'))

    def test_mrai_leaves_only(self):
        self.assertNotIn('advertisement-interval', self._config('spine1', CAPSTONE_MRAI='2', CAPSTONE_MRAI_ROLE='leaves'))

    def test_sender_loop_detection_on_leaves_only(self):
        self.assertIn('neighbor fabric sender-as-path-loop-detection', self._config('leaf1', CAPSTONE_SENDER_LOOP='1'))
        self.assertNotIn('sender-as-path', self._config('spine1', CAPSTONE_SENDER_LOOP='1'))

    def test_no_mrai_by_default(self):
        self.assertNotIn('advertisement-interval', self._config('leaf1'))


class AnchorPairTest(unittest.TestCase):
    def test_two_anchors_per_group_each_get_only_their_group(self):
        from benchmark_topology import anchor_leaves, anchor_sets, leaves_for, router_config
        from experiment import Experiment
        env = dict(CAPSTONE_ANCHOR_GROUPS='2', CAPSTONE_ANCHOR_PAIR='1')
        os.environ.update(env)
        try:
            leaves = leaves_for(Experiment.parse(dict(robots=4, active=4, leaves=8, spines=2)))
            sets = anchor_sets(leaves)
            spine = router_config('spine1', leaves, {'spine1': '10.0.0.101', 'spine2': '10.0.0.102'})
        finally:
            for k in env:
                del os.environ[k]
        self.assertEqual({g: len(a) for g, a in sets.items()}, {0: 2, 1: 2})
        self.assertEqual(anchor_leaves(leaves), {0: 'leaf9', 1: 'leaf10'})
        for g, names in sets.items():
            self.assertEqual({leaves[a]['l2vni'] for a in names}, {2000 + g})
            for a in names:
                self.assertIn('neighbor eth-{} route-map GROUP{}-ONLY out'.format(a, g), spine)
        for leaf in ('leaf1', 'leaf8'):
            self.assertIn('neighbor eth-{} route-map ANCHORS-ONLY out'.format(leaf), spine)



class EvpnNewestConfigTest(unittest.TestCase):
    def test_only_anchors_get_evpn_newest_in_their_vrf(self):
        from benchmark_topology import leaves_for, router_config
        from experiment import Experiment
        env = dict(CAPSTONE_ANCHOR_GROUPS='2', CAPSTONE_ANCHOR_PAIR='1', CAPSTONE_EVPN_NEWEST='1')
        os.environ.update(env)
        try:
            leaves = leaves_for(Experiment.parse(dict(robots=4, active=4, leaves=8, spines=2)))
            spines = {'spine1': '10.0.0.101', 'spine2': '10.0.0.102'}
            anchor, leaf = router_config('leaf11', leaves, spines), router_config('leaf1', leaves, spines)
        finally:
            for k in env:
                del os.environ[k]
        vrf = anchor[anchor.index('vrf VRF500\n bgp router-id'):]
        self.assertIn(' bgp bestpath evpn-newest', vrf)
        self.assertNotIn('evpn-newest', leaf)


class FloorNeighbourConfigTest(unittest.TestCase):
    def test_leaf_gets_only_touching_zones_routes(self):
        from benchmark_topology import floor_neighbours, leaves_for, router_config
        from experiment import Experiment
        env = dict(CAPSTONE_ANCHOR_GROUPS='2', CAPSTONE_ANCHOR_PAIR='1', CAPSTONE_AP_GRID='16x8',
                   CAPSTONE_FLOOR_NEIGHBOURS='1')
        os.environ.update(env)
        try:
            leaves = leaves_for(Experiment.parse(dict(robots=4, active=4, leaves=8, spines=2)))
            spines = {'spine1': '10.0.0.101', 'spine2': '10.0.0.102'}
            near = floor_neighbours(leaves)
            spine, leaf2 = router_config('spine1', leaves, spines), router_config('leaf2', leaves, spines)
        finally:
            for k in env:
                del os.environ[k]
        self.assertEqual(near['leaf2'], ['leaf1', 'leaf3', 'leaf6'])
        self.assertNotIn('leaf11', near)  # anchors are not on the floor
        self.assertIn('   route-target export 9000:2', leaf2)
        self.assertIn('permit rt 9000:6', spine)
        self.assertNotIn('NEAR-leaf2 seq 20', spine)  # one entry per neighbour, not per group
        self.assertIn('  neighbor eth-leaf2 route-map NEAR-leaf2 out', spine)
        self.assertIn('  neighbor eth-leaf11 route-map GROUP0-ONLY out', spine)

    def test_diagonal_neighbours_add_corner_zones(self):
        grid = APGrid(['leaf{}'.format(i) for i in range(1, 9)], 16, 8)
        self.assertEqual(sorted(grid.leaf_neighbours()['leaf3']), ['leaf2', 'leaf4', 'leaf7'])
        self.assertEqual(sorted(grid.leaf_neighbours(diagonal=True)['leaf3']), ['leaf2', 'leaf4', 'leaf6', 'leaf7', 'leaf8'])


class ReflectorAnchorConfigTest(unittest.TestCase):
    def test_anchors_reflect_floor_neighbours_and_spines_carry_no_evpn(self):
        from benchmark_topology import leaves_for, router_asn, router_config
        from experiment import Experiment
        env = dict(CAPSTONE_ANCHOR_GROUPS='2', CAPSTONE_ANCHOR_PAIR='1', CAPSTONE_AP_GRID='16x8',
                   CAPSTONE_FLOOR_NEIGHBOURS='1', CAPSTONE_ANCHOR_RS='1', CAPSTONE_SENDER_LOOP='1')
        os.environ.update(env)
        try:
            leaves = leaves_for(Experiment.parse(dict(robots=4, active=4, leaves=8, spines=2)))
            spines = {'spine1': '10.0.0.101', 'spine2': '10.0.0.102'}
            anchor, leaf, spine = (router_config(n, leaves, spines) for n in ('leaf9', 'leaf2', 'spine1'))
            asns = {n: router_asn(n, leaves) for n in ('leaf9', 'leaf11', 'leaf10')}
        finally:
            for k in env:
                del os.environ[k]
        self.assertEqual(asns, {'leaf9': 65100, 'leaf11': 65100, 'leaf10': 65101})  # one AS per anchor pair
        self.assertIn('  neighbor 10.0.0.2 route-map NEAR-leaf2 out', anchor)
        self.assertIn('  neighbor 10.0.0.2 attribute-unchanged next-hop', anchor)
        self.assertIn(' neighbor 10.0.0.9 sender-as-path-loop-detection', leaf)
        self.assertNotIn('activate', spine.split(' address-family l2vpn evpn')[1])


class SilentRoamTest(unittest.TestCase):
    class Node:
        def __init__(self):
            self.commands = []

        def cmd_raises(self, c):
            self.commands.append(c)

        def cmd(self, c):
            self.commands.append(c)

    def test_silent_robot_learned_by_mac_only_and_fdb_only_ageing_keeps_arp(self):
        import tempfile
        import injected_churn as ic
        work = Path(tempfile.mkdtemp())
        a, b = ic.host(1), ic.host(2)
        ic._MAC_ONLY.clear()
        ic._MAC_ONLY.add(a[0])
        try:
            node = self.Node()
            ic._learn(node, [a, b], work, 't')
            self.assertIn(a[0], (work / 't.fdb').read_text())
            neigh = (work / 't.neigh').read_text()
            self.assertNotIn(a[1] + ' ', neigh)
            self.assertIn(b[1] + ' ', neigh)
            node = self.Node()
            ic._forget(node, [b], work, 'f', fdb_only=True)
            self.assertEqual([c.split()[0] for c in node.commands], ['bridge'])
        finally:
            ic._MAC_ONLY.clear()


if __name__ == '__main__':
    unittest.main()
