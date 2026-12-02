#!/usr/bin/env python
# SPDX-License-Identifier: ISC

#
# test_evpn_capstone.py
# Part of NetDEF Topology Tests
#
# Copyright (c) 2026 by the FRR Capstone Program
#

"""
test_evpn_capstone.py: Bring-up test for the Capstone EVPN fabric.

The topology matches project_topology.pdf:

  * spine1, spine2           - eBGP underlay, EVPN transit (AS 65000)
  * leaf1 .. leaf4           - VTEPs, L2VNI 1000 (subnet 45.0.0.0/24, SVI 45.0.0.1)
  * leaf5                    - VTEP, L2VNI 2000 (SVI 20.0.0.1), hosts the Controller
  * all leaves               - L3VNI 500 in tenant VRF500 (symmetric IRB)
  * host11/host12 .. host41/host42 - dual hosts behind leaf1..leaf4
  * Controller               - behind leaf5

The underlay runs eBGP-unnumbered between each leaf and both spines. EVPN is
carried over the same sessions with explicit route-targets so that routes
import correctly across the different leaf ASNs.

This test validates that the fabric comes up:
  * every FRR process starts,
  * the eBGP underlay sessions reach Established,
  * the L2VPN EVPN sessions reach Established, and
  * every leaf has learned its L2VNI and the L3VNI (500).

It then moves the eight L2VNI 1000 hosts to the next leaf (leaf1 -> leaf2 ->
leaf3 -> leaf4 -> leaf1). leaf5 is not part of the ring because it serves a
different L2VNI and subnet.

The visualizer's button can also drive the moves, choosing how many moves to
make and the interval between them. It starts this test with
MOBILITY_RUN_ONCE set, which makes the test run that one request and finish. Set
MOBILITY_HOLD_SECONDS by hand to keep the topology up for several requests.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import random
import threading
import time
import urllib.error
import urllib.request

import pytest

# Save the Current Working Directory to find configuration files.
CWD = os.path.dirname(os.path.realpath(__file__))
sys.path.append(os.path.join(CWD, "../"))
sys.path.append(CWD)
import capstone_paths  # noqa: E402,F401  (lab/, collectors/, scenarios/ ... on sys.path)

# pylint: disable=C0413
# Import topogen and topotest helpers
from lib import topotest
from lib.topogen import Topogen, get_topogen
from lib.topolog import logger
from move_hosts import in_parallel, move_hosts_to_next_leaf
from evpn_monitor import EvpnMonitor
from experiment import BMP_PROFILES, Experiment, bmp_mirror_enabled, run_schedule
from mobility_io import MobilityIO
from announce import announce
from benchmark_topology import (anchor_groups, floor_neighbours, pod_planes, bridged_vnis, dataplane_learn, anchor_leaves, anchor_route_server, anchor_sets, anchor_scoping, robot_vnis, check_scenarios_for_planes, isolation_errors, leaves_for, mobile_homes,
                                neighbor_stale_seconds, park_port_disable_commands, park_port_up_commands, plane_count,
                                plane_peers, ports_not_enabled, router_config, spine_plane)
from bgp_capture import Capture, analyze_captures

EXPERIMENT = Experiment.parse(json.loads(os.environ['CAPSTONE_EXPERIMENT'])) if os.environ.get('CAPSTONE_EXPERIMENT') else None

pytestmark = [pytest.mark.bgpd, pytest.mark.evpn]

# Shared anycast gateway MAC used by every SVI.
ANYCAST_MAC = "00:00:5e:00:01:01"

# A run ends once no router's Loc-RIB has changed for this long after the last move.
SETTLE_QUIET_SECONDS = 5.0
# How long a leaf may stay in BMP initial sync before its capture is reconnected.
BMP_SYNC_RETRY_SECONDS = 10.0

# Spine count comes from the experiment; the default fabric has two spines.
SPINES = {"spine{}".format(i): "10.0.0.{}".format(100 + i)
          for i in range(1, (EXPERIMENT.spines if EXPERIMENT else 2) + 1)}

# Per-leaf description. "hosts" maps host name -> (ip/prefix, mac).
LEAVES = {
    "leaf1": {
        "lo": "10.0.0.1",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": {
            "host11": ("45.0.0.11/24", "00:00:00:00:00:11"),
            "host12": ("45.0.0.12/24", "00:00:00:00:00:12"),
        },
        "gw": "45.0.0.1",
    },
    "leaf2": {
        "lo": "10.0.0.2",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": {
            "host21": ("45.0.0.21/24", "00:00:00:00:00:21"),
            "host22": ("45.0.0.22/24", "00:00:00:00:00:22"),
        },
        "gw": "45.0.0.1",
    },
    "leaf3": {
        "lo": "10.0.0.3",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": {
            "host31": ("45.0.0.31/24", "00:00:00:00:00:31"),
            "host32": ("45.0.0.32/24", "00:00:00:00:00:32"),
        },
        "gw": "45.0.0.1",
    },
    "leaf4": {
        "lo": "10.0.0.4",
        "l2vni": 1000,
        "l2br": "br1000",
        "svi": "45.0.0.1/24",
        "hosts": {
            "host41": ("45.0.0.41/24", "00:00:00:00:00:41"),
            "host42": ("45.0.0.42/24", "00:00:00:00:00:42"),
        },
        "gw": "45.0.0.1",
    },
    "leaf5": {
        "lo": "10.0.0.5",
        "l2vni": 2000,
        "l2br": "br2000",
        "svi": "20.0.0.1/24",
        "hosts": {
            "controller": ("20.0.0.51/24", "00:00:00:00:00:51"),
        },
        "gw": "20.0.0.1",
    },
}

L3VNI = 500
if EXPERIMENT:
    LEAVES = leaves_for(EXPERIMENT)
L3BR = "br500"
TENANT_VRF = "VRF500"
# Multi-plane EVPN (Experiment.planes): independent EVPN fabrics; 1 everywhere else.
PLANES = plane_count(LEAVES)

VISUALIZER_URL = os.environ.get("VISUALIZER_URL", "http://127.0.0.1:5000")

ENABLE_LIVE_ROUTE_GRAPH = (
    os.environ.get("ENABLE_LIVE_ROUTE_GRAPH", "false").lower() == "true" and not EXPERIMENT
)
ROUTE_SAMPLE_INTERVAL = max(
    0.5, float(os.environ.get("ROUTE_SAMPLE_INTERVAL_SECONDS", "1.0"))
)
_sampler_stop = threading.Event()
_monitor = None

MOBILE_L2VNI = 1000
MOBILE_L2BR = "br1000"
MOBILE_GW = "45.0.0.1"
CONTROLLER_IP = "20.0.0.51"
MOBILITY_HOLD_SECONDS = float(os.environ.get("MOBILITY_HOLD_SECONDS", "0"))
MOBILITY_RUN_ONCE = os.environ.get("MOBILITY_RUN_ONCE", "false").lower() == "true"


def _viz_post(event):
    "Best-effort POST of one event to the visualizer; return False if unreachable."
    req = urllib.request.Request(
        VISUALIZER_URL + "/event",
        data=json.dumps(event).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=1).close()
        return True
    except (urllib.error.URLError, OSError):
        return False


def _viz_take_move_request():
    "Return the move request queued by the visualizer's button, or None."
    try:
        with urllib.request.urlopen(
            VISUALIZER_URL + "/mobility/next", timeout=1
        ) as response:
            return json.load(response)["move"]
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return None


def _viz_mobility_status(state, detail):
    "Tell the visualizer page what the move button is doing."
    _viz_post({"action": "MOBILITY_STATUS", "state": state, "detail": detail})


def _viz_publish_moves(moves):
    "Redraw moved hosts: drop every old link before adding any new one."
    for host, (old_leaf, _) in moves.items():
        _viz_post({"action": "DEL_LINK", "source": old_leaf, "target": host})
    for host, (_, new_leaf) in moves.items():
        _viz_post({"action": "ADD_LINK", "source": new_leaf, "target": host})


def _viz_publish_topology():
    "Send the fabric nodes and links to the visualizer, if it is running."
    if not _viz_post({"action": "RESET"}):
        logger.info("Visualizer not reachable at %s, skipping", VISUALIZER_URL)
        return False

    # "plane" lets the page group each plane's spines and leaves (always 0 with one plane).
    for spine in SPINES:
        _viz_post({"action": "ADD_NODE", "id": spine, "type": "spine",
                   "plane": spine_plane(spine, len(SPINES), PLANES)})
    for leaf, spec in LEAVES.items():
        _viz_post({"action": "ADD_NODE", "id": leaf, "type": "vtep", "plane": spec.get("plane", 0)})
        for host in spec["hosts"]:
            _viz_post({"action": "ADD_NODE", "id": host, "type": "host"})

    for spine in SPINES:
        for leaf in plane_peers(spine, LEAVES, SPINES):
            _viz_post({"action": "ADD_LINK", "source": spine, "target": leaf})
    for leaf, spec in LEAVES.items():
        for host in list(spec["hosts"]) + spec.get("legs", []):  # legs: the controller's link into each other plane
            _viz_post({"action": "ADD_LINK", "source": leaf, "target": host})
    return True


def _viz_publish_configs(tgen):
    "Send each node's configuration so the visualizer can show it on click."
    for rname, router in tgen.routers().items():
        _viz_post(
            {
                "action": "NODE_CONFIG",
                "id": rname,
                "config": router.vtysh_cmd("show running-config"),
            }
        )
    host_cmd = "ip -br addr; ip -br link; ip route"
    for spec in LEAVES.values():
        for host in spec["hosts"]:
            _viz_post(
                {
                    "action": "NODE_CONFIG",
                    "id": host,
                    "config": tgen.net[host].cmd(host_cmd),
                }
            )


def _leaf_route_counts(router):
    "Return RT-2, all-EVPN and received-prefix counts for one leaf."
    macip = router.vtysh_cmd(
        "show bgp l2vpn evpn route type macip json", isjson=True
    )
    evpn = router.vtysh_cmd("show bgp l2vpn evpn route json", isjson=True)
    summary = router.vtysh_cmd("show bgp l2vpn evpn summary json", isjson=True)
    pfx_rcvd = sum(
        int(peer.get("pfxRcd", 0)) for peer in summary.get("peers", {}).values()
    )
    return {
        "macip": int(macip.get("numPrefix", 0)),
        "evpn": int(evpn.get("numPrefix", 0)),
        "pfx_rcvd": pfx_rcvd,
    }


def _route_sampler(tgen):
    "Periodically send per-leaf BGP EVPN route counts to the visualizer."
    if not _viz_post({"action": "ROUTE_SAMPLE_RESET"}):
        return

    metrics = ("macip", "evpn", "pfx_rcvd")
    while not _sampler_stop.wait(ROUTE_SAMPLE_INTERVAL):
        sample = {m: {"total": 0, "per_router": {}} for m in metrics}
        for leaf in LEAVES:
            try:
                counts = _leaf_route_counts(tgen.gears[leaf])
            except Exception:  # pylint: disable=broad-except
                # Router may be starting or stopping; skip it this round.
                continue
            for m in metrics:
                sample[m]["per_router"][leaf] = counts[m]
                sample[m]["total"] += counts[m]

        event = {
                "action": "ROUTE_SAMPLE",
                "ts": time.strftime("%H:%M:%S"),
                "metrics": sample,
            }
        _viz_post(event)
        if _monitor:
            _monitor.route_sample(event)


def build_topo(tgen):
    "Build the Capstone EVPN fabric."

    for spine in SPINES:
        tgen.add_router(spine)
    for leaf in LEAVES:
        tgen.add_router(leaf)

    # Spine-leaf mesh: every leaf to every spine of its plane (all spines with one plane).
    # Use direct point-to-point links so the auto-generated switch interface
    # names do not exceed the 15-character Linux interface name limit.
    for spine in SPINES:
        for leaf in plane_peers(spine, LEAVES, SPINES):
            tgen.add_link(
                tgen.gears[spine],
                tgen.gears[leaf],
                "eth-{}".format(leaf),
                "eth-{}".format(spine),
            )

    # Hosts hang off their leaf access ports.
    for leaf, spec in LEAVES.items():
        for host in spec["hosts"]:
            ip = spec["hosts"][host][0]
            tgen.add_host(host, ip, "via {}".format(spec["gw"]))
            if EXPERIMENT and EXPERIMENT.mobility == 'prewired' and spec['l2vni'] == 1000:
                # One isolated access bridge per robot; eth0 never changes.
                access = 'acc' + host.removeprefix('robot')
                switch = tgen.add_switch(access)
                tgen.add_link(tgen.gears[host], switch, 'eth0', access + '-h')
                for target, target_spec in LEAVES.items():
                    if target_spec['l2vni'] == 1000:
                        tgen.add_link(switch, tgen.gears[target],
                                      access + '-l' + target.removeprefix('leaf'), 'eth-' + host)
            else:
                tgen.add_link(tgen.gears[host], tgen.gears[leaf], 'eth0', 'eth-' + host)
    # Multi-plane: the controller gets one more interface per plane (eth1, eth2, ...).
    for leaf, spec in LEAVES.items():
        for host in spec.get('legs', []):
            tgen.add_link(tgen.gears[host], tgen.gears[leaf], 'eth{}'.format(spec['plane']), 'eth-' + host)


def _setup_leaf_dataplane(tgen, leaf, spec):
    "Create VRF, L3VNI, L2VNI, SVI and enslave access ports on a leaf."
    node = tgen.net[leaf]
    lo = spec["lo"]
    l2vni = spec["l2vni"]
    l2br = spec["l2br"]

    node.cmd_raises(
        """
