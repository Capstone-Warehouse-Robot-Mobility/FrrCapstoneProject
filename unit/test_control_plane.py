import copy
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from control_plane import analyze

class ControlPlaneTests(unittest.TestCase):
    def setUp(self):
        self.meta = dict(hosts=[dict(host='r',mac='aa',ip='1.1.1.1')], observers=['a','b'], vteps={'a':'10.0.0.1','b':'10.0.0.2'})
        self.records = []
        self.route(.1, 'a', 'old', '10.0.0.1')
        self.add('move',1,phase='started',move_id=1,old_leaf='a',new_leaf='b')
        self.add('move',1.1,phase='attached',move_id=1)
    def add(self, kind, t, **kw):
        self.records.append(dict(kind=kind,elapsed=t,host='r',**kw))
    def route(self,t,observer,rd='new',nh='10.0.0.2',**kw):
        values=dict(source='bmp',operation='advertise',observer=observer,rd=rd,mac='aa',ip='1.1.1.1',next_hop=nh)
        values.update(kw)
        self.add('rt2',t,**values)
    def result(self): return analyze(self.meta,self.records)
    def test_exact_identity_and_order(self):
        self.route(1.2,'b',ip=None)
        self.route(1.3,'a')
        self.assertEqual(self.result()['metric']['measured'],0)
        self.route(1.25,'b')
        self.records.reverse()
        self.assertAlmostEqual(self.result()['metric']['p95_ms'],50)
    def test_sequence_mismatch_is_unknown(self):
        self.route(1.2,'b',mobility_sequence=1)
        self.route(1.3,'a',mobility_sequence=2)
        self.assertEqual(self.result()['metric']['measured'],0)
    def test_full_convergence_requires_old_withdrawal_and_state(self):
        self.route(1.2,'b'); self.route(1.3,'a')
        self.assertIsNone(self.result()['moves'][0]['convergence_ms'])
        self.route(1.4,'a','old','10.0.0.1',operation='withdraw')
        self.assertAlmostEqual(self.result()['moves'][0]['convergence_ms'],300)
        self.assertEqual(self.result()['full_convergence']['measured'],0)
        self.add('state',1.5,source='mac',observer='a',sample_started_elapsed=1.45,state={'type':'remote','remoteVtep':'10.0.0.2'})
        self.add('state',1.6,source='mac',observer='b',sample_started_elapsed=1.55,state={'type':'local'})
        for observer, local, nh in [('a',False,['10.0.0.2']),('b',True,[])]:
            self.add('state',1.6,source='bestpath',observer=observer,state=dict(local=local,nexthops=nh))
        self.assertAlmostEqual(self.result()['full_convergence']['p95_ms'],500)
    def test_gap_invalidates_and_missing_stays_in_denominator(self):
        self.route(1.2,'b');self.route(1.3,'a')
        self.add('health',1.4,source='bmp',status='gap')
        q=self.result()
        self.assertEqual(q['metric']['unavailable'],1)
        self.assertEqual(q['thresholds'][0],dict(ms=100,count=0,expected=1))
    def test_next_move_censors_old_observations(self):
        self.route(1.2,'b')
        self.add('move',1.25,phase='started',move_id=2,old_leaf='b',new_leaf='a')
        self.route(1.3,'a')
        self.assertEqual(self.result()['metric']['measured'],0)
    def test_negative_delay_is_unknown(self):
        self.route(1.2,'a');self.route(1.3,'b')
        self.assertEqual(self.result()['metric']['measured'],0)

class BestpathTests(unittest.TestCase):
    def test_only_overall_selected_path_qualifies(self):
        from evpn_monitor import selected_bgp
        raw={'paths':[[{'bestpath':{'overall':True}, 'sourced':False, 'nexthops':[{'ip':'10.0.0.2'}]}], [{'bestpath':{'bestpathFromAs':1},'sourced':True}]]}
        self.assertEqual(selected_bgp(raw),dict(availability='available',local=False,nexthops=['10.0.0.2']))
        self.assertEqual(selected_bgp({'paths':[]})['availability'],'unknown')

class LogTests(unittest.TestCase):
    def test_requires_precise_timestamp_and_explicit_eviction(self):
        import tempfile
        from log_crosscheck import crosscheck
        import datetime
        with tempfile.TemporaryDirectory() as name:
            directory=Path(name)
            meta=dict(observers=['a'],hosts=[dict(host='r',mac='aa',ip='1.1.1.1')], log_utc_offset_seconds=0,started_utc=datetime.datetime(2026,1,1,tzinfo=datetime.timezone.utc).timestamp())
            moves=[dict(host='r',old_leaf='a',start=1,old_withdrawn=1.5)]
            (directory/'a.bgpd.log').write_text('2026/01/01 00:00:01.250 evicting local evpn prefix aa 1.1.1.1 as remote won\n')
            self.assertEqual(crosscheck(directory,meta,moves)['p95_ms'],250)
            (directory/'a.bgpd.log').write_text('2026/01/01 00:00:01 update aa 1.1.1.1\n')
            self.assertEqual(crosscheck(directory,meta,moves)['status'],'unavailable')

class SchedulerTests(unittest.TestCase):
    def test_busy_robot_does_not_block_other_robot(self):
        import time
        from experiment import Experiment, run_schedule
        settings=Experiment(robots=2,active=2,cycles=2,interval=.1,pattern='staggered')
        slow=list(settings.schedule(['a','b']))[0][1]
        starts={}
        finishes={}
        def move(host,move_id,due):
            starts[move_id]=time.monotonic()
            if host==slow: time.sleep(.3)
            finishes[move_id]=time.monotonic()
        run_schedule(settings,['a','b'],move,lambda *a,**k:None)
        self.assertLess(starts[4],finishes[1])
        self.assertGreaterEqual(starts[3],finishes[1])
