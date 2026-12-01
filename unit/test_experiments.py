"""Regression checks for protocol decoding, uncertainty and experiment isolation."""
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from bgp_decode import decode_update
from bgp_capture import TcpBgpStream
from bmp_stream import capture_session, decode_bmp, decode_captured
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

    def test_deferred_capture_decodes_rt2_with_timestamps(self):
        bmp_header = struct.pack('!BB8s16sI4sII', 3, 0, b'\x00'*8, b'\x00'*16, 65000, b'\x0a\x00\x00\x01', 100, 0)
        body = bmp_header + update(sequence=9)
        frame = struct.pack('!BIB', 3, len(body) + 6, 0) + body
        health = b'\x00' * 42
        health_frame = struct.pack('!BIB', 3, len(health) + 6, 2) + health
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            raw = path / 'leaf1.bmp'
            frames = path / 'leaf1.bmp.frames'
            raw.write_bytes(frame + health_frame)
            frames.write_text(json.dumps({'t': 123.456, 'epoch': 2}) + '\n'
                              + json.dumps({'t': 124.0, 'epoch': 2}) + '\n')
            events = decode_captured(raw, frames)
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertEqual(event['kind'], 'rt2')
            self.assertEqual(event['mac'], '02:00:00:00:00:01')
            self.assertEqual(event['ip'], '45.0.1.1')
            self.assertEqual(event['mobility_sequence'], 9)
            self.assertEqual(event['view'], 'loc-rib')
            self.assertAlmostEqual(event['received_monotonic'], 123.456)
            self.assertEqual(event['epoch'], 2)

    def test_capture_session_writes_replayable_frames(self):
        # Drives the real capture loop and file modes, which a decode-only test misses.
        import socket
        peer = struct.pack('!BB8s16sI4sII', 3, 0, b'\x00'*8, b'\x00'*16, 65000, b'\x0a\x00\x00\x01', 100, 0)
        eor_attr = b'\x80\x0f\x03\x00\x19\x46'
        eor_body = b'\x00\x00' + len(eor_attr).to_bytes(2, 'big') + eor_attr
        eor = b'\xff'*16 + struct.pack('!HB', len(eor_body)+19, 2) + eor_body

        def frame(kind, body):
            return struct.pack('!BIB', 3, len(body) + 6, kind) + body

        wire = (frame(4, b'\x00\x00\x00\x05hello') + frame(0, peer + update(sequence=1))
                + frame(0, peer + eor) + frame(0, peer + update(sequence=2)))
        emitted = []
        server, client = socket.socketpair()
        with tempfile.TemporaryDirectory() as name:
            raw_path = Path(name) / 'leaf1.bmp'
            frames_path = Path(name) / 'leaf1.bmp.frames'
            server.sendall(wire)
            server.close()
            with client, raw_path.open('ab') as raw, frames_path.open('a') as frames:
                with self.assertRaises(ConnectionError):
                    capture_session(client, raw, frames, 0, emitted.append)
            self.assertEqual(raw_path.read_bytes(), wire)
            self.assertEqual(len(frames_path.read_text().splitlines()), 4)
            self.assertIn('ready', [e.get('status') for e in emitted])
            rates = [e for e in emitted if e['kind'] == 'bmp_rate']
            self.assertEqual(sum(e['locrib'] for e in rates), 3)
            self.assertIsNotNone(rates[-1]['last_change'])
            events = decode_captured(raw_path, frames_path)
        self.assertEqual([e['mobility_sequence'] for e in events], [1, 2])
        self.assertEqual([e['after_ready'] for e in events], [False, True])

    def test_deferred_decode_records_rt2(self):
        # The monitor step that turns a saved capture into journal records.
        from evpn_monitor import EvpnMonitor
        peer = struct.pack('!BB8s16sI4sII', 3, 0, b'\x00'*8, b'\x00'*16, 65000, b'\x0a\x00\x00\x01', 100, 0)
        body = peer + update(sequence=3)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'leaf1.bmp').write_bytes(struct.pack('!BIB', 3, len(body) + 6, 0) + body)
            (path / 'leaf1.bmp.frames').write_text(json.dumps({'t': 12.5, 'epoch': 0}) + '\n')
            (path / 'leaf2.bmp').write_bytes(b'\x03\x00')  # truncated capture
            (path / 'leaf2.bmp.frames').write_text('{"t": 1}\n')
            monitor = EvpnMonitor.__new__(EvpnMonitor)
            monitor.path, monitor.bmp_observers = path, ['leaf1', 'leaf2']
            monitor.by_mac = {'02:00:00:00:00:01': {'host': 'robot1'}}
            monitor.by_ip, monitor.started, monitor.started_utc = {}, 0.0, 0.0
            recorded = []
            monitor.record = lambda kind, blocking=False, **fields: recorded.append((kind, fields))
            monitor._decode_captured_bmp()
        self.assertEqual(len(recorded), 1)
        kind, fields = recorded[0]
        self.assertEqual(kind, 'rt2')
        self.assertEqual((fields['host'], fields['observer'], fields['monotonic']), ('robot1', 'leaf1', 12.5))
        self.assertNotIn('kind', fields)

    def test_mirrored_update_decodes_with_sender_and_frr_clock(self):
        # RFC 7854 Route Mirroring as FRR sends it: global peer header, then TLVs.
        from evpn_monitor import EvpnMonitor
        peer = struct.pack('!BB8s16sI4sII', 0, 0, b'\x00'*8, b'\x00'*16, 65000, bytes([10, 0, 0, 101]), 100, 250000)
        message = update(sequence=5)
        mirror = peer + struct.pack('!HH', 0, len(message)) + message
        lost = peer + struct.pack('!HHH', 1, 2, 1)
        wire = b''.join(struct.pack('!BIB', 3, len(b) + 6, 6) + b for b in (mirror, lost))
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'leaf3.bmp').write_bytes(wire)
            (path / 'leaf3.bmp.frames').write_text(json.dumps({'t': 70.5, 'epoch': 0}) + '\n'
                                                   + json.dumps({'t': 71.0, 'epoch': 0}) + '\n')
            monitor = EvpnMonitor.__new__(EvpnMonitor)
            monitor.path, monitor.bmp_observers = path, ['leaf3']
            monitor.by_mac, monitor.by_ip = {'02:00:00:00:00:01': {'host': 'robot1'}}, {}
            monitor.started, monitor.started_utc = 20.0, 60.0
            monitor.router_ids = {'10.0.0.101': 'spine1'}
            recorded = []
            monitor.record = lambda kind, blocking=False, **fields: recorded.append((kind, fields))
            monitor._decode_captured_bmp()
        (kind, rx), (gap_kind, gap) = recorded
        self.assertEqual(kind, 'update_rx')
        self.assertEqual((rx['observer'], rx['peer'], rx['host'], rx['mobility_sequence']), ('leaf3', 'spine1', 'robot1', 5))
        self.assertAlmostEqual(rx['source_timestamp'], 100.25)
        # FRR time 100.25 is 40.25 s after the run's UTC start, so 60.25 on the run's monotonic clock.
        self.assertAlmostEqual(rx['monotonic'], 60.25)
        self.assertAlmostEqual(rx['received_elapsed'], 50.5)
        self.assertEqual((rx['message'], rx['nlri']), (0, 1))
        self.assertEqual((gap_kind, gap['status'], gap['source']), ('health', 'gap', 'bmp_mirror'))

    def test_bmp_reconnect_is_not_a_collection_gap(self):
        from evpn_monitor import EvpnMonitor

        class FakeProcess:
            def __init__(self):
                self.stopped = False
            def poll(self):
                return 0 if self.stopped else None
            def terminate(self):
                self.stopped = True
            def wait(self, timeout=None):
                return 0
        monitor = EvpnMonitor.__new__(EvpnMonitor)
        monitor.path, monitor.defer_bmp = Path('/tmp'), True
        started, recorded = [], []
        monitor._start_extra = lambda observer, script, args: started.append((observer, args)) or FakeProcess()
        monitor.record = lambda kind, **fields: recorded.append((kind, fields))
        monitor.bmp_captures = {}
        monitor._start_bmp_capture('leaf4')
        first = monitor.bmp_captures['leaf4']
        monitor.restart_bmp_capture('leaf4')
        self.assertTrue(first.stopped and first.intentional_stop)
        self.assertIsNot(monitor.bmp_captures['leaf4'], first)
        self.assertEqual([o for o, _ in started], ['leaf4', 'leaf4'])
        self.assertIn('--capture-only', started[1][1])
        self.assertEqual([(k, f['status']) for k, f in recorded], [('health', 'reconnected')])
        # The assessment counts only gap, error and paused as interruptions.
        from experiment_results import Assessment
        a = Assessment(dict(run_id='x', observers=['leaf4'], hosts=[], experiment=dict(profile='bmp')))
        a.ingest(dict(kind='health', elapsed=1, **recorded[0][1]))
        self.assertEqual(a.gaps, 0)

    def test_blocking_record_on_full_queue_does_not_hold_lock(self):
        # Deferred BMP decode records with blocking=True; the writer takes the
        # lock between batches, so waiting for space under it deadlocks.
        import queue
        from evpn_monitor import EvpnMonitor
        monitor = EvpnMonitor.__new__(EvpnMonitor)
        monitor.lock = threading.Lock()
        monitor.queue = queue.Queue(maxsize=1)
        monitor.sequence = monitor.gaps = monitor.lost = 0
        monitor.run_id, monitor.started = 'x', time.monotonic()
        monitor.queue.put('full')
        producer = threading.Thread(target=monitor.record, args=('rt2',), kwargs=dict(blocking=True), daemon=True)
        producer.start()
        time.sleep(.05)
        drained = threading.Event()

        def writer():
            with monitor.lock:
                pass
            monitor.queue.get()
            drained.set()
        threading.Thread(target=writer, daemon=True).start()
        self.assertTrue(drained.wait(2), 'writer could not take the lock')
        producer.join(2)
        self.assertFalse(producer.is_alive())
        self.assertEqual(monitor.queue.get_nowait()['kind'], 'rt2')

    def test_settle_wait_lasts_until_routes_stop_changing(self):
        from evpn_monitor import EvpnMonitor
        monitor = EvpnMonitor.__new__(EvpnMonitor)
        monitor.lock = threading.Lock()
        monitor.last_route_change = None
        changes = []

        def churn():
            for _ in range(3):  # a route change every 0.1 s for 0.3 s
                time.sleep(.1)
                with monitor.lock:
                    monitor.last_route_change = time.monotonic()
                changes.append(time.monotonic())
        worker = threading.Thread(target=churn)
        began = time.monotonic()
        worker.start()
        waited = monitor.wait_until_settled(quiet=.2, poll=.01)
        worker.join()
        self.assertGreaterEqual(began + waited, changes[-1] + .2 - .02)

    def test_capture_counts_mirrored_updates_not_keepalives(self):
        import socket
        peer = struct.pack('!BB8s16sI4sII', 0, 0, b'\x00'*8, b'\x00'*16, 65000, bytes([10, 0, 0, 101]), 100, 0)
        keepalive = b'\xff'*16 + struct.pack('!HB', 19, 4)
        def mirror(message):
            body = peer + struct.pack('!HH', 0, len(message)) + message
            return struct.pack('!BIB', 3, len(body) + 6, 6) + body
        server, client = socket.socketpair()
        emitted = []
        with tempfile.TemporaryDirectory() as name:
            raw_path, frames_path = Path(name) / 'spine1.bmp', Path(name) / 'spine1.bmp.frames'
            server.sendall(mirror(update()) + mirror(keepalive) + mirror(update(sequence=2)))
            server.close()
            with client, raw_path.open('ab') as raw, frames_path.open('a') as frames:
                with self.assertRaises(ConnectionError):
                    capture_session(client, raw, frames, 0, emitted.append)
        rates = [e for e in emitted if e['kind'] == 'bmp_rate']
        self.assertEqual((sum(e['updates'] for e in rates), sum(e['locrib'] for e in rates)), (2, 0))

    def test_mirror_config_only_with_deferred_decode(self):
        from benchmark_topology import router_config
        from experiment import bmp_mirror_enabled
        leaves = {'leaf1': dict(lo='10.0.0.1', l2vni=1000)}
        config = router_config('leaf1', leaves, {'spine1': '10.0.0.101'}, bmp=True, mirror=True)
        self.assertIn('  bmp mirror\n', config)
        self.assertIn(' bmp mirror buffer-limit 67108864\n', config)
        self.assertNotIn('bmp mirror', router_config('leaf1', leaves, {'spine1': '10.0.0.101'}, bmp=True))
        saved = {k: os.environ.pop(k, None) for k in ('CAPSTONE_DEFER_BMP', 'CAPSTONE_NO_MIRROR')}
        try:
            self.assertFalse(bmp_mirror_enabled())
            os.environ['CAPSTONE_DEFER_BMP'] = '1'
            self.assertTrue(bmp_mirror_enabled())
            os.environ['CAPSTONE_NO_MIRROR'] = '1'
            self.assertFalse(bmp_mirror_enabled())
        finally:
            for key, value in saved.items():
                os.environ.pop(key, None)
                if value is not None:
                    os.environ[key] = value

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

    def test_deferred_bmp_withdrawal_uses_leaf_at_route_time(self):
        # Deferred BMP arrives after every move; the robot is back home by then,
        # but the withdrawal happened when it had left that leaf.
        self.meta['hosts'] = [dict(host='robot2', home_leaf='leaf1')]
        self.meta['vteps']['leaf1'] = '10.0.0.1'
        self.a = Assessment(self.meta)
        self.event('move', 2, host='robot2', move_id=1, phase='started', old_leaf='leaf1', new_leaf='leaf2')
        self.event('move', 4, host='robot2', move_id=2, phase='started', old_leaf='leaf2', new_leaf='leaf1')
        self.route(1, 'advertise', 'leaf1', '10.0.0.1')
        self.route(2.1, 'withdraw', 'leaf1')
        self.assertEqual(self.a.summary()['unexplained_withdrawals'], 0)
        self.route(4.5, 'advertise', 'leaf1', '10.0.0.1')
        self.route(5, 'withdraw', 'leaf1')
        self.assertEqual(self.a.summary()['unexplained_withdrawals'], 1)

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

    def test_planes_validation(self):
        self.assertEqual(Experiment.parse(dict(leaves=8, spines=4)).planes, 1)
        for bad in (dict(leaves=8, spines=4, planes=3), dict(leaves=8, spines=3, planes=2),
                    dict(leaves=4, spines=4, planes=4), dict(leaves=8, spines=4, planes=21),
                    dict(leaves=8, spines=4, planes=2, mobility='namespace')):
            with self.assertRaises(ValueError, msg=bad):
                Experiment.parse(dict(robots=8, active=8, **bad))
        Experiment.parse(dict(robots=4, active=4, leaves=40, spines=20, planes=20))

    def test_planes_layout(self):
        from benchmark_topology import plane_peers, spine_plane
        settings = Experiment.parse(dict(robots=8, active=8, leaves=8, spines=4, planes=2))
        leaves = leaves_for(settings)
        spines = {f'spine{i}': f'10.0.0.{100 + i}' for i in range(1, 5)}
        # leaf1-4 plane 0, leaf5-8 plane 1, then one controller leaf per plane
        self.assertEqual([leaves[f'leaf{n}']['plane'] for n in range(1, 11)], [0, 0, 0, 0, 1, 1, 1, 1, 0, 1])
        self.assertEqual([leaves[l]['l2vni'] for l in ('leaf9', 'leaf10')], [2000, 2000])
        self.assertIn('controller', leaves['leaf9']['hosts'])
        self.assertEqual(leaves['leaf10'].get('legs'), ['controller'])
        # robots alternate planes and start on a leaf of their own plane
        for leaf, spec in leaves.items():
            for host in spec['hosts']:
                if host.startswith('robot'):
                    self.assertEqual(spec['plane'], (int(host[5:]) - 1) % 2)
        self.assertEqual(plane_peers('leaf1', leaves, spines), ['spine1', 'spine2'])
        self.assertEqual(plane_peers('leaf10', leaves, spines), ['spine3', 'spine4'])
        self.assertEqual(plane_peers('spine3', leaves, spines), ['leaf5', 'leaf6', 'leaf7', 'leaf8', 'leaf10'])
        self.assertEqual([spine_plane(s, 4, 2) for s in spines], [0, 0, 1, 1])
        config = router_config('leaf6', leaves, spines)
        self.assertIn('neighbor eth-spine3 interface', config)
        self.assertNotIn('eth-spine1', config)
        self.assertIn('route-target import 1000:2', config)
        self.assertIn('route-target export 500:2', config)
        self.assertNotIn('1000:1000', config)

    def test_anchor_scoping_filters_robot_routes_at_spines(self):
        from benchmark_topology import anchor_leaves
        settings = Experiment.parse(dict(robots=8, active=8, leaves=8, spines=4, planes=2))
        leaves = leaves_for(settings)
        spines = {f'spine{i}': f'10.0.0.{100 + i}' for i in range(1, 5)}
        self.assertEqual(anchor_leaves(leaves), {0: 'leaf9', 1: 'leaf10'})
        self.assertNotIn('ANCHORS-ONLY', router_config('spine3', leaves, spines))
        os.environ['CAPSTONE_ANCHOR'] = '1'
        try:
            config = router_config('spine3', leaves, spines)
            leaf_config = router_config('leaf6', leaves, spines)
        finally:
            del os.environ['CAPSTONE_ANCHOR']
        # spine3 is plane 1: its robot leaves export 1000:2, which only that plane's anchor gets.
        self.assertIn('permit rt 1000:2', config)
        self.assertTrue(config.startswith('frr defaults datacenter'))
        for leaf in ('leaf5', 'leaf6', 'leaf7', 'leaf8'):
            self.assertIn(f'neighbor eth-{leaf} route-map ANCHORS-ONLY out', config)
        self.assertNotIn('eth-leaf10 route-map', config)
        self.assertNotIn('eth-leaf1 ', config)
        self.assertNotIn('ANCHORS-ONLY', leaf_config)  # leaves are configured as without anchors

    def test_anchor_groups_share_every_spine(self):
        from benchmark_topology import anchor_leaves, robot_vnis
        os.environ['CAPSTONE_ANCHOR_GROUPS'] = '2'
        try:
            settings = Experiment.parse(dict(robots=4, active=4, leaves=4, spines=2))
            leaves = leaves_for(settings)
            spines = {'spine1': '10.0.0.101', 'spine2': '10.0.0.102'}
            spine = router_config('spine2', leaves, spines)
            leaf = router_config('leaf1', leaves, spines)
            with self.assertRaises(RuntimeError):
                leaves_for(Experiment.parse(dict(robots=4, active=4, leaves=4, spines=2, planes=2)))
        finally:
            del os.environ['CAPSTONE_ANCHOR_GROUPS']
        self.assertEqual(anchor_leaves(leaves), {0: 'leaf5', 1: 'leaf6'})
        self.assertEqual(robot_vnis(leaves['leaf3']), [1000, 1001])
        self.assertEqual((leaves['leaf6']['l2vni'], leaves['leaf6']['svi']), (2001, '20.0.1.1/24'))
        # one fabric: every spine peers with every leaf
        for name in ('leaf1', 'leaf4', 'leaf5', 'leaf6'):
            self.assertIn(f'neighbor eth-{name} interface', spine)
        self.assertIn('neighbor eth-leaf2 route-map ANCHORS-ONLY out', spine)
        self.assertIn('neighbor eth-leaf5 route-map GROUP0-ONLY out', spine)
        self.assertIn('neighbor eth-leaf6 route-map GROUP1-ONLY out', spine)
        self.assertIn('NOT-GROUP0 seq 5 permit rt 1001:1001', spine)
        self.assertIn('NOT-GROUP1 seq 5 permit rt 1000:1000', spine)
        self.assertIn('route-target export 1001:1001', leaf)

    def test_anchor_route_server_and_mac_only_drop(self):
        env = dict(CAPSTONE_ANCHOR_GROUPS='2', CAPSTONE_ANCHOR_RS='1', CAPSTONE_DROP_MAC_ONLY='1')
        os.environ.update(env)
        try:
            leaves = leaves_for(Experiment.parse(dict(robots=4, active=4, leaves=8, spines=2)))
            spines = {'spine1': '10.0.0.101', 'spine2': '10.0.0.102'}
            leaf, anchor, spine = (router_config(n, leaves, spines) for n in ('leaf1', 'leaf10', 'spine1'))
        finally:
            for k in env:
                del os.environ[k]
        evpn = lambda c: c[c.index('address-family l2vpn evpn'):]
        # spines carry no EVPN; robot leaves peer with both anchors by loopback, one route-map each
        self.assertNotIn('activate', evpn(spine).split('exit-address-family')[0])
        self.assertIn('neighbor 10.0.0.9 ebgp-multihop', leaf)
        self.assertIn('neighbor 10.0.0.10 route-map OUT1 out', leaf)
        self.assertIn('NOT-GROUP1 seq 5 permit rt 1000:1000', leaf)
        self.assertIn(' match ip address prefix-list ANY-HOST', leaf)
        self.assertIn('route-map OUT1 deny 20', leaf)
        self.assertNotIn('neighbor fabric activate', evpn(leaf).split('exit-address-family')[0])
        # the anchor peers with all 8 robot leaves and sends them no robot routes
        self.assertEqual(sum(f'neighbor 10.0.0.{n} route-map ANCHORS-ONLY out' in anchor for n in range(1, 9)), 8)

    def test_anchor_groups_expectations(self):
        import injected_churn as ic
        ic._ANCHORS.clear(); ic._ANCHORS.update({0: 'leaf5', 1: 'leaf6'}); ic._GROUPS[0] = 2
        try:
            self.assertEqual([ic._group(i) for i in range(4)], [0, 1, 0, 1])
            self.assertEqual(ic._bridges(), ['br1000', 'br1001'])
            self.assertEqual(sorted(ic._by_group([0, 1, 2])), [0, 1])
        finally:
            ic._ANCHORS.clear(); ic._GROUPS[0] = 1

    def test_anchor_expectations(self):
        import injected_churn as ic
        ic._PLANE.clear(); ic._ANCHORS.clear()
        ic._PLANE.update({'leaf1': 0, 'leaf2': 0, 'leaf3': 1, 'leaf4': 1})
        try:
            self.assertTrue(ic._knows('leaf2', 'leaf1'))
            self.assertFalse(ic._knows('leaf3', 'leaf1'))
            ic._ANCHORS.update({0: 'leaf5', 1: 'leaf6'})
            self.assertTrue(ic._knows('leaf1', 'leaf1'))
            self.assertFalse(ic._knows('leaf2', 'leaf1'))
        finally:
            ic._PLANE.clear(); ic._ANCHORS.clear()

    def test_injected_moves_stay_in_plane(self):
        import random
        import injected_churn as ic
        leaves = [f'leaf{n}' for n in range(1, 9)]
        ic._PLANE.clear()
        ic._PLANE.update({leaf: n // 4 for n, leaf in enumerate(leaves)})
        try:
            placement = {i: leaves[i % 8] for i in range(200)}
            start = {i: ic._PLANE[leaf] for i, leaf in placement.items()}
            rng = random.Random(1)
            for _ in range(20):
                for i in rng.sample(range(200), 150):
                    ring = [leaf for leaf in leaves if ic._same_plane(leaf, placement[i])]
                    placement[i] = rng.choice([leaf for leaf in ring if leaf != placement[i]])
            self.assertTrue(all(ic._PLANE[leaf] == start[i] for i, leaf in placement.items()))
        finally:
            ic._PLANE.clear()

    def test_plane_scenarios(self):
        from benchmark_topology import check_scenarios_for_planes
        check_scenarios_for_planes([], 1)
        check_scenarios_for_planes(['flap', 'reset'], 1)
        check_scenarios_for_planes(['plane-down'], 2)
        with self.assertRaises(RuntimeError):
            check_scenarios_for_planes(['plane-down'], 1)
        with self.assertRaises(RuntimeError):
            check_scenarios_for_planes(['plane-down', 'reset'], 2)
        with self.assertRaises(RuntimeError):
            check_scenarios_for_planes(['flap'], 4)

    def test_next_in_plane(self):
        import injected_churn as ic
        planes = {0: ['leaf1', 'leaf2', 'leaf3'], 1: ['leaf4', 'leaf5']}
        ic._PLANE.clear()
        ic._PLANE.update({leaf: p for p, ring in planes.items() for leaf in ring})
        try:
            placement = {0: 'leaf1', 1: 'leaf3', 2: 'leaf4', 3: 'leaf5'}
            ic.next_in_plane(placement, planes)
            self.assertEqual(placement, {0: 'leaf2', 1: 'leaf1', 2: 'leaf5', 3: 'leaf4'})
        finally:
            ic._PLANE.clear()


if __name__ == '__main__':
    unittest.main()
