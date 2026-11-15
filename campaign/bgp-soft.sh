#!/bin/sh
# Repeat the spine soft-clear scenario and its variants. usage: bgp-soft.sh <round> [hosts]
R=${1:-1}; H=${2:-4000}; O=/tmp/overnight
while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
run() { label=$1; shift
  TIMEOUT=300 sh /tmp/inj.sh bgp-$label-r$R $H 0 2 reference CAPSTONE_ZEBRA_OPTS="-s 90000000" "$@" > $O/bgp-$label-r$R.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1); echo "$label r$R $(basename $d)" >> $O/bgp-runs.txt
  python3 /tmp/bgpsum.py $d >> $O/bgp-$label-r$R.sum 2>&1; }
run softmix  CAPSTONE_INJECT_SCENARIOS=bgp:softout-spines,bgp:softin-spines,bgp:soft-spines
run softout  CAPSTONE_INJECT_SCENARIOS=bgp:softout-spines,bgp:softout-spines,bgp:softout-spine1
run softdbg  CAPSTONE_INJECT_SCENARIOS=bgpdebug,bgp:softout-spines,bgp:soft-spines
