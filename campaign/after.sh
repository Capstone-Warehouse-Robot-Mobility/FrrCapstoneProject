#!/bin/sh
# after.sh <marker> <list>: wait for a "LIST DONE <marker>" line, then run the next list
until grep -q "LIST DONE $1" /tmp/overnight/day-results.txt 2>/dev/null; do sleep 15; done
sh /tmp/camp/bgp-day.sh "$2"
