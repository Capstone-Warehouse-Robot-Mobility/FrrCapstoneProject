#!/bin/sh
# BMP route mirroring off (reference) vs on (bmp): two waves, 2 spines, more robot counts.
# The bmp runs are also counted into advertised/withdrawn routes per move for the UI.
# usage: bmpcost2.sh <hosts> ...
for h in "$@"; do for prof in reference bmp; do
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  TIMEOUT=500 sh /tmp/inj.sh bmpcost-$prof-$h $h 2 2 $prof CAPSTONE_ZEBRA_OPTS="-s 90000000" > /tmp/overnight/bmpcost-$prof-$h.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1); r=$(basename $d)
  echo "BMPCOST $prof $h $r" >> /tmp/overnight/bmpcost.txt
  [ $prof = bmp ] && sh /tmp/camp/count-bmp.sh $r >> /tmp/overnight/bmpcount.out 2>&1
done; done
echo "BMPCOST2 DONE" >> /tmp/overnight/bmpcost.txt
