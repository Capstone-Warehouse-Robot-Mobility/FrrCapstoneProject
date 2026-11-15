#!/bin/sh
# One counted wave (BMP route mirroring) per spine count: adverts and withdrawals per move.
for sp in 1 2 4 6; do
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  TIMEOUT=400 sh /tmp/inj.sh bmp-spines-$sp 4000 1 $sp bmp CAPSTONE_ZEBRA_OPTS="-s 90000000" > /tmp/overnight/bmp-spines-$sp.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1)
  python3 -c "
import sys,json
sys.path.insert(0,'/home/frr/frr/tests/topotests/bgp_evpn_capstone')
from inject_count import main
from pathlib import Path
main(Path('$d'), Path('$d')/'inject_count.json')
print('BMPSPINES $sp', '$d', open('$d/inject_count.json').read()[:1500])" >> /tmp/overnight/bmp-spines.txt 2>&1
done
echo "BMP DONE" >> /tmp/overnight/bmp-spines.txt
