#!/bin/sh
# BBM vs MBB handover with real robot hosts (prewired mobility) and the controller
# pinging every robot every 20 ms. Each line "label handover robots cycles interval hold seed".
# Results: /tmp/overnight/mbb-results.txt, reachability.json in each run directory.
O=/tmp/overnight OUT=/tmp/capstone-mbb; mkdir -p $O $OUT
while read label HO R C I HOLD SEED; do
  [ -z "$label" ] && continue; case $label in \#*) continue;; esac
  while pgrep -f "pytest -[s]" >/dev/null; do sleep 5; done
  exp=$(printf '{"robots":%s,"active":%s,"leaves":4,"spines":2,"cycles":%s,"interval":%s,"recovery":15,"pattern":"burst","profile":"reference","capture":false,"mobility":"prewired","handover":"%s","mbb_hold":%s,"probe":true,"seed":%s}' $R $R $C $I $HO $HOLD $SEED)
  cd /home/frr/frr/tests/topotests
  sudo -E env CAPSTONE_EXPERIMENT="$exp" MOBILITY_HOLD_SECONDS=0 ENABLE_LIVE_ROUTE_GRAPH=false EVPN_MONITOR_OUTPUT=$OUT \
    CAPSTONE_CONSISTENCY=1 CAPSTONE_ACCESS_PREP=${PREP:-1} timeout 1500 python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py > $O/mbb-$label.log 2>&1
  d=$(ls -td $OUT/*/ | head -1)
  s=$(python3 -c "import json,sys; r=json.load(open('$d/reachability.json')); print('moves=%d lost=%d moves_with_loss=%d median_ms=%s p95_ms=%s max_ms=%s' % (r['moves'], r['lost'], r['moves_with_loss'], r['median_outage_ms'], r['p95_outage_ms'], r['max_outage_ms']))" 2>&1 | tail -1)
  echo "### $label handover=$HO robots=$R cycles=$C interval=$I hold=$HOLD seed=$SEED $(basename $d) $(grep -oE '[0-9]+ (passed|failed)[^=]*' $O/mbb-$label.log | tail -1) $s" >> $O/mbb-results.txt
done < $1
echo "LIST DONE $1" >> $O/mbb-results.txt
