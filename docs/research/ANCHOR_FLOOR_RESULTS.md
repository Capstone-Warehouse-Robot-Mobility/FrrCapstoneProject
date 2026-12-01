# Anchor groups on a zoned floor: lab results (December 2026)

Design: robots split into groups (VNI and route target 1000+g), each group's robot routes sent only to
its anchor pair (diagram 7, [../diagrams/7-anchor-groups.svg](../diagrams/7-anchor-groups.svg)). These
runs add access-point zoning, a fix for silent roams, and a comparison with multi-plane.

Lab: 400 injected robots, 8 robot leaves, 2 spines (4:1), 2 groups x 2 anchors, a 16 x 8 access-point
floor zoned 4 x 2 (one block per leaf), robots asked to roam 6 times a minute, 120 one-second waves.
BMP counts every RT-2 each router receives. "Wrong" is the share of robots that last changed leaf 3+
seconds earlier whose route on an anchor is split, stale or missing; worst anchor, sampled every 5 s.
Run lists are in `campaigns/lists/research/` (anchor-*.list, floor-review.list, planes-vs-floor.list);
`campaigns/summarize/zoning_summary.py` summarizes them.

## Why some robots were routed wrongly

A Wi-Fi roam is silent: the access point's port stays up, so the old leaf never hears the robot left.
EVPN normally settles this with the MAC mobility sequence number, but anchor scoping hides robot
routes from robot leaves. Both leaves advertised sequence 0, the routes have different RDs and meet
only in the anchor's VRF, and FRR installs both (ECMP) until the old leaf's MAC entry ages out.

| Run | What changes | Wrong during moves | Wrong at the end |
|---|---|---|---|
| d41-instant | Old leaf drops the robot at once (not realistic) | 0% | 0 |
| d41-age10 | Silent roams, 10 s ageing, gratuitous ARP | 10.5% | 0 |
| d41-age30 | 30 s ageing | 26.6% | 0 |
| d41-age10-silent | No gratuitous ARP | 37% | 416 of 800 |
| d41-age10-silent20 | 20% of roams without one | 13.4% | 86 of 800 |
| d41-age10-random | Access points cabled at random (88% of roams change leaf) | 34.4% | 0 |
| d41-age3 | Step 0: 3 s ageing + 1 s robot heartbeat | 1.5% | 0 |
| n41-age3-newest | Step 1: anchors prefer the newest route (bgpd patch) + 3 s ageing | 0.09% | 0 |
| **f41-age300** | **Floor neighbours, 300 s ageing** | **0%** | 0 |
| f41-age300-fail | Floor neighbours, anchor A1 fails and returns (resync 26 s) | 0% | 0 |
| **f41-full** | **Floor neighbours + loop detection + DAD 30** | **0%** | 0 |

The stale window follows one rule: share of robots split ≈ leaf changes per robot per second × ageing.
The gratuitous ARP is required: without it the new leaf advertises only a MAC route, and when the old
leaf's entry ages out the anchors have no route for the robot's IP.

## The fix: floor-neighbour route targets

With zoned cabling a robot that changes leaf steps into a zone touching its own. Each robot leaf exports
a second route target naming itself (`9000:N`, the same on every group's VNI), and the spine's
outbound route-map to leaf N permits MAC/IP routes tagged by its floor neighbours before denying every
other robot route (`CAPSTONE_FLOOR_NEIGHBOURS=1`). The new leaf then sees the old route and sends
sequence + 1, and the old leaf drops the robot at once. Standard FRR configuration only.

Review runs (`floor-review.list`):

| Run | What changes | Wrong | Robot-leaf RT-2 per leaf move |
|---|---|---|---|
| j41-jump | 1% of roams reappear in a non-touching zone, no fallback | 5.2% | 2.6 |
| j41-jump-age3 | Same, 3 s ageing as the fallback | 0.11% | 2.6 |
| j41-jump-newest | Same, step 1 patch, 300 s ageing | 2.2% (all stale) | 2.6 |
| c41-diag | 20% of steps cut a corner, edge neighbours only | 1.5% | 2.6 |
| c41-diag-nbrs | Same, corner neighbours too (`CAPSTONE_FLOOR_DIAGONAL=1`) | 0% | 4.2 |

- Robots that reappear far away need a fallback: 3 s ageing keeps them to 0.11%. The step 1 patch makes
  it worse, because the old leaf's sequence number is now the higher one.
- Corner roams need corner neighbours, at about 60% more routes on each robot leaf.
- FRR has no RT Constraint (RFC 4684), so the spines carry the per-leaf route-maps.
- The route-maps mirror the floor plan: re-cabling an access point is a config change. A wrong mapping
  behaves like a jump and the fallback covers it.
- Duplicate-address detection at FRR's default (5 moves in 180 s) flagged 26 robots that bounce along
  zone edges (32 in today's fabric); 30 moves in 180 s flagged none.
- Sender-side loop detection on leaves cut spine RT-2 per leaf move from 22.4 to 4.0.

## Total RT-2 across the fabric

| Design | RT-2 per leaf move | RT-2/s, whole fabric | Wrong |
|---|---|---|---|
| Today's fabric, 1 plane (b41-plain) | ≈ 144 | ≈ 885 | 0 (DAD flagged 32) |
| Today's fabric + loop detection + DAD 30 (b41-full) | ≈ 80 | ≈ 490 | 0 |
| Anchor groups, 3 s ageing (d41-age3) | ≈ 37 | ≈ 220 | 1.5% |
| Anchor groups + loop detection, 10 s ageing (d41-age10-slp) | ≈ 19 | ≈ 115 | 11% |
| Anchor groups + floor neighbours + loop detection + DAD 30 (f41-full) | ≈ 45 | ≈ 250 | 0 |
| 2 planes, 1 spine each (m2-full) | ≈ 24 | ≈ 90 | 0 |
| 2 planes, 2 spines each (m2s4-full) | ≈ 48 | ≈ 180 | 0 |
| 4 planes, 1 spine each (m4-full) | ≈ 16 | ≈ 20 | 0 |

Multi-plane runs assume each access point is cabled to one leaf in every plane, so each plane has
bigger zones (10% of roams change leaf with 2 planes, 3% with 4, against 16%).

## Multi-plane vs floor neighbours

In the 8-leaf lab multi-plane sends fewer routes: a 4-leaf plane is about as many routers as floor
neighbours plus an anchor pair, and multi-plane gets bigger zones. As the fabric grows, every leaf in a
plane still hears every move in it, while a leaf has at most about 4 edge neighbours (8 with corners).
Projected at 50,000 robots (roughly 8 × neighbours + 24 routes per leaf move for floor neighbours,
4 × (leaves per plane + 1) + 4 for 2 planes), the totals cross at about 34 robot leaves. At 100 robot
leaves a floor-neighbour robot leaf gets about 260 RT-2/s and a 2-plane leaf about 1,150/s; both fit
under 25,000/s. These are projections from per-move counts that matched the lab, not measurements.

## Open

- A learn-timestamp fallback in bgpd (leaves stamp when they first learned the MAC; anchors prefer the
  later stamp) would replace ageing as the jump fallback. Not built.
- Scale check at 12–16 robot leaves; bursts (many robots moving at once) not tested.
