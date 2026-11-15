#!/bin/sh
# One move of 4,000 robots, BMP on, with the BGP wait timer (MRAI, whole seconds) at several values.
# Records "MRAI <spines> <seconds> <run>" in /tmp/overnight/mrai.txt, then counts routes and packing.
# usage: mrai.sh "<spines...>" "<seconds...>"
for sp in $1; do for m in $2; do
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  TIMEOUT=600 sh /tmp/inj.sh mrai-$sp-$m 4000 1 $sp bmp CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_BGP_MRAI=$m > /tmp/overnight/mrai-$sp-$m.sum 2>&1
  r=$(basename $(ls -td /tmp/capstone-inject/*/ | head -1))
  echo "MRAI $sp $m $r" >> /tmp/overnight/mrai.txt
  sh /tmp/camp/count-bmp.sh $r >> /tmp/overnight/bmpcount.out 2>&1
  nice -n 19 python3 /home/frr/frr/tests/topotests/bgp_evpn_capstone/campaign/packing_probe.py /tmp/capstone-inject/$r 0 >> /tmp/overnight/mrai-probe.out 2>&1
done; done
echo "MRAI DONE" >> /tmp/overnight/mrai.txt
