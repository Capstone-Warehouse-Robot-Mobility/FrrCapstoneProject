"""Mass EVPN host churn injected into the leaves' kernels.

Robots cost a namespace, links and a Python thread each, so at scale the test
harness, not FRR, saturates the machine. Here each leaf gets one dummy bridge
port, and thousands of hosts are "learned" on it with batched `bridge fdb` and
`ip neigh` commands. Moving every host to the next leaf at once drives the real
control-plane path: zebra local learn, MAC-mobility sequence bump, BGP RT-2
advertisement through the spines, remote install on every leaf, and the old
leaf's withdrawal.

Caveat: `ip neigh replace` is an administrative update, so it overrides the
remote NOARP neighbor that blocks ARP learning after a real move. This test
measures scale, not the NOARP race.

Each host moves once per wave; keep waves at 4 or fewer so no MAC moves 5 times
within 180 s (FRR's default duplicate-address detection).
"""
import json
from pathlib import Path
import os
import random
import time

PORT = 'inj0'
# Access-point mobility (scenarios/ap_grid.py): the bridge port each robot's MAC is learned on, by MAC.
_AP_PORT = {}
VXLAN = 'vni1000'
MAC_PREFIX = '02:42:00:'


def host(i):
    return MAC_PREFIX + '{:02x}:{:02x}:01'.format(i >> 8, i & 255), '45.{}.{}.{}'.format(1 + i // 62500, (i % 62500) // 250, i % 250 + 1)


def _cpu_seconds(node, daemon):
    # Each router has a private /var/run/frr, so the pid file names its own daemon.
    pid = node.cmd('cat /var/run/frr/{}.pid 2>/dev/null'.format(daemon)).strip()
    fields = node.cmd('cat /proc/{}/stat 2>/dev/null'.format(pid)).split() if pid.isdigit() else []
    # utime and stime are fields 14 and 15, in clock ticks (100 per second).
    return (int(fields[13]) + int(fields[14])) / 100 if len(fields) > 15 else None


def _big(node, command):
    """Run a command with large output through a file, so the topotest command
    logs (exec.log, <node>.log) do not record every line; at tens of thousands of
    hosts, polled twice a second, they filled the disk."""
    import tempfile
    fd, path = tempfile.mkstemp(prefix='inj-', suffix='.out')
    os.close(fd)
    try:
        node.cmd('{} > {} 2>/dev/null'.format(command, path))
        return Path(path).read_text()
    finally:
        os.unlink(path)


def _rss_kb(node, daemon):
    pid = node.cmd('cat /var/run/frr/{}.pid 2>/dev/null'.format(daemon)).strip()
    for line in (node.cmd('cat /proc/{}/status 2>/dev/null'.format(pid)) if pid.isdigit() else '').splitlines():
        if line.startswith('VmRSS:'):
            return int(line.split()[1])
    return None


def _event_cpu(node, daemon):
    """FRR's own per-callback accounting (`show event cpu`): {(pthread, callback): (cpu ms, calls, max wall us)}."""
    out, pthread = {}, ''
    for line in node.cmd('vtysh -d {} -c "show event cpu" 2>/dev/null'.format(daemon)).splitlines():
        if line.startswith('Showing statistics for pthread'):
            pthread = line.split('pthread', 1)[1].strip()
        f = line.split()
        if len(f) >= 12 and f[0].isdigit() and f[2].isdigit():
            try:
                out[(pthread, f[-1])] = (float(f[1]), int(f[2]), int(f[6]))
            except ValueError:
                pass
    return out


def _event_cpu_delta(before, after, top=8):
    """Callbacks that used the most CPU between two snapshots: [pthread, callback, cpu ms, calls, max wall ms so far]."""
    rows = []
    for key, (ms, calls, max_us) in after.items():
        ms0, calls0, _ = before.get(key, (0.0, 0, 0))
        if ms - ms0 >= 1:
            rows.append([key[0], key[1], round(ms - ms0, 1), calls - calls0, round(max_us / 1000.0, 1)])
    return sorted(rows, key=lambda r: -r[2])[:top]


def _bgp_counters(router):
    out = router.vtysh_cmd('show bgp neighbors json', isjson=True) or {}
    upd = drops = 0
    for peer in out.values():
        if isinstance(peer, dict):
            stats = peer.get('messageStats', {})
            upd += stats.get('updatesRecv', 0)
            drops += peer.get('connectionsDropped', 0)
    return upd, drops


def _dad_count(router):
    total = 0
    for vni in range(1000, 1000 + _GROUPS[0]):
        out = router.vtysh_cmd('show evpn mac vni {} duplicate json'.format(vni), isjson=True) or {}
        total += out.get('numMacs', 0) if isinstance(out, dict) else 0
    return total


def _view(node, vteps):
    """Injected hosts per remote VTEP in the kernel FDB, and injected neighbors."""
    leaf_of = {ip: leaf for leaf, ip in vteps.items()}
    where = {}
    for line in _big(node, 'bridge fdb show dev {}'.format(VXLAN)).splitlines():
        parts = line.split()
        if parts and parts[0].startswith(MAC_PREFIX) and 'dst' in parts:
            leaf = leaf_of.get(parts[parts.index('dst') + 1])
            if leaf:
                where[parts[0]] = leaf
    # Remote neighbors are zebra's extern_learn entries; local ones are ours.
    neighbors = sum(1 for line in _big(node, 'ip -4 neigh show dev br1000').splitlines()
                    if line.startswith('45.') and not line.startswith('45.0.') and 'extern_learn' in line)
    counts = {}
    for leaf in where.values():
        counts[leaf] = counts.get(leaf, 0) + 1
    return counts, neighbors


# Multi-plane EVPN: leaf -> plane, set by run_waves. Empty means one plane (every leaf
# learns every host). A host belongs to the plane of the leaf it is on and never leaves it.
_PLANE = {}


def _same_plane(a, b):
    return _PLANE.get(a, 0) == _PLANE.get(b, 0)


# Anchor scoping (CAPSTONE_ANCHOR=1): plane -> anchor leaf, set by run_waves. Robot leaves then know
# only their own robots, and each anchor holds a host route for every robot of its plane.
_ANCHORS = {}
# Every anchor of each group or plane: group -> [anchors] (two with CAPSTONE_ANCHOR_PAIR=1).
_ANCHOR_SETS = {}
# Access-point mobility with anchors: the port a departing robot was on at its old leaf, by MAC.
_DEPART_PORT = {}
# Silent roams without a gratuitous ARP (CAPSTONE_ROAM_SILENT): MACs whose current leaf learned only the MAC.
_MAC_ONLY = set()
# BMP flush (CAPSTONE_BMP_FLUSH, scenarios/bmp_flush.py): (leaf node, MAC) -> the port the leaf learned it on,
# and MAC -> robot index, so the flush can remove exactly what the leaf learned.
_LEARN_PORT = {}
_MAC_INDEX = {}
# Ground truth for counting wrong drops: when each robot was last assigned a new leaf, and when each leaf
# last applied a learn of it. The test assigns first and applies a moment later.
_ASSIGNED_AT = {}
_LEARN_AT = {}


def _all_anchors():
    return {a for names in _ANCHOR_SETS.values() for a in names}


# Floor neighbours (CAPSTONE_FLOOR_NEIGHBOURS=1): robot leaf -> leaves whose access-point zones touch its own.
# Their robots are expected on it as remote entries, so they are neither required nor counted as foreign.
_NEAR = {}


def _near(leaf, at):
    return at in _NEAR.get(leaf, ())


def _knows(leaf, at):
    """Whether `leaf` should hold an entry for a host that is on leaf `at`."""
    return at == leaf or (not _ANCHORS and _same_plane(leaf, at))


# CAPSTONE_ANCHOR_BRIDGED=1: the robot VNIs anchors are bridged into, and robot MAC -> IP. Robots are then
# known by MAC only (no neighbor entry, no MAC/IP route). CAPSTONE_L2_UPDATE=1: update frames on each learn.
_BRIDGED = []
_BRIDGED_IP = {}
_L2U = [False]


def _anchor_routes(node, vteps):
    """Host routes for robots in the anchor's tenant VRF: IP -> leaf, or a tuple while a route
    still points at more than one VTEP (old and new leaf both advertising)."""
    leaf_of = {ip: leaf for leaf, ip in vteps.items()}
    if _BRIDGED:
        # Bridged controller: where the anchor's bridge forwards each robot's MAC, keyed by the robot's IP.
        found = {}
        for vni in _BRIDGED:
            for line in _big(node, 'bridge fdb show dev vni{}'.format(vni)).splitlines():
                p = line.split()
                if p and p[0] in _BRIDGED_IP and 'dst' in p:
                    hop = p[p.index('dst') + 1]
                    found.setdefault(_BRIDGED_IP[p[0]], set()).add(leaf_of.get(hop, hop))
        return {ip: hops.pop() if len(hops) == 1 else tuple(sorted(hops)) for ip, hops in found.items()}
    routes, prefix, hops = {}, None, set()
    for line in _big(node, 'ip -4 route show vrf VRF500').splitlines() + ['end']:
        if not line.startswith(('\t', ' ')):
            if prefix:
                routes[prefix] = hops.pop() if len(hops) == 1 else tuple(sorted(hops))
            prefix, hops = (line.split()[0], set()) if line.startswith('45.') and '/' not in line.split()[0] else (None, set())
        if prefix and ' via ' in line:
            hop = line.split(' via ')[1].split()[0]
            hops.add(leaf_of.get(hop, hop))
    return routes


def _anchor_wrong(tgen, vteps, placement):
    """Per anchor: (host, where its route points) for robots of its plane routed to the wrong leaf."""
    wrong = {}
    for plane, anchor in sorted((p, a) for p, names in _ANCHOR_SETS.items() for a in names):
        routes = _anchor_routes(tgen.gears[anchor], vteps)
        # Anchor groups: the anchor of group g holds the robots of group g; with planes, its plane's.
        mine = (lambda i, at: _group(i) == plane) if _GROUPS[0] > 1 else (lambda i, at: _PLANE.get(at, 0) == plane)
        bad = [(i, routes.get(host(i)[1])) for i, at in placement.items()
               if mine(i, at) and routes.get(host(i)[1]) != at]
        if bad:
            wrong[anchor] = bad
    return wrong


def _correct_anchored(tgen, leaves, vteps, placement):
    """Anchor scoping: each anchor routes every robot of its plane to the right leaf, and each robot
    leaf holds its own robots as local and nothing for anyone else."""
    total = len(placement)
    good = total - sum(len(b) for b in _anchor_wrong(tgen, vteps, placement).values())
    macs = {host(i)[0]: i for i in placement}
    for leaf in leaves:
        master, _ = _fdb(tgen.gears[leaf], macs)
        here = {host(i)[0] for i, at in placement.items() if at == leaf}
        local = sum(1 for m in here if master.get(m) == 'local')
        total += len(here)
        good += max(0, local - sum(1 for m in master if m not in here and not _near(leaf, placement[macs[m]])))
    return good, total


def _correct(tgen, leaves, vteps, placement, n):
    if _ANCHORS:
        return _correct_anchored(tgen, leaves, vteps, placement)
    expected = {leaf: sum(1 for v in placement.values() if v == leaf) for leaf in leaves}
    # Hosts each leaf should know: those of its plane (all n with one plane).
    in_plane = {leaf: sum(expected[o] for o in leaves if _same_plane(o, leaf)) for leaf in leaves}
    good = 0
    for leaf in leaves:
        counts, neighbors = _view(tgen.gears[leaf], vteps)
        good += sum(min(counts.get(other, 0), expected[other]) for other in leaves
                    if other != leaf and _same_plane(other, leaf))
        good += min(neighbors, in_plane[leaf] - expected[leaf])
    # Remote MACs and remote MAC+IP neighbors expected at each leaf.
    return good, 2 * sum(in_plane[leaf] - expected[leaf] for leaf in leaves)


# Anchor groups (CAPSTONE_ANCHOR_GROUPS): host i is in group i % _GROUPS[0], on that group's VLAN/VNI
# (VNI 1000+g, bridge br1000+g, injection port inj<g>) on whichever leaf it is. 1 means one group.
_GROUPS = [1]


def _group(i):
    return i % _GROUPS[0]


def _port(group):
    return 'inj{}'.format(group)


def _bridges():
    return ['br{}'.format(1000 + g) for g in range(_GROUPS[0])]


def _vxlans():
    return ['vni{}'.format(1000 + g) for g in range(_GROUPS[0])]


def _by_group(ids):
    out = {}
    for i in ids:
        out.setdefault(_group(i), []).append(host(i))
    return out


def _ap_port(grid, cell, i):
    """The bridge port for robot i at an access point: one per access point and group bridge."""
    g = _group(i)
    return grid.port(cell) + ('g{}'.format(g) if g else '')


_L2U_SENDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'l2_update.py')


def _learn_ids(node, ids, workdir, tag):
    """Learn robots on one leaf: every group's entries in one bridge batch and one ip batch, so a wave costs
    two commands per leaf however many groups (VNIs) the leaf carries. Same entries as _learn, per group."""
    groups = sorted(_by_group(ids).items())
    if len(groups) == 1 and not _L2U[0]:
        g, hosts = groups[0]
        _learn(node, hosts, workdir, tag if g == 0 else '{}-g{}'.format(tag, g), group=g)
        return
    fdb_lines, neigh_lines, clear_lines, pairs = [], [], [], []
    for g, hosts in groups:
        port, bridge = _port(g), 'br{}'.format(1000 + g)
        for mac, ip in hosts:
            fdb_lines.append('fdb replace {} dev {} master dynamic\n'.format(mac, _AP_PORT.get(mac, port)))
            _LEARN_PORT[(node, mac)] = _AP_PORT.get(mac, port)
            # A robot that roamed without a gratuitous ARP is seen only by its MAC: no MAC+IP route.
            if mac not in _MAC_ONLY and not _BRIDGED:
                neigh_lines.append('neigh replace {} lladdr {} dev {} nud reachable protocol boot\n'.format(ip, mac, bridge))
            if _L2U[0]:
                clear_lines.append('fdb del {} dev vni{} self\n'.format(mac, 1000 + g))
        if _L2U[0]:
            macs = workdir / '{}-g{}.macs'.format(tag, g)
            macs.write_text('\n'.join(mac for mac, _ in hosts))
            pairs += ['l2u{}p'.format(g), str(macs)]
    fdb, neigh = workdir / (tag + '.fdb'), workdir / (tag + '.neigh')
    fdb.write_text(''.join(fdb_lines))
    neigh.write_text(''.join(neigh_lines))
    node.cmd_raises('bridge -batch {}'.format(fdb) + (' && ip -batch {}'.format(neigh) if neigh_lines else ''))
    learned = time.monotonic()
    for g, hosts in groups:
        for mac, _ in hosts:
            _LEARN_AT[(node, mac)] = learned
    if clear_lines:
        # The robot is local again: clear the VXLAN device's own entry learned from an earlier update frame
        # (see _learn).
        clear = workdir / (tag + '.vx-del')
        clear.write_text(''.join(clear_lines))
        node.cmd('bridge -force -batch {} 2>/dev/null'.format(clear))
    if pairs:
        # The access point's layer-2 update frame for each robot, once the leaf has learned it: one sender
        # per leaf for every group, so the frames do not slow the move loop.
        node.cmd_raises('python3 {} {}'.format(_L2U_SENDER, ' '.join(pairs)))


def _forget_ids(node, ids, workdir, tag, fdb_only=False):
    """Remove robots from one leaf: every group's entries in one ip batch and one bridge batch (see
    _learn_ids). Same entries as _forget, per group."""
    groups = sorted(_by_group(ids).items())
    if len(groups) == 1:
        g, hosts = groups[0]
        _forget(node, hosts, workdir, tag if g == 0 else '{}-g{}'.format(tag, g), group=g, fdb_only=fdb_only)
        return
    neigh_lines, fdb_lines = [], []
    for g, hosts in groups:
        for mac, ip in hosts:
            neigh_lines.append('neigh del {} dev br{}\n'.format(ip, 1000 + g))
            fdb_lines.append('fdb del {} dev {} master\n'.format(mac, _DEPART_PORT.pop(mac, _port(g))))
    fdb, neigh = workdir / (tag + '.fdb-del'), workdir / (tag + '.neigh-del')
    neigh.write_text(''.join(neigh_lines))
    fdb.write_text(''.join(fdb_lines))
    if not fdb_only:
        node.cmd('ip -force -batch {}'.format(neigh))
    node.cmd('bridge -force -batch {}'.format(fdb))


def _learn(node, hosts, workdir, tag, group=0):
    fdb, neigh = workdir / (tag + '.fdb'), workdir / (tag + '.neigh')
    port, bridge = _port(group), 'br{}'.format(1000 + group)
    fdb.write_text(''.join('fdb replace {} dev {} master dynamic\n'.format(mac, _AP_PORT.get(mac, port)) for mac, _ in hosts))
    for mac, _ in hosts:
        _LEARN_PORT[(node, mac)] = _AP_PORT.get(mac, port)
    # A robot that roamed without a gratuitous ARP is seen only by its MAC: no neighbor entry, no MAC+IP route.
    neigh.write_text(''.join('neigh replace {} lladdr {} dev {} nud reachable protocol boot\n'.format(ip, mac, bridge)
                             for mac, ip in hosts if mac not in _MAC_ONLY and not _BRIDGED))
    # One shell round trip per leaf: at sustained move rates the command overhead, not FRR, set the pace.
    node.cmd_raises('bridge -batch {}'.format(fdb) + (' && ip -batch {}'.format(neigh) if neigh.read_text() else ''))
    learned = time.monotonic()
    for mac, _ in hosts:
        _LEARN_AT[(node, mac)] = learned
    if _L2U[0]:
        # The robot is local again: clear the VXLAN device's own entry learned from an earlier update frame.
        # The kernel reports a tunnel-learned MAC to zebra only when that entry is created or changes leaf,
        # so a stale one (it lives 1-11 s) would hide the next update frame from this leaf.
        clear = workdir / (tag + '.vx-del')
        clear.write_text(''.join('fdb del {} dev vni{} self\n'.format(mac, 1000 + group) for mac, _ in hosts))
        node.cmd('bridge -force -batch {} 2>/dev/null'.format(clear))


