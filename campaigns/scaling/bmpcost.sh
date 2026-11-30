#!/bin/sh
# What BMP costs: the same two waves with BMP route mirroring off (reference) and on (bmp).
#
# usage: sh campaigns/scaling/bmpcost.sh [HOSTS ...]      default: 4000 8000
# Appends "BMPCOST <profile> <hosts> <run>" to $OUT/bmpcost.txt (the UI's /bgp-faults/bmp-cost reads it).
. "$(dirname "$0")/../common.sh"
for hosts in ${*:-4000 8000}; do for profile in reference bmp; do
  wait_idle
  TIMEOUT=400 run_injected "bmpcost-$profile-$hosts" "$hosts" 2 2 "$profile" > "$OUT/logs/bmpcost-$profile-$hosts.sum" 2>&1
  [ "$profile" = bmp ] && count_routes "$RUN_DIR" >> "$OUT/logs/bmpcost-$profile-$hosts.sum" 2>&1
  echo "BMPCOST $profile $hosts $(basename "$RUN_DIR")" >> "$OUT/bmpcost.txt"
done; done
