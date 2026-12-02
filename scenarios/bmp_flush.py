"""BMP-driven flush of stale robot routes (research option CAPSTONE_BMP_FLUSH).

A small controller outside FRR, run with route-server anchors (CAPSTONE_ANCHOR_RS=1). It reads each
anchor's BMP route-mirroring capture while it is being written: every UPDATE the anchor receives from a
robot leaf. When a robot's routes arrive from a new leaf while another leaf still advertises the robot,
it asks every leaf that claims the robot when it last saw the robot's MAC (a persistent agent per leaf,
scenarios/leaf_agent.py, reading the bridge table), keeps the leaf that saw it most recently and tells
the others to drop it, as a Wi-Fi disconnect report would. Sequence numbers are not compared, and
arrival order at the anchor only triggers the check: a robot that went back to its old leaf before the
new leaf's route arrived is kept on the old leaf.

CAPSTONE_BMP_FLUSH=1        flush; no disconnect reports, and ageing only as a slow backstop
                            (CAPSTONE_BMP_FLUSH_BACKSTOP seconds, default 60) in case the flush misses.
CAPSTONE_BMP_FLUSH=observe  only measure, with whatever else the run uses (floor neighbours, ageing).

Either way it records, per move, the window in which the anchor held routes for the robot from two
leaves, and whether the new route's sequence number was higher than the old one's. When it was not,
the anchor's best route points at the old leaf for the whole window: controller traffic to the robot
is lost until the old leaf withdraws.
"""
import json
from pathlib import Path
import struct
import threading
import time

from bmp_stream import decode_mirror

KIND_MIRROR = 6


def rd_origin(rd_hex):
    """The router id in a type-1 route distinguisher (FRR's auto RD is router-id:index), else None."""
    if len(rd_hex) != 16 or rd_hex[:4] != '0001':
        return None
    return '.'.join(str(int(rd_hex[i:i + 2], 16)) for i in range(4, 12, 2))


class Tracker:
    """Which leaves currently advertise each robot MAC, as one anchor received it.

    feed() returns one entry per other holder when a robot's route arrives from a new leaf:
    (mac, old_leaf, old_key, new_leaf, new_key). A key names one leaf's advertisement (the n-th time that
    leaf became a holder of the MAC). Both anchors of a pair receive each leaf's messages in the same
    order, so they produce the same keys for the same conflict, which lets the caller handle it once.
    """

    def __init__(self, leaf_of_ip, prefix):
        self.leaf_of_ip = leaf_of_ip
        self.prefix = prefix
        self.holders = {}      # mac -> {leaf: {'kinds': set, 'seq': int}}
        self.became = {}       # (mac, leaf) -> times the leaf became a holder
        self.open = {}         # mac -> open conflict window
        self.windows = []      # closed windows
        self.ignored = 0       # routes not received straight from the leaf that originated them

    def feed(self, event, t):
        mac = (event.get('mac') or '').lower()
        if not mac.startswith(self.prefix):
            return []
        origin_ip = rd_origin(event.get('rd') or '')
        leaf = self.leaf_of_ip.get(origin_ip)
        if leaf is None or event.get('peer_id') != origin_ip:
            # An echo through another router, or an RD this run does not use: only the originating
            # leaf's own session says what that leaf currently advertises.
            self.ignored += 1
            return []
        kind = 'macip' if event.get('ip') else 'mac'
        held = self.holders.setdefault(mac, {})
        if event['operation'] == 'advertise':
            seq = int(event.get('mobility_sequence') or 0)
            if leaf in held:
                held[leaf]['kinds'].add(kind)
                held[leaf]['seq'] = max(held[leaf]['seq'], seq)
                return []
            held[leaf] = dict(kinds={kind}, seq=seq)
            self.became[(mac, leaf)] = self.became.get((mac, leaf), 0) + 1
            others = [o for o in held if o != leaf]
            if not others:
                return []
            if mac not in self.open:
                self.open[mac] = dict(start=t, new=leaf, new_seq=seq,
                                      old={o: held[o]['seq'] for o in others}, acted=None)
            new_key = (mac, leaf, self.became[(mac, leaf)])
            return [(mac, o, (mac, o, self.became[(mac, o)]), leaf, new_key) for o in others]
        if leaf in held:
            held[leaf]['kinds'].discard(kind)
            if not held[leaf]['kinds']:
                del held[leaf]
        window = self.open.get(mac)
        if window and len(held) <= 1:
            del self.open[mac]
            old_seq = max(window['old'].values())
            self.windows.append(dict(
                mac=mac, new=window['new'], old=sorted(window['old']),
                ms=round((t - window['start']) * 1000, 1),
                new_seq=window['new_seq'], old_seq=old_seq,
                # A higher number: the anchor switched to the new leaf at once, the window is cosmetic.
                # Otherwise the anchor kept the old leaf as best for the whole window.
                new_wins=window['new_seq'] > old_seq,
                acted_ms=None if window['acted'] is None else round((window['acted'] - window['start']) * 1000, 1),
                survivor=next(iter(held), None)))
        return []

    def mark_acted(self, mac, t):
        window = self.open.get(mac)
        if window and window['acted'] is None:
            window['acted'] = t