ip link add {vrf} type vrf table {l3vni}
ip link set {vrf} up

ip link add {l3br} type bridge stp_state 0
ip link set {l3br} master {vrf}
ip link set {l3br} up
ip link add vni{l3vni} type vxlan id {l3vni} dstport 4789 local {lo} nolearning
ip link set vni{l3vni} master {l3br}
ip link set vni{l3vni} up

ip link add {l2br} type bridge stp_state 0
ip link set {l2br} address {mac}
ip link set {l2br} master {vrf}
ip address add {svi} dev {l2br}
ip link set {l2br} up
ip link add vni{l2vni} type vxlan id {l2vni} dstport 4789 local {lo} nolearning
ip link set vni{l2vni} master {l2br}
ip link set vni{l2vni} up
""".format(
            vrf=TENANT_VRF,
            l3vni=L3VNI,
            l3br=L3BR,
            l2vni=l2vni,
            l2br=l2br,
            lo=lo,
            svi=spec["svi"],
            mac=ANYCAST_MAC,
        )
    )

    # Anchor groups: one more robot VLAN/VNI per group (group g: VNI 1000+g, bridge br1000+g).
    for vni in robot_vnis(spec)[1:]:
        group = vni - 1000
        node.cmd_raises('\n'.join([
            f'ip link add br{vni} type bridge stp_state 0', f'ip link set br{vni} address {ANYCAST_MAC}',
            f'ip link set br{vni} master {TENANT_VRF}', f'ip address add {45 + group}.0.0.1/16 dev br{vni}',
            f'ip link set br{vni} up',
            f'ip link add vni{vni} type vxlan id {vni} dstport 4789 local {lo} nolearning',
            f'ip link set vni{vni} master br{vni}', f'ip link set vni{vni} up']))
    for vni in bridged_vnis(spec):
        # Bridged controller: the anchor carries its group's robot VNI as plain layer 2 (no SVI, no VRF).
        node.cmd_raises('\n'.join([
            f'ip link add br{vni} type bridge stp_state 0', f'ip link set br{vni} up',
            f'ip link add vni{vni} type vxlan id {vni} dstport 4789 local {lo} '
            + ('learning' if dataplane_learn() else 'nolearning'),
            f'ip link set vni{vni} master br{vni}', f'ip link set vni{vni} up']))
    for vni in robot_vnis(spec) or [l2vni]:
        bridge = l2br if vni == l2vni else f'br{vni}'
        if EXPERIMENT:
            node.cmd_raises(f'sysctl -w net.ipv4.neigh.{bridge}.gc_stale_time={neighbor_stale_seconds(EXPERIMENT)}')
        if os.environ.get('CAPSTONE_NEIGH_SUPPRESS') == '1':
            # ARP/ND suppression, as most EVPN deployments run it: the leaf answers
            # ARP for remote hosts from its neighbor table instead of flooding.
            node.cmd_raises(f'bridge link set dev vni{vni} neigh_suppress on')

    homes = mobile_homes(LEAVES)
    prewired = EXPERIMENT and EXPERIMENT.mobility == 'prewired' and spec['l2vni'] == 1000
    access_hosts = homes if prewired else list(spec['hosts']) + spec.get('legs', [])
    commands = []
    # Moves toggle forwarding, keeping the link up (see MobilityIO.move).
    parked = [f'eth-{host}' for host in access_hosts if prewired and homes[host] != leaf]
    for host in access_hosts:
        port = f'eth-{host}'
        commands.append(f'ip link set dev {port} master {l2br}')
        commands += park_port_up_commands(port) if port in parked else [f'ip link set dev {port} up']
    if commands:
        # A shell batch otherwise reports only its last command's status.
        node.cmd_raises('\n'.join(['set -e'] + commands))
    if parked:
        until = time.monotonic() + 30
        while True:
            waiting = ports_not_enabled(json.loads(node.cmd_raises('bridge -d -j link show')), parked)
            if not waiting:
                break
            if time.monotonic() >= until:
                raise RuntimeError(f'{len(waiting)} access ports on {leaf} did not come up; first: {waiting[:3]}')
            time.sleep(.05)
        node.cmd_raises('\n'.join(['set -e'] + [c for port in parked for c in park_port_disable_commands(port)]))


def _setup_controller_legs(tgen):
    """Multi-plane: give the controller the same address on its leg into each other plane, and
    reach that plane's robots through it (a /32 per robot: every plane uses 45.0.0.0/16).
    Plane 0's robots keep using eth0 and the default route, as with one plane."""
    for leaf, spec in LEAVES.items():
        for host in spec.get('legs', []):
            plane = spec['plane']
            ip, mac = next(s['hosts'][host] for s in LEAVES.values() if host in s['hosts'])
            dev = 'eth{}'.format(plane)
            commands = ['ip address add {} dev {}'.format(ip, dev), 'ip link set dev {} address {}'.format(dev, mac),
                        'ip link set dev {} up'.format(dev)]
            commands += ['ip route replace {}/32 via {} dev {}'.format(addr.split('/')[0], spec['gw'], dev)
                         for other in LEAVES.values() if other['l2vni'] == MOBILE_L2VNI and other.get('plane', 0) == plane
                         for addr, _ in other['hosts'].values()]
            tgen.net[host].cmd_raises('\n'.join(['set -e'] + commands))


