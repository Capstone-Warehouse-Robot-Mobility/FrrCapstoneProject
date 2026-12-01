"""The lab UI: the Route churn page (route changes per leaf against the router limit, with the lab
measurements behind it) and the Churn runs page (start an injected-churn run, compare its BMP counts
with the formula).

Run it from bgp_evpn_capstone/ with `python3 ui/visualizer_server.py`; it listens on port 5000.
"""
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from flask import Flask, redirect, render_template, request

# The suite folder (bgp_evpn_capstone/), one level up from ui/.
TEST_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TEST_DIR)
import capstone_paths  # noqa: E402,F401
from experiment import Experiment  # noqa: E402
from benchmark_topology import check_scenarios_for_planes  # noqa: E402

# suppress standard Werkzeug request logs to focus on mobility/debug messages
log = logging.getLogger('werkzeug')

# only show ERROR and above from Werkzeug (hide INFO request-per-line logs).
log.setLevel(logging.ERROR)

# create the Flask web app instance.
app = Flask(__name__)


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
experiment_process = None
experiment_lock = threading.Lock()
experiment_started_utc = None
experiment_settings = None
experiment_stopping = False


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
        anchor = bool(body.get('anchor', False))
        groups = int(body.get('anchor_groups', 1 if anchor else 0))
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
    if spines + leaves + max(planes, groups) > INJECT_MAX_ROUTERS:
        return {'error': f'That is {spines + leaves + max(planes, groups)} routers; keep it to {INJECT_MAX_ROUTERS} or fewer here (campaigns/sustained.sh runs larger fabrics).'}, 400
    if any(x not in INJECT_SCENARIOS for x in scenarios):
        return {'error': 'Unknown scenario. Choose from: ' + ', '.join(INJECT_SCENARIOS)}, 400
    if 'flap' in scenarios and hosts < 200:
        return {'error': 'The flap scenario needs at least 200 hosts.'}, 400
    if groups not in (0, 1, 2, 4) or groups > 1 and planes > 1:
        return {'error': 'Anchor groups are 1, 2 or 4, on one fabric (planes 1): groups replace planes.'}, 400
    anchor = anchor or groups >= 1
    if anchor and scenarios:
        return {'error': 'Anchor scoping runs take no scenarios: they assume every leaf learns every robot.'}, 400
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
                   CAPSTONE_INJECT_SCENARIOS=','.join(scenarios), CAPSTONE_INJECT_TIMEOUT=str(timeout),
                   CAPSTONE_ANCHOR='1' if anchor else '0', CAPSTONE_ANCHOR_GROUPS=str(groups if groups > 1 else 0))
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
                                   scenarios=scenarios, count_routes=counting, anchor=anchor, anchor_groups=groups)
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


@app.route('/injected/stop', methods=['POST'])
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


@app.route('/')
def home():
    return redirect('/churn')


def test_is_running():
    """Return True if any pytest run is active, including one started by hand."""
    # Only python processes that run pytest: a shell whose command line mentions pytest is not one.
    return subprocess.run(["pgrep", "-f", r"^[^ ]*python3?[^ ]* (-m pytest|[^ ]*/pytest) -s"],
                          stdout=subprocess.DEVNULL).returncode == 0


RESULTS = Path(TEST_DIR) / 'results'


@app.route('/churn')
def churn_page():
    """Route changes per leaf against the router limit: the formula, and the lab runs behind it."""
    return render_template('churn.html')


@app.route('/churn/data')
def churn_data():
    """The saved measurements the page shows (results/planes and results/research)."""
    return dict(counts=_read_json(RESULTS / 'planes' / 'planes_measured.json') or [],
                rates=_read_json(RESULTS / 'planes' / 'planes_rates_measured.json') or [],
                cuts=(_read_json(RESULTS / 'research' / 'churn_reduction_measured.json') or {}).get('rows', []))


# The topotest still reports to the UI while it runs (topology events, monitor control and a
# move-request poll). No page shows them any more; these endpoints only answer, so the test
# does not wait on timeouts.
@app.route('/event', methods=['POST'])
def receive_event():
    return {'status': 'success'}, 200


@app.route('/monitor/control', methods=['GET', 'POST'])
def monitor_control():
    return {'run_id': None, 'enabled': True}


@app.route('/mobility/next')
def next_move():
    return {'move': None}, 200


if __name__ == '__main__':
    print('Lab UI on http://localhost:5000 (Route churn and Churn runs)')
    app.run(host='0.0.0.0', port=5000, threaded=True)
