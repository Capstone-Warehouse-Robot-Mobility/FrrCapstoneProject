"""Audit of every router's BGP tables after an injected-churn scenario.

Reads the JSON files written by injected_churn.bgp_dump() and checks, for every
injected host, that bgpd on every router holds exactly the routes it should:

  spine        one path per route, from the host's leaf, and no route from any other leaf
  home leaf    its own (local) MAC and MAC+IP routes, and no remote route for the host
  other leaf   one path per spine session, from the host's leaf only, in the global table,
               the right VTEP in the VNI table, and a tenant-VRF host route to that VTEP only
  everywhere   the same MAC mobility sequence number
  bgpd/zebra   zebra's remote MACs, neighbors and VRF routes match bgpd's best paths

Usage: python3 bgp_audit.py <bgpdump dir>
"""
import json
import re
import sys
from pathlib import Path

MAC_PREFIX = '02:42:00:'
KEY = re.compile(r'\[2\]:\[\d+\]:\[48\]:\[([0-9a-f:]+)\](?::\[(\d+)\]:\[([0-9a-f.:]+)\])?')
VTEPS = {'leaf1': '10.0.0.1', 'leaf2': '10.0.0.2', 'leaf3': '10.0.0.3', 'leaf4': '10.0.0.4', 'leaf5': '10.0.0.5'}


