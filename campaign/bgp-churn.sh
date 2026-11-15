#!/bin/sh
# Finding 9 under continuous moves at small scale. usage: bgp-churn.sh <label> <hosts> <scenarios> [ENV=val ...]
label=$1; H=$2; S=$3; shift 3; O=/tmp/overnight
while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
TIMEOUT=300 sh /tmp/inj.sh bgp-$label $H 0 2 reference CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_INJECT_SCENARIOS=$S "$@" > $O/bgp-$label.sum 2>&1
d=$(ls -td /tmp/capstone-inject/*/ | head -1); echo "$label $(basename $d)" >> $O/bgp-runs.txt
python3 /tmp/bgpsum.py $d >> $O/bgp-$label.sum 2>&1
