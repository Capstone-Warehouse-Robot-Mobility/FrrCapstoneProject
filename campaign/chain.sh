#!/bin/sh
# BBM vs MBB, then knee repeats, BMP-counted sweep, route-table test.
sh /tmp/camp/mbb.sh /tmp/camp/mbb.list
sh /tmp/camp/knee.sh /tmp/camp/knee2.list
sh /tmp/camp/ratio-bmp.sh /tmp/camp/ratio-bmp.list
sh /tmp/camp/hold.sh /tmp/camp/hold.list
