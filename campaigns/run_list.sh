#!/bin/sh
# Injected-churn scenarios from a list, one run per line, serially.
#
# usage: [ROUNDS=n] sh campaigns/run_list.sh LIST
# Each line: label hosts spines scenarios [ENV=value ...]
#   scenarios  comma-separated names from scenarios/injected_churn.py, or "-" for plain moves
#   ENV=value  passed to the test, for example CAPSTONE_INJECT_WAVES=4 or CAPSTONE_INJECT_FRACTION=0.1
# PROFILE (default reference) and TIMEOUT (default 400 s per convergence wait) apply to every line.
#
# Appends one line per run to $OUT/<list name>-results.txt, followed by one line per scenario
# (campaigns/summarize/bgpline.py), and keeps each router's BGP logs in $OUT/logs/<label>/.
. "$(dirname "$0")/common.sh"
[ -f "$1" ] || { sed -n '2,12p' "$0"; exit 2; }
RESULTS=$OUT/$(basename "$1" .list)-results.txt
LOGDIR=/tmp/topotests/bgp_evpn_capstone.test_evpn_capstone
round=1
while [ "$round" -le "${ROUNDS:-1}" ]; do
  list_lines "$1" | while read -r label hosts spines scenarios rest; do
    [ "${ROUNDS:-1}" -gt 1 ] && label=$label-r$round
    wait_idle
    set -- ; [ "$scenarios" != - ] && set -- CAPSTONE_INJECT_SCENARIOS="$scenarios"
    # shellcheck disable=SC2086  # rest holds ENV=value words
    TIMEOUT=${TIMEOUT:-400} run_injected "$label" "$hosts" 0 "$spines" "${PROFILE:-reference}" "$@" $rest > "$OUT/logs/$label.sum" 2>&1
    [ "${PROFILE:-reference}" = bmp ] && count_routes "$RUN_DIR" >> "$OUT/logs/$label.sum" 2>&1
    {
      echo "### $label hosts=$hosts spines=$spines scenarios=$scenarios $(basename "$RUN_DIR") $PYTEST_RESULT min MemAvailable $MIN_FREE_KB kB wall ${WALL_S}s $RUN_STATUS"
      python3 "$SUMMARIZE/bgpline.py" "$RUN_DIR"
      ls "$LOGDIR"/*/*core* 2>/dev/null | head -3
    } >> "$RESULTS" 2>&1
    mkdir -p "$OUT/logs/$label"
    for router in "$LOGDIR"/*/; do
      name=$(basename "$router")
      cp "$router/bgp-debug.log" "$OUT/logs/$label/$name.log" 2>/dev/null
      cp "$router/bgpd.log" "$OUT/logs/$label/$name.bgpd.log" 2>/dev/null
    done
  done
  round=$((round + 1))
done
echo "LIST DONE $1" >> "$RESULTS"