def _plane_ring(leaf):
    "The robot leaves of `leaf`'s plane, in ring order: where a robot on `leaf` may move."
    plane = LEAVES[leaf].get('plane', 0)
    return [l for l in _mobile_leaves() if LEAVES[l].get('plane', 0) == plane]


def _verify_access_isolation(tgen, homes):
    "Fail closed unless each robot can forward through exactly its expected leaf."
    errors = []
    for leaf in _mobile_leaves():
        links = json.loads(tgen.net[leaf].cmd_raises('bridge -d -j link show'))
        errors += isolation_errors(links, homes, leaf)
    if errors:
        raise RuntimeError(f'{len(errors)} access ports break robot isolation; first: {errors[:3]}')


def setup_module(mod):
    "Sets up the pytest environment"
    global _monitor
    tgen = Topogen(build_topo, mod.__name__)
    tgen.start_topology()

    if EXPERIMENT and EXPERIMENT.mobility == 'prewired':
        # Disable every path before joining any leaf bridge, preventing overlap
        # even during setup. Only original attachments are enabled below.
        for leaf in _mobile_leaves():
            commands = [f'ip link set dev eth-{host} down' for host in mobile_homes(LEAVES)]
            tgen.net[leaf].cmd_raises('\n'.join(commands))

    # Program the VXLAN/bridge/SVI dataplane on every leaf before FRR starts.
    for leaf, spec in LEAVES.items():
        logger.info("Programming EVPN dataplane on %s", leaf)
        _setup_leaf_dataplane(tgen, leaf, spec)
    if EXPERIMENT and EXPERIMENT.mobility == 'prewired':
        _verify_access_isolation(tgen, mobile_homes(LEAVES))

    # Fix host MAC addresses to match the diagram.
    for spec in LEAVES.values():
        for host in spec["hosts"]:
            mac = spec["hosts"][host][1]
            tgen.net[host].cmd_raises(
                "ip link set dev eth0 address {}".format(mac)
            )
    _setup_controller_legs(tgen)

    for rname, router in tgen.routers().items():
        logger.info("Loading router %s", rname)
        router.net.performance_logging = True
        bmp = (EXPERIMENT.profile if EXPERIMENT else 'full') in BMP_PROFILES
        config_path = Path(tgen.logdir) / (rname + '-capstone.conf')
        config_path.write_text(router_config(rname, LEAVES, SPINES, bmp=bmp,
                                             mirror=bmp and bmp_mirror_enabled()))
        router.load_frr_config(str(config_path), daemons=[('zebra', os.environ.get('CAPSTONE_ZEBRA_OPTS', '')), ('bgpd', '-M bmp' if bmp else '')])

    _monitor = EvpnMonitor(tgen, LEAVES, _viz_post, VISUALIZER_URL, EXPERIMENT, SPINES)
    mod.capture = None
    if EXPERIMENT and EXPERIMENT.capture:
        mod.capture = Capture(tgen, _monitor.path, list(_monitor.observers) + list(SPINES), _expected_peers())
        mod.capture.start()

    tgen.start_router()

    if _viz_publish_topology():
        _viz_publish_configs(tgen)
        _viz_mobility_status("running", "Test starting")

    _monitor.start()

    if ENABLE_LIVE_ROUTE_GRAPH:
        _sampler_stop.clear()
        mod.route_sampler = threading.Thread(
            target=_route_sampler, args=(tgen,), daemon=True
        )
        mod.route_sampler.start()


def teardown_module(mod):
    "Teardown the pytest environment"
    global _monitor
    _sampler_stop.set()
    sampler = getattr(mod, "route_sampler", None)
    if sampler:
        sampler.join(timeout=10)
    if _monitor:
        _monitor.stop()
        directory, metadata = _monitor.path, _monitor.meta
        _monitor = None
    tgen = get_topogen()
    capture = getattr(mod, 'capture', None)
    errors = capture.stop() if capture else []
    tgen.stop_topology()
    # Decode only after the measurement and router teardown, avoiding decoder
    # CPU contention with bgpd/Zebra during the performance experiment.
    if capture:
        result = analyze_captures(directory, metadata, errors)
        output = json.loads((directory / 'results.json').read_text())
        output['capture'] = result
        (directory / 'results.json.tmp').write_text(json.dumps(output, indent=2))
        (directory / 'results.json.tmp').replace(directory / 'results.json')


