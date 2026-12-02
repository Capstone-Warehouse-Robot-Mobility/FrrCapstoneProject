"""Send one 802.11 layer-2 update frame per MAC: a broadcast 802.2 XID frame with the station's MAC as
source, as an access point sends when a station (re)associates so that bridges update their tables.

usage: l2_update.py INTERFACE FILE_OF_MACS [INTERFACE FILE_OF_MACS ...]
"""
import socket
import sys

args = sys.argv[1:]
for ifname, path in zip(args[::2], args[1::2]):
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
    sock.bind((ifname, 0))
    for mac in open(path).read().split():
        src = bytes.fromhex(mac.replace(':', ''))
        # length 6, DSAP 0, SSAP 1, XID control 0xaf, XID info 81 01 00; padded to the Ethernet minimum.
        sock.send((b'\xff' * 6 + src + b'\x00\x06\x00\x01\xaf\x81\x01\x00').ljust(60, b'\x00'))
    sock.close()
