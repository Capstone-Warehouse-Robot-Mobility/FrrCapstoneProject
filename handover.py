"""Make-before-break (MBB) handover and a controller-to-robot reachability probe.

Prewired mobility (mobility_io.py) gives each robot an access bridge (acc<N>) wired to
every leaf; a move disables the robot's port on the old leaf and enables it on the new
one. That is break-before-make (BBM): between the two the robot has no path, and until
the fabric learns the move, traffic to the robot still goes to the old leaf, which
can no longer deliver it.

MBB, as on a wireless handover where the robot joins the new access point before
leaving the old one:
  1. make: enable the robot's port on the new leaf;
  2. the robot now transmits only towards the new leaf (its frames towards the old
     leaf are dropped on the access bridge), so only the new leaf learns it, while
     the old leaf can still deliver traffic that reaches it before the fabric
     converges;
  3. break: after a hold time, disable the old port.
For both ports to be open safely, the access bridge must not join the two leaves:
its leaf-facing ports are isolated (they reach only the robot, never each other).
During the hold, the robot's frames towards the old leaf are dropped, and a static
entry sends its traffic for the gateway to the new leaf's port. (Turning
learning off on the whole access bridge instead made every robot lose its IP after
its first move, in BBM as well: robots' ARP no longer reached the new leaf in a way
zebra learned. Measured with CAPSTONE_ACCESS_PREP=nolearn.)

ReachabilityProbe pings every moving robot from the fabric's controller host, as the
warehouse controller would, and reports how long each robot was unreachable after
each move.
"""
import json
import re
import threading
import time
from pathlib import Path


def access_bridge(host):
    return 'acc' + host.removeprefix('robot')


def access_port(host, leaf):
    """The access bridge's port towards a leaf (see build_topo)."""
    return access_bridge(host) + '-l' + leaf.removeprefix('leaf')


