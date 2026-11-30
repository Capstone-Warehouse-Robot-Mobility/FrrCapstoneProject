#!/bin/sh
# BGP advertisement interval (MRAI): one move of 4,000 robots with BMP on, for each spine count
# and MRAI value; then counts routes and how they were packed into UPDATE messages.
#
# usage: sh campaigns/scaling/mrai.sh "SPINES ..." "SECONDS ..."    example: ... "2 4" "0 1 2 5"
# Appends "MRAI <spines> <seconds> <run>" to $OUT/mrai.txt (the UI's /bgp-faults/mrai reads it).
. "$(dirname "$0")/../common.sh"
[ $# -eq 2 ] || { sed -n '2,7p' "$0"; exit 2; }
for spines in $1; do for seconds in $2; do
  wait_idle
  TIMEOUT=600 run_injected "mrai-$spines-$seconds" 4000 1 "$spines" bmp CAPSTONE_BGP_MRAI="$seconds" > "$OUT/logs/mrai-$spines-$seconds.sum" 2>&1
  count_routes "$RUN_DIR" >> "$OUT/logs/mrai-$spines-$seconds.sum" 2>&1
  echo "MRAI $spines $seconds $(basename "$RUN_DIR")" >> "$OUT/mrai.txt"
  sudo nice -n 19 python3 "$SUMMARIZE/packing_probe.py" "$RUN_DIR" 0 >> "$OUT/logs/mrai-packing.out" 2>&1
done; done
