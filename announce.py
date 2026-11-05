"""Bounded ARP learning stimulus with gateway-receipt confirmation.

A successful send alone does not establish delivery. Send up to three requests
and require a matching gateway ARP reply. This confirms access-link learning,
not remote BGP/FDB convergence. All attempts belong to the same stimulus.
"""
from contextlib import nullcontext
import socket
import struct
import sys
import time


def reply_matches(frame, address, ip, gateway):
    return (len(frame) >= 42 and frame[12:14] == b"\x08\x06"
            and frame[14:22] == struct.pack('!HHBBH', 1, 0x0800, 6, 4, 2)
            and frame[28:32] == socket.inet_aton(gateway)
            and frame[32:38] == address and frame[38:42] == socket.inet_aton(ip))


def announce(mac, ip, gateway, attempts=3, interval=.2, sock=None, on_send=None):
    address = bytes.fromhex(mac.replace(':', ''))
    ether = b'\xff'*6 + address + b'\x08\x06'
    arp = struct.pack('!HHBBH', 1, 0x0800, 6, 4, 1)
    arp += address + socket.inet_aton(ip) + b'\x00'*6 + socket.inet_aton(gateway)
    persistent = sock is not None
    context = nullcontext(sock) if persistent else socket.socket(
        socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
    with context as sock:
        if not persistent:
            sock.bind(('eth0', 0))
        else:
            # Old replies cannot confirm a new move. Bound draining under a storm.
            sock.setblocking(False)
            for _ in range(4096):
                try:
                    sock.recv(65535)
                except BlockingIOError:
                    break
            else:
                raise RuntimeError('Learning socket backlog did not drain')
            sock.settimeout(interval)
        for attempt in range(attempts):
            sock.send(ether + arp)
            sent = time.monotonic()
            if attempt == 0 and on_send is not None:
                on_send(sent)
            until = time.monotonic() + interval
            while time.monotonic() < until:
                sock.settimeout(max(.001, until-time.monotonic()))
                try:
                    frame = sock.recv(65535)
                except socket.timeout:
                    break
                if reply_matches(frame, address, ip, gateway):
                    return dict(attempts=attempt + 1, acknowledged_monotonic=time.monotonic())
    raise RuntimeError('Learning stimulus unconfirmed: no gateway ARP reply after three requests')


if __name__ == '__main__':
    result = announce(*sys.argv[1:])
    print('Gateway ARP reply confirmed; attempts=' + str(result['attempts']), flush=True)
