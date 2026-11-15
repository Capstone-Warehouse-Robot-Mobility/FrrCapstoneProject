#!/bin/sh
# Runs once the advert/withdrawal sweep has finished: stale-lag host sweep, then BMP on/off cost.
until grep -q "BMP DONE" /tmp/overnight/bmp-spines.txt 2>/dev/null; do sleep 15; done
sh /tmp/camp/bgp-day.sh /tmp/camp/stale.list
sh /tmp/camp/bmpcost.sh
