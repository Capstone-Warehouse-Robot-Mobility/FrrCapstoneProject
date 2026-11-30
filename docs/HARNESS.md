# Lightweight mobility harness

The timed experiment now uses pre-opened Linux sockets instead of per-move
`ip`, `nsenter`, and Python processes. A short-lived helper opens each socket
inside its namespace before the workload; descriptor transfer keeps its namespace
association in the parent. No helper remains running per robot and no worker
thread changes network namespaces. No new Python dependencies are needed.

Experiments default to `mobility: "prewired"`. Each robot has one isolated
Linux access bridge connected to its stable eth0 and a pre-created veth path to
each mobile leaf. All leaf endpoints are disabled before bridge setup; only the
original attachment is enabled. Controller connectivity is unchanged.

All leaf links stay up. During a move, the old leaf's bridge port is set to
`disabled` through acknowledged Netlink and read back; only then is the new port
set to `forwarding`. A disabled port passes no traffic in either direction, so
this keeps break-before-make and leaves the robot disconnected if activation
fails. It also keeps the old leaf's FDB entry, so the old route stays until the
new leaf advertises a higher mobility sequence, as in a silent roam. Downing the
link instead withdraws the old route within about 100 ms, and any later first
ARP is then processed as a new MAC with no sequence number and no DAD. Moves
without a sequence are counted in `moves_without_mobility_sequence`. Namespace
mobility still removes the port, so it does not exercise this path.

The kernel can silently return a disabled port to forwarding: `ip link ... type
bridge_slave` commands, the port's carrier or link recovering, or a bridge
restart. Link recovery is deferred, so disabling a port right after bringing it
up can lose that race; setup therefore waits for each parked port to be enabled,
with learning and flooding off, and disables it last. A port returning to
forwarding would attach a robot to several leaves and loop broadcasts through the
fabric, so the harness reads every port's state after setup and before the
workload, and aborts if a robot could forward through more than one leaf.
 Readiness and matching gateway ARP confirmation remain required. There
are no per-move subprocesses, namespace migrations, or FRR configuration changes.
Interface indexes are cached outside the measured workload.

`mobility: "namespace"` retains the migration implementation for comparisons.
The sweep CLI accepts `--mobility prewired|namespace`; sweep aggregation keeps
these methods separate. Both methods use actual learning traffic and ordinary
FRR EVPN processing. Attachment timing is recorded after new-link activation;
`stimulus_sent` records the first successful ARP send syscall completion.

Each leaf's request socket is locked only for one kernel request/reply exchange.
The scheduler permits only one outstanding operation per robot and waits for
worker completion instead of repeatedly polling every millisecond.

New journal phases: detached, access_ready, stimulus_sent. stimulus_sent is the
monotonic time immediately after the first successful socket.send; it is a
userspace send timestamp, not a hardware packet-transmission timestamp. Old
pending ARP replies are drained first.

Each stimulus sends three ARP requests 200 ms apart, even after a gateway reply.
A remote NOARP neighbor can reject the first request and disappear only when its
old route is withdrawn; a later request then learns the IP locally. A gateway
reply proves reachability only. A move with no destination MAC+IP advertisement
is counted in `moves_without_mac_ip` and its outcomes stay `not_observed`.

The spacing is harness behavior, not control-plane latency: `announcement_ms` is
at least 400 ms, and `local_export_ms` and convergence include the wait for the
request that learned the IP (about 250 ms when the second request does). Do not
compare those stages directly with runs from before this change.
Remote propagation is measured between BMP receipts and is not affected.

Setup priming stops at the first gateway reply (`--until-reply`), retrying only
if no reply arrives. No old remote neighbor exists to block learning there, and
serial 400 ms windows across many robots can outlast neighbor aging.

Neighbor aging is deliberately disabled for the length of a run. Linux shares
one neighbor table across namespaces; at `gc_thresh1` (128) entries it removes
those unused for `gc_stale_time` (60 s), and Zebra then withdraws MAC+IP routes
for robots that never moved. Each leaf's L2 bridge therefore sets `gc_stale_time`
beyond the run length. Do not use these runs to study silent-host aging.

