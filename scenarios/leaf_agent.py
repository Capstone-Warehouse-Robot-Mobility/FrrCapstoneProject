#!/usr/bin/env python3
"""A long-lived helper inside one leaf's namespace, for the BMP flush (scenarios/bmp_flush.py).

It stands in for a persistent management session to a switch (gNMI, say): the flush asks it questions
over stdin and reads JSON answers on stdout, one line each, so no shell is started per request.

  {"op": "ages", "items": [[mac, port], ...]}
      -> {"ages": {mac: seconds since the leaf last saw the MAC on that port, or null}, "ms": ...}
         Read from the kernel bridge table over netlink, in clock ticks (1/100 s); the bridge command
         rounds the same numbers to whole seconds. "Last saw" is the newer of used and updated.
  {"op": "drop", "neigh": "<ip -batch lines>", "fdb": "<bridge -batch lines>"}
      -> {"ok": true, "ms": ...}
"""
import json
import os
import socket
import struct
import subprocess
import sys
import time

NETLINK_ROUTE, RTM_NEWNEIGH, RTM_GETNEIGH = 0, 28, 30
NLM_F_REQUEST, NLM_F_DUMP = 0x1, 0x300
NLMSG_ERROR, NLMSG_DONE = 2, 3
AF_BRIDGE = 7
NDA_LLADDR, NDA_CACHEINFO = 2, 3
HZ = os.sysconf('SC_CLK_TCK')


def fdb_ages(wanted):
    """wanted: {(mac, ifindex)}. Returns {(mac, ifindex): seconds since last seen}."""
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_ROUTE)
    try:
        body = struct.pack('BxxxiHBB', AF_BRIDGE, 0, 0, 0, 0)
        sock.send(struct.pack('IHHII', 16 + len(body), RTM_GETNEIGH, NLM_F_REQUEST | NLM_F_DUMP, 1, 0) + body)
        found = {}
        while True:
            data = sock.recv(1 << 20)
            offset = 0
            while offset + 16 <= len(data):
                length, kind, _, _, _ = struct.unpack_from('IHHII', data, offset)
                if kind == NLMSG_DONE:
                    return found
                if kind == NLMSG_ERROR:
                    raise OSError('netlink error')
                if kind == RTM_NEWNEIGH:
                    _, ifindex, _, _, _ = struct.unpack_from('BxxxiHBB', data, offset + 16)
                    attr, end = offset + 16 + 12, offset + length
                    mac = info = None
                    while attr + 4 <= end:
                        alen, atype = struct.unpack_from('HH', data, attr)
                        if alen < 4:
                            break
                        value = data[attr + 4:attr + alen]
                        if atype == NDA_LLADDR and len(value) == 6:
                            mac = ':'.join('{:02x}'.format(b) for b in value)
                        elif atype == NDA_CACHEINFO and len(value) >= 12:
                            _, used, updated = struct.unpack_from('III', value)
                            info = min(used, updated) / HZ
                        attr += (alen + 3) & ~3
                    if (mac, ifindex) in wanted and info is not None:
                        old = found.get((mac, ifindex))
                        found[(mac, ifindex)] = info if old is None else min(old, info)
                offset += (length + 3) & ~3
    finally:
        sock.close()


def handle(request):
    if request['op'] == 'ages':
        index, wanted = {}, set()
        for mac, port in request['items']:
            if port not in index:
                try:
                    index[port] = socket.if_nametoindex(port)
                except OSError:
                    index[port] = None
            if index[port] is not None:
                wanted.add((mac, index[port]))
        found = fdb_ages(wanted)
        return dict(ages={mac: found.get((mac, index.get(port))) for mac, port in request['items']})
    if request['op'] == 'drop':
        if request.get('neigh'):
            subprocess.run(['ip', '-force', '-batch', '-'], input=request['neigh'], text=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if request.get('fdb'):
            subprocess.run(['bridge', '-force', '-batch', '-'], input=request['fdb'], text=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return dict(ok=True)
    return dict(error='unknown op')


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        t0 = time.monotonic()
        try:
            reply = handle(json.loads(line))
        except Exception as error:  # answer every request, or the caller would wait forever
            reply = dict(error='{}: {}'.format(type(error).__name__, error))
        reply['ms'] = round((time.monotonic() - t0) * 1000, 2)
        sys.stdout.write(json.dumps(reply) + '\n')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
