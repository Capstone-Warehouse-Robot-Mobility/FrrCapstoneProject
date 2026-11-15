#!/bin/sh
# Second bgpd batch: bgpd kills with and without graceful restart, memory-leak cycles,
# split tenant-VRF routes, zebra restart audited from bgpd's side. usage: bgp-campaign2.sh <round> [hosts]
R=${1:-1}; H=${2:-4000}; O=/tmp/overnight
while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
run() { label=$1; shift
  TIMEOUT=300 sh /tmp/inj.sh bgp-$label-r$R $H 0 2 reference CAPSTONE_ZEBRA_OPTS="-s 90000000" "$@" > $O/bgp-$label-r$R.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1); echo "$label r$R $(basename $d)" >> $O/bgp-runs.txt
  python3 /tmp/bgpsum.py $d >> $O/bgp-$label-r$R.sum 2>&1; }
run restart CAPSTONE_INJECT_SCENARIOS=bgp:spine-kill,bgp:leaf-kill,gr,bgp:leaf-kill,bgp:spine-kill
run split   CAPSTONE_INJECT_SCENARIOS=vrfsplit,vrfsplit,bgp:zebra-kill
run leak    CAPSTONE_INJECT_SCENARIOS=bgpleak
