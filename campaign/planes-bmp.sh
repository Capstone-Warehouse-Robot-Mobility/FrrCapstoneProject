#!/bin/sh
# Multi-plane EVPN, exact route counts: every host moves one leaf once, BMP route mirroring on, then
# inject_count.py counts the type-2 routes each router received in that move. Compares one plane with
# partitioned planes at the same number of hosts and robot leaves (campaign/planes-bmp.list).
#
# usage: sh campaign/planes-bmp.sh campaign/planes-bmp.list
# Each list line: label planes spines leaves hosts   (spines and leaves are totals, as in Experiment)
# Then: python3 campaign/planes_summary.py $OUT > campaign/planes_measured.json
# Results stay under $OUT (default ~/capstone-runs/planes-bmp), not /tmp, so a WSL restart keeps them.
HERE=$(cd "$(dirname "$0")/.." && pwd)            # bgp_evpn_capstone
TOPO=$(cd "$HERE/.." && pwd)                       # tests/topotests
OUT=${OUT:-$HOME/capstone-runs/planes-bmp}
RUNS=$OUT/runs; mkdir -p "$RUNS"
RESULTS=$OUT/results.txt

while read label P SP L H; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  exp=$(printf '{"robots":4,"active":4,"leaves":%s,"spines":%s,"planes":%s,"cycles":1,"interval":10,"recovery":5,"pattern":"burst","profile":"bmp","capture":false,"mobility":"prewired"}' "$L" "$SP" "$P")
  log=$OUT/$label.log
  t0=$(date +%s); minfree=99999999
  # Same BMP settings as the injected page's "count exact routes" option.
  ( cd "$TOPO" && sudo env CAPSTONE_EXPERIMENT="$exp" MOBILITY_HOLD_SECONDS=0 ENABLE_LIVE_ROUTE_GRAPH=false \
      EVPN_MONITOR_OUTPUT="$RUNS" CAPSTONE_INJECT_HOSTS="$H" CAPSTONE_INJECT_WAVES=1 CAPSTONE_INJECT_TIMEOUT=900 \
      CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_DEFER_BMP=1 CAPSTONE_SKIP_BMP_DECODE=1 CAPSTONE_VERIFY_FINAL=1 \
      timeout 3600 python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py > "$log" 2>&1 ) & RP=$!
  stopped=""
  while [ -d /proc/$RP ]; do
    a=$(awk '/MemAvailable/{print $2}' /proc/meminfo); [ "$a" -lt "$minfree" ] && minfree=$a
    if [ "$a" -lt 900000 ]; then stopped="LOW-MEMORY"; sudo pkill -INT -f "pytest -[s]"; sleep 60; sudo pkill -9 -f "pytest -[s]"; break; fi
    sleep 1
  done
  wait $RP 2>/dev/null
  # Leftover routers from a stopped run would distort the next one.
  if pgrep -f "munet/mutini[.]py" >/dev/null && ! pgrep -f "pytest -[s]" >/dev/null; then
    sudo pkill -TERM -f "^/usr/lib/frr/(zebra|bgpd|staticd|mgmtd|watchfrr)"; sleep 3
    sudo pkill -TERM -f "munet/mutini[.]py"; sleep 5; sudo pkill -9 -f "munet/mutini[.]py"; fi
  d=$(ls -td "$RUNS"/*/ 2>/dev/null | head -1)
  # Captures are root-owned; writes inject_count.json next to them.
  sudo nice -n 10 python3 "$HERE/inject_count.py" "$d" > "$OUT/$label.count" 2>&1
  echo "### $label planes=$P spines=$SP leaves=$L hosts=$H $(basename "$d") $(grep -oE '[0-9]+ (passed|failed)[^=]*' "$log" | tail -1) minfree=${minfree}kB wall=$(( $(date +%s) - t0 ))s ${stopped}" >> "$RESULTS"
done < "$1"
echo "LIST DONE $1" >> "$RESULTS"
