# Saved-run audit and measurement changes — 2026-11-05

Replayed the journals copied from the stopped `frr-dev` container. No new
experiments were launched. Original artifacts were not rewritten.

## Verified findings

`fcae048a17fa`: 8 robots, four coordinated bursts, requested interval 1 s.
32 completed moves; achieved 4.976/s versus 8/s requested; scheduling p95
1522.5 ms. The generator did not deliver the intended load. This is not a
measurement of BGP capacity.

The old dashboard algorithm reproduces local-to-remote BMP median 169.0 ms,
p95 253.1 ms, 96/96 observations. DeepSeek's 58/124 ms cannot be reproduced
with that algorithm and journal. Its approximately 1.2 s movement cost and
large scheduling delays are broadly consistent with the artifacts.

That journal contains 234 adjacent timestamp inversions. The old analysis
also accepts MAC-only and MAC+IP events interchangeably and can associate a
late update with an earlier move after the robot has moved again. The new
analysis sorts receipt timestamps, requires the same MAC+IP NLRI, next hop
and mobility sequence at both leaves, and censors observations at the next
move of that robot. Unknowns remain in coverage denominators.

| Run | Exact-route median / p95 | Timing coverage | All-leaf RIB evidence |
| --- | --- | --- | --- |
| fcae048a17fa | 163.6 / 275.0 ms | 80 / 96 | 24 / 32 moves |
| f8d9a9bd5e5a | 175.9 / 348.5 ms | 74 / 96 | 22 / 32 moves |

Both have zero full-state confirmations: the required state samples were
not saved. Unknown does not mean that the control plane failed.

CPU samples are approximately two-second averages, often including warmup.
The process labeled collector includes movement workers. Low average bgpd
CPU does not exclude short stalls; high collector CPU does not isolate
monitoring overhead. These runs do not prove that BGP is unconstrained or
that the ceiling is purely monitoring, Python, or kernel cost.

The saved `capstone-monitor-sweep` contains four 10-second staggered runs
(two reference, two full), not the claimed 10/2/1-second sweep. Both full
runs delivered 0.8 moves/s with scheduling p95 21.3/14.4 ms. Exact-route p95
is 149.1/168.5 ms with coverage 69/72 and 72/72. Reference runs have no BMP
coverage by design. The 2- and 1-second sweep claims remain unverified.

## What the UI now measures

- Main graph: exact-route local-to-remote receipt differences. It excludes
  attachment preparation but retains differential BMP export/delivery delay.
- Route-delay target: user-selected (default 250 ms), with exceedances and
  unknowns shown separately. This is an experimental target, not a standard.
- All-leaf RIB evidence: attachment to matching Loc-RIB observations at every
  leaf plus withdrawal of the previously local route on the old leaf.
  Loc-RIB selects paths per RD; this alone does not prove the per-VNI winner.
- Optional full-state verification: additionally requires each leaf's
  per-VNI overall BGP best path and MAC local/remote state, including the
  old leaf becoming remote. The timestamp is a sampled upper bound, not an
  exact convergence instant or proof of simultaneous state. Rapid moves
  can outrun the two-queries/second aggregate budget; then results stay unknown.
- RT-2 activity: received BMP records across leaves, not wire packet counts.
  Old journals were deduplicated, so their counts are retained records only.
  New journals retain duplicate records. Missing mobility community means
  sequence zero under RFC 7432. Sequence drops and path reversals are
  investigation signals, not proof of a protocol race.
- Observer quality: new records measure local collector pipeline lag. This
  excludes time inside bgpd and before socket receipt. FRR BMP source time
  is derived from a seconds-resolution uptime; do not interpret its
  fractional wall-clock representation as millisecond precision.
- Log check: precise saved bgpd local-route eviction messages can be matched
  to old-leaf withdrawal receipt. This checks only those sampled transitions.
  Existing bgpd logs are copied at shutdown; debug logging is not enabled.
  Old runs have no usable logs, so no millisecond noise bound is claimed.

Use the same collection profile, topology, build and achieved workload for
comparisons. Full state polling adds overhead; do not compare it directly
with BMP-only measurements. Missing/gapped timings and unsustained load
prevent a claim of capacity. The graph can show observed delay degradation;
isolating its cause still requires controlled repeated runs.

## Implementation decisions

The staggered scheduler now dispatches ready hosts without waiting on a
busy host and uses at most 64 workers. Coordinated bursts retain their common
starting gate and wait for previous movement operations to finish. Overlapping
those same robots would change the workload and invalidate movement ownership.
Old-link confirmation, readiness checks and ARP acknowledgment remain: the
saved evidence does not justify removing them or shortening retry budgets.
No claim of improved burst throughput is made without live validation.

Replay with:

```sh
python3 tests/topotests/bgp_evpn_capstone/audit_control_plane.py /path/to/run --output /tmp/audit.json
```

The dashboard exports the corrected performance JSON; legacy `results.csv`
remains the older attachment-based assessment. New completed runs also save
`control_plane.json`. Unit tests cover identity/sequence mismatches, timestamp
ordering, censoring, gaps, full-state evidence, precise log matching and
scheduler independence. Live validation is intentionally left to the user.
