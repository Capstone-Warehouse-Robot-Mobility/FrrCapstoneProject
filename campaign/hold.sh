#!/bin/sh
# Route-table size test: few leaves, many spines and robots, so one leaf holds as many route
# copies as this computer allows (2 per robot per spine). Each line "label spines leaves hosts".
# Records the leaves' bgpd/zebra memory once every robot is learned, then one move of every robot.
O=/tmp/overnight
while read label SP L H; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  LEAVES=$L TIMEOUT=900 sh /tmp/inj.sh hold-$label $H 1 $SP reference CAPSTONE_ZEBRA_OPTS="-s 90000000" > $O/hold-$label.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1)
  echo "### $label spines=$SP leaves=$L hosts=$H $(basename $d) $(grep -oE '[0-9]+ (passed|failed)[^=]*' $O/hold-$label.log | tail -1) $(grep -o 'min MemAvailable [0-9]* kB' $O/hold-$label.sum)" >> $O/hold-results.txt
done < $1
echo "LIST DONE $1" >> $O/hold-results.txt
