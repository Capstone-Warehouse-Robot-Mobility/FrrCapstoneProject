"""Pre-open namespace sockets; no subprocesses or setns in the timed move path.

A short-lived helper creates each socket in its target namespace and transfers
its descriptor over an inherited Unix socket. Socket namespace ownership stays
with the descriptor. The threaded parent never changes its own namespace.
"""
import array
import ctypes
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
import time

from fdb_listener import attributes, messages


def namespace_socket(node, kind):
    parent, child = socket.socketpair()
    process = None
    received = None
    try:
        parent.settimeout(15)
        process = node.popen([sys.executable, str(Path(__file__).resolve()),
                              kind, str(child.fileno())], pass_fds=(child.fileno(),),
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        child.close()
        data, ancillary, flags, _ = parent.recvmsg(1, socket.CMSG_SPACE(array.array('i').itemsize))
        for level, typ, payload in ancillary:
            if level == socket.SOL_SOCKET and typ == socket.SCM_RIGHTS:
                fds = array.array('i')
                fds.frombytes(payload[:len(payload) - len(payload) % fds.itemsize])
                for fd in fds:
                    if received is None:
                        received = socket.socket(fileno=fd)
                    else:
                        os.close(fd)
        _, error = process.communicate(timeout=5)
        if process.returncode or data != b'S' or flags & socket.MSG_CTRUNC or received is None:
            raise RuntimeError('Namespace socket setup failed: ' + error.decode(errors='replace'))
        result, received = received, None
        return result
    finally:
        if received is not None:
            received.close()
        parent.close()
        child.close()
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.communicate()


SO_ATTACH_FILTER = 26
RTM_SETLINK = 19
IFLA_PROTINFO = 12
NLA_F_NESTED = 0x8000
IFLA_BRPORT_STATE = 1
BR_STATE_DISABLED = 0
BR_STATE_FORWARDING = 3


def attach_arp_reply_filter(sock, ip):
    """Deliver only ARP replies whose target IP is this robot.

    Every robot's socket otherwise receives every ARP broadcast in the L2 domain.
    Reading and discarding those frames in Python grows with robots squared and
    delays the measured stimulus. This affects this socket only, not the network.
    """
    target = struct.unpack('!I', socket.inet_aton(ip))[0]
    program = [(0x28, 0, 0, 20),         # ldh [20]: ARP opcode
               (0x15, 0, 3, 2),          # jeq reply, else drop
               (0x20, 0, 0, 38),         # ld [38]: ARP target IP
               (0x15, 0, 1, target),     # jeq robot, else drop
               (0x06, 0, 0, 0xffffffff),  # accept the whole frame
               (0x06, 0, 0, 0)]          # drop
    code = ctypes.create_string_buffer(b''.join(struct.pack('=HBBI', *op) for op in program))
    # struct sock_fprog; the kernel copies the program during setsockopt.
    sock.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER,
                    struct.pack('@HL', len(program), ctypes.addressof(code)))


def attr(kind, value):
    size = len(value) + 4
    return struct.pack('=HH', size, kind) + value + b'\0' * (-size % 4)


