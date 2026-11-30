#!/bin/sh
# Restart the lab UI inside the frr-dev container (after a change to ui/ or a VM reboot).
docker exec frr-dev sh -c "pkill -f '[u]i/visualizer_server.py'"
sleep 1
docker exec -d frr-dev sh -c 'cd /home/frr/frr/tests/topotests/bgp_evpn_capstone && exec python3 ui/visualizer_server.py > /tmp/visualizer.log 2>&1'
sleep 4
echo "UI restarted on port 5000 (log: /tmp/visualizer.log in the container)"