Each robot's persistent ARP socket has a kernel filter that delivers only ARP
replies targeting that robot. The network still carries every request, so
learning and BGP are unaffected. Without it, each socket receives every broadcast
and Python discards them one at a time, which at 64 robots delayed the first ARP
by about 285 ms. Announcement and convergence from high-scale runs before this
filter include that delay and are not directly comparable.

The learning warnings need BMP. `moves_without_mac_ip` and
`unexplained_withdrawals` are empty for the `reference`, `fdb` and `state`
profiles, because an absent route there is unmeasured rather than missing.

`gc_thresh2` (512) and `gc_thresh3` (1024) still apply, at about 125 and 250
robots with four entries each. Larger runs must raise these on the host. A leaf
withdrawing its own route for a robot still attached to it is counted in
`unexplained_withdrawals` and raises an alert.

Results retain bmp_ms measured from attachment and add:
- attach_to_stimulus_ms: preparation after attaching.
- stimulus_to_bmp_ms: learning plus control-plane and collection delay. Empty
  if the first matching route was observed before the explicit stimulus.
- local_to_remote_bmp_ms: difference between local and remote BMP receipt,
  not a pure internal BGP timer. Can be negative if collection order differs.

The achieved-rate duration now includes the final announcement completion.
A warning marks runs below 95% of requested rate. Do not infer control-plane
capacity from an undelivered workload, or pure collection latency from BMP's
one-second-resolution source timestamps.

## Follow-up investigation (2026-11-05)

Run 2b221ca6728e completed 32/32 moves at 5.06/s against a requested 8/s.
The analyzer formerly chose the newest move before checking its destination;
updates received after the next move started were discarded. Destination-aware
association restores 15 observations from the unchanged journal. Reanalysis:
93 within deadline, 3 not observed, no late observations, attachment-to-BMP
p95 741 ms. All three unknowns belong to move 18 (robot5). Their absence in the
journal does not prove a BGP failure: transient state, BMP compression, and
collection/matching limitations still need to be separated. Repeated visits to
the same VTEP cannot be perfectly disambiguated without route-generation data.
The original derived results are backed up beside the corrected lab results.

An isolated two-namespace probe, without FRR or BMP, measured roughly 16–22
namespace migrations/s with one worker and 16–17/s with eight workers. Increasing
concurrency did not improve aggregate capacity. An isolated port down/up probe
measured about 310 pairs/s (median 2.13 ms); this was not an end-to-end robot or
EVPN benchmark. Probe source is /tmp/probe-mobility-cost.py in the workspace and
lab container. Temporary namespaces and sockets were removed after each probe.

Recommended next prototype: pre-create access links to leaves and switch the
active connection by disabling the old link, confirming completion, and enabling
the new one. Preserve one active connection, a stable robot MAC/IP, gateway ARP
confirmation, and break-before-make. This changes the access topology and must be
validated against the existing migration path for equivalent EVPN learning,
withdrawals and mobility sequences before using it for capacity claims. Port
switching microbenchmarks alone do not demonstrate sustained 128 moves/s.

## Prewired validation (2026-11-05)

The proposed access-link prototype is implemented and is now the default.
Both validation runs used eight robots, four mobile leaves, staggered moves,
one-second intervals, BMP-only monitoring, capture off and a two-second deadline.

| Run | Cycles | Completed | Completed/s | On time | Late | Unknown | BMP p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| a3dd79ef5e35 | 4 | 32/32 | 6.70 | 96 | 0 | 0 | 857 |
| 250330ceab38 | 16 | 128/128 | 6.96 | 381 | 0 | 3 | 1013 |

Both live suites passed all nine tests, with zero generator failures or recorded
collection gaps. Short-run move phases preserve old-down before new-up on every
move; source and remote BMP observations include real mobility sequence changes.
The sustained run had scheduling p95 2037 ms, so the requested 8/s was not fully
sustained. The three unobserved outcomes remain unknown, not successful or late.
These runs validate the implementation but do not demonstrate 128 moves/s or
complete behavioral equivalence in every transient case. Raw runs are stored in
the lab under /tmp/capstone-prewired/<run_id>.

