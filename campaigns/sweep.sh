#!/bin/sh
# Fabric-size sweep: one fresh fabric per line, hosts learned, then WAVES moves of every host.
#
# usage: sh campaigns/sweep.sh LIST
# Each line: label planes spines leaves hosts waves profile [ENV=value ...]
#   spines and leaves are totals across all planes; profile is reference or bmp.
#   With profile bmp the RT-2 routes each router received are counted after the run.
# Lists: lists/scaling/ratio.list, ratio-bmp.list, hold.list and lists/planes/planes-bmp.list.
#
# Appends one line per run to $OUT/<list name>-results.txt (read by analysis/scaling_projection.py
# and the summaries in campaigns/summarize/).
. "$(dirname "$0")/common.sh"
[ -f "$1" ] || { sed -n '2,11p' "$0"; exit 2; }
RESULTS=$OUT/$(basename "$1" .list)-results.txt
list_lines "$1" | while read -r label planes spines leaves hosts waves profile rest; do
  wait_idle
  # shellcheck disable=SC2086  # rest holds ENV=value words
  PLANES=$planes LEAVES=$leaves run_injected "$label" "$hosts" "$waves" "$spines" "$profile" $rest > "$OUT/logs/$label.sum" 2>&1
  [ "$profile" = bmp ] && count_routes "$RUN_DIR" >> "$OUT/logs/$label.sum" 2>&1
  echo "### $label planes=$planes spines=$spines leaves=$leaves hosts=$hosts waves=$waves profile=$profile $(basename "$RUN_DIR") $PYTEST_RESULT min MemAvailable $MIN_FREE_KB kB wall ${WALL_S}s $RUN_STATUS" >> "$RESULTS"
done
echo "LIST DONE $1" >> "$RESULTS"
