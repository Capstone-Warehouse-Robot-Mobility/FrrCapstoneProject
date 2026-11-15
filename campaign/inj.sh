#!/bin/sh
# usage: inj.sh <label> <hosts> <waves> <spines> <profile> [ENV=val ...]   one injected run, memory-guarded
label=$1 hosts=$2 waves=$3 spines=$4 prof=$5; shift 5
OUT=/tmp/capstone-inject; mkdir -p $OUT
exp=$(printf '{"robots":4,"active":4,"leaves":%s,"spines":%s,"cycles":1,"interval":10,"recovery":5,"pattern":"burst","profile":"%s","capture":false,"mobility":"prewired"}' ${LEAVES:-4} $spines $prof)
cd /home/frr/frr/tests/topotests
log=/tmp/overnight/$label.log
sudo -E env CAPSTONE_EXPERIMENT="$exp" MOBILITY_HOLD_SECONDS=0 ENABLE_LIVE_ROUTE_GRAPH=false EVPN_MONITOR_OUTPUT=$OUT \
  CAPSTONE_INJECT_HOSTS=$hosts CAPSTONE_INJECT_WAVES=$waves CAPSTONE_INJECT_TIMEOUT=${TIMEOUT:-900} \
  CAPSTONE_DEFER_BMP=1 CAPSTONE_SKIP_BMP_DECODE=1 "$@" \
  python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py > $log 2>&1 & RP=$!
minfree=99999999; t0=$(date +%s)
while [ -d /proc/$RP ]; do
  a=$(awk '/MemAvailable/{print $2}' /proc/meminfo); [ "$a" -lt "$minfree" ] && minfree=$a
  if [ "$a" -lt 900000 ]; then echo "  LOW MEMORY $a kB after $(( $(date +%s)-t0 ))s: stopping"; sudo pkill -INT -f "pytest -[s]"; sleep 60; sudo pkill -9 -f "pytest -[s]"; break; fi
  if [ $(( $(date +%s)-t0 )) -gt ${MAXSEC:-14400} ]; then echo "  TIME LIMIT: stopping"; sudo pkill -INT -f "pytest -[s]"; sleep 60; sudo pkill -9 -f "pytest -[s]"; break; fi
  if [ $(df --output=avail -k /tmp | tail -1) -lt 1500000 ]; then echo "  LOW DISK: stopping"; sudo pkill -INT -f "pytest -[s]"; sleep 60; sudo pkill -9 -f "pytest -[s]"; break; fi
  sleep 1
done
wait $RP 2>/dev/null
if pgrep -f "munet/mutini[.]py" >/dev/null && ! pgrep -f "pytest -[s]" >/dev/null; then
  sudo pkill -TERM -f "^/usr/lib/frr/(zebra|bgpd|staticd|mgmtd|watchfrr)"; sleep 3; sudo pkill -TERM -f "munet/mutini[.]py"; sleep 5; sudo pkill -9 -f "munet/mutini[.]py"; fi
echo "  pytest: $(grep -E '[0-9]+ (passed|failed)' $log | tail -1)  min MemAvailable ${minfree} kB  wall $(( $(date +%s)-t0 ))s"
grep -E "^E  |Error|Traceback" $log | head -4 | sed 's/^/  /'
d=$(ls -td $OUT/*/ | head -1); echo "  run $(basename $d)"
python3 /tmp/injsum.py $d
