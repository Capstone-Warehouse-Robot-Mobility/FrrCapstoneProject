#!/bin/sh
# Count advertised and withdrawn routes for one run into the UI cache (run directories belong to root).
# usage: count-bmp.sh <run id> ...
for r in "$@"; do
  mkdir -p /tmp/capstone-ui-cache/$r
  python3 -c "
import sys
sys.path.insert(0,'/home/frr/frr/tests/topotests/bgp_evpn_capstone')
from inject_count import main
from pathlib import Path
main(Path('/tmp/capstone-inject/$r'), Path('/tmp/capstone-ui-cache/$r/inject_count.json'))
print('$r', open('/tmp/capstone-ui-cache/$r/inject_count.json').read()[:600])"
done
