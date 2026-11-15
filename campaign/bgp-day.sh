#!/bin/sh
# Day-long bgpd hunt, serial. Each line: label hosts spines scenarios [ENV=val ...]. usage: bgp-day.sh <list file>
O=/tmp/overnight
while read label H SP S rest; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  TIMEOUT=400 sh /tmp/inj.sh day-$label $H 0 $SP reference CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_INJECT_SCENARIOS=$S $rest > $O/day-$label.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1)
  { echo "### $label hosts=$H spines=$SP $(basename $d) $(grep -oE '[0-9]+ (passed|failed)[^=]*' $O/day-$label.log | tail -1)"; python3 /tmp/camp/bgpline.py $d; } >> $O/day-results.txt 2>&1
  mkdir -p $O/day-logs/$label; for n in spine1 spine2 leaf1 leaf2 leaf3 leaf4 leaf5; do cp /tmp/topotests/bgp_evpn_capstone.test_evpn_capstone/$n/bgp-debug.log $O/day-logs/$label/$n.log 2>/dev/null; cp /tmp/topotests/bgp_evpn_capstone.test_evpn_capstone/$n/bgpd.log $O/day-logs/$label/$n.bgpd.log 2>/dev/null; done
  ls /tmp/topotests/bgp_evpn_capstone.test_evpn_capstone/*/*core* 2>/dev/null | head -3 >> $O/day-results.txt
done < $1
echo "LIST DONE $1" >> $O/day-results.txt
