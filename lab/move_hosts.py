#!/usr/bin/env python
# SPDX-License-Identifier: ISC

#
# move_hosts.py
# Part of NetDEF Topology Tests
#
# Copyright (c) 2026 by the FRR Capstone Program
#

"""
move_hosts.py: Move a group of hosts to the next leaf at the same time.

A move carries the leaf side of the host's veth pair (eth-<host>) from the old
leaf's network namespace into the new leaf's bridge. The host keeps its MAC, IP
and eth0, so the fabric sees the same host appear behind a different VTEP.

The namespaces belong to the pytest process that built the topology, so these
functions run from test_evpn_capstone.py rather than as a standalone command.
"""

from concurrent.futures import ThreadPoolExecutor


def in_parallel(func, items):
    "Run func on every item at the same time, raising the first failure."
    items = list(items)
    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        list(pool.map(func, items))


def next_leaf(leaf, ring):
    "Return the leaf after this one, wrapping from the last leaf to the first."
    return ring[(ring.index(leaf) + 1) % len(ring)]


def _move_port(tgen, host, old_leaf, new_leaf, l2br):
    "Reattach a host's access port from old_leaf to new_leaf's bridge."
    port = "eth-{}".format(host)
    new_node = tgen.net[new_leaf]
    tgen.net[old_leaf].cmd_raises(
        "ip link set {port} netns {pid}".format(port=port, pid=new_node.pid)
    )
    new_node.cmd_raises(
        "ip link set {port} master {l2br}; "
        "ip link set {port} up".format(port=port, l2br=l2br)
    )


def _announce_host(tgen, host, gw):
    "Send host traffic so the new leaf learns the host MAC/IP and sends RT-2."
    tgen.net[host].cmd("ip neigh flush dev eth0; ping -c 2 -W 1 {}".format(gw))


def move_hosts_to_next_leaf(tgen, placement, hosts, ring, l2br, gw, observe=None):
    """Move each host in hosts to the next leaf in ring.

    placement maps host name -> current leaf and is updated as ports move.
    Return a dict of host name -> (old leaf, new leaf).
    """
    moves = {host: (placement[host], next_leaf(placement[host], ring)) for host in hosts}

    def _move(host):
        old_leaf, new_leaf = moves[host]
        if observe:
            observe(host, "started")
        try:
            _move_port(tgen, host, old_leaf, new_leaf, l2br)
            placement[host] = new_leaf
        except Exception as error:
            if observe:
                observe(host, "failed", str(error))
            raise
        if observe:
            observe(host, "attached")

    def _announce(host):
        if observe:
            observe(host, "announcement_started")
        _announce_host(tgen, host, gw)
        if observe:
            observe(host, "announcement_finished")

    in_parallel(_move, moves)
    in_parallel(_announce, moves)
    return moves
