"""Small, strict EVPN RT-2 decoder shared by BMP and reassembled BGP capture.

Other route families/types are ignored. Unsupported ADD-PATH is rejected by
the capture path. Raw captures/BMP streams remain the authoritative artifacts.
"""
import ipaddress
import struct


def rt2_routes(data, operation, attributes):
    while data:
        if len(data) < 2 or len(data) < data[1] + 2:
            raise ValueError('Truncated EVPN NLRI')
        route_type, size = data[:2]
        body, data = data[2:2+size], data[2+size:]
        if route_type != 2:
            continue
        if len(body) < 33 or body[22] != 48 or body[29] not in (0, 32, 128):
            raise ValueError('Unsupported RT-2 layout')
        ip_size = body[29] // 8
        if len(body) not in (33 + ip_size, 36 + ip_size):
            raise ValueError('Invalid RT-2 length')
        yield dict(operation=operation, rd=body[:8].hex(), esi=body[8:18].hex(),
                   ethernet_tag=int.from_bytes(body[18:22], 'big'),
                   mac=':'.join(f'{v:02x}' for v in body[23:29]),
                   ip=str(ipaddress.ip_address(body[30:30+ip_size])) if ip_size else None,
                   vni=int.from_bytes(body[30+ip_size:33+ip_size], 'big'), **attributes)


def decode_update(message):
    """Return RT-2 entries from one complete BGP UPDATE, not one TCP packet."""
    if len(message) < 19 or message[:16] != b'\xff'*16:
        raise ValueError('Invalid BGP header')
    size, kind = struct.unpack_from('!HB', message, 16)
    if size != len(message):
        raise ValueError('BGP length mismatch')
    if kind != 2:
        return []
    if len(message) < 23:
        raise ValueError('Truncated UPDATE')
    withdrawn = int.from_bytes(message[19:21], 'big')
    offset = 21 + withdrawn
    if offset + 2 > size:
        raise ValueError('Truncated withdrawn routes')
    attr_len = int.from_bytes(message[offset:offset+2], 'big')
    attributes = message[offset+2:offset+2+attr_len]
    if len(attributes) != attr_len:
        raise ValueError('Truncated attributes')
    values, families = {}, []
    while attributes:
        if len(attributes) < 3:
            raise ValueError('Truncated attribute header')
        flags, code = attributes[:2]
        header = 4 if flags & 16 else 3
        length = int.from_bytes(attributes[2:header], 'big')
        value, attributes = attributes[header:header+length], attributes[header+length:]
        if len(value) != length:
            raise ValueError('Truncated attribute')
        if code == 16:
            if len(value) % 8:
                raise ValueError('Invalid extended communities')
            for pos in range(0, len(value), 8):
                community = value[pos:pos+8]
                if community[:2] == b'\x06\x00':
                    values['mobility_sequence'] = int.from_bytes(community[4:], 'big')
                    values['sticky'] = bool(community[2] & 1)
        if code in (14, 15):
            if len(value) < 3:
                raise ValueError('Truncated multiprotocol attribute')
            if value[:3] != b'\x00\x19\x46':
                continue
            if code == 14:
                if len(value) < 5 or len(value) < 5 + value[3]:
                    raise ValueError('Truncated EVPN next hop')
                nh_size = value[3]
                if nh_size not in (4, 16):
                    raise ValueError('Unsupported EVPN next hop')
                values['next_hop'] = str(ipaddress.ip_address(value[4:4+nh_size]))
                families.append(('advertise', value[5+nh_size:]))
            else:
                families.append(('withdraw', value[3:]))
    return [route for operation, nlri in families for route in rt2_routes(
        nlri, operation, values if operation == 'advertise' else {})]


def route_key(record):
    # Withdrawal labels may differ; RD/ESI/tag/MAC/IP identify the route.
    return tuple(record.get(k) for k in ('rd', 'esi', 'ethernet_tag', 'mac', 'ip'))
