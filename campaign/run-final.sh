#!/bin/sh
# After the BMP on/off runs: talking robots, then fewer-robots-per-round, then repeat fault tries.
until grep -q "BMPCOST2 DONE" /tmp/overnight/bmpcost.txt; do sleep 30; done
sh /tmp/camp/bgp-day.sh /tmp/camp/talk.list
sh /tmp/camp/batch.sh 0.025 0.125 0.25 0.5 1.0
sh /tmp/camp/bgp-day.sh /tmp/camp/faults.list