## Default movement pattern

The default is now `pattern: "burst"` in the backend, sweep CLI and experiments
page. All active robots receive the same scheduled time in each cycle (for
eight active robots at a one-second interval: eight at t=0, eight at t=1, etc.).
Different robots execute on separate workers, with one in-flight move per robot.
These are simultaneous requests, not a real-time guarantee that every Linux
interface changes at precisely the same instant. Actual start-time spread must
be checked in the journal. `pattern: "staggered"` remains available explicitly.
The earlier prewired validation runs above used staggered requests.

Burst launch now uses a worker barrier: every active robot's worker must be ready
before the group is released. A burst uses one worker per active robot. The next
burst waits for the previous group's movement/ARP work to complete, while still
using absolute requested cycle times to report scheduling delay. It does not
wait for BGP convergence. Staggered mode retains its bounded worker dispatcher.
The first burst run f8d9a9bd5e5a predated this coordinated launch: despite shared
scheduled times, its actual start spreads were 23, 237, 339 and 986 ms. Its 96/96
on-time BMP observations do not establish precisely coordinated burst behavior.

Coordinated burst validation fcae048a17fa: 32/32 moves completed, 96/96 remote
observations within the attachment deadline, no generator failures or collection
gaps. BMP attachment-to-receipt p95 was 1235 ms. Measured per-group worker start
spreads were 39.7, 9.2, 191.9 and 70.2 ms despite the common release barrier;
the barrier synchronizes release, not real-time CPU execution. Completed rate
was 4.98/s against 8/s requested, with scheduling p95 1523 ms. This validates
coordinated requests and ordinary EVPN observations at the delivered load, not
sustained one-second burst delivery or 128 moves/s. Live pytest: 9 passed.
Unit suite after burst changes: 42 passed, 3 skipped.

## Control-plane monitoring and graphs

The graphs page is at `/experiments/control-plane`, linked from the dashboard
sidebar. `timeseries.py` builds it from a run's journal, so it also works on
older runs. Anything a run did not record shows as "not measured".

Dashboard runs now default to the `bmp_fdb` profile, which collects BMP and
kernel FDB events without vtysh state sampling. Its FDB listeners skip VXLAN
flag updates that carry no destination, which cuts FDB records from about 9 to
4 per move at 110 moves/s. `BMP_PROFILES` and `FDB_PROFILES` in `experiment.py`
define what each profile collects, including whether routers load BMP.

`router_observer.py` samples per-thread CPU and BGP socket queues every second,
and Zebra's dataplane queue every 5 seconds. These are saved as `thread_cpu.csv`
and `queues.csv`.

A run's results only count if all four trust checks hold. Graph 1 leaves out
any run that fails one, unless "Also show untrusted runs" is ticked.

| Check | Passes when |
|---|---|
| Load delivered | At least 95% of the requested moves/s, with no generator misses |
| Observer kept up | BMP routes arrived, with collector lag P95 of 1 s or less |
| Registered as MAC moves | At most 1% of moves lack a mobility sequence |
| No data gaps | No collection gaps were recorded |

If BMP routes arrive late or not at all, the learning and sequence counts are
reported as unknown, so an empty result cannot read as a clean run.

Validation at 110 robots moving every second for 90 cycles (9,900 moves):

| | Before new sampling (`bmp`) | With new sampling (`bmp`) | `bmp_fdb` |
|---|---|---|---|
| Moves per second | 110.0 | 110.0 | 110.0 |
| Moves with no mobility sequence | 0 | 0 | 0 |
| Propagation P95 | 102.8 ms | 102.7 ms | 102.3 ms |
| Convergence P95 | 594.7 ms | 602.8 ms | 604.3 ms |
| Collector pipeline P95 | 19.9 ms | 19.5 ms | 19.5 ms |
| Average bgpd CPU | 1.26% | 1.23% | 1.26% |
| FDB entries measured | not collected | not collected | 29,700 of 29,700 |

These are single runs. They show the new sampling caused no visible change at
this load, not that the overlay has a limit here: the busiest thread peaked at
4%, so the overlay has not yet been overloaded.
