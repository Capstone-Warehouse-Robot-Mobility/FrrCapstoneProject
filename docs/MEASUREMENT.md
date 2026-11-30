# Measurement separation — 2026-11-05

The dashboard previously put one headline number in front of the user and
left generator and observer lag mixed into it. This change splits the signal
into three buckets so a slow harness or slow collector is not reported as a
slow control plane.

## Buckets

- Generator overhead: scheduling lag (scheduled → move start) and requested
  versus achieved move rate. This measures our movement harness, not FRR.
- Observer overhead: collector pipeline lag (listener receipt → journal) and
  BMP delivery lag (exporter → collector), plus collection gaps. This measures
  our collectors, not FRR.
- Control-plane performance: BGP propagation (exact MAC+IP local → remote RT-2
  receipt), forwarding state (attached → remote kernel FDB), and all-leaf RIB
  convergence (attached → matching Loc-RIB receipts plus old-local withdrawal).

## Per-move stages

| Stage | Span | Meaning |
| --- | --- | --- |
| scheduling | scheduled → move start | generator lag |
| attachment | move start → attached | local learning/attachment |
| announcement | announcement start → finish | bounded ARP learning window (at least 400 ms) |
| local export | attached → local RT-2 | ARP learning wait plus bgpd export |
| propagation | local → remote RT-2 | observed BGP propagation |
| install | attached → remote kernel FDB | forwarding-state convergence |
| convergence | attached → all-leaf matching RIB | RIB-level convergence |

The exact MAC+IP route, mobility sequence and next hop must match at both
leaves before a timing is measured. Observations are censored at the next move
of the same robot. Missing timings stay unknown, never zero.

## Evidence

Live runs in the lab container at 4 robots / 4 leaves / 2 burst cycles,
interval 2 s, no packet capture:

| Metric | reference | full (BMP+FDB+state) |
| --- | --- | --- |
| Scheduling lag P95 | 30.2 ms | 33.2 ms |
| Achieved vs requested | 2.0 / 2.0 moves/s | 2.0 / 2.0 moves/s |
| Attachment P95 | 149.3 ms | 404.5 ms |
| Announcement P95 | 47.2 ms | 250.5 ms |
| Observer pipeline P95 | n/a | 902.6 ms |
| BMP delivery lag P95 | n/a | 993 ms |
| BGP propagation P95 | n/a | 307.4 ms |
| Forwarding state P95 | n/a | 679.3 ms |
| All-leaf RIB P95 | n/a | 782.3 ms |

The `full` run shows the problem this separation exists to catch: observer
pipeline/delivery lag (~1 s) is much larger than the BGP propagation signal
(~0.3 s), and even generator-side stages (attachment, announcement) slow down
under full monitoring. The control-plane numbers are therefore reported
separately from harness and observer overhead, and comparisons are only valid
at equal workload and collection profile.
