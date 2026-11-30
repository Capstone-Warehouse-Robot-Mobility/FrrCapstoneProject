# Shared helpers for the campaign scripts. Source it; do not run it.
#
# Every campaign runs the topotest once per line of a list file, one run at a time, as root.
# Where things go (override with environment variables):
#   OUT   result lists, logs and summaries        default /tmp/overnight
#   RUNS  one directory per run (journal, dumps)  default /tmp/capstone-inject
# The lab UI reads the same two defaults. /tmp is wiped when the machine reboots, so set
# OUT=$HOME/capstone-runs RUNS=$HOME/capstone-runs/runs for results you want to keep.

CAMPAIGNS=$(cd "$(dirname "$0")" && pwd)
while [ ! -f "$CAMPAIGNS/common.sh" ]; do CAMPAIGNS=$(dirname "$CAMPAIGNS"); done
SUITE=$(dirname "$CAMPAIGNS")                      # bgp_evpn_capstone
TOPOTESTS=$(dirname "$SUITE")                      # tests/topotests
SUMMARIZE=$CAMPAIGNS/summarize
OUT=${OUT:-/tmp/overnight}
RUNS=${RUNS:-/tmp/capstone-inject}
mkdir -p "$OUT/logs" "$RUNS"

# A running topotest: a python process whose command line runs pytest. Matching only the start of
# the command line keeps shells and sudo wrappers that merely mention pytest out of it.
PYTEST_PATTERN='^[^ ]*python3?[^ ]* (-m pytest|[^ ]*/pytest) -s'

# Wait until no other topotest is running.
wait_idle() {
  while pgrep -f "$PYTEST_PATTERN" >/dev/null; do sleep 5; done
}

# The newest run directory.
latest_run() {
  ls -td "$RUNS"/*/ 2>/dev/null | head -1
}

# Lines of a list file, without comments and blank lines.
list_lines() {
  grep -v '^[[:space:]]*\(#\|$\)' "$1"
}

stop_pytest() {
  sudo pkill -INT -f "$PYTEST_PATTERN"; sleep 60; sudo pkill -9 -f "$PYTEST_PATTERN"
}

# Routers left behind by a stopped run would distort the next one.
clean_leftovers() {
  if pgrep -f "munet/mutini[.]py" >/dev/null && ! pgrep -f "$PYTEST_PATTERN" >/dev/null; then
    sudo pkill -TERM -f "^/usr/lib/frr/(zebra|bgpd|staticd|mgmtd|watchfrr)"; sleep 3
    sudo pkill -TERM -f "munet/mutini[.]py"; sleep 5; sudo pkill -9 -f "munet/mutini[.]py"
  fi
}

# run_injected LABEL HOSTS WAVES SPINES PROFILE [ENV=value ...]
#
# One injected-churn run: HOSTS hosts learned on the leaves, then WAVES waves of moves, then the
# scenarios named in CAPSTONE_INJECT_SCENARIOS. PROFILE is reference (no BMP) or bmp (BMP route
# mirroring, needed to count routes). Fabric size comes from LEAVES (default 4) and PLANES
# (default 1). Extra ENV=value words are passed to the test and override the defaults here.
# The run stops early when memory, disk or MAXSEC (default 4 h) run out; TIMEOUT (default 900 s)
# caps each wait for the fabric to converge. Sets RUN_DIR and RUN_STATUS, and prints a summary.
run_injected() {
  label=$1 hosts=$2 waves=$3 spines=$4 profile=$5; shift 5
  experiment=$(printf '{"robots":4,"active":4,"leaves":%s,"spines":%s,"planes":%s,"cycles":1,"interval":10,"recovery":5,"pattern":"burst","profile":"%s","capture":false,"mobility":"prewired"}' \
    "${LEAVES:-4}" "$spines" "${PLANES:-1}" "$profile")
  log=$OUT/logs/$label.log
  (cd "$TOPOTESTS" && sudo -E env CAPSTONE_EXPERIMENT="$experiment" MOBILITY_HOLD_SECONDS=0 ENABLE_LIVE_ROUTE_GRAPH=false \
      EVPN_MONITOR_OUTPUT="$RUNS" CAPSTONE_INJECT_HOSTS="$hosts" CAPSTONE_INJECT_WAVES="$waves" \
      CAPSTONE_INJECT_TIMEOUT="${TIMEOUT:-900}" CAPSTONE_ZEBRA_OPTS="-s 90000000" \
      CAPSTONE_DEFER_BMP=1 CAPSTONE_SKIP_BMP_DECODE=1 "$@" \
      python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py > "$log" 2>&1) & pid=$!
  MIN_FREE_KB=99999999; started=$(date +%s); RUN_STATUS=""
  while [ -d /proc/$pid ]; do
    free=$(awk '/MemAvailable/{print $2}' /proc/meminfo); [ "$free" -lt "$MIN_FREE_KB" ] && MIN_FREE_KB=$free
    if [ "$free" -lt 900000 ]; then RUN_STATUS=LOW-MEMORY
    elif [ $(( $(date +%s) - started )) -gt "${MAXSEC:-14400}" ]; then RUN_STATUS=TIME-LIMIT
    elif [ "$(df --output=avail -k /tmp | tail -1)" -lt 1500000 ]; then RUN_STATUS=LOW-DISK; fi
    if [ -n "$RUN_STATUS" ]; then echo "  $RUN_STATUS: stopping"; stop_pytest; break; fi
    sleep 1
  done
  wait $pid 2>/dev/null
  clean_leftovers
  WALL_S=$(( $(date +%s) - started ))
  RUN_DIR=$(latest_run)
  PYTEST_RESULT=$(grep -oE '[0-9]+ (passed|failed)[^=]*' "$log" | tail -1)
  echo "  pytest: $PYTEST_RESULT  min MemAvailable $MIN_FREE_KB kB  wall ${WALL_S}s $RUN_STATUS"
  grep -E "^E  |Error|Traceback" "$log" | head -4 | sed 's/^/  /'
  echo "  run $(basename "$RUN_DIR")"
  python3 "$SUMMARIZE/injsum.py" "$RUN_DIR"
}

# count_routes RUN_DIR: count the RT-2 routes each router received per wave from the raw BMP
# captures (collectors/inject_count.py), into RUN_DIR/inject_count.json. Needs PROFILE=bmp.
count_routes() {
  sudo nice -n 10 python3 "$SUITE/collectors/inject_count.py" "$1"
}
