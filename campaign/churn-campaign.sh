#!/bin/sh
# Overnight route-churn campaign (serial). Each line: label hosts waves spines profile [env...]
T=900; START=$(date +%s); SUM=/tmp/overnight/churn-summary.log; mkdir -p /tmp/overnight
r() {
  export TIMEOUT=$T
  avail=$(df --output=avail -k /tmp | tail -1)
  [ "$avail" -lt 2000000 ] && { echo "$(date +%T) STOP: disk low ($avail kB)" >> $SUM; exit 0; }
  echo "=== $(date +%T) $*" >> $SUM
  sh /tmp/inj.sh "$@" > /tmp/overnight/last.txt 2>&1; cat /tmp/overnight/last.txt >> $SUM
  grep -q "NOT CONVERGED\|LOW MEMORY\|LOW DISK\|TIME LIMIT\|no injected_churn" /tmp/overnight/last.txt && return 1 || return 0
}
# 0. Stuck-wave hunt: the 400-host random-subset setup that stalled once (wave 16, run 1d4898e33659)
for seed in; do T=180; r hunt400-s$seed 400 25 2 reference CAPSTONE_INJECT_FRACTION=0.3 CAPSTONE_INJECT_SETTLE=10 CAPSTONE_INJECT_SEED=$seed; done
# 1. Random-subset churn at scale: does updates/move keep rising? leaks?
T=900; : r frac8k     8000 150 2 reference CAPSTONE_INJECT_FRACTION=0.1 CAPSTONE_INJECT_SETTLE=10
: r frac16k-4sp 16000 60 4 reference CAPSTONE_INJECT_FRACTION=0.1 CAPSTONE_INJECT_SETTLE=10
# 2. Overlapping churn: next wave every N s whether converged or not, then a final convergence check
T=900; r overlap16k-1s   16000 120 2 reference CAPSTONE_INJECT_FRACTION=0.05 CAPSTONE_INJECT_PERIOD=1
r overlap16k-0.25 16000 240 2 reference CAPSTONE_INJECT_FRACTION=0.05 CAPSTONE_INJECT_PERIOD=0.25
r overlap32k-1s   32000 120 2 reference CAPSTONE_INJECT_FRACTION=0.05 CAPSTONE_INJECT_PERIOD=1
# 3. Spine fan-out with full waves
r full16k-4sp 16000 4 4 reference
r full16k-8sp 16000 4 8 reference
# 4. Host-count ramp, full waves, until it breaks
for h in 24000 32000 40000 48000 56000 64000; do
  r ramp$h $h 4 2 reference || { echo "$(date +%T) ramp stopped at $h" >> $SUM; break; }
done
# 5. Long soak for leaks and drift: random subsets for up to 4 h
export MAXSEC=14400; r soak8k 8000 2000 2 reference CAPSTONE_INJECT_FRACTION=0.2 CAPSTONE_INJECT_SETTLE=5
# 6. Use the rest of the night on more stuck-wave hunts (faster cadence, 1000 hosts)
T=180; seed=10; while [ $(date +%s) -lt $(( START + 11*3600 )) ]; do T=180; r hunt1k-s$seed 1000 30 2 reference CAPSTONE_INJECT_FRACTION=0.3 CAPSTONE_INJECT_SETTLE=5 CAPSTONE_INJECT_SEED=$seed; seed=$((seed+1)); done
echo "$(date +%T) campaign finished" >> $SUM
