#!/bin/sh
# Picks up after the 10-spine run: record its result line, then the advert/withdrawal sweep.
while pgrep -f "pytest -[s]" >/dev/null || pgrep -f "inj.s[h] day-spines-10" >/dev/null; do sleep 10; done
d=$(ls -td /tmp/capstone-inject/*/ | head -1)
{ echo "### spines-10 hosts=4000 spines=10 $(basename $d) $(grep -oE '[0-9]+ (passed|failed)[^=]*' /tmp/overnight/day-spines-10.log | tail -1)"; python3 /tmp/camp/bgpline.py $d; } >> /tmp/overnight/day-results.txt 2>&1
sh /tmp/camp/spines-bmp.sh
