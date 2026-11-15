#!/bin/sh
# Proportional fabric sweep: each line "label spines leaves hosts". One fresh fabric per line,
# hosts injected (wave -1 = initial learn), then every host moves one leaf once (bgp:none).
O=/tmp/overnight
while read label SP L H; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  LEAVES=$L TIMEOUT=900 sh /tmp/inj.sh ratio-$label $H 0 $SP reference CAPSTONE_ZEBRA_OPTS="-s 90000000" CAPSTONE_INJECT_SCENARIOS=bgp:none > $O/ratio-$label.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1)
  echo "### $label spines=$SP leaves=$L hosts=$H $(basename $d) $(grep -oE '[0-9]+ (passed|failed)[^=]*' $O/ratio-$label.log | tail -1) $(grep -o 'min MemAvailable [0-9]* kB' $O/ratio-$label.sum)" >> $O/ratio-results.txt
done < $1
echo "LIST DONE $1" >> $O/ratio-results.txt
