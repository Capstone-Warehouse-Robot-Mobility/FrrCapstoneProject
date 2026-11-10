# Does zebra's size probe, recv(sock, NULL, 0, MSG_PEEK|MSG_TRUNC), swallow a netlink ENOBUFS?
# Uses libc directly: Python's socket.recv() skips the system call when asked for 0 bytes.
import socket, subprocess, errno, tempfile, ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
s.bind((0, 0x4)); s.setblocking(False)          # RTMGRP_NEIGH
sh = lambda c: subprocess.run(c, shell=True, check=True)
sh("ip link add br0 type bridge && ip link add d0 type dummy && ip link set d0 master br0 && ip link set d0 up && ip link set br0 up")
f = tempfile.NamedTemporaryFile('w', delete=False)
f.write(''.join('fdb replace 02:42:01:%02x:%02x:01 dev d0 master dynamic\n' % (i >> 8, i & 255) for i in range(4000)))
f.close(); sh("bridge -batch " + f.name)        # 4000 events into a 64 KB buffer, nothing read yet
buf = ctypes.create_string_buffer(65536)
def call(name, *a):
    ctypes.set_errno(0); r = libc.recv(s.fileno(), *a)
    print('%-34s -> %s' % (name, r if r >= 0 else 'error ' + errno.errorcode[ctypes.get_errno()])); return r
order = sys.argv[1]
if order == 'peek-first':                       # what zebra does
    call('probe recv(NULL,0,PEEK|TRUNC)', None, 0, socket.MSG_PEEK | socket.MSG_TRUNC)
    call('read  recv(buf)', buf, 65536, 0)
else:                                           # no probe
    call('read  recv(buf)', buf, 65536, 0)
n = 0
while libc.recv(s.fileno(), buf, 65536, 0) > 0: n += 1
print('further messages read with no error: %d (4000 were sent)' % n)
