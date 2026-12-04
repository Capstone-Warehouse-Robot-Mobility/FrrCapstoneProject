#!/usr/bin/env python3
"""Replay every router's BMP route mirror after a run and measure stale robot routes.

For each router, per robot MAC, keep which origin leaves (by route distinguisher) it currently holds a
route from, per peer. Origin = the leaf whose loopback is in the RD. Over the move waves:
  dual episodes   a robot held from 2+ origin leaves at once (the old leaf's route not yet withdrawn):
                  count, duration p50/p95/max, robot-seconds, peak robots at once
  late adverts    an advertisement whose MAC-mobility sequence is lower than one already held from
                  another leaf for the same robot (an older move arriving after a newer one)
At the end of the capture, against the run's final placement:
  stale_end       robots this router still holds from a leaf they are no longer on
  dual_end        robots still held from 2+ leaves
  missing_end     (anchors only) robots of the anchor's group it holds no route for
BMP mirrors what a router received, not what it installed.

Usage: bmp_replay.py RUN_DIR   (writes RUN_DIR/bmp_replay.json; run inside the frr-dev container)
"""
import bisect
import json
from pathlib import Path
import struct
import sys

SUITE = Path('/home/frr/frr/tests/topotests/bgp_evpn_capstone')
sys.path.insert(0, str(SUITE))
sys.path.insert(0, str(SUITE / 'collectors'))
sys.path.insert(0, str(SUITE / 'scenarios'))
import capstone_paths  # noqa: E402,F401
from bmp_stream import decode_mirror, iter_captured_frames  # noqa: E402
from injected_churn import MAC_PREFIX as PREFIX, host  # noqa: E402


def index(mac):
    # host(i) = PREFIX + 'HH:LL:01' with i = HH << 8 | LL
    return int(mac[9:11] + mac[12:14], 16)


def origin(rd):
    # Type 1 RD: 0001 + IPv4 (8 hex) + number; the IPv4 is the origin leaf's loopback 10.0.0.N.
    if rd and rd.startswith('0001') and len(rd) >= 12:
        return 'leaf%d' % int(rd[10:12], 16)
    return rd


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(p * len(values)))], 3)


def replay(raw, frames, t0, t_end):
    held = {}        # mac -> {origin: set(peer)}
    seq = {}         # mac -> {origin: highest mobility sequence advertised}
    dual_since = {}  # mac -> time it became held from 2+ origins
    dual_tied = {}   # mac -> that overlap is ambiguous (sequence numbers tie or go backwards)
    durations, late, peak, now_dual, events = [], 0, 0, 0, 0
    tied = []        # durations of overlaps where the newest claim's sequence did not beat the old one's
    with raw.open('rb') as stream, frames.open() as fr:
        for kind, _, body, received, _ in iter_captured_frames(stream, fr):
            if kind != 6 or received is None:
                continue
            try:
                routes = decode_mirror(body)
            except (ValueError, struct.error, IndexError):
                continue
            for e in routes:
                mac = e.get('mac') or ''
                if not mac.startswith(PREFIX):
                    continue
                o, peer = origin(e.get('rd')), e.get('peer_id')
                origins = held.setdefault(mac, {})
                before = sum(1 for p in origins.values() if p) >= 2
                if e['operation'] == 'advertise':
                    s = e.get('mobility_sequence') or 0
                    others = [v for k, v in seq.get(mac, {}).items() if k != o]
                    if received >= t0 and others and s < max(others):
                        late += 1
                    seq.setdefault(mac, {})[o] = max(s, seq.get(mac, {}).get(o, 0))
                    origins.setdefault(o, set()).add(peer)
                else:
                    origins.get(o, set()).discard(peer)
                    if not origins.get(o):
                        # A withdrawal ends this origin's claim: its sequence no longer counts.
                        seq.get(mac, {}).pop(o, None)
                after = sum(1 for p in origins.values() if p) >= 2
                if received >= t0:
                    events += 1
                if after and not before:
                    mine = seq.get(mac, {}).get(o, 0)
                    rest = [v for k, v in seq.get(mac, {}).items() if k != o]
                    dual_since[mac] = received
                    dual_tied[mac] = bool(rest) and mine <= max(rest)
                    now_dual += 1
                    if received >= t0:
                        peak = max(peak, now_dual)
                elif before and not after:
                    start = dual_since.pop(mac, None)
                    was_tied = dual_tied.pop(mac, False)
                    now_dual -= 1
                    if start is not None and received >= t0 and received <= t_end:
                        durations.append(received - max(start, t0))
                        if was_tied:
                            tied.append(received - max(start, t0))
    still = [t for t in dual_since.values()]
    return held, durations, late, peak, events, still, tied


def main(run):
    run = Path(run)
    j = json.loads((run / 'injected_churn.json').read_text())
    placement = {host(int(i))[0]: leaf for i, leaf in j['placement'].items()}
    robot_leaves = set(j.get('leaves') or [])
    groups = max(1, int((j.get('options') or {}).get('anchor_groups') or 1))
    anchors = {}  # anchor router -> group
    fv = j.get('final_verify') or {}
    starts = []
    with (run / 'observations.jsonl').open() as journal:
        for line in journal:
            if '"inject"' in line and '"wave_start"' in line:
                r = json.loads(line)
                starts.append((r['wave'], r['monotonic']))
    starts.sort()
    t0 = next((t for w, t in starts if w == 0), 0)
    t_end = starts[-1][1] if starts else float('inf')
    out = {}
    for raw in sorted(run.glob('*.bmp')):
        router = raw.stem
        held, durations, late, peak, events, still, tied = replay(raw, raw.with_suffix('.bmp.frames'), t0, t_end)
        cur = {mac: {o for o, p in origins.items() if p} for mac, origins in held.items()}
        stale_end = sum(1 for mac, o in cur.items() if o and mac in placement and (o - {placement[mac]}))
        dual_end = sum(1 for o in cur.values() if len(o) >= 2)
        kind = 'spine' if router.startswith('spine') else 'leaf' if router in robot_leaves else 'anchor'
        r = dict(role=kind, rt2_events=events, dual_episodes=len(durations) + len(still),
                 dual_p50_s=pct(durations, 0.5), dual_p95_s=pct(durations, 0.95),
                 dual_max_s=round(max(durations), 3) if durations else None,
                 dual_robot_seconds=round(sum(durations), 2), dual_peak=peak, late_adverts=late,
                 tied_episodes=len(tied), tied_p50_s=pct(tied, 0.5), tied_p95_s=pct(tied, 0.95),
                 tied_max_s=round(max(tied), 3) if tied else None, tied_robot_seconds=round(sum(tied), 2),
                 robots_held_end=sum(1 for o in cur.values() if o), stale_end=stale_end, dual_end=dual_end)
        if kind == 'anchor':
            # Which group this anchor serves: the group whose robots it holds most of.
            counts = [0] * groups
            for mac, o in cur.items():
                if o:
                    counts[index(mac) % groups] += 1
            g = max(range(groups), key=lambda x: counts[x]) if any(counts) else 0
            anchors[router] = g
            mine = [m for m in placement if index(m) % groups == g]
            r['group'] = g
            r['missing_end'] = sum(1 for m in mine if not cur.get(m))
        out[router] = r
    (run / 'bmp_replay.json').write_text(json.dumps(out, indent=1))
    return out


if __name__ == '__main__':
    res = main(sys.argv[1])
    for k, v in sorted(res.items()):
        print(k, v)
