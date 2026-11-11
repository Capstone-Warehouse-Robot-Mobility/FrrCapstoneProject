# Control-plane findings from the scale experiments

Running notes from the scale sweep started 2026-11-09. Each finding lists
where the fault is, the evidence, and how sure we are. Run IDs refer to
directories under `/tmp/capstone-auto` in the `frr-dev` container.

Setup: 4 leaves, 2 spines, FRR `10.8.0-dev`, prewired robot mobility, BMP with
route mirroring (`CAPSTONE_DEFER_BMP=1`), staggered and burst move patterns at
2 moves/s on average.

## 1. FRR control plane: IP not re-learned after a move (MAC+IP RT-2 missing)

**Classification:** FRR control-plane defect (zebra EVPN neighbor handling).
Impact is in the data plane: the moved host's IP is unreachable fabric-wide.

**Symptom.** After a robot moves to a new leaf, that leaf advertises the
robot's MAC-only RT-2 within ~70 ms, but does not advertise the MAC+IP RT-2.
The old leaf correctly withdraws its MAC+IP route, so for that window no leaf
advertises a host route for the robot's IP. The MAC+IP route appears only when
the robot next sends ARP. In our harness that is the robot's next move, so the
outage equals the per-robot move interval (8 s at 16 robots, 32 s at 64).

**Mechanism.**

1. Before the move, the new leaf holds the robot's IP as a *remote* neighbor.
   zebra installs remote neighbors as `NUD_NOARP`
   (`zebra/zebra_dplane.c`, remote neigh install, `DPLANE_NUD_NOARP`).
2. Linux does not let a received ARP override a `NOARP` entry; only an
   administrative (netlink) update can. The robot's arrival ARPs therefore do
   not create a local neighbor while the remote entry exists. The MAC is still
   learned in the bridge FDB, which is why the MAC-only route is sent.
3. When the MAC becomes local, zebra intentionally leaves remote neighbors in
   place (`zebra/zebra_evpn_neigh.c`,
   `zebra_evpn_process_neigh_on_local_mac_change`): *"The action for remote
   neighbors is TBD. NOTE: We can't simply uninstall remote neighbors as the
   kernel may accidentally end up deleting a just-learnt local neighbor."*
4. When the old leaf's withdrawal arrives, zebra deletes the remote neighbor
   (`zebra_evpn_neigh_remote_uninstall`) and does not probe the host. If the
   host has stopped ARPing, nothing re-learns the IP. FRR's comments expect
   *"the dataplane component or an external neighmgr daemon to probe existing
   hosts"*. Cumulus Linux ships such a daemon (`neighmgrd`); plain FRR does not.

**Trigger.** A race between BGP convergence and the host's ARP burst. The
failure happens when the old leaf's withdrawal reaches the new leaf after the
host's last ARP.

**Evidence** (16- and 64-robot staggered runs `9260b0eb9bab`, `cc6439e81659`):

| Old leaf's withdrawal reached the new leaf | IP learned < 2 s | IP not learned |
|---|---|---|
| before the robot's last ARP | 306 | 0 |
| after the robot's last ARP | 4 | 10 |

Nine of the ten failures had the withdrawal arrive 20 to 250 ms after the
last ARP (the harness sends 3 ARPs over ~400 ms). The tenth (robot32) saw the
withdrawal ~32 s late; see finding 2. Failure rate from this mechanism: 3/64
moves (4.7%) at 16 robots, 6/256 (2.3%) at 64 robots staggered. Route churn per move was
unchanged (36 RT-2 advertisements and 36 withdrawals per move), so this is a
correctness problem, not overload.

**Confirmed in zebra's debug log** (diagnostic run `854adb83969f`, with
`debug zebra vxlan` and `debug zebra kernel`; robot5 moving leaf1 to leaf2,
times on leaf2, UTC 15:26):

| Time (s) | zebra log on leaf2 |
|---|---|
| 41.051 | robot5 sends its first ARP (harness record) |
| 41.067 | `Rx RTM_NEWNEIGH AF_BRIDGE ... MAC 02:00:00:00:00:05`: kernel learns the MAC on eth-robot5 |
| 41.070 | `UPD MAC ... curFlags REM` then `Send MACIP Add ... IP (null) seq 1`: MAC-only route sent |
| 41.070 | `Processing neighbors on local MAC ... ADD`: the TBD function; nothing done for the remote IP |
| 41.05-41.45 | robot5's three ARPs: no `RTM_NEWNEIGH` for 45.0.1.5 at all; the kernel ignored them |
| 41.865 | `Recv MACIP DEL ... IP 45.0.1.5 Remote VTEP 10.0.0.1 from bgp`: old leaf's withdrawal arrives |
| 41.882 | `Tx RTM_DELNEIGH ... Neigh 45.0.1.5`: zebra deletes the stale neighbor |
| after | no probe and no further neighbor event; the IP stays unadvertised |

The kernel `NOARP` behavior is confirmed empirically here: three ARPs from the
host produced no neighbor update while the remote entry existed.

**Slower control plane, more failures.** With debug logging on, zebra is
slower and withdrawals are processed later. The failure rate in the otherwise
identical 64-robot burst rose from 9/256 (3.5%) to 55/256 (21%). This run's
timings are not used as measurements.

**Every move is affected, not just the failures.** Time from the robot's
first ARP to the destination leaf advertising each route, 255 moves in
`cc6439e81659` (ARPs are sent at 0, 200 and 400 ms):

| Destination leaf advertises | 0-100 ms | 400-500 ms | 500-700 ms |
|---|---|---|---|
| MAC route | 250 | 1 | 0 |
| MAC+IP route | 6 | 227 | 16 |

In 227 of 255 moves the first two ARPs were ignored and the IP was learned
only from the third and last ARP: the stale remote entry was still present for
the first two, and the old leaf's withdrawal usually lands between the second
and third. So every move pays about 400 ms extra for IP learning, which is most
of the end-to-end median (592 ms). BGP propagation itself, from the
destination leaf to the other leaves, is 116 ms median, 177 ms P95, 420 ms
max, with no outliers and no drift across burst waves.

Implication: a typical host sends a single gratuitous ARP when it moves. With
plain FRR the first ARP is almost always ignored, so nearly every move would
leave the IP unadvertised until the host next sends ARP. The harness's three
spaced ARPs hide most of this.

**Burst run** (`00d20b009818`, 64 robots, all moving at once every 32 s):
9 of 256 moves (3.5%) not learned. Seven fit the split above. In the other two
the old route's withdrawal reached the new leaf's bgpd 3 ms and 68 ms before
the last ARP. The kernel neighbor is removed only after bgpd hands the
withdrawal to zebra and zebra programs the kernel, which can lag under a
64-move burst, so these likely fit the same mechanism. Not yet proven: needs
zebra timestamps from a debug run.

**A host that sends one gratuitous ARP usually loses its IP.** Run
`84e093cca599` repeated the 64-robot burst with each robot sending a single ARP
per move instead of three (`CAPSTONE_ARP_ATTEMPTS=1`). On the lab VM, 141 of
248 classifiable moves (57%) did not get the destination leaf's MAC+IP route
within 2 s, against 9 of 256 (3.5%) with three ARPs; 33 moves never got it
before the run ended. MAC+IP advertisements fell to 15.5 per move (from 18)
while MAC advertisements stayed at 18. The rate is specific to this machine;
the direction confirms that the three-ARP harness hides most of the problem.

**Worse with scale.** At 128 robots in burst (`6b87c6fad6fd`, all 128 move
at once every 64 s, same 2 moves/s average), 66 of 512 moves (12.9%) did not
learn the IP, up from 3.5% at 64 robots. Route churn per move stayed flat
(36 RT-2 advertisements and 36 withdrawals per move for robot routes), but
BGP propagation from the destination leaf to the other leaves slowed at the
tail (P50 121 to 150 ms, P95 205 to 420 ms, max 335 to 764 ms), so
withdrawals arrive later and lose the race more often.

