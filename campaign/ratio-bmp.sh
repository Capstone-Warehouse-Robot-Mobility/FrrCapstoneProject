#!/bin/sh
# BMP-counted copy of the proportional sweep (ratio.sh): each line "label spines leaves hosts".
# One wave in which every robot moves one leaf, with BMP route mirroring on, then the type-2
# routes every router received are decoded and counted (count-bmp.sh). BMP adds CPU, so use
# these runs for route counts only, and ratio.sh's for CPU and timing.
O=/tmp/overnight
while read label SP L H; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  LEAVES=$L TIMEOUT=900 sh /tmp/inj.sh rbmp-$label $H 1 $SP bmp CAPSTONE_ZEBRA_OPTS="-s 90000000" > $O/rbmp-$label.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1); r=$(basename $d)
  sh /tmp/camp/count-bmp.sh $r >> $O/rbmp-count.out 2>&1
  echo "### $label spines=$SP leaves=$L hosts=$H $r $(grep -oE '[0-9]+ (passed|failed)[^=]*' $O/rbmp-$label.log | tail -1)" >> $O/ratio-bmp-results.txt
done < $1
echo "LIST DONE $1" >> $O/ratio-bmp-results.txt