def test_routers_running():
    "Verify that every FRR router process is up."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for rname, router in tgen.routers().items():
        logger.info("Checking router %s is running", rname)
        output = router.vtysh_cmd("show version")
        assert "FRRouting" in output, "{} is not running FRR".format(rname)


def _peers_established(router, afi, expected_peers):
    "Return None when all expected peers are Established, else a message."
    output = router.vtysh_cmd("show bgp {} summary json".format(afi), isjson=True)
    peers = output.get("peers", {})
    for peer in expected_peers:
        state = peers.get(peer, {}).get("state")
        if state != "Established":
            return "{} {} peer {} state {}".format(router.name, afi, peer, state)
    return None


def _expected_peers():
    "Return dict of router -> list of expected unnumbered peer interface names."
    expected = {}
    for name in list(SPINES) + list(LEAVES):
        expected[name] = ["eth-{}".format(peer) for peer in plane_peers(name, LEAVES, SPINES)]
    return expected


def test_bgp_underlay_established():
    "Verify all eBGP (IPv4 unicast) underlay sessions reach Established."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for rname, peers in _expected_peers().items():
        router = tgen.gears[rname]
        _, result = topotest.run_and_expect(
            lambda r=router, p=peers: _peers_established(r, "ipv4 unicast", p),
            None,
            count=90,
            wait=1,
        )
        assert result is None, "Underlay did not converge: {}".format(result)


def test_evpn_sessions_established():
    "Verify all L2VPN EVPN sessions reach Established."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    overlay = int(os.environ.get("CAPSTONE_OVERLAY_SPINES") or 0)
    expected = _expected_peers()
    if anchor_route_server():
        # Research option: EVPN runs only between robot leaves and anchors (by loopback); spines carry none.
        anchors = {a for names in anchor_sets(LEAVES).values() for a in names}
        robots = [l for l, spec in LEAVES.items() if spec["l2vni"] == 1000]
        expected = {name: [] for name in expected}
        for leaf in robots:
            expected[leaf] = [LEAVES[a]["lo"] for a in sorted(anchors)]
        for anchor in anchors:
            expected[anchor] = [LEAVES[l]["lo"] for l in robots]
    for rname, peers in expected.items():
        if overlay:
            # Research option (benchmark_topology.router_config): EVPN to the first N spines only.
            keep = {"eth-spine{}".format(i) for i in range(1, overlay + 1)}
            peers = [p for p in peers if not p.startswith("eth-spine") or p in keep]
            if rname.startswith("spine") and int(rname[5:]) > overlay:
                continue
        router = tgen.gears[rname]
        _, result = topotest.run_and_expect(
            lambda r=router, p=peers: _peers_established(r, "l2vpn evpn", p),
            None,
            count=90,
            wait=1,
        )
        assert result is None, "EVPN sessions did not converge: {}".format(result)


def test_evpn_vnis_present():
    "Verify every leaf learned its L2VNI and the L3VNI (500)."
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for leaf, spec in LEAVES.items():
        router = tgen.gears[leaf]
        wanted = {str(L3VNI), str(spec["l2vni"])} | {str(v) for v in robot_vnis(spec)} | {str(v) for v in bridged_vnis(spec)}

        def _check(router=router, wanted=wanted):
            output = router.vtysh_cmd("show evpn vni json", isjson=True)
            missing = wanted - set(output.keys())
            if missing:
                return "{} missing VNIs {}".format(router.name, sorted(missing))
            return None

        _, result = topotest.run_and_expect(_check, None, count=60, wait=1)
        assert result is None, result


def _prime_host_adjacencies(tgen):
    "Generate host traffic so every leaf learns its local host MAC/IP."
    for spec in LEAVES.values():
        gw = spec["gw"]
        for host in spec["hosts"]:
            # Best effort: pinging the gateway triggers ARP so the leaf
            # learns the host adjacency and originates a Type-2 route.
            if EXPERIMENT:
                ip, mac = spec['hosts'][host]
                proc = tgen.net[host].popen([sys.executable, str(Path(CWD) / 'lab' / 'announce.py'), mac, ip.split('/')[0], gw, '--until-reply'])
                if proc.wait(timeout=5):
                    raise RuntimeError('Host announcement failed: ' + host)
            else:
                tgen.net[host].cmd("ping -c 2 -W 1 {}".format(gw))


def _l2vni_host_macs(l2vni, plane=None):
    "Return the set of host MACs attached to leaves that use the given L2VNI (and plane)."
    macs = set()
    for spec in LEAVES.values():
        if spec["l2vni"] != l2vni or plane not in (None, spec.get("plane", 0)):
            continue
        for host in spec["hosts"]:
            macs.add(spec["hosts"][host][1])
    return macs


def _l2vni_host_ips(l2vni, plane=None):
    "Return the set of host IPs (no prefix) attached to leaves for an L2VNI (and plane)."
    ips = set()
    for spec in LEAVES.values():
        if spec["l2vni"] != l2vni or plane not in (None, spec.get("plane", 0)):
            continue
        for host in spec["hosts"]:
            ips.add(spec["hosts"][host][0].split("/")[0])
    return ips


def test_evpn_type2_host_adjacencies():
    """Verify host adjacencies are learned on the leaves and exchanged as RT-2.

    Remote host MACs can only appear in a leaf's EVPN MAC table if they were
    received as EVPN Type-2 (MAC/IP) routes, so a full L2VNI 1000 MAC table
    proves both local learning and RT-2 exchange between leaf1..leaf4.
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    _prime_host_adjacencies(tgen)

    l2vni = 1000
    leaves = [name for name, spec in LEAVES.items() if spec["l2vni"] == l2vni]

    # Every leaf in the L2VNI must know all host MACs of its plane (local + remote via
    # RT-2), and, with several planes, none of another plane's. With anchor scoping a
    # robot leaf knows only its own hosts; the anchors' host routes are checked below.
    for leaf in leaves:
        router = tgen.gears[leaf]
        plane = LEAVES[leaf].get("plane", 0)
        wanted_macs = ({mac for _, mac in LEAVES[leaf]["hosts"].values()} if anchor_scoping()
                       else _l2vni_host_macs(l2vni, plane))
        foreign_macs = _l2vni_host_macs(l2vni) - wanted_macs
        # Floor neighbours (research option): a robot leaf also holds the robots of leaves whose zones touch its own.
        for near in floor_neighbours(LEAVES).get(leaf, []):
            foreign_macs -= {mac for _, mac in LEAVES[near]["hosts"].values()}
        if pod_planes():
            foreign_macs = set()  # pod planes: every robot leaf holds every robot of each plane

        def _check_macs(router=router, wanted_macs=wanted_macs, foreign_macs=foreign_macs, l2vni=l2vni):
            output = router.vtysh_cmd(
                "show evpn mac vni {} json".format(l2vni), isjson=True
            )
            learned = set(output.get("macs", output).keys())
            missing = {m for m in wanted_macs if m not in learned}
            if missing:
                return "{} missing host MACs {}".format(
                    router.name, sorted(missing)
                )
            leaked = learned & foreign_macs
            if leaked:
                return "{} learned another plane's MACs {}".format(router.name, sorted(leaked))
            return None

        _, result = topotest.run_and_expect(_check_macs, None, count=90, wait=1)
        assert result is None, result

    # The RT-2 (MAC/IP) routes themselves must be present in the EVPN table.
    for leaf in leaves:
        router = tgen.gears[leaf]
        wanted_ips = ({ip.split("/")[0] for ip, _ in LEAVES[leaf]["hosts"].values()} if anchor_scoping()
                      else _l2vni_host_ips(l2vni, LEAVES[leaf].get("plane", 0)))

        def _check_type2(router=router, wanted_ips=wanted_ips):
            output = router.vtysh_cmd(
                "show bgp l2vpn evpn route type macip json", isjson=True
            )
            blob = json.dumps(output)
            missing = [ip for ip in wanted_ips if ip not in blob]
            if missing:
                return "{} missing Type-2 routes for {}".format(
                    router.name, sorted(missing)
                )
            return None

        _, result = topotest.run_and_expect(_check_type2, None, count=90, wait=1)
        assert result is None, result


def test_evpn_type5_anycast_prefixes():
    """Verify each leaf's SVI anycast subnet is exchanged as EVPN RT-5.

    The connected SVI subnets are redistributed into VRF500 and advertised as
    EVPN Type-5 (IP Prefix) routes, so every leaf must see both the L2VNI 1000
    anycast subnet (45.0.0.0/24) and the leaf5 subnet (20.0.0.0/24).
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    wanted_subnets = ["45.0.0.0", "20.0.0.0"]

    for leaf in LEAVES:
        router = tgen.gears[leaf]

        def _check_type5(router=router, wanted_subnets=wanted_subnets):
            output = router.vtysh_cmd(
                "show bgp l2vpn evpn route type prefix json", isjson=True
            )
            blob = json.dumps(output)
            missing = [s for s in wanted_subnets if s not in blob]
            if missing:
                return "{} missing Type-5 prefixes for {}".format(
                    router.name, sorted(missing)
                )
            return None

        _, result = topotest.run_and_expect(_check_type5, None, count=90, wait=1)
        assert result is None, result