**Worse with more spines.** The same 64-robot burst with 4 spines instead of
2 (`76988c4ecd3c`, three ARPs per move) left 74 of 256 moves (29%) without the
destination leaf's MAC+IP route within 2 s, against 9 of 256 (3.5%) with 2
spines; 28 moves never got it. Leaf-to-leaf propagation slowed (P50 121 to
145 ms, P95 205 to 361 ms). Route churn per move doubled as expected (72
MAC/MAC+IP routes per move instead of 36, minus the missing MAC+IP adverts).
With 6 spines (`513b923f3fac`) it rose to 129 of 256 (50%), 44 never
learned, and propagation slowed further (P50 391 ms, P95 1,035 ms). MAC routes
per move scaled exactly with spine count (18, 36, 54 per route type). On this
VM, more spines also means more routers sharing the same 4 CPUs, so these runs
cannot separate the effect of fan-out from CPU contention.

**Correction: build speed matters a lot.** All runs above used an FRR build
configured with `--enable-gcov` (coverage instrumentation), which slows every
daemon. Rebuilt from FrrCapstone with the cookbook's options plus
`--enable-dev-build` (no gcov), the same 64-robot burst tests on the same VM
gave:

| Test | gcov build | normal build |
|---|---|---|
| 2 spines, 3 ARPs | 3.5% (`00d20b009818`) | 0 of 256 (`44712d03806f`) |
| 2 spines, 1 ARP | 57% (`84e093cca599`) | 136 of 256, 53% (`e3b49a6baf45`) |
| 4 spines, 3 ARPs | 29% (`76988c4ecd3c`) | 7 of 256, 2.7% (`17556598458b`) |

With the faster build the old leaf's withdrawal reaches the new leaf sooner
(median 286 ms with 2 spines, 310 ms with 4, against 353 and 571 ms), usually
before the robot's third ARP, so the race is rarely lost when the host sends
three ARPs. Most of the earlier "more spines" effect was the slow build and
CPU contention. With a single ARP there is no later ARP to win the race, so
about half of the moves still lose the IP on the normal build.

**Expected scaling behavior.** Anything that slows withdrawal propagation
(burst moves, more robots, more spines) should raise the failure rate. Tracked
per run below.

**Possible fixes** (not yet applied):
- zebra: in `zebra_evpn_neigh_remote_uninstall`, if the MAC is now local,
  install the neighbor as `NUD_PROBE` instead of deleting it, so the kernel
  ARPs the host and learns it locally.
- Without patching FRR: a small neighbor-manager helper on each leaf that
  probes the host when a remote neighbor is removed while its MAC is local.

**Confidence.** High: timing correlation across runs, the FRR code path, and
zebra's own debug log of a failing move all agree.

**Known upstream: FRR issue #14156**, "EVPN VM Mobility - question to replace
NOARP neighbor" (opened 2023-08-06, still open, no fix merged).
https://github.com/FRRouting/frr/issues/14156
It reports the same root cause: the remote neighbor installed as `NOARP` from
an EVPN type-2 route is not replaced by the migrated host's gratuitous ARP.
pbrisset reopened it in February 2025 ("The problem is still there and proper
solution is needed"). In August and September 2025 louis-6wind confirmed the
kernel never updates `NOARP` entries from ARP and proposed switching zebra's
entries to `STALE` with the `extern_valid` flag (Linux 6.17 or later), or
delegating to an external daemon (neighsnoopd); pbrisset objected to relying
on neighsnoopd (November 2025).

What these experiments add to #14156:
- It is a race, not a deterministic failure: the host recovers when the old
  leaf's BGP withdrawal reaches the new leaf before the host's last ARP, and
  loses its IP otherwise (306/306 versus 10/14), with paired success and
  failure traces from the same run (Appendix A).
- zebra never recovers on its own: it deletes the stale entry and sends no
  probe (Appendix A.1).
- Rates under load: 2 to 5% of moves normally, 21% when zebra is slowed,
  burst worse than staggered.
- Every move pays ~400 ms: the IP is learned only from the host's last ARP
  in 227 of 255 moves, so a host sending one gratuitous ARP would almost
  always lose its IP.
- The old leaf later re-advertises a stale MAC+IP when the host moves on.
- The lab kernel is 5.15, so the `extern_valid` approach would not apply
  here; a zebra-side probe (as RFC 9721 suggests) would.

**Related upstream reports and standards.**
- RFC 9721 (EVPN-IRB extended mobility) says that after a host move a PE MAY
  trigger an ARP/ND probe to clear or re-learn a stale neighbor. FRR does not
  probe here; the fix above is the standards-suggested behavior.
  https://www.rfc-editor.org/info/rfc9721/
- FRR issue #21473: after VM live migration, a stale FDB entry and no MAC/IP
  route left the VM unreachable. Same symptom in production.
  https://github.com/FRRouting/frr/issues/21473
- SONiC PR #30398 changes how zebra handles remote EVPN neighbors so the kernel
  learns a normal neighbor when the host answers; it hits the same
  remote-versus-local neighbor conflict on a host move.
  https://github.com/sonic-net/sonic-buildimage/pull/30398

**Refinement.** The late MAC+IP advertisements in the runs come from the leaf
the robot has already left (for example leaf2 advertised robot9's IP at
96.45 s, after robot9 had moved on to leaf3). The robot's ARP at its next leaf
floods over VXLAN back to the previous leaf, where the remote neighbor is
already gone and the stale MAC is still local, so zebra finally advertises a
stale MAC+IP with the older sequence number. The IP is never learned while the
robot is attached to that leaf.

**Also present in burst runs.** Earlier 64-robot burst runs in
`/tmp/capstone-clean` show 13 to 20 such stale advertisements each
(`d8df6b28da5d`, `15ed7f2fddca`, `3b96ae3d2f76`), more than staggered runs,
as expected if slower withdrawals widen the race.

### Fix tested: do not install remote neighbors, and re-read the kernel

Patrice's patch makes `zebra_evpn_rem_neigh_install` stop installing remote
L2VNI neighbors in the kernel, so no `NOARP` entry blocks the host's ARP.

**On its own it did not fix the problem** (normal build, 64 robots, burst):
134 of 256 moves (52%) still lost the IP with one ARP (`2bdd3c886776`),
against 136 unpatched. zebra's debug log (`frr-debug-leaf2.log`, run
`8ad4cbf7ed29`, robot5 moving leaf1 to leaf2) shows why:

- 22:30:51.23 `Rx RTM_NEWNEIGH ... IP 45.0.1.5 ... state 0x4`: before the
  move, leaf2's kernel had already learned robot5's IP from ARP traffic
  flooded from leaf1 (the patch now allows that).
- 22:31:12.30 robot5 arrives: MAC learned, MAC-only route sent. Its ARP
  produces no neighbor event, because the kernel entry already has that IP
  and MAC, so zebra is not told.
- 22:31:12.53 `Recv MACIP DEL ... IP 45.0.1.5`: the old leaf's withdrawal.
- 22:31:12.55 `Tx RTM_DELNEIGH ... Neigh 45.0.1.5`: zebra still deletes the
  remote neighbor from the kernel, which removes the entry for the host.

