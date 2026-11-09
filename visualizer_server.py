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
from flask import Flask, render_template, request, send_file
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
from experiment import Experiment
from bmp_report import render_html
from performance_view import PerformanceStore
from timeseries import TimeseriesStore, load_curve_point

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

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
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
INJECT_SCENARIOS = ('flap', 'move', 'reset', 'dup', 'restart', 'peerdel')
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
        timeout = float(body.get('timeout', 600))
        scenarios = [str(x) for x in body.get('scenarios', [])]
        counting = bool(body.get('count_routes', True))
    except (TypeError, ValueError):
        return {'error': 'Hosts, waves, spines and timeout must be numbers.'}, 400
    if not 100 <= hosts <= 16000 or hosts % 4:
        return {'error': 'Hosts must be a multiple of 4 between 100 and 16,000.'}, 400
    if not 0 <= waves <= 4:
        return {'error': 'Waves must be 0 to 4; a fifth move of the same host within 180 s would trigger duplicate-address detection.'}, 400
    if not 1 <= spines <= 8 or not 30 <= timeout <= 1800:
        return {'error': 'Spines must be 1 to 8 and the wave timeout 30 to 1,800 s.'}, 400
    if any(x not in INJECT_SCENARIOS for x in scenarios):
        return {'error': 'Unknown scenario. Choose from: ' + ', '.join(INJECT_SCENARIOS)}, 400
    if 'flap' in scenarios and hosts < 200:
        return {'error': 'The flap scenario needs at least 200 hosts.'}, 400
    settings = Experiment.parse(dict(robots=4, active=4, leaves=4, spines=spines, cycles=1, interval=10,
                                     recovery=5, pattern='burst', profile='bmp' if counting else 'reference',
                                     capture=False, mobility='prewired'))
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
        experiment_settings = dict(kind='injected', hosts=hosts, waves=waves, spines=spines,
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