class _Tail:
    """Frames appended to one router's raw BMP capture and its sidecar (bmp_stream.py --capture-only).

    The capture writes and flushes each frame before its sidecar line, so a complete sidecar line
    always has a complete frame behind it."""

    def __init__(self, raw_path):
        self.raw_path = Path(raw_path)
        self.frames_path = self.raw_path.with_name(self.raw_path.name + '.frames')
        self.raw = self.frames = None
        self.buffer = b''

    def read(self):
        if self.raw is None:
            if not (self.raw_path.exists() and self.frames_path.exists()):
                return []
            self.raw, self.frames = self.raw_path.open('rb'), self.frames_path.open('rb')
        self.buffer += self.frames.read()
        *lines, self.buffer = self.buffer.split(b'\n')
        out = []
        for line in lines:
            if not line.strip():
                continue
            try:
                meta = json.loads(line)
            except ValueError:
                meta = {}
            header = self.raw.read(6)
            if len(header) < 6:
                break
            _, length, kind = struct.unpack('!BIB', header)
            body = self.raw.read(length - 6)
            out.append((kind, body, meta.get('t')))
        return out

    def close(self):
        for f in (self.raw, self.frames):
            if f:
                f.close()


def _pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def _total(values):
    values = [v for v in values if v is not None]
    return round(sum(values), 1) if values else None


def _spread(values):
    return dict(n=len(values), p50=_pct(values, 50), p90=_pct(values, 90), p99=_pct(values, 99),
                max=max(values) if values else None)