**Extension** (`patches/zebra-remote-neigh-no-install-plus-relearn.diff`,
includes Patrice's change):
1. `zebra_evpn_neigh_uninstall`: do not delete remote neighbors from the
   kernel, since they are no longer installed.
2. `zebra_evpn_neigh_remote_uninstall`: after removing a remote neighbor whose
   MAC is now local, call `dplane_neigh_read_specific_ip` so an entry the
   kernel already learned from the host is taken as local and advertised.

| Test (64 robots, burst) | Unpatched | Patrice's patch | Patch + extension |
|---|---|---|---|
| 2 spines, 1 ARP | 136 of 256 (`e3b49a6baf45`) | 134 (`2bdd3c886776`) | **0** (`d600ef40104c`) |
| 2 spines, 3 ARPs | 0 (`44712d03806f`) | 6 (`e814a94bb8c8`) | **0** (`9ac77cbe83e1`) |
| 4 spines, 3 ARPs | 7 (`17556598458b`) | 34 (`1e50437be7f9`) | **0** (`0a6535afccc0`) |

With the extension, 252 of 256 single-ARP moves had the withdrawal arrive
after the robot's only ARP and all of them kept the IP; route churn stayed
36/36 per move (72/72 with 4 spines); the 10 lab tests passed in every run.

FRR's own EVPN topotests on the patched build: `bgp_evpn_rt5` (28 passed),
`bgp_evpn_vxlan_macvrf_soo_topo1` (19 passed) and `bgp_evpn_vxlan_topo1` (25
passed, 1 failed); `bgp_evpn_overlay_index_gateway` skipped here. The failure
is `test_remote_neigh_uninstall_on_vxlan_down`, which asserts that the remote
neighbor is installed in the kernel ("PE1 missing extern_learn neighbor
10.10.1.56 on br101"). That is the behavior the patch removes on purpose, so
the test would need changing if the patch is adopted; it also shows upstream
relies on these kernel entries.

**How long robots were unreachable by IP.** For each robot, the time during
the workload when no leaf's BGP table (BMP Loc-RIB) held its MAC+IP route
(normal build, 64 robots, burst, about 105 s of moves):

| Run | Robot-time with no IP route on any leaf |
|---|---|
| Stock, 1 ARP (`e3b49a6baf45`) | 61%, up to 65 s per robot |
| Stock, 1 ARP, ARP suppression on (`e6cbda856748`) | 61% |
| Stock, 3 ARPs, ARP suppression on (`390c5f9993f3`) | 1%; 2 robots still missing at the end |
| Stock, 3 ARPs (`44712d03806f`) | 1% |
| Patch + extension, 1 ARP (`d600ef40104c`) | under 0.1% (4 robot-seconds) |
| Patch + extension, 3 ARPs (`9ac77cbe83e1`) | under 0.1% |

ARP suppression (`neigh_suppress on` on the L2VNI VXLAN port) changes how the
failure looks but not how much: without it, the old leaf later re-advertises a
stale MAC+IP when the robot's next ARP floods back to it (pointing at the wrong
leaf); with it, that flood is suppressed and 128 of 256 single-ARP moves never
got a MAC+IP advertisement from any leaf until the robot moved again.

Not covered with the patch: ARP/ND suppression (not enabled in this lab; without remote
neighbors in the kernel, a leaf can no longer answer ARP for remote hosts),
IPv6/ND, EVPN multihoming, and a host that sends nothing at all after moving
(the extension only adopts an entry the kernel already has; it sends no probe).
Finding 4 is unaffected.

## 2. Under investigation: a leaf re-advertises a stale MAC and wins

**Classification:** probable FRR control-plane defect; cause not yet proven.

**Symptom.** A leaf that does not host the robot advertises the robot's MAC
(and MAC+IP) as local, with a sequence number equal to or higher than the
robot's true leaf, so the fabric points the robot at the wrong VTEP until its
next move.

**Cases** (scan of 42 archived runs, 2 found):
- `cc6439e81659` (64 staggered): robot32 moved leaf4 to leaf1 at 169.3 s (its
  first move; it had never been on leaf2). leaf1 advertised MAC+IP with
  sequence 1. About 500 ms later leaf2 advertised robot32's MAC and MAC+IP as
  its own with sequence 2. The higher sequence won: leaf1 withdrew its own
  route and every leaf pointed robot32's IP at leaf2 for 32 s, until the next
  move.
- `d8df6b28da5d` (64 burst, with FDB recording): robot37 moved to leaf1 at
  180.8 s; leaf2 advertised robot37's MAC as local with sequence 4 at 180.87 s.
  The FDB record shows leaf2's bridge learned robot37's MAC on an access port
  only once, at 132 s, when the robot was really there. No new local learn on
  leaf2 at 180.8 s. So leaf2's control plane re-advertised a stale local entry
  about 70 ms after the true leaf advertised, rather than a port wrongly
  forwarding (a harness fault).

**Not yet known.** Why zebra on leaf2 treats the MAC as local at that moment.
Candidates: a stale local FDB entry left on the disabled access port (the
harness roams silently, without link down, so the old leaf's FDB entry is not
flushed), or zebra's handling of a remote update for a MAC it still holds as
local. Next step: a diagnostic run with zebra EVPN and kernel debug logging
(`CAPSTONE_EVPN_DEBUG=1`) and FDB recording, to capture zebra's decision.

Closest upstream item: FRR PR #23629 (sequence and sticky handling when a
remote MAC is learned locally). https://github.com/FRRouting/frr/pull/23629

## 3. bgpd blocks for tens of seconds freeing a large clear-node queue

**Classification:** FRR performance defect in bgpd (`lib/workqueue.c`), a
potential control-plane problem. As observed it only delayed shutdown, after
the router's BGP sessions were already down, so it did not affect routing. It
would become a control-plane problem if the same blocking happens when a peer
is deleted on a running router (not yet reproduced).

**Symptom.** In the 16,000-host injected-churn run (`fa290098ce95`, on the lab
VM), leaf1's bgpd did not exit within 15 s of SIGTERM. The topotest framework
then sent SIGBUS to force a core dump (`exec.log`: `16:48:01,404 WARN: topo:
leaf1: sending SIGBUS to: bgpd`), which pytest reported as a bgpd crash. The
other routers exited normally.

**Where it was stuck.** The core shows bgpd in
`bgp_exit -> bgp_delete -> peer_group_delete -> peer_delete ->
bgp_clear_node_queue_drain (bgpd/bgp_route.c) -> work_queue_free_and_null ->
work_queue_item_remove -> work_queue_item_dequeue (lib/workqueue.c:51)`,
freeing the work queue `clear eth-spine1` with 15,960 items still queued. The
queue itself was intact: all 15,961 items walked cleanly in the core, so this
is not memory corruption.

**Cause.** `work_queue_free_and_null` removes items from the tail
(`work_queue_last_item`), and `STAILQ_REMOVE` of the last element of a
singly-linked tail queue walks the list from its head. Freeing an n-item queue
therefore takes about n^2/2 steps: about 127 million list walks for 16,000
items, all on bgpd's single event-loop thread.

**Why it matters.** `bgp_clear_node_queue_drain` runs from `peer_delete`, not
only at shutdown. Deleting a peer while it is still clearing a large table
would freeze bgpd's event loop for as long as the queue takes to free; a
freeze longer than the hold time would drop the router's other BGP sessions.
Not yet reproduced outside shutdown.

**Reproduced.** The same forced core dump happened on leaf1 at the end of a
second 16,000-host run with 4 spines (`a2ee02c41725`, started from the UI).

**Running-router test: no impact seen.** With 16,000 hosts loaded
(`c5b2b1d6e774`), deleting leaf1's BGP peer to spine1 (`no neighbor eth-spine1
interface`) took 0.1 s; bgpd answered every probe within 0.76 s during the
following 90 s, and leaf1's session to spine2 stayed up with no drops. So the
blocking was not reproduced on a running router; as observed it only affects
shutdown.

**Running-router test 2: a 2 s freeze, no session loss** (`e229e1816900`,
16,000 hosts, one variant per leaf, bgpd probed 5 times a second for 90 s):

| Variant | bgpd CPU | Longest time bgpd did not answer | Session to the other spine |
|---|---|---|---|
| Shut the peer down, delete it at once | 2.1 s | 0.9 s | stayed up |
| Hard-clear the peer, delete it at once | 1.6 s | 0.9 s | stayed up |
| Delete the peer-group (both peers; bgpd's path at exit) | 2.0 s | 2.3 s | deleted with the group |

Deleting the peer-group froze bgpd for 2.3 s, against a hold time of 9 s. The
tens-of-seconds block has still only been seen at shutdown (again in
`bf86d80e5b51`, `ff5e4550ee7e` and `93bf075e8f7d`), not on a running router.

**Possible fix** (not yet tested): remove from the head
(`STAILQ_FIRST`) in `work_queue_free_and_null`, which makes each removal O(1).

**Evidence.** Core dump, leaf1 bgpd log, pytest log and run results are kept in
`~/capstone-evidence/fa290098ce95-bgpd-crash/` on the lab VM. The bgpd build
also carries local, uncommitted changes to `bgpd/bgp_bmp.c`; the stuck code
path does not involve BMP.

## 4. Stale remote VXLAN FDB entry left when a host becomes local on a leaf

**Classification:** probable FRR control-plane defect (zebra does not remove
its remote FDB entry when a MAC becomes local again). Routing state is
otherwise correct; data-plane impact not yet shown.

**Symptom.** Whenever a MAC changes from remote to local on a leaf (a host
arriving, including one returning to a leaf it had left), that leaf's kernel
keeps zebra's old remote entry on the VXLAN device
(`<mac> dev vni1000 dst <B's VTEP> self extern_learn`) next to the new local
entry. zebra itself shows the MAC as local with the correct, higher sequence,
and every other leaf points at A with that sequence.