_LEAF_AGENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'leaf_agent.py')


class _LeafAgents:
    """BMP flush: one long-lived agent per leaf (scenarios/leaf_agent.py), the lab's stand-in for a
    persistent management session to each switch. Used only by the flush's own thread."""

    def __init__(self, tgen):
        self.tgen, self.procs = tgen, {}

    def _ask(self, leaf, request):
        import subprocess
        import sys
        proc = self.procs.get(leaf)
        if proc is None or proc.poll() is not None:
            proc = self.procs[leaf] = self.tgen.net[leaf].popen(
                [sys.executable, '-u', _LEAF_AGENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True)
        proc.stdin.write(json.dumps(request) + '\n')
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline() or '{"error": "agent exited"}')
        if 'error' in reply:
            raise RuntimeError('leaf agent on {}: {}'.format(leaf, reply['error']))
        self.last_ms = reply.get('ms')   # time spent inside the agent, without the round trip
        return reply

    def _port(self, leaf, mac):
        return _LEARN_PORT.get((self.tgen.gears[leaf], mac), _port(_group(_MAC_INDEX[mac])))

    def ages(self, leaf, macs):
        """Seconds since the leaf last saw each robot on the port it learned it on; None if no local entry."""
        macs = [mac for mac in macs if mac in _MAC_INDEX]
        return self._ask(leaf, dict(op='ages', items=[[mac, self._port(leaf, mac)] for mac in macs]))['ages']

    def drop(self, leaf, macs):
        """The robots left this leaf: remove their local MAC and neighbor entries, so zebra withdraws
        their routes. Same effect as a Wi-Fi disconnect report."""
        rows = [(mac, _MAC_INDEX[mac]) for mac in macs if mac in _MAC_INDEX]
        self._ask(leaf, dict(
            op='drop',
            neigh=''.join('neigh del {} dev br{}\n'.format(host(i)[1], 1000 + _group(i)) for _, i in rows),
            fdb=''.join('fdb del {} dev {} master\n'.format(mac, self._port(leaf, mac)) for mac, _ in rows)))

    def close(self):
        for proc in self.procs.values():
            if proc.poll() is None:
                proc.stdin.close()
                proc.terminate()


def _forget(node, hosts, workdir, tag, group=0, fdb_only=False):
    """The robot left this leaf's access point: remove its local MAC and neighbor, so zebra withdraws
    its routes (anchor scoping, where the old leaf never hears of the move). fdb_only: only the bridge's
    MAC entry goes, as when it ages out; the kernel's ARP entry for the robot stays."""
    fdb, neigh = workdir / (tag + '.fdb-del'), workdir / (tag + '.neigh-del')
    neigh.write_text(''.join('neigh del {} dev br{}\n'.format(ip, 1000 + group) for _, ip in hosts))
    fdb.write_text(''.join('fdb del {} dev {} master\n'.format(mac, _DEPART_PORT.pop(mac, _port(group))) for mac, _ in hosts))
    if not fdb_only:
        node.cmd('ip -force -batch {}'.format(neigh))
    node.cmd('bridge -force -batch {}'.format(fdb))


def _speak_stuck(tgen, leaves, vteps, placement, workdir, tag, timeout=120):
    """A real robot keeps sending frames. Learn every still-wrong host once more on the leaf where it
    really is (as its next frame would) and time whether the fabric then recovers. Separates a
    protocol state that a silent host cannot leave from one that traffic does not repair either."""
    wrong, _ = _identity(tgen, leaves, vteps, placement)
    ids = sorted({i for bad in wrong.values() for i, _ in bad})
    for leaf in leaves:
        batch = [i for i in ids if placement[i] == leaf]
        if batch:
            _learn_ids(tgen.gears[leaf], batch, workdir, 'speak-{}-{}'.format(tag, leaf))
    t1, left, fixed = time.monotonic(), None, None
    while time.monotonic() - t1 < timeout:
        again, _ = _identity(tgen, leaves, vteps, placement)
        left = {leaf: len(b) for leaf, b in again.items()}
        if not again:
            fixed = round(time.monotonic() - t1, 2)
            break
        time.sleep(3)
    return dict(hosts=len(ids), fixed_after_s=fixed, still_wrong=left,
                dad_macs={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves})


def _stuck_dump(tgen, leaves, vteps, placement, path, limit=12):
    """Which hosts are wrong where, with zebra's and bgpd's view of each (written on a timeout)."""
    leaf_of = {ip: leaf for leaf, ip in vteps.items()}
    out, bad = [], []
    for leaf in leaves:
        node = tgen.gears[leaf]
        fdb = {}
        for line in _big(node, 'bridge fdb show dev {}'.format(VXLAN)).splitlines():
            parts = line.split()
            if parts and parts[0].startswith(MAC_PREFIX) and 'dst' in parts:
                fdb[parts[0]] = leaf_of.get(parts[parts.index('dst') + 1], parts[parts.index('dst') + 1])
        neigh = {}
        for line in _big(node, 'ip -4 neigh show dev br1000').splitlines():
            parts = line.split()
            if parts and 'lladdr' in parts:
                neigh[parts[0]] = (parts[parts.index('lladdr') + 1], 'extern_learn' in line, parts[-1])
        for i, at in placement.items():
            if at == leaf or not _knows(leaf, at):
                continue
            mac, ip = host(i)
            n_ = neigh.get(ip)
            if fdb.get(mac) != at or not n_ or not n_[1] or n_[0] != mac:
                bad.append((leaf, i, at, fdb.get(mac), n_))
    out.append('{} wrong (observer, host, expected leaf, fdb says, neigh)'.format(len(bad)))
    # The list above also counts a leftover injected neighbor on the old leaf. The bridge itself
    # forwarding a robot to the wrong place (a local entry on the old leaf, or a remote entry on
    # the true one) is what makes the robot unreachable:
    wrong, _ = _identity(tgen, leaves, vteps, placement)
    out.append('forwarding wrong: {} hosts'.format(len({i for b in wrong.values() for i, _ in b})))
    if _ANCHORS:
        # Anchor scoping: the anchors' routes are the remote view; robot leaves hold only their own.
        anchor_bad = _anchor_wrong(tgen, vteps, placement)
        bad += [(anchor, i, placement[i], seen, None) for anchor, b in anchor_bad.items() for i, seen in b]
        out[0] = '{} wrong (observer, host, expected leaf, fdb or anchor route says, neigh)'.format(len(bad))
    out += [repr(b) for b in bad]
    for leaf, i, at, _, _ in bad[:limit]:
        mac, ip = host(i)
        for name in sorted({leaf, at}):
            if leaf in _all_anchors() and name == leaf:
                out.append('---- {} (anchor) routes for host {} {}'.format(leaf, i, ip))
                out.append(tgen.gears[leaf].cmd('ip -4 route show vrf VRF500 {}'.format(ip)))
                out.append(tgen.gears[leaf].vtysh_cmd('show bgp l2vpn evpn route mac {}'.format(mac)))
                continue
            node = tgen.gears[name]
            out.append('---- {} view of host {} {} {} (expected on {})'.format(name, i, mac, ip, at))
            out.append(node.vtysh_cmd('show evpn mac vni 1000 mac {}'.format(mac)))
            out.append(node.vtysh_cmd('show evpn arp-cache vni 1000 ip {}'.format(ip)))
            out.append(node.vtysh_cmd('show bgp l2vpn evpn route mac {}'.format(mac)))
            out.append(node.cmd('bridge fdb show | grep -i {}; ip neigh show {}'.format(mac, ip)))
    Path(path).write_text('\n'.join(str(x) for x in out))
    return len(bad)


def _split_routes(node, vrf='VRF500'):
    """Host routes in the tenant VRF whose next hops point at more than one VTEP, and the route count."""
    routes = split = 0
    hops = None
    for line in _big(node, 'ip -4 route show vrf {}'.format(vrf)).splitlines() + ['end']:
        if not line.startswith(('\t', ' ')):
            if hops is not None:
                routes += 1
                split += len(hops) > 1
            hops = set() if line.startswith('45.') else None
            if hops is not None and ' via ' in line:
                hops.add(line.split(' via ')[1].split()[0])
        elif hops is not None and ' via ' in line:
            hops.add(line.split(' via ')[1].split()[0])
    return split, routes


def _wait(tgen, leaves, vteps, placement, n, timeout, samples, t0, split=None):
    good = total = 0
    while time.monotonic() - t0 < timeout:
        good, total = _correct(tgen, leaves, vteps, placement, n)
        samples.append((round(time.monotonic() - t0, 2), good, total))
        if split is not None:
            split.append((round(time.monotonic() - t0, 2),) + _split_routes(tgen.gears[leaves[0]]))
        if good >= total:
            return time.monotonic() - t0
        time.sleep(.5)
    return None


