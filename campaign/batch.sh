#!/bin/sh
# 4,000 robots in the fabric, BMP on, 2 spines, 2 rounds; only part of them move each round.
# Records "BATCH <fraction> <run>" and counts BMP routes per wave into the UI cache.
for f in "$@"; do
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  TIMEOUT=500 sh /tmp/inj.sh batch-$f 4000 2 2 bmp CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_INJECT_FRACTION=$f > /tmp/overnight/batch-$f.sum 2>&1
  r=$(basename $(ls -td /tmp/capstone-inject/*/ | head -1))
  echo "BATCH $f $r" >> /tmp/overnight/batch.txt
  sh /tmp/camp/count-bmp.sh $r >> /tmp/overnight/bmpcount.out 2>&1
done
echo "BATCH DONE" >> /tmp/overnight/batch.txt
