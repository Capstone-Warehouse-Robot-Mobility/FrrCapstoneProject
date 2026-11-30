"""How long each moving robot is unreachable from the fabric's controller.

ReachabilityProbe pings every moving robot from the controller host every 20 ms, as a warehouse
controller would, for the whole workload. After the run, summary() reports for each move how long
the robot went without a reply (moves are break-before-make: the robot has no path between the old
port turning off and the new one turning on, and traffic still goes to the old leaf until the fabric
learns the move). The result is saved as reachability.json in the run directory.

Enable it with "probe": true in the experiment settings.
"""
import bisect
import json
import re
import threading
import time
from pathlib import Path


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


def write_summary(out_dir, summary):
    (Path(out_dir) / 'reachability.json').write_text(json.dumps(summary, indent=1))