def run_waves(tgen, leaves, vteps, n, waves=4, settle=15, timeout=240, record=None, out_dir=None,
              fraction=1.0, period=0.0, seed=1, plane_of=None, anchors=None, groups=0):
    """plane_of (leaf -> plane) enables multi-plane EVPN: host i starts on leaves[i % len(leaves)]
    as before, belongs to that leaf's plane, and only moves between leaves of that plane."""
    leaves = list(leaves)
    _PLANE.clear()
    _PLANE.update(plane_of or {})
    # anchors: group -> anchor, or group -> [anchors] for anchor pairs; _ANCHORS keeps the first.
    _ANCHORS.clear()
    _ANCHOR_SETS.clear()
    for g, a in (anchors or {}).items():
        _ANCHOR_SETS[g] = list(a) if isinstance(a, (list, tuple)) else [a]
        _ANCHORS[g] = _ANCHOR_SETS[g][0]
    _DEPART_PORT.clear()
    _GROUPS[0] = max(1, groups or 1)
    _AP_PORT.clear()
    try:
        from ap_grid import from_env as _ap_from_env
    except ImportError:
        from scenarios.ap_grid import from_env as _ap_from_env
    grid = _ap_from_env(leaves, seed)
    _NEAR.clear()
    if grid and os.environ.get('CAPSTONE_FLOOR_NEIGHBOURS') == '1':
        _NEAR.update(grid.leaf_neighbours(diagonal=os.environ.get('CAPSTONE_FLOOR_DIAGONAL') == '1'))
    # CAPSTONE_L2_UPDATE=1: no disconnect report and no ageing. On every roam the access point floods a
    # layer-2 update frame with the robot's MAC; the old leaf learns the MAC on its VXLAN port and zebra
    # drops the local entry. Tunnel-learned entries for other leaves' robots are expected on every leaf.
    l2u = os.environ.get('CAPSTONE_L2_UPDATE') == '1'
    _L2U[0] = l2u
    del _BRIDGED[:]
    _BRIDGED_IP.clear()
    if os.environ.get('CAPSTONE_ANCHOR_BRIDGED') == '1':
        _BRIDGED.extend(1000 + g for g in range(int(os.environ.get('CAPSTONE_ANCHOR_GROUPS') or 1)))
        _BRIDGED_IP.update(dict(host(i) for i in range(n)))
    if l2u:
        _NEAR.update({leaf: set(leaves) - {leaf} for leaf in leaves})
    if os.environ.get('CAPSTONE_POD_PLANES') == '1':
        # Pod planes: the plane's reflectors give every robot leaf every robot of the plane.
        _NEAR.update({leaf: set(leaves) - {leaf} for leaf in leaves})
    # CAPSTONE_AP_JUMP=f: that share of roams lands on a random access point of a leaf that is neither the
    # robot's leaf nor a floor neighbour of it (Wi-Fi dead spot, reboot, robot carried across the floor).
    jump = float(os.environ.get('CAPSTONE_AP_JUMP') or 0)
    jump_rng = random.Random(seed + 17)
    if grid:
        near_all = grid.leaf_neighbours(diagonal=True)
    # Multi-plane with access points: each plane's leaves cover the whole floor with their own zones (every
    # access point is cabled to one leaf per plane), and a robot uses only its plane's leaves.
    grids = {0: grid}
    if grid and _PLANE:
        grids = {p: _ap_from_env([l for l in leaves if _PLANE.get(l, 0) == p], seed)
                 for p in sorted(set(_PLANE.get(l, 0) for l in leaves))}

    def leaf_at(i, cell):
        return grids[_PLANE.get(leaves[i % len(leaves)], 0)].leaf(cell)
    workdir = Path(tgen.logdir) / 'injected'
    workdir.mkdir(parents=True, exist_ok=True)
    routers = {name: tgen.gears[name] for name in tgen.routers()}
    for leaf in leaves:
        node = tgen.gears[leaf]
        # The neighbor table limit is global to the kernel, shared by every
        # namespace, and only settable from the host. Past it the kernel drops
        # neighbors, which would look like a control-plane failure.
        # Not visible inside a non-initial namespace; then the host must be checked by hand.
        value = node.cmd('cat /proc/sys/net/ipv4/neigh/default/gc_thresh3 2>/dev/null').strip()
        limit = int(value) if value.isdigit() else None
        if limit is not None and limit < 2 * n * len(leaves):
            raise RuntimeError('Raise net.ipv4.neigh.default.gc_thresh1-3 on the host above {} '
                               '(gc_thresh3 is {})'.format(2 * n * len(leaves), limit))
        if os.environ.get('CAPSTONE_INJECT_DEBUG'):
            # Diagnosis aid: zebra's own record of the kernel events it handled.
                        # Logging config is applied through mgmtd in this FRR, so it must go
            # through plain vtysh; "vtysh -d zebra" accepts it and does nothing.
            out = node.cmd('vtysh -c "conf t" -c "log file {}/{}/frr-debug.log debugging" -c "end"'.format(tgen.logdir, leaf))
            out += node.cmd('vtysh -d zebra -c "debug zebra kernel" -c "debug zebra vxlan"')
            if '%' in out:
                raise RuntimeError('enabling zebra debug on {} failed: {}'.format(leaf, out.strip()))
            (workdir / '{}-zebra-logging.txt'.format(leaf)).write_text(
                out + node.cmd('vtysh -d zebra -c "show logging" -c "show debugging"'))
        if os.environ.get('CAPSTONE_INJECT_VETH'):
            # A veth pair instead of a dummy: frames sent into inj0p enter the bridge on inj0, as a
            # robot's packets would (scenarios/talker.py). Otherwise identical.
            node.cmd_raises('ip link add {p} type veth peer name {p}p && ip link set {p} master br1000 && ip link set {p} up && ip link set {p}p up'.format(p=PORT))
        else:
            node.cmd_raises('ip link add {p} type dummy && ip link set {p} master br1000 && ip link set {p} up'.format(p=PORT))
        if grid:
            # One bridge port per access point cabled to this leaf.
            # One bridge port per access point cabled to this leaf, per group bridge (anchor groups).
            node.cmd_raises(' && '.join('ip link add {p} type dummy && ip link set {p} master br{b} && ip link set {p} up'.format(
                                            p=p + ('g{}'.format(g) if g else ''), b=1000 + g)
                                        for g in range(_GROUPS[0]) for p in grids[_PLANE.get(leaf, 0)].ports_of(leaf)))
        for g in range(1, _GROUPS[0]):
            # Anchor groups: one injection port per group, on that group's bridge.
            node.cmd_raises('ip link add {p} type dummy && ip link set {p} master br{b} && ip link set {p} up'.format(p=_port(g), b=1000 + g))
        if l2u:
            # Per group bridge: tunnel learning on (1 s ageing on the VXLAN device, so a robot that comes
            # back and leaves again is noticed again) and a veth to send the update frames in on.
            for g in range(_GROUPS[0]):
                node.cmd_raises('ip link set vni{v} type vxlan learning ageing 1 && bridge link set dev vni{v} learning on && '
                                'ip link add l2u{g} type veth peer name l2u{g}p && ip link set l2u{g} master br{v} && '
                                'bridge link set dev l2u{g} learning off && ip link set l2u{g} up && ip link set l2u{g}p up'.format(v=1000 + g, g=g))
        # Injected hosts send no traffic, so the kernel would age their FDB
        # entries out after the default 300 s and zebra would correctly withdraw
        # them; that is not churn we injected. Model hosts that keep talking.
        for bridge in _bridges():
            node.cmd_raises('ip link set {} type bridge ageing_time 8640000'.format(bridge))
    placement = {i: leaves[i % len(leaves)] for i in range(n)}
    summary = dict(hosts=n, leaves=leaves, waves=[])
    flutter = {}
    if grid:
        cell_of = grid.place(n)
        # Boundary flutter: the first CAPSTONE_AP_FLUTTER robots sit on a leaf boundary and cross it every wave.
        pairs = grid.boundary_pairs()
        for k in range(min(n, int(os.environ.get('CAPSTONE_AP_FLUTTER') or 0))):
            flutter[k] = pairs[(k * 37) % len(pairs)]
            cell_of[k] = flutter[k][0]
        for i, cell in cell_of.items():
            placement[i] = leaf_at(i, cell)
            _AP_PORT[host(i)[0]] = _ap_port(grid, cell, i)
        summary['ap'] = dict(grid=[grid.width, grid.height], layout=grid.layout, aisle_bias=grid.aisle_bias,
                             flutter=len(flutter), crossing_fraction_model=round(grid.crossing_fraction(), 4),
                             waves=[])
    # Research options that change how many route changes a leaf receives (lab/benchmark_topology.py).
    summary['options'] = dict(overlay_spines=int(os.environ.get('CAPSTONE_OVERLAY_SPINES') or 0),
                              shared_rd=os.environ.get('CAPSTONE_SHARED_RD') == '1', anchor=bool(_ANCHORS), anchor_groups=_GROUPS[0] if _ANCHORS else 0)
    if _ANCHORS:
        summary['anchors'] = {str(p): a for p, a in _ANCHORS.items()}
        summary['anchor_sets'] = {str(p): names for p, names in _ANCHOR_SETS.items()}
    if _PLANE:
        summary['planes'] = {leaf: _PLANE.get(leaf, 0) for leaf in leaves}

    def snapshot():
        cpu = {name: {d: _cpu_seconds(r, d) for d in ('bgpd', 'zebra')} for name, r in routers.items()}
        bgp = {name: _bgp_counters(r) for name, r in routers.items()}
        rss = {name: {d: _rss_kb(r, d) for d in ('bgpd', 'zebra')} for name, r in routers.items()}
        return cpu, bgp, rss

    # Per-callback CPU on one leaf and one spine: where inside bgpd and zebra a wave's time goes.
    profiled = [leaves[0]] + sorted(name for name in routers if name.startswith('spine'))[:1]
    profile = bool(os.environ.get('CAPSTONE_INJECT_PROFILE'))

    def events():
        return {name: {d: _event_cpu(routers[name], d) for d in ('bgpd', 'zebra')} for name in profiled} if profile else {}

    def counters(index):
        """Raw cumulative counters, for offline diffs: what bgpd sent zebra, and work-queue activity."""
        if not profile:
            return
        for name in profiled:
            text = ''.join('### {} {}\n{}\n'.format(d, c, routers[name].cmd('vtysh -d {} -c "{}" 2>/dev/null'.format(d, c)))
                           for d, c in (('zebra', 'show zebra client'), ('zebra', 'show work-queues'),
                                        ('bgpd', 'show work-queues'), ('zebra', 'show dataplane')))
            (Path(out_dir or workdir) / 'counters-wave{}-{}.txt'.format(index, name)).write_text(text)

    def sampler(index, stop):
        """Stack samples of leaf zebra and bgpd during a wave (gdb, about one per second each)."""
        import subprocess
        node = routers[profiled[0]]
        pids = {d: node.cmd('cat /var/run/frr/{}.pid 2>/dev/null'.format(d)).strip() for d in ('zebra', 'bgpd')}
        with open(str(Path(out_dir or workdir) / 'stacks-wave{}-{}.txt'.format(index, profiled[0])), 'w') as out:
            while not stop.is_set():
                for d, pid in pids.items():
                    if not pid.isdigit() or stop.is_set():
                        continue
                    try:
                        text = subprocess.run(['gdb', '-p', pid, '-batch', '-nx', '-ex', 'thread apply all bt 16'],
                                              capture_output=True, text=True, timeout=30).stdout
                    except Exception as error:  # noqa: a failed sample is not a failed test
                        text = 'sample failed: {}'.format(error)
                    out.write('=== {} {:.2f}\n{}\n'.format(d, time.monotonic(), text))
                    out.flush()
                stop.wait(0.5)

    # Light overlapping churn (CAPSTONE_INJECT_LIGHT=1): polling every router between waves takes
    # about 2 s, which caps the move rate a sustained-load test can offer. The churn waves then
    # only move robots; one snapshot before the first and one after the last give the totals
    # (summary['churn']).
    light = bool(period) and os.environ.get('CAPSTONE_INJECT_LIGHT') == '1'

    # Anchor research knobs. CAPSTONE_ANCHOR_ORDER=make: the robot joins its new access point before the old
    # one reports the disconnect (802.11r-style fast roaming), CAPSTONE_ANCHOR_DISCONNECT_DELAY seconds later.
    # CAPSTONE_ANCHOR_MISS=f: that fraction of disconnects is never reported (seeded), so the old leaf keeps
    # the robot as local.
    order = os.environ.get('CAPSTONE_ANCHOR_ORDER', 'break')
    disconnect_delay = float(os.environ.get('CAPSTONE_ANCHOR_DISCONNECT_DELAY', '0'))
    miss = float(os.environ.get('CAPSTONE_ANCHOR_MISS', '0'))
    miss_rng = random.Random(seed + 7)
    summary['missed_disconnects'] = []

    # Silent roams (CAPSTONE_ANCHOR_AGEING=s): no disconnect is reported, as when access points are bridged
    # into the leaf. The old leaf keeps the robot as local until its MAC entry ages out, s seconds after the
    # robot's last frame there; a robot that comes back first keeps it alive. (robot, leaf) -> (due, port).
    ageing = float(os.environ.get('CAPSTONE_ANCHOR_AGEING') or 0)
    # CAPSTONE_BMP_FLUSH=1|observe (scenarios/bmp_flush.py): a controller following the anchors' BMP
    # mirrors tells the old leaf to drop a robot (1: no disconnect reports, and ageing only as a slow
    # backstop, CAPSTONE_BMP_FLUSH_BACKSTOP seconds, default 60, 0 for none), or only measures how long
    # two leaves held each robot at the anchor (observe).
    flush_mode = os.environ.get('CAPSTONE_BMP_FLUSH') or ''
    if flush_mode == '1':
        ageing = float(os.environ.get('CAPSTONE_BMP_FLUSH_BACKSTOP') or 60)
    watcher = agents = None
    summary['backstop_used'] = 0
    _LEARN_PORT.clear()
    _MAC_INDEX.clear()
    _MAC_INDEX.update({host(i)[0]: i for i in range(n)})
    if flush_mode:
        if flush_mode not in ('1', 'observe'):
            raise RuntimeError('CAPSTONE_BMP_FLUSH is 1 or observe')
        if not _ANCHORS or os.environ.get('CAPSTONE_ANCHOR_RS') != '1' or not out_dir:
            raise RuntimeError('CAPSTONE_BMP_FLUSH needs route-server anchors (CAPSTONE_ANCHOR_RS=1) and a run directory')
        try:
            from bmp_flush import Watcher
        except ImportError:
            from scenarios.bmp_flush import Watcher
        agents = _LeafAgents(tgen)

        def still_there(mac, leaf):
            # Really on that leaf: assigned to it, and the leaf has applied that arrival.
            return (placement.get(_MAC_INDEX.get(mac)) == leaf
                    and _LEARN_AT.get((tgen.gears[leaf], mac), -1) >= _ASSIGNED_AT.get(mac, 0))
        watcher = Watcher(
            out_dir, _ANCHOR_SETS, vteps, MAC_PREFIX, act=flush_mode == '1', leaf_io=agents,
            still_there=still_there, near=_NEAR)
    # CAPSTONE_AGEING_FDB_ONLY=1: ageing removes only the bridge's MAC entry, as Linux does; the ARP entry stays.
    fdb_only_ageing = os.environ.get('CAPSTONE_AGEING_FDB_ONLY') == '1'
    # CAPSTONE_ROAM_SILENT=f: that fraction of leaf-changing roams sends no gratuitous ARP, so the new leaf
    # learns only the robot's MAC until a later roam with one.
    silent = float(os.environ.get('CAPSTONE_ROAM_SILENT') or 0)
    silent_rng = random.Random(seed + 13)
    _MAC_ONLY.clear()
    summary['silent_roams'] = 0
    pending = {}
    summary['ageing_s'] = ageing

    def expire(index, now=None):
        now = time.monotonic() if now is None else now
        by_leaf = {}
        for key, (due, port) in sorted(pending.items()):
            if due <= now:
                del pending[key]
                i, leaf = key
                if placement[i] != leaf:
                    by_leaf.setdefault(leaf, []).append((i, port))
        for leaf, items in by_leaf.items():
            if flush_mode == '1':
                # The backstop: count the robots the flush had not already removed from this leaf. Its own
                # agent is not used here; the flush thread owns it.
                fdb = ''.join(tgen.gears[leaf].cmd('bridge fdb show br {} 2>/dev/null'.format(b)) for b in _bridges())
                local = {line.split()[0] for line in fdb.splitlines() if ' master ' in line and ' dev vni' not in line}
                summary['backstop_used'] += sum(1 for i, _ in items if host(i)[0] in local)
            for i, port in items:
                _DEPART_PORT[host(i)[0]] = port
            _forget_ids(tgen.gears[leaf], [i for i, _ in items], workdir, 'age{}-{}'.format(index, leaf), fdb_only=fdb_only_ageing)

    def depart(index, departed):
        """Anchor scoping: the old leaf drops each robot that left (its Wi-Fi disconnect), or, with silent
        roams, once its MAC entry ages out."""
        departed = dict(departed or {})
        if l2u:
            return  # nobody tells the old leaf: it finds out from the flooded update frame
        if flush_mode == '1' and not ageing:
            return  # nobody tells the old leaf: the BMP flush does, once the new leaf's route reaches an anchor
        if ageing:
            now = time.monotonic()
            for i, at in departed.items():
                pending[(i, at)] = (now + ageing, _DEPART_PORT.pop(host(i)[0], _port(_group(i))))
            return
        if miss and departed:
            skipped = set(miss_rng.sample(sorted(departed), int(len(departed) * miss)))
            summary['missed_disconnects'].append(dict(wave=index, hosts=sorted(skipped)))
            departed = {i: at for i, at in departed.items() if i not in skipped}
        for leaf in leaves:
            leaving = [i for i, at in departed.items() if at == leaf]
            if leaving:
                _forget_ids(tgen.gears[leaf], leaving, workdir, 'w{}-{}'.format(index, leaf))

    def move_hosts(index, moves, departed):
        if order != 'make':
            depart(index, departed)
        if ageing:
            for key in [k for k in pending if placement[k[0]] == k[1] and k[0] in moves]:
                del pending[key]  # back on that leaf before its entry aged out: the entry stays fresh
            expire(index)
        batches = [(leaf, [i for i, at in placement.items() if at == leaf and (index < 0 or i in moves)]) for leaf in leaves]
        batches = [(leaf, ids) for leaf, ids in batches if ids]
        if os.environ.get('CAPSTONE_PARALLEL_LEARN') == '1' and len(batches) > 1:
            # Every leaf at once, as robots arriving at different leaves would be.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(len(batches)) as pool:
                for f in [pool.submit(_learn_ids, tgen.gears[leaf], ids, workdir, 'w{}-{}'.format(index, leaf)) for leaf, ids in batches]:
                    f.result()
        else:
            for leaf, ids in batches:
                _learn_ids(tgen.gears[leaf], ids, workdir, 'w{}-{}'.format(index, leaf))
        if order == 'make':
            time.sleep(disconnect_delay)
            depart(index, departed)

    def phase(index, moves, wait=True, departed=None):
        if light and not wait:
            if record:  # one journal line per wave, so inject_count.py can count routes per wave (per second)
                record('inject', phase='wave_start', wave=index, hosts=n)
            t0 = time.monotonic()
            move_hosts(index, moves, departed)
            applied = time.monotonic() - t0
            time.sleep(max(0.0, period - applied))
            summary['waves'].append(dict(wave=index, moves=len(moves), apply_seconds=round(applied, 2),
                                         converge_seconds=-1, started=t0))
            return summary['waves'][-1]
        cpu0, bgp0, _ = snapshot()
        ev0 = events()
        if index <= 0:
            counters(index - 1 if index == 0 else -2)
        sampling = None
        if os.environ.get('CAPSTONE_INJECT_GDB') and index >= 0:
            import threading
            sampling = threading.Event()
            threading.Thread(target=sampler, args=(index, sampling), daemon=True).start()
        if record:
            record('inject', phase='wave_start', wave=index, hosts=n)
        t0 = time.monotonic()
        move_hosts(index, moves, departed)
        applied = time.monotonic() - t0
        samples = []
        split_samples = [] if profile else None
        if wait:
            converged = _wait(tgen, leaves, vteps, placement, n, timeout, samples, t0, split_samples)
            speak = None
            if converged is None:
                _stuck_dump(tgen, leaves, vteps, placement, Path(out_dir or workdir) / 'stuck-wave{}.txt'.format(index))
                if os.environ.get('CAPSTONE_INJECT_SPEAK_STUCK') == '1':
                    speak = _speak_stuck(tgen, leaves, vteps, placement, workdir, 'w{}'.format(index))
            if record:
                record('inject', phase='wave_converged', wave=index, seconds=converged)
            if sampling:
                sampling.set()
            time.sleep(settle)  # Let late work (withdrawals, queues) finish inside the measurement.
        else:
            # Overlapping churn: the next wave starts after `period` seconds, converged or not.
            converged = -1
            time.sleep(max(0.0, period - (time.monotonic() - t0)))
        if sampling:
            sampling.set()
        cpu1, bgp1, rss = snapshot()
        ev1 = events()
        counters(index)
        cpu = {name: {d: (round(cpu1[name][d] - cpu0[name][d], 2) if cpu1[name][d] is not None and cpu0[name][d] is not None else None)
                      for d in ('bgpd', 'zebra')} for name in routers}
        updates = sum(bgp1[name][0] - bgp0[name][0] for name in routers)
        drops = sum(bgp1[name][1] - bgp0[name][1] for name in routers)
        result = dict(wave=index, moves=len(moves), apply_seconds=round(applied, 2),
                      converge_seconds=None if converged is None else round(converged, 2),
                      updates_received=updates, session_drops=drops,
                      updates_by_router={name: bgp1[name][0] - bgp0[name][0] for name in routers},
                      bgpd_cpu_seconds=round(sum(c['bgpd'] or 0 for c in cpu.values()), 2),
                      zebra_cpu_seconds=round(sum(c['zebra'] or 0 for c in cpu.values()), 2),
                      cpu=cpu, rss_kb=rss, dad_macs={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves},
                      progress=samples, speak_stuck=speak if wait else None)
        if profile:
            # (seconds into the wave, host routes pointing at two VTEPs, host routes) on the first leaf
            result['split_routes'] = (split_samples or []) + [('end',) + _split_routes(tgen.gears[leaves[0]])]
            result['event_cpu'] = {name: {d: _event_cpu_delta(ev0[name][d], ev1[name][d]) for d in ('bgpd', 'zebra')}
                                   for name in profiled}
        summary['waves'].append(result)
        if out_dir:
            (Path(out_dir) / 'injected_churn.json').write_text(json.dumps(summary, indent=2))
        return result

    # CAPSTONE_ANCHOR_SAMPLE=k: every k waves, read every anchor's host routes and classify each robot of its
    # group that last changed leaf 3 or more waves ago: right leaf, stale leaf, split (two next hops), missing.
    sample_every = int(os.environ.get('CAPSTONE_ANCHOR_SAMPLE') or 0) if _ANCHORS else 0
    last_move = {i: -10 for i in range(n)}
    summary['anchor_samples'] = []

    def sample(index):
        for g, names in sorted(_ANCHOR_SETS.items()):
            mine = [i for i in placement if _GROUPS[0] == 1 or _group(i) == g]
            settled = [i for i in mine if index - last_move[i] >= 3]
            for a in names:
                routes = _anchor_routes(tgen.gears[a], vteps)
                c = dict(right=0, stale=0, split=0, missing=0)
                for i in settled:
                    r = routes.get(host(i)[1])
                    c['right' if r == placement[i] else 'missing' if r is None else 'split' if isinstance(r, tuple) else 'stale'] += 1
                summary['anchor_samples'].append(dict(wave=index, anchor=a, group=g, settled=len(settled),
                                                      pending_ageing=len(pending), **c))

    # Anchor failover (CAPSTONE_ANCHOR_FAIL_AT / _RESTORE_AT = wave): group 0's first anchor shuts all its BGP
    # sessions, then reopens them; its pair partner keeps serving. Re-sync = time until it again holds a
    # host route for every robot of its group.
    fail_at = int(os.environ.get('CAPSTONE_ANCHOR_FAIL_AT') or -1) if _ANCHORS else -1
    restore_at = int(os.environ.get('CAPSTONE_ANCHOR_RESTORE_AT') or -1)
    failed = _ANCHOR_SETS.get(0, [None])[0]
    summary['failover'] = None

    def bgp_shut(name, shut):
        # Every BGP session of the anchor: the spine peer group and, with route-reflector anchors, its
        # multihop sessions to the robot leaves. Its AS number is read from its own configuration.
        conf = tgen.gears[name].cmd('vtysh -c "show running-config bgpd"')
        asn = next(l.split()[2] for l in conf.splitlines() if l.startswith('router bgp ') and ' vrf ' not in l)
        peers = ['fabric'] + [l.split()[1] for l in conf.splitlines() if l.startswith(' neighbor ') and 'ebgp-multihop' in l]
        cmds = ' '.join('-c "{}neighbor {} shutdown"'.format('' if shut else 'no ', p) for p in peers)
        out = tgen.gears[name].cmd('vtysh -c "conf t" -c "router bgp {}" {} -c "end"'.format(asn, cmds))
        if '%' in out:
            raise RuntimeError('anchor failover command failed on {}: {}'.format(name, out.strip()))

    def resync(t0, record_to):
        group = [i for i in placement if _GROUPS[0] == 1 or _group(i) == 0]
        while time.monotonic() - t0 < 120:
            have = sum(1 for i in group if host(i)[1] in _anchor_routes(tgen.gears[failed], vteps))
            record_to['routes_seen'] = have
            if have >= len(group):
                record_to['resync_s'] = round(time.monotonic() - t0, 2)
                return
            time.sleep(0.5)

    if watcher:
        watcher.start()  # before the initial learn, so it knows every robot's first leaf
    phase(-1, set(range(n)))  # Initial learn: every host appears on its first leaf.
    summary['placement'] = placement
    rng = random.Random(seed)
    if light:
        churn0, churn_t0 = snapshot(), time.monotonic()
    resync_thread = None
    for wave in range(waves):
        if wave == fail_at and failed:
            bgp_shut(failed, True)
            summary['failover'] = dict(anchor=failed, fail_wave=wave, restore_wave=restore_at, resync_s=None)
        if wave == restore_at and summary['failover']:
            import threading
            bgp_shut(failed, False)
            resync_thread = threading.Thread(target=resync, args=(time.monotonic(), summary['failover']), daemon=True)
            resync_thread.start()
        if sample_every and wave and wave % sample_every == 0:
            sample(wave)
        # fraction < 1 moves a random subset each wave, each to a random other leaf.
        if grid:
            # Access-point roams: fraction of the roaming robots step to a neighbouring access point,
            # and every flutter robot crosses its boundary. Only leaf changes are EVPN moves.
            roamers = [i for i in range(n) if i not in flutter]
            moved = set(rng.sample(roamers, max(1, int(len(roamers) * fraction)))) | set(flutter)
            inter = intra = 0
            departed = {} if _ANCHORS else None
            for i in moved:
                old = cell_of[i]
                new = (flutter[i][1] if old == flutter[i][0] else flutter[i][0]) if i in flutter else grid.step(old)
                if jump and i not in flutter and jump_rng.random() < jump:
                    here = leaf_at(i, old)
                    far = [c for c in sorted(grid.owner) if leaf_at(i, c) != here and leaf_at(i, c) not in near_all[here]]
                    if far:
                        new = jump_rng.choice(far)
                        summary['jumps'] = summary.get('jumps', 0) + 1
                cell_of[i] = new
                mac = host(i)[0]
                if leaf_at(i, new) != leaf_at(i, old):
                    inter += 1
                    last_move[i] = wave
                    if silent and silent_rng.random() < silent:
                        _MAC_ONLY.add(mac)
                        summary['silent_roams'] += 1
                    else:
                        _MAC_ONLY.discard(mac)
                    if departed is not None:
                        # Anchors: the old leaf drops the robot when its access point reports the disconnect.
                        departed[i] = placement[i]
                        _DEPART_PORT[mac] = _AP_PORT[mac]
                    placement[i] = leaf_at(i, new)
                    _ASSIGNED_AT[mac] = time.monotonic()
                else:
                    intra += 1
                _AP_PORT[mac] = _ap_port(grid, new, i)
            summary['ap']['waves'].append(dict(wave=wave, inter_leaf=inter, same_leaf=intra))
            phase(wave, moved, wait=not period, departed=departed)
            continue
        moved = set(range(n)) if fraction >= 1 else set(rng.sample(range(n), max(1, int(n * fraction))))
        departed = {i: placement[i] for i in moved} if _ANCHORS else None
        for i in moved:
            ring = [leaf for leaf in leaves if _same_plane(leaf, placement[i])]  # all leaves with one plane
            if fraction >= 1:
                placement[i] = ring[(ring.index(placement[i]) + 1) % len(ring)]
            else:
                placement[i] = rng.choice([leaf for leaf in ring if leaf != placement[i]])
        phase(wave, moved, wait=not period, departed=departed)
    if light:
        (cpu0, bgp0, _), (cpu1, bgp1, rss) = churn0, snapshot()
        summary['churn'] = dict(
            seconds=round(time.monotonic() - churn_t0, 2), moves=sum(w['moves'] for w in summary['waves'] if w['wave'] >= 0),
            cpu={name: {d: (round(cpu1[name][d] - cpu0[name][d], 2) if cpu1[name][d] is not None and cpu0[name][d] is not None else None)
                        for d in ('bgpd', 'zebra')} for name in routers},
            updates_by_router={name: bgp1[name][0] - bgp0[name][0] for name in routers},
            session_drops=sum(bgp1[name][1] - bgp0[name][1] for name in routers), rss_kb=rss)
        if out_dir:
            (Path(out_dir) / 'injected_churn.json').write_text(json.dumps(summary, indent=2))
    if resync_thread:
        resync_thread.join(timeout=120)
    if ageing and pending and flush_mode != '1':  # the backstop is not a timer to wait out
        # Let every stale entry age out before the final wait, as the leaves' timers would.
        t0 = time.monotonic()
        while pending:
            time.sleep(max(0.0, min(v[0] for v in pending.values()) - time.monotonic()))
            expire(waves)
        summary['ageing_flush_s'] = round(time.monotonic() - t0, 2)
    if sample_every:
        sample(waves)
    if period:
        # Final wait: does the fabric reach the last placement after overlapping churn?
        phase(waves, set(), wait=True)
    if watcher:
        watcher.stop()
        agents.close()
        summary['bmp_flush'] = watcher.summary()
        summary['bmp_flush']['backstop_used'] = summary['backstop_used']
        (Path(out_dir) / 'bmp_flush.json').write_text(json.dumps(
            dict(summary=summary['bmp_flush'], windows=watcher.windows()), indent=1))
        if not summary['bmp_flush']['saw_frames']:
            raise RuntimeError('CAPSTONE_BMP_FLUSH read no BMP frames: run with PROFILE=bmp (route mirroring)')
    if os.environ.get('CAPSTONE_VERIFY_FINAL') == '1':
        summary['final_verify'] = _verify_final(tgen, leaves, vteps, placement, Path(out_dir or workdir))
        if out_dir:
            (Path(out_dir) / 'injected_churn.json').write_text(json.dumps(summary, indent=2))
    return summary