def _vrf_has_bgp_route(router, prefix):
    "Return None if prefix is imported as a BGP route in VRF500, else a message."
    output = router.vtysh_cmd(
        "show ip route vrf {} {} json".format(TENANT_VRF, prefix), isjson=True
    )
    for entry in output.get(prefix, []):
        if entry.get("protocol") == "bgp":
            return None
    return "{} did not import {} into {}".format(router.name, prefix, TENANT_VRF)


def test_evpn_type5_routes_imported():
    """Verify remote SVI subnets (RT-5) are imported into VRF500 on other leaves.

    Each leaf must install the *other* fabric's anycast subnet into its tenant
    VRF via the L3VNI: leaf1..leaf4 import 20.0.0.0/24 (leaf5) and leaf5 imports
    45.0.0.0/24 (leaf1..leaf4).
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    for leaf, spec in LEAVES.items():
        remote_subnet = ("45.0.0.0/16" if EXPERIMENT else "45.0.0.0/24") if spec["l2vni"] != 1000 else "20.0.0.0/24"
        router = tgen.gears[leaf]
        _, result = topotest.run_and_expect(
            lambda r=router, p=remote_subnet: _vrf_has_bgp_route(r, p),
            None,
            count=90,
            wait=1,
        )
        assert result is None, result


def test_evpn_type2_routes_imported():
    """Verify RT-2 host adjacencies are imported as /32 routes on a remote L3VNI.

    leaf5 is in a different L2VNI (2000), so it has no L2 adjacency to the
    VNI 1000 hosts. Their reachability must therefore be imported into VRF500
    as /32 host routes through the L3VNI (symmetric IRB).
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    _prime_host_adjacencies(tgen)

    # One controller leaf per plane (or per anchor group); each imports its own plane's robots.
    # The prewired robots are all in anchor group 0, so the other groups' anchors expect none.
    for name, spec in LEAVES.items():
        if spec['l2vni'] < 2000 or dataplane_learn():
            continue  # data-plane learning: robots never become routes, the anchor learns them from frames
        leaf5 = tgen.gears[name]
        for ip in (_l2vni_host_ips(1000, spec.get('plane', 0)) if not spec.get('group') else ()):
            prefix = "{}/32".format(ip)
            _, result = topotest.run_and_expect(
                lambda p=prefix, r=leaf5: _vrf_has_bgp_route(r, p),
                None,
                count=90,
                wait=1,
            )
            assert result is None, result


HOST_MACS = {
    host: addresses[1]
    for spec in LEAVES.values()
    for host, addresses in spec["hosts"].items()
}


def _mobile_leaves():
    "Return the leaves that share the mobile hosts' L2VNI, in ring order."
    return [
        leaf for leaf, spec in LEAVES.items() if spec["l2vni"] == MOBILE_L2VNI
    ]


def _hosts_converged(tgen, placement):
    "Return None once every leaf points each host at its new leaf, else a message."
    for leaf in _mobile_leaves():
        output = tgen.gears[leaf].vtysh_cmd(
            "show evpn mac vni {} json".format(MOBILE_L2VNI), isjson=True
        )
        macs = output.get("macs", output)
        for host, home in placement.items():
            mac = HOST_MACS[host]
            entry = macs.get(mac, {})
            if leaf == home:
                if entry.get("type") != "local":
                    return "{} has not learned {} ({}) as local: {}".format(
                        leaf, host, mac, entry
                    )
            elif entry.get("remoteVtep") != LEAVES[home]["lo"]:
                return "{} does not point {} ({}) at {}: {}".format(
                    leaf, host, mac, home, entry
                )
    return None


def _hosts_reaching_controller(tgen, hosts):
    "Return None once every host can ping the Controller, else a message."
    unreachable = []

    def _ping(host):
        output = tgen.net[host].cmd("ping -c 1 -W 1 {}".format(CONTROLLER_IP))
        if " 0% packet loss" not in output:
            unreachable.append(host)

    in_parallel(_ping, hosts)
    if unreachable:
        return "{} cannot reach {}".format(sorted(unreachable), CONTROLLER_IP)
    return None


def _run_move(tgen, placement, hosts):
    "Move hosts to the next leaf and return the seconds EVPN took to converge."
    started = time.monotonic()
    ring = _mobile_leaves()
    planned = {host: (placement[host], ring[(ring.index(placement[host]) + 1) % len(ring)])
               for host in hosts}
    observe = _monitor.move_callback(planned) if _monitor else None
    moves = move_hosts_to_next_leaf(
        tgen, placement, hosts, ring, MOBILE_L2BR, MOBILE_GW, observe=observe
    )
    _viz_publish_moves(moves)

    _, result = topotest.run_and_expect(
        lambda: _hosts_converged(tgen, placement), None, count=120, wait=0.25
    )
    assert result is None, result
    converged = time.monotonic() - started

    _, result = topotest.run_and_expect(
        lambda: _hosts_reaching_controller(tgen, placement), None, count=30, wait=1
    )
    assert result is None, result
    logger.info("Moved %d hosts in %.2fs", len(moves), converged)
    return converged


def _run_move_request(tgen, placement, request, deadline):
    """Run the moves in a button request and return a summary for the page.

    The interval runs from the end of one move, once EVPN has converged and the
    hosts reach the Controller, to the start of the next. Moves stop early if the
    hold expires.
    """
    hosts = sorted(placement)
    total = request["moves"]
    interval = request["interval"]
    slowest = 0.0

    for number in range(1, total + 1):
        if number > 1:
            _viz_mobility_status(
                "running", "Waiting {:g}s before move {}".format(interval, number)
            )
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
        if time.monotonic() >= deadline:
            return "Hold ended after {} of {} moves".format(number - 1, total)

        _viz_mobility_status("running", "Move {} of {}".format(number, total))
        slowest = max(slowest, _run_move(tgen, placement, hosts))

    return "Finished {} moves of {} hosts, slowest converged in {:.2f}s".format(
        total, len(hosts), slowest
    )


