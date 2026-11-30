"""
This process serves an HTML UI and relays Topotest events to connected
browser clients in real time.
"""
# Flask primitives:
# - Flask: creates the web application object
# - render_template: renders templates/index.html for the root page
# - request: reads incoming HTTP request payloads (JSON in this case)
# flask_socketio adds WebSocket/event-style messaging on top of Flask.
# standard library logging module used to configure Flask/Werkzeug log output
from flask import Flask, redirect, render_template, request, send_file
from flask_socketio import SocketIO, emit
import logging
import os
import shutil
import subprocess
import threading
import time
import json
from pathlib import Path
import re
import signal
from collections import deque
import sys

# The suite folder (bgp_evpn_capstone/), one level up from ui/.
TEST_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TEST_DIR)
import capstone_paths  # noqa: E402,F401
from experiment import Experiment  # noqa: E402
from benchmark_topology import check_scenarios_for_planes  # noqa: E402
from bmp_report import render_html  # noqa: E402
from performance_view import PerformanceStore  # noqa: E402
from timeseries import TimeseriesStore, load_curve_point  # noqa: E402

# suppress standard Werkzeug request logs to focus on mobility/debug messages
log = logging.getLogger('werkzeug')

# only show ERROR and above from Werkzeug (hide INFO request-per-line logs).
log.setLevel(logging.ERROR)

# create the Flask web app instance.
app = Flask(__name__)

# create a Socket.IO server bound to this Flask app
# `cors_allowed_origins="*"` allows browser clients from any origin to connect
# this is convenient during local development and containerized test runs
socketio = SocketIO(app, cors_allowed_origins="*")

# Topology events kept so browsers that connect late (or refresh) see the graph.
event_history = []

# One bounded cache per run, shared by all browsers. Collectors own FRR queries.
monitor_lock = threading.Lock()
monitor_meta = None
monitor_records = deque(maxlen=4000)
monitor_state = {}
monitor_enabled = True

# Set by the page's move button and collected by the test that owns the topology.
pending_move = None
last_move_poll = 0.0
MOVE_POLL_TIMEOUT_SECONDS = 3
MAX_MOVES = 1000
MAX_MOVE_INTERVAL_SECONDS = 3600

TEST_FILE = os.path.join(TEST_DIR, "test_evpn_capstone.py")
TEST_LOG = "/tmp/visualizer_test.log"


def _fresh_log():
    """Return a (path, file) pair for a fresh log owned by this process user.

    A fixed /tmp path breaks when an earlier run (possibly as root) left a file
    owned by another user: fs.protected_regular refuses to truncate it and the
    sticky bit refuses to unlink it. mkstemp always creates a new file owned by
    the current process user.
    """
    import tempfile
    fd, path = tempfile.mkstemp(prefix="visualizer_test_", suffix=".log", dir="/tmp")
    return path, os.fdopen(fd, "w")
# Time allowed for the test to collect a request and for each move to finish.
TEST_HOLD_MARGIN_SECONDS = 30
MOVE_HOLD_MARGIN_SECONDS = 5
experiment_process = None
experiment_lock = threading.Lock()
experiment_started_utc = None
experiment_settings = None
experiment_stopping = False
performance_store = PerformanceStore()
timeseries_store = TimeseriesStore()


def run_root():
    return Path(os.environ.get('EVPN_MONITOR_OUTPUT', '/tmp/capstone-monitor')).resolve()


def archive_roots():
    extra = os.environ.get('EVPN_MONITOR_ARCHIVES',
        '/tmp/capstone-burst:/tmp/capstone-prewired:/tmp/capstone-lightweight:/tmp/capstone-sweep')
    return list(dict.fromkeys([run_root()] + [Path(p).resolve() for p in extra.split(':') if p]))


def run_directory(run_id):
    if not re.fullmatch(r'[0-9a-f]{12}', run_id):
        return None
    for root in archive_roots():
        path = root / run_id
        if path.resolve().parent == root and path.is_dir():
            return path
    return None


@app.route('/experiments')
def experiments_page():
    return render_template('experiments.html')


@app.route('/experiments/control-plane')
def control_plane_page():
    return render_template('control_plane.html')


@app.route('/experiments/<run_id>/timeseries')
def experiment_timeseries(run_id):
    directory = run_directory(run_id)
    if directory is None:
        return {'error': 'Run not found'}, 404
    try:
        return timeseries_store.read(directory)
    except (OSError, ValueError, KeyError, TypeError):
        return {'error': 'Measurements are not ready yet'}, 409


@app.route('/experiments/load-curve')
def experiment_load_curve():
    points = []
    for root in archive_roots():
        if root.exists():
            for path in root.glob('*/results.json'):
                if path.resolve().parent.parent == root:
                    point = load_curve_point(path.parent)
                    if point:
                        points.append(point)
    return dict(points=points)


