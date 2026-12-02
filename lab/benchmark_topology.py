"""Generate repeatable robot populations without changing checked-in configs."""
from ipaddress import IPv4Address
import os
import math


def leaves_for(settings):
    """Robot leaves leaf1..leafN, then one controller leaf per plane.

    With planes > 1 the robot leaves are split into equal consecutive groups (leaf1..leafN/P
    is plane 0, and so on) and every leaf carries a 'plane' index. Robot k belongs to plane
    (k-1) % planes and starts on a leaf of that plane. The controller host is attached to the
    first controller leaf; the other planes' controller leaves list it in 'legs' (one extra
    interface on the controller per plane). With one plane the result is unchanged apart
    from the 'plane' key."""
    planes = getattr(settings, 'planes', 1)
    groups = anchor_groups()
    if groups > 1 and planes > 1:
        raise RuntimeError('Anchor groups replace planes: use planes=1 with CAPSTONE_ANCHOR_GROUPS')
    per_plane = settings.leaves // planes
    leaves = {}
    for number in range(1, settings.leaves + 1):
        leaves[f'leaf{number}'] = dict(lo=f'10.0.0.{number}', l2vni=1000, l2br='br1000', svi='45.0.0.1/16',
                                       gw='45.0.0.1', hosts={}, plane=(number - 1) // per_plane)
        if groups > 1:
            # Anchor groups: every robot leaf carries one robot VLAN/VNI per group (group g: VNI 1000+g).
            leaves[f'leaf{number}']['groups'] = groups
    for plane in range(planes):
        number = settings.leaves + 1 + plane
        leaves[f'leaf{number}'] = dict(lo=f'10.0.0.{number}', l2vni=2000, l2br='br2000', svi='20.0.0.1/24',
                                       gw='20.0.0.1', hosts={}, plane=plane)
        if plane:
            leaves[f'leaf{number}']['legs'] = ['controller']
    for group in range(1, groups if groups > 1 else 0):
        # One more anchor per group, each with its own controller-side VNI (2000+g).
        number = settings.leaves + 1 + group
        leaves[f'leaf{number}'] = dict(lo=f'10.0.0.{number}', l2vni=2000 + group, l2br=f'br{2000 + group}',
                                       svi=f'20.0.{group}.1/24', gw=f'20.0.{group}.1', hosts={}, plane=0, group=group)
    if anchor_scoping() and anchor_pairs():
        # Anchor pairs: a second anchor per group on the group's controller-side VNI, so the group keeps an
        # anchor that knows every robot when one fails. It holds no controller; both import the same robots.
        base = len(leaves)
        for group in range(max(1, groups)):
            number = base + 1 + group
            leaves[f'leaf{number}'] = dict(lo=f'10.0.0.{number}', l2vni=2000 + group, l2br=f'br{2000 + group}',
                                           svi=f'20.0.{group}.1/24', gw=f'20.0.{group}.1', hosts={}, plane=0,
                                           group=group, pair=True)
    for index in range(settings.robots):
        number = index + 1
        ip = str(IPv4Address(int(IPv4Address('45.0.1.0')) + number))
        mac = '02:00:00:' + ':'.join(f'{v:02x}' for v in number.to_bytes(3, 'big'))
        plane, slot = index % planes, index // planes
        leaves[f'leaf{plane * per_plane + slot % per_plane + 1}']['hosts'][f'robot{number}'] = (ip + '/16', mac)
    leaves[f'leaf{settings.leaves+1}']['hosts']['controller'] = ('20.0.0.51/24', '00:00:00:00:00:51')
    return leaves


def plane_count(leaves):
    """Number of planes in a leaves dict (1 when no leaf names a plane)."""
    return 1 + max((spec.get('plane', 0) for spec in leaves.values()), default=0)


def spine_plane(name, spine_count, planes):
    """spine1..spineS are split into equal consecutive groups, one per plane."""
    return (int(name.removeprefix('spine')) - 1) // max(1, spine_count // planes)


PLANE_SCENARIOS = ('plane-down',)


def check_scenarios_for_planes(scenarios, planes):
    """The injected-churn scenarios assume one plane, except plane-down, which needs several."""
    if planes > 1 and set(scenarios) - set(PLANE_SCENARIOS):
        raise RuntimeError('With planes, the only injected scenario is plane-down; got: '
                           + ', '.join(sorted(set(scenarios) - set(PLANE_SCENARIOS))))
    if planes == 1 and 'plane-down' in scenarios:
        raise RuntimeError('plane-down needs planes > 1')


def plane_peers(name, leaves, spines):
    """The routers `name` is cabled to and peers with: only routers of its own plane."""
    planes = plane_count(leaves)
    if name in leaves:
        plane = leaves[name].get('plane', 0)
        return [s for s in spines if spine_plane(s, len(spines), planes) == plane]
    plane = spine_plane(name, len(spines), planes)
    return [l for l, spec in leaves.items() if spec.get('plane', 0) == plane]


def neighbor_stale_seconds(settings):
    """Keep idle robots' neighbors for the whole run, plus setup and teardown.

    Once the host-wide neighbor table reaches gc_thresh1, Linux removes entries
    unused for gc_stale_time, and Zebra then withdraws their MAC+IP routes.
    Capped so that the kernel's conversion to jiffies cannot overflow.
    """
    return min(2000000, math.ceil(settings.cycles * settings.interval + settings.recovery) + 3600)


def park_port_up_commands(port):
    """First step of parking an access port: bring it up unable to learn or flood.

    A port must be up to be disabled, but the kernel enables it in a deferred link
    event. Disabling it before that event lets the event return it to forwarding,
    so wait for ports_not_enabled to be empty, then run park_port_disable_commands.
    Without flooding, the waiting ports cannot form a loop between leaves.
    """
    # iproute2 5.15 has no broadcast flood option, so that flag is set through sysfs.
    return [f'bridge link set dev {port} learning off flood off mcast_flood off',
            f'echo 0 > /sys/class/net/{port}/brport/broadcast_flood',
            f'ip link set dev {port} up']


def park_port_disable_commands(port):
    """Final step of parking an access port, once the kernel has enabled it.

    Never use `ip link ... type bridge_slave` on a parked port: it silently returns
    a disabled port to forwarding, connecting the robot to several leaves and
    creating a broadcast loop through the fabric.
    """
    return [f'bridge link set dev {port} learning on flood on mcast_flood on',
            f'echo 1 > /sys/class/net/{port}/brport/broadcast_flood',
            f'bridge link set dev {port} state 0']


def ports_not_enabled(links, ports):
    """Return the ports the kernel has not finished enabling (`bridge -d -j link show`)."""
    state = {link.get('ifname'): link.get('state') for link in links}
    return [port for port in ports if state.get(port) != 'forwarding']


def isolation_errors(links, homes, leaf):
    """Compare `bridge -d -j link show` with where each robot should be attached.

    The kernel can return a disabled port to forwarding (carrier or link recovery,
    bridge restart, `ip link` slave changes), so this reads the actual state.
    """
    ports = {link.get('ifname'): link for link in links}
    errors = []
    for host, home in homes.items():
        port = 'eth-' + host
        link = ports.get(port)
        expected = 'forwarding' if home == leaf else 'disabled'
        if link is None:
            errors.append(f'{leaf}/{port} is not a bridge port')
        elif link.get('state') != expected:
            errors.append(f"{leaf}/{port} is {link.get('state')}, expected {expected}")
        elif not link.get('learning'):
            errors.append(f'{leaf}/{port} has learning off')
    return errors


MIRROR_BUFFER_BYTES = 64 * 1024 * 1024


def anchor_groups():
    """Research option CAPSTONE_ANCHOR_GROUPS=G: robots split into G groups, each with its own anchor."""
    return int(os.environ.get('CAPSTONE_ANCHOR_GROUPS') or 0)


def anchor_scoping():
    """Research option CAPSTONE_ANCHOR=1: robot routes reach only the anchors (docs/research/anchor-scoping.html).
    Anchor groups imply it."""
    return os.environ.get('CAPSTONE_ANCHOR') == '1' or anchor_groups() > 1


def anchor_route_server():
    """Research option CAPSTONE_ANCHOR_RS=1: robot leaves run EVPN straight to the anchors (multihop over the
    underlay) instead of to the spines, so the anchor gets one copy of each route and spines carry no EVPN."""
    return anchor_scoping() and os.environ.get('CAPSTONE_ANCHOR_RS') == '1'


def drop_mac_only():
    """Research option CAPSTONE_DROP_MAC_ONLY=1: leaves send only MAC/IP routes, not the MAC-only route.
    The MAC/IP route carries the MAC too, so the MAC-only route is redundant for hosts with an IP."""
    return os.environ.get('CAPSTONE_DROP_MAC_ONLY') == '1'


def _leaf_out_map(name, leaves, group=None, groups=1):
    """Route-map lines for what a leaf sends: MAC-only routes dropped (option A) and, toward the
    anchor of `group` (route-server mode), other groups' robot routes held back."""
    lines = []
    if group is not None and dataplane_learn():
        # Data-plane learning at the anchors: no robot MAC or MAC/IP routes leave a robot leaf.
        lines += [f'route-map OUT{group} deny 1', ' match evpn route-type macip', 'exit']
    if group is not None and groups > 1:
        others = [o for o in range(groups) if o != group]
        lines += [f'bgp extcommunity-list standard NOT-GROUP{group} seq {5 * (i + 1)} permit rt {1000 + o}:{1000 + o}'
                  for i, o in enumerate(others)]
        lines += [f'route-map OUT{group} deny 5', f' match extcommunity NOT-GROUP{group}', 'exit']
    if drop_mac_only():
        # A MAC/IP route matches the any-IPv4 prefix-list; a MAC-only one cannot (it has no IP).
        lines += [f'route-map OUT{group or 0} permit 10', ' match evpn route-type macip',
                  ' match ip address prefix-list ANY-HOST', 'exit',
                  f'route-map OUT{group or 0} deny 20', ' match evpn route-type macip', 'exit']
    if lines:
        lines += [f'route-map OUT{group or 0} permit 30', 'exit']
    return lines


def floor_neighbours(leaves):
    """Research option CAPSTONE_FLOOR_NEIGHBOURS=1 (with an access-point grid): robot leaf -> the robot leaves
    whose access-point zones touch its own. A robot that changes leaf always moves to one of these, so each
    robot leaf imports its floor neighbours' robot routes and EVPN MAC mobility works as standard: the new
    leaf advertises sequence + 1 and the old leaf, seeing it, drops its stale entry at once."""
    if os.environ.get('CAPSTONE_FLOOR_NEIGHBOURS') != '1' or not os.environ.get('CAPSTONE_AP_GRID'):
        return {}
    try:
        from ap_grid import from_env
    except ImportError:
        from scenarios.ap_grid import from_env
    robots = sorted((n for n, spec in leaves.items() if spec['l2vni'] == 1000), key=lambda n: int(n[4:]))
    near = from_env(robots).leaf_neighbours(diagonal=os.environ.get('CAPSTONE_FLOOR_DIAGONAL') == '1')
    return {leaf: sorted(n, key=lambda x: int(x[4:])) for leaf, n in near.items()}


def floor_rt(vni, leaf):
    """Second route target a robot leaf exports on every robot VNI, naming the leaf: 9000:leaf number. The same
    on every group's VNI, so a spine needs one entry per floor neighbour, not one per neighbour per group. No
    VNI imports 9000:N, so it only steers the spines' filters."""
    return f'9000:{int(leaf[4:])}'


def robot_vnis(spec):
    """The robot VNIs a leaf carries: one, or one per anchor group."""
    return [1000 + g for g in range(spec.get('groups', 1))] if spec['l2vni'] == 1000 else []


def pod_planes():
    """Research option CAPSTONE_POD_PLANES=1 (with CAPSTONE_ANCHOR_RS=1 and anchor groups): each group is its
    own plane (pod) on shared, VLAN-aware leaves. The group's anchor pair is the plane's route reflector and
    passes every one of the group's robot routes to every robot leaf, so EVPN MAC mobility works for any move,
    near or far, with no floor-plan filters. A robot never changes plane, so no move crosses pods."""
    return anchor_route_server() and os.environ.get('CAPSTONE_POD_PLANES') == '1'


def l2_update():
    """Research option CAPSTONE_L2_UPDATE=1 (with CAPSTONE_ANCHOR_RS=1): robot leaves hear no robot routes.
    The access point's layer-2 update frame (a broadcast sent with the robot's MAC when it associates) is
    flooded to the group's robot leaves; the old leaf learns the MAC on the tunnel, zebra drops its local
    entry and the stale route is withdrawn. Anchors pass robot leaves only the group's flood (IMET) routes."""
    return anchor_route_server() and os.environ.get('CAPSTONE_L2_UPDATE') == '1'


def anchor_bridged():
    """Research option CAPSTONE_ANCHOR_BRIDGED=1 (with anchor groups): the controller is bridged into its
    group's VNI. Each anchor carries its group's robot VNI as plain layer 2 and forwards on MAC routes
    alone, so robot leaves send one route per robot (MAC only), not a MAC route and a MAC/IP route."""
    return anchor_groups() > 1 and os.environ.get('CAPSTONE_ANCHOR_BRIDGED') == '1'


def bridged_vnis(spec):
    """The robot VNI an anchor is bridged into (CAPSTONE_ANCHOR_BRIDGED=1), as a list; else empty."""
    return [1000 + spec.get('group', 0)] if anchor_bridged() and spec['l2vni'] >= 2000 else []


def dataplane_learn():
    """Research option CAPSTONE_DATAPLANE_LEARN=1 (with the bridged controller and layer-2 updates): robot
    leaves send no robot MAC routes at all. The anchors learn each robot's leaf from frames arriving over the
    tunnel (the access point's flooded update frame on every roam); EVPN carries only flood lists (IMET)."""
    return anchor_bridged() and l2_update() and os.environ.get('CAPSTONE_DATAPLANE_LEARN') == '1'


def anchor_pairs():
    """Research option CAPSTONE_ANCHOR_PAIR=1: two anchors per group (or for the single anchor)."""
    return os.environ.get('CAPSTONE_ANCHOR_PAIR') == '1'


def anchor_leaves(leaves):
    """group or plane -> its first anchor: the controller-side leaves (L2VNI 2000 and up)."""
    return {spec.get('group', spec.get('plane', 0)): name for name, spec in leaves.items()
            if spec['l2vni'] >= 2000 and not spec.get('pair')}


def anchor_sets(leaves):
    """group or plane -> every anchor of it (one, or a pair with CAPSTONE_ANCHOR_PAIR=1)."""
    sets = {}
    for name, spec in leaves.items():
        if spec['l2vni'] >= 2000:
            sets.setdefault(spec.get('group', spec.get('plane', 0)), []).append(name)
    return sets


def anchor_filter(name, leaves, spines):
    """Spine config for anchor scoping: routes carrying the robot route target go to the anchors only.

    The robot leaves' L2VNI route target is the "anchors only" label: only robot leaves export it,
    so their MAC and MAC/IP routes (and their VNI 1000 IMET routes) are held back from every other
    leaf. The anchors import robots through the tenant VRF's route target, as the controller leaf
    always has. Robot leaves still get the controller's routes, so robot <-> controller works; a
    robot leaf no longer learns other robots, so robot <-> robot traffic is out of scope."""
    planes = plane_count(leaves)
    plane = spine_plane(name, len(spines), planes)
    sets = anchor_sets(leaves)
    every_anchor = {a for names in sets.values() for a in names}
    groups = max(spec.get('groups', 1) for spec in leaves.values())
    rt = (lambda g: f'{1000 + g}:{1000 + g}') if planes == 1 else (lambda g: f'1000:{plane + 1}')
    config = [f'bgp extcommunity-list standard ROBOTS seq {5 * (g + 1)} permit rt {rt(g)}' for g in range(groups)]
    config += ['route-map ANCHORS-ONLY deny 10', ' match extcommunity ROBOTS', 'exit',
               'route-map ANCHORS-ONLY permit 20', 'exit']
    near = floor_neighbours(leaves)
    out = []
    for peer in plane_peers(name, leaves, spines):
        if peer in every_anchor:
            continue
        if peer in near:
            # Floor neighbours: the leaf also gets MAC/IP routes from leaves whose zones touch its own.
            config += [f'bgp extcommunity-list standard NEAR-{peer} seq {5 * (i + 1)} permit rt {floor_rt(None, other)}'
                       for i, other in enumerate(near[peer])]
            config += [f'route-map NEAR-{peer} permit 5', ' match evpn route-type macip',
                       f' match extcommunity NEAR-{peer}', 'exit',
                       f'route-map NEAR-{peer} deny 10', ' match extcommunity ROBOTS', 'exit',
                       f'route-map NEAR-{peer} permit 20', 'exit']
            out.append(f'  neighbor eth-{peer} route-map NEAR-{peer} out')
        else:
            out.append(f'  neighbor eth-{peer} route-map ANCHORS-ONLY out')
    if groups > 1:
        # Anchor groups: each anchor gets its own group's robot routes and no other group's.
        for g, names in sorted(sets.items()):
            others = [o for o in range(groups) if o != g]
            config += [f'bgp extcommunity-list standard NOT-GROUP{g} seq {5 * (i + 1)} permit rt {rt(o)}'
                       for i, o in enumerate(others)]
            config += [f'route-map GROUP{g}-ONLY deny 10', f' match extcommunity NOT-GROUP{g}', 'exit',
                       f'route-map GROUP{g}-ONLY permit 20', 'exit']
            out += [f'  neighbor eth-{anchor} route-map GROUP{g}-ONLY out' for anchor in names]
    return config + ['!'], out


def router_asn(name, leaves):
    """Spines share AS 65000; each leaf has 65010 + its number. Route-reflector anchors (anchor route server
    with anchor groups): both anchors of group g share AS 65100 + g, so a leaf's sender-side loop detection
    stops it echoing A1's routes back to A2."""
    if name not in leaves:
        return 65000
    if anchor_route_server():
        for g, names in anchor_sets(leaves).items():
            if name in names and anchor_groups() > 1:
                return 65100 + g
    return 65010 + int(name[4:])


def router_config(name, leaves, spines, bmp=False, mirror=False):
    leaf = name in leaves
    lo = leaves[name]['lo'] if leaf else spines[name]
    asn = router_asn(name, leaves)
    lines = ['frr defaults datacenter', f'hostname {name}', 'log timestamp precision 6',
             'no log commands', 'interface lo', f' ip address {lo}/32', '!']
    if leaf and os.environ.get('CAPSTONE_EVPN_DEBUG') == '1':
        # Diagnostic runs only: zebra's EVPN MAC/neighbor decisions and the
        # bgpd-zebra exchange. Logging adds load, so keep it off for measurements.
        # An absolute path: some builds cannot open the relative log file topotests passes.
        lines = lines[:4] + [f'log file /tmp/frr-debug-{name}.log debugging',
                             'debug zebra vxlan', 'debug zebra kernel', 'debug bgp zebra'] + lines[4:]
    if leaf:
        lines += ['vrf VRF500', ' vni 500', 'exit-vrf']
    rs = anchor_route_server()
    anchors = anchor_sets(leaves) if anchor_scoping() else {}
    robot_leaf = leaf and leaves[name]['l2vni'] == 1000
    groups = max(spec.get('groups', 1) for spec in leaves.values())
    filter_config, filter_out = anchor_filter(name, leaves, spines) if anchor_scoping() and not leaf and not rs else ([], [])
    lines += filter_config
    if leaf and drop_mac_only():
        lines += ['ip prefix-list ANY-HOST seq 5 permit 0.0.0.0/0 le 32']
    # Route-server peers: a robot leaf peers with every anchor; an anchor with every robot leaf.
    rs_peers = {}
    if rs and robot_leaf:
        for g, names in sorted(anchors.items()):
            for anchor in names:
                rs_peers[leaves[anchor]['lo']] = g
            lines += _leaf_out_map(name, leaves, group=g, groups=groups)
    elif rs and leaf and any(name in names for names in anchors.values()):
        rs_peers = {spec['lo']: None for spec in leaves.values() if spec['l2vni'] == 1000}
        lines += [f'bgp extcommunity-list standard ROBOTS seq {5 * (g + 1)} permit rt {1000 + g}:{1000 + g}'
                  for g in range(groups)]
        if l2_update():
            # Flood lists only: robot leaves learn each other as flood targets, never a robot route.
            lines += ['route-map ANCHORS-ONLY permit 5', ' match evpn route-type multicast', 'exit']
        lines += ['route-map ANCHORS-ONLY deny 10', ' match extcommunity ROBOTS', 'exit',
                  'route-map ANCHORS-ONLY permit 20', 'exit']
        # Floor neighbours on route-reflector anchors: each robot leaf gets its group's robots from the
        # leaves whose zones touch its own, and no other robot routes.
        for peer, near in floor_neighbours(leaves).items():
            lines += [f'bgp extcommunity-list standard NEAR-{peer} seq {5 * (i + 1)} permit rt {floor_rt(None, o)}'
                      for i, o in enumerate(near)]
            lines += [f'route-map NEAR-{peer} permit 5', ' match evpn route-type macip',
                      f' match extcommunity NEAR-{peer}', 'exit',
                      f'route-map NEAR-{peer} deny 10', ' match extcommunity ROBOTS', 'exit',
                      f'route-map NEAR-{peer} permit 20', 'exit']
    elif leaf:
        lines += _leaf_out_map(name, leaves)
    lines += [f'router bgp {asn}', f' bgp router-id {lo}', ' no bgp default ipv4-unicast',
              ' neighbor fabric peer-group', ' neighbor fabric remote-as external',
              ' neighbor fabric capability extended-nexthop']
    lines += [f' neighbor eth-{peer} interface peer-group fabric' for peer in plane_peers(name, leaves, spines)]
    mrai = os.environ.get('CAPSTONE_MRAI')
    if mrai and (leaf or os.environ.get('CAPSTONE_MRAI_ROLE', 'all') == 'all'):
        # Research option: minimum route advertisement interval. Changes to a route while its update is
        # held are merged, and a route advertised then withdrawn inside the interval is never sent.
        lines += [f' neighbor fabric advertisement-interval {int(mrai)}']
    if leaf and os.environ.get('CAPSTONE_SENDER_LOOP') == '1':
        # Research option: a leaf does not send a spine routes that already passed through the spines' AS.
        # Spines share one AS, so without it every leaf echoes each spine's routes to every other spine,
        # which parses and drops them: a spine receives about 4 x (1 + (leaves-1) x (spines-1)) routes per move.
        lines += [' neighbor fabric sender-as-path-loop-detection']
    for peer in rs_peers:
        lines += [f' neighbor {peer} remote-as external', f' neighbor {peer} ebgp-multihop 4',
                  f' neighbor {peer} update-source lo']
        if os.environ.get('CAPSTONE_SENDER_LOOP') == '1':
            # Leaf side: no echo of A1's routes to A2. Anchor side: no leaf's own routes sent back to it.
            lines += [f' neighbor {peer} sender-as-path-loop-detection']
    # One plane: the original route targets. Several planes: each plane gets its own, so a
    # route that ever leaked into another plane would still not be imported there.
    planes = plane_count(leaves)
    tag = (lambda vni: f'{vni}:{vni}') if planes == 1 else (
        lambda vni: f'{vni}:{(leaves[name] if leaf else {}).get("plane", 0) + 1}')
    if bmp:
        lines += [' bmp targets capstone', '  bmp listener 127.0.0.1 port 11019',
                  '  bmp monitor l2vpn evpn loc-rib'] + (['  bmp mirror'] if mirror else []) + [' exit']
        if mirror:
            # FRR's default is unbounded; a stalled collector would then grow bgpd's
            # memory. Past the limit FRR drops old copies and reports the loss.
            lines.append(f' bmp mirror buffer-limit {MIRROR_BUFFER_BYTES}')
    lines += [' address-family ipv4 unicast', f'  network {lo}/32', '  neighbor fabric activate',
              ' exit-address-family', ' address-family l2vpn evpn']

    overlay = int(os.environ.get('CAPSTONE_OVERLAY_SPINES') or 0)
    if rs:
        # Route-server mode: EVPN only between robot leaves and anchors; spines carry none.
        for peer, g in rs_peers.items():
            lines += [f'  neighbor {peer} activate']
            if robot_leaf and (groups > 1 or drop_mac_only()):
                lines += [f'  neighbor {peer} route-map OUT{g} out']
            elif not robot_leaf:
                # Pass routes on with the originating leaf's VTEP as next hop, never the anchor's.
                lines += [f'  neighbor {peer} attribute-unchanged next-hop']
                by_lo = {spec['lo']: n for n, spec in leaves.items()}
                near = floor_neighbours(leaves)
                if not pod_planes():
                    lines += [f'  neighbor {peer} route-map {"NEAR-" + by_lo[peer] if by_lo[peer] in near else "ANCHORS-ONLY"} out']
    elif leaf and overlay:
        # Research option: EVPN sessions to the first N spines only (route-server style); the
        # underlay still uses every spine. A leaf then gets N copies of a route, not one per spine.
        lines += [f'  neighbor eth-{peer} activate' for peer in sorted(spines, key=lambda s: int(s[5:]))[:overlay]]
    else:
        lines += ['  neighbor fabric activate']
    lines += filter_out
    if leaf and not rs and drop_mac_only():
        lines += ['  neighbor fabric route-map OUT0 out']
    if leaf:
        vni = leaves[name]['l2vni']
        # Research option: one RD for the VNI on every leaf, so a host's MAC/IP route is the same
        # NLRI wherever it is: the new leaf's advertisement replaces the old one at each spine.
        rd = f'65000:{vni}' if os.environ.get('CAPSTONE_SHARED_RD') == '1' else f'{lo}:{vni}'
        lines += ['  advertise-all-vni']
        for vni in (robot_vnis(leaves[name]) or [vni]) + bridged_vnis(leaves[name]):
            rd = f'65000:{vni}' if os.environ.get('CAPSTONE_SHARED_RD') == '1' else f'{lo}:{vni}'
            lines += [f'  vni {vni}', f'   rd {rd}',
                      f'   route-target import {tag(vni)}', f'   route-target export {tag(vni)}']
            if name in floor_neighbours(leaves):
                lines += [f'   route-target export {floor_rt(vni, name)}']
            lines += ['  exit-vni']
        freeze = os.environ.get('CAPSTONE_DAD_FREEZE')
        if os.environ.get('CAPSTONE_DAD_OFF') == '1':
            # Duplicate-address detection off entirely (FRR enables it by default: 5 moves in 180 s).
            lines += ['  no dup-addr-detection']
        elif os.environ.get('CAPSTONE_DAD_MOVES') and not freeze:
            # Research option: duplicate-address detection kept, with a higher move limit for robots that roam.
            lines += ['  dup-addr-detection max-moves {} time {}'.format(
                          os.environ['CAPSTONE_DAD_MOVES'], os.environ.get('CAPSTONE_DAD_TIME', '180'))]
        elif freeze:
            # After advertise-all-vni, which these commands require.
            # Duplicate-address detection with freeze: a flagged MAC/IP is held for
            # this many seconds ('permanent' holds it until cleared by hand).
            lines += ['  dup-addr-detection max-moves {} time {}'.format(
                          os.environ.get('CAPSTONE_DAD_MOVES', '5'), os.environ.get('CAPSTONE_DAD_TIME', '180')),
                      '  dup-addr-detection freeze ' + freeze]
    lines += [' exit-address-family', '!']
    if leaf:
        is_anchor = any(name in names for names in anchors.values())
        lines += [f'router bgp {asn} vrf VRF500', f' bgp router-id {lo}']
        if is_anchor and os.environ.get('CAPSTONE_EVPN_NEWEST') == '1':
            # Research option (patched bgpd): between host routes that two leaves advertise for one robot,
            # install only one: the higher MAC mobility sequence number, else the one received last.
            lines += [' bgp bestpath evpn-newest']
        lines += [
                  ' address-family ipv4 unicast', '  redistribute connected', ' exit-address-family',
                  ' address-family l2vpn evpn', f'  rd {lo}:500', f'  route-target import {tag(500)}',
                  f'  route-target export {tag(500)}', '  advertise ipv4 unicast', ' exit-address-family', '!']
    return '\n'.join(lines) + '\n'


def mobile_homes(leaves):
    """Original attachment for each robot sharing the mobile L2VNI."""
    return {host: leaf for leaf, spec in leaves.items() if spec['l2vni'] == 1000
            for host in spec['hosts']}