def _verify_final(tgen, leaves, vteps, placement, out_dir):
    """Per robot, per leaf, once moves have stopped: the robot's own leaf forwards it locally, and
    every other leaf's MAC (FDB) and MAC+IP (neighbor) entries point at that leaf. Also records
    each leaf's duplicate-address-detection state."""
    remote_wrong = _stuck_dump(tgen, leaves, vteps, placement, out_dir / 'final-verify-remote.txt', limit=5)
    macs = {host(i)[0]: i for i in placement}
    home_wrong, foreign = [], 0
    for leaf in leaves:
        master, _ = _fdb(tgen.gears[leaf], macs)
        home_wrong += [(leaf, i) for i, at in placement.items() if at == leaf and master.get(host(i)[0]) != 'local']
        # Multi-plane: a leaf must hold nothing for another plane's hosts.
        # Anchor scoping: nothing for any robot of another leaf.
        foreign += sum(1 for i, at in placement.items() if not _knows(leaf, at) and not _near(leaf, at)
                       and host(i)[0] in master)
    dad = {}
    for leaf in leaves:
        z = tgen.gears[leaf].vtysh_cmd('show evpn json', isjson=True) or {}
        dad[leaf] = z.get('isDuplicateAddrDetection')
    # Remote MAC + MAC+IP on the other leaves of the host's plane, local MAC on its own leaf.
    # Anchor scoping: a host route on the plane's anchor and a local MAC on its own leaf.
    checks = sum(2 * sum(1 for leaf in leaves if leaf != at and _knows(leaf, at)) + 1 + bool(_ANCHORS)
                 for at in placement.values())
    result = dict(robots=len(placement), leaves=len(leaves), planes=1 + max(_PLANE.values(), default=0), checks=checks,
                  anchors=dict(_ANCHORS) or None,
                  # MACs that duplicate-address detection flagged, per leaf, once moves stop.
                  dad_macs={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves},
                  remote_wrong=remote_wrong, home_wrong=len(home_wrong), home_wrong_sample=home_wrong[:10],
                  foreign_entries=foreign, dad_enabled=dad,
                  all_correct=remote_wrong == 0 and not home_wrong and not foreign)
    (out_dir / 'final-verify.json').write_text(json.dumps(result, indent=1))
    return result


# ---------------------------------------------------------------- scenarios
# Run after run_waves(..., waves=0) has learned every host on its first leaf.

def _fdb(node, macs):
    """Per MAC: where the bridge forwards ('local' or remote VTEP) and stale VXLAN 'self' entries."""
    # Unfiltered output always names the device; `show dev X` leaves the
    # `dev` column out, which made remote entries look local.
    master, selfdst = {}, {}
    lines = [line for bridge in _bridges() for line in _big(node, 'bridge fdb show br {}'.format(bridge)).splitlines()]
    vxlans = set(_vxlans())
    for line in lines:
        p = line.split()
        if not p or p[0] not in macs or 'dev' not in p:
            continue
        port = p[p.index('dev') + 1]
        if 'master' in p and 'vlan' not in p:
            master[p[0]] = 'vxlan' if port in vxlans else 'local'
        elif 'self' in p and 'dst' in p and port in vxlans:
            selfdst[p[0]] = p[p.index('dst') + 1]
    return master, selfdst


def _identity(tgen, leaves, vteps, placement):
    """Per leaf: hosts the bridge forwards to the wrong place, and stale VXLAN entries."""
    leaf_of = {ip: leaf for leaf, ip in vteps.items()}
    index = {host(i)[0]: i for i in placement}
    wrong, stale = {}, {}
    for leaf in leaves:
        master, selfdst = _fdb(tgen.gears[leaf], index)
        for mac, i in index.items():
            where = leaf if master.get(mac) == 'local' else leaf_of.get(selfdst.get(mac)) if master.get(mac) == 'vxlan' else None
            # No entry is right for a host this leaf should not know (another plane, or anchor scoping).
            if where != (placement[i] if _knows(leaf, placement[i]) else None):
                wrong.setdefault(leaf, []).append((i, where))
            elif master.get(mac) == 'local' and mac in selfdst:
                stale.setdefault(leaf, []).append((i, leaf_of.get(selfdst[mac], selfdst[mac])))
    for anchor, bad in _anchor_wrong(tgen, vteps, placement).items():
        wrong[anchor] = bad
    return wrong, stale


def flap_test(tgen, leaves, vteps, placement, delays=(1.0, 3.0, 10.0), group=50, settle=60, workdir=None):
    """Move groups A->B and straight back after each delay; check every host on every leaf."""
    results = []
    start = 0
    for delay in delays:
        ids = list(range(start, start + group))
        start += group
        home = {i: placement[i] for i in ids}
        away = {i: leaves[(leaves.index(home[i]) + 1) % len(leaves)] for i in ids}
        t0 = time.monotonic()
        for leaf in leaves:
            batch = [host(i) for i in ids if away[i] == leaf]
            if batch:
                _learn(tgen.gears[leaf], batch, workdir, 'flap{}-out-{}'.format(delay, leaf))
        time.sleep(delay)
        for leaf in leaves:
            batch = [host(i) for i in ids if home[i] == leaf]
            if batch:
                _learn(tgen.gears[leaf], batch, workdir, 'flap{}-back-{}'.format(delay, leaf))
        back = time.monotonic() - t0
        converged, wrong, stale = None, {}, {}
        while time.monotonic() - t0 < settle:
            all_wrong, all_stale = _identity(tgen, leaves, vteps, placement)
            wrong = {leaf: [w for w in bad if w[0] in home] for leaf, bad in all_wrong.items()}
            wrong = {leaf: bad for leaf, bad in wrong.items() if bad}
            stale = {leaf: [w for w in bad if w[0] in home] for leaf, bad in all_stale.items()}
            stale = {leaf: bad for leaf, bad in stale.items() if bad}
            if not wrong and not stale:
                converged = time.monotonic() - t0
                break
            time.sleep(1)
        detail = []
        samples = sorted({i for bad in list(wrong.values()) + list(stale.values()) for i, _ in bad})[:2]
        for i in samples:
            mac = host(i)[0]
            views = {}
            for leaf in leaves:
                node = tgen.gears[leaf]
                views[leaf] = dict(
                    fdb=[l for l in node.cmd('bridge fdb show | grep -i {}'.format(mac)).splitlines()],
                    zebra=node.cmd('vtysh -c "show evpn mac vni 1000 mac {}"'.format(mac)).strip()[:400],
                    bgp=node.cmd('vtysh -c "show bgp l2vpn evpn route mac {}"'.format(mac)).strip()[:1500])
            detail.append(dict(host=i, mac=mac, home=home[i], away=away[i], views=views))
        results.append(dict(delay=delay, hosts=group, back_issued_s=round(back, 3),
                            converged_s=None if converged is None else round(converged, 2),
                            wrong_after_settle={leaf: len(bad) for leaf, bad in wrong.items()},
                            stale_vxlan_after_settle={leaf: len(bad) for leaf, bad in stale.items()},
                            dad_macs={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves}, detail=detail))
    return results


def peer_delete_test(tgen, leaf='leaf1', victim='spine1', other='spine2', probe_s=90, mode='peer'):
    """Delete a loaded peer on a running router; measure bgpd stall and other sessions.

    mode: 'peer' deletes the peer; 'shutdown' shuts it down and deletes it at once;
    'clear' hard-clears it and deletes it at once; 'group' deletes the whole peer-group
    (the path bgpd takes at exit); 'instance' removes the BGP instance."""
    import threading
    router = tgen.gears[leaf]
    asn = 65010 + int(leaf[4:])
    samples = []
    stop = threading.Event()

    def probe():
        while not stop.is_set():
            t = time.monotonic()
            router.cmd('vtysh -c "show bgp summary json" >/dev/null 2>&1')
            samples.append((t, time.monotonic() - t))
            time.sleep(.2)

    def peer_state(node, peer):
        out = node.vtysh_cmd('show bgp neighbors {} json'.format(peer), isjson=True) or {}
        p = out.get(peer, {})
        return dict(state=p.get('bgpState'), drops=p.get('connectionsDropped'), established=p.get('connectionsEstablished'),
                    hold_ms=p.get('bgpTimerHoldTimeMsecs'))

    before = dict(other_from_leaf=peer_state(router, 'eth-' + other),
                  leaf_from_other=peer_state(tgen.gears[other], 'eth-' + leaf))
    prefixes = router.vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}
    thread = threading.Thread(target=probe, daemon=True)
    thread.start()
    time.sleep(3)
    t0 = time.monotonic()
    conf = 'vtysh -c "configure terminal" -c "router bgp {}" '.format(asn)
    delete = '-c "no neighbor eth-{} interface"'.format(victim)
    cpu0 = _cpu_seconds(router, 'bgpd')
    if mode == 'peer':
        router.cmd(conf + delete)
    elif mode == 'shutdown':
        router.cmd(conf + '-c "neighbor eth-{} shutdown" '.format(victim) + delete)
    elif mode == 'clear':
        router.cmd('vtysh -c "clear bgp eth-{}"'.format(victim))
        router.cmd(conf + delete)
    elif mode == 'group':
        router.cmd(conf + '-c "no neighbor fabric peer-group"')
    elif mode == 'instance':
        router.cmd('vtysh -c "configure terminal" -c "no router bgp {} vrf VRF500" -c "no router bgp {}"'.format(asn, asn))
    command_s = time.monotonic() - t0
    time.sleep(probe_s)
    stop.set()
    thread.join(10)
    after = dict(other_from_leaf=peer_state(router, 'eth-' + other),
                 leaf_from_other=peer_state(tgen.gears[other], 'eth-' + leaf))
    worst = max((d for t, d in samples if t >= t0 - 1), default=None)
    cpu1 = _cpu_seconds(router, 'bgpd')
    return dict(leaf=leaf, deleted=victim, mode=mode, command_seconds=round(command_s, 2),
                bgpd_cpu_seconds=None if cpu0 is None or cpu1 is None else round(cpu1 - cpu0, 2),
                bgpd_alive=bool(router.cmd('cat /var/run/frr/bgpd.pid 2>/dev/null').strip()),
                longest_gap_between_answers_s=round(max((b[0] - a[0] for a, b in zip(samples, samples[1:]) if b[0] >= t0), default=0), 2),
                worst_vtysh_response_s=None if worst is None else round(worst, 2),
                slow_responses=[(round(t - t0, 1), round(d, 2)) for t, d in samples if d > 1],
                before=before, after=after,
                evpn_peers=str({k: v.get('pfxRcd') for k, v in (prefixes.get('peers') or {}).items()})[:300])


