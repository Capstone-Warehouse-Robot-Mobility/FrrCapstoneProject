"""Regression checks for protocol decoding, uncertainty and experiment isolation."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bgp_decode import decode_update
from bgp_capture import TcpBgpStream
from bmp_stream import decode_bmp
from experiment import Experiment, run_schedule
from experiment_results import Assessment, CsvOutputs
from benchmark_topology import (isolation_errors, leaves_for, neighbor_stale_seconds,
                                park_port_disable_commands, park_port_up_commands, ports_not_enabled,
                                router_config)


def update(operation='advertise', sequence=7, ips=True):
    nlri = bytes.fromhex('00010a00000103e8') + b'\x00'*10 + b'\x00'*4
    nlri += b'\x30' + bytes.fromhex('020000000001') + (b'\x20\x2d\x00\x01\x01' if ips else b'\x00') + b'\x00\x03\xe8'
    route = bytes([2, len(nlri)]) + nlri
    attr = b'\x80\x10\x08\x06\x00\x00\x00' + sequence.to_bytes(4, 'big')
    mp = b'\x00\x19\x46' + (b'\x04\x0a\x00\x00\x01\x00' if operation == 'advertise' else b'') + route
    attr += bytes([128, 14 if operation == 'advertise' else 15, len(mp)]) + mp
    body = b'\x00\x00' + len(attr).to_bytes(2, 'big') + attr
    return b'\xff'*16 + struct.pack('!HB', len(body)+19, 2) + body


class ProtocolTests(unittest.TestCase):
    def test_mac_ip_and_mac_only_updates(self):
        for ips in (True, False):
            r = decode_update(update(ips=ips))[0]
            self.assertEqual(r['mac'], '02:00:00:00:00:01')
            self.assertEqual(r['ip'], '45.0.1.1' if ips else None)
            self.assertEqual(r['vni'], 1000)
            self.assertEqual(r['mobility_sequence'], 7)
            self.assertEqual(r['next_hop'], '10.0.0.1')
        withdrawn = decode_update(update('withdraw'))[0]
        self.assertEqual(withdrawn['operation'], 'withdraw')
        self.assertNotIn('mobility_sequence', withdrawn)

    def test_bmp_timestamp_and_view(self):
        header = struct.pack('!BB8s16sI4sII', 3, 0, b'\x00'*8, b'\x00'*16, 65000, b'\x0a\x00\x00\x01', 100, 0)
        r = decode_bmp(0, header + update())[0]
        self.assertEqual(r['view'], 'loc-rib')
        self.assertEqual(r['source_timestamp'], 100)
        self.assertEqual(r['timestamp_precision_seconds'], 1)

    def test_bmp_peer_down_is_not_a_collection_gap(self):
        event = decode_bmp(2, b'\x00' * 42)[0]
        self.assertEqual(event['status'], 'peer_down')
        self.assertNotEqual(event['status'], 'gap')

    def test_tcp_split_multiple_pdus_retransmit_and_out_of_order(self):
        stream = TcpBgpStream()
        data = update() + update('withdraw')
        self.assertEqual(stream.feed(99, b'', syn=True), [])
        self.assertEqual(stream.feed(130, data[30:]), [])
        self.assertEqual(stream.feed(100, data[:30]), [update(), update('withdraw')])
        self.assertEqual(stream.feed(100, data), [])
        self.assertEqual(stream.gaps, 0)

    def test_truncation_is_error_not_empty_healthy_result(self):
        with self.assertRaises(ValueError):
            decode_update(update()[:-1])
        with self.assertRaises(ValueError):
            decode_bmp(0, b'bad')


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        self.meta = dict(run_id='0123456789ab', observers=['leaf1','leaf2'], vteps={'leaf2':'10.0.0.2'},
                         experiment={'deadline':2, 'cycles':1, 'interval':10})
        self.a = Assessment(self.meta)
        self.event('move', 1, host='robot1', move_id=1, phase='started', new_leaf='leaf2')
        self.event('move', 1.5, host='robot1', move_id=1, phase='attached', new_leaf='leaf2')
        self.event('move', 2, host='robot1', move_id=1, phase='announcement_started')

    def event(self, kind, elapsed, **fields):
        self.a.ingest(dict(kind=kind, elapsed=elapsed, monotonic=elapsed, **fields))

    def advertise(self, elapsed, next_hop='10.0.0.2', host='robot1', observer='leaf1'):
        self.event('rt2', elapsed, source='bmp', operation='advertise', host=host,
                   observer=observer, next_hop=next_hop, mac='02:00:00:00:00:01', ip='45.0.1.1')

    def first_row(self):
        return next(self.a.rows())

    def test_bmp_arrival_within_deadline_is_on_time(self):
        self.advertise(3)
        self.assertEqual(self.first_row()['outcome'], 'within_deadline')
        self.assertEqual(self.first_row()['bmp_ms'], 1500)

    def test_bmp_arrival_after_deadline_is_late(self):
        self.advertise(5)
        self.assertEqual(self.first_row()['outcome'], 'late')
        self.assertEqual(self.first_row()['bmp_ms'], 3500)

    def test_bmp_before_move_start_is_ignored(self):
        self.advertise(0.5)
        self.assertEqual(self.first_row()['outcome'], 'not_observed')

    def test_mac_only_route_is_unknown_and_reported_as_unlearned(self):
        self.event('rt2', 3, source='bmp', operation='advertise', host='robot1', observer='leaf1',
                   next_hop='10.0.0.2', mac='02:00:00:00:00:01', ip=None)
        self.event('rt2', 3, source='bmp', operation='advertise', host='robot1', observer='leaf2',
                   next_hop='10.0.0.2', mac='02:00:00:00:00:01', ip=None)
        self.assertEqual(self.first_row()['outcome'], 'not_observed')
        self.assertIsNone(self.a.summary()['moves_without_mac_ip'])  # run still active
        self.event('experiment', 4, phase='ended')
        summary = self.a.summary()
        self.assertEqual(summary['moves_without_mac_ip'], 1)
        self.assertEqual(summary['known'], 0)
        self.assertTrue(any('IP learning is unconfirmed' in a['message'] for a in summary['alerts']))

    def test_destination_mac_ip_route_confirms_learning(self):
        self.advertise(3, observer='leaf2')
        self.event('experiment', 4, phase='ended')
        self.assertEqual(self.a.summary()['moves_without_mac_ip'], 0)

    def route(self, elapsed, operation, observer, next_hop=None, host='robot2', rd='10.0.0.1:1'):
        self.event('rt2', elapsed, source='bmp', operation=operation, host=host, observer=observer,
                   rd=rd, next_hop=next_hop, mac='02:00:00:00:00:02', ip='45.0.1.2')

    def idle_robot(self):
        self.meta['hosts'] = [dict(host='robot2', home_leaf='leaf1')]
        self.meta['vteps']['leaf1'] = '10.0.0.1'
        self.a = Assessment(self.meta)
        self.route(1, 'advertise', 'leaf1', '10.0.0.1')

    def test_withdrawal_from_idle_robots_leaf_is_unexplained(self):
        self.idle_robot()
        self.route(70, 'withdraw', 'leaf1')
        summary = self.a.summary()
        self.assertEqual(summary['unexplained_withdrawals'], 1)
        self.assertEqual(summary['alerts'][0]['level'], 'problem')

    def test_withdrawal_after_move_is_expected(self):
        self.idle_robot()
        self.event('move', 2, host='robot2', move_id=7, phase='started', old_leaf='leaf1', new_leaf='leaf2')
        self.route(2.1, 'withdraw', 'leaf1')
        self.assertEqual(self.a.summary()['unexplained_withdrawals'], 0)

    def test_old_leaf_route_withdrawn_at_destination_is_expected(self):
        self.idle_robot()
        self.route(1, 'advertise', 'leaf2', '10.0.0.1')
        self.event('move', 2, host='robot2', move_id=7, phase='started', old_leaf='leaf1', new_leaf='leaf2')
        self.route(2.1, 'withdraw', 'leaf2')
        self.assertEqual(self.a.summary()['unexplained_withdrawals'], 0)

    def test_teardown_withdrawals_after_run_end_are_ignored(self):
        self.idle_robot()
        self.event('experiment', 60, phase='ended')
        self.route(70, 'withdraw', 'leaf1')
        self.assertEqual(self.a.summary()['unexplained_withdrawals'], 0)

    def test_move_without_sequence_is_counted(self):
        self.event('rt2', 3, source='bmp', operation='advertise', host='robot1', observer='leaf2',
                   next_hop='10.0.0.2', mac='02:00:00:00:00:01', ip='45.0.1.1')
        self.event('experiment', 4, phase='ended')
        summary = self.a.summary()
        self.assertEqual(summary['moves_without_mobility_sequence'], 1)
        self.assertTrue(any('mobility sequence' in a['message'] for a in summary['alerts']))

    def test_move_with_sequence_is_not_counted(self):
        self.event('rt2', 3, source='bmp', operation='advertise', host='robot1', observer='leaf2',
                   next_hop='10.0.0.2', mac='02:00:00:00:00:01', ip='45.0.1.1', mobility_sequence=4)
        self.event('experiment', 4, phase='ended')
        self.assertEqual(self.a.summary()['moves_without_mobility_sequence'], 0)

    def test_learning_warnings_are_unmeasured_without_bmp(self):
        for profile in ('reference', 'fdb', 'state'):
            with self.subTest(profile=profile):
                self.meta['experiment']['profile'] = profile
                self.a = Assessment(self.meta)
                self.event('move', 1, host='robot1', move_id=1, phase='started', new_leaf='leaf2')
                self.event('move', 1.5, host='robot1', move_id=1, phase='attached', new_leaf='leaf2')
                self.event('experiment', 4, phase='ended')
                summary = self.a.summary()
                self.assertIsNone(summary['moves_without_mac_ip'])
                self.assertIsNone(summary['unexplained_withdrawals'])
                self.assertIsNone(summary['moves_without_mobility_sequence'])
                self.assertFalse(any('IP learning' in a['message'] for a in summary['alerts']))

    def test_learning_warnings_are_measured_with_bmp(self):
        for profile in ('bmp', 'full'):
            with self.subTest(profile=profile):
                self.meta['experiment']['profile'] = profile
                self.a = Assessment(self.meta)
                self.event('move', 1, host='robot1', move_id=1, phase='started', new_leaf='leaf2')
                self.event('move', 1.5, host='robot1', move_id=1, phase='attached', new_leaf='leaf2')
                self.event('experiment', 4, phase='ended')
                summary = self.a.summary()
                self.assertEqual(summary['moves_without_mac_ip'], 1)
                self.assertEqual(summary['unexplained_withdrawals'], 0)

    def test_previous_move_update_survives_next_move_start(self):
        self.meta['vteps']['leaf1'] = '10.0.0.1'
        self.event('move', 2.5, host='robot1', move_id=2, phase='started', new_leaf='leaf1')
        self.advertise(3, next_hop='10.0.0.2')
        self.assertEqual(self.first_row()['bmp_ms'], 1500)
        self.assertEqual(self.a.moves[(2, 'robot1')]['bmp'], {})

    def test_later_recorded_start_cannot_own_earlier_receipt(self):
        self.event('move', 3.1, host='robot1', move_id=2, phase='started', new_leaf='leaf2')
        self.advertise(3)
        self.assertEqual(self.first_row()['bmp_ms'], 1500)
        self.assertEqual(self.a.moves[(2, 'robot1')]['bmp'], {})

    def test_wrong_next_hop_is_ignored(self):
        self.advertise(3, next_hop='10.0.0.1')
        self.assertEqual(self.first_row()['outcome'], 'not_observed')

    def test_source_leaf_is_not_a_remote_observer(self):
        self.advertise(3, observer='leaf2')
        self.assertEqual([row['observer'] for row in self.a.rows()], ['leaf1'])

    def test_gap_and_superseding_move_are_not_failures(self):
        self.event('health', 3, status='gap')
        self.advertise(5)
        self.assertEqual(self.first_row()['outcome'], 'observation_gap')
        self.event('move', 6, host='robot1', move_id=2, phase='started', new_leaf='leaf1')
        self.assertTrue(self.a.moves[(1,'robot1')]['superseded'])

    def test_csv_retains_unknown_and_actual_state_values(self):
        with tempfile.TemporaryDirectory() as directory:
            output = CsvOutputs(directory)
            output.write(dict(kind='state', source='mac', state={'localSequence':7,'isDuplicate':True}))
            output.close()
            import csv
            with open(Path(directory)/'mac_dad.csv') as stream:
                row = next(csv.DictReader(stream))
            self.assertEqual(row['localSequence'], '7')
            self.assertEqual(row['isDuplicate'], 'True')
            self.assertEqual(row['remoteSequence'], '')


class ExperimentTests(unittest.TestCase):
    def test_parked_port_comes_up_unable_to_learn_or_flood(self):
        commands = park_port_up_commands('eth-robot1')
        self.assertIn('learning off flood off mcast_flood off', commands[0])
        self.assertEqual(commands[1], 'echo 0 > /sys/class/net/eth-robot1/brport/broadcast_flood')
        self.assertTrue(commands[-1].endswith('eth-robot1 up'))
        self.assertFalse(any('bridge_slave' in c or 'bcast_flood' in c for c in commands))

    def test_parked_port_disable_is_last(self):
        # Any later `ip link ... type bridge_slave` would return the port to forwarding.
        commands = park_port_disable_commands('eth-robot1')
        self.assertIn('state 0', commands[-1])
        self.assertTrue(commands[-1].startswith('bridge link'))
        self.assertFalse(any('state' in c for c in commands[:-1]))
        self.assertIn('learning on flood on mcast_flood on', commands[0])
        self.assertEqual(commands[1], 'echo 1 > /sys/class/net/eth-robot1/brport/broadcast_flood')
        self.assertFalse(any('bridge_slave' in c for c in commands))

    def test_parked_port_waits_for_kernel_to_enable_it(self):
        links = [dict(ifname='eth-robot1', state='forwarding'), dict(ifname='eth-robot2', state='disabled')]
        self.assertEqual(ports_not_enabled(links, ['eth-robot1', 'eth-robot2', 'eth-robot3']),
                         ['eth-robot2', 'eth-robot3'])
        self.assertEqual(ports_not_enabled(links, ['eth-robot1']), [])

    def test_isolation_accepts_one_forwarding_leaf(self):
        links = [dict(ifname='eth-robot1', state='forwarding', learning=True),
                 dict(ifname='eth-robot2', state='disabled', learning=True),
                 dict(ifname='eth-spine1', state='forwarding', learning=True)]
        homes = {'robot1': 'leaf1', 'robot2': 'leaf2'}
        self.assertEqual(isolation_errors(links, homes, 'leaf1'), [])

    def test_isolation_rejects_second_forwarding_path(self):
        links = [dict(ifname='eth-robot2', state='forwarding', learning=True)]
        errors = isolation_errors(links, {'robot2': 'leaf2'}, 'leaf1')
        self.assertIn('expected disabled', errors[0])

    def test_isolation_rejects_missing_home_path_and_port(self):
        links = [dict(ifname='eth-robot1', state='disabled', learning=True)]
        self.assertIn('expected forwarding', isolation_errors(links, {'robot1': 'leaf1'}, 'leaf1')[0])
        self.assertIn('not a bridge port', isolation_errors([], {'robot1': 'leaf1'}, 'leaf1')[0])

    def test_isolation_rejects_learning_left_off(self):
        links = [dict(ifname='eth-robot2', state='disabled', learning=False)]
        self.assertIn('learning off', isolation_errors(links, {'robot2': 'leaf2'}, 'leaf1')[0])

    def test_neighbor_aging_outlasts_run(self):
        settings = Experiment(cycles=18, interval=10.0, recovery=15.0)
        self.assertEqual(neighbor_stale_seconds(settings), 195 + 3600)
        longest = Experiment(active=1, cycles=1000, interval=3600.0, recovery=3600.0)
        self.assertEqual(neighbor_stale_seconds(longest), 2000000)

    def test_validate_numbers_and_limits(self):
        for bad in ({'interval':float('nan')}, {'robots':True}, {'robots':0},
                    {'active':9}, {'profile':'debug'}, {'capture':'yes'}, {'unknown':3}):
            with self.assertRaises((ValueError, TypeError)):
                Experiment.parse(bad)

    def test_schedule_rate_and_seed(self):
        e = Experiment.parse(dict(robots=4, active=4, interval=8, cycles=2, pattern="staggered"))
        events = list(e.schedule(['a','b','c','d']))
        self.assertEqual([time for time, _ in events], [0,2,4,6,8,10,12,14])
        self.assertEqual(events, list(e.schedule(['d','c','b','a'])))

    def test_default_burst_schedules_every_robot_at_the_same_time(self):
        settings = Experiment.parse(dict(robots=8, active=8, interval=1, cycles=2))
        events = list(settings.schedule([f'robot{i}' for i in range(8)]))
        self.assertEqual([t for t, _ in events], [0]*8 + [1]*8)
        self.assertEqual(len({h for _, h in events[:8]}), 8)

    def test_burst_workers_start_as_group_and_never_overlap_cycles(self):
        settings = Experiment.parse(dict(robots=8, active=8, interval=.1, cycles=2))
        lock = threading.Lock()
        running = set()
        complete = []
        starts = []
        rendezvous = threading.Barrier(8)
        def move(host, move_id, due):
            with lock:
                self.assertNotIn(host, running)
                if move_id > 8:
                    self.assertEqual(sum(n <= 8 for n in complete), 8)
                running.add(host)
                starts.append((move_id, time.monotonic()))
            # This would time out if workers were dispatched serially.
            rendezvous.wait(timeout=2)
            time.sleep(.01 if host != 'h0' else .15)
            with lock:
                running.remove(host)
                complete.append(move_id)
        run_schedule(settings, [f'h{i}' for i in range(8)], move, lambda *a, **k: None)
        self.assertEqual(len(complete), 16)
        self.assertFalse(running)

    def test_topology_population_and_no_debug(self):
        settings = Experiment.parse(dict(robots=32, active=8, leaves=6))
        leaves = leaves_for(settings)
        self.assertEqual(sum(len(s['hosts']) for s in leaves.values()), 33)
        macs = [a[1] for s in leaves.values() for a in s['hosts'].values()]
        self.assertEqual(len(macs), len(set(macs)))
        config = router_config('leaf1', leaves, {'spine1':'10.0.0.101'}, bmp=True)
        self.assertIn('bmp monitor l2vpn evpn loc-rib', config)
        self.assertNotIn('debug', config)


if __name__ == '__main__':
    unittest.main()
