"""Bounded ARP learning stimulus with gateway-receipt confirmation.

A successful send alone does not establish delivery. Send up to three requests
and require a matching gateway ARP reply. This confirms access-link learning,
not remote BGP/FDB convergence. All attempts belong to the same stimulus.
"""
import socket
import struct
import sys
import time


def reply_matches(frame, address, ip, gateway):
    return (len(frame) >= 42 and frame[12:14] == b"\x08\x06"
            and frame[14:22] == struct.pack('!HHBBH', 1, 0x0800, 6, 4, 2)
            and frame[28:32] == socket.inet_aton(gateway)
            and frame[32:38] == address and frame[38:42] == socket.inet_aton(ip))


def announce(mac, ip, gateway, attempts=3, interval=.2):
    address = bytes.fromhex(mac.replace(':', ''))
    ether = b'\xff'*6 + address + b'\x08\x06'
    arp = struct.pack('!HHBBH', 1, 0x0800, 6, 4, 1)
    arp += address + socket.inet_aton(ip) + b'\x00'*6 + socket.inet_aton(gateway)
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806)) as sock:
        sock.bind(('eth0', 0))
        for attempt in range(attempts):
            sock.send(ether + arp)
            until = time.monotonic() + interval
            while time.monotonic() < until:
                sock.settimeout(max(.001, until-time.monotonic()))
                try:
                    frame = sock.recv(65535)
                except socket.timeout:
                    break
                if reply_matches(frame, address, ip, gateway):
                    print('Gateway ARP reply confirmed; attempts=' + str(attempt + 1), flush=True)
                    return
    raise RuntimeError('Learning stimulus unconfirmed: no gateway ARP reply after three requests')


if __name__ == '__main__':
    announce(*sys.argv[1:])