def session_reset_test(tgen, leaves, vteps, placement, spine='spine1', after=1.0, settle=300, workdir=None):
    """Move every host one leaf, hard-reset a spine's BGP sessions mid-move, then
    check every host on every leaf and that each leaf has the same routes from both spines."""
    for i in placement:
        placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
    t0 = time.monotonic()
    for leaf in leaves:
        _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'reset-' + leaf)
    time.sleep(max(0, after - (time.monotonic() - t0)))
    reset_at = time.monotonic() - t0
    if spine:
        tgen.gears[spine].cmd('vtysh -c "clear bgp *"')
    converged, wrong, stale = None, {}, {}
    while time.monotonic() - t0 < settle:
        wrong, stale = _identity(tgen, leaves, vteps, placement)
        if not wrong and not stale:
            converged = time.monotonic() - t0
            break
        time.sleep(2)
    per_spine = {}
    for leaf in leaves:
        out = tgen.gears[leaf].vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}
        per_spine[leaf] = {k: v.get('pfxRcd') for k, v in (out.get('peers') or {}).items()}
    sample = sorted({i for bad in wrong.values() for i, _ in bad})[:2] or sorted({i for bad in stale.values() for i, _ in bad})[:1]
    detail = []
    for i in sample:
        mac = host(i)[0]
        detail.append(dict(host=i, mac=mac, expected=placement[i], views={leaf: dict(
            fdb=tgen.gears[leaf].cmd('bridge fdb show | grep -i {}'.format(mac)).splitlines(),
            zebra=tgen.gears[leaf].cmd('vtysh -c "show evpn mac vni 1000 mac {}"'.format(mac)).strip()[:200]) for leaf in leaves}))
    return dict(moves=len(placement), reset_spine=spine, reset_at_s=round(reset_at, 2),
                converged_s=None if converged is None else round(converged, 2),
                wrong={leaf: len(b) for leaf, b in wrong.items()}, stale={leaf: len(b) for leaf, b in stale.items()},
                wrong_hosts={leaf: [(i, seen, placement[i]) for i, seen in b[:12]] for leaf, b in wrong.items()},
                prefixes_per_spine=per_spine, detail=detail)


def bgpd_restart_test(tgen, leaves, vteps, placement, victim='leaf2', after=2.0, down=5.0, settle=300, workdir=None, daemon='bgpd', relearn=None):
    """Kill a leaf's bgpd while every host moves one leaf, restart it, and check
    every host on every leaf plus each leaf's route counts per spine."""
    for i in placement:
        placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
    node = tgen.gears[victim]
    t0 = time.monotonic()
    for leaf in leaves:
        _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'restart-' + leaf)
    time.sleep(max(0, after - (time.monotonic() - t0)))
    killed_at = time.monotonic() - t0
    node.killDaemons([daemon])
    time.sleep(down)
    node.startDaemons([daemon])
    restarted_at = time.monotonic() - t0
    if daemon == 'zebra' and os.environ.get('CAPSTONE_INJECT_DEBUG'):
        # Runtime debug flags do not survive the restart.
        node.cmd('vtysh -d zebra -c "debug zebra kernel" -c "debug zebra vxlan"')
    if relearn is not None:  # a host that keeps sending frames is learned again on its port
        time.sleep(relearn)
        _learn(node, [host(i) for i, at in placement.items() if at == victim], workdir, 'restart-relearn-' + victim)
    converged, wrong, stale = None, {}, {}
    while time.monotonic() - t0 < settle:
        wrong, stale = _identity(tgen, leaves, vteps, placement)
        if not wrong and not stale:
            converged = time.monotonic() - t0
            break
        time.sleep(3)
    per_spine = {}
    for leaf in leaves:
        out = tgen.gears[leaf].vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}
        per_spine[leaf] = {k: (v.get('state'), v.get('pfxRcd')) for k, v in (out.get('peers') or {}).items()}
    sample = sorted({i for bad in wrong.values() for i, _ in bad})[:2]
    detail = [dict(host=i, mac=host(i)[0], expected=placement[i], views={leaf: dict(
        fdb=tgen.gears[leaf].cmd('bridge fdb show | grep -i {}'.format(host(i)[0])).splitlines(),
        zebra=tgen.gears[leaf].cmd('vtysh -c "show evpn mac vni 1000 mac {}"'.format(host(i)[0])).strip()[:300])
        for leaf in leaves}) for i in sample]
    alive = {d: bool(node.cmd('pid=$(cat /var/run/frr/{}.pid 2>/dev/null); [ -n "$pid" ] && [ -d /proc/$pid ] && echo up'.format(d)).strip())
             for d in ('zebra', 'bgpd')}
    return dict(daemon=daemon, relearn_s=relearn, daemons_alive_after=alive, moves=len(placement), victim=victim, killed_at_s=round(killed_at, 2), restarted_at_s=round(restarted_at, 2),
                converged_s=None if converged is None else round(converged, 2),
                wrong={leaf: len(b) for leaf, b in wrong.items()}, stale={leaf: len(b) for leaf, b in stale.items()},
                wrong_hosts={leaf: [(i, seen, placement[i]) for i, seen in b[:10]] for leaf, b in wrong.items()},
                peers_after=per_spine, detail=detail)


FAULTS = {
    # name: (routers, command at the fault, command to undo it or None, seconds between)
    'uplinks': (['leaf2'], 'ip link set eth-spine1 down; ip link set eth-spine2 down',
                'ip link set eth-spine1 up; ip link set eth-spine2 up', 10.0),
    'clear-leaf': (['leaf2'], 'vtysh -c "clear bgp *"', None, 0.0),
    'clear-spines': (['spine1', 'spine2'], 'vtysh -c "clear bgp *"', None, 0.0),
    'vxlan-flap': (['leaf2'], 'ip link set {} down'.format(VXLAN), 'ip link set {} up'.format(VXLAN), 5.0),
    'bridge-flap': (['leaf2'], 'ip link set br1000 down', 'ip link set br1000 up', 5.0),
}


def fault_test(tgen, leaves, vteps, placement, fault, after=1.5, settle=180, workdir=None, relearn=None):
    """Move every host one leaf, inject a fault mid-move, undo it, then check where every leaf
    thinks every host is. `relearn` re-adds the victim leaf's hosts that many seconds after the
    fault is undone, as a host that keeps sending frames would be learned again."""
    routers, inject, undo, down = FAULTS[fault]
    for i in placement:
        placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
    drops0 = {name: _bgp_counters(tgen.gears[name])[1] for name in tgen.routers()}
    t0 = time.monotonic()
    for leaf in leaves:
        _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'fault-' + leaf)
    time.sleep(max(0, after - (time.monotonic() - t0)))
    fault_at = time.monotonic() - t0
    for name in routers:
        tgen.gears[name].cmd(inject)
    if undo:
        time.sleep(down)
        for name in routers:
            tgen.gears[name].cmd(undo)
    undone_at = time.monotonic() - t0
    if relearn is not None:
        time.sleep(relearn)
        for leaf in [r for r in routers if r in leaves]:
            _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'fault-relearn-' + leaf)
    converged, wrong, stale = None, {}, {}
    while time.monotonic() - t0 < settle:
        wrong, stale = _identity(tgen, leaves, vteps, placement)
        if not wrong:
            converged = time.monotonic() - t0
            break
        time.sleep(3)
    sample = sorted({i for bad in wrong.values() for i, _ in bad})[:1]
    sample += sorted({i for i, _ in wrong.get(leaves[0], [])} - {i for i, _ in wrong.get(routers[0], [])})[:1]
    detail = [dict(host=i, mac=host(i)[0], expected=placement[i], views={leaf: dict(
        fdb=tgen.gears[leaf].cmd('bridge fdb show | grep -i {}'.format(host(i)[0])).splitlines(),
        zebra=tgen.gears[leaf].cmd('vtysh -c "show evpn mac vni 1000 mac {}"'.format(host(i)[0])).strip()[:300],
        bgp_vni=tgen.gears[leaf].cmd('vtysh -c "show bgp l2vpn evpn route vni 1000 mac {}"'.format(host(i)[0])).strip()[:900],
        bgp_global=tgen.gears[leaf].cmd('vtysh -c "show bgp l2vpn evpn route type macip" | grep -i -A3 "{}"'.format(host(i)[0])).strip()[:900])
        for leaf in list(leaves) + ['spine1']}) for i in dict.fromkeys(sample)]
    # A real host keeps sending frames. Learn the still-wrong hosts again where they are and
    # see whether the fabric then recovers.
    wrong_after_speaks, spoke_fixed_s = None, None
    if wrong:
        bad_ids = {i for bad in wrong.values() for i, _ in bad}
        for leaf in leaves:
            batch = [host(i) for i in bad_ids if placement[i] == leaf]
            if batch:
                tgen.gears[leaf].cmd('bridge fdb del {} dev inj0 master 2>/dev/null'.format(batch[0][0]))
                _learn(tgen.gears[leaf], batch, workdir, 'fault-speak-' + leaf)
        t1 = time.monotonic()
        while time.monotonic() - t1 < 40:
            again, _ = _identity(tgen, leaves, vteps, placement)
            wrong_after_speaks = {leaf: len(b) for leaf, b in again.items()}
            if not again:
                spoke_fixed_s = round(time.monotonic() - t1, 2)
                break
            time.sleep(3)
    peers = {}
    for name in tgen.routers():
        out = tgen.gears[name].vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}
        peers[name] = {k: v.get('state') for k, v in (out.get('peers') or {}).items()}
    return dict(fault=fault, on=routers, moves=len(placement), fault_at_s=round(fault_at, 2), undone_at_s=round(undone_at, 2),
                relearn_s=relearn, all_hosts_correct_s=None if converged is None else round(converged, 2),
                wrong={leaf: len(b) for leaf, b in wrong.items()}, stale_vxlan={leaf: len(b) for leaf, b in stale.items()},
                wrong_from_to=str(collections_counter((placement[i], seen) for b in wrong.values() for i, seen in b))[:400],
                session_drops={name: _bgp_counters(tgen.gears[name])[1] - drops0[name] for name in tgen.routers()},
                not_established={n: p for n, p in peers.items() if any(v != 'Established' for v in p.values())},
                wrong_after_host_speaks=wrong_after_speaks, fixed_after_host_speaks_s=spoke_fixed_s,
                detail=detail)


def next_in_plane(placement, planes):
    """Move every host to the next leaf of its own plane (planes: plane -> robot leaves in ring order)."""
    for i, at in placement.items():
        ring = planes[_PLANE.get(at, 0)]
        placement[i] = ring[(ring.index(at) + 1) % len(ring)]


def plane_down_test(tgen, planes, vteps, placement, victim, victim_spines, after=0.5, down=20.0, settle=300, workdir=None):
    """Multi-plane only: move every host one leaf within its plane, stop bgpd on every spine of plane
    `victim` mid-move, start it again `down` seconds later, and follow each plane's correctness.

    The other planes should converge as if nothing happened; the victim plane's leaves lose every
    remote host until its spines return, then recover. planes: plane -> robot leaves in ring order."""
    leaves = [leaf for ring in planes.values() for leaf in ring]
    next_in_plane(placement, planes)
    routers = sorted(tgen.routers())
    cpu0 = {name: _cpu_seconds(tgen.gears[name], 'bgpd') for name in routers}
    drops0 = {name: _bgp_counters(tgen.gears[name])[1] for name in routers}
    t0 = time.monotonic()
    for leaf in leaves:
        _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'planedown-' + leaf)
    timeline, fault_at, undone_at = [], None, None
    watched = planes[victim][0]  # where bgpd spends the outage on one victim leaf (`show event cpu`)
    ev_down = ev_up = None
    while True:
        now = time.monotonic() - t0
        if fault_at is None and now >= after:
            ev_down = _event_cpu(tgen.gears[watched], 'bgpd')
            for spine in victim_spines:
                tgen.gears[spine].killDaemons(['bgpd'])
            fault_at = time.monotonic() - t0
        elif fault_at is not None and undone_at is None and now >= fault_at + down:
            ev_up = _event_cpu(tgen.gears[watched], 'bgpd')
            for spine in victim_spines:
                tgen.gears[spine].startDaemons(['bgpd'])
            undone_at = time.monotonic() - t0
        sample = {p: _correct(tgen, ring, vteps, placement, len(placement)) for p, ring in planes.items()}
        # bgpd CPU so far on each plane's first leaf: when the work happens, not just how much.
        cpu = {ring[0]: round((_cpu_seconds(tgen.gears[ring[0]], 'bgpd') or 0) - (cpu0[ring[0]] or 0), 2) for ring in planes.values()}
        timeline.append(dict(t=round(time.monotonic() - t0, 2), cpu=cpu, **{str(p): list(gt) for p, gt in sample.items()}))
        if undone_at is not None and all(good >= total for good, total in sample.values()):
            break
        if now > settle:
            break
        time.sleep(.5)

    def first_correct(p, since=0.0):
        return next((row['t'] for row in timeline if row['t'] >= since and row[str(p)][0] >= row[str(p)][1]), None)

    per_plane = {}
    for p, ring in planes.items():
        rows = [row[str(p)] for row in timeline if fault_at <= row['t'] <= (undone_at or 1e9)]
        per_plane[str(p)] = dict(
            leaves=ring, victim=p == victim,
            correct_s=first_correct(p),  # for a healthy plane: its move's convergence time
            recovered_s=first_correct(p, undone_at) if p == victim and undone_at is not None else None,
            lowest_correct_while_down=min((g / t for g, t in rows if t), default=None),
            correct_at_end=timeline[-1][str(p)][0] >= timeline[-1][str(p)][1],
            leaf_bgpd_cpu_s={leaf: round((_cpu_seconds(tgen.gears[leaf], 'bgpd') or 0) - (cpu0[leaf] or 0), 2) for leaf in ring})
    return dict(victim_plane=victim, victim_spines=list(victim_spines), moves=len(placement),
                fault_at_s=round(fault_at, 2) if fault_at is not None else None,
                undone_at_s=round(undone_at, 2) if undone_at is not None else None,
                planes=per_plane, all_correct=all(v['correct_at_end'] for v in per_plane.values()),
                victim_leaf_bgpd_while_down=dict(leaf=watched, top=_event_cpu_delta(ev_down, ev_up))
                if ev_down is not None and ev_up is not None else None,
                # Routers whose sessions dropped (the victim spines restarted, so their counters start again at 0).
                session_drops={name: d for name, d in ((name, _bgp_counters(tgen.gears[name])[1] - drops0[name])
                                                       for name in routers if name not in victim_spines) if d},
                timeline=timeline)


def collections_counter(items):
    import collections
    return dict(collections.Counter(items))


def _where(tgen, leaves, vteps, ids):
    """Per host: where each leaf's bridge forwards it ('local', a leaf name, or None)."""
    leaf_of = {ip: leaf for leaf, ip in vteps.items()}
    macs = {host(i)[0]: i for i in ids}
    view = {i: {} for i in ids}
    for leaf in leaves:
        master, selfdst = _fdb(tgen.gears[leaf], macs)
        for mac, i in macs.items():
            view[i][leaf] = leaf if master.get(mac) == 'local' else leaf_of.get(selfdst.get(mac)) if master.get(mac) == 'vxlan' else None
    return view


def _zebra_seq(node, mac):
    out = node.cmd('vtysh -c "show evpn mac vni 1000 mac {}"'.format(mac))
    for line in out.splitlines():
        if 'Local Seq' in line:
            return line.strip()
    return out.strip()[:60]


def pingpong_test(tgen, leaves, vteps, placement, ids, interval, rounds=12, settle=60, workdir=None):
    """The same hosts bounce between two leaves every `interval` seconds; then: does every leaf
    agree on where they ended up?"""
    a, b = leaves[0], leaves[1]
    target = None
    t0 = time.monotonic()
    for r in range(rounds):
        target = b if r % 2 == 0 else a
        _learn(tgen.gears[target], [host(i) for i in ids], workdir, 'pingpong-' + target)
        time.sleep(max(0.0, (r + 1) * interval - (time.monotonic() - t0)))
    took = time.monotonic() - t0
    for i in ids:
        placement[i] = target
    wrong, agreed_at, view = None, None, {}
    while time.monotonic() - t0 < took + settle:
        view = _where(tgen, leaves, vteps, ids)
        wrong = {i: v for i, v in view.items() if any(seen != target for seen in v.values())}
        if not wrong:
            agreed_at = time.monotonic() - t0 - took
            break
        time.sleep(2)
    sample = sorted(wrong)[:1] if wrong else list(ids)[:1]
    sample_seq = {leaf: _zebra_seq(tgen.gears[leaf], host(sample[0])[0]) for leaf in leaves}
    speak_fixed_s = None
    if wrong:
        # A real host keeps sending frames: learn the wrong hosts again on the leaf they are on.
        _learn(tgen.gears[target], [host(i) for i in wrong], workdir, 'pingpong-speak-' + target)
        t1 = time.monotonic()
        while time.monotonic() - t1 < 30:
            view = _where(tgen, leaves, vteps, ids)
            if not any(seen != target for v in view.values() for seen in v.values()):
                speak_fixed_s = round(time.monotonic() - t1, 2)
                break
            time.sleep(1)
    return dict(hosts=len(ids), between=[a, b], interval_s=interval, rounds=rounds, actual_seconds=round(took, 2),
                fixed_after_host_speaks_s=speak_fixed_s, sample_before_speaks=sample_seq,
                ended_on=target, all_leaves_agree_after_s=None if agreed_at is None else round(agreed_at, 2),
                wrong_hosts=len(wrong or {}),
                wrong_views=collections_counter(str(sorted(v.items())) for v in (wrong or {}).values()),
                dad_flagged={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves},
                sample={leaf: _zebra_seq(tgen.gears[leaf], host(sample[0])[0]) for leaf in leaves})


