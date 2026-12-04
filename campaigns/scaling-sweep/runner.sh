#!/bin/sh
# campaigns/sustained.sh, with each run's BMP decoded right after it ends (inject_count + bmp_replay),
# never while a test is running.
# Run from the campaigns directory as:  sh -c '. /tmp/scale/runner.sh' sh LIST
. "$(dirname "$0")/common.sh"
LIST=$1
[ -f "$LIST" ] || { echo "usage: sh -c '. /tmp/scale/runner.sh' sh LIST"; exit 2; }
RESULTS=$OUT/$(basename "$LIST" .list)-results.txt
PROFILE=bmp
list_lines "$LIST" | while read -r label planes spines leaves hosts rate period waves seed rest; do
  grep -q "^### $label " "$RESULTS" 2>/dev/null && continue   # resumable
  wait_idle
  fraction=$(python3 -c "print(min(1.0, $rate * $period / $hosts))")
  # shellcheck disable=SC2086
  PLANES=$planes LEAVES=$leaves TIMEOUT=${TIMEOUT:-600} run_injected "$label" "$hosts" "$waves" "$spines" "$PROFILE" \
    CAPSTONE_INJECT_SEED="${seed:-1}" CAPSTONE_INJECT_LIGHT=1 CAPSTONE_INJECT_PERIOD="$period" \
    CAPSTONE_INJECT_FRACTION="$fraction" CAPSTONE_VERIFY_FINAL=1 CAPSTONE_DAD_OFF=0 $rest > "$OUT/logs/$label.sum" 2>&1
  # The run is over and its routers are gone: decode its BMP now, before the next run starts.
  sudo nice -n 10 python3 "$SUITE/collectors/inject_count.py" "$RUN_DIR" > /dev/null 2>&1
  sudo nice -n 10 python3 /tmp/scale/bmp_replay.py "$RUN_DIR" > /dev/null 2>&1
  echo "### $label planes=$planes spines=$spines leaves=$leaves hosts=$hosts rate=$rate period=$period seed=${seed:-1} profile=$PROFILE dad_off=0 $rest $(basename "$RUN_DIR") $PYTEST_RESULT min MemAvailable $MIN_FREE_KB kB wall ${WALL_S}s $RUN_STATUS" >> "$RESULTS"
done
echo "LIST DONE $LIST" >> "$RESULTS"
