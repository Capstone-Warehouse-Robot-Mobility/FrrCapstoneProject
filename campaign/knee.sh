#!/bin/sh
# Sustained-rate ("knee") sweep: each line "label spines leaves hosts rate period waves [seed]".
# After the initial learn, every `period` seconds a random rate*period robots move, whether or
# not the fabric has caught up (overlapping churn), for `waves` periods; then one final wait
# for every leaf to be right. Below a router's ceiling its bgpd stays partly idle and the final
# wait is short; past it bgpd is busy all the time and the backlog shows up as a long final wait.
O=/tmp/overnight
while read label SP L H RATE PERIOD WAVES SEED; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  F=$(python3 -c "print(min(1.0, $RATE * $PERIOD / $H))")
  LEAVES=$L TIMEOUT=600 sh /tmp/inj.sh knee-$label $H $WAVES $SP reference CAPSTONE_ZEBRA_OPTS="-s 90000000" \
    CAPSTONE_INJECT_SEED=${SEED:-1} CAPSTONE_INJECT_LIGHT=1 CAPSTONE_INJECT_PERIOD=$PERIOD CAPSTONE_INJECT_FRACTION=$F > $O/knee-$label.sum 2>&1
  d=$(ls -td /tmp/capstone-inject/*/ | head -1)
  echo "### $label spines=$SP leaves=$L hosts=$H rate=$RATE period=$PERIOD seed=${SEED:-1} $(basename $d) $(grep -oE '[0-9]+ (passed|failed)[^=]*' $O/knee-$label.log | tail -1) $(grep -o 'min MemAvailable [0-9]* kB' $O/knee-$label.sum)" >> $O/knee-results.txt
done < $1
echo "LIST DONE $1" >> $O/knee-results.txt
