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
    out = router.vtysh_cmd('show evpn mac vni 1000 duplicate json', isjson=True) or {}
    return out.get('numMacs', 0) if isinstance(out, dict) else 0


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


def _correct(tgen, leaves, vteps, placement, n):
    expected = {leaf: sum(1 for v in placement.values() if v == leaf) for leaf in leaves}
    good = 0
    for leaf in leaves:
        counts, neighbors = _view(tgen.gears[leaf], vteps)
        good += sum(min(counts.get(other, 0), expected[other]) for other in leaves if other != leaf)
        good += min(neighbors, n - expected[leaf])
    # Remote MACs and remote MAC+IP neighbors expected at each leaf.
    return good, 2 * sum(n - expected[leaf] for leaf in leaves)


def _learn(node, hosts, workdir, tag):
    fdb, neigh = workdir / (tag + '.fdb'), workdir / (tag + '.neigh')
    fdb.write_text(''.join('fdb replace {} dev {} master dynamic\n'.format(mac, PORT) for mac, _ in hosts))
    neigh.write_text(''.join('neigh replace {} lladdr {} dev br1000 nud reachable protocol boot\n'.format(ip, mac) for mac, ip in hosts))
    node.cmd_raises('bridge -batch {}'.format(fdb))
    node.cmd_raises('ip -batch {}'.format(neigh))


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
            if at == leaf:
                continue
            mac, ip = host(i)
            n_ = neigh.get(ip)
            if fdb.get(mac) != at or not n_ or not n_[1] or n_[0] != mac:
                bad.append((leaf, i, at, fdb.get(mac), n_))
    out.append('{} wrong (observer, host, expected leaf, fdb says, neigh)'.format(len(bad)))
    out += [repr(b) for b in bad]
    for leaf, i, at, _, _ in bad[:limit]:
        mac, ip = host(i)
        for name in sorted({leaf, at}):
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
              fraction=1.0, period=0.0, seed=1):
    leaves = list(leaves)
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
        node.cmd_raises('ip link add {p} type dummy && ip link set {p} master br1000 && ip link set {p} up'.format(p=PORT))
        # Injected hosts send no traffic, so the kernel would age their FDB
        # entries out after the default 300 s and zebra would correctly withdraw
        # them; that is not churn we injected. Model hosts that keep talking.
        node.cmd_raises('ip link set br1000 type bridge ageing_time 8640000')
    placement = {i: leaves[i % len(leaves)] for i in range(n)}
    summary = dict(hosts=n, leaves=leaves, waves=[])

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

    def phase(index, moves, wait=True):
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
        for leaf in leaves:
            arriving = [host(i) for i, at in placement.items() if at == leaf and (index < 0 or i in moves)]
            if arriving:
                _learn(tgen.gears[leaf], arriving, workdir, 'w{}-{}'.format(index, leaf))
        applied = time.monotonic() - t0
        samples = []
        split_samples = [] if profile else None
        if wait:
            converged = _wait(tgen, leaves, vteps, placement, n, timeout, samples, t0, split_samples)
            if converged is None:
                _stuck_dump(tgen, leaves, vteps, placement, Path(out_dir or workdir) / 'stuck-wave{}.txt'.format(index))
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
                      progress=samples)
        if profile:
            # (seconds into the wave, host routes pointing at two VTEPs, host routes) on the first leaf
            result['split_routes'] = (split_samples or []) + [('end',) + _split_routes(tgen.gears[leaves[0]])]
            result['event_cpu'] = {name: {d: _event_cpu_delta(ev0[name][d], ev1[name][d]) for d in ('bgpd', 'zebra')}
                                   for name in profiled}
        summary['waves'].append(result)
        if out_dir:
            (Path(out_dir) / 'injected_churn.json').write_text(json.dumps(summary, indent=2))
        return result

    phase(-1, set(range(n)))  # Initial learn: every host appears on its first leaf.
    summary['placement'] = placement
    rng = random.Random(seed)
    for wave in range(waves):
        # fraction < 1 moves a random subset each wave, each to a random other leaf.
        moved = set(range(n)) if fraction >= 1 else set(rng.sample(range(n), max(1, int(n * fraction))))
        for i in moved:
            if fraction >= 1:
                placement[i] = leaves[(leaves.index(placement[i]) + 1) % len(leaves)]
            else:
                placement[i] = rng.choice([leaf for leaf in leaves if leaf != placement[i]])
        phase(wave, moved, wait=not period)
    if period:
        # Final wait: does the fabric reach the last placement after overlapping churn?
        phase(waves, set(), wait=True)
    return summary


# ---------------------------------------------------------------- scenarios
# Run after run_waves(..., waves=0) has learned every host on its first leaf.

def _fdb(node, macs):
    """Per MAC: where the bridge forwards ('local' or remote VTEP) and stale VXLAN 'self' entries."""
    # Unfiltered output always names the device; `show dev X` leaves the
    # `dev` column out, which made remote entries look local.
    master, selfdst = {}, {}
    for line in _big(node, 'bridge fdb show br br1000').splitlines():
        p = line.split()
        if not p or p[0] not in macs or 'dev' not in p:
            continue
        port = p[p.index('dev') + 1]
        if 'master' in p and 'vlan' not in p:
            master[p[0]] = 'vxlan' if port == VXLAN else 'local'
        elif 'self' in p and 'dst' in p and port == VXLAN:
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
            if where != placement[i]:
                wrong.setdefault(leaf, []).append((i, where))
            elif master.get(mac) == 'local' and mac in selfdst:
                stale.setdefault(leaf, []).append((i, leaf_of.get(selfdst[mac], selfdst[mac])))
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