def _serve_move_requests(tgen, placement):
    "Run each button request until the hold expires; return any failures."
    failures = []
    deadline = time.monotonic() + MOBILITY_HOLD_SECONDS
    logger.info("Holding topology for %.0fs for host moves", MOBILITY_HOLD_SECONDS)
    if not MOBILITY_RUN_ONCE:
        _viz_mobility_status("ready", "Ready to move hosts")

    while time.monotonic() < deadline:
        request = _viz_take_move_request()
        if request:
            try:
                summary = _run_move_request(tgen, placement, request, deadline)
            except Exception as error:  # pylint: disable=broad-except
                # Keep the topology up so the failure can be inspected.
                failures.append(str(error))
                _viz_mobility_status("failed", str(error))
            else:
                # A run-once test still has to tear down before the next can start.
                state = "finishing" if MOBILITY_RUN_ONCE else "done"
                _viz_mobility_status(state, summary)
            if MOBILITY_RUN_ONCE:
                break
        time.sleep(0.5)

    return failures


def test_host_mobility():
    """Verify all eight hosts can move to the next leaf at the same time.

    Each leaf must learn its new hosts as local, the other leaves must point at
    the new VTEP through RT-2, and every host must still reach the Controller
    over the L3VNI. Button presses are served first so the page starts from the
    topology in the diagram.
    """
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    placement = {
        host: leaf for leaf in _mobile_leaves() for host in LEAVES[leaf]["hosts"]
    }

    if EXPERIMENT:
        _run_experiment(tgen, placement)
        return

    try:
        failures = []
        if MOBILITY_HOLD_SECONDS > 0:
            failures = _serve_move_requests(tgen, placement)
        assert not failures, failures

        if not MOBILITY_RUN_ONCE:
            _viz_mobility_status("running", "Moving all hosts to the next leaf")
            _run_move(tgen, placement, sorted(placement))
    finally:
        if not MOBILITY_RUN_ONCE:
            _viz_mobility_status("ended", "Test finished")


def _run_experiment(tgen, placement):
    """Measure a scheduled workload without convergence or ping gating."""
    ring = _mobile_leaves()
    hosts = {h['host']: h for h in _monitor.hosts}
    if EXPERIMENT.mobility == 'prewired':
        _verify_access_isolation(tgen, placement)
    _monitor.record('experiment', phase='warmup', settings=EXPERIMENT.as_dict())
    if _monitor.collect_bmp:
        # Only the leaf VTEPs must be synced: they carry the robot routes.
        # Spines are transit and legitimately stay in BMP "syncing" state.
        required = set(_monitor.observers)
        until = time.monotonic() + 60
        retry = time.monotonic() + BMP_SYNC_RETRY_SECONDS
        while time.monotonic() < until and not required <= _monitor.bmp_ready:
            if time.monotonic() >= retry:
                # A leaf whose BGP sessions were down when BMP connected never reports
                # sync done on stock FRR; a fresh BMP session once they are up does.
                for leaf in sorted(required - _monitor.bmp_ready):
                    _monitor.restart_bmp_capture(leaf)
                retry = time.monotonic() + BMP_SYNC_RETRY_SECONDS
            time.sleep(.2)
        if not required <= _monitor.bmp_ready:
            _monitor.record('health', source='bmp', status='gap', detail='BMP baseline not ready before workload')
    # Open sockets outside the timed workload; only active robots need ARP sockets.
    active = {host for _, host in EXPERIMENT.schedule(placement)}
    io = MobilityIO(tgen, {h: hosts[h] for h in active}, ring, MOBILE_L2BR,
                    mode=EXPERIMENT.mobility, placement=placement)
    failures = []
    probe = None
    if EXPERIMENT.probe:
        from reachability import ReachabilityProbe
        probe = ReachabilityProbe(tgen, {h: hosts[h]['ip'].split('/')[0] for h in sorted(active)}, _monitor.path)
        probe.start()
        time.sleep(1)  # a baseline of replies before the first move

    last_move = {}
    rng = random.Random(EXPERIMENT.seed)

    def move(host, move_id, scheduled):
        old = placement[host]
        plane_ring = _plane_ring(old)  # all robot leaves with one plane
        if os.environ.get('CAPSTONE_RANDOM_MOVES') == '1':
            # Any other leaf, so moves arrive in orders the ring never makes.
            new = rng.choice([leaf for leaf in plane_ring if leaf != old])
        else:
            new = plane_ring[(plane_ring.index(old) + 1) % len(plane_ring)]
        last_move[host] = time.monotonic()
        record_move = _monitor.move_callback({host: (old, new)}, move_id, scheduled)
        def observe(host, phase, error=None, monotonic=None):
            if ((EXPERIMENT.mobility == 'namespace' and phase == 'detached')
                    or phase == 'attached'):
                # Track the endpoint after a successful transfer/activation.
                placement[host] = new
            record_move(host, phase, error, monotonic)
        observe(host, 'started')
        if probe:
            probe.moved(host, old, new)
        try:
            io.move(host, old, new, observe)
            placement[host] = new
            observe(host, 'announcement_started')
            # CAPSTONE_ARP_ATTEMPTS=1 models a host that sends one gratuitous ARP.
            announce(hosts[host]['mac'], hosts[host]['ip'], MOBILE_GW,
                     attempts=int(os.environ.get('CAPSTONE_ARP_ATTEMPTS', '3')),
                     sock=io.arp[host],
                     on_send=lambda stamp: observe(host, 'stimulus_sent', monotonic=stamp))
            observe(host, 'announcement_finished')
        except Exception as error:
            observe(host, 'failed', str(error))
            failures.append((move_id, host, str(error)))
            # Preserve the run and remaining evidence instead of stopping at the
            # first generator failure. These are not control-plane failures.

    # CAPSTONE_CONSISTENCY=1: every 5 s, compare each leaf's zebra view of every
    # robot with where the robot really is, and record each disagreement with the
    # time since that robot last moved. A disagreement that outlives a move by
    # seconds is a control-plane fault, not convergence.
    checker_stop = threading.Event()

    def consistency():
        macs = {hosts[h]['mac']: h for h in placement}
        vteps = {leaf: LEAVES[leaf]['lo'] for leaf in ring}
        while not checker_stop.wait(5):
            now, bad = time.monotonic(), []
            for leaf in ring:
                out = tgen.gears[leaf].vtysh_cmd('show evpn mac vni 1000 json', isjson=True) or {}
                table = out.get('macs', out) if isinstance(out, dict) else {}
                for mac, h in macs.items():
                    entry = table.get(mac) if isinstance(table, dict) else None
                    if entry is None:
                        seen = None
                    elif entry.get('type') == 'local':
                        seen = leaf
                    else:
                        seen = next((l for l, ip in vteps.items() if ip == entry.get('remoteVtep')), entry.get('remoteVtep'))
                    if seen != placement[h]:
                        bad.append(dict(leaf=leaf, host=h, kind='mac', seen=seen, expected=placement[h],
                                        since_move=round(now - last_move[h], 1) if h in last_move else None,
                                        local_seq=entry.get('localSequence') if entry else None,
                                        remote_seq=entry.get('remoteSequence') if entry else None))
                ips = tgen.gears[leaf].vtysh_cmd('show evpn arp-cache vni 1000 json', isjson=True) or {}
                for mac, h in macs.items():
                    entry = ips.get(hosts[h]['ip']) if isinstance(ips, dict) else None
                    if entry is None:
                        seen = None
                    elif entry.get('type') == 'local':
                        seen = leaf
                    else:
                        seen = next((l for l, ip in vteps.items() if ip == entry.get('remoteVtep')), entry.get('remoteVtep'))
                    if seen != placement[h]:
                        bad.append(dict(leaf=leaf, host=h, kind='ip', seen=seen, expected=placement[h],
                                        since_move=round(now - last_move[h], 1) if h in last_move else None))
            _monitor.record('consistency', checked=2 * len(macs) * len(ring), count=len(bad), mismatches=bad[:300])

    checker = None
    if os.environ.get('CAPSTONE_CONSISTENCY') == '1':
        checker = threading.Thread(target=consistency, daemon=True)
        checker.start()
    try:
        _monitor.record('experiment', phase='started', settings=EXPERIMENT.as_dict(),
                        generator=io.generator)
        run_schedule(EXPERIMENT, placement, move, _monitor.record)
    finally:
        io.close()
    if _monitor.collect_bmp:
        # Run until every router's routes stop changing, however long that takes.
        _monitor.record('experiment', phase='recovery', mode='until_settled', quiet_seconds=SETTLE_QUIET_SECONDS)
        settled = _monitor.wait_until_settled(SETTLE_QUIET_SECONDS)
        _monitor.record('experiment', phase='ended', settle_seconds=round(settled, 2))
    else:
        _monitor.record('experiment', phase='recovery', seconds=EXPERIMENT.recovery)
        time.sleep(EXPERIMENT.recovery)
        _monitor.record('experiment', phase='ended')
    if checker:
        # Keep checking after the routes settle: lasting faults show here.
        time.sleep(float(os.environ.get('CAPSTONE_CONSISTENCY_TAIL', '20')))
        checker_stop.set()
        checker.join(30)
    if probe:
        from reachability import write_summary
        summary = probe.stop()
        write_summary(_monitor.path, summary)
        _monitor.record('reachability', **{k: v for k, v in summary.items() if k != 'per_move'})
    if failures:
        raise RuntimeError(f'{len(failures)} generator moves failed; first failures: {failures[:3]}')


