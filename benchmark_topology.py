"""Generate repeatable robot populations without changing checked-in configs."""
from ipaddress import IPv4Address
import math


def leaves_for(settings):
    leaves = {}
    for number in range(1, settings.leaves + 2):
        controller = number == settings.leaves + 1
        leaves[f'leaf{number}'] = dict(lo=f'10.0.0.{number}', l2vni=2000 if controller else 1000,
            l2br='br2000' if controller else 'br1000',
            svi='20.0.0.1/24' if controller else '45.0.0.1/16',
            gw='20.0.0.1' if controller else '45.0.0.1', hosts={})
    for index in range(settings.robots):
        number = index + 1
        ip = str(IPv4Address(int(IPv4Address('45.0.1.0')) + number))
        mac = '02:00:00:' + ':'.join(f'{v:02x}' for v in number.to_bytes(3, 'big'))
        leaves[f'leaf{index % settings.leaves + 1}']['hosts'][f'robot{number}'] = (ip + '/16', mac)
    leaves[f'leaf{settings.leaves+1}']['hosts']['controller'] = ('20.0.0.51/24', '00:00:00:00:00:51')
    return leaves


def neighbor_stale_seconds(settings):
    """Keep idle robots' neighbors for the whole run, plus setup and teardown.

    Once the host-wide neighbor table reaches gc_thresh1, Linux removes entries
    unused for gc_stale_time, and Zebra then withdraws their MAC+IP routes.
    Capped so that the kernel's conversion to jiffies cannot overflow.
    """
    return min(2000000, math.ceil(settings.cycles * settings.interval + settings.recovery) + 3600)


def router_config(name, leaves, spines, bmp=False):
    leaf = name in leaves
    lo = leaves[name]['lo'] if leaf else spines[name]
    asn = 65010 + int(name[4:]) if leaf else 65000
    lines = ['frr defaults datacenter', f'hostname {name}', 'log timestamp precision 6',
             'no log commands', 'interface lo', f' ip address {lo}/32', '!']
    if leaf:
        lines += ['vrf VRF500', ' vni 500', 'exit-vrf']
    lines += [f'router bgp {asn}', f' bgp router-id {lo}', ' no bgp default ipv4-unicast',
              ' neighbor fabric peer-group', ' neighbor fabric remote-as external',
              ' neighbor fabric capability extended-nexthop']
    lines += [f' neighbor eth-{peer} interface peer-group fabric' for peer in (spines if leaf else leaves)]
    if bmp:
        lines += [' bmp targets capstone', '  bmp listener 127.0.0.1 port 11019',
                  '  bmp monitor l2vpn evpn loc-rib', ' exit']
    lines += [' address-family ipv4 unicast', f'  network {lo}/32', '  neighbor fabric activate',
              ' exit-address-family', ' address-family l2vpn evpn', '  neighbor fabric activate']
    if leaf:
        vni = leaves[name]['l2vni']
        lines += ['  advertise-all-vni', f'  vni {vni}', f'   rd {lo}:{vni}',
                  f'   route-target import {vni}:{vni}', f'   route-target export {vni}:{vni}', '  exit-vni']
    lines += [' exit-address-family', '!']
    if leaf:
        lines += [f'router bgp {asn} vrf VRF500', f' bgp router-id {lo}',
                  ' address-family ipv4 unicast', '  redistribute connected', ' exit-address-family',
                  ' address-family l2vpn evpn', f'  rd {lo}:500', '  route-target import 500:500',
                  '  route-target export 500:500', '  advertise ipv4 unicast', ' exit-address-family', '!']
    return '\n'.join(lines) + '\n'


def mobile_homes(leaves):
    """Original attachment for each robot sharing the mobile L2VNI."""
    return {host: leaf for leaf, spec in leaves.items() if spec['l2vni'] == 1000
            for host in spec['hosts']}