def race_test(tgen, leaves, vteps, placement, ids, gap, settle=60, workdir=None):
    """Hosts never seen before appear on two leaves `gap` seconds apart. Which leaf wins, and do
    all leaves agree?"""
    a, b = leaves[2], leaves[3]
    t0 = time.monotonic()
    _learn(tgen.gears[a], [host(i) for i in ids], workdir, 'race-' + a)
    time.sleep(max(0.0, gap - (time.monotonic() - t0)))
    actual = time.monotonic() - t0
    _learn(tgen.gears[b], [host(i) for i in ids], workdir, 'race-' + b)
    time.sleep(settle)
    view = _where(tgen, leaves, vteps, ids)
    for i in ids:
        placement[i] = b
    shapes = collections_counter(str(sorted(v.items())) for v in view.values())
    both_local = sum(1 for v in view.values() if v[a] == a and v[b] == b)
    disagree = sum(1 for v in view.values() if len({seen for leaf, seen in v.items() if leaf not in (a, b)}) > 1)
    winner = collections_counter(str(v[leaves[0]]) for v in view.values())
    sample = list(ids)[0]
    return dict(hosts=len(ids), first=a, second=b, gap_s=round(actual, 3), settle_s=settle,
                both_claim_local=both_local, other_leaves_disagree=disagree, winner_seen_from_leaf1=winner, views=shapes,
                dad_flagged={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves},
                sample={leaf: _zebra_seq(tgen.gears[leaf], host(sample)[0]) for leaf in leaves})


def duplicate_host_test(tgen, leaves, vteps, placement, count=50, settle=120, workdir=None):
    """Learn the same hosts on a second leaf at the same time (a cloned or looped
    host) and record what FRR decides: duplicate detection, and which leaf wins."""
    ids = list(range(count))
    second = {i: leaves[(leaves.index(placement[i]) + 2) % len(leaves)] for i in ids}
    for leaf in leaves:
        batch = [host(i) for i in ids if second[i] == leaf]
        if batch:
            _learn(tgen.gears[leaf], batch, workdir, 'dup-' + leaf)
    time.sleep(settle)
    winners = {}
    leaf_of = {ip: leaf for leaf, ip in vteps.items()}
    observer = next(l for l in leaves if l not in (placement[0], second[0]))
    for i in ids:
        master, selfdst = _fdb(tgen.gears[observer], {host(i)[0]: i})
        m = host(i)[0]
        winners[i] = leaf_of.get(selfdst.get(m)) if master.get(m) == 'vxlan' else observer
    tally = {}
    for i, w in winners.items():
        key = 'original' if w == placement[i] else 'duplicate' if w == second[i] else str(w)
        tally[key] = tally.get(key, 0) + 1
    sample = host(ids[0])[0]
    return dict(hosts=count, observer=observer, winner=tally,
                dad_macs={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves},
                duplicate_list={leaf: tgen.gears[leaf].cmd('vtysh -c "show evpn mac vni 1000 duplicate"').strip()[:400] for leaf in leaves},
                sample={leaf: tgen.gears[leaf].cmd('vtysh -c "show evpn mac vni 1000 mac {}"'.format(sample)).strip()[:300] for leaf in leaves})


def link_flap_test(tgen, leaves, vteps, placement, leaf='leaf2', spine='spine1', after=1.0, down=10.0, settle=300, workdir=None):
    """Move every host one leaf, take one leaf-spine link down mid-move, bring it
    back, then check every host on every leaf and the routes from each spine."""
    for i in placement:
        placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
    node = tgen.gears[leaf]
    t0 = time.monotonic()
    for l in leaves:
        _learn(tgen.gears[l], [host(i) for i, at in placement.items() if at == l], workdir, 'flaplink-' + l)
    time.sleep(max(0, after - (time.monotonic() - t0)))
    down_at = time.monotonic() - t0
    node.cmd_raises('ip link set eth-{} down'.format(spine))
    time.sleep(down)
    node.cmd_raises('ip link set eth-{} up'.format(spine))
    up_at = time.monotonic() - t0
    converged, wrong, stale = None, {}, {}
    while time.monotonic() - t0 < settle:
        wrong, stale = _identity(tgen, leaves, vteps, placement)
        peers = (tgen.gears[leaf].vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}).get('peers') or {}
        if not wrong and all(p.get('state') == 'Established' for p in peers.values()) and len(peers) >= 2:
            converged = time.monotonic() - t0
            break
        time.sleep(3)
    per_spine = {}
    for l in leaves:
        out = tgen.gears[l].vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}
        per_spine[l] = {k: (v.get('state'), v.get('pfxRcd')) for k, v in (out.get('peers') or {}).items()}
    return dict(moves=len(placement), leaf=leaf, spine=spine, down_at_s=round(down_at, 2), up_at_s=round(up_at, 2),
                converged_s=None if converged is None else round(converged, 2),
                wrong={l: len(b) for l, b in wrong.items()}, stale={l: len(b) for l, b in stale.items()},
                wrong_hosts={l: [(i, seen, placement[i]) for i, seen in b[:10]] for l, b in wrong.items()},
                peers_after=per_spine)


def burst_test(tgen, leaves, base, sizes=(250, 500, 1000, 2000, 4000), repeats=10, settle=30, workdir=None):
    """Finding 6: does zebra learn every host of a burst of new local hosts?

    Each round adds `size` new hosts on every leaf, one kernel batch per leaf,
    then compares the kernel bridge with zebra's local MACs. Hosts are removed
    slowly afterwards so the removal cannot itself overflow zebra's socket.
    """
    rounds = []
    def zebra_local(node, macs):
        return {line.split()[0] for line in _big(node, 'vtysh -c "show evpn mac vni 1000"').splitlines()
                if line[:len(MAC_PREFIX)] == MAC_PREFIX and ' local ' in line and PORT in line} & macs
    def kernel_local(node, macs):
        return {m for m, where in _fdb(node, macs)[0].items() if where == 'local'}
    for size in sizes:
        for rep in range(repeats):
            ids = {leaf: [base + j * len(leaves) + k for j in range(size)] for k, leaf in enumerate(leaves)}
            macs = {leaf: {host(i)[0] for i in ids[leaf]} for leaf in leaves}
            t0 = time.monotonic()
            for leaf in leaves:
                _learn(tgen.gears[leaf], [host(i) for i in ids[leaf]], workdir, 'burst-{}'.format(leaf))
            applied = time.monotonic() - t0
            learned, last = {}, None
            while time.monotonic() - t0 < settle:
                learned = {leaf: len(zebra_local(tgen.gears[leaf], macs[leaf])) for leaf in leaves}
                if all(learned[leaf] == size for leaf in leaves) or learned == last:
                    break
                last = learned
                time.sleep(2)
            kernel = {leaf: len(kernel_local(tgen.gears[leaf], macs[leaf])) for leaf in leaves}
            for leaf in leaves:
                node, todo = tgen.gears[leaf], [host(i) for i in ids[leaf]]
                for start in range(0, len(todo), 100):
                    chunk = todo[start:start + 100]
                    batch = workdir / 'burst-del-{}'.format(leaf)
                    batch.write_text(''.join('fdb del {} dev {} master\n'.format(mac, PORT) for mac, _ in chunk))
                    node.cmd('bridge -force -batch {} 2>/dev/null'.format(batch))
                    batch.write_text(''.join('neigh del {} dev br1000\n'.format(ip) for _, ip in chunk))
                    node.cmd('ip -force -batch {} 2>/dev/null'.format(batch))
                    time.sleep(.05)
            deadline, stale = time.monotonic() + 30, {}
            while time.monotonic() < deadline:
                stale = {leaf: len(zebra_local(tgen.gears[leaf], macs[leaf])) for leaf in leaves}
                if not any(stale.values()):
                    break
                time.sleep(2)
            rounds.append(dict(size=size, rep=rep, apply_seconds=round(applied, 2), kernel=kernel, zebra=learned,
                               missed={leaf: kernel[leaf] - learned[leaf] for leaf in leaves}, stale_after_delete=stale))
    sockets = tgen.gears[leaves[0]].cmd('ss -f netlink -m -p 2>/dev/null | grep -A1 zebra | head -12')
    return dict(rounds=rounds, zebra_netlink_sockets=sockets)


def dad_config_check(tgen, leaves):
    """Compare the duplicate-address-detection settings in bgpd's config with
    what zebra actually uses, then re-enter the same commands at runtime and
    compare again."""
    out = {}
    for leaf in leaves:
        node = tgen.gears[leaf]
        asn = 65010 + int(leaf[4:])
        running = [l.strip() for l in node.vtysh_cmd('show running-config').splitlines() if 'dup-addr-detection' in l]

        def zebra_view():
            z = node.vtysh_cmd('show evpn json', isjson=True) or {}
            return {k: z.get(k) for k in ('isDuplicateAddrDetection', 'maxMoves', 'detectionTime',
                                          'isDetectionFreeze', 'detectionFreezeTime')}
        before = zebra_view()
        node.vtysh_cmd('configure terminal\nrouter bgp {}\naddress-family l2vpn evpn\n{}'.format(asn, '\n'.join(running)))
        time.sleep(2)
        out[leaf] = dict(bgpd_config=running, zebra_at_start=before, zebra_after_reentering=zebra_view())
    return out


# ---------------------------------------------------------------- bgpd scenarios
# These perturb bgpd itself (policy, sessions, VNI config, restarts) and then audit
# every router's BGP tables (bgp_audit.py), not only the kernel.

BGP_DUMPS = (
    # name, command, leaves only
    ('evpn', 'show bgp l2vpn evpn route type macip json', False),
    ('summary', 'show bgp l2vpn evpn summary json', False),
    ('vni', 'show bgp l2vpn evpn route vni 1000 type macip json', True),
    ('vnimac', 'show bgp vni 1000 type 2 mac json', True),
    ('vrf', 'show bgp vrf VRF500 ipv4 unicast json', True),
    ('zmac', 'show evpn mac vni 1000 json', True),
    ('zarp', 'show evpn arp-cache vni 1000 json', True),
    ('zroute', 'show ip route vrf VRF500 bgp json', True),
)


def bgp_dump(tgen, out_dir, tag, placement):
    """Save every router's BGP (and, on leaves, zebra) tables as JSON for bgp_audit.py.
    Returns the directory and how long bgpd took to answer each command."""
    path = Path(out_dir) / 'bgpdump-{}'.format(tag)
    path.mkdir(parents=True, exist_ok=True)
    (path / 'placement.json').write_text(json.dumps({str(i): leaf for i, leaf in placement.items()}))
    seconds = {}
    for name in tgen.routers():
        node, is_leaf = tgen.gears[name], name.startswith('leaf')
        for key, command, leaf_only in BGP_DUMPS:
            if leaf_only and not is_leaf:
                continue
            t0 = time.monotonic()
            node.cmd('vtysh -c "{}" > {}/{}.{}.json 2>/dev/null'.format(command, path, name, key))
            seconds.setdefault(key, {})[name] = round(time.monotonic() - t0, 2)
    return path, seconds


def _asn(name):
    return 65010 + int(name[4:]) if name.startswith('leaf') else 65000


def _vty(*lines):
    return 'vtysh ' + ' '.join('-c "{}"'.format(line) for line in lines)


def _evpn_af(*lines):
    return _vty('conf t', 'router bgp {asn}', 'address-family l2vpn evpn', *lines)


BGP_FAULTS = {
    # name: (routers, command at the fault, command to undo it or None, seconds between)
    # {asn} and {lo} are filled in per router.
    'soft-leaf': (['leaf2'], _vty('clear bgp l2vpn evpn * soft'), None, 0.0),
    'soft-spines': (['spine1', 'spine2'], _vty('clear bgp l2vpn evpn * soft'), None, 0.0),
    'softout-spines': (['spine1', 'spine2'], _vty('clear bgp l2vpn evpn * soft out'), None, 0.0),
    'softin-spines': (['spine1', 'spine2'], _vty('clear bgp l2vpn evpn * soft in'), None, 0.0),
    'softout-spine1': (['spine1'], _vty('clear bgp l2vpn evpn * soft out'), None, 0.0),
    'soft-all': (['leaf1', 'leaf2', 'leaf3', 'leaf4', 'spine1', 'spine2'], _vty('clear bgp l2vpn evpn * soft'), None, 0.0),
    'rt-readd': (['leaf2'], _evpn_af('vni 1000', 'no route-target import 1000:1000'),
                 _evpn_af('vni 1000', 'route-target import 1000:1000'), 5.0),
    'rt-export-readd': (['leaf2'], _evpn_af('vni 1000', 'no route-target export 1000:1000'),
                        _evpn_af('vni 1000', 'route-target export 1000:1000'), 5.0),
    'vrf-rt-readd': (['leaf2'], _vty('conf t', 'router bgp {asn} vrf VRF500', 'address-family l2vpn evpn', 'no route-target import 500:500'),
                     _vty('conf t', 'router bgp {asn} vrf VRF500', 'address-family l2vpn evpn', 'route-target import 500:500'), 5.0),
    'advvni-readd': (['leaf2'], _evpn_af('no advertise-all-vni'),
                     _evpn_af('advertise-all-vni', 'vni 1000', 'rd {lo}:1000', 'route-target import 1000:1000',
                              'route-target export 1000:1000'), 5.0),
    'vtep-unreach': (['leaf2'], _vty('conf t', 'router bgp {asn}', 'address-family ipv4 unicast', 'no network {lo}/32'),
                     _vty('conf t', 'router bgp {asn}', 'address-family ipv4 unicast', 'network {lo}/32'), 10.0),
    'peer-shut': (['leaf2'], _vty('conf t', 'router bgp {asn}', 'neighbor eth-spine1 shutdown'),
                  _vty('conf t', 'router bgp {asn}', 'no neighbor eth-spine1 shutdown'), 10.0),
    'evpn-deactivate': (['leaf2'], _evpn_af('no neighbor fabric activate'), _evpn_af('neighbor fabric activate'), 5.0),
    'rmap-deny': (['spine1'], _vty('conf t', 'route-map CAPDENY deny 10', 'exit', 'router bgp {asn}', 'address-family l2vpn evpn',
                                   'neighbor fabric route-map CAPDENY out'),
                  _vty('conf t', 'router bgp {asn}', 'address-family l2vpn evpn', 'no neighbor fabric route-map CAPDENY out'), 10.0),
    'spine-kill': (['spine1'], lambda node: node.killDaemons(['bgpd']), lambda node: node.startDaemons(['bgpd']), 20.0),
    'leaf-kill': (['leaf2'], lambda node: node.killDaemons(['bgpd']), lambda node: node.startDaemons(['bgpd']), 20.0),
    # more ways to make bgpd re-send to, or regroup, one neighbor
    'softin-leaf': (['leaf2'], _vty('clear bgp l2vpn evpn * soft in'), None, 0.0),
    'softin-leaves': (['leaf1', 'leaf2', 'leaf3', 'leaf4'], _vty('clear bgp l2vpn evpn * soft in'), None, 0.0),
    'softin-one': (['spine1'], _vty('clear bgp l2vpn evpn eth-leaf1 soft in'), None, 0.0),
    'peer-rmap': (['spine1', 'spine2'], _vty('conf t', 'route-map CAPPERMIT permit 10', 'exit', 'router bgp {asn}', 'address-family l2vpn evpn',
                                             'neighbor eth-leaf1 route-map CAPPERMIT out'),
                  _vty('conf t', 'router bgp {asn}', 'address-family l2vpn evpn', 'no neighbor eth-leaf1 route-map CAPPERMIT out'), 6.0),
    'peer-flap': (['leaf2'], _vty('conf t', 'router bgp {asn}', 'neighbor eth-spine1 shutdown') + '; sleep 3; ' +
                  _vty('conf t', 'router bgp {asn}', 'no neighbor eth-spine1 shutdown') + '; sleep 4; ' +
                  _vty('conf t', 'router bgp {asn}', 'neighbor eth-spine2 shutdown'),
                  _vty('conf t', 'router bgp {asn}', 'no neighbor eth-spine2 shutdown'), 3.0),
    'bgp-shutdown': (['leaf2'], _vty('conf t', 'router bgp {asn}', 'bgp shutdown'), _vty('conf t', 'router bgp {asn}', 'no bgp shutdown'), 10.0),
    'rd-change': (['leaf2'], _evpn_af('vni 1000', 'no rd {lo}:1000', 'rd {lo}:1001'), _evpn_af('vni 1000', 'no rd {lo}:1001', 'rd {lo}:1000'), 5.0),
    'l3vni-readd': (['leaf2'], _vty('conf t', 'vrf VRF500', 'no vni 500'), _vty('conf t', 'vrf VRF500', 'vni 500'), 5.0),
    'adv-ipv4-readd': (['leaf2'], _vty('conf t', 'router bgp {asn} vrf VRF500', 'address-family l2vpn evpn', 'no advertise ipv4 unicast'),
                       _vty('conf t', 'router bgp {asn} vrf VRF500', 'address-family l2vpn evpn', 'advertise ipv4 unicast'), 5.0),
    'maxpaths': (['leaf1', 'leaf2', 'leaf3', 'leaf4'], _vty('conf t', 'router bgp {asn} vrf VRF500', 'address-family ipv4 unicast', 'maximum-paths 1'),
                 _vty('conf t', 'router bgp {asn} vrf VRF500', 'address-family ipv4 unicast', 'no maximum-paths 1'), 8.0),
    'maxprefix': (['leaf2'], _evpn_af('neighbor fabric maximum-prefix 3000 restart 1'),
                  _evpn_af('no neighbor fabric maximum-prefix 3000 restart 1') + '; ' + _vty('clear bgp *'), 8.0),
    'reload': (['leaf2'], '/usr/lib/frr/frr-reload.py --reload /etc/frr/frr.conf 2>&1 | tail -5', None, 0.0),
    'softreconf-on': (['spine1', 'spine2'], _evpn_af('neighbor fabric soft-reconfiguration inbound'), None, 0.0),
    # zebra-side faults, audited from bgpd's side (findings 7 and 8)
    'zebra-kill': (['leaf2'], lambda node: node.killDaemons(['zebra']), lambda node: node.startDaemons(['zebra']), 7.0),
    'vxlan-flap': (['leaf2'], 'ip link set {} down'.format(VXLAN), 'ip link set {} up'.format(VXLAN), 5.0),
    'none': ([], None, None, 0.0),
}


