"""Bounded ARP learning stimulus with gateway-receipt confirmation.

A gateway reply does not prove local IP learning: an existing remote NOARP
neighbor can survive the first request until its old route is withdrawn.
Send three requests spaced 200 ms apart even if the first is acknowledged.
This gives learning another opportunity after withdrawal, without waiting for
remote convergence. The reply confirms gateway reachability only; MAC+IP
learning and convergence must still be assessed from recorded observations.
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


def announce(mac, ip, gateway, attempts=3, interval=.2, sock=None, on_send=None, until_reply=False):
    """Send the learning requests. until_reply is for setup priming only: no old
    remote neighbor can block learning there, and extra spacing across many robots
    delays setup. A lost request is still retried."""
    if attempts < 1 or interval <= 0:
        raise ValueError('attempts and interval must be positive')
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
        acknowledged = None
        requests = 0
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
                    acknowledged = time.monotonic()
                    break
            requests = attempt + 1
            if until_reply and acknowledged is not None:
                break
            if attempt + 1 < attempts:
                # A prompt reply must not collapse the learning window. Include
                # this spacing in announcement_finished, not the first-send time.
                time.sleep(max(0, until - time.monotonic()))
        if acknowledged is not None:
            return dict(attempts=requests, acknowledged_monotonic=acknowledged)
    raise RuntimeError(f'Learning stimulus unconfirmed: no gateway ARP reply after {attempts} requests')


if __name__ == '__main__':
    mac, ip, gateway, *mode = sys.argv[1:]
    result = announce(mac, ip, gateway, until_reply=mode == ['--until-reply'])
    print('Gateway ARP reply confirmed; attempts=' + str(result['attempts']), flush=True)