class LinkControl:
    """Small acknowledged RTNETLINK client, serialized per leaf socket."""
    def __init__(self, sock):
        self.sock = sock
        self.sock.settimeout(2)
        self.lock = threading.Lock()
        self.sequence = 0

    def request(self, kind, index=0, attrs=b'', flags=0, change=0, family=socket.AF_UNSPEC):
        with self.lock:
            self.sequence += 1
            payload = struct.pack('=BBHiII', family, 0, 0, index, flags, change) + attrs
            self.sock.send(struct.pack('=IHHII', 16 + len(payload), kind, 5,
                                       self.sequence, 0) + payload)
            result = None
            until = time.monotonic() + 2
            while True:
                self.sock.settimeout(max(.001, until - time.monotonic()))
                data, _, msg_flags, _ = self.sock.recvmsg(65536)
                if msg_flags & socket.MSG_TRUNC:
                    raise RuntimeError('Truncated link-control reply')
                for typ, _, seq, body in messages(data):
                    if seq != self.sequence:
                        continue
                    if typ == 2:  # NLMSG_ERROR also carries successful ACKs
                        code = struct.unpack_from('=i', body)[0]
                        if code:
                            raise OSError(-code, os.strerror(-code))
                        return result
                    if typ == 16:
                        _, _, _, idx, link_flags, _ = struct.unpack_from('=BBHiII', body)
                        result = idx, link_flags, attributes(body[16:])
                if time.monotonic() >= until:
                    raise TimeoutError('Link-control acknowledgement timed out')

    def link(self, name):
        result = self.request(18, attrs=attr(3, name.encode() + b'\0'))
        if result is None:
            raise RuntimeError('Missing link information: ' + name)
        return result

    def move_out(self, port, target_pid):
        index, _, _ = self.link(port)
        # Moving the one existing veth endpoint removes its old bridge membership
        # before it can be attached to the destination: break-before-make.
        self.request(16, index, attr(19, struct.pack('=I', target_pid)))

    def attach(self, port, bridge_index):
        index, _, _ = self.link(port)
        self.request(16, index, attr(10, struct.pack('=I', bridge_index)), flags=1, change=1)

    def set_port_state(self, index, state):
        """Set a bridge port's forwarding state, keeping its link and FDB entries.

        Only DISABLED and FORWARDING are safe here: with STP off, the kernel
        silently returns a port set to BLOCKING to forwarding.
        """
        self.request(RTM_SETLINK, index, attr(IFLA_PROTINFO | NLA_F_NESTED,
                                              attr(IFLA_BRPORT_STATE, bytes([state]))),
                     family=socket.AF_BRIDGE)

    def port_state(self, name):
        return self.parse_port_state(self.link(name)[2])

    @staticmethod
    def parse_port_state(attrs):
        info = attributes(attrs.get(18, b''))
        slave = attributes(info.get(5, b''))  # IFLA_INFO_SLAVE_DATA
        state = slave.get(IFLA_BRPORT_STATE)
        return state[0] if state else None

    def wait_ready(self, port, bridge_index, timeout=2):
        until = time.monotonic() + timeout
        while True:
            _, flags, attrs = self.link(port)
            master = struct.unpack('=I', attrs.get(10, b'\0'*4))[0]
            state = self.parse_port_state(attrs)
            if master == bridge_index and flags & 1 and flags & 0x10000 and state == BR_STATE_FORWARDING:
                return
            if time.monotonic() >= until:
                raise RuntimeError('Access port did not become ready: ' + port)
            time.sleep(.02)