def _apply(tgen, name, action, vteps):
    node = tgen.gears[name]
    if callable(action):
        return str(action(node))
    return node.cmd(action.format(asn=_asn(name), lo=vteps.get(name, '')))


def _audit(tgen, out_dir, tag, placement, vteps):
    from bgp_audit import audit
    path, seconds = bgp_dump(tgen, out_dir, tag, placement)
    result = audit(str(path), vteps)
    result['show_seconds_max'] = {key: max(v.values()) for key, v in seconds.items()}
    (path / 'audit.json').write_text(json.dumps(result, indent=1))
    return result


def enable_graceful_restart(tgen, vteps, wait=90):
    """Turn BGP graceful restart on everywhere and reset the sessions so it is negotiated."""
    for name in tgen.routers():
        tgen.gears[name].cmd(_vty('conf t', 'router bgp {}'.format(_asn(name)), 'bgp graceful-restart',
                                  'bgp graceful-restart restart-time 60', 'bgp graceful-restart stalepath-time 120'))
    for name in tgen.routers():
        tgen.gears[name].cmd(_vty('clear bgp *'))
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait:
        time.sleep(3)
        states = []
        for name in tgen.routers():
            out = tgen.gears[name].vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}
            states += [p.get('state') for p in (out.get('peers') or {}).values()]
        if states and all(s == 'Established' for s in states):
            break
    return tgen.gears['leaf2'].cmd('vtysh -c "show bgp neighbors eth-spine1 graceful-restart" 2>&1')[:1500]


def bgp_fault_test(tgen, leaves, vteps, placement, fault, after=1.5, settle=180, workdir=None, out_dir=None, tag=None):
    """Move every host one leaf, disturb bgpd mid-move, undo it, wait until the kernel view is
    right (or `settle` passes), then audit every router's BGP tables. A second audit 45 s later
    tells a lasting inconsistency from late convergence."""
    routers, inject, undo, down = BGP_FAULTS[fault]
    tag = tag or fault
    for i in placement:
        placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
    counters0 = {name: _bgp_counters(tgen.gears[name]) for name in tgen.routers()}
    cpu0 = {name: _cpu_seconds(tgen.gears[name], 'bgpd') for name in tgen.routers()}
    t0 = time.monotonic()
    for leaf in leaves:
        _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'bgpfault-' + leaf)
    time.sleep(max(0, after - (time.monotonic() - t0)))
    fault_at = time.monotonic() - t0
    log = [_apply(tgen, name, inject, vteps) for name in routers] if inject else []
    if undo:
        time.sleep(down)
        log += [_apply(tgen, name, undo, vteps) for name in routers]
    undone_at = time.monotonic() - t0
    converged, wrong = None, {}
    while time.monotonic() - t0 < settle:
        wrong, _ = _identity(tgen, leaves, vteps, placement)
        if not wrong:
            converged = time.monotonic() - t0
            break
        time.sleep(3)
    time.sleep(10)
    first = _audit(tgen, out_dir or workdir, tag + '-a', placement, vteps)
    second = None
    if first['problems'] or wrong:
        time.sleep(45)
        wrong, _ = _identity(tgen, leaves, vteps, placement)
        second = _audit(tgen, out_dir or workdir, tag + '-b', placement, vteps)
    # A leaf holding a route its spines no longer have: record what each spine says about it.
    spine_view = []
    for row in ((second or first)['examples'].get('stale_route_from_old_leaf') or [])[:2]:
        for spine in sorted(n for n in tgen.routers() if n.startswith('spine')):
            node = tgen.gears[spine]
            spine_view.append(dict(
                spine=spine, leaf=row['router'], mac=row['mac'], rd=row['rd'], kind=row['kind'],
                spine_table=node.cmd('vtysh -c "show bgp l2vpn evpn route rd {} mac {}"'.format(row['rd'], row['mac'])).strip()[:1500],
                advertised_to_leaf=node.cmd('vtysh -c "show bgp l2vpn evpn neighbors eth-{} advertised-routes" | grep -c "{}"'.format(
                    row['router'], row['mac'])).strip(),
                advertised_to_others={leaf: node.cmd('vtysh -c "show bgp l2vpn evpn neighbors eth-{} advertised-routes" | grep -c "{}"'.format(
                    leaf, row['mac'])).strip() for leaf in leaves if leaf != row['router']},
                update_groups=node.cmd('vtysh -c "show bgp l2vpn evpn update-groups"').strip()[:2500]))
    counters1 = {name: _bgp_counters(tgen.gears[name]) for name in tgen.routers()}
    cpu1 = {name: _cpu_seconds(tgen.gears[name], 'bgpd') for name in tgen.routers()}
    alive = {name: bool(tgen.gears[name].cmd('pid=$(cat /var/run/frr/bgpd.pid 2>/dev/null); [ -n "$pid" ] && [ -d /proc/$pid ] && echo up').strip())
             for name in tgen.routers()}
    return dict(fault=fault, on=routers, moves=len(placement), fault_at_s=round(fault_at, 2), undone_at_s=round(undone_at, 2),
                kernel_correct_s=None if converged is None else round(converged, 2),
                kernel_wrong={leaf: len(b) for leaf, b in wrong.items()},
                audit_problems=first['counts'], audit_problems_45s_later=None if second is None else second['counts'],
                examples=(second or first)['examples'], show_seconds_max=first['show_seconds_max'],
                updates_received={n: counters1[n][0] - counters0[n][0] for n in counters0},
                session_drops={n: counters1[n][1] - counters0[n][1] for n in counters0},
                bgpd_cpu_s={n: round(cpu1[n] - cpu0[n], 2) if cpu1[n] is not None and cpu0[n] is not None else None for n in cpu0},
                bgpd_alive=alive, spine_view=spine_view, vtysh_output=[o.strip()[:200] for o in log if o and o.strip()])


def _unlearn(node, hosts, workdir, tag):
    batch = workdir / (tag + '.del')
    for start in range(0, len(hosts), 200):  # small batches: a large one overflows zebra's default socket (finding 6)
        chunk = hosts[start:start + 200]
        batch.write_text(''.join('fdb del {} dev {} master\n'.format(mac, PORT) for mac, _ in chunk))
        node.cmd('bridge -force -batch {} 2>/dev/null'.format(batch))
        batch.write_text(''.join('neigh del {} dev br1000\n'.format(ip) for _, ip in chunk))
        node.cmd('ip -force -batch {} 2>/dev/null'.format(batch))
        time.sleep(.03)


def _bgp_memory(node):
    """bgpd's own allocation counts per memory type: {type: (count, bytes)}."""
    out = {}
    for line in node.cmd('vtysh -d bgpd -c "show memory" 2>/dev/null').splitlines():
        if ':' not in line or line.startswith('---') or 'Total heap' in line:
            continue
        name, _, rest = line.partition(':')
        f = rest.split()
        if len(f) >= 3 and f[0].isdigit():
            total = f[2] if f[2].isdigit() else f[1] if f[1].isdigit() else '0'
            out[name.strip()] = (int(f[0]), int(total))
    return out


def bgp_leak_test(tgen, leaves, vteps, placement, cycles=6, settle=120, workdir=None, out_dir=None):
    """Remove every host, wait until no router holds a MAC/IP route, record bgpd's memory by
    type, add the hosts back on the next leaf, and repeat. With no hosts, every cycle should
    end with the same allocation counts; a count that keeps rising is a leak."""
    routers = list(tgen.routers())
    snapshots, rounds = [], []

    def macip_routes(name):
        text = tgen.gears[name].cmd('vtysh -c "show bgp l2vpn evpn route type macip" 2>/dev/null | grep -c "^ *[*>=i ]*\\[2\\]:.*{}"'.format(MAC_PREFIX))
        return int(text.strip() or 0) if text.strip().isdigit() else -1

    for cycle in range(cycles):
        t0 = time.monotonic()
        for leaf in leaves:
            _unlearn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'leak-' + leaf)
        left = {}
        while time.monotonic() - t0 < settle:
            left = {name: macip_routes(name) for name in routers}
            if not any(left.values()):
                break
            time.sleep(3)
        emptied = time.monotonic() - t0
        time.sleep(15)
        snapshots.append({name: _bgp_memory(tgen.gears[name]) for name in routers})
        rss = {name: _rss_kb(tgen.gears[name], 'bgpd') for name in routers}
        for i in placement:
            placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
        t1 = time.monotonic()
        for leaf in leaves:
            _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'leak-add-' + leaf)
        wrong = {}
        while time.monotonic() - t1 < settle:
            wrong, _ = _identity(tgen, leaves, vteps, placement)
            if not wrong:
                break
            time.sleep(3)
        rounds.append(dict(cycle=cycle, emptied_s=round(emptied, 1), routes_left=left, bgpd_rss_kb_empty=rss,
                           relearn_s=round(time.monotonic() - t1, 1), kernel_wrong={leaf: len(b) for leaf, b in wrong.items()}))
        time.sleep(10)
    growth = {}
    if len(snapshots) >= 3:
        for name in routers:
            for mtype in snapshots[-1][name]:
                series = [s[name].get(mtype, (0, 0))[0] for s in snapshots]
                # Ignore the first cycle (tables and hashes reach their high-water size once).
                if series[-1] > series[1] and all(b >= a for a, b in zip(series[1:], series[2:])):
                    growth.setdefault(name, {})[mtype] = series
    if out_dir:
        (Path(out_dir) / 'bgp_memory_snapshots.json').write_text(json.dumps(snapshots))
    final = _audit(tgen, out_dir or workdir, 'leak-end', placement, vteps)
    return dict(cycles=rounds, counts_still_rising=growth, audit_problems=final['counts'], examples=final['examples'])


