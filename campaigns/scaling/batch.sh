#!/bin/sh
# Batch size: 4,000 robots, BMP on, 2 spines, 2 rounds; only FRACTION of the robots move each round.
#
# usage: sh campaigns/scaling/batch.sh FRACTION ...      example: ... 0.025 0.125 0.25 0.5 1.0
# Appends "BATCH <fraction> <run>" to $OUT/batch.txt (the UI's /bgp-faults/batch-size reads it).
. "$(dirname "$0")/../common.sh"
[ $# -ge 1 ] || { sed -n '2,6p' "$0"; exit 2; }
for fraction in "$@"; do
  wait_idle
  TIMEOUT=500 run_injected "batch-$fraction" 4000 2 2 bmp CAPSTONE_INJECT_FRACTION="$fraction" > "$OUT/logs/batch-$fraction.sum" 2>&1
  count_routes "$RUN_DIR" >> "$OUT/logs/batch-$fraction.sum" 2>&1
  echo "BATCH $fraction $(basename "$RUN_DIR")" >> "$OUT/batch.txt"
done
