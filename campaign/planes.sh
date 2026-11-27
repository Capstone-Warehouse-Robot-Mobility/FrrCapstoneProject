#!/bin/sh
# Multi-plane EVPN runs (Experiment.planes), same workload as the stuck-robot runs: robots move
# every `period` seconds, rate*period of them per wave, whether or not the fabric has caught up,
# for `waves` waves; then one final wait and a per-robot check of every leaf (final-verify.json).
#
# usage: sh campaign/planes.sh campaign/planes.list
# Each list line: label planes spines leaves hosts rate period waves seed
# Results stay under $OUT (default ~/capstone-runs), not /tmp, so a WSL restart keeps them.
# PROFILE=bmp mirrors every route with BMP and counts each router's routes per wave (inject_count.py), so
# with period=1 the route changes each leaf handles per second; summarise with planes_rate_summary.py.
# DAD_OFF=1 turns duplicate-address detection off (fast repeated moves would flag every robot).
# TIMEOUT (seconds, default 600) caps the final wait for every leaf to be right; a run still wrong
# after it is reported as not caught up.
HERE=$(cd "$(dirname "$0")/.." && pwd)            # bgp_evpn_capstone
TOPO=$(cd "$HERE/.." && pwd)                       # tests/topotests
OUT=${OUT:-$HOME/capstone-runs}
RUNS=$OUT/runs; mkdir -p "$RUNS"
RESULTS=$OUT/planes-results.txt
PROFILE=${PROFILE:-reference}

while read label P SP L H RATE PERIOD WAVES SEED; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  F=$(python3 -c "print(min(1.0, $RATE * $PERIOD / $H))")
  exp=$(printf '{"robots":4,"active":4,"leaves":%s,"spines":%s,"planes":%s,"cycles":1,"interval":10,"recovery":5,"pattern":"burst","profile":"%s","capture":false,"mobility":"prewired"}' "$L" "$SP" "$P" "$PROFILE")
  log=$OUT/$label.log
  t0=$(date +%s); minfree=99999999
  ( cd "$TOPO" && sudo env CAPSTONE_EXPERIMENT="$exp" MOBILITY_HOLD_SECONDS=0 ENABLE_LIVE_ROUTE_GRAPH=false \
      EVPN_MONITOR_OUTPUT="$RUNS" CAPSTONE_INJECT_HOSTS="$H" CAPSTONE_INJECT_WAVES="$WAVES" CAPSTONE_INJECT_TIMEOUT="${TIMEOUT:-600}" \
      CAPSTONE_DEFER_BMP=1 CAPSTONE_SKIP_BMP_DECODE=1 CAPSTONE_ZEBRA_OPTS="-s 90000000" \
      CAPSTONE_INJECT_SEED="${SEED:-1}" CAPSTONE_INJECT_LIGHT=1 CAPSTONE_INJECT_PERIOD="$PERIOD" CAPSTONE_INJECT_FRACTION="$F" \
      CAPSTONE_VERIFY_FINAL=1 CAPSTONE_DAD_OFF="${DAD_OFF:-0}" python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py > "$log" 2>&1 ) & RP=$!
  stopped=""
  while [ -d /proc/$RP ]; do
    a=$(awk '/MemAvailable/{print $2}' /proc/meminfo); [ "$a" -lt "$minfree" ] && minfree=$a
    if [ "$a" -lt 900000 ]; then stopped="LOW-MEMORY"; elif [ $(( $(date +%s) - t0 )) -gt ${MAXSEC:-14400} ]; then stopped="TIME-LIMIT"; fi
    if [ -n "$stopped" ]; then sudo pkill -INT -f "pytest -[s]"; sleep 60; sudo pkill -9 -f "pytest -[s]"; break; fi
    sleep 1
  done
  wait $RP 2>/dev/null
  # Leftover routers from a stopped run would distort the next one.
  if pgrep -f "munet/mutini[.]py" >/dev/null && ! pgrep -f "pytest -[s]" >/dev/null; then
    sudo pkill -TERM -f "^/usr/lib/frr/(zebra|bgpd|staticd|mgmtd|watchfrr)"; sleep 3
    sudo pkill -TERM -f "munet/mutini[.]py"; sleep 5; sudo pkill -9 -f "munet/mutini[.]py"; fi
  d=$(ls -td "$RUNS"/*/ 2>/dev/null | head -1)
  case $PROFILE in *bmp*) sudo nice -n 10 python3 "$HERE/inject_count.py" "$d" > "$OUT/$label.count" 2>&1;; esac
  echo "### $label planes=$P spines=$SP leaves=$L hosts=$H rate=$RATE period=$PERIOD seed=${SEED:-1} profile=$PROFILE dad_off=${DAD_OFF:-0} $(basename "$d") $(grep -oE '[0-9]+ (passed|failed)[^=]*' "$log" | tail -1) min MemAvailable $minfree kB wall $(( $(date +%s) - t0 ))s ${stopped}" >> "$RESULTS"
done < "$1"
echo "LIST DONE $1" >> "$RESULTS"
