#!/usr/bin/env python3
"""Read bridge FDB notifications inside one leaf namespace, without FRR logging.

Stdout is JSON Lines for the parent collector. No third-party package is needed.
A socket loss invalidates the history: report a gap and rebuild the baseline.
Timestamps are receipt times, not kernel event times.
"""

import argparse
import errno
import json
import socket
import struct
import time

RTM_NEWLINK, RTM_DELLINK, RTM_GETLINK = 16, 17, 18
RTM_NEWNEIGH, RTM_DELNEIGH, RTM_GETNEIGH = 28, 29, 30
NLMSG_ERROR, NLMSG_DONE = 2, 3
NLM_F_DUMP_INTR = 16


def aligned(size):
    return (size + 3) & ~3


def attributes(data):
    """Decode Netlink TLVs; reject partial records rather than inventing state."""
    result = {}
    offset = 0
    while offset + 4 <= len(data):
        size, kind = struct.unpack_from("=HH", data, offset)
        if size < 4 or offset + size > len(data):
            raise ValueError("truncated Netlink attribute")
        result[kind & 0x3FFF] = data[offset + 4:offset + size]
        offset += aligned(size)
    return result


def messages(data):
    offset = 0
    while offset + 16 <= len(data):
        size, kind, flags, seq, _pid = struct.unpack_from("=IHHII", data, offset)
        if size < 16 or offset + size > len(data):
            raise ValueError("truncated Netlink message")
        yield kind, flags, seq, data[offset + 16:offset + size]
        offset += aligned(size)


def number(attrs, key, fmt="=I"):
    value = attrs.get(key)
    return struct.unpack(fmt, value)[0] if value is not None else None


def decode_link(data):
    _family, _pad, _type, index, _flags, _change = struct.unpack_from("=BBHiII", data)
    attrs = attributes(data[16:])
    info = attributes(attrs.get(18, b""))  # IFLA_LINKINFO
    link = {"interface": attrs.get(3, b"").rstrip(b"\0").decode(),
            "master": number(attrs, 10), "vni": None}
    if info.get(1, b"").rstrip(b"\0") == b"vxlan":
        link["vni"] = number(attributes(info.get(2, b"")), 1)
    return index, link


def update_links(links, kind, data):
    "Track a link message. Bridge-family port updates omit VXLAN details, so skip them."
    if data[0] == socket.AF_BRIDGE:
        return
    index, link = decode_link(data)
    if kind == RTM_NEWLINK:
        links[index] = link
    else:
        links.pop(index, None)


def is_location_free(kind, record, links):
    "True for a VXLAN flag update, which carries no destination and so places nothing."
    return (kind == RTM_NEWNEIGH and not record["remote_vtep"]
            and links.get(record["ifindex"], {}).get("vni") is not None)


def decode_fdb(data, links, tracked_macs):
    family, _pad, _pad2, index, state, flags, _type = struct.unpack_from("=BBHiHBB", data)
    if family != socket.AF_BRIDGE:
        return None
    attrs = attributes(data[12:])
    mac_bytes = attrs.get(2, b"")  # NDA_LLADDR
    if len(mac_bytes) != 6:
        return None
    mac = ":".join("{:02x}".format(b) for b in mac_bytes)
    if mac not in tracked_macs:
        return None
    link = links.get(index, {})
    master = number(attrs, 9) or link.get("master")
    vni = number(attrs, 11) or number(attrs, 7) or link.get("vni")
    if vni is None and master is not None:
        candidates = {v["vni"] for v in links.values()
                      if v.get("master") == master and v.get("vni") is not None}
        if len(candidates) == 1:
            vni = candidates.pop()
    dst = attrs.get(1)
    remote = None
    if dst is not None:
        if len(dst) not in (4, 16):
            raise ValueError("invalid FDB destination")
        remote = socket.inet_ntop(socket.AF_INET if len(dst) == 4 else socket.AF_INET6, dst)
    return dict(mac=mac, ifindex=index, interface=link.get("interface"),
                master=master, vni=vni, vlan=number(attrs, 5, "=H"),
                remote_vtep=remote, state=state, flags=flags)


def emit(kind, **fields):
    print(json.dumps(dict(kind=kind, monotonic=time.monotonic(), utc=time.time(), **fields)),
          flush=True)


def listen(macs, locations_only=False):
    links = {}
    # RTMGRP_LINK | RTMGRP_NEIGH. Do not suppress ENOBUFS notifications.
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
        sock.bind((0, 1 | 4))
        sock.settimeout(1)
        sequence = 0
        phase = None
        deadline = 0
        buffered = []

        def request(kind, payload):
            nonlocal sequence, deadline
            sequence += 1
            deadline = time.monotonic() + 5
            sock.send(struct.pack("=IHHII", 16 + len(payload), kind, 0x301, sequence, 0)
                      + payload)

        def baseline():
            nonlocal phase
            links.clear()
            buffered.clear()
            phase = "links"
            request(RTM_GETLINK, struct.pack("=BBHiII", socket.AF_UNSPEC, 0, 0, 0, 0, 0))

        baseline()
        while True:
            try:
                try:
                    data, _anc, msg_flags, _addr = sock.recvmsg(1024 * 1024)
                except socket.timeout:
                    if phase and time.monotonic() > deadline:
                        raise ValueError("baseline timeout")
                    continue
                if msg_flags & socket.MSG_TRUNC:
                    raise ValueError("truncated Netlink datagram")
                for kind, flags, seq, payload in messages(data):
                    if seq and seq != sequence:
                        continue
                    if flags & NLM_F_DUMP_INTR:
                        raise ValueError("interrupted baseline")
                    if kind == NLMSG_ERROR:
                        code = struct.unpack_from("=i", payload)[0]
                        if code:
                            raise ValueError("Netlink error {}".format(code))
                    elif kind == NLMSG_DONE and seq == sequence:
                        if len(payload) >= 4 and struct.unpack_from("=i", payload)[0]:
                            raise ValueError("baseline failed")
                        if phase == "links":
                            phase = "fdb"
                            request(RTM_GETNEIGH, struct.pack("=BBHiHBB", socket.AF_BRIDGE,
                                                            0, 0, 0, 0, 0, 0))
                        elif phase == "fdb":
                            # Changes that arrived during the dump follow its baseline.
                            for record in buffered:
                                emit("fdb", **record)
                            buffered.clear()
                            phase = None
                            emit("ready")
                    elif kind in (RTM_NEWLINK, RTM_DELLINK):
                        update_links(links, kind, payload)
                    elif kind in (RTM_NEWNEIGH, RTM_DELNEIGH):
                        record = decode_fdb(payload, links, macs)
                        if record is None:
                            continue
                        if locations_only and is_location_free(kind, record, links):
                            continue
                        record.update(operation="delete" if kind == RTM_DELNEIGH else "update",
                                      baseline=bool(seq), received_monotonic=time.monotonic())
                        if phase and not seq:
                            if len(buffered) >= 4096:
                                raise ValueError("baseline event buffer full")
                            buffered.append(record)
                        else:
                            emit("fdb", **record)
            except (ValueError, struct.error, OSError) as error:
                if isinstance(error, OSError) and error.errno != errno.ENOBUFS:
                    raise
                emit("gap", detail=str(error))
                # A new socket avoids colliding with an unfinished kernel dump.
                return


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mac", nargs="+")
    parser.add_argument("--locations-only", action="store_true")
    args = parser.parse_args()
    try:
        listen({mac.lower() for mac in args.mac}, args.locations_only)
    except Exception as error:
        emit("gap", detail=str(error))