class Watcher(threading.Thread):
    """Follows every anchor's capture; with act=True, settles each robot claimed by two leaves.

    anchor_sets: group -> [anchors]; the first anchor of each group is the one whose windows are
    reported (its pair partner sees the same moves). leaf_io has ages(leaf, macs) -> {mac: seconds since
    the leaf last saw it, None if it has no local entry} and drop(leaf, macs). still_there(mac, leaf)
    is the lab's ground truth, used only to count drops that removed a robot that was really there."""

    def __init__(self, run_dir, anchor_sets, vteps, prefix, act, leaf_io=None, still_there=None, near=None,
                 poll=0.01):
        super().__init__(daemon=True)
        self.act, self.io, self.still_there, self.near, self.poll = act, leaf_io, still_there, near or {}, poll
        leaf_of_ip = {ip: leaf for leaf, ip in vteps.items()}
        anchors = [a for names in anchor_sets.values() for a in names]
        self.primary = {names[0] for names in anchor_sets.values()}
        self.tails = {a: _Tail(Path(run_dir) / '{}.bmp'.format(a)) for a in anchors}
        self.trackers = {a: Tracker(leaf_of_ip, prefix) for a in anchors}
        self.done = set()
        self.stop_event = threading.Event()
        self.drops = self.wrong_drops = self.errors = 0
        self.kept_older = 0      # the leaf that saw the robot last was not the newest arrival
        self.nothing_to_drop = 0  # by the time it looked, only one leaf held the robot
        self.last_drop = {}      # (mac, leaf) -> monotonic time of the last drop
        self.timing = []         # per handled conflict: where the time went, in ms
        self.saw_frames = False
        # FRR stamps mirrored messages with wall-clock time; the capture uses the monotonic clock.
        self.wall_offset = time.time() - time.monotonic()

    def stop(self):
        self.stop_event.set()
        self.join(timeout=10)
        for tail in self.tails.values():
            tail.close()

    def _collect(self):
        """New conflicts on every anchor: mac -> dict(holders, newest, keys, received, source, read)."""
        seen, conflicts = 0, {}
        for anchor, tail in self.tails.items():
            tracker = self.trackers[anchor]
            for kind, body, received in tail.read():
                seen += 1
                if kind != KIND_MIRROR or received is None:
                    continue
                try:
                    events = decode_mirror(body)
                except (ValueError, struct.error, IndexError):
                    self.errors += 1
                    continue
                read = time.monotonic()
                for event in events:
                    if event.get('kind') != 'update_rx':
                        continue
                    for mac, old, old_key, new, new_key in tracker.feed(event, received):
                        c = conflicts.setdefault(mac, dict(holders={}, newest=new, received=received,
                                                           source=event.get('source_timestamp'), read=read))
                        c['holders'].update({old: old_key, new: new_key})
        return seen, conflicts

    def step(self):
        """Read what is new on every anchor and settle its conflicts; return how many frames were read."""
        seen, conflicts = self._collect()
        if seen:
            self.saw_frames = True
        if not self.act:
            return seen
        todo = {}
        for mac, c in conflicts.items():
            signature = frozenset(c['holders'].values())
            if signature not in self.done:   # the pair partner reports the same conflict
                self.done.add(signature)
                todo[mac] = c
        if not todo:
            return seen
        # When did each claiming leaf last see the robot? One request per leaf for the whole batch.
        asked = {}
        for mac, c in todo.items():
            for leaf in c['holders']:
                asked.setdefault(leaf, []).append(mac)
        seen_at, check_ms, check_agent_ms = {}, {}, {}
        for leaf, macs in asked.items():
            t0 = time.monotonic()
            ages = self.io.ages(leaf, macs)
            t1 = time.monotonic()
            check_ms[leaf] = (t1 - t0) * 1000
            check_agent_ms[leaf] = getattr(self.io, 'last_ms', None)
            for mac, age in ages.items():
                if age is not None:
                    seen_at[(mac, leaf)] = t1 - age
        drops = {}
        for mac, c in todo.items():
            present = {leaf: seen_at[(mac, leaf)] for leaf in c['holders'] if (mac, leaf) in seen_at}
            if len(present) < 2:
                self.nothing_to_drop += 1
                continue
            keep = max(present, key=present.get)
            if keep != c['newest']:
                self.kept_older += 1
            for leaf in present:
                if leaf != keep:
                    drops.setdefault(leaf, []).append(mac)
        drop_ms, drop_agent_ms, done_at = {}, {}, {}
        for leaf, macs in drops.items():
            if self.still_there:
                self.wrong_drops += sum(1 for mac in macs if self.still_there(mac, leaf))
            t0 = time.monotonic()
            self.io.drop(leaf, sorted(macs))
            t1 = time.monotonic()
            drop_ms[leaf] = (t1 - t0) * 1000
            drop_agent_ms[leaf] = getattr(self.io, 'last_ms', None)
            self.drops += len(macs)
            for mac in macs:
                self.last_drop[(mac, leaf)] = t1
                done_at[mac] = max(done_at.get(mac, 0), t1)
        for mac, c in todo.items():
            if mac not in done_at:
                continue
            for anchor in self.primary:
                self.trackers[anchor].mark_acted(mac, done_at[mac])
            dropped_on = [leaf for leaf, macs in drops.items() if mac in macs]
            bmp = None
            if c['source']:
                bmp = round((c['received'] + self.wall_offset - c['source']) * 1000, 1)
            self.timing.append(dict(
                bmp_ms=bmp,                                              # anchor bgpd -> BMP capture
                read_ms=round((c['read'] - c['received']) * 1000, 1),    # capture -> helper reads it
                check_ms=round(sum(check_ms[leaf] for leaf in c['holders'] if leaf in check_ms), 1),
                drop_ms=round(max(drop_ms[leaf] for leaf in dropped_on), 1),
                # The same two steps, counting only the time inside the leaf agents (no round trip).
                check_agent_ms=_total(check_agent_ms.get(leaf) for leaf in c['holders'] if leaf in check_ms),
                drop_agent_ms=_total(drop_agent_ms.get(leaf) for leaf in dropped_on),
                total_ms=round((done_at[mac] - c['received']) * 1000, 1)))   # capture -> drop done
        return seen

    def run(self):
        while not self.stop_event.is_set():
            try:
                if not self.step():
                    time.sleep(self.poll)
            except Exception as error:  # a dead watcher must show up in the summary, not vanish
                self.errors += 1
                self.last_error = '{}: {}'.format(type(error).__name__, error)
                time.sleep(self.poll)

    def summary(self):
        windows = self.windows()
        lost = [w for w in windows if not w['new_wins']]
        far = [w for w in windows if not any(o in self.near.get(w['new'], ()) for o in w['old'])]
        return dict(
            mode='flush' if self.act else 'observe', saw_frames=self.saw_frames,
            moves_with_two_holders=len(windows),
            # The anchor's best route stayed on the old leaf for these: controller traffic lost.
            old_leaf_kept=len(lost), old_leaf_kept_ms=_spread([w['ms'] for w in lost]),
            window_ms=_spread([w['ms'] for w in windows]),
            far_moves=len(far), far_window_ms=_spread([w['ms'] for w in far]),
            open_at_end=sum(len(self.trackers[a].open) for a in self.primary),
            drops=self.drops, wrong_drops=self.wrong_drops, kept_older=self.kept_older,
            nothing_to_drop=self.nothing_to_drop,
            delay_ms={k: _spread([t[k] for t in self.timing if t[k] is not None])
                      for k in ('bmp_ms', 'read_ms', 'check_ms', 'check_agent_ms', 'drop_ms', 'drop_agent_ms',
                                'total_ms')},
            ignored_routes=sum(t.ignored for t in self.trackers.values()), errors=self.errors,
            last_error=getattr(self, 'last_error', None))

    def windows(self):
        return [w for a in sorted(self.primary) for w in self.trackers[a].windows]