class _AccessShell:
    """One long-lived shell in the access bridges' namespace (all acc<N> share it).
    Starting a process per command took a median 1.4 s per move with 16 robots moving at
    once, which delayed every robot's announcement; this answers in milliseconds."""

    def __init__(self, node):
        import subprocess
        self.proc = node.popen(['bash'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.lock = threading.Lock()

    def run(self, commands, check=True):
        with self.lock:
            self.proc.stdin.write(commands + '\necho "__done $?"\n')
            self.proc.stdin.flush()
            out = []
            for line in self.proc.stdout:
                if line.startswith('__done '):
                    status = int(line.split()[1])
                    break
                out.append(line)
            else:
                raise RuntimeError('access shell ended')
        if check and status:
            raise RuntimeError(f'access bridge command failed ({status}): {commands}: {"".join(out)[-300:]}')
        return ''.join(out)

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(5)
        except Exception:  # noqa: closing must not fail a run
            self.proc.kill()


_state = {}


def prepare_access(tgen, hosts, leaves, parts=('iso', 'tc'), gateway_mac=None):
    """Access bridges for MBB: leaf ports isolated from each other, and a clsact qdisc on
    every leaf port so a move can stop the robot's frames towards one. 'nolearn' (learning
    off everywhere) is kept only to reproduce the lost-IP result described above."""
    hosts = list(hosts)
    if not hosts:
        return
    shell = _AccessShell(tgen.net[access_bridge(hosts[0])])
    _state.update(shell=shell, gateway_mac=gateway_mac)
    for host in hosts:
        cmds = [f'bridge link set dev {access_bridge(host)}-h learning off'] if 'nolearn' in parts else []
        for leaf in leaves:
            port = access_port(host, leaf)
            if 'iso' in parts:
                cmds.append(f'bridge link set dev {port} isolated on')
            if 'nolearn' in parts:
                cmds.append(f'bridge link set dev {port} learning off')
            if 'tc' in parts:
                cmds.append(f'tc qdisc replace dev {port} clsact')
        if cmds:
            shell.run('\n'.join(cmds))


def block_towards(tgen, host, old, new):
    """Stop the robot's frames towards the old leaf; frames from it still reach the robot.
    The robot's traffic leaves through the gateway MAC, which the access bridge learned on
    the old leaf's port: a static entry sends it to the new leaf's port instead."""
    cmds = [f'tc filter replace dev {access_port(host, old)} egress pref 1 matchall action drop']
    if _state.get('gateway_mac'):
        cmds.append(f'bridge fdb replace {_state["gateway_mac"]} dev {access_port(host, new)} master static')
    _state['shell'].run('\n'.join(cmds))


def unblock_towards(tgen, host, old):
    """End of the hold: frames towards the old leaf are allowed again (its port is now off).
    The static gateway entry stays: it points at the robot's current leaf until the next move."""
    _state['shell'].run(f'tc filter del dev {access_port(host, old)} egress pref 1', check=False)


def close_access():
    shell = _state.pop('shell', None)
    if shell:
        shell.close()


class ReachabilityProbe:
    """The controller pings each robot every `interval` seconds for the whole workload."""

    LINE = re.compile(r'^\[(\d+\.\d+)\].*icmp_seq=(\d+)')

    def __init__(self, tgen, robots, out_dir, controller='controller', interval=0.02):
        self.tgen, self.robots, self.interval = tgen, robots, interval
        self.out_dir = Path(out_dir)
        self.controller = controller
        self.procs = {}
        self.started = None
        self.moves = []  # (wall time, host, old leaf, new leaf)
        self.lock = threading.Lock()

    def start(self):
        node = self.tgen.net[self.controller]
        self.started = time.time()
        for host, ip in self.robots.items():
            out = open(self.out_dir / f'probe-{host}.txt', 'w')
            # -D: wall-clock stamp per reply; -O: report each missing reply as it happens.
            self.procs[host] = (node.popen(['ping', '-D', '-n', '-O', '-i', str(self.interval), '-W', '1', ip],
                                           stdout=out, stderr=out), out)

    def moved(self, host, old, new):
        with self.lock:
            self.moves.append((time.time(), host, old, new))

    def stop(self):
        for proc, out in self.procs.values():
            proc.terminate()
        for proc, out in self.procs.values():
            try:
                proc.wait(5)
            except Exception:  # noqa: a stuck ping must not fail the run
                proc.kill()
            out.close()
        return self.summary()

    def _replies(self, host):
        """Replies by sequence number, and the last request ping reported unanswered."""
        got, unanswered = {}, None
        for line in (self.out_dir / f'probe-{host}.txt').read_text(errors='replace').splitlines():
            m = self.LINE.match(line)
            if m and 'bytes from' in line:
                got[int(m.group(2))] = float(m.group(1))
            elif m and 'no answer' in line:
                unanswered = (int(m.group(2)), float(m.group(1)))
        return got, unanswered

    def summary(self, window=10.0):
        """Per move: the longest stretch without a reply that starts within `window` seconds
        of the move. Ping sends one request every `interval`, numbered from 1, so a missing
        sequence number is a lost reply; its send time is interpolated from its neighbours."""
        per_move, lost_total, sent_total = [], 0, 0
        for host in self.robots:
            got, unanswered = self._replies(host)
            if not got:
                per_move += [dict(host=h, at=t, outage_ms=None) for t, h, _, _ in self.moves if h == host]
                continue
            first, last = min(got), max(got)
            end = max(last, unanswered[0] if unanswered else last)
            sent_total += end - first + 1
            gaps = []  # (start wall time, duration s, lost replies)
            prev = first
            for seq in range(first + 1, last + 1):
                if seq in got:
                    if seq - prev > 1:
                        start = got[prev] + self.interval
                        gaps.append((start, got[seq] - start, seq - prev - 1))
                        lost_total += seq - prev - 1
                    prev = seq
            if end > last:  # no reply again until the probe stopped: an outage that never ended
                start = got[last] + self.interval
                gaps.append((start, max(0.0, unanswered[1] - start), end - last))
                lost_total += end - last
            times = sorted(got.values())
            stop = unanswered[1] if unanswered and end > last else times[-1]
            import bisect
            for at, h, old, new in self.moves:
                if h != host:
                    continue
                # Time from the move to the first reply after it, less one probe interval:
                # an outage that began earlier and is still running counts for this move too.
                i = bisect.bisect_left(times, at)
                if i < len(times):
                    wait = times[i] - at - self.interval
                    reached = True
                else:
                    wait = stop - at
                    reached = False
                # ...and the longest gap that starts soon after the move (a reply already on its
                # way can land just after the move, before the outage starts).
                mine = [g for g in gaps if at - self.interval <= g[0] + g[1] and g[0] <= at + window]
                longest = max((g[1] for g in mine if g[0] >= at - self.interval), default=0.0)
                worst = max(wait if wait > self.interval else 0.0, longest)
                per_move.append(dict(host=host, at=round(at, 3), old=old, new=new,
                                     outage_ms=round(1000 * worst), reached_again=reached,
                                     lost=sum(g[2] for g in mine)))
        values = sorted(m['outage_ms'] for m in per_move if m['outage_ms'] is not None)
        pct = lambda q: values[min(len(values) - 1, int(q * len(values)))] if values else None
        return dict(interval_s=self.interval, moves=len(per_move), sent=sent_total, lost=lost_total,
                    moves_with_loss=sum(1 for v in values if v), median_outage_ms=pct(0.5),
                    p95_outage_ms=pct(0.95), max_outage_ms=values[-1] if values else None,
                    no_reply_robots=sorted({m['host'] for m in per_move if m['outage_ms'] is None}),
                    per_move=per_move)


def write_summary(out_dir, handover, summary):
    (Path(out_dir) / 'reachability.json').write_text(json.dumps(dict(handover=handover, **summary), indent=1))
