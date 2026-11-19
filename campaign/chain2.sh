#!/bin/sh
# Finish the running knee repeat (its loop was stopped), record it, then MBB again, then the rest.
while pgrep -f "inj.sh knee-s1-r1500-rep" >/dev/null; do sleep 10; done
d=$(ls -td /tmp/capstone-inject/*/ | head -1)
echo "### s1-r1500-rep spines=1 leaves=2 hosts=2000 rate=1500 period=1 seed=1 $(basename $d) $(grep -oE '[0-9]+ (passed|failed)[^=]*' /tmp/overnight/knee-s1-r1500-rep.log | tail -1)" >> /tmp/overnight/knee-results.txt
sh /tmp/camp/mbb.sh /tmp/camp/mbb2.list
sh /tmp/camp/knee.sh /tmp/camp/knee3.list
sh /tmp/camp/ratio-bmp.sh /tmp/camp/ratio-bmp.list
sh /tmp/camp/hold.sh /tmp/camp/hold.list