def host(i):
    return MAC_PREFIX + '{:02x}:{:02x}:01'.format(i >> 8, i & 255), '45.{}.{}.{}'.format(1 + i // 62500, (i % 62500) // 250, i % 250 + 1)


def _load(path):
    try:
        path = Path(path)
        if not path.exists() and path.with_name(path.name + '.gz').exists():
            import gzip  # old dumps are kept compressed to save disk
            return json.loads(gzip.decompress(path.with_name(path.name + '.gz').read_bytes()) or b'{}')
        return json.loads(path.read_text() or '{}')
    except (OSError, ValueError):
        return None


def _paths(route):
    out = []
    for p in route.get('paths', []) if isinstance(route, dict) else route:
        out += p if isinstance(p, list) else [p]
    return out


def _nh(path):
    hops = path.get('nexthops') or [{}]
    return hops[0].get('ip')


def _local(path):
    return path.get('weight') == 32768 or path.get('peerId') == '(unspec)'


def _seq(path):
    m = re.search(r'MM:(\d+)', (path.get('extendedCommunity') or {}).get('string', ''))
    return int(m.group(1)) if m else 0


def audit(path, vteps=None, limit=3):
    path = Path(path)
    vteps = dict(VTEPS, **(vteps or {}))
    placement = {int(i): leaf for i, leaf in _load(path / 'placement.json').items()}
    by_mac = {host(i)[0]: i for i in placement}
    by_ip = {host(i)[1]: i for i in placement}
    routers = sorted({f.name.split('.')[0] for f in path.glob('*.evpn.json*')})
    counts, examples = {}, {}

    def bad(check, router, i, **info):
        counts.setdefault(check, {}).setdefault(router, 0)
        counts[check][router] += 1
        if len(examples.setdefault(check, [])) < limit:
            examples[check].append(dict(router=router, host=i, mac=host(i)[0], ip=host(i)[1], home=placement[i], **info))

    seqs = {}  # host -> {(router, kind): seq}
    for name in routers:
        evpn = _load(path / (name + '.evpn.json'))
        summary = _load(path / (name + '.summary.json')) or {}
        if evpn is None:
            counts.setdefault('no_answer_from_bgpd', {})[name] = 1
            continue
        sessions = sum(1 for p in (summary.get('peers') or {}).values() if p.get('state') == 'Established')
        if sessions != len(summary.get('peers') or {}):
            counts.setdefault('session_not_established', {})[name] = len(summary.get('peers') or {}) - sessions
        # (host, has ip) -> {rd: [paths]}
        table = {}
        for rd, routes in evpn.items():
            if not isinstance(routes, dict):
                continue
            for key, route in routes.items():
                m = KEY.match(key)
                if m and m.group(1) in by_mac:
                    table.setdefault((by_mac[m.group(1)], bool(m.group(3))), {})[rd] = _paths(route)
        is_leaf = name.startswith('leaf')
        for i, home in placement.items():
            home_rd = vteps[home] + ':1000'
            for with_ip in (False, True):
                kind = 'mac+ip' if with_ip else 'mac'
                rds = table.get((i, with_ip), {})
                paths = rds.get(home_rd)
                for rd, other in rds.items():
                    if rd != home_rd:
                        own = is_leaf and rd == vteps[name] + ':1000'
                        bad('stale_route_still_originated_here' if own else 'stale_route_from_old_leaf', name, i, kind=kind, rd=rd,
                            paths=[dict(nexthop=_nh(p), peer=p.get('peerId'), seq=_seq(p), best=p.get('bestpath', False)) for p in other])
                if not paths:
                    bad('route_missing', name, i, kind=kind, expected_rd=home_rd, other_rds=sorted(rds))
                    continue
                seqs.setdefault(i, {})[(name, kind)] = _seq(paths[0])
                if any(_nh(p) != vteps[home] for p in paths):
                    bad('wrong_next_hop', name, i, kind=kind, nexthops=[_nh(p) for p in paths])
                if not any(p.get('bestpath') for p in paths):
                    bad('no_best_path', name, i, kind=kind, paths=[dict(peer=p.get('peerId'), valid=p.get('valid')) for p in paths])
                if name == home:
                    if not any(_local(p) for p in paths):
                        bad('home_route_not_local', name, i, kind=kind)
                    if len(paths) != 1:
                        bad('home_route_extra_paths', name, i, kind=kind, peers=[p.get('peerId') for p in paths])
                else:
                    want = sessions if is_leaf else 1
                    if len(paths) != want:
                        bad('path_count', name, i, kind=kind, paths=len(paths), expected=want, peers=[p.get('peerId') for p in paths])
        if not is_leaf:
            continue
        # VNI table, tenant VRF, and what zebra holds.
        vni_mac = {}
        for key, route in (_load(path / (name + '.vnimac.json')) or {}).items():
            m = KEY.match(key)
            if m and m.group(1) in by_mac and not m.group(3):
                vni_mac[by_mac[m.group(1)]] = _paths(route)
        vni_ip = {}
        for key, route in (_load(path / (name + '.vni.json')) or {}).items():
            m = KEY.match(key)
            if m and m.group(3) in by_ip:
                vni_ip[by_ip[m.group(3)]] = _paths(route)
        vrf = {k[:-3]: v for k, v in ((_load(path / (name + '.vrf.json')) or {}).get('routes') or {}).items() if k.endswith('/32')}
        zmac = (_load(path / (name + '.zmac.json')) or {}).get('macs') or {}
        zarp = _load(path / (name + '.zarp.json')) or {}
        zroute = _load(path / (name + '.zroute.json')) or {}
        has_vni = bool(zmac) or bool(vni_ip)
        for i, home in placement.items():
            mac, ip = host(i)
            v = vteps[home]
            best = lambda paths: next((p for p in paths or [] if p.get('bestpath')), None)
            if has_vni and name != home:
                for label, tab in (('mac', vni_mac), ('mac+ip', vni_ip)):
                    if label == 'mac' and not vni_mac:
                        continue
                    b = best(tab.get(i))
                    if b is None:
                        bad('vni_table_no_best_route', name, i, kind=label, paths=len(tab.get(i) or []))
                    elif _nh(b) != v:
                        bad('vni_table_wrong_vtep', name, i, kind=label, nexthop=_nh(b), seq=_seq(b))
                z = zmac.get(mac)
                b = best(vni_mac.get(i)) if vni_mac else None
                if z is None or z.get('type') != 'remote':
                    bad('zebra_mac_not_remote', name, i, zebra=z, bgp_best=_nh(b) if b else None)
                elif z.get('remoteVtep') != v:
                    bad('zebra_mac_wrong_vtep', name, i, zebra=z.get('remoteVtep'), bgp_best=_nh(b) if b else None)
                z = zarp.get(ip) if isinstance(zarp.get(ip), dict) else None
                b = best(vni_ip.get(i))
                if z is None or z.get('type') != 'remote':
                    bad('zebra_neigh_not_remote', name, i, zebra=z, bgp_best=_nh(b) if b else None)
                elif z.get('remoteVtep') != v:
                    bad('zebra_neigh_wrong_vtep', name, i, zebra=z.get('remoteVtep'), bgp_best=_nh(b) if b else None)
            if has_vni and name == home:
                z = zmac.get(mac)
                if z is None or z.get('type') != 'local':
                    bad('zebra_mac_not_local_at_home', name, i, zebra=z)
            paths = vrf.get(ip) or []
            hops = sorted({_nh(p) for p in paths})
            if name == home:
                if any(not _local(p) for p in paths):
                    bad('vrf_remote_path_for_local_host', name, i, nexthops=hops)
            else:
                if not paths:
                    bad('vrf_route_missing', name, i)
                elif hops != [v]:
                    bad('vrf_route_wrong_vtep', name, i, nexthops=hops, expected=v)
                rib = zroute.get(ip + '/32')
                rib_hops = sorted({h.get('ip') for r in rib or [] for h in r.get('nexthops', [])})
                if not rib:
                    bad('rib_route_missing', name, i, bgp_vrf=hops)
                elif rib_hops != [v]:
                    bad('rib_route_wrong_vtep', name, i, rib=rib_hops, bgp_vrf=hops, expected=v)
            if name == home and zroute.get(ip + '/32'):
                bad('rib_remote_route_for_local_host', name, i,
                    rib=sorted({h.get('ip') for r in zroute[ip + '/32'] for h in r.get('nexthops', [])}))
    for i, seen in seqs.items():
        if len(set(seen.values())) > 1:
            bad('sequence_differs_between_routers', 'fabric', i, seqs={'{} {}'.format(*k): s for k, s in sorted(seen.items())})
    return dict(problems=sum(sum(v.values()) for v in counts.values()), counts=counts, examples=examples,
                hosts=len(placement), routers=routers)


if __name__ == '__main__':
    result = audit(sys.argv[1])
    print('hosts', result['hosts'], 'routers', result['routers'], 'problems', result['problems'])
    for check, per in result['counts'].items():
        print('  {:36s} {}'.format(check, per))
    for check, rows in result['examples'].items():
        for row in rows[:int(sys.argv[2]) if len(sys.argv) > 2 else 1]:
            print('  e.g.', check, json.dumps(row)[:600])