class MobilityIO:
    def __init__(self, tgen, hosts, leaves, bridge, mode="namespace", placement=None, handover="bbm", hold=1.0):
        self.mode = mode
        self.handover = handover
        self.hold = hold
        self.pending = {}  # host -> (timer, old leaf): MBB breaks still to do
        self.pending_lock = threading.Lock()
        self.generator = "prewired_links_v1" if mode == "prewired" else "namespace_sockets_v1"
        self.active = {h: placement[h] for h in hosts} if placement else {}
        self.ports = {}
        self.tgen = tgen
        self.hosts = hosts
        self.sockets = []
        self.links = {}
        self.bridges = {}
        self.arp = {}
        try:
            for leaf in leaves:
                sock = namespace_socket(tgen.net[leaf], 'link')
                self.sockets.append(sock)
                self.links[leaf] = LinkControl(sock)
                self.bridges[leaf] = self.links[leaf].link(bridge)[0]
                if mode == 'prewired':
                    self.ports[leaf] = {}
                    for host in hosts:
                        idx, flags, attrs = self.links[leaf].link('eth-' + host)
                        forwarding = LinkControl.parse_port_state(attrs) == BR_STATE_FORWARDING
                        if not flags & 1 or forwarding != (self.active[host] == leaf):
                            raise RuntimeError('Unexpected active access link: ' + leaf + '/' + host)
                        if struct.unpack('=I', attrs.get(10, b'\0'*4))[0] != self.bridges[leaf]:
                            raise RuntimeError('Access link is on the wrong bridge')
                        self.ports[leaf][host] = idx
            for host in hosts:
                sock = namespace_socket(tgen.net[host], 'arp')
                self.sockets.append(sock)
                # Fails the run if refused: unfiltered sockets distort the workload.
                attach_arp_reply_filter(sock, hosts[host]['ip'])
                self.arp[host] = sock
        except BaseException:
            self.close()
            raise

    def _break(self, host, old):
        """MBB: disable the old port after the hold time, then let the robot's frames through again."""
        with self.pending_lock:
            if self.pending.get(host, (None, None))[1] != old:
                return
            self.pending.pop(host)
        from handover import unblock_towards
        self.links[old].set_port_state(self.ports[old][host], BR_STATE_DISABLED)
        unblock_towards(self.tgen, host, old)

    def finish_breaks(self):
        """Do every pending MBB break now (end of the workload, or before a robot moves again)."""
        with self.pending_lock:
            items = list(self.pending.items())
        for host, (timer, old) in items:
            timer.cancel()
            self._break(host, old)

    def close(self):
        self.finish_breaks()
        for sock in self.sockets:
            sock.close()
        self.sockets.clear()

    def move(self, host, old, new, observe):
        port = 'eth-' + host
        if self.mode == 'prewired' and getattr(self, 'handover', 'bbm') == 'mbb':
            from handover import block_towards
            with self.pending_lock:
                earlier = self.pending.get(host)
            if earlier:  # the robot moves again before its last break: break now
                earlier[0].cancel()
                self._break(host, earlier[1])
            if self.active.get(host) != old:
                raise RuntimeError('Robot has no confirmed active path: ' + host)
            # Make: the new path first. The access bridge's leaf ports are isolated
            # (handover.prepare_access), so two open ports cannot join the leaves.
            self.links[new].set_port_state(self.ports[new][host], BR_STATE_FORWARDING)
            self.active[host] = new
            observe(host, 'attached')
            self.links[new].wait_ready(port, self.bridges[new])
            observe(host, 'access_ready')
            # The robot now talks only to the new leaf; the old leaf can still deliver
            # traffic sent to it before the fabric learns the move.
            block_towards(self.tgen, host, old, new)
            observe(host, 'detached')
            timer = threading.Timer(self.hold, self._break, (host, old))
            timer.daemon = True
            with self.pending_lock:
                self.pending[host] = (timer, old)
            timer.start()
            return
        if self.mode == 'prewired':
            if self.active.get(host) != old:
                raise RuntimeError('Robot has no confirmed active path: ' + host)
            # Block the old port silently, as when a robot roams without the old
            # switch seeing a link drop. Downing the link would flush the FDB and
            # withdraw the route within about 100 ms; a later first ARP then looks
            # like a new MAC, skipping EVPN mobility sequence numbers and DAD.
            self.links[old].set_port_state(self.ports[old][host], BR_STATE_DISABLED)
            self.active[host] = None
            if self.links[old].port_state(port) != BR_STATE_DISABLED:
                raise RuntimeError('Old access link is still enabled: ' + host)
            observe(host, 'detached')
            # No request to activate the new path is issued before old-port ACK
            # and readback. Failure leaves the robot disconnected.
            self.links[new].set_port_state(self.ports[new][host], BR_STATE_FORWARDING)
            self.active[host] = new
            observe(host, 'attached')
            self.links[new].wait_ready(port, self.bridges[new])
            observe(host, 'access_ready')
            return
        self.links[old].move_out(port, self.tgen.net[new].pid)
        observe(host, 'detached')
        self.links[new].attach(port, self.bridges[new])
        observe(host, 'attached')
        self.links[new].wait_ready(port, self.bridges[new])
        observe(host, 'access_ready')


def main():
    kind, fd = sys.argv[1:]
    with socket.socket(fileno=int(fd)) as channel:
        if kind == 'link':
            sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
            sock.bind((0, 0))
        elif kind == 'arp':
            sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
            sock.bind(('eth0', 0))
        else:
            raise ValueError('Unknown namespace socket kind')
        with sock:
            channel.sendmsg([b'S'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                      array.array('i', [sock.fileno()]))])


if __name__ == '__main__':
    main()
