#!/bin/sh
# Disk safeguard for the sweep. Once a minute: if free space on /tmp is below 15 GB and no test is running,
#   1) delete old run directories that are not in the sweep's result files (smoke tests, demo, replaced runs);
#   2) then gzip raw BMP captures of sweep runs that are already decoded (inject_count.json + bmp_replay.json).
# Never touches a run that is not yet decoded, and never acts while a test is running.
# usage (inside frr-dev): nohup sh /tmp/scale/diskguard.sh >> /tmp/scale/diskguard.log 2>&1 &
RUNS=/tmp/capstone-inject
LIMIT_KB=15000000
free_kb() { df --output=avail -k /tmp | tail -1; }
keep() { cat /tmp/scale/sweep-results.txt /tmp/scale/big-results.txt 2>/dev/null | grep -oE ' [0-9a-f]{12} ' | tr -d ' '; }
while true; do
  if [ "$(free_kb)" -lt "$LIMIT_KB" ] && ! pgrep -f '^python3 -m pytest -s' >/dev/null; then
    echo "$(date -u +%FT%TZ) low disk: $(free_kb) kB free"
    kept=$(keep)
    for d in $(ls -tr "$RUNS"); do
      [ "$(free_kb)" -ge "$LIMIT_KB" ] && break
      pgrep -f '^python3 -m pytest -s' >/dev/null && break
      echo "$kept" | grep -qx "$d" && continue
      echo "  delete old non-sweep run $d ($(du -sh "$RUNS/$d" | cut -f1))"; rm -rf "${RUNS:?}/$d"
    done
    for d in $(ls -tr "$RUNS"); do
      [ "$(free_kb)" -ge "$LIMIT_KB" ] && break
      pgrep -f '^python3 -m pytest -s' >/dev/null && break
      [ -f "$RUNS/$d/inject_count.json" ] && [ -f "$RUNS/$d/bmp_replay.json" ] || continue
      ls "$RUNS/$d"/*.bmp >/dev/null 2>&1 || continue
      echo "  gzip BMP of decoded run $d"; nice -n 19 gzip "$RUNS/$d"/*.bmp
    done
  fi
  sleep 60
done
