"""The graphs must label missing evidence and reflect each stage of a move."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from router_observer import bgp_socket_queues, parse_dplane, thread_percentages, thread_ticks, thread_waits
from experiment_results import Assessment
from timeseries import TimeseriesStore, build, load_curve_point
import os


class Journal:
    def __init__(self, profile='bmp_fdb'):
        self.meta = dict(run_id='0123456789ab', observers=['leaf1', 'leaf2', 'leaf3'],
                         vteps=dict(leaf1='10.0.0.1', leaf2='10.0.0.2', leaf3='10.0.0.3'),
                         hosts=[dict(host='robot1', mac='02:00:00:00:00:01', ip='45.0.1.1', home_leaf='leaf1')],
                         experiment=dict(profile=profile, cycles=1, interval=1, active=1, route_budget_ms=250))
        self.records = []

    def add(self, kind, t, **fields):
        self.records.append(dict(kind=kind, elapsed=t, monotonic=t, sequence=len(self.records), **fields))

    def move(self, t=10, sequence=4):
        self.add('experiment', t, phase='started', generator='prewired_links_v1')
        for offset, phase in ((0, 'started'), (.01, 'attached'), (.015, 'announcement_started'), (.02, 'stimulus_sent'),
                              (.45, 'announcement_finished')):
            self.add('move', t + offset, host='robot1', move_id=1, phase=phase, old_leaf='leaf1', new_leaf='leaf2')
        route = dict(source='bmp', operation='advertise', host='robot1', mac='02:00:00:00:00:01', ip='45.0.1.1',
                     next_hop='10.0.0.2', pipeline_lag_ms=5)
        for observer, offset in (('leaf1', .15), ('leaf3', .18)):
            self.add('rt2', t + offset, observer=observer, **dict(route, ip=None))
        self.add('rt2', t + .1, observer='leaf2', mobility_sequence=sequence, **route)
        self.add('rt2', t + .2, observer='leaf1', **route)
        self.add('rt2', t + .3, observer='leaf3', **route)
        for observer, offset in (('leaf1', .22), ('leaf3', .25)):
            self.add('fdb', t + offset, observer=observer, operation='update', baseline=False,
                     mac='02:00:00:00:00:01', remote_vtep='10.0.0.2')
        self.add('experiment', t + 1, phase='recovery')
        self.add('experiment', t + 3, phase='ended')


class BuildTests(unittest.TestCase):
    def test_tracks_a_move_through_each_stage(self):
        journal = Journal()
        journal.move()
        view = build(journal.meta, journal.records)
        waiting = view['series']['in_progress']
        self.assertTrue(all(waiting[k][0] > 0 for k in ('advertised', 'routes', 'fdb')))
        self.assertEqual([waiting[k][-1] for k in ('advertised', 'routes', 'fdb')], [0, 0, 0])
        self.assertEqual(view['series']['route_delay'][0], 160.0)
        self.assertEqual(view['series']['fdb_delay'][0], 230.0)
        self.assertEqual(view['series']['disagreement'][0], 30.0)
        self.assertEqual(view['series']['mac_moves']['with_sequence'][0], 1)
        self.assertEqual(view['time'][0], 0)
        self.assertEqual(view['workload'], [0, 1])

    def test_mirrored_updates_and_cpu_per_move(self):
        journal = Journal()
        journal.meta['bmp_mirror'] = True
        rx = dict(host='robot1', mac='02:00:00:00:00:01', source='bmp_mirror', epoch=0)
        journal.add('update_rx', 4, observer='leaf1', operation='advertise', message=1, **rx)  # before workload
        journal.move()
        journal.add('update_rx', 10.12, observer='spine1', operation='advertise', message=3, **rx)
        journal.add('update_rx', 10.12, observer='spine1', operation='advertise', message=3, **dict(rx, ip='45.0.1.1'))
        journal.add('update_rx', 10.14, observer='leaf1', operation='withdraw', message=6, **rx)
        for observer, percent in (('leaf1', 50), ('leaf2', 20)):
            journal.add('resource', 10, observer=observer, process='bgpd', cpu_percent=0)
            journal.add('resource', 11, observer=observer, process='bgpd', cpu_percent=percent)
        view = build(journal.meta, sorted(journal.records, key=lambda r: r['elapsed']))
        per_move = view['series']['updates_per_move']
        # Two routes in one UPDATE: two advertisements, one message; plus one withdrawal message.
        self.assertEqual((per_move['advertisements'][0], per_move['withdrawals'][0], per_move['messages'][0]), (2, 1, 2))
        self.assertEqual(view['series']['bgpd_cpu_ms_per_move'][0], 700.0)
        rates = view['series']['messages_per_second']
        self.assertEqual((rates['rt2_advertisements'][0], rates['rt2_withdrawals'][0]), (2, 1))
        self.assertIsNone(rates['live_updates'])
        journal.add('bmp_rate', 10.5, observer='spine1', updates=6, locrib=0)
        journal.add('bmp_rate', 10.6, observer='leaf1', updates=3, locrib=2)
        live = build(journal.meta, sorted(journal.records, key=lambda r: r['elapsed']))['series']['messages_per_second']
        self.assertEqual((live['live_updates'][0], live['live_locrib'][0]), (9, 2))
        assessment = Assessment(journal.meta)
        for record in sorted(journal.records, key=lambda r: r['elapsed']):
            assessment.ingest(record)
        summary = assessment.summary()
        self.assertEqual((summary['mirror_ads_per_move'], summary['mirror_withdrawals_per_move'],
                          summary['mirror_messages_per_move']), (2, 1, 2))
        self.assertEqual(summary['bgpd_cpu_ms_per_move'], 700.0)

    def test_deferred_run_is_not_ended_until_decode_finishes(self):
        journal = Journal()
        journal.meta['bmp_deferred'] = True
        journal.add('experiment', 9, phase='started', generator='prewired_links_v1')
        journal.add('move', 9.1, host='robot1', move_id=1, phase='started', old_leaf='leaf1', new_leaf='leaf2')
        journal.add('move', 9.5, host='robot1', move_id=1, phase='announcement_finished')
        journal.add('experiment', 12, phase='ended')
        a = Assessment(journal.meta)
        for record in journal.records:
            a.ingest(record)
        pending = a.summary()
        # Routes are decoded later: no false "no BMP routes" alarm yet, and the page keeps polling.
        self.assertFalse(pending['ended'])
        self.assertNotEqual(pending['bmp_reliable'], False)
        a.ingest(dict(kind='health', elapsed=15, status='ended', detail='Run finished'))
        self.assertTrue(a.summary()['ended'])

    def test_cpu_wait_is_its_own_series(self):
        journal = Journal()
        journal.move()
        journal.add('thread_cpu', 10.5, observer='leaf1', process='bgpd', threads={'bgpd': 30}, waits={'bgpd': 12.5})
        journal.add('thread_cpu', 10.6, observer='leaf2', process='bgpd', threads={'bgpd': 10}, waits={'bgpd': 40})
        series = build(journal.meta, sorted(journal.records, key=lambda r: r['elapsed']))['series']
        self.assertEqual(series['cpu']['lines']['bgpd'][0], 30)
        # Busiest-router convention, applied separately: the most-starved router may differ.
        self.assertEqual(series['cpu_wait']['lines']['bgpd'][0], 40)

    def test_thread_waits_reads_this_process(self):
        waits = thread_waits(os.getpid())
        self.assertTrue(waits)
        self.assertTrue(all(value >= 0 for value in waits.values()))

    def test_incomplete_move_does_not_count_as_finished(self):
        journal = Journal()
        journal.move()
        journal.records = [r for r in journal.records if not (r['kind'] == 'fdb' and r['observer'] == 'leaf3')]
        self.assertEqual(build(journal.meta, journal.records)['series']['in_progress']['fdb'][-1], 1)

    def test_uncollected_data_is_absent_not_zero(self):
        journal = Journal('bmp')
        journal.move()
        journal.records = [r for r in journal.records if r['kind'] != 'fdb']
        series = build(journal.meta, journal.records)['series']
        for name in ('fdb_delay', 'disagreement', 'cpu', 'bgp_queue', 'dplane_queue'):
            self.assertNotIn(name, series)
        self.assertNotIn('fdb', series['in_progress'])

    def test_empty_bin_is_none_not_zero(self):
        journal = Journal()
        journal.move()
        self.assertIsNone(build(journal.meta, journal.records)['series']['route_delay'][-1])

    def test_thread_cpu_keeps_worst_router_and_falls_back_to_process(self):
        journal = Journal()
        journal.move()
        journal.add('resource', 10.5, process='bgpd', cpu_percent=9)
        fallback = build(journal.meta, journal.records)['series']['cpu']
        self.assertEqual((fallback['kind'], fallback['lines']['bgpd'][0]), ('process', 9))
        journal.add('thread_cpu', 10.5, process='bgpd', threads=dict(bgpd=20, bgpd_io=70))
        journal.add('thread_cpu', 10.6, process='bgpd', threads=dict(bgpd=35))
        cpu = build(journal.meta, journal.records)['series']['cpu']
        self.assertEqual((cpu['kind'], cpu['lines']['bgpd'][0]), ('thread', 35))

    def test_queues_keep_each_bin_maximum(self):
        journal = Journal()
        journal.move()
        journal.add('queues', 10.2, bgp_send_bytes=10, bgp_receive_bytes=5)
        journal.add('queues', 10.4, bgp_send_bytes=2, bgp_receive_bytes=1, dplane_depth=7)
        series = build(journal.meta, journal.records)['series']
        self.assertEqual((series['bgp_queue'][0], series['dplane_queue'][0]), (15, 7))
        self.assertIsNone(series['bgp_queue'][-1])

    def test_trust_passes_clean_run(self):
        journal = Journal()
        journal.move()
        self.assertEqual({c['id']: c['status'] for c in build(journal.meta, journal.records)['trust']},
                         dict(load='pass', observer='pass', mac_moves='pass', gaps='pass'))

    def test_trust_reports_unsequenced_moves(self):
        journal = Journal()
        journal.move(sequence=0)
        trust = {c['id']: c['status'] for c in build(journal.meta, journal.records)['trust']}
        self.assertEqual(trust['mac_moves'], 'fail')

    def test_trust_is_unknown_without_bmp(self):
        journal = Journal('fdb')
        journal.move()
        journal.records = [r for r in journal.records if r['kind'] != 'rt2']
        trust = {c['id']: c['status'] for c in build(journal.meta, journal.records)['trust']}
        self.assertEqual((trust['observer'], trust['mac_moves']), ('unknown', 'unknown'))

    def test_expected_bmp_that_never_arrived_is_a_failure_not_a_pass(self):
        journal = Journal('bmp_fdb')
        journal.move()
        journal.records = [r for r in journal.records if r['kind'] != 'rt2']
        view = build(journal.meta, journal.records)
        trust = {c['id']: c for c in view['trust']}
        self.assertEqual(trust['observer']['status'], 'fail')
        self.assertEqual(trust['mac_moves']['status'], 'unknown')
        self.assertEqual(trust['mac_moves']['detail'], 'No BMP routes received')

    def test_run_before_workload_has_no_series(self):
        journal = Journal()
        self.assertEqual(build(journal.meta, journal.records)['series'], {})


class ProgressTests(unittest.TestCase):
    def test_in_progress_averages_over_each_bin_and_holds_unfinished_moves(self):
        from timeseries import _in_progress
        index = int
        self.assertEqual(_in_progress([0.1, 0.2, 1.5], [0.6, 1.8], 4, 0, 1), [1.3, 1.3, 1, 1])
        self.assertEqual(_in_progress([0.1], [0.1], 2, 0, 1), [0, 0])


class ReliabilityTests(unittest.TestCase):
    def test_lagging_collector_suppresses_false_alarms(self):
        journal = Journal()
        journal.move(sequence=0)
        for record in journal.records:
            if record['kind'] == 'rt2':
                record['pipeline_lag_ms'] = 18000
        assessment = Assessment(journal.meta)
        for record in journal.records:
            assessment.ingest(record)
        summary = assessment.summary()
        self.assertIs(summary['bmp_reliable'], False)
        self.assertIsNone(summary['moves_without_mobility_sequence'])
        self.assertIsNone(summary['moves_without_mac_ip'])
        self.assertIsNone(summary['unexplained_withdrawals'])
        self.assertTrue(any('unreliable' in a['message'] for a in summary['alerts']))
        trust = {c['id']: c['status'] for c in build(journal.meta, journal.records)['trust']}
        self.assertEqual(trust['observer'], 'fail')

    def test_setup_lag_does_not_mark_run_unreliable(self):
        journal = Journal()
        journal.add('rt2', 1, source='bmp', operation='advertise', pipeline_lag_ms=90000)
        journal.move()
        assessment = Assessment(journal.meta)
        for record in journal.records:
            assessment.ingest(record)
        self.assertIs(assessment.summary()['bmp_reliable'], True)


class StoreTests(unittest.TestCase):
    def test_store_rebuilds_when_journal_grows(self):
        journal = Journal()
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'run.json').write_text(json.dumps(journal.meta))
            (path / 'observations.jsonl').write_text('')
            now = [0.0]
            store = TimeseriesStore(clock=lambda: now[0])
            self.assertEqual(store.read(path)['series'], {})
            journal.move()
            lines = [json.dumps(r) + '\n' for r in journal.records]
            with (path / 'observations.jsonl').open('a') as stream:
                stream.write(''.join(lines[:3]) + lines[3][:10])  # last line only partly written
            # A live run is rebuilt at most every MIN_REBUILD_SECONDS, however often it is polled.
            self.assertEqual(store.read(path)['series'], {})
            now[0] += store.MIN_REBUILD_SECONDS
            store.read(path)
            self.assertEqual(len(store.runs[path]['records']), 3)
            with (path / 'observations.jsonl').open('a') as stream:
                stream.write(lines[3][10:] + ''.join(lines[4:]))
            now[0] += store.MIN_REBUILD_SECONDS
            self.assertEqual(store.read(path)['series']['moves_per_second'][0], 1)
            # Only new lines were parsed: every record appears exactly once.
            self.assertEqual(len(store.runs[path]['records']), len(journal.records))
            # A rewritten (truncated) journal starts over.
            (path / 'observations.jsonl').write_text(lines[0])
            now[0] += store.MIN_REBUILD_SECONDS
            store.read(path)
            self.assertEqual(len(store.runs[path]['records']), 1)

    def test_load_point_marks_untrusted_runs(self):
        run = dict(run_id='0123456789ab', ended=True, experiment=dict(robots=8, active=8, leaves=4, profile='bmp'),
                   actual_moves_per_second=8, requested_moves_per_second=8, completed_moves=8,
                   sampled_response_p95_upper_ms=300, moves_without_mobility_sequence=0, bmp_reliable=True,
                   collection_gaps=0)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'results.json').write_text(json.dumps(run))
            (path / 'control_plane.json').write_text(json.dumps(dict(stages=dict(install=dict(p95_ms=120)))))
            point = load_curve_point(path)
            self.assertEqual((point['route_ms'], point['fdb_ms'], point['valid']), (300, 120, True))
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            run['moves_without_mobility_sequence'] = 8
            (path / 'results.json').write_text(json.dumps(run))
            (path / 'control_plane.json').write_text('{}')
            self.assertFalse(load_curve_point(path)['valid'])
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            run['experiment']['profile'] = 'fdb'
            run['moves_without_mobility_sequence'] = None
            run['bmp_reliable'] = None
            (path / 'results.json').write_text(json.dumps(run))
            (path / 'control_plane.json').write_text('{}')
            self.assertTrue(load_curve_point(path)['valid'])

    def test_load_point_counts_rt2_advertisements_per_move(self):
        run = dict(run_id='0123456789ab', ended=True, experiment=dict(robots=8, active=8, leaves=4, profile='bmp_fdb'),
                   actual_moves_per_second=8, requested_moves_per_second=8, completed_moves=3,
                   sampled_response_p95_upper_ms=300, moves_without_mobility_sequence=0, bmp_reliable=True,
                   collection_gaps=0)
        diagnostics = dict(stages=dict(install=dict(p95_ms=120)),
                           moves=[dict(advertisements=4, withdrawals=3),
                                  dict(advertisements=6, withdrawals=5),
                                  dict(advertisements=5, withdrawals=4)])
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'results.json').write_text(json.dumps(run))
            (path / 'control_plane.json').write_text(json.dumps(diagnostics))
            point = load_curve_point(path)
            self.assertEqual(point['rt2_ads'], 15)
            self.assertEqual(point['rt2_withdrawals'], 12)
            self.assertEqual(point['rt2_ads_per_move'], 5.0)
            self.assertEqual(point['rt2_withdrawals_per_move'], 4.0)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            (path / 'results.json').write_text(json.dumps(run))
            (path / 'control_plane.json').write_text(json.dumps(dict(moves=[dict(advertisements=0, withdrawals=0)])))
            point = load_curve_point(path)
            self.assertIsNone(point['rt2_ads_per_move'])
            self.assertIsNone(point['rt2_withdrawals_per_move'])


class ObserverTests(unittest.TestCase):
    def test_bgp_queue_counts_only_established_port_179(self):
        header = 'sl local rem st tx:rx\n'
        table = header + ('0: 0100007F:00B3 0100007F:9000 01 00000010:00000020\n'
                          '1: 0100007F:9000 0100007F:00B3 01 00000001:00000002\n'
                          '2: 0100007F:00B3 00000000:0000 0A 000000FF:000000FF\n'
                          '3: 0100007F:0050 0100007F:9001 01 000000FF:000000FF\n')
        self.assertEqual(bgp_socket_queues(table), (0x11, 0x22))

    def test_parse_dplane_reads_route_queue_only(self):
        output = ('Zebra dataplane:\nRoute updates:            99\nRoute update errors:      2\n'
                  'Route update queue limit: 200\nRoute update queue depth: 7\nRoute update queue max:   30\n'
                  'LSP update errors:        5\n')
        self.assertEqual(parse_dplane(output), dict(dplane_errors=2, dplane_depth=7, dplane_max=30))

    def test_thread_percentages_handle_new_threads_and_time(self):
        self.assertEqual(thread_percentages(dict(a=1), dict(a=1.5, b=9), 1), dict(a=50.0, b=0.0))
        self.assertEqual(thread_percentages(dict(a=1), dict(a=2), 0), {})

    def test_thread_ticks_reads_this_process(self):
        self.assertTrue(thread_ticks(os.getpid()))


if __name__ == '__main__':
    unittest.main()
