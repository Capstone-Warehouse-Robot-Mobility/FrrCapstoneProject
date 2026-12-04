#!/bin/sh
# After the sweep: for every run in the result files, count RT-2 per router per wave (inject_count.py) and
# replay the BMP captures for stale routes (bmp_replay.py), one run at a time at low priority.
# usage: sh /tmp/scale/post.sh RESULTS_TXT...
SUITE=/home/frr/frr/tests/topotests/bgp_evpn_capstone
for f in "$@"; do
  grep '^###' "$f" | grep -oE ' [0-9a-f]{12} ' | tr -d ' ' | while read -r run; do
    d=/tmp/capstone-inject/$run
    [ -f "$d/inject_count.json" ] || sudo nice -n 19 python3 "$SUITE/collectors/inject_count.py" "$d" > /dev/null 2>&1
    [ -f "$d/bmp_replay.json" ] || sudo nice -n 19 python3 /tmp/scale/bmp_replay.py "$d" > /dev/null 2>&1
    echo "$run count=$([ -f "$d/inject_count.json" ] && echo ok || echo FAIL) replay=$([ -f "$d/bmp_replay.json" ] && echo ok || echo FAIL)"
  done
done