def test_injected_churn():
    """Mass host churn injected into the leaves' kernels (opt-in).

    Set CAPSTONE_INJECT_HOSTS to the number of hosts; see injected_churn.py.
    """
    hosts = int(os.environ.get("CAPSTONE_INJECT_HOSTS", "0"))
    if not hosts:
        pytest.skip("Set CAPSTONE_INJECT_HOSTS to run the injected churn test")
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)
    from injected_churn import run_waves
    leaves = _mobile_leaves()
    if os.environ.get("CAPSTONE_BGP_MRAI"):
        # Wait timer between UPDATE runs (whole seconds), set before any host is learned.
        from injected_churn import set_advertisement_interval
        set_advertisement_interval(tgen, int(os.environ["CAPSTONE_BGP_MRAI"]),
                                   out_dir=_monitor.path if _monitor else tgen.logdir)
    summary = run_waves(tgen, leaves, {leaf: LEAVES[leaf]["lo"] for leaf in leaves}, hosts,
                        waves=int(os.environ.get("CAPSTONE_INJECT_WAVES", "4")),
                        timeout=float(os.environ.get("CAPSTONE_INJECT_TIMEOUT", "240")),
                        record=_monitor.record if _monitor else None,
                        out_dir=_monitor.path if _monitor else tgen.logdir,
                        settle=float(os.environ.get("CAPSTONE_INJECT_SETTLE", "15")),
                        fraction=float(os.environ.get("CAPSTONE_INJECT_FRACTION", "1")),
                        period=float(os.environ.get("CAPSTONE_INJECT_PERIOD", "0")),
                        seed=int(os.environ.get("CAPSTONE_INJECT_SEED", "1")),
                        plane_of={leaf: LEAVES[leaf].get("plane", 0) for leaf in leaves} if PLANES > 1 else None,
                        anchors=anchor_sets(LEAVES) if anchor_scoping() else None, groups=anchor_groups())
    scenarios = [s for s in os.environ.get("CAPSTONE_INJECT_SCENARIOS", "").split(",") if s]
    check_scenarios_for_planes(scenarios, PLANES)
    if anchor_scoping() and scenarios:
        raise RuntimeError("Anchor scoping takes no scenarios: they assume every leaf learns every robot")
    if "plane-down" in scenarios:
        # Stop every spine of the last plane mid-move; the other planes should not notice.
        import json as _json
        from injected_churn import plane_down_test
        victim = PLANES - 1
        planes = {p: [leaf for leaf in leaves if LEAVES[leaf].get("plane", 0) == p] for p in range(PLANES)}
        result = plane_down_test(tgen, planes, {leaf: LEAVES[leaf]["lo"] for leaf in leaves}, summary["placement"], victim,
                                 [s for s in SPINES if spine_plane(s, len(SPINES), PLANES) == victim],
                                 after=float(os.environ.get("CAPSTONE_PLANE_DOWN_AFTER", "0.5")),
                                 down=float(os.environ.get("CAPSTONE_PLANE_DOWN_SECONDS", "20")),
                                 workdir=Path(tgen.logdir) / "injected")
        (Path(_monitor.path if _monitor else tgen.logdir) / "scenarios.json").write_text(
            _json.dumps({"plane-down": result}, indent=1, default=str))
        assert result["all_correct"], "plane-down: not every plane recovered: {}".format(
            {p: v["correct_at_end"] for p, v in result["planes"].items()})
        scenarios = []
    if scenarios:
        import json as _json
        from injected_churn import flap_test, peer_delete_test
        out = {}
        if "flap" in scenarios:
            out["flap"] = flap_test(tgen, leaves, {leaf: LEAVES[leaf]["lo"] for leaf in leaves},
                                    summary["placement"], workdir=Path(tgen.logdir) / "injected")
        from injected_churn import session_reset_test
        for name, spine in (("move", None), ("reset", "spine1")):
            if name in scenarios:
                out[name] = session_reset_test(tgen, leaves, {leaf: LEAVES[leaf]["lo"] for leaf in leaves},
                                               summary["placement"], spine=spine, settle=90 if spine is None else 300,
                                               workdir=Path(tgen.logdir) / "injected")
        from injected_churn import bgpd_restart_test, duplicate_host_test
        vteps = {leaf: LEAVES[leaf]["lo"] for leaf in leaves}
        if "burst" in scenarios:
            from injected_churn import burst_test
            out["burst"] = burst_test(tgen, leaves, hosts, workdir=Path(tgen.logdir) / "injected",
                                      sizes=[int(x) for x in os.environ.get("CAPSTONE_BURST_SIZES", "250,500,1000,2000,4000").split(",")],
                                      repeats=int(os.environ.get("CAPSTONE_BURST_REPEATS", "10")))
        if "dadcheck" in scenarios:
            from injected_churn import dad_config_check
            out["dadcheck"] = dad_config_check(tgen, leaves)
        if "linkflap" in scenarios:
            from injected_churn import link_flap_test
            out["linkflap"] = link_flap_test(tgen, leaves, vteps, summary["placement"], workdir=Path(tgen.logdir) / "injected")
        # Restart first: the duplicate test leaves hosts learned on two leaves.
        if "restart" in scenarios:
            out["restart"] = bgpd_restart_test(tgen, leaves, vteps, summary["placement"], workdir=Path(tgen.logdir) / "injected")
        from injected_churn import fault_test, FAULTS
        for name in scenarios:  # in the order given
            base, _, talk = name.partition("+")
            if base in FAULTS:
                out[name] = fault_test(tgen, leaves, vteps, summary["placement"], base, workdir=Path(tgen.logdir) / "injected",
                                       relearn=10.0 if talk == "talk" else None)
        from injected_churn import bgp_fault_test, bgp_leak_test, enable_graceful_restart, BGP_FAULTS
        bgp_out = _monitor.path if _monitor else tgen.logdir
        for name in scenarios:  # bgpd scenarios, in the order given; "gr" turns graceful restart on for those after it
            if name in ("bgpdebug", "bgpdebuglight"):
                from injected_churn import enable_bgp_debug
                out[name] = str(enable_bgp_debug(tgen, routers=list(tgen.routers()) if name == "bgpdebuglight" else ("spine1", "spine2"),
                                                 light=name == "bgpdebuglight"))
            elif name.startswith("timers:"):
                from injected_churn import set_bgp_timers
                k, h = name[7:].split("/")
                out[name] = set_bgp_timers(tgen, int(k), int(h))
            elif name == "gr":
                out[name] = enable_graceful_restart(tgen, vteps)
            elif name.startswith("bgp:") and name[4:] in BGP_FAULTS:
                out[name + ("#%d" % len(out) if name in out else "")] = bgp_fault_test(
                    tgen, leaves, vteps, summary["placement"], name[4:], workdir=Path(tgen.logdir) / "injected",
                    out_dir=bgp_out, tag="%02d-%s" % (len(out), name[4:]))
            elif name.startswith("churn:") and name[6:] in BGP_FAULTS:
                from injected_churn import bgp_churn_fault_test
                out[name + ("#%d" % len(out) if name in out else "")] = bgp_churn_fault_test(
                    tgen, leaves, vteps, summary["placement"], name[6:], workdir=Path(tgen.logdir) / "injected", out_dir=bgp_out,
                    tag="%02d-churn-%s" % (len(out), name[6:]), seed=len(out) + int(os.environ.get("CAPSTONE_INJECT_SEED", "1")),
                    waves=int(os.environ.get("CAPSTONE_CHURN_WAVES", "40")), period=float(os.environ.get("CAPSTONE_CHURN_PERIOD", "0.5")),
                    fraction=float(os.environ.get("CAPSTONE_CHURN_FRACTION", "0.1")))
            elif name == "showstall":
                from injected_churn import show_stall_test
                out[name + ("#%d" % len(out) if name in out else "")] = show_stall_test(tgen)
            elif name.startswith("stale"):
                from injected_churn import stale_lag_test
                bits = name.split(":")
                period = float(bits[1]) if len(bits) > 1 else 5.0
                stale_waves = int(bits[2]) if len(bits) > 2 else 4
                late = float(bits[3]) if len(bits) > 3 and bits[3] != "0" else None  # stale:5:3:360 looks again 360 s after the last move
                talk = float(bits[4][4:]) if len(bits) > 4 and bits[4].startswith("talk") else None  # stale:5:3:360:talk30
                out[name + ("#%d" % len(out) if name in out else "")] = stale_lag_test(
                    tgen, leaves, vteps, summary["placement"], period=period, waves=stale_waves,
                    workdir=Path(tgen.logdir) / "injected", out_dir=Path(bgp_out), late=late, talk=talk)
            elif name == "vrfsplit":
                from injected_churn import vrf_split_test
                out[name + ("#%d" % len(out) if name in out else "")] = vrf_split_test(
                    tgen, leaves, vteps, summary["placement"], workdir=Path(tgen.logdir) / "injected", out_dir=bgp_out)
            elif name == "bgpleak":
                out[name] = bgp_leak_test(tgen, leaves, vteps, summary["placement"], workdir=Path(tgen.logdir) / "injected",
                                          out_dir=bgp_out, cycles=int(os.environ.get("CAPSTONE_LEAK_CYCLES", "6")))
            (Path(bgp_out) / "scenarios.json").write_text(_json.dumps(out, indent=1, default=str))
        if "zrestart+talk" in scenarios:  # as zrestart, but hosts are learned again 10 s after the restart
            out["zrestart+talk"] = bgpd_restart_test(tgen, leaves, vteps, summary["placement"], daemon="zebra", relearn=10.0,
                                                     workdir=Path(tgen.logdir) / "injected")
        if "races" in scenarios:
            from injected_churn import pingpong_test, race_test
            wd = Path(tgen.logdir) / "injected"
            mine = [i for i, at in summary["placement"].items() if at == leaves[0]]
            out["pingpong"] = [pingpong_test(tgen, leaves, vteps, summary["placement"], mine[k * 100:(k + 1) * 100], interval, workdir=wd)
                               for k, interval in enumerate((2.0, 0.5, 0.2))]
            fresh = hosts  # ids above the base hosts: never seen by any leaf
            out["race"] = [race_test(tgen, leaves, vteps, summary["placement"], list(range(fresh + k * 50, fresh + (k + 1) * 50)), gap, workdir=wd)
                           for k, gap in enumerate((0.0, 0.2, 1.0, 3.0))]
        if "zrestart" in scenarios:  # zebra killed and restarted mid-move; bgpd keeps running
            out["zrestart"] = bgpd_restart_test(tgen, leaves, vteps, summary["placement"], daemon="zebra",
                                                workdir=Path(tgen.logdir) / "injected")
        if "dup" in scenarios:
            out["dup"] = duplicate_host_test(tgen, leaves, vteps, summary["placement"], workdir=Path(tgen.logdir) / "injected")
        if "peerdel-modes" in scenarios:  # destructive: one mode per leaf
            out["peerdel-modes"] = [peer_delete_test(tgen, leaf=leaf, mode=mode)
                                    for leaf, mode in zip(leaves, os.environ.get("CAPSTONE_PEERDEL_MODES", "shutdown,clear,group,instance").split(","))]
        if "peerdel" in scenarios:  # destructive: last
            out["peerdel"] = peer_delete_test(tgen)
        (Path(_monitor.path if _monitor else tgen.logdir) / "scenarios.json").write_text(_json.dumps(out, indent=1, default=str))
    stuck = [w["wave"] for w in summary["waves"] if w["converge_seconds"] is None]
    assert not stuck, "Waves did not converge: {}".format(stuck)


