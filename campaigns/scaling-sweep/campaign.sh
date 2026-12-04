#!/bin/sh
# Full scaling sweep, then BMP processing. Run inside the frr-dev container:
#   nohup sh /tmp/scale/campaign.sh > /tmp/scale/campaign.log 2>&1 &
# 1) sweep.list (1k-8k, floor walk and leaf hop interleaved, smallest first)
# 2) big.list (16k) only if the 8k runs left more than 6 GB free
# 3) after the last test: inject_count + bmp_replay for every run, low priority
cd /home/frr/frr/tests/topotests/bgp_evpn_capstone/campaigns || exit 1
export OUT=/tmp/scale TIMEOUT=600
python3 /tmp/scale/procmon.py /tmp/scale/procmon.jsonl & MON=$!
echo "sweep start $(date -u +%FT%TZ)"
sh -c ". /tmp/scale/runner.sh" sh /tmp/scale/sweep.list
low=$(grep -E '^### (walk|hop)-8k-' /tmp/scale/sweep-results.txt | grep -oE 'MemAvailable [0-9]+' | awk '{print $2}' | sort -n | head -1)
echo "8k lowest free memory: ${low:-none} kB"
if [ -n "$low" ] && [ "$low" -gt 6000000 ]; then
  echo "big start $(date -u +%FT%TZ)"
  sh -c ". /tmp/scale/runner.sh" sh /tmp/scale/big.list
else
  echo "skipping 16k: not enough memory headroom at 8k"
fi
kill $MON
echo "tests done $(date -u +%FT%TZ); BMP processing"
sh /tmp/scale/post.sh /tmp/scale/sweep-results.txt /tmp/scale/big-results.txt
python3 /tmp/scale/extract.py /tmp/scale/sweep-results.txt /tmp/scale/big-results.txt > /tmp/scale/rows.json
echo "all done $(date -u +%FT%TZ)"
