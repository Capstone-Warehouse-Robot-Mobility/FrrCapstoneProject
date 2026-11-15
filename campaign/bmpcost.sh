#!/bin/sh
# The same two waves with BMP route mirroring off (reference) and on (bmp), at two sizes.
for h in 4000 8000; do for prof in reference bmp; do
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  TIMEOUT=400 sh /tmp/inj.sh bmpcost-$prof-$h $h 2 2 $prof CAPSTONE_ZEBRA_OPTS="-s 90000000" > /tmp/overnight/bmpcost-$prof-$h.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1)
  echo "BMPCOST $prof $h $(basename $d)" >> /tmp/overnight/bmpcost.txt
done; done
echo "BMPCOST DONE" >> /tmp/overnight/bmpcost.txt
