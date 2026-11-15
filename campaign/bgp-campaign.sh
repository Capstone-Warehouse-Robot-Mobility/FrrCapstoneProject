#!/bin/sh
# bgpd fault campaign (serial). usage: bgp-campaign.sh <round> [hosts]
# Each run learns the hosts, then runs the listed bgpd scenarios; every scenario moves every
# host one leaf, disturbs bgpd mid-move and audits all BGP tables (bgp_audit.py).
R=${1:-1}; H=${2:-4000}; O=/tmp/overnight; mkdir -p $O
run() { label=$1; shift
  TIMEOUT=300 sh /tmp/inj.sh bgp-$label-r$R $H 0 2 reference CAPSTONE_ZEBRA_OPTS="-s 90000000" "$@" > $O/bgp-$label-r$R.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1); echo "$label r$R $(basename $d)" >> $O/bgp-runs.txt
  python3 /tmp/bgpsum.py $d >> $O/bgp-$label-r$R.sum 2>&1; }
run policy  CAPSTONE_INJECT_SCENARIOS=bgp:none,bgp:soft-leaf,bgp:soft-spines,bgp:rt-readd,bgp:vrf-rt-readd,bgp:rt-export-readd
run reach   CAPSTONE_INJECT_SCENARIOS=bgp:vtep-unreach,bgp:peer-shut,bgp:evpn-deactivate,bgp:rmap-deny,bgp:advvni-readd
run restart CAPSTONE_INJECT_SCENARIOS=bgp:spine-kill,bgp:leaf-kill,gr,bgp:leaf-kill,bgp:spine-kill
run leak    CAPSTONE_INJECT_SCENARIOS=bgpleak
