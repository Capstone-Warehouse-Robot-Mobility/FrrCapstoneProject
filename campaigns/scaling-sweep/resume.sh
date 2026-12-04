#!/bin/sh
# Resume after the VM reboot: finish every sweep.list row that has no result (8k), no 16k. Then decode and extract.
cd /home/frr/frr/tests/topotests/bgp_evpn_capstone/campaigns || exit 1
export OUT=/tmp/scale TIMEOUT=600
python3 /tmp/scale/procmon.py /tmp/scale/procmon.jsonl & MON=$!
echo "resume: 8k remainder start $(date -u +%FT%TZ)"
sh -c ". /tmp/scale/runner.sh" sh /tmp/scale/sweep.list
kill $MON
sh /tmp/scale/post.sh /tmp/scale/sweep-results.txt
python3 /tmp/scale/extract.py /tmp/scale/sweep-results.txt > /tmp/scale/rows.json
echo "resume: all done $(date -u +%FT%TZ)"
