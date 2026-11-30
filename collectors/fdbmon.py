"""Bridge FDB event recorder with a large socket buffer (bridge monitor's default buffer drops
events when thousands of entries change at once). Writes the same text format as
`bridge -t monitor fdb`, plus an "OVERFLOW" line whenever the kernel reports lost messages.
usage (inside a router's namespace): python3 fdbmon.py <out file>"""
import errno, os, socket, struct, sys, time

RTMGRP_NEIGH, RTM_NEWNEIGH, RTM_DELNEIGH, AF_BRIDGE = 4, 28, 29, 7
NDA_DST, NDA_LLADDR, NDA_MASTER = 1, 2, 9
SO_RCVBUFFORCE = 33
import subprocess
# Interface names from this namespace (sysfs may show another namespace's devices).
names = {int(l.split(':')[0]): l.split(':')[1].strip().split('@')[0]
         for l in subprocess.run(['ip', '-o', 'link', 'show'], capture_output=True, text=True).stdout.splitlines()}
s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
s.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, 64 << 20)
s.bind((0, RTMGRP_NEIGH))
out = open(sys.argv[1], 'w', buffering=1 << 20)
import signal
def _stop(*_):
    # The harness stops the recorder with a signal: flush what is buffered before exiting.
    out.flush()
    os._exit(0)
signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)
while True:
    try:
        data = s.recv(1 << 20)
    except OSError as e:
        if e.errno == errno.ENOBUFS:
            out.write('OVERFLOW %.6f\n' % time.time())
            continue
        raise
    now = time.time()
    stamp = 'Timestamp: %s %06d usec\n' % (time.strftime('%a %b %e %H:%M:%S %Y', time.gmtime(now)), int(now % 1 * 1e6))
    off = 0
    while off + 16 <= len(data):
        length, kind = struct.unpack_from('=IH', data, off)
        if length < 16:
            break
        if kind in (RTM_NEWNEIGH, RTM_DELNEIGH) and length >= 28:
            family, ifindex = data[off + 16], struct.unpack_from('=i', data, off + 20)[0]
            if family == AF_BRIDGE:
                attrs, a = {}, off + 28
                while a + 4 <= off + length:
                    alen, atype = struct.unpack_from('=HH', data, a)
                    if alen < 4:
                        break
                    attrs[atype & 0x3fff] = data[a + 4:a + alen]
                    a += (alen + 3) & ~3
                mac = attrs.get(NDA_LLADDR)
                if mac and len(mac) == 6:
                    line = ('Deleted ' if kind == RTM_DELNEIGH else '') + ':'.join('%02x' % b for b in mac)
                    line += ' dev ' + names.get(ifindex, str(ifindex))
                    if NDA_MASTER in attrs:
                        line += ' master ' + names.get(struct.unpack('=I', attrs[NDA_MASTER][:4])[0], '?')
                    elif NDA_DST in attrs and len(attrs[NDA_DST]) == 4:
                        line += ' dst ' + socket.inet_ntoa(attrs[NDA_DST]) + ' self'
                    else:
                        line += ' self'
                    out.write(stamp + line + '\n')
        off += (length + 3) & ~3
