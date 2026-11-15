#!/bin/sh
while pgrep -f "after-knee.sh" >/dev/null; do sleep 30; done
sh /tmp/camp/hold.sh /tmp/camp/hold.list