**Evidence.**
- Injected hosts (`flap` scenario, 400 hosts, run under `/tmp/capstone-inject`):
  50 of 50 hosts returned after 1 s, 3 s and 10 s all left the stale entry, so
  it is not a timing race. Example, host 02:42:00:00:64:01 back on leaf1 after
  visiting leaf2: leaf1 zebra `Intf: inj0 ... Local Seq: 2 Remote Seq: 1`;
  leaf1 kernel still has `dev vni1000 dst 10.0.0.2 self extern_learn`; leaves
  2-4 show `Remote VTEP: 10.0.0.1 ... Remote Seq: 2`. The injection uses
  administrative `bridge fdb replace`, which keeps zebra's `extern_learn` flag
  on the local entry, so this alone could be a test artifact.
- One-way moves (`move` scenario, 400 hosts): every host that became local on
  a leaf, 100 of 100 per leaf, kept its old remote VXLAN entry. Raw entries
  for host 02:42:00:00:00:01 moved leaf1 to leaf2: leaf2 has `dev inj0 master
  br1000` and also `dev vni1000 dst 10.0.0.1 self`; leaves 1, 3 and 4 have
  `dev vni1000 dst 10.0.0.2 self`, correct.
- Real robots (`84e093cca599`, 64 robots, learned by the bridge itself): the
  end-of-run audit found the same stale entry. That run's counts are not
  reliable (the audit's parser misread device-filtered `bridge fdb` output).
  With the parser fixed, the 4-spine run (`76988c4ecd3c`) found it on 16 of
  16 robots back on their home leaf, on every leaf: 64 of 64. Example, robot1 on leaf1: zebra `Intf: eth-robot1 ...
  Local Seq: 4 Remote Seq: 3`; kernel has `dev eth-robot1 master br1000` and
  also `dev vni1000 dst 10.0.0.4 self extern_learn` (leaf4, its previous leaf).

**Remote leaves are correct.** After one-way moves, and after a hard reset of
spine1's BGP sessions 1 s into a move of 400 or 4,000 hosts, every other leaf
tunnels each host to its new leaf, zebra agrees on every leaf, and each leaf
has the same number of EVPN routes from both spines. No misdirected traffic or
stale routes from the session reset were found.

**Why it may matter.** While the local bridge entry exists, traffic is
forwarded locally and the stale entry is unused. If the local entry ages out
(an idle host), frames for the MAC that reach the VXLAN device could be sent
to the stale VTEP instead of being flooded. This matches the symptom in open
FRR issue #21473 (VM unreachable after live migration with a stale FDB entry).
Not yet demonstrated here.

## 5. With DAD freeze on, a moving host's IP is lost for good when the freeze ends

**Classification:** FRR control-plane defect (duplicate-address detection
freeze recovery). Seen with `dup-addr-detection freeze 30`; FRR's default is
freeze off. Reproduced twice with the same result.

**Runs.** `6b98840ab610` and `f7cb581bd0ea` (diagnostic, with zebra debug logging), normal
build, stock FRR: 16 robots, 12 moves each, 10 s apart. zebra confirmed the
setting (`show evpn json`: `isDetectionFreeze: true, detectionFreezeTime: 30`).
A live checker compared each leaf's zebra MAC and ARP tables with each robot's
real leaf every 5 s.

**Result.** No lasting mismatch until duplicate detection fired, then 52 that
never cleared, still present about 93 s after the last move and long after the
30 s freeze. At the end every one of the 52 was an IP entry (39 missing, 13
stale local entries on leaves the robot had left); the MAC entries had
recovered.

**zebra debug log** (`~/capstone-evidence/f7cb581bd0ea/frr-debug-leaf*.log` on the lab VM),
robot1, IP 45.0.1.1, on leaf2 at detection and on leaf1 at the end:

| Time (UTC) | Log |
|---|---|
| 01:52:49.04 | leaf2: `Send MACIP Add ... IP 45.0.1.1 seq 9` |
| 01:52:49.14 | leaf1, leaf3, leaf4: `zebra_evpn_dup_addr_detect_for_neigh: duplicate addr MAC 02:00:00:00:00:01 IP 45.0.1.1 flags 0x22 skip installing, learn count 0 recover time 30` |
| during freeze | robot1 moves to leaf1; its IP is frozen there, so leaf1 does not advertise it |
| 01:53:19.10 | 30 s later, leaf2: `Send MACIP Del ... IP 45.0.1.1 seq 0` |
| 01:53:19.22-.24 | leaf1, leaf3, leaf4: `Recv MACIP DEL ... IP 45.0.1.1 Remote VTEP 10.0.0.2`, then `Del neighbor 45.0.1.1`, including leaf1, which hosts the robot |
| after | nothing for 45.0.1.1 on any leaf: no leaf advertises the IP |

When the freeze ends, the old leaf withdraws the frozen IP and every leaf
deletes it, the robot's current leaf included, and nothing re-learns it: the
same missing re-probe as finding 1, triggered by freeze recovery instead of a
move. The robot stays unreachable by IP until it next sends ARP.

**The finding-1 patch fixes this too.** The same run with
`patches/zebra-remote-neigh-no-install-plus-relearn.diff` applied
(`e43c3fac0ddd`): robots were held at stale locations during the freeze (up to
25 s, which is what freeze is for), then every one recovered: 0 lasting
mismatches at the end, and no robot was without an IP route on any leaf for
more than a second in total. When recovery removes the remote entry, the
patch reads the kernel's local entry for the IP and advertises it.

## 6. zebra silently loses kernel events when its netlink socket overflows

**Classification:** FRR control-plane defect in zebra
(`zebra/kernel_netlink.c`, `netlink_recv_msg()`), root cause shown. Present
since commit `2cf7651f0b` (2022-02-02, "zebra: Make netlink buffer reads
resizeable when needed"). Occurs with zebra's default socket buffer, which is
what the topotests and any zebra started without `-s` use; not seen with the
packaged `-s 90000000` setting.

**Symptom.** When 4,000 hosts appear on a leaf at once, that leaf's zebra
learns the first part of the burst and none of the rest. The kernel holds
every bridge entry. zebra holds the missing MACs only as placeholder
(`Auto Mac`) entries created from the neighbor events, so it sends nothing to
BGP and no other leaf learns those hosts. zebra logs no error and keeps
running. It never re-reads the kernel: a host stays missing until the kernel
sends a new event for it (for example, it moves).

**Runs** (16,000 injected hosts, 4,000 per leaf, 2 spines, normal build):

| Run | Leaf | Local MACs missed | Position in the 4,000-entry burst |
|---|---|---|---|
| `b8af7c6fec61` | leaf2 | 3,149 | 851 to 3,999, one block |
| `93bf075e8f7d` | leaf2 | 633 | 3,367 to 3,999, one block |
| `2da50fe00974` (zebra debug on) | leaf4 | 2,954 | 1,046 to 3,999, one block |
| `cbdbee3ae688` | none | 0 | converged in 25 s |

Three of four attempts failed. In `b8af7c6fec61`, 120 waves of moves followed;
8 hosts that no wave happened to move were still unknown to the fabric 45
minutes after the burst.

**Evidence** (`2da50fe00974`, leaf4, `frr-debug.log` with `debug zebra kernel`
and `debug zebra vxlan`):
- zebra's dataplane thread logged `Rx RTM_NEWNEIGH AF_BRIDGE IF 13` (the host
  port) for exactly 1,046 MACs, the same 1,046 that zebra learned. The last
  one, at 22:09:22.279349, is the first of a MAC's two kernel messages; its
  second message never arrived.
- The thread's next read is at 22:09:22.551388, 272 ms later, and carries
  later events. Nothing from the rest of the burst was ever read.
- No `recvmsg overrun` error was logged and zebra did not exit, which is what
  `netlink_recv_msg()` does when the kernel reports an overflow (`ENOBUFS`).
- The harness is ruled out: one `bridge -batch` call wrote the entries and the
  kernel held all 4,000 on the host port when the run timed out.

**Cause.** Before each read, `netlink_recv_msg()` probes the size of the next
message:

```c
bytes = recv(nl->sock, NULL, 0, MSG_PEEK | MSG_TRUNC);
if (bytes >= 0 && (size_t)bytes > nl->buflen) { ... grow the buffer ... }
status = recvmsg(nl->sock, msg, 0);
```

The kernel reports a receive-buffer overflow once, as `ENOBUFS` on the next
receive call, and then clears it. The probe is that next call. Its error is
ignored, the `recvmsg()` after it succeeds, and the overflow check that
follows never sees `ENOBUFS`. zebra therefore cannot tell that events were
dropped.

`repro/netlink_enobufs_probe.py` shows this without FRR: a netlink socket
with a 64 KB buffer, 4,000 bridge entries added, nothing read.

| Order of calls | First call | Second call | Messages then read, of 4,000 sent |
|---|---|---|---|
| Probe, then read (zebra) | probe: `ENOBUFS` | read: 76 bytes, no error | 169, no error |
| Read only | read: `ENOBUFS` | | 170 |

**Impact.** The same function reads every zebra netlink socket, so a dropped
link, address, neighbor, bridge or route event is lost the same way. Before
2022 zebra exited on this error; now it continues with a kernel view that is
wrong and stays wrong.

**How large a burst triggers it** (`2813df12f4d3` and `31707c334890`, 400 base
hosts; each round adds N new hosts on every leaf in one kernel batch per leaf,
then compares the kernel bridge with zebra's local MACs; 10 rounds per size):

| New hosts per leaf | Default buffer (212,992 bytes): rounds that lost hosts | Hosts lost | `zebra -s 90000000`: rounds that lost hosts |
|---|---|---|---|
| 1,000 | 0 of 10 | 0 | 0 of 10 |
| 2,000 | 0 of 10 | 0 | 0 of 10 |
| 4,000 | 6 of 10 | 14,540 of 160,000 | 0 of 10 |
| 8,000 | 10 of 10 | 96,209 of 320,000 | 0 of 10 |

- leaf1 never lost a host in 40 rounds; leaf2, leaf3 and leaf4 did. leaf1's
  burst is applied first, so the other leaves are also installing leaf1's
  hosts as remote entries while their own burst arrives. The loss needs both
  loads at once.
- With the default buffer, removal events were lost too: after the hosts were
  removed from the kernel (100 at a time), zebra still held 200 (4,000 size)
  and 400 (8,000 size) of them as local across the 10 rounds, so it kept
  advertising hosts that no longer existed.
- The 90 MB buffer that FRR's packaging sets (`tools/etc/frr/daemons`)
  prevented the loss at every size tested. It makes an overflow unlikely; it
  does not make one visible if it happens.

**Not yet known.**
- What stalls the dataplane thread for 272 ms during the burst.
- The burst size or stall needed to overflow a 90 MB buffer.
- No fix has been tested. zebra would need to act on the probe's `ENOBUFS`
  and re-read the kernel's tables.

No matching upstream issue found.

## 7. After zebra alone restarts, bgpd does not send it the EVPN routes again

**In one sentence: when zebra restarts while bgpd keeps running, bgpd does not
re-send its remote MAC and IP routes, so that leaf's zebra knows almost no
remote hosts and its kernel keeps whatever was there before, right or wrong.**

**Classification:** FRR control-plane defect between bgpd and zebra,
reproduced in 3 runs. It needs zebra to restart without bgpd. watchfrr, which
FRR's packaging runs, restarts the other daemons when zebra dies, so a
standard install should not reach this state; the topotests run without
watchfrr. Not tested with watchfrr.

**Runs** (4,000 injected hosts, 2 spines, `zebra -s 90000000`; every host
moves to the next leaf, leaf2's zebra is killed 2 s into the move and
restarted 7 s later; state checked for 300 s):

| Run | Hosts | Wrong 300 s later |
|---|---|---|
| `6d14076c60d6` | silent | 925 of the 1,000 hosts new on leaf2, on every leaf |
| zrestart-dbg (debug log kept in `/tmp/overnight/zrestart-evidence`) | silent | 614 of those 1,000, on every leaf; 1,850 hosts on leaf2 |
| zrestart-talk | re-learned on their port 10 s after the restart | none of leaf2's own hosts; 1,000 other hosts on leaf2 |

bgpd and zebra were both running afterwards and every BGP session stayed
Established.

**Evidence** (leaf2's log with `debug zebra kernel` and `debug zebra vxlan`,
re-enabled 0.25 s after bgpd reconnected to the new zebra):

| Period | Remote MAC/IP routes zebra received from bgpd |
|---|---|
| Before the kill (learn and move) | 20,799 |
| 5 minutes after the restart | 614 |
| Test teardown, when leaf2's first BGP session closed | 7,243 |

- leaf2 has 3,000 remote hosts, two routes each. In the 5 minutes after the
  restart zebra received 614 routes; it received the rest only when a BGP
  session dropped at teardown and bgpd re-ran best path.
- 300 s after the restart, leaf2's zebra answered `% Requested MAC does not
  exist in VNI 1000` for a host on leaf4, while leaf2's kernel still held the
  host's entry from before the restart, pointing at leaf3 where it used to be.
- The 1,000 hosts that moved between other leaves during the outage therefore
  stayed pointed at their old leaf in leaf2's kernel (zrestart-talk).

**Second effect, silent hosts only.** The restarted zebra sent bgpd a delete
for 614 of the 1,000 hosts that were local on leaf2 (`Send MACIP Del ... to
bgp`, 1,228 messages, two per host) and learned 386 as local. bgpd fell back
to leaf1's old route for the 614 and sent it to zebra (the 614 routes above),
and zebra wrote it over the local kernel entry. Those hosts then pointed at
leaf1 on every leaf. Hosts re-learned on their port after the restart
recovered, so a host that keeps sending frames is not affected.

**Not yet known.** Why zebra deleted 614 local hosts it could read from the
kernel, and whether the missing re-send is intended when watchfrr is absent.

## 8. A leaf whose VXLAN device was down claims back hosts that moved away

**In one sentence: when a leaf's VXLAN device comes back up, zebra advertises
hosts that moved away during the outage as its own with a higher sequence
number, the real leaf gives the hosts up, and they are unreachable from every
leaf until they send another frame.**

**Classification:** FRR control-plane defect in zebra, traced in zebra's debug
log. It is a concrete cause for the symptom of finding 2 (a stale MAC
re-advertised with a higher sequence wins).

**How often.** VXLAN device on leaf2 down for 5 s during a move of 4,000
hosts: hosts were left wrong in 6 of 8 runs (6 to about 940 hosts per leaf).
In the four runs that then made the hosts send again, all recovered within 4.6
to 6.7 s. A host that stays silent stays unreachable until the old leaf's
bridge entry ages out (300 s by default).

**Trace** (run `2be93210ba6d`, host `02:42:00:05:54:01`, excerpts kept in
`/tmp/overnight/finding8/`):

| Time | Router | zebra log |
|---|---|---|
| 03:35:01.02 | leaf3 | host learned locally, `Send MACIP Add ... seq 1` (host moved leaf2 to leaf3) |
| 03:35:03.98 | leaf2 | `Intf vni1000(12) L2-VNI 1000 is DOWN`; zebra deletes its local MAC |
| 03:35:04.92 | leaf2 | `Ignoring remote MACIP ADD VNI 1000, invalid interface state or info` (6,741 times): leaf3's new route is dropped, so leaf2's kernel keeps the old entry on the access port |
| 03:35:07.93 | leaf2 | device up; kernel table re-read; old access-port entry seen |
| 03:35:08.05 | leaf2 | `UPD MAC ... intf inj0 ... curFlags REM` then `Send MACIP Add ... seq 2`: the old entry is treated as a new local learn that beats leaf3's sequence 1 |
| 03:35:08.15 | leaf2 | `Add/update remote MAC ... del local`, `Send MACIP Del`: leaf2 drops its claim again |
| 03:35:18.59 | leaf3 | receives leaf2's `seq 2`, sends `MACIP Del` for its own route and overwrites its kernel entry with one towards leaf2 |

End state: no leaf advertises the host and no leaf has a forwarding entry for
it. leaf2 sent `seq 2` for 2,148 MACs in that run.

**Two things combine.** zebra drops remote routes received while the VNI is
down, so nothing replaces the old local kernel entries; and on device up it
treats those old kernel entries as new learns and raises the sequence number
above the real owner's.

**Not traced yet.** In two runs leaf3's zebra and kernel were left pointing
some hosts (89 and 8) at leaf2 while leaf3's bgpd had no route for them and
leaf2 did not have the hosts.

Also seen in the same logs: after a bridge down/up, leaf2 advertised a host
again with sequence 0 after having advertised sequence 1, and other leaves
logged `rem-macip accept ... lower seq`.

## Where the control plane slows down

Injected hosts, 4 mobile leaves, normal build, `zebra -s 90000000` so finding 6
does not interfere. CPU comes from `/proc`; the per-function split is FRR's own
accounting (`show event cpu`), read on leaf1 and spine1 before and after each
wave (`CAPSTONE_INJECT_PROFILE=1`). The lab VM has 4 virtual CPUs for 7 to 9
routers and the busiest threads wait for a CPU longer than they run, so
convergence seconds are upper bounds. CPU seconds and message counts are not
affected by that.

### Cost grows in step with the number of hosts moved

Every host moves to the next leaf in each wave, 2 spines:

| Hosts | Run | Convergence per wave | bgpd CPU, all routers | zebra CPU, all routers | UPDATEs received |
|---|---|---|---|---|---|
| 4,000 | `aab805b6809e` | 9.9 to 10.7 s | 16.0 s | 10.3 to 11.0 s | 3,000 to 4,100 |
| 8,000 | `5ce44a52f186` | 20.6 to 21.0 s | 30.8 to 33.1 s | 22.5 to 23.0 s | 8,100 to 9,100 |
| 16,000 | `bf86d80e5b51` | 42.0 to 47.6 s | 62.5 to 76.9 s | 44.0 to 48.8 s | 13,700 to 20,800 |

About 4 ms of bgpd CPU and 2.7 ms of zebra CPU per moved host, fabric-wide, at
every size. No cliff up to 16,000 hosts.

### More spines cost more than proportionally

16,000 hosts, every host moves:

| | 2 spines (`bf86d80e5b51`) | 4 spines (`f1dc3a36ead7`) |
|---|---|---|
| Convergence per wave | 42 to 48 s | 85 to 92 s |
| UPDATEs received, all routers | 13,700 to 20,800 | 63,100 to 72,800 |
| bgpd CPU, all routers | 62 to 77 s | 143 to 161 s |
| zebra CPU, all routers | 44 to 49 s | 89 to 100 s |
| leaf1 bgpd CPU | 11.3 to 13.7 s | 24.5 to 29.3 s |
| leaf1 zebra CPU | 9.2 to 11.0 s | 18.1 to 24.1 s |

Doubling the spines doubled convergence time and CPU on each leaf and
multiplied UPDATE messages by about 4. zebra's cost on a leaf doubled too,
although the hosts and the kernel work are the same; the next section shows
why.

### Each spine adds a duplicate next hop to every host route

**In one sentence: a leaf's bgpd installs a routing-table entry for every
remote host, and each entry carries one next hop per spine although they are
all the same VTEP, so route work on the leaf grows with the number of
spines.**

A MAC+IP route that carries the L3 VNI is imported into the tenant VRF
(VRF500) as a /32 host route. With `frr defaults datacenter` BGP multipath is
on, and the same route arrives once from each spine with the same next hop
(the origin leaf's VTEP), so bgpd sends zebra all of them. zebra keeps one and
marks the rest duplicate. From leaf1 in the 4-spine run:

```
B>* 45.1.0.3/32 [20/0] via 10.0.0.4, br500 onlink, weight 1
                       via 10.0.0.4, br500 onlink (dup), weight 1
                       via 10.0.0.4, br500 onlink (dup), weight 1
                       via 10.0.0.4, br500 onlink (dup), weight 1
```

leaf1, 8,000 hosts, one wave in which every host moves (6,000 of them are or
become remote for leaf1), from `show zebra client`, `show work-queues` and
`show event cpu` before and after the wave:

| | 2 spines (`5079eb9569f2`) | 4 spines (`e8b98a6cab52`) |
|---|---|---|
| Host routes bgpd sent zebra (6,000 needed) | 9,600 to 10,800 | 17,400 to 18,000 |
| Items through zebra's route queue (`route_node processing`) | 96,000 to 100,000 | 249,000 to 263,000 |
| zebra `work_queue_run` CPU | 0.7 s | 1.7 s |
| MAC and neighbor updates bgpd sent zebra | 6,000 adds, 4,000 deletes | 6,000 adds, 4,000 deletes |
| bgpd `bgp_process_packet` CPU | 2.2 s | 5.3 s |
| bgpd `work_queue_run` (best path) CPU | 1.2 s | 2.9 s |

The MAC and neighbor updates do not change with the spine count; the host
routes do. zebra's "work queue" time in the table above is this route queue:
12 items per moved host at 2 spines and about 32 at 4.

### During a move, a host's route can point at the old and the new leaf

**In one sentence: while a move is converging, the tenant-VRF route for a
moving host can list both the old and the new VTEP as equal-cost next hops, so
routed traffic to it is split until the old leaf's withdrawal arrives.**

Seen in two runs. In `e8b98a6cab52` (4 spines) a route sampled mid-wave had
age 0 s and next hops to two VTEPs (`45.1.0.2/32 via 10.0.0.2 ... via
10.0.0.3`). In `709170311a7f` (4,000 hosts, 2 spines, leaf1's kernel VRF table
read about every 4 s) one of three waves showed it: 249 of 2,004 host routes
pointed at two VTEPs 4.9 s into the wave and none at 8.7 s; the wave converged
at 11.3 s. At the end of every wave no route pointed at two VTEPs and all
3,004 host routes were present. In the same samples about 1,000 host routes
were absent mid-wave (2,004 of 3,004 present).

A third run at 400 hosts (`split-400`, 10 waves, leaf1's table read every
second) showed no split route, so it appears only when the fabric is loaded
and updates are delayed.

It is transient and clears by itself. Not yet measured: how long one route
stays split (the sampling is too coarse), and whether traffic is lost. The
likely reason is that multipath in the VRF compares the imported routes
without the MAC mobility sequence number, so the old leaf's route stays an
equal-cost path until it is withdrawn; this has not been checked in the code.

### Where a leaf spends the time

leaf1, one wave of 16,000 moves, 2 spines (`bf86d80e5b51`, wave 2):

| Daemon | Function (`show event cpu`) | CPU | Share | Work |
|---|---|---|---|---|
| bgpd, 13.2 s | `bgp_process_packet` | 5.2 s | 40% | parse received UPDATEs |
| | `work_queue_run` | 2.9 s | 22% | best-path selection per route |
| | `bgp_handle_route_announcements_to_zebra` | 2.4 s | 18% | send selected routes to zebra |
| | `zclient_read` | 1.3 s | 10% | local host events from zebra |
| | `bgp_generate_updgrp_packets` | 0.7 s | 5% | build outgoing UPDATEs |
| zebra, 8.7 s | `work_queue_run` | 3.3 s | 38% | main-thread work queue |
| | `dplane_thread_loop` | 1.3 s | 15% | program the kernel |
| | `zserv_process_messages` | 0.8 s | 9% | messages from bgpd |
| | `dplane_incoming_read` | 0.8 s | 9% | read kernel events |
| | `rib_process_dplane_results` | 0.6 s | 7% | results back from the kernel |

All of bgpd's listed work runs on its one main thread, which is the busiest
thread in every run (16,000 hosts, 4 spines, random moves, `ff5e4550ee7e`:
mean 10%, 95th percentile 41% of a core, against 4% and 19% for zebra's main
thread and 1% and 4% for bgpd's I/O thread). A spine's bgpd used 5.6 s for the
same wave, mostly parsing and re-sending UPDATEs; a spine's zebra used 0.03 s.

### Single calls hold a daemon's main thread for up to half a second

Longest single call since the daemon started (wall clock), leaf1:

| Hosts, spines | bgpd | zebra |
|---|---|---|
| 4,000, 2 | 177 ms (`bgp_process_packet`) | 132 ms (`work_queue_run`) |
| 8,000, 2 | 257 ms (`bgp_process_packet`) | 293 ms (`work_queue_run`) |
| 16,000, 2 | 472 ms (`bgp_process_packet`) | 479 ms (`work_queue_run`) |
| 16,000, 4 | 449 ms (`bgp_process_packet`) | 505 ms (`rib_process_dplane_results`) |

The longest call grows with the number of hosts. While it runs the thread
serves nothing else. Finding 6 is one consequence: zebra's kernel socket
overflowed during a 272 ms gap in the dataplane thread's reads.

### Independent moves need several times more UPDATE messages

When a random 10% of hosts move in each wave, each to a random leaf, the
number of UPDATEs per move rises wave after wave:

| Run | First waves | Last waves |
|---|---|---|
| 8,000 hosts, 2 spines, 12 waves (`4a727bcc90ff`) | 0.9 to 1.3 | 3.6 |
| 8,000 hosts, 2 spines, 150 waves (`3b72f48b8d3f`) | 1.4 | 7.8 to 9.8 |
| 16,000 hosts, 4 spines, 60 waves (`ff5e4550ee7e`) | 3.7 | 17 to 25 |
| 8,000 hosts, 2 spines, 120 waves 0.25 s apart, 5% each (`7c40da8e6210`) | 1.1 | 7.1 to 8.0 |
| 8,000 hosts, 4 spines, 120 waves 0.5 s apart, 5% each (`346cc24de518`) | 3.6 | 22 to 26 |

Routes whose MAC mobility sequence numbers differ have different attributes
and cannot share an UPDATE, so as hosts' move counts spread out, fewer routes
fit in each message. At 8,000 hosts the CPU per wave stayed flat (about 4 s of
bgpd for 800 moves). At 16,000 hosts on 4 spines it did not: bgpd CPU per wave
rose from about 16 s to 24 to 26 s and convergence from 11.6 s to 14 to 15 s.

### What each router knows during one robot move

**In one sentence: on every move, every router has no route at all for the
robot's IP for about 0.3 s (up to 1 s), because the old leaf's MAC+IP route is
withdrawn before the new leaf's MAC+IP route arrives.**

From the BMP Loc-RIB record of two archived 64-robot burst runs (real robot
hosts, normal build, 256 moves each), analysed per move and per router with
`campaign/move_timeline.py`. Times are medians, with the 95th percentile and
the maximum in brackets.

| | 2 spines (`44712d03806f`) | 4 spines (`17556598458b`) |
|---|---|---|
| Other leaves learn the new MAC location, after the robot attaches | 562 ms (1,096; 1,513) | 324 ms (1,068; 1,740) |
| New leaf to other leaves, MAC route | about 105 ms | about 115 ms |
| Other leaves learn the new IP location, after the robot's ARP | 595 ms (863; 1,220) | 613 ms (832; 1,032) |
| Other leaves hold both the old and the new MAC route | 126 ms (199; 273) | 146 ms (275; 370) |
| Other leaves have no route for the robot's IP | 297 ms (592; 968) | 289 ms (536; 752) |
| Old leaf has no route for the robot's IP | 422 ms (729; 1,092) | 434 ms (672; 814) |
| Moves with such a gap, seen from the other leaves | 512 of 512 | 488 of 498 |
| Route changes per move across the 6 routers (24 needed) | 26 (95th percentile 31, max 36) | 38 (95th percentile 43, max 48) |
| A leaf never got the new IP route before the next move | 0 | 12 (finding 1) |

One move in order (robot3, leaf1 to leaf2, `44712d03806f`): the new MAC route
reaches the spines 160 ms and the other leaves about 210 ms after the robot
attaches; the old leaf's MAC and MAC+IP routes are withdrawn everywhere at 260
to 340 ms; the new MAC+IP route arrives at 600 to 670 ms.

- The MAC is never unknown: the new route arrives before the old one is
  withdrawn. The IP is unknown in between, because the new leaf advertises the
  MAC as soon as the bridge learns it but the MAC+IP only once it has learned
  the neighbor entry, and the old leaf withdraws both of its routes as soon as
  it sees the new MAC.
- The gap is the same with 2 and 4 spines, so it comes from the leaves, not
  from propagation.
- With 4 spines each move caused 38 route changes instead of 26: the routers
  re-select among the copies of a route that arrive from each spine.
- The times after "attach" and "ARP" include the robot's own delay before it
  sends a frame, so the 105 to 115 ms leaf-to-leaf figure is the cleaner
  measure of propagation.

### No leak, no session loss

- bgpd and zebra memory stayed flat over 150 waves at 8,000 hosts (bgpd 382 to
  391 MB across 7 routers, zebra 146 to 148 MB). About 70 MB of bgpd per leaf
  at 8,000 hosts and 175 MB at 16,000 on 4 spines.
- No BGP session dropped in any of these runs, including 120 waves started 1 s
  apart without waiting for convergence (`b8af7c6fec61`).

### Defects seen again in these runs

- Finding 1: in the 16,000-host, 4-spine run (`f1dc3a36ead7`, wave 2), 3 of
  16,000 hosts ended with the MAC on the right leaf and no IP anywhere: the
  home leaf's zebra showed "No Neighbors" and the kernel neighbor entry was
  gone. Still so 300 s later.
- Finding 3: leaf1's bgpd was killed at shutdown again at 16,000 hosts
  (`bf86d80e5b51`, `ff5e4550ee7e`, `93bf075e8f7d`).

## Control-plane checks with no defect found

All on the lab VM, stock FRR built from FrrCapstone (normal build).

- **bgpd killed mid-move** (`32d544be3e10`, 4,000 injected hosts): leaf2's
  bgpd was killed 2 s into a move of every host and restarted 7 s later. Every
  host ended at the correct VTEP on every leaf, all sessions re-established,
  and each leaf received the same number of EVPN routes from both spines
  (6,008 to 6,009). Only finding 4's stale VXLAN entries remained.
- **Spine BGP reset mid-move** (400 and 4,000 hosts): see finding 4; every
  host ended correct on every leaf.
- **Duplicate host** (same run, 50 hosts learned on a second leaf): the leaf
  that learned last won with a higher sequence number and the other gave way,
  as RFC 7432 specifies. No duplicate-address detection, which is expected:
  injected hosts send no traffic, so each MAC moved only once.
- **Deleting a loaded peer** (finding 3): no stall on a running router.
- **Four more faults 1.5 s into a move of 4,000 hosts**: hard clear of all
  BGP sessions on a leaf, hard clear on both spines at once, and both uplinks
  of a leaf down for 10 s were clean in 4 of 4 runs: every host correct on
  every leaf 12 to 71 s after the move started, every session re-established.
  The bridge down for 5 s was clean in 7 of 8 runs; in one run 836 hosts were
  gone from every leaf (not traced). The VXLAN device down for 5 s is
  finding 8.
- **Ping-pong between two leaves** (8 runs): three groups of 100 hosts
  bounced between leaf1 and leaf2 for 12 rounds at 2 s, 0.5 s and 0.2 s
  intervals. At 2 s every leaf agreed on the final leaf within 1 s in 8 of 8
  runs. At 0.2 s, 4 of 8 runs ended with 16 to 96 hosts pointed at the wrong
  leaf by every leaf, and at 0.5 s, 2 of 8 runs (both with debug logging on).
  The leaf the host returned to showed a lower local sequence than the other
  leaf's, which fits the host returning before that leaf had heard it left,
  so no new learn happened; this is not confirmed from logs. When the hosts
  sent again, all leaves were correct within 0.8 to 5.2 s. leaf1 and leaf2
  flagged all 300 hosts as duplicate, as the default policy (5 moves in
  180 s, no freeze) specifies, and kept routing them.
- **The same new host on two leaves** (same run): 50 hosts each, learned on
  leaf3 and then leaf4 after 0.04, 0.26, 1 and 3 s. No host was left local on
  both leaves and all leaves agreed in every case. At 0.26 s and above the
  second leaf won with sequence 1. At 0.04 s both advertised sequence 0 and
  the leaf with the lower VTEP address (leaf3) won everywhere, which is the
  tie-break RFC 7432 specifies.
- **Underlay link flap mid-move** (`af13a74d7657`, 4,000 hosts): leaf2's link to
  spine1 went down 1.3 s into a move of every host and came back 10 s later.
  Every host was correct on every leaf 16 s after the start; both sessions
  re-established and each leaf had the same routes from both spines.
- **Random-move soak** (`0000eb2181a2`, 32 robots, 640 moves to random leaves,
  3 ARPs, live checker every 5 s): 7 moves (1.1%) lost the IP (finding 1);
  robots had no IP route on any leaf for 2% of robot-time. The 7 wrong-leaf
  MAC+IP advertisements seen were finding 1's stale re-advertisement by a
  previous leaf; no wrong-leaf MAC claim (finding 2) occurred.

## Observation: duplicate-address detection is per leaf

FRR's DAD defaults (5 moves in 180 s, freeze off) count moves at each leaf.
In `0249ef8ee71e`, 16 robots each moved 7 times in about 105 s around the 4
leaves, but no leaf counted more than 4 moves for any robot (from `show evpn
mac` polling: maximum detection counts 0 to 4), so nothing was flagged. A MAC
rotating across three or more leaves can therefore move well over 5 times in
180 s fabric-wide without being detected. This follows RFC 7432, which defines
detection per PE; it is a design limit rather than an FRR defect.

Moving faster does trigger it: in `82d050e66490` (16 robots, 12 moves each,
10 s apart) every robot was flagged on every leaf (64 entries, detection
count 5). With the default policy (freeze off) routing continued normally:
189 of 192 moves learned the IP within 2 s and route churn stayed at 36/36 per
move. By default DAD only detects and warns.

## Per-run tracking

| Run | Robots | Spines | Pattern | Moves | IP-not-learned | Late/unknown outcomes | RT-2 ads/wd per move | Msgs/move | bgpd CPU ms/move |
|---|---|---|---|---|---|---|---|---|---|
| 9260b0eb9bab | 16 | 2 | staggered | 64 | 3 | 9/0 of 192 | 36/36 | 55.7 | 232 |
| cc6439e81659 | 64 | 2 | staggered | 256 | 6 (+1 finding 2) | 18/3 of 768 | 36/36 | 54.2 | 207 |
| 00d20b009818 | 64 | 2 | burst | 256 | 9 | 48/6 of 768 | 35.9/36 | 30.0 | 48 |
| 854adb83969f (diagnostic, debug on) | 64 | 2 | burst | 256 | 55 | 287/35 of 768 | 35.2/35.7 | 31.8 | 63 (debug load) |
| 6b87c6fad6fd | 128 | 2 | burst | 512 | 66 | 786/55 of 1536 | 35.4/36.0 (robot routes) | 32.6 | 61 |
| 84e093cca599 (1 ARP per move) | 64 | 2 | burst | 256 | 141 of 248 within 2 s | 504/111 of 768 | 33.5/29.5+15.5 (stray MAC aging included) | 27.0 | 116 |
| 76988c4ecd3c (4 spines) | 64 | 4 | burst | 256 | 74 within 2 s | 226/86 of 768 | 68.0/71.2 | 63.7 | 86 |
| 513b923f3fac (6 spines) | 64 | 6 | burst | 256 | 129 within 2 s | 420/136 of 768 | 98.5/103.1 | 92.3 | 125 |
| 44712d03806f (normal build) | 64 | 2 | burst | 256 | 0 | 0/0 of 768 | 36.0/36.0 | 27.8 | 38 |
| e3b49a6baf45 (normal build, 1 ARP) | 64 | 2 | burst | 256 | 136 | 352/32 of 768 | 35.4/35.4 | 24.9 | 27 |
| 17556598458b (normal build) | 64 | 4 | burst | 256 | 7 | 18/3 of 768 | 71.9/71.9 | 59.5 | 52 |

## Appendix A: raw zebra log evidence for finding 1

Source: leaf2's zebra debug log from diagnostic run `854adb83969f` (64 robots,
burst, `debug zebra vxlan` and `debug zebra kernel`). A copy of the full logs
and run data is kept in `~/capstone-evidence/854adb83969f/` on the lab VM.
Line numbers refer to `leaf2.zebra.log`. Excerpts drop the date
(2026/11/09), the `ZEBRA:` prefix and the message ID for width; the text is
otherwise unchanged.

Flag values: `state 0x40` is `NUD_NOARP`; `flags 0x10` is `NTF_EXT_LEARNED`;
`state 0x4` is `NUD_STALE` (an entry learned from a received ARP).

### A.1 Failure: robot5 (45.0.1.5) moves leaf1 to leaf2, IP never learned

Before the move, leaf2 installs robot5's IP as a remote, `NOARP` neighbor:

```
4536 15:25:26.943295 Recv MACIP ADD VNI 1000 MAC 02:00:00:00:00:05 IP 45.0.1.5 flags 0x0 seq 0 VTEP 10.0.0.1 ESI - from bgp
4539 15:25:26.952887 Tx RTM_NEWNEIGH family ipv4 IF br1000(71) Neigh 45.0.1.5 MAC 02:00:00:00:00:05 flags 0x10 state 0x40 ext_flags 0x0
```

The move. The robot's frames arrive (its MAC is learned on its access port),
but its ARPs produce no neighbor update for 45.0.1.5:

```
5990 15:26:41.066757 Rx RTM_NEWNEIGH AF_BRIDGE IF 5 st 0x2 fl 0x0 MAC 02:00:00:00:00:05 nhg 0 vni 0
5994 15:26:41.069606 UPD MAC 02:00:00:00:00:05 intf eth-robot5(5) VID 0 -> VNI 1000 curFlags REM
5996 15:26:41.069649 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:05 IP (null) seq 1 L2-VNI 1000 ESI - to bgp
5997 15:26:41.069864 Processing neighbors on local MAC 02:00:00:00:00:05 ADD, VNI 1000
```

The old leaf's MAC+IP withdrawal arrives ~800 ms after the first ARP (the
robot's three ARPs span ~400 ms), and zebra deletes the stale entry:

```
6356 15:26:41.865441 Recv MACIP DEL VNI 1000 MAC 02:00:00:00:00:05 IP 45.0.1.5 Remote VTEP 10.0.0.1 from bgp
6378 15:26:41.882308 Tx RTM_DELNEIGH family ipv4 IF br1000(71) Neigh 45.0.1.5 MAC null flags 0x10 state 0x0 ext_flags 0x0
6409 15:26:41.887591 Del neighbor 45.0.1.5 intf br1000(71) -> L2-VNI 1000
```

Nothing more for 45.0.1.5 for 31 s. No probe is sent, so no local neighbor
and no MAC+IP route exist while the robot is attached to leaf2. The next event
is at the robot's next move away, when its ARP at leaf3 floods back over VXLAN
and leaf2 finally learns and advertises a stale entry, which loses at once to
leaf3's higher sequence:

```
8350 15:27:12.276763 Rx RTM_NEWNEIGH family ipv4 IF 71 NSID 0 IP 45.0.1.5 MAC 02:00:00:00:00:05 state 0x4 flags 0x0 ext_flags 0x0, proto 0
8363 15:27:12.278515 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:05 IP 45.0.1.5 seq 1 L2-VNI 1000 ESI - to bgp
8633 15:27:12.548294 Recv MACIP ADD VNI 1000 MAC 02:00:00:00:00:05 IP 45.0.1.5 flags 0x0 seq 2 VTEP 10.0.0.3 ESI - from bgp
8641 15:27:12.571848 Send MACIP Del f None  state 1 MAC 02:00:00:00:00:05 IP 45.0.1.5 seq 0 L2-VNI 1000 ESI - to bgp
```

### A.2 Success: robot8 (45.0.1.8) moves leaf1 to leaf2, same run

Same sequence, but the withdrawal (and the stale entry's deletion) lands
before the robot's last ARP, so that ARP creates the local neighbor ~220 ms
later and the MAC+IP route is sent:

```
7589 15:27:10.012689 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:08 IP (null) seq 2 L2-VNI 1000 ESI - to bgp
7590 15:27:10.013961 Processing neighbors on local MAC 02:00:00:00:00:08 ADD, VNI 1000
7659 15:27:10.338165 Recv MACIP DEL VNI 1000 MAC 02:00:00:00:00:08 IP 45.0.1.8 Remote VTEP 10.0.0.1 from bgp
7671 15:27:10.355091 Del neighbor 45.0.1.8 intf br1000(71) -> L2-VNI 1000
7761 15:27:10.574272 Rx RTM_NEWNEIGH family ipv4 IF 71 NSID 0 IP 45.0.1.8 MAC 02:00:00:00:00:08 state 0x4 flags 0x0 ext_flags 0x0, proto 0
7765 15:27:10.574560 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:08 IP 45.0.1.8 seq 2 L2-VNI 1000 ESI - to bgp
```

The only difference between A.1 and A.2 is whether a host ARP arrives after
zebra deletes the stale `NOARP` entry: a race between BGP withdrawal
propagation and the host's ARPs, with no recovery path in FRR when the host
loses.