def vrf_split_test(tgen, leaves, vteps, placement, watch='leaf1', settle=120, workdir=None, out_dir=None, table=500):
    """How long does the tenant-VRF host route of a moving host point at both the old and the
    new leaf, or at nothing? Records every kernel route change on one leaf (`ip monitor`)
    while every host moves one leaf, then replays the changes per host."""
    import re
    node = tgen.gears[watch]
    log = Path(out_dir or workdir) / 'vrf-routes-{}.log'.format(watch)
    node.cmd('nohup ip -ts -o monitor route > {} 2>/dev/null & echo $! > {}.pid'.format(log, log))
    time.sleep(1)
    old = dict(placement)
    for i in placement:
        placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
    started = time.time()
    t0 = time.monotonic()
    for leaf in leaves:
        _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'split-' + leaf)
    converged = None
    while time.monotonic() - t0 < settle:
        wrong, _ = _identity(tgen, leaves, vteps, placement)
        if not wrong:
            converged = time.monotonic() - t0
            break
        time.sleep(3)
    time.sleep(15)
    node.cmd('kill $(cat {}.pid)'.format(log))
    by_ip = {host(i)[1]: i for i in placement}
    events = {}
    stamp = re.compile(r'^\[(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+)\.(\d+)\]\s+(Deleted\s+)?(\S+)')
    import calendar
    for line in log.read_text(errors='replace').splitlines():
        m = stamp.match(line)
        if not m or 'table {}'.format(table) not in line and 'vrf' not in line:
            continue
        i = by_ip.get(m.group(9).split('/')[0])
        if i is None:
            continue
        t = calendar.timegm(tuple(int(x) for x in m.groups()[:6])) + int(m.group(7)) / 1e6
        hops = set() if m.group(8) else set(re.findall(r'via (\d+\.\d+\.\d+\.\d+)', line))
        events.setdefault(i, []).append((t, hops))
    # ip -ts prints local time; align on the first event rather than trust the zone.
    first = min((ev[0][0] for ev in events.values()), default=started)
    split, gone, changes, stuck_split = [], [], [], 0
    for i, ev in events.items():
        if placement[i] == watch or old[i] == watch:
            continue  # only hosts that are remote before and after, so the route should just change VTEP
        both = none = 0.0
        for (t, hops), nxt in zip(ev, ev[1:] + [None]):
            end = nxt[0] if nxt else None
            if len(hops) > 1:
                if end is None:
                    stuck_split += 1
                else:
                    both += end - t
            elif not hops and end is not None:
                none += end - t
        changes.append(len(ev))
        if both:
            split.append(both)
        if none:
            gone.append(none)

    def stats(values):
        values = sorted(values)
        return dict(routes=len(values), median_ms=round(1000 * values[len(values) // 2]), p95_ms=round(1000 * values[int(len(values) * .95)]),
                    max_ms=round(1000 * values[-1])) if values else dict(routes=0)
    return dict(watch=watch, moves=len(placement), kernel_correct_s=None if converged is None else round(converged, 2),
                remote_to_remote_routes=len(changes), route_changes_per_host=dict(median=sorted(changes)[len(changes) // 2] if changes else 0,
                                                                                 max=max(changes, default=0)),
                pointed_at_two_vteps=stats(split), absent=stats(gone), still_two_vteps_at_end=stuck_split,
                first_event_after_move_s=round(first - started, 2), log=str(log))


def enable_bgp_debug(tgen, routers=('spine1', 'spine2'), light=False):
    """bgpd's own record of the UPDATEs it builds and of update-group changes, on the spines."""
    out = {}
    for name in routers:
        node = tgen.gears[name]
        out[name] = node.cmd('vtysh -c "conf t" -c "log file {}/{}/bgp-debug.log debugging" -c "log timestamp precision 6" -c "end"'.format(tgen.logdir, name))
        out[name] += node.cmd('vtysh -d bgpd -c "debug bgp neighbor-events" -c "debug bgp update-groups"' if light else
                              'vtysh -d bgpd -c "debug bgp updates" -c "debug bgp update-groups"')
    return out


def bgp_churn_fault_test(tgen, leaves, vteps, placement, fault, waves=40, period=0.5, fraction=0.1, every=12, seed=1,
                         settle=180, workdir=None, out_dir=None, tag=None):
    """Continuous moves instead of one big move: every `period` seconds a random `fraction` of the
    hosts moves to a random other leaf, and the bgpd fault is injected every `every` waves while
    that goes on. Afterwards wait for the kernel view and audit every router's BGP tables."""
    routers, inject, undo, down = BGP_FAULTS[fault]
    tag = tag or 'churn-' + fault
    rng = random.Random(seed)
    ids = sorted(placement)
    moves, injected = 0, []
    t0 = time.monotonic()
    for wave in range(waves):
        start = time.monotonic()
        moved = rng.sample(ids, max(1, int(len(ids) * fraction)))
        for i in moved:
            placement[i] = rng.choice([leaf for leaf in leaves if leaf != placement[i]])
        moves += len(moved)
        chosen = set(moved)
        for leaf in leaves:
            batch = [host(i) for i in chosen if placement[i] == leaf]
            if batch:
                _learn(tgen.gears[leaf], batch, workdir, 'churn-' + leaf)
        if inject and wave % every == every // 2:
            for name in routers:
                _apply(tgen, name, inject, vteps)
            if undo:
                time.sleep(down)
                for name in routers:
                    _apply(tgen, name, undo, vteps)
            injected.append(round(time.monotonic() - t0, 2))
        time.sleep(max(0.0, period - (time.monotonic() - start)))
    churn_s = time.monotonic() - t0
    converged, wrong = None, {}
    while time.monotonic() - t0 < churn_s + settle:
        wrong, _ = _identity(tgen, leaves, vteps, placement)
        if not wrong:
            converged = time.monotonic() - t0 - churn_s
            break
        time.sleep(3)
    time.sleep(10)
    first = _audit(tgen, out_dir or workdir, tag + '-a', placement, vteps)
    second = None
    if first['problems'] or wrong:
        time.sleep(45)
        wrong, _ = _identity(tgen, leaves, vteps, placement)
        second = _audit(tgen, out_dir or workdir, tag + '-b', placement, vteps)
    return dict(fault=fault, on=routers, hosts=len(ids), waves=waves, period_s=period, fraction=fraction, moves=moves,
                churn_seconds=round(churn_s, 1), fault_at_s=injected,
                kernel_correct_s=None if converged is None else round(converged, 2),
                kernel_wrong={leaf: len(b) for leaf, b in wrong.items()},
                audit_problems=first['counts'], audit_problems_45s_later=None if second is None else second['counts'],
                examples=(second or first)['examples'], dad_macs={leaf: _dad_count(tgen.gears[leaf]) for leaf in leaves})


def set_advertisement_interval(tgen, seconds, out_dir=None):
    """MRAI on every router's fabric sessions: bgpd waits this long between UPDATE runs to a peer,
    so more routes collect per UPDATE. FRR takes whole seconds (0-600); datacenter defaults use 0.
    Writes mrai.json in out_dir so these runs stay out of the plain-move charts."""
    for name in tgen.routers():
        tgen.gears[name].cmd(_vty('conf t', 'router bgp {}'.format(_asn(name)), 'neighbor fabric advertisement-interval {}'.format(seconds)))
    time.sleep(2)
    shown = {name: tgen.gears[name].cmd('vtysh -c "show bgp neighbors" | grep -m1 "Minimum time between advertisement runs"').strip()
             for name in tgen.routers()}
    record = dict(seconds=seconds, shown=shown)
    if out_dir:
        (Path(out_dir) / 'mrai.json').write_text(json.dumps(record))
    return record


def set_bgp_timers(tgen, keepalive=1, hold=3, wait=90):
    """Short BGP timers everywhere, then reset the sessions so they are negotiated."""
    for name in tgen.routers():
        tgen.gears[name].cmd(_vty('conf t', 'router bgp {}'.format(_asn(name)), 'timers bgp {} {}'.format(keepalive, hold)))
    for name in tgen.routers():
        tgen.gears[name].cmd(_vty('clear bgp *'))
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait:
        time.sleep(3)
        states = []
        for name in tgen.routers():
            out = tgen.gears[name].vtysh_cmd('show bgp l2vpn evpn summary json', isjson=True) or {}
            states += [p.get('state') for p in (out.get('peers') or {}).values()]
        if states and all(st == 'Established' for st in states):
            break
    time.sleep(20)
    return tgen.gears['leaf1'].cmd('vtysh -c "show bgp neighbors eth-spine1" | grep -i "hold time"').strip()


def stale_replay(logs, leaves, vteps, initial, truth, period, end):
    """Replay `bridge -t monitor fdb` logs (one per leaf) against where each host really was.

    initial: host -> leaf before the first move (the fabric had converged then, so every leaf's
    entry starts there). truth: host -> [(move start time or None, leaf)] in move order; each start
    is replaced by the time the new leaf's monitor saw the host learned locally, when it did.
    Returns per-pair stale stretches and how many moves behind each leaf fell."""
    import calendar, re
    months = {m: n for n, m in enumerate('Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(), 1)}
    stamp = re.compile(r'^Timestamp: \w+ +(\w+) +(\d+) +(\d+):(\d+):(\d+) +(\d+) +(\d+) usec')
    leaf_of = {ip: leaf for leaf, ip in vteps.items()}
    index = {host(i)[0]: i for i in initial}
    # The kernel forwards by the bridge (master) entry: on the injection port the host is local;
    # on the VXLAN device the VXLAN (self) entry's dst names the leaf. A stale dst left beside a
    # local master entry (finding 4) is ignored, as the kernel ignores it. Deletions count.
    views, parsed = {}, 0  # (leaf, host) -> [(time, where)]
    for name, log in logs.items():
        when = None
        state = {i: (PORT, None) if at == name else (VXLAN, vteps[at]) for i, at in initial.items()}
        with Path(log).open(errors='replace') as stream:
            for line in stream:
                m = stamp.match(line)
                if m:
                    when = calendar.timegm((int(m.group(6)), months.get(m.group(1), 1), int(m.group(2)),
                                            int(m.group(3)), int(m.group(4)), int(m.group(5)))) + int(m.group(7)) / 1e6
                    continue
                parts = line.split()
                gone = bool(parts) and parts[0] == 'Deleted'
                if gone:
                    parts = parts[1:]
                i = index.get(parts[0]) if parts and when is not None else None
                if i is None or 'dev' not in parts:
                    continue
                dev = parts[parts.index('dev') + 1]
                master, dst = state[i]
                if 'master' in parts:
                    master = None if gone else dev
                elif 'dst' in parts and dev == VXLAN:
                    dst = None if gone else parts[parts.index('dst') + 1]
                else:
                    continue
                state[i] = (master, dst)
                where = name if master == PORT else leaf_of.get(dst) if master == VXLAN and dst else None
                parsed += 1
                track = views.setdefault((name, i), [(float('-inf'), initial[i])])
                if track[-1][1] != where:
                    track.append((when, where))
    # When each move really happened: the new leaf's first local learn after the previous move.
    # A move the monitor did not see gets that wave's median time.
    seen_at, by_wave = {}, {}
    for i, moves in truth.items():
        prev = float('-inf')
        for k, (started, leaf) in enumerate(moves):
            low = max(prev, started - 1) if started else prev
            seen = [t for t, where in views.get((leaf, i), []) if where == leaf and t > low]
            if seen:
                seen_at[(i, k)] = prev = seen[0]
                by_wave.setdefault(k, []).append(seen[0])
    typical = {k: sorted(v)[len(v) // 2] for k, v in by_wave.items()}
    moved_at = {}
    for i, moves in truth.items():
        times, prev = [], float('-inf')
        for k, (started, leaf) in enumerate(moves):
            t = seen_at.get((i, k)) or started or typical.get(k) or prev + period
            times.append((max(t, prev), leaf))
            prev = times[-1][0]
        moved_at[i] = times
    stretches, behind, never, unseen = [], {1: 0, 2: 0, 3: 0}, 0, sum(len(m) for m in truth.values()) - len(seen_at)
    for name in logs:
        for i, moves in moved_at.items():
            track = views.get((name, i), [(float('-inf'), initial[i])])
            events = sorted([(t, 0, leaf) for t, leaf in moves] + [(t, 1, where) for t, where in track])
            real, view, stale_since, moved, deepest = initial[i], initial[i], None, 0, 0
            for t, kind, where in events:
                if kind == 0:
                    real = where
                    if stale_since is not None:
                        moved += 1
                else:
                    view = where
                if view != real and stale_since is None:
                    stale_since, moved = t, 1
                elif view == real and stale_since is not None:
                    stretches.append(t - stale_since)
                    deepest = max(deepest, moved)
                    stale_since = None
            if stale_since is not None:  # still stale when recording stopped; not a closed stretch
                never += 1
                deepest = max(deepest, moved)
            for depth in (1, 2, 3):
                if deepest >= depth:
                    behind[depth] += 1
    stretches.sort()
    # Per move, per other leaf: how long until that leaf pointed at the robot's new leaf. The robot's
    # new leaf learns it locally at once, so it is left out. A leaf that never got there before the
    # robot moved again (or before recording stopped) counts as not caught up, never as missing.
    lags, in_time, before_next, total = [], 0, 0, 0
    for name in logs:
        for i, moves in moved_at.items():
            track = views.get((name, i), [(float('-inf'), initial[i])])
            for k, (t, leaf) in enumerate(moves):
                if leaf == name:
                    continue
                total += 1
                nxt = moves[k + 1][0] if k + 1 < len(moves) else end
                now = [w for when, w in track if when <= t][-1:] or [initial[i]]
                caught = t if now[0] == leaf else next((when for when, w in track if when > t and w == leaf), None)
                if caught is not None and caught < nxt:
                    lags.append(caught - t)
                    before_next += 1
                    in_time += caught - t <= period
                else:
                    lags.append(float('inf'))
    lags.sort()

    def lag(q):
        v = lags[min(len(lags) - 1, int(len(lags) * q))] if lags else None
        return None if v is None or v == float('inf') else round(v, 3)
    catch_up = dict(moves_x_leaves=total, median_s=lag(0.5), p95_s=lag(0.95),
                    share_within_period=round(in_time / total, 4) if total else None,
                    share_before_next_move=round(before_next / total, 4) if total else None)

    def pick(q):
        return round(stretches[min(len(stretches) - 1, int(len(stretches) * q))], 3) if stretches else None
    pairs = len(logs) * len(initial)
    return dict(monitor_events=parsed, pairs=pairs, never_caught_up=never, moves_not_seen=unseen,
                stale_seconds=dict(median=pick(0.5), p95=pick(0.95), max=round(stretches[-1], 3) if stretches else None,
                                   stretches=len(stretches)),
                pairs_behind=dict(one_move=behind[1], two_moves=behind[2], three_or_more=behind[3]),
                share_two_or_more=round(behind[2] / pairs, 4) if pairs else None,
                catch_up=catch_up, _stretches=stretches, _behind=behind)


def stale_lag_test(tgen, leaves, vteps, placement, waves=4, period=5.0, settle=240, workdir=None, out_dir=None, late=None, talk=None):
    """How long, and for how many moves, does a leaf keep forwarding to a leaf the host has left?

    Every host moves one leaf over, `waves` times, a new wave starting every `period` seconds
    whether or not the last one has converged. `bridge monitor fdb` records every forwarding
    change on every leaf with a timestamp. Replayed afterwards per host and per leaf: the
    stretches of time in which the leaf's entry differs from where the host really is, and how
    many moves the host made during each stretch (2 or more means the leaf was still on an older
    position when the host moved again)."""
    import calendar, re
    out_dir = Path(out_dir or workdir)
    watchers = list(leaves)  # leaf5 only routes; it has no forwarding entries for these hosts to watch
    logs = {}
    for name in watchers:
        logs[name] = out_dir / 'fdb-monitor-{}.log'.format(name)
        # stdout/stdin detached: an inherited pipe would make cmd() wait for the recorder to exit.
        tgen.gears[name].cmd('nohup python3 {1} {0} </dev/null >/dev/null 2>{0}.err & echo $! > {0}.pid'.format(
            logs[name], Path(__file__).resolve().parents[1] / 'collectors' / 'fdbmon.py'))
    talkers = {}
    if talk:
        # Robots that send a frame every `talk` seconds from wherever they are, with the bridge's
        # normal 300 s ageing, so an entry on a leaf the robot has left times out as it would for real.
        for leaf in leaves:
            node = tgen.gears[leaf]
            if 'veth' not in node.cmd('ip -d link show {}'.format(PORT)):
                raise RuntimeError('talking robots need CAPSTONE_INJECT_VETH=1 (inj0 must be a veth pair)')
            node.cmd('ip link set br1000 type bridge ageing_time 30000')
            talkers[leaf] = out_dir / 'talk-{}.txt'.format(leaf)
            talkers[leaf].write_text(''.join(host(i)[0] + '\n' for i, at in placement.items() if at == leaf))
            node.cmd('nohup python3 {1} {2}p {0} {3} </dev/null >/dev/null 2>{0}.err & echo $! > {0}.pid'.format(
                talkers[leaf], Path(__file__).resolve().parent / 'talker.py', PORT, talk))
    time.sleep(1)
    before = {name: _bgp_counters(tgen.gears[name]) for name in tgen.routers()}
    cpu0 = {name: _cpu_seconds(tgen.gears[name], 'bgpd') for name in tgen.routers()}
    truth = {i: [] for i in placement}  # host -> [(wave start, leaf)]
    t0 = time.monotonic()
    for wave in range(waves):
        while time.monotonic() - t0 < wave * period:
            time.sleep(0.02)
        started = time.time()
        for i in placement:
            placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
            truth[i].append((started, placement[i]))
        for leaf in leaves:
            _learn(tgen.gears[leaf], [host(i) for i, at in placement.items() if at == leaf], workdir, 'stale-{}-{}'.format(wave, leaf))
        for leaf, listing in talkers.items():  # each robot now talks from its new leaf only
            listing.write_text(''.join(host(i)[0] + '\n' for i, at in placement.items() if at == leaf))
    last_wave = time.monotonic()
    converged = None
    while time.monotonic() - last_wave < settle:
        wrong, _ = _identity(tgen, leaves, vteps, placement)
        if not wrong:
            converged = time.monotonic() - last_wave
            break
        time.sleep(2)
    time.sleep(5)
    for name in watchers:
        tgen.gears[name].cmd('kill $(cat {}.pid)'.format(logs[name]))
    after = {name: _bgp_counters(tgen.gears[name]) for name in tgen.routers()}
    # Who is still wrong at the end: the kernel view, and every router's BGP tables.
    kernel_wrong, _ = _identity(tgen, leaves, vteps, placement)
    final_wrong = {leaf: len(v) for leaf, v in kernel_wrong.items()}
    wrong_examples = {leaf: [dict(host=i, mac=host(i)[0], really_on=placement[i], points_at=where,
                                  visits=[leaf_at for _, leaf_at in truth[i]]) for i, where in v[:3]]
                      for leaf, v in kernel_wrong.items()}
    bgp = _audit(tgen, out_dir, 'stale-{}'.format(len(placement)), placement, vteps)
    cpu1 = {name: _cpu_seconds(tgen.gears[name], 'bgpd') for name in tgen.routers()}
    late_check = None
    if late:
        # Silent hosts: the old leaf's dynamic entry ages out after the bridge ageing time (300 s
        # by default). Look again after that, measured from the last move.
        while time.monotonic() - last_wave < late:
            time.sleep(2)
        wrong_late, _ = _identity(tgen, leaves, vteps, placement)
        bgp_late = _audit(tgen, out_dir, 'stale-{}-late'.format(len(placement)), placement, vteps)
        late_check = dict(after_last_move_s=round(time.monotonic() - last_wave, 1),
                          kernel_wrong={leaf: len(v) for leaf, v in wrong_late.items()},
                          bgp_problems=bgp_late.get('problems'))
    for leaf, listing in talkers.items():
        tgen.gears[leaf].cmd('kill $(cat {}.pid)'.format(listing))

    initial = {i: moves[0][1] for i, moves in truth.items()}
    initial = {i: leaves[(leaves.index(leaf) - 1) % len(leaves)] for i, leaf in initial.items()}
    rep = stale_replay(logs, leaves, vteps, initial, truth, period, time.time())
    overflows = sum(Path(log).read_text(errors='replace').count('OVERFLOW ') for log in logs.values())
    stretches, behind, never, parsed = rep['_stretches'], rep['_behind'], rep['never_caught_up'], rep['monitor_events']

    def pick(q):
        return round(stretches[min(len(stretches) - 1, int(len(stretches) * q))], 3) if stretches else None
    pairs = len(watchers) * len(placement)
    moves_total = waves * len(placement)
    updates = sum(after[n][0] - before[n][0] for n in after)
    return dict(hosts=len(placement), waves=waves, period_s=period, moves=moves_total, leaves_watched=len(watchers),
                converged_after_last_wave_s=round(converged, 2) if converged is not None else None,
                monitor_events=parsed, pairs=pairs,
                stale_seconds=dict(median=pick(0.5), p95=pick(0.95), max=stretches[-1] and round(stretches[-1], 3) if stretches else None,
                                   stretches=len(stretches)),
                pairs_behind=dict(one_move=behind[1], two_moves=behind[2], three_or_more=behind[3]),
                share_two_or_more=round(behind[2] / pairs, 4) if pairs else None,
                catch_up=rep.get('catch_up'), late_check=late_check, talk_every_s=talk,
                never_caught_up=never,
                monitor_overflows=overflows, moves_not_seen=rep.get('moves_not_seen'),
                kernel_wrong_at_end=final_wrong, kernel_wrong_examples=wrong_examples,
                bgp_audit_at_end=bgp.get('counts', {}), bgp_problems_at_end=bgp.get('problems'),
                returns_to_first_leaf=waves >= len(leaves),
                updates_received=updates, updates_per_move=round(updates / moves_total, 3),
                bgpd_cpu_s=round(sum(cpu1[n] - cpu0[n] for n in cpu1), 2),
                bgpd_cpu_ms_per_move=round(1000 * sum(cpu1[n] - cpu0[n] for n in cpu1) / moves_total, 3),
                session_drops=sum(after[n][1] - before[n][1] for n in after))


SHOW_COMMANDS = ('show bgp l2vpn evpn route json', 'show bgp l2vpn evpn route detail json', 'show bgp vni 1000 type 2 mac json',
                 'show bgp vrf VRF500 ipv4 unicast json', 'show bgp l2vpn evpn route')


def show_stall_test(tgen, target='leaf1', rounds=3, pause=5.0):
    """No host moves at all: run large `show` commands on one router and see how long each
    holds bgpd, and whether any BGP session drops. bgpd answers vtysh on its main thread, the
    same thread that runs the hold timers."""
    node = tgen.gears[target]

    def neighbors():
        out = {}
        for name in tgen.routers():
            data = tgen.gears[name].vtysh_cmd('show bgp neighbors json', isjson=True) or {}
            out[name] = {peer: dict(dropped=v.get('connectionsDropped', 0), state=v.get('bgpState'),
                                    reset=v.get('lastResetDueTo'), notification=v.get('lastNotificationReason'),
                                    hold_ms=v.get('bgpTimerHoldTimeMsecs'))
                         for peer, v in data.items() if isinstance(v, dict)}
        return out
    before = neighbors()
    ev0 = _event_cpu(node, 'bgpd')
    timings = []
    for _ in range(rounds):
        for command in SHOW_COMMANDS:
            t0 = time.monotonic()
            size = node.cmd('vtysh -c "{}" 2>/dev/null | wc -c'.format(command)).strip()
            timings.append(dict(command=command, seconds=round(time.monotonic() - t0, 2), bytes=int(size) if size.isdigit() else None))
            time.sleep(pause)
    time.sleep(15)
    after = neighbors()
    ev1 = _event_cpu(node, 'bgpd')
    drops = {name: {peer: dict(drops=v['dropped'] - before.get(name, {}).get(peer, {}).get('dropped', 0), reset=v['reset'],
                               notification=v['notification'], state=v['state'])
                    for peer, v in peers.items() if v['dropped'] != before.get(name, {}).get(peer, {}).get('dropped', 0)}
             for name, peers in after.items()}
    hold = sorted({v['hold_ms'] for peers in before.values() for v in peers.values() if v['hold_ms']})
    slowest = {}
    for row in timings:
        slowest[row['command']] = max(slowest.get(row['command'], 0), row['seconds'])
    return dict(target=target, hold_time_ms=hold, slowest_seconds=slowest, output_bytes={r['command']: r['bytes'] for r in timings},
                session_drops={k: v for k, v in drops.items() if v},
                longest_single_call_ms={'{} {}'.format(*k): v[2] / 1000.0 for k, v in ev1.items() if v[2] >= 500000},
                starvation_log=node.cmd('grep -h "CPU starvation\\|SLOW" {}/{}/bgpd.log 2>/dev/null | tail -4 | cut -c1-400'.format(tgen.logdir, target)),
                timings=timings)