def test_fdb_audit():
    """Opt-in (CAPSTONE_FDB_AUDIT=1): after mobility, find robots whose home leaf
    forwards locally but still keeps a remote VXLAN entry for them."""
    if os.environ.get("CAPSTONE_FDB_AUDIT") != "1":
        pytest.skip("Set CAPSTONE_FDB_AUDIT=1 to audit robot FDB entries")
    tgen = get_topogen()
    from injected_churn import _fdb
    out = {}
    for leaf in _mobile_leaves():
        macs = {mac: host for spec in (LEAVES[l] for l in _mobile_leaves())
                for host, (_, mac) in spec["hosts"].items()}
        node = tgen.gears[leaf]
        master, selfdst = _fdb(node, macs)
        stale = sorted(macs[m] for m in macs if master.get(m) == "local" and m in selfdst)
        sample = stale[0] if stale else None
        out[leaf] = dict(local=sum(1 for m in macs if master.get(m) == "local"), stale_vxlan=len(stale), hosts=stale[:10])
        if sample:
            mac = next(m for m, h in macs.items() if h == sample)
            out[leaf]["sample"] = dict(host=sample, fdb=node.cmd("bridge fdb show | grep -i {}".format(mac)).splitlines(),
                                       zebra=node.cmd('vtysh -c "show evpn mac vni 1000 mac {}"'.format(mac)).strip()[:400])
    (Path(_monitor.path if _monitor else tgen.logdir) / "fdb_audit.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    args = ["-s"] + sys.argv[1:]
    sys.exit(pytest.main(args))
