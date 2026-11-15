"""Make injected robots talk: send one Ethernet frame per robot, every <interval> seconds, into the
bridge through the veth peer of the injection port (inj0 <-> inj0p), with the robot's MAC as source.
The bridge learns or refreshes the robot on inj0 exactly as it would from a real robot's packet.
The frame goes to the anycast gateway MAC with a local-experimental EtherType, so it is delivered to
the leaf itself and dropped there: nothing is flooded across the fabric.

usage (inside a leaf's namespace): python3 talker.py <peer ifname> <mac list file> <interval s>
The mac list file is re-read every round; the harness rewrites it after every move."""
import os, signal, socket, sys, time

ifname, listing, interval = sys.argv[1], sys.argv[2], float(sys.argv[3])
GATEWAY = bytes.fromhex('00005e000101')
ETHERTYPE = b'\x88\xb5'
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind((ifname, 0))
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
sent = 0
while True:
    start = time.monotonic()
    try:
        macs = [l.strip() for l in open(listing) if l.strip()]
    except OSError:
        macs = []
    for k, mac in enumerate(macs):
        # Spread the round evenly over the interval, like robots that each talk on their own clock.
        delay = start + interval * k / max(1, len(macs)) - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        s.send(GATEWAY + bytes.fromhex(mac.replace(':', '')) + ETHERTYPE + b'\x00' * 46)
        sent += 1
    rest = start + interval - time.monotonic()
    if rest > 0:
        time.sleep(rest)
