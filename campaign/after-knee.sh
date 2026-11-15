#!/bin/sh
# Runs after the first knee list: the repeats and higher rates, then the BMP-counted ratio sweep.
while pgrep -f "knee.sh /tmp/camp/knee.list" >/dev/null; do sleep 30; done
sh /tmp/camp/knee.sh /tmp/camp/knee2.list
sh /tmp/camp/ratio-bmp.sh /tmp/camp/ratio-bmp.list
