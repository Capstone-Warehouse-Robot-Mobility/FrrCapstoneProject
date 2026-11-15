#!/bin/sh
# Spine "soft in" repeats with light bgpd logging (neighbor events, update groups). usage: bgp-soft2.sh <first> <last> [hosts]
H=${3:-4000}; O=/tmp/overnight
while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
for R in $(seq $1 $2); do
  TIMEOUT=300 sh /tmp/inj.sh bgp-softin-r$R $H 0 2 reference CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_INJECT_SCENARIOS=bgpdebuglight,bgp:softin-spines,bgp:softin-spines > $O/bgp-softin-r$R.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1); echo "softin r$R $(basename $d)" >> $O/bgp-runs.txt
  python3 /tmp/bgpsum.py $d >> $O/bgp-softin-r$R.sum 2>&1
  mkdir -p $O/softin-evidence/r$R; for n in spine1 spine2 leaf1 leaf2 leaf3 leaf4 leaf5; do cp /tmp/topotests/bgp_evpn_capstone.test_evpn_capstone/$n/bgp-debug.log $O/softin-evidence/r$R/$n.log 2>/dev/null; done
done
