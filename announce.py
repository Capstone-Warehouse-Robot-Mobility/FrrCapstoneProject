"""Send one ARP request to the gateway as a bounded learning stimulus.

A gratuitous ARP alone does not populate the kernel neighbor table when
arp_accept is disabled. A gateway request learns both MAC and IP without a
ping-completion dependency or changes to the router's learning policy.
"""
import socket
import struct
import sys


def announce(mac, ip, gateway):
    address = bytes.fromhex(mac.replace(':', ''))
    ether = b'\xff'*6 + address + b'\x08\x06'
    arp = struct.pack('!HHBBH', 1, 0x0800, 6, 4, 1)
    arp += address + socket.inet_aton(ip) + b'\x00'*6 + socket.inet_aton(gateway)
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW) as sock:
        sock.bind(('eth0', 0))
        sock.send(ether + arp)


if __name__ == '__main__':
    announce(*sys.argv[1:])
