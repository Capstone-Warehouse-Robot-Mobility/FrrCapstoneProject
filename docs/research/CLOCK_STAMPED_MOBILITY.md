# Ordering MAC moves by time: clock-stamped MAC mobility

Research by Ahmed Al-Khazaali, November 2026. Not implemented in FRR.
Figures: [mac-mobility-race.html](mac-mobility-race.html).

## The problem

EVPN orders the moves of a MAC address with a sequence number in the MAC Mobility extended
community (RFC 7432 §15). The leaf that learns a moved host advertises "one greater than the
sequence number" it last received for that MAC. When two leaves advertise the same number, the one
with the lowest IP address wins (FRR applies this to any equal sequence number, `bgpd/bgp_route.c`).
The current RFC 7432bis text keeps both rules.

The counter only orders moves that the advertising leaf has already heard about. A warehouse robot
can move again before the previous move has reached every leaf:

1. The robot is on L1, which advertises it with sequence 0.
2. It moves to L2. L2 advertises sequence 1.
3. It moves to L3 before L2's update reaches L3. L3 has only seen sequence 0, so it also
   advertises sequence 1.
4. Every leaf now holds sequence 1 from both L2 and L3. The lowest IP wins, so traffic goes to L2,
   although the robot is on L3.

RFC 9721 §6.3 makes the losing leaf probe the host and re-advertise with a higher number if it
answers, so the wrong state does not last. But traffic goes to the wrong leaf for a BGP
propagation, a probe and a second propagation. A robot that moves again inside that window
starts the race over, and duplicate-address detection (5 moves in 180 s by default) can then
freeze the MAC.

The lab shows that sequence-number races are real under load: [Finding 10](../FINDINGS.md) leaves
robots on the wrong leaf after fast moves, and [Finding 2](../FINDINGS.md) may be another form of
the same race. Finding 10 also needs a change in zebra. There, the kernel reports no event when a
host returns to a leaf, so no new route is sent at all, whatever it would carry.

## The design

Each leaf stamps the route with the time it saw the host attach, and leaves compare stamps
instead of counters. In the race above, L2 stamps 07.120 and L3 stamps 07.160. Every leaf prefers
L3 on the first comparison, in either arrival order, without L3 having heard L2's route.

### The stamp is a hybrid logical clock

The stamp is a hybrid logical clock (Kulkarni et al., 2014): a physical part `l`, close to the
leaf's wall clock `pt`, plus a small counter `c`. The counter advances only when the clock has
not, so a leaf never issues a stamp lower than one it has already received (for example after its
clock steps backwards).

When a leaf learns a host locally:

```
l_old = l
l = max(l_old, pt)
c = c + 1 if l == l_old else 0
```

When it receives a route stamped (`l_m`, `c_m`):

```
l_old = l
l = max(l_old, l_m, pt)
if   l == l_old == l_m: c = max(c, c_m) + 1
elif l == l_old:        c = c + 1
elif l == l_m:          c = c_m + 1
else:                   c = 0
```

The physical part never runs more than the clock-synchronisation bound ahead of true time, and
the counter stays small.

### Route selection

For routes to the same MAC, compare in this order:

1. sticky (static) MAC, as today;
2. the stamp, **only when both routes carry a valid stamp**;
3. the RFC 7432 sequence number;
4. the lowest IP address.

Every leaf still increments the RFC 7432 sequence number on every move. A leaf that does not
support stamps then sees a correct RFC 7432 ordering, and in a mixed fabric a stamped route never
loses to an older route only because that route has no stamp. RFC 9721 probing stays in place
after a fallback to step 3 or 4.

### Encoding

An extended community has 8 octets: type, sub-type and 6 octets of value. RFC 9722's Service
Carving Time community (type 0x06, sub-type 0x0F) already carries a time in that space, as 32-bit
seconds and the top 16 bits of an NTP fraction, which fills all 6 octets and leaves no room for a
counter. The stamp therefore needs its own sub-type, with the counter in the low bits of the
fraction, as most HLC implementations do. For example:

| Octets | Field |
|---|---|
| 0 | type 0x06 (EVPN) |
| 1 | new sub-type |
| 2-5 | seconds |
| 6-7 | 12 bits of fraction (about 0.24 ms) and a 4-bit counter |

The MAC Mobility community stays on the route as well, for leaves without stamp support. That
costs one more community on every RT-2.

### When it works

The order is right while each leaf's clock error, plus the variation in how long a leaf takes to
learn a host, stays under half the time between two moves of the same robot. In the race above
that is under 20 ms. PTP gives microseconds and NTP a millisecond or so on a warehouse LAN.
Proxy Mobile IPv6 states the same condition for its timestamp option (RFC 5213 §5.5) and keeps
sequence numbers as an alternative.

## Related work

- RFC 7432 §15 and draft-ietf-bess-rfc7432bis: sequence numbers and the lowest-IP tie-break.
- RFC 9721 §6.3 (probe and delete on a lost tie) and §6.7 (routes bouncing between PEs for shared MACs).
- RFC 9722: the Service Carving Time community, a time value in an EVPN extended community.
- RFC 5213 §5.5: timestamps instead of sequence numbers when several gateways serve one host.
- draft-ietf-bess-evpn-ip-mac-proxy-adv §3.3: proxy re-advertisements reuse the received sequence number.
- S. Kulkarni, M. Demirbas, D. Madappa, B. Avva, M. Leone, "Logical Physical Clocks and Consistent
  Snapshots in Globally Distributed Databases", OPODIS 2014.

## Next steps

- Implement the stamp and the comparison in FRR (bgpd route selection, zebra's local-learn path).
- Repeat the knee runs (`campaigns/lists/scaling/knee.list`) with stamps on and compare how many
  robots are left on the wrong leaf.
- Measure the clock error the design tolerates by adding artificial clock offsets in the lab.