@app.route('/experiments/run', methods=['POST'])
def experiment_run():
    global experiment_process, experiment_started_utc, experiment_settings, experiment_stopping
    try:
        settings = Experiment.parse(request.get_json(silent=True))
    except (ValueError, TypeError) as error:
        return {'error': str(error)}, 400
    with experiment_lock:
        if experiment_process and experiment_process.poll() is None or test_is_running():
            return {'error': 'A lab test is running. Wait for it to finish before starting another topology.'}, 409
        env = dict(os.environ, CAPSTONE_EXPERIMENT=json.dumps(settings.as_dict()),
                   MOBILITY_HOLD_SECONDS='0', ENABLE_LIVE_ROUTE_GRAPH='false')
        # The topology is intentionally created afresh for every scale point.
        global TEST_LOG
        test_log_path, stream = _fresh_log()
        TEST_LOG = test_log_path
        experiment_process = subprocess.Popen(['sudo', '-n', '-E', 'pytest', '-s', TEST_FILE],
            cwd=os.path.dirname(TEST_DIR), env=env, stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        experiment_started_utc = time.time()
        experiment_settings = settings.as_dict()
        experiment_stopping = False
    return {'status': 'starting', 'settings': settings.as_dict()}, 202


@app.route('/experiments/summary')
def experiment_summary():
    """Serve the sweep comparison produced by analyze_sweep.py."""
    path = run_root() / 'sweep_summary.json'
    if not path.is_file():
        return {'error': 'No sweep summary yet. Run the sweep runner to compare profiles.'}, 404
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {'error': 'Sweep summary is not readable'}, 500


@app.route('/experiments/runs')
def experiment_runs():
    runs = {}
    for root in archive_roots():
        if not root.exists():
            continue
        for path in root.glob('*/results.json'):
            if path.resolve().parent.parent != root:
                continue
            try:
                run = json.loads(path.read_text())
                runs.setdefault(run['run_id'], run)
            except (OSError, ValueError, KeyError):
                continue
    managed = bool(experiment_process and experiment_process.poll() is None)
    running = managed or test_is_running()
    ordered = sorted(runs.values(), key=lambda r: r.get('started_utc') or 0, reverse=True)[:100]
    return dict(runs=ordered, running=running, managed=managed,
                stopping=experiment_stopping and managed, stopped=experiment_stopping and not managed,
                started_utc=experiment_started_utc, settings=experiment_settings,
                exit_code=experiment_process.returncode if experiment_process else None,
                log_path=TEST_LOG)


# ------------------------------------------------------------ injected churn
# Thousands of hosts are learned straight into the leaves' kernels (see
# injected_churn.py), so the load lands on FRR rather than on the robot harness.
INJECT_ROOT = Path(os.environ.get('EVPN_INJECT_OUTPUT', '/tmp/capstone-inject'))
INJECT_CACHE = Path(os.environ.get('EVPN_INJECT_CACHE', '/tmp/capstone-ui-cache'))
INJECT_SCENARIOS = ('flap', 'move', 'reset', 'dup', 'restart', 'peerdel', 'plane-down')
# Planes runs from this page stay small enough for the lab VM (spines + leaves + one controller leaf per plane).
INJECT_MAX_ROUTERS = 24
INJECT_MIN_MEMORY_KB = 400000
inject_counting = set()


def _mem_available_kb():
    with open('/proc/meminfo') as stream:
        for line in stream:
            if line.startswith('MemAvailable:'):
                return int(line.split()[1])
    return None


def _guard_memory(process):
    """Stop a run before the VM swaps itself into a freeze."""
    global experiment_stopping
    while process.poll() is None:
        available = _mem_available_kb()
        if available is not None and available < INJECT_MIN_MEMORY_KB and not experiment_stopping:
            subprocess.run(['sudo', '-n', '/bin/kill', '-INT', '--', '-' + str(process.pid)], capture_output=True)
            experiment_stopping = True
            (INJECT_CACHE / 'last_stop.txt').write_text('Stopped: only %d kB of memory left' % available)
        time.sleep(2)


@app.route('/injected')
def injected_page():
    return render_template('injected.html')


@app.route('/injected/run', methods=['POST'])
def injected_run():
    global experiment_process, experiment_started_utc, experiment_settings, experiment_stopping, TEST_LOG
    body = request.get_json(silent=True) or {}
    try:
        hosts, waves, spines = int(body.get('hosts', 4000)), int(body.get('waves', 3)), int(body.get('spines', 2))
        leaves, planes = int(body.get('leaves', 4)), int(body.get('planes', 1))
        timeout = float(body.get('timeout', 600))
        scenarios = [str(x) for x in body.get('scenarios', [])]
        counting = bool(body.get('count_routes', True))
    except (TypeError, ValueError):
        return {'error': 'Hosts, waves, spines, leaves, planes and timeout must be numbers.'}, 400
    if not 100 <= hosts <= 16000 or hosts % leaves:
        return {'error': f'Hosts must be between 100 and 16,000 and a multiple of the {leaves} robot leaves.'}, 400
    if not 0 <= waves <= 4:
        return {'error': 'Waves must be 0 to 4; a fifth move of the same host within 180 s would trigger duplicate-address detection.'}, 400
    if not 1 <= spines <= 8 or not 30 <= timeout <= 1800:
        return {'error': 'Spines must be 1 to 8 and the wave timeout 30 to 1,800 s.'}, 400
    if leaves not in (4, 8) or planes not in (1, 2, 4):
        return {'error': 'Leaves must be 4 or 8 and planes 1, 2 or 4.'}, 400
    if spines + leaves + planes > INJECT_MAX_ROUTERS:
        return {'error': f'That is {spines + leaves + planes} routers; keep it to {INJECT_MAX_ROUTERS} or fewer here (campaigns/sustained.sh runs larger fabrics).'}, 400
    if any(x not in INJECT_SCENARIOS for x in scenarios):
        return {'error': 'Unknown scenario. Choose from: ' + ', '.join(INJECT_SCENARIOS)}, 400
    if 'flap' in scenarios and hosts < 200:
        return {'error': 'The flap scenario needs at least 200 hosts.'}, 400
    if 'plane-down' in scenarios and waves < 1:
        return {'error': 'Stopping a plane needs at least one wave first.'}, 400
    try:
        check_scenarios_for_planes(scenarios, planes)
        settings = Experiment.parse(dict(robots=4, active=4, leaves=leaves, spines=spines, planes=planes, cycles=1, interval=10,
                                         recovery=5, pattern='burst', profile='bmp' if counting else 'reference',
                                         capture=False, mobility='prewired'))
    except (RuntimeError, ValueError) as error:  # spines and leaves must split evenly into planes, etc.
        return {'error': str(error)}, 400
    with experiment_lock:
        if experiment_process and experiment_process.poll() is None or test_is_running():
            return {'error': 'A lab test is running. Wait for it to finish before starting another topology.'}, 409
        INJECT_ROOT.mkdir(parents=True, exist_ok=True)
        INJECT_CACHE.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, CAPSTONE_EXPERIMENT=json.dumps(settings.as_dict()), MOBILITY_HOLD_SECONDS='0',
                   ENABLE_LIVE_ROUTE_GRAPH='false', EVPN_MONITOR_OUTPUT=str(INJECT_ROOT),
                   CAPSTONE_INJECT_HOSTS=str(hosts), CAPSTONE_INJECT_WAVES=str(waves),
                   CAPSTONE_INJECT_SCENARIOS=','.join(scenarios), CAPSTONE_INJECT_TIMEOUT=str(timeout))
        if counting:
            # Route counts come from the raw captures afterwards; the full decode would be several GB.
            env.update(CAPSTONE_DEFER_BMP='1', CAPSTONE_SKIP_BMP_DECODE='1')
        test_log_path, stream = _fresh_log()
        TEST_LOG = test_log_path
        experiment_process = subprocess.Popen(['sudo', '-n', '-E', 'pytest', '-s', TEST_FILE],
            cwd=os.path.dirname(TEST_DIR), env=env, stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        experiment_started_utc = time.time()
        experiment_settings = dict(kind='injected', hosts=hosts, waves=waves, spines=spines, leaves=leaves, planes=planes,
                                   scenarios=scenarios, count_routes=counting)
        experiment_stopping = False
        (INJECT_CACHE / 'last_stop.txt').unlink(missing_ok=True)
        threading.Thread(target=_guard_memory, args=(experiment_process,), daemon=True).start()
    return {'status': 'starting', 'settings': experiment_settings}, 202


def _read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _count_routes(run):
    """Count mirrored routes per wave from the raw captures, once, in the background."""
    try:
        from inject_count import main as count
        out = INJECT_CACHE / run.name / 'inject_count.json'
        out.parent.mkdir(parents=True, exist_ok=True)
        count(run, out)
    except Exception as error:  # A broken capture must not take the page down.
        (INJECT_CACHE / run.name).mkdir(parents=True, exist_ok=True)
        (INJECT_CACHE / run.name / 'count_error.txt').write_text(str(error))
    finally:
        inject_counting.discard(run.name)


@app.route('/injected/runs')
def injected_runs():
    managed = bool(experiment_process and experiment_process.poll() is None)
    running = managed or test_is_running()
    runs = []
    if INJECT_ROOT.exists():
        for run in sorted(INJECT_ROOT.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[:60]:
            churn = _read_json(run / 'injected_churn.json') if run.is_dir() else None
            if not churn:
                continue
            for wave in churn.get('waves', []):
                wave.pop('progress', None)
            churn.pop('placement', None)
            meta = _read_json(run / 'run.json') or {}
            counts = _read_json(INJECT_CACHE / run.name / 'inject_count.json') or _read_json(run / 'inject_count.json')
            has_capture = any(run.glob('*.bmp'))
            # Only a run created after the current run started is the one in progress.
            latest = running and runs == [] and run.stat().st_ctime >= (experiment_started_utc or 0) - 5
            if counts is None and has_capture and not latest and run.name not in inject_counting:
                if not (INJECT_CACHE / run.name / 'count_error.txt').exists():
                    inject_counting.add(run.name)
                    threading.Thread(target=_count_routes, args=(run,), daemon=True).start()
            runs.append(dict(run_id=run.name, started=run.stat().st_ctime, experiment=meta.get('experiment', {}),
                             churn=churn, scenarios=_read_json(run / 'scenarios.json'), counts=counts,
                             counting=run.name in inject_counting, has_capture=has_capture, in_progress=latest))
    stop_note = (INJECT_CACHE / 'last_stop.txt').read_text() if (INJECT_CACHE / 'last_stop.txt').exists() else None
    return dict(runs=runs, running=running, managed=managed, stopping=experiment_stopping and managed,
                settings=experiment_settings, started_utc=experiment_started_utc,
                exit_code=experiment_process.returncode if experiment_process else None,
                memory_available_kb=_mem_available_kb(), stop_note=stop_note)


# ----------------------------------------------------------------- bgp faults
# One page that shows, for each bgpd fault scenario of an injected run, which
# routers still hold wrong routes after the fabric has settled. It reads the
# audit.json that bgp_audit.py saved beside every table dump; nothing is
# recomputed here.
BGP_FAULT_INFO = {
    'softin-spines': ('Soft inbound clear on both spines', 'clear bgp l2vpn evpn * soft in'),
    'softin-leaf': ('Soft inbound clear on leaf2', 'clear bgp l2vpn evpn * soft in'),
    'softin-one': ('Soft inbound clear for one neighbor on spine1', 'clear bgp l2vpn evpn eth-leaf1 soft in'),
    'softreconf-on': ('Turn on soft-reconfiguration inbound on both spines', 'neighbor fabric soft-reconfiguration inbound'),
    'softout-spines': ('Soft outbound clear on both spines', 'clear bgp l2vpn evpn * soft out'),
    'zebra-kill': ('Restart zebra on leaf2 (bgpd keeps running)', 'kill zebra, start it again 7 s later'),
    'leaf-kill': ('Restart bgpd on leaf2', 'kill bgpd, start it again 20 s later'),
    'spine-kill': ('Restart bgpd on spine1', 'kill bgpd, start it again 20 s later'),
    'peer-flap': ('Shut one spine session on leaf2 for 10 s', 'neighbor eth-spine1 shutdown'),
    'none': ('No fault (plain move, for comparison)', 'none'),
}
# Faults that were run from the command line; shown in results but not offered in the run controls.
BGP_FAULT_OTHER = {
    'l3vni-readd': ('Remove and re-add the L3 VNI on leaf2', 'no vni 500 / vni 500'),
    'maxpaths': ('Change maximum-paths on leaf2', 'maximum-paths 1'),
    'maxprefix': ('Hit a maximum-prefix limit on leaf2', 'neighbor fabric maximum-prefix'),
    'peer-rmap': ('Add and remove an outbound route-map on one neighbor', 'neighbor eth-spine1 route-map ... out'),
    'reload': ('frr-reload.py with an unchanged configuration', 'frr-reload.py --reload'),
    'vtep-unreach': ("Withdraw leaf2's VTEP address from the underlay for 10 s", 'no network 10.0.0.2/32'),
    'softin-leaves': ('Soft inbound clear on leaves 1 to 4', 'clear bgp l2vpn evpn * soft in'),
    'soft-spines': ('Soft clear (in and out) on both spines', 'clear bgp l2vpn evpn * soft'),
    'soft-leaf': ('Soft clear (in and out) on leaf2', 'clear bgp l2vpn evpn * soft'),
    'bgp-shutdown': ('bgp shutdown on leaf2 for 10 s', 'bgp shutdown'),
    'rd-change': ("Change the VNI's route distinguisher and change it back", 'rd ...'),
    'adv-ipv4-readd': ('Remove and re-add advertise ipv4 unicast in the tenant VRF', 'no advertise ipv4 unicast'),
    'evpn-deactivate': ('Deactivate the EVPN address family on leaf2 for 5 s', 'no neighbor fabric activate'),
}
BGP_PROBLEM_TEXT = {
    'stale_route_from_old_leaf': 'BGP still has a route to a leaf the host has left',
    'stale_route_still_originated_here': 'Leaf still advertises a host that has left it',
    'route_missing': 'BGP has no route for the host',
    'wrong_next_hop': 'BGP route points at the wrong leaf',
    'no_best_path': 'BGP has the route but no best path',
    'vrf_route_missing': 'Tenant VRF has no route for the host (bgpd)',
    'vrf_route_wrong_vtep': 'Tenant VRF route points at a wrong or extra leaf (bgpd)',
    'vrf_remote_path_for_local_host': 'Home leaf holds a remote path for its own host (bgpd)',
    'rib_route_missing': 'Routing table has no route for the host (zebra)',
    'rib_route_wrong_vtep': 'Routing table route points at a wrong or extra leaf (zebra)',
    'rib_remote_route_for_local_host': 'Home leaf routes its own host to another leaf (zebra)',
    'sequence_differs_between_routers': 'Routers disagree on the host\'s move counter',
}


_bgp_check_cache = {}


def _bgp_checks(run):
    """Cached for runs that finished more than two minutes ago; those no longer change."""
    if run.name in _bgp_check_cache:
        return _bgp_check_cache[run.name]
    checks = _bgp_checks_read(run)
    marker = run / 'scenarios.json'
    if marker.exists() and time.time() - marker.stat().st_mtime > 120:
        _bgp_check_cache[run.name] = checks
    return checks


def _bgp_checks_read(run):
    """One entry per fault scenario of a run: per-router problem counts right after
    convergence (dump "a") and 45 s later (dump "b")."""
    scenarios = _read_json(run / 'scenarios.json') or {}
    names = list(scenarios)
    checks = []
    for dump in sorted(run.glob('bgpdump-*-a')):
        match = re.fullmatch(r'bgpdump-(\d+)-(.+)-a', dump.name)
        first = _read_json(dump / 'audit.json')
        if not match or first is None:
            continue
        later = _read_json(dump.with_name(dump.name[:-1] + 'b') / 'audit.json')
        index = int(match.group(1))
        record = scenarios.get(names[index]) if index < len(names) else None
        record = record if isinstance(record, dict) else {}
        fault = record.get('fault') or match.group(2)
        label, command = BGP_FAULT_INFO.get(fault) or BGP_FAULT_OTHER.get(fault, (fault, ''))
        final = later or first
        per_router = {}
        for kind, counts in final.get('counts', {}).items():
            for router, n in counts.items():
                per_router[router] = per_router.get(router, 0) + n
        checks.append(dict(
            name=names[index] if index < len(names) else match.group(2), fault=fault, label=label, command=command,
            on=record.get('on', []), hosts=final.get('hosts'), routers=final.get('routers', []),
            counts=final.get('counts', {}), counts_first=first.get('counts', {}), has_later=later is not None,
            per_router=per_router, problems=final.get('problems', 0),
            examples={k: v[:2] for k, v in final.get('examples', {}).items()},
            fault_at_s=record.get('fault_at_s'), kernel_correct_s=record.get('kernel_correct_s'),
            session_drops=sum((record.get('session_drops') or {}).values()),
            updates=sum((record.get('updates_received') or {}).values()) or None,
            bgpd_cpu_s=round(sum((record.get('bgpd_cpu_s') or {}).values()), 1) or None))
    return checks


@app.route('/bgp-faults')
def bgp_faults_page():
    return render_template('bgp_faults.html')


@app.route('/bgp-faults/runs')
def bgp_faults_runs():
    managed = bool(experiment_process and experiment_process.poll() is None)
    running = managed or test_is_running()
    runs = []
    if INJECT_ROOT.exists():
        for run in sorted((p for p in INJECT_ROOT.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)[:80]:
            checks = _bgp_checks(run)
            if not checks:
                continue
            meta = _read_json(run / 'run.json') or {}
            runs.append(dict(run_id=run.name, started=run.stat().st_ctime, hosts=checks[0]['hosts'],
                             spines=(meta.get('experiment') or {}).get('spines'), checks=checks))
    return dict(runs=runs, running=running, managed=managed, stopping=experiment_stopping and managed,
                settings=experiment_settings, memory_available_kb=_mem_available_kb(),
                faults=[dict(id=k, label=v[0], command=v[1]) for k, v in BGP_FAULT_INFO.items()],
                problem_text=BGP_PROBLEM_TEXT)


@app.route('/bgp-faults/overview')
def bgp_faults_overview():
    """Figures across every saved run. A fault counts as one try per run, and only when it was the
    first thing done to that fabric: a later try would inherit wrong routes left by an earlier one."""
    faults, by_hosts, stalls, splits = {}, {}, [], []
    if INJECT_ROOT.exists():
        for run in sorted(p for p in INJECT_ROOT.iterdir() if p.is_dir()):
            scenarios = _read_json(run / 'scenarios.json') or {}
            meta = _read_json(run / 'run.json') or {}
            spines = (meta.get('experiment') or {}).get('spines')
            hosts = (_read_json(run / 'injected_churn.json') or {}).get('hosts')
            checks = _bgp_checks(run)
            if checks and checks[0]['name'].startswith('bgp:'):
                first = checks[0]
                row = faults.setdefault(first['fault'], dict(fault=first['fault'], label=first['label'], tries=0, hits=0, worst=0, runs=[]))
                row['tries'] += 1; row['hits'] += bool(first['problems']); row['worst'] = max(row['worst'], first['problems'])
                row['runs'].append(run.name)
                if first['fault'] == 'softin-spines' and spines == 2:
                    size = by_hosts.setdefault(first['hosts'], dict(hosts=first['hosts'], tries=0, hits=0, worst=0))
                    size['tries'] += 1; size['hits'] += bool(first['problems']); size['worst'] = max(size['worst'], first['problems'])
            stall = scenarios.get('showstall')
            if isinstance(stall, dict) and hosts:
                held = (stall.get('longest_single_call_ms') or {}).get('default vtysh_read')
                if held:
                    stalls.append(dict(run_id=run.name, hosts=hosts, held_s=round(held / 1000, 2),
                                       hold_time_s=(stall.get('hold_time_ms') or [None])[0] and stall['hold_time_ms'][0] / 1000,
                                       sessions_dropped=sum((stall.get('session_drops') or {}).values())))
            split = scenarios.get('vrfsplit')
            if isinstance(split, dict) and split.get('pointed_at_two_vteps'):
                two = split['pointed_at_two_vteps']
                splits.append(dict(run_id=run.name, hosts=split.get('moves'), routes=split.get('remote_to_remote_routes'),
                                   split_routes=two.get('routes'), median_s=round((two.get('median_ms') or 0) / 1000, 2),
                                   max_s=round((two.get('max_ms') or 0) / 1000, 2)))
    return dict(faults=sorted(faults.values(), key=lambda r: (-r['hits'] / r['tries'], -r['worst'], r['label'])),
                softin_by_hosts=[by_hosts[k] for k in sorted(by_hosts)],
                stalls=sorted(stalls, key=lambda r: r['hosts']), splits=splits)


_spine_points = {}


def _spine_point(run):
    """Figures of one plain move (no fault) on a fresh fabric, for the spine-scaling graph."""
    if run.name in _spine_points:
        return _spine_points[run.name]
    scenarios = _read_json(run / 'scenarios.json') or {}
    names = list(scenarios)
    point = None
    variant = 'plain' if names[:1] == ['bgp:none'] else None
    if variant and isinstance(scenarios['bgp:none'], dict):
        record = scenarios['bgp:none']
        dump = run / 'bgpdump-{:02d}-none-a'.format(names.index('bgp:none'))
        # A first audit can catch routers still converging; the one 45 s later decides.
        audit = _read_json(dump.with_name(dump.name[:-1] + 'b') / 'audit.json') or _read_json(dump / 'audit.json') or {}
        meta = _read_json(run / 'run.json') or {}
        spines = (meta.get('experiment') or {}).get('spines') or len(list(dump.glob('spine*.summary.json')))
        leaf_paths = spine_paths = 0
        for summary in dump.glob('*.summary.json'):
            def received(node):
                if isinstance(node, dict):
                    return sum(v for k, v in node.items() if k == 'pfxRcd' and isinstance(v, int)) + \
                        sum(received(v) for v in node.values())
                return 0
            count = received(_read_json(summary) or {})
            if summary.name.startswith('spine'):
                spine_paths += count
            else:
                leaf_paths += count
        if record.get('kernel_correct_s') is not None and spines and not audit.get('problems'):
            leaves = max(1, len(list(dump.glob('leaf*.summary.json'))))
            point = dict(run_id=run.name, variant=variant, hosts=audit.get('hosts') or record.get('moves'), spines=int(spines),
                         paths_per_leaf=round(leaf_paths / leaves), paths_fabric=leaf_paths + spine_paths,
                         updates=sum((record.get('updates_received') or {}).values()),
                         updates_leaf=round(sum(v for k, v in (record.get('updates_received') or {}).items()
                                                if k.startswith('leaf')) / leaves),
                         bgpd_cpu_s=round(sum((record.get('bgpd_cpu_s') or {}).values()), 1),
                         converge_s=record.get('kernel_correct_s'), sessions_dropped=sum((record.get('session_drops') or {}).values()))
    if (run / 'scenarios.json').exists() and time.time() - (run / 'scenarios.json').stat().st_mtime > 120:
        _spine_points[run.name] = point  # finished runs do not change
    return point


@app.route('/bgp-faults/spine-scaling')
def bgp_spine_scaling():
    """Plain moves grouped by host count and spine count; several runs of one size are averaged."""
    groups = {}
    if INJECT_ROOT.exists():
        for run in INJECT_ROOT.iterdir():
            point = _spine_point(run) if run.is_dir() else None
            if point and not point['sessions_dropped']:
                groups.setdefault((point['variant'], point['hosts'], point['spines']), []).append(point)
    sizes = {'plain': {}, 'loop': {}}
    for (variant, hosts, spines), points in sorted(groups.items()):
        row = dict(spines=spines, runs=len(points), run_ids=[p['run_id'] for p in points])
        for key in ('paths_per_leaf', 'paths_fabric', 'updates', 'updates_leaf', 'bgpd_cpu_s', 'converge_s'):
            values = [p[key] for p in points]
            row[key] = round(sum(values) / len(values), 2)
            row[key + '_range'] = [min(values), max(values)]
        sizes[variant].setdefault(str(hosts), []).append(row)
    return dict(sizes={h: rows for h, rows in sizes['plain'].items() if len(rows) >= 2},
                routes=_spine_route_counts())


def _spine_route_counts():
    """Advertised and withdrawn routes per host move, from the runs made with BMP route mirroring
    (one counted wave, no fault), by spine count."""
    rows = {}
    if INJECT_ROOT.exists():
        for run in INJECT_ROOT.iterdir():
            counts = (_read_json(INJECT_CACHE / run.name / 'inject_count.json') or _read_json(run / 'inject_count.json')) if run.is_dir() else None
            meta = (_read_json(run / 'run.json') or {}).get('experiment') or {} if counts else {}
            churn = _read_json(run / 'injected_churn.json') if counts else None
            if not counts or not churn or (run / 'scenarios.json').exists() or (run / 'mrai.json').exists() or meta.get('profile') != 'bmp':
                continue
            moves = {w['wave']: w['moves'] for w in churn.get('waves', [])}
            if any(m != churn['hosts'] for m in moves.values() if m):
                continue  # only part of the robots moved (campaigns/scaling/batch.sh); see /bgp-faults/batch-size
            for c in counts:
                if c.get('wave', -1) >= 0 and moves.get(c['wave']):
                    n = moves[c['wave']]
                    rows.setdefault((churn['hosts'], meta.get('spines')), []).append(
                        dict(adverts=c.get('adverts', 0) / n, withdrawals=c.get('withdrawals', 0) / n,
                             messages=c.get('update_messages', 0) / n))
    out = {}
    for (hosts, spines), items in sorted(rows.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0)):
        out.setdefault(str(hosts), []).append(dict(spines=spines, waves=len(items),
            **{k: round(sum(i[k] for i in items) / len(items), 2) for k in ('adverts', 'withdrawals', 'messages')}))
    return out


@app.route('/bgp-faults/robot-traffic')
def bgp_robot_traffic():
    """BGP traffic for one move of every robot, by number of robots, 2 spines, no fault.
    Advertised and withdrawn routes come from the BMP-mirrored runs; UPDATE messages received
    by all routers come from the same moves with BMP off (BMP does not change BGP's own messages)."""
    routes = {int(h): r for h, rows in _spine_route_counts().items() for r in rows if r['spines'] == 2}
    updates = {s['hosts']: s['off']['updates'] for s in bgp_bmp_cost()['sizes']}
    out = []
    for hosts in sorted(set(routes) | set(updates)):
        r = routes.get(hosts) or {}
        out.append(dict(hosts=hosts,
                        adverts_per_move=r.get('adverts'), withdrawals_per_move=r.get('withdrawals'),
                        updates_per_move=updates.get(hosts),
                        adverts=round(r['adverts'] * hosts) if r else None,
                        withdrawals=round(r['withdrawals'] * hosts) if r else None,
                        updates=round(updates[hosts] * hosts) if hosts in updates else None))
    return dict(sizes=out)


@app.route('/bgp-faults/projection')
def bgp_projection():
    """Proportional fabric sweep (1 spine per 4 leaves) fitted and projected to 16 spines, with the
    sustained-rate runs and published capacity figures; see scaling_projection.py."""
    from scaling_projection import projection
    return projection()


def planes_summary(results):
    """Partitioned-planes results saved in results/planes/ (planes_measured.json, planes_ctl_measured.json,
    plane_down_measured.json), shaped for the Planes tab. Missing files give empty sections."""
    def load(name):
        try:
            return json.loads((results / name).read_text())
        except (OSError, ValueError):
            return None

    mean = lambda xs: sum(xs) / len(xs) if xs else None
    burst = {}
    for r in load('planes_measured.json') or []:
        if r.get('error'):
            continue
        key = re.sub(r'-[a-z]$', '', r['label'])  # the -a / -b repeats of one design
        burst.setdefault(key, []).append(r)
    designs = []
    for key, rs in burst.items():
        f = rs[0]
        designs.append(dict(
            label=key, planes=f['planes'], spines_per_plane=f['spines_per_plane'], leaves_per_plane=f['leaves_per_plane'],
            hosts=f['hosts'], model=f['model'], runs=len(rs), all_correct=all(r.get('all_correct') for r in rs),
            **{k: mean([r[k] for r in rs if r.get(k) is not None]) for k in (
                'routes_per_leaf', 'updates_per_leaf', 'leaf_bgpd_cpu', 'leaf_zebra_cpu', 'spine_bgpd_cpu',
                'converge_s', 'leaf_bgpd_rss_mb')}))
    designs.sort(key=lambda d: (d['planes'], -d['spines_per_plane']))

    sustained = []
    for r in load('planes_ctl_measured.json') or []:
        if r.get('error') or not r.get('achieved_moves_s'):
            continue
        # Route changes each leaf handled per second: 4 per move, one copy per spine, a 1/P share of the moves.
        changes = 4 * r['spines_per_plane'] * r['achieved_moves_s'] / r['planes']
        sustained.append(dict(r, route_changes_per_leaf_s=changes,
                              route_changes_per_cpu_s=changes / r['leaf_bgpd_busy_max'] if r.get('leaf_bgpd_busy_max') else None))
    rates = sorted(r['route_changes_per_cpu_s'] for r in sustained if r['route_changes_per_cpu_s'])
    return dict(designs=designs, sustained=sustained, plane_down=load('plane_down_measured.json'),
                frr_changes_per_cpu_s=rates[len(rates) // 2] if rates else None,
                frr_changes_per_cpu_s_range=[rates[0], rates[-1]] if rates else None)


@app.route('/bgp-faults/planes')
def bgp_planes():
    """Partitioned planes: route counts, sustained-move load and the plane-down test (campaigns/lists/planes/)."""
    return planes_summary(Path(TEST_DIR) / 'results' / 'planes')


@app.route('/bgp-faults/batch-size')
def bgp_batch_size():
    """4,000 robots in the fabric, BMP on, 2 spines: what one robot's move costs when only part
    of them move per round. Runs come from campaigns/scaling/batch.sh ("BATCH <fraction> <run>" lines)."""
    listed = Path(os.environ.get('EVPN_BATCH_LIST', '/tmp/overnight/batch.txt'))
    out = []
    lines = [l.split() for l in listed.read_text().splitlines() if l.startswith('BATCH ') and len(l.split()) == 3] if listed.exists() else []
    for _, fraction, run_id in lines:
        run = INJECT_ROOT / run_id
        counts = _read_json(INJECT_CACHE / run_id / 'inject_count.json') or _read_json(run / 'inject_count.json')
        churn = _read_json(run / 'injected_churn.json')
        if not counts or not churn:
            continue
        waves = {w['wave']: w for w in churn.get('waves', []) if w.get('wave', -1) >= 0 and w.get('moves')}
        per = [dict(moved=waves[c['wave']]['moves'], adverts=c.get('adverts', 0), withdrawals=c.get('withdrawals', 0),
                    bmp_messages=c.get('update_messages', 0), updates=waves[c['wave']].get('updates_received'),
                    converge_s=waves[c['wave']].get('converge_seconds'))
               for c in counts if c.get('wave') in waves]
        if not per:
            continue
        moved = sum(p['moved'] for p in per)
        out.append(dict(run_id=run_id, fraction=float(fraction), hosts=churn['hosts'], moved_per_round=round(moved / len(per)), rounds=len(per),
                        adverts_per_move=round(sum(p['adverts'] for p in per) / moved, 2),
                        withdrawals_per_move=round(sum(p['withdrawals'] for p in per) / moved, 2),
                        updates_per_move=round(sum(p['updates'] or 0 for p in per) / moved, 3) if all(p['updates'] is not None for p in per) else None,
                        converge_s=round(sum(p['converge_s'] or 0 for p in per) / len(per), 2)))
    out.sort(key=lambda r: r['moved_per_round'])
    return dict(sizes=out)


@app.route('/bgp-faults/packing')
def bgp_packing():
    """How full the UPDATE messages were in one plain move, by number of spines
    (written by campaigns/summarize/packing_probe.py from the BMP-mirrored spine runs)."""
    rows = [r for r in (_read_json(p) for p in sorted(INJECT_CACHE.glob('*/packing.json'))) if r and r.get('mrai') is None]
    best = {}
    for r in rows:
        best.setdefault((r['hosts'], r['spines']), r)
    return dict(rows=[best[k] for k in sorted(best)])


@app.route('/bgp-faults/mrai')
def bgp_mrai():
    """One move of 4,000 robots with the BGP wait timer (MRAI) at several values, per spine count.
    Runs come from campaigns/scaling/mrai.sh ("MRAI <spines> <seconds> <run>"); packing from packing_probe.py."""
    listed = Path(os.environ.get('EVPN_MRAI_LIST', '/tmp/overnight/mrai.txt'))
    out = []
    lines = [l.split() for l in listed.read_text().splitlines() if l.startswith('MRAI ') and len(l.split()) == 4] if listed.exists() else []
    for _, spines, seconds, run_id in lines:
        pack = _read_json(INJECT_CACHE / run_id / 'packing.json')
        churn = _read_json(INJECT_ROOT / run_id / 'injected_churn.json')
        wave = next((w for w in (churn or {}).get('waves', []) if w.get('wave') == 0), None)
        if not pack or not wave:
            continue
        out.append(dict(run_id=run_id, spines=int(spines), mrai_s=int(seconds), messages=pack['messages'], routes=pack['routes'],
                        routes_per_message=pack['routes_per_message'], updates_received=wave.get('updates_received'),
                        converge_s=wave.get('converge_seconds'), bgpd_cpu_s=wave.get('bgpd_cpu_seconds'), span_s=pack['span_s']))
    # The earlier spine-sweep runs had no wait (MRAI 0): add them as extra 0 s samples to compare against.
    for pack_path in sorted(INJECT_CACHE.glob('*/packing.json')):
        pack = _read_json(pack_path)
        run_id = pack_path.parent.name
        if not pack or pack.get('mrai') is not None or pack.get('hosts') != 4000 or pack.get('spines') not in (4, 6) or any(r['run_id'] == run_id for r in out):
            continue
        churn = _read_json(INJECT_ROOT / run_id / 'injected_churn.json')
        wave = next((w for w in (churn or {}).get('waves', []) if w.get('wave') == 0), None)
        if wave:
            out.append(dict(run_id=run_id, spines=pack['spines'], mrai_s=0, earlier=True, messages=pack['messages'], routes=pack['routes'],
                            routes_per_message=pack['routes_per_message'], updates_received=wave.get('updates_received'),
                            converge_s=wave.get('converge_seconds'), bgpd_cpu_s=wave.get('bgpd_cpu_seconds'), span_s=pack['span_s']))
    out.sort(key=lambda r: (r['spines'], r['mrai_s'], r.get('earlier', False)))
    # Average per spine count and wait, with the spread, for the charts.
    groups = {}
    for r in out:
        groups.setdefault((r['spines'], r['mrai_s']), []).append(r)
    points = []
    for (sp, m), items in sorted(groups.items()):
        point = dict(spines=sp, mrai_s=m, runs=len(items))
        for k in ('messages', 'routes_per_message', 'converge_s', 'bgpd_cpu_s'):
            vals = [i[k] for i in items if i.get(k) is not None]
            if vals:
                point[k] = round(sum(vals) / len(vals), 2); point[k + '_range'] = [min(vals), max(vals)]
        points.append(point)
    return dict(rows=out, points=points)


def _mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 4) if values else None


# Finding 5: the same 16 robots, 12 moves each 10 s apart, with zebra's DAD freeze on and off.
DAD_ROOT = Path(os.environ.get('EVPN_DAD_ROOT', '/tmp/capstone-auto'))
DAD_RUNS = (('f7cb581bd0ea', 'on'), ('6b98840ab610', 'on'), ('0e87607becf2', 'off'))
_dad_cache = {}


def _dad_run(run_id):
    """Live-checker timeline of one run: wrong robot entries on any leaf every ~5 s, seconds from the first move."""
    if run_id in _dad_cache:
        return _dad_cache[run_id]
    path = DAD_ROOT / run_id / 'observations.jsonl'
    if not path.exists():
        return None
    rows = []
    with path.open() as stream:
        for line in stream:
            if '"consistency"' in line or '"dad_event"' in line or '"move"' in line or '"isDetectionFreeze"' in line:
                rows.append(json.loads(line))
    moves = [r['elapsed'] for r in rows if r.get('kind') == 'move' and r.get('phase') == 'started']
    if not moves:
        return None
    t0 = min(moves)
    dad = sorted(r['elapsed'] - t0 for r in rows if r.get('kind') == 'dad_event')
    freeze = next((r['raw'] for r in rows if r.get('source') == 'dad' and isinstance(r.get('raw'), dict)), {})
    out = dict(run_id=run_id, robots=16, moves=len(moves), last_move_s=round(max(moves) - t0, 1),
               dad_first_s=round(dad[0], 1) if dad else None, dad_last_s=round(dad[-1], 1) if dad else None, dad_warnings=len(dad),
               freeze=bool(freeze.get('isDetectionFreeze')), freeze_s=freeze.get('detectionFreezeTime'),
               max_moves=freeze.get('maxMoves'), detection_s=freeze.get('detectionTime'),
               checks=[dict(t=round(r['elapsed'] - t0, 1), wrong=r['count'],
                            ip=sum(m.get('kind') == 'ip' for m in r['mismatches']),
                            mac=sum(m.get('kind') != 'ip' for m in r['mismatches'])) for r in rows if r.get('kind') == 'consistency'])
    _dad_cache[run_id] = out
    return out


@app.route('/bgp-faults/dad')
def bgp_dad():
    runs = []
    for run_id, freeze in DAD_RUNS:
        r = _dad_run(run_id)
        if r:
            runs.append(dict(r, setting=freeze))
    return dict(runs=runs)


@app.route('/bgp-faults/host-scaling')
def bgp_host_scaling():
    """Repeated moves at a fixed pace, by number of hosts: messages per move and how far behind leaves fall."""
    rows = {}
    if INJECT_ROOT.exists():
        for run in INJECT_ROOT.iterdir():
            scenarios = _read_json(run / 'scenarios.json') if run.is_dir() else None
            spines = ((_read_json(run / 'run.json') or {}).get('experiment') or {}).get('spines') if scenarios else None
            for name, record in (scenarios or {}).items():
                # Only runs of the corrected replay (it also audits the tables at the end).
                # Only runs recorded with collectors/fdbmon.py (bridge monitor lost events at scale).
                if name.startswith('stale') and isinstance(record, dict) and 'monitor_overflows' in record and spines == 2:
                    # campaigns/summarize/stale_replay.py re-analyses saved logs with the current replay (adds catch_up).
                    redo = _read_json(INJECT_CACHE / run.name / 'stale_replay.json') or {}
                    rows.setdefault((record['period_s'], record['waves'], record['hosts'], float(record.get('talk_every_s') or 0)), []).append(
                        dict(record, run_id=run.name, catch_up=record.get('catch_up') or redo.get('catch_up'), late_check=record.get('late_check')))
    out = {}
    for (period, waves, hosts, talk), items in sorted(rows.items()):
        last = items[-1]
        key = '{:g}/{}'.format(period, waves) + ('/traffic/{:g}'.format(talk) if talk else '')
        out.setdefault(key, []).append(dict(period_s=period, talk_every_s=talk or None,
            kernel_wrong_at_end=max(sum(i['kernel_wrong_at_end'].values()) for i in items),
            bgp_problems_at_end=max(i.get('bgp_problems_at_end') or 0 for i in items),
            returns_to_first_leaf=last.get('returns_to_first_leaf'),
            hosts=hosts, runs=len(items), run_ids=[i['run_id'] for i in items], waves=last['waves'], moves=last['moves'],
            updates_per_move=round(sum(i['updates_per_move'] for i in items) / len(items), 3),
            bgpd_cpu_ms_per_move=round(sum(i['bgpd_cpu_ms_per_move'] for i in items) / len(items), 3),
            stale_median_s=max(i['stale_seconds']['median'] or 0 for i in items),
            stale_p95_s=max(i['stale_seconds']['p95'] or 0 for i in items),
            stale_max_s=max(i['stale_seconds']['max'] or 0 for i in items),
            share_two_or_more=max(i['share_two_or_more'] or 0 for i in items),
            share_three_or_more=max(i['pairs_behind']['three_or_more'] / i['pairs'] for i in items),
            never_caught_up=max(i['never_caught_up'] for i in items),
            converged_after_last_wave_s=last['converged_after_last_wave_s'], session_drops=sum(i['session_drops'] for i in items),
            monitor_overflows=sum(i.get('monitor_overflows') or 0 for i in items),
            moves_per_s=round(hosts / period, 1),
            caught_within_period=_mean([(i.get('catch_up') or {}).get('share_within_period') for i in items]),
            caught_before_next=_mean([(i.get('catch_up') or {}).get('share_before_next_move') for i in items]),
            catch_up_median_s=last.get('catch_up', {}) and (last.get('catch_up') or {}).get('median_s'),
            late_check=next((i['late_check'] for i in reversed(items) if i.get('late_check')), None)))
    return dict(periods=out)


@app.route('/bgp-faults/bmp-cost')
def bgp_bmp_cost():
    """The same two plain waves with BMP route mirroring off and on. Only runs without scenarios
    and with exactly two move waves are compared, and only sizes that have both."""
    rows = {}
    # campaigns/scaling/bmpcost.sh lists the runs it made; when that list exists only those are compared.
    listed = Path(os.environ.get('EVPN_BMPCOST_LIST', '/tmp/overnight/bmpcost.txt'))
    wanted = {line.split()[3] for line in listed.read_text().splitlines() if line.startswith('BMPCOST ') and len(line.split()) > 3} if listed.exists() else None
    if INJECT_ROOT.exists():
        for run in INJECT_ROOT.iterdir():
            if wanted is not None and run.name not in wanted:
                continue
            churn = _read_json(run / 'injected_churn.json') if run.is_dir() and not (run / 'scenarios.json').exists() else None
            meta = (_read_json(run / 'run.json') or {}).get('experiment') or {} if churn else {}
            waves = [w for w in (churn or {}).get('waves', []) if w.get('wave', -1) >= 0 and w.get('converge_seconds')]
            if len(waves) != 2 or meta.get('spines') != 2 or meta.get('profile') not in ('reference', 'bmp'):
                continue
            moves = sum(w['moves'] for w in waves)
            rows.setdefault((churn['hosts'], meta['profile']), []).append(dict(
                run_id=run.name, bgpd_ms=1000 * sum(w['bgpd_cpu_seconds'] for w in waves) / moves,
                zebra_ms=1000 * sum(w['zebra_cpu_seconds'] for w in waves) / moves,
                converge_s=sum(w['converge_seconds'] for w in waves) / len(waves),
                updates=sum(w['updates_received'] for w in waves) / moves))
    out = []
    for hosts in sorted({h for h, _ in rows}):
        if (hosts, 'reference') in rows and (hosts, 'bmp') in rows:
            row = dict(hosts=hosts)
            for profile, label in (('reference', 'off'), ('bmp', 'on')):
                items = rows[(hosts, profile)]
                row[label] = dict(runs=len(items), run_ids=[i['run_id'] for i in items],
                                  **{k: round(sum(i[k] for i in items) / len(items), 3) for k in ('bgpd_ms', 'zebra_ms', 'converge_s', 'updates')})
            out.append(row)
    return dict(sizes=out)


@app.route('/bgp-faults/run', methods=['POST'])
def bgp_faults_run():
    global experiment_process, experiment_started_utc, experiment_settings, experiment_stopping, TEST_LOG
    body = request.get_json(silent=True) or {}
    try:
        hosts, spines, tries = int(body.get('hosts', 4000)), int(body.get('spines', 2)), int(body.get('tries', 1))
    except (TypeError, ValueError):
        return {'error': 'Hosts, spines and tries must be numbers.'}, 400
    fault = str(body.get('fault', ''))
    if fault not in BGP_FAULT_INFO:
        return {'error': 'Unknown fault. Choose from: ' + ', '.join(BGP_FAULT_INFO)}, 400
    if not 100 <= hosts <= 16000 or hosts % 4:
        return {'error': 'Hosts must be a multiple of 4 between 100 and 16,000.'}, 400
    if not 1 <= spines <= 4 or not 1 <= tries <= 3:
        return {'error': 'Spines must be 1 to 4 and tries 1 to 3.'}, 400
    settings = Experiment.parse(dict(robots=4, active=4, leaves=4, spines=spines, cycles=1, interval=10,
                                     recovery=5, pattern='burst', profile='reference', capture=False,
                                     mobility='prewired'))
    with experiment_lock:
        if experiment_process and experiment_process.poll() is None or test_is_running():
            return {'error': 'A lab test is running. Wait for it to finish before starting another.'}, 409
        INJECT_ROOT.mkdir(parents=True, exist_ok=True)
        INJECT_CACHE.mkdir(parents=True, exist_ok=True)
        # Each try moves every host once more; four moves keep hosts under duplicate-address detection.
        env = dict(os.environ, CAPSTONE_EXPERIMENT=json.dumps(settings.as_dict()), MOBILITY_HOLD_SECONDS='0',
                   ENABLE_LIVE_ROUTE_GRAPH='false', EVPN_MONITOR_OUTPUT=str(INJECT_ROOT),
                   CAPSTONE_INJECT_HOSTS=str(hosts), CAPSTONE_INJECT_WAVES='0', CAPSTONE_INJECT_TIMEOUT='400',
                   CAPSTONE_INJECT_SCENARIOS=','.join(['bgp:' + fault] * tries),
                   CAPSTONE_ZEBRA_OPTS='-s 90000000', CAPSTONE_DEFER_BMP='1', CAPSTONE_SKIP_BMP_DECODE='1')
        test_log_path, stream = _fresh_log()
        TEST_LOG = test_log_path
        experiment_process = subprocess.Popen(['sudo', '-n', '-E', 'pytest', '-s', TEST_FILE],
            cwd=os.path.dirname(TEST_DIR), env=env, stdin=subprocess.DEVNULL,
            stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        experiment_started_utc = time.time()
        experiment_settings = dict(kind='bgp-fault', hosts=hosts, spines=spines, fault=fault, tries=tries)
        experiment_stopping = False
        (INJECT_CACHE / 'last_stop.txt').unlink(missing_ok=True)
        threading.Thread(target=_guard_memory, args=(experiment_process,), daemon=True).start()
    return {'status': 'starting', 'settings': experiment_settings}, 202


@app.route('/experiments/stop', methods=['POST'])
def experiment_stop():
    global experiment_stopping
    with experiment_lock:
        if not experiment_process or experiment_process.poll() is not None:
            return {'error': 'There is no dashboard-owned experiment to stop.'}, 409
        pid = experiment_process.pid
        if os.getpgid(pid) != pid:
            return {'error': 'This run was started by an older server. Stop it in its terminal.'}, 409
        if not experiment_stopping:
            if os.geteuid() == 0:
                os.killpg(pid, signal.SIGINT)
            else:
                result = subprocess.run(['sudo', '-n', '/bin/kill', '-INT', '--', '-' + str(pid)],
                                        capture_output=True, text=True)
                if result.returncode:
                    return {'error': 'Could not stop the lab: ' + result.stderr.strip()}, 500
            experiment_stopping = True
    return {'status': 'stopping'}, 202


@app.route('/experiments/<run_id>/performance')
def experiment_performance(run_id):
    directory = run_directory(run_id)
    if directory is None:
        return {'error': 'Run not found'}, 404
    try:
        return performance_store.read(directory)
    except (OSError, ValueError, KeyError, TypeError):
        return {'error': 'Measurements are not ready yet'}, 409


@app.route('/experiments/<run_id>/snapshot')
def experiment_snapshot(run_id):
    directory = run_directory(run_id)
    if directory is None:
        return {'error': 'Run not found'}, 404
    try:
        meta = json.loads((directory / 'run.json').read_text())
        with monitor_lock:
            if monitor_meta and monitor_meta['run_id'] == run_id:
                return dict(meta=meta, records=list(monitor_records), state=list(monitor_state.values()))
        # Replay a bounded window for archived experiments; CSV contains all rows.
        records, state = deque(maxlen=4000), {}
        with (directory / 'observations.jsonl').open() as stream:
            for line in stream:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                records.append(r)
                if r['kind'] in ('state', 'health'):
                    state[(r['kind'], r.get('host'), r.get('observer'), r.get('source'))] = r
        return dict(meta=meta, records=list(records), state=list(state.values()))
    except (OSError, ValueError):
        return {'error': 'Run artifacts are not ready'}, 409


@app.route('/experiments/<run_id>/download/<filename>')
def experiment_download(run_id, filename):
    allowed = {'control_plane.json', 'run.json', 'results.json', 'observations.jsonl', 'moves.csv', 'rt2.csv',
               'mac_dad.csv', 'fdb.csv', 'resources.csv', 'health.csv', 'results.csv',
               'packet_rt2.csv', 'propagation.csv', 'capture_points.json'}
    directory = run_directory(run_id)
    if directory is None or filename not in allowed:
        return {'error': 'File not found'}, 404
    path = directory / filename
    if not path.is_file() or path.resolve().parent != directory.resolve():
        return {'error': 'File not ready'}, 404
    return send_file(path, as_attachment=True, download_name=run_id + '-' + filename)


@app.route('/experiments/<run_id>/bmp')
def experiment_bmp_report(run_id):
    """Serve the self-contained BMP convergence graph for a completed run."""
    directory = run_directory(run_id)
    if directory is None:
        return {'error': 'Run not found'}, 404
    try:
        return render_html(directory), 200, {'Content-Type': 'text/html; charset=utf-8'}
    except FileNotFoundError:
        return {'error': 'Run artifacts are not ready yet'}, 409
    except (OSError, ValueError):
        return {'error': 'BMP report is not readable'}, 500


@socketio.on('connect')
def replay_history():
    for event in event_history:
        emit('network_event', event)

# HTTP GET / serves the visualizer page.
@app.route('/')
def home():
    # The project's headline result: route churn per leaf against the router limit.
    return redirect('/bgp-faults')


@app.route('/topology')
def index():
    # render templates/index.html and return it as the HTTP response
    return render_template('index.html')


@app.route('/route-chart')
def route_chart():
    """Serve the live BGP EVPN route chart page."""
    return render_template('route_chart.html')


@app.route('/mac-dad')
def mac_dad():
    return render_template('mac_dad.html')


@app.route('/monitor/control', methods=['GET', 'POST'])
def monitor_control():
    global monitor_enabled
    with monitor_lock:
        if request.method == 'POST':
            body = request.get_json(silent=True)
            if not isinstance(body, dict) or type(body.get('enabled')) is not bool:
                return {'error': 'enabled must be a boolean'}, 400
            if not monitor_meta or body.get('run_id') != monitor_meta['run_id']:
                return {'error': 'Run changed; refresh the page'}, 409
            monitor_enabled = body['enabled']
        return {'run_id': monitor_meta['run_id'] if monitor_meta else None,
                'enabled': monitor_enabled}


@app.route('/monitor/snapshot')
def monitor_snapshot():
    with monitor_lock:
        return {'meta': monitor_meta, 'enabled': monitor_enabled,
                'records': list(monitor_records), 'state': list(monitor_state.values())}


def cache_monitor_event(data):
    """Reject old-run batches and keep latest state beyond the timeline window."""
    global monitor_meta, monitor_enabled
    with monitor_lock:
        if data['action'] == 'MONITOR_START':
            monitor_meta = data
            monitor_enabled = bool(data['enabled'])
            monitor_records.clear()
            monitor_state.clear()
        elif data['action'] == 'MONITOR_BATCH':
            if not monitor_meta or data.get('run_id') != monitor_meta['run_id']:
                return False
            for record in data.get('records', []):
                monitor_records.append(record)
                if record.get('kind') in ('state', 'health'):
                    key = (record['kind'], record.get('observer'), record.get('source'), record.get('host'))
                    monitor_state[key] = record
        return True


@app.route('/health')
def health():
    """Basic liveness endpoint used by optional test-side startup checks."""
    return {"status": "ok"}, 200


# Container resource health, read from cgroup v2 and /proc inside the container.
CGROUP = '/sys/fs/cgroup'
LAB_ROUTERS = 7  # leaf1..leaf5 plus spine1 and spine2
HEALTH_LIMITS = {'cpu': (70, 90), 'memory': (75, 90), 'cpu_pressure': (20, 50), 'disk': (85, 95)}
_cpu_last = None  # (usage_usec, monotonic) from the previous reading
_health_cache = (0.0, None)
health_lock = threading.Lock()


def _read(path):
    with open(path) as stream:
        return stream.read().strip()


def _cpu_count():
    """CPUs the container may use: its cpu.max quota, else every CPU it can see."""
    try:
        quota, period = _read(CGROUP + '/cpu.max').split()
        if quota != 'max':
            return int(quota) / int(period)
    except (OSError, ValueError):
        pass
    return os.cpu_count() or 1


def _cpu_percent():
    """Container CPU use since the previous reading, as % of the CPUs it may use."""
    global _cpu_last
    usage = int(_read(CGROUP + '/cpu.stat').split('\n')[0].split()[1])
    now = time.monotonic()
    last, _cpu_last = _cpu_last, (usage, now)
    if not last or now <= last[1]:
        return None
    return round(100 * (usage - last[0]) / 1e6 / (now - last[1]) / _cpu_count(), 1)


def _memory():
    """Return (used bytes, limit bytes): the cgroup limit, else the machine's RAM."""
    used = int(_read(CGROUP + '/memory.current'))
    limit = _read(CGROUP + '/memory.max')
    if limit == 'max':
        meminfo = dict(line.split(':', 1) for line in _read('/proc/meminfo').splitlines())
        limit = int(meminfo['MemTotal'].split()[0]) * 1024
    return used, int(limit)


def _cpu_pressure():
    """% of the last 10 s in which some task waited for a CPU (cgroup PSI)."""
    some = _read(CGROUP + '/cpu.pressure').splitlines()[0]
    return float(dict(f.split('=') for f in some.split()[1:])['avg10'])


def _process_counts(names):
    counts = dict.fromkeys(names, 0)
    for pid in os.listdir('/proc'):
        if pid.isdigit():
            try:
                name = _read('/proc/{}/comm'.format(pid))
            except OSError:
                continue
            if name in counts:
                counts[name] += 1
    return counts


def _level(metric, value):
    if value is None:
        return 'unknown'
    warning, critical = HEALTH_LIMITS[metric]
    return 'critical' if value >= critical else 'warning' if value >= warning else 'ok'


def container_health():
    """Return CPU, memory, CPU pressure, load, disk and FRR daemon counts.

    A reading is reused for 1 s so several browsers polling do not skew the CPU
    measurement, which is taken between consecutive readings.
    """
    global _health_cache
    with health_lock:
        cached_at, cached = _health_cache
        if cached and time.monotonic() - cached_at < 1:
            return cached
        result = {'checks': {}}

        def check(name, func):
            try:
                result['checks'][name] = func()
            except (OSError, ValueError, KeyError, IndexError) as error:
                result['checks'][name] = {'level': 'unknown', 'detail': str(error)}

        def cpu():
            value = _cpu_percent()
            return {'value': value, 'unit': '%', 'level': _level('cpu', value),
                    'detail': 'of {:g} CPUs'.format(_cpu_count())}

        def memory():
            used, limit = _memory()
            value = round(100 * used / limit, 1)
            return {'value': value, 'unit': '%', 'level': _level('memory', value),
                    'detail': '{:.1f} of {:.1f} GiB'.format(used / 2**30, limit / 2**30)}

        def pressure():
            value = _cpu_pressure()
            return {'value': value, 'unit': '%', 'level': _level('cpu_pressure', value),
                    'detail': 'time tasks waited for CPU (10 s)'}

        def load():
            one = float(_read('/proc/loadavg').split()[0])
            value = round(one / (os.cpu_count() or 1), 2)
            return {'value': value, 'unit': 'per CPU', 'level': 'ok' if value < 1 else 'warning',
                    'detail': '1-min load {:.2f}'.format(one)}

        def disk():
            usage = shutil.disk_usage('/')
            value = round(100 * usage.used / usage.total, 1)
            return {'value': value, 'unit': '%', 'level': _level('disk', value),
                    'detail': '{:.0f} GiB free'.format(usage.free / 2**30)}

        def daemons():
            counts = _process_counts(('zebra', 'bgpd'))
            running = test_is_running()
            short = running and min(counts.values()) < LAB_ROUTERS
            return {'value': counts['bgpd'], 'unit': 'bgpd', 'level': 'critical' if short else 'ok',
                    'detail': 'zebra {zebra}, bgpd {bgpd}; test {state}'.format(
                        state='running' if running else 'idle', **counts)}

        for name, func in (('cpu', cpu), ('memory', memory), ('cpu_pressure', pressure),
                           ('load', load), ('disk', disk), ('frr_daemons', daemons)):
            check(name, func)
        order = ['ok', 'unknown', 'warning', 'critical']
        result['level'] = max((c['level'] for c in result['checks'].values()), key=order.index)
        _health_cache = (time.monotonic(), result)
        return result


@app.route('/container-health')
def container_health_route():
    return container_health(), 200

def parse_move_request(body):
    """Return the validated move settings, or None if any are missing or out of range."""
    try:
        moves = int(body["moves"])
        interval = float(body["interval"])
    except (KeyError, TypeError, ValueError):
        return None

    if not 1 <= moves <= MAX_MOVES or not 0 <= interval <= MAX_MOVE_INTERVAL_SECONDS:
        return None
    return {"moves": moves, "interval": interval}


def publish_mobility_status(state, detail):
    """Send a button status to the page and keep it for browsers that connect later."""
    event = {"action": "MOBILITY_STATUS", "state": state, "detail": detail}
    event_history.append(event)
    socketio.emit('network_event', event)


def test_is_running():
    """Return True if any pytest run is active, including one started by hand."""
    return subprocess.run(["pgrep", "-f", "pytest"], stdout=subprocess.DEVNULL).returncode == 0


def watch_test(process):
    """Re-enable the button once the test started by start_test has fully exited."""
    global pending_move

    code = process.wait()
    pending_move = None
    detail = "" if code == 0 else "Test failed, see {}".format(TEST_LOG)
    publish_mobility_status("ended", detail)


def start_test(move):
    """Start the topotest to run one move request, then finish."""
    hold = TEST_HOLD_MARGIN_SECONDS + move["moves"] * (
        move["interval"] + MOVE_HOLD_MARGIN_SECONDS
    )
    env = dict(os.environ, MOBILITY_RUN_ONCE="true", MOBILITY_HOLD_SECONDS=str(hold))

    global TEST_LOG
    test_log_path, log = _fresh_log()
    TEST_LOG = test_log_path
    process = subprocess.Popen(
        ["sudo", "-E", "pytest", "-s", TEST_FILE],
        cwd=os.path.dirname(TEST_DIR),
        env=env,
        stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    threading.Thread(target=watch_test, args=(process,), daemon=True).start()


@app.route('/move-hosts', methods=['POST'])
def move_hosts():
    """Queue one move request, starting the test if none is holding the topology."""
    global pending_move

    move = parse_move_request(request.get_json(silent=True))
    if move is None:
        return {
            "error": "Use 1-{} moves and a 0-{}s interval".format(
                MAX_MOVES, MAX_MOVE_INTERVAL_SECONDS
            )
        }, 400
    if pending_move:
        return {"error": "A move is already queued"}, 409

    if time.monotonic() - last_move_poll <= MOVE_POLL_TIMEOUT_SECONDS:
        pending_move = move
        return {"status": "queued"}, 202

    if test_is_running():
        return {"error": "A test is still running, try again shortly"}, 409

    pending_move = move
    publish_mobility_status("starting", "Starting test")
    start_test(move)
    return {"status": "started"}, 202


@app.route('/mobility/next')
def next_move():
    """Polled by the test: return and clear any queued move request."""
    global pending_move, last_move_poll

    last_move_poll = time.monotonic()
    move = pending_move
    pending_move = None
    return {"move": move}, 200

# HTTP POST /event is called by the Topotest file to push (send) new events
@app.route('/event', methods=['POST'])
def receive_event():
    """Receive JSON from Topotest and broadcast it to all browser clients."""

    # parse request JSON body into a Python dict/list (or None if missing).
    data = request.json

    if isinstance(data, dict) and data.get('action', '').startswith('MONITOR_'):
        if cache_monitor_event(data):
            socketio.emit('network_event', data)
        return {'status': 'success'}, 200

    if isinstance(data, dict):
        if data.get('action') == 'RESET':
            event_history.clear()
        elif data.get('action') not in ('PACKET_FLOW', 'ROUTE_SAMPLE', 'ROUTE_SAMPLE_RESET'):
            event_history.append(data)

    # emit one Socket.IO event named `network_event` to every connected client.
    # the frontend listens for this event and updates topology/animations.
    socketio.emit('network_event', data)

    # return a simple JSON success response and HTTP 200 status code.
    return {"status": "success"}, 200

# run this block only when the file is executed directly (not imported).
if __name__ == '__main__':
    # Print startup banner so users know where to open the UI.
    print("=========================================")
    print(" EVPN Visualizer starting on port 5000")
    print(" Open http://localhost:5000 in your browser")
    print("=========================================")

    # Start the Socket.IO development server.
    # - host='0.0.0.0' binds on all interfaces so Docker port publishing works.
    # - port=5000 is the externally mapped visualizer port.
    # - allow_unsafe_werkzeug=True permits Werkzeug in this non-production setup.
    socketio.run(app, host='0.0.0.0', port=5000, allow_unsafe_werkzeug=True)
