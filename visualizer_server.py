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
from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit
import logging
import os
import subprocess
import threading
import time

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

# Set by the page's move button and collected by the test that owns the topology.
pending_move = None
last_move_poll = 0.0
MOVE_POLL_TIMEOUT_SECONDS = 3
MAX_MOVES = 1000
MAX_MOVE_INTERVAL_SECONDS = 3600

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
TEST_FILE = os.path.join(TEST_DIR, "test_evpn_capstone.py")
TEST_LOG = "/tmp/visualizer_test.log"
# Time allowed for the test to collect a request and for each move to finish.
TEST_HOLD_MARGIN_SECONDS = 30
MOVE_HOLD_MARGIN_SECONDS = 5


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


@app.route('/health')
def health():
    """Basic liveness endpoint used by optional test-side startup checks."""
    return {"status": "ok"}, 200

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

    with open(TEST_LOG, "w") as log:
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
    