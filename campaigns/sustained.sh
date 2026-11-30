#!/bin/sh
# Sustained moves: after the initial learn, every PERIOD seconds RATE x PERIOD random robots move,
# whether or not the fabric has caught up, for WAVES periods; then one final wait and a per-robot
# check of every leaf (final-verify files in the run directory).
#
# usage: [PROFILE=bmp] [DAD_OFF=1] [TIMEOUT=s] sh campaigns/sustained.sh LIST
# Each line: label planes spines leaves hosts rate period waves seed [ENV=value ...]
#   spines and leaves are totals across all planes.
# PROFILE=bmp also counts the routes each router received per wave, which gives route changes per
# second when the period is 1 s. DAD_OFF=1 turns duplicate-address detection off (fast repeated
# moves would flag every robot). TIMEOUT (default 600 s) caps the final wait; a run still wrong
# after it is reported as not caught up.
# Lists: lists/scaling/knee.list and lists/planes/planes.list, planes-ctl.list, planes-rates.list.
#
# Appends one line per run to $OUT/<list name>-results.txt.
. "$(dirname "$0")/common.sh"
[ -f "$1" ] || { sed -n '2,16p' "$0"; exit 2; }
RESULTS=$OUT/$(basename "$1" .list)-results.txt
PROFILE=${PROFILE:-reference}
list_lines "$1" | while read -r label planes spines leaves hosts rate period waves seed rest; do
  wait_idle
  fraction=$(python3 -c "print(min(1.0, $rate * $period / $hosts))")
  # shellcheck disable=SC2086  # rest holds ENV=value words
  PLANES=$planes LEAVES=$leaves TIMEOUT=${TIMEOUT:-600} run_injected "$label" "$hosts" "$waves" "$spines" "$PROFILE" \
    CAPSTONE_INJECT_SEED="${seed:-1}" CAPSTONE_INJECT_LIGHT=1 CAPSTONE_INJECT_PERIOD="$period" \
    CAPSTONE_INJECT_FRACTION="$fraction" CAPSTONE_VERIFY_FINAL=1 CAPSTONE_DAD_OFF="${DAD_OFF:-0}" $rest > "$OUT/logs/$label.sum" 2>&1
  [ "$PROFILE" = bmp ] && count_routes "$RUN_DIR" >> "$OUT/logs/$label.sum" 2>&1
  echo "### $label planes=$planes spines=$spines leaves=$leaves hosts=$hosts rate=$rate period=$period seed=${seed:-1} profile=$PROFILE dad_off=${DAD_OFF:-0} $rest $(basename "$RUN_DIR") $PYTEST_RESULT min MemAvailable $MIN_FREE_KB kB wall ${WALL_S}s $RUN_STATUS" >> "$RESULTS"
done
echo "LIST DONE $1" >> "$RESULTS"
