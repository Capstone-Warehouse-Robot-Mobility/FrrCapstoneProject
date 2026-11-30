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

`tools/netlink_enobufs_probe.py` shows this without FRR: a netlink socket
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

**The tenant VRF's host routes are not sent again either.** Run
`b16eaff858c0` repeated the zebra restart on leaf2 and then compared bgpd with
zebra on every leaf (`bgp_audit.py`). More than a minute after the restart,
leaf2's bgpd held a best path in VRF500 for all 3,000 remote hosts and leaf2's
zebra had none of those 3,000 routes (`show ip route vrf VRF500 bgp`). zebra
also lacked the remote MAC for 2,002 hosts that bgpd had a route for.

**Where in bgpd.** When the new zebra announces the VNI again, bgpd handles it
in `bgp_evpn_local_vni_add()` (`bgpd/bgp_evpn.c`). bgpd still has the VNI
flagged live (`VNI_FLAG_LIVE` is cleared only on a VNI delete or when EVPN is
disabled, never when the zebra connection drops), so the function returns at
"if the VNI is live already, there is nothing more to do" and never reaches
the code that re-installs the remote MAC and IP routes. `bgp_zebra_connected()`
(`bgpd/bgp_zebra.c`) does replay routes after a reconnect, but only for the
default instance and the unicast-type tables (`bgp_fibupd_safi()`), which
leaves out EVPN.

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

## 9. bgpd loses withdrawals when a soft inbound clear runs during host moves

**In one sentence: after `clear bgp l2vpn evpn * soft in` on the spines while
hosts are moving, bgpd leaves routes for hosts that have already left
advertised to some leaves and never withdraws them, so those leaves keep a
route to the old leaf until the BGP session is reset.**

**Classification:** FRR control-plane defect in bgpd, two faults that combine.
Both have fix proposals open upstream from 2026 (below); neither fix is in the
FRR under test (`10.8.0-dev`). Zebra and the kernel are not involved: they
install what bgpd gives them.

**How often.** 4,000 injected hosts, 2 spines, every host moves one leaf and
the clear is issued on both spines 1.5 to 2 s into the move. After
convergence every router's BGP tables were compared with where each host
really is (`bgp_audit.py`):

| Command on both spines mid-move | Tries | Tries that left stale routes | Stale route copies left |
|---|---|---|---|
| `clear bgp l2vpn evpn * soft in` (or `soft`, which includes it) | 10 | 6 | 5 to 760 |
| `clear bgp l2vpn evpn * soft out` | 4 | 0 | 0 |
| No clear (plain move) | 1 | 0 | 0 |

One of the four clean tries had full `debug bgp updates` logging on, which
slows bgpd and changes the timing. The stale routes were unchanged 45 s later
in every case. In run `8c31c9a80c8e` they were still there after two more
moves of every host, about 4 minutes later.

**By number of hosts** (same test, soft inbound clear on both spines 1.5 to
2 s into a move of every host):

| Hosts | Move converges in | Tries | Tries that left stale routes |
|---|---|---|---|
| 400 | about 1.9 s | 6 | 0 |
| 1,000 | 2.3 to 6.3 s | 6 | 0 |
| 4,000 | 14 to 16 s | 10 | 6 |

The fault needs withdrawals to be waiting at the moment a peer is split out,
and the split comes 2 to 7 s after the command. At 400 and 1,000 hosts the
move is finished, or nearly, by then, so there is little or nothing waiting.
The window grows with the size of the move. These small runs do not show the
fault is absent at small scale, only that this timing no longer hits it.

**Other commands and fabric sizes that trigger it** (every host moves one
leaf, command issued 1.5 s into the move, each row's first try on a newly
started fabric). "Orphan routes" are routes one router still holds from a
neighbor that the neighbor itself no longer has
(`campaigns/summarize/orphan_routes.py`), which is this finding's signature:

| Hosts, spines | Command mid-move | Run | Tries that left stale routes | What was left |
|---|---|---|---|---|
| 4,000, 2 | `clear bgp l2vpn evpn * soft in` on leaf2 only | `343de911f15f`, `6368f21f4e8f`, `73e66c04c76f` | 1 of 3 | spine1 kept 232 routes from leaf2 that leaf2 had withdrawn, and passed them on: 1,160 stale copies across the fabric, 696 tenant-VRF routes pointing at the wrong leaf |
| 1,000, 2 | the same | `726b96dc638a` | 0 of 2 | nothing |
| 4,000, 2 | `clear bgp l2vpn evpn eth-leaf1 soft in` on spine1 (one neighbor) | `0ec32b6c40aa`, `17e8cde974d4`, `3d05adc72079` | 1 of 3 | spine1 kept 2 routes from leaf1: 10 stale copies |
| 4,000, 2 | `neighbor fabric soft-reconfiguration inbound` configured on both spines | `ce2a12fada58`, `f747547a5400` | 2 of 2 | both spines kept 286 to 510 routes the leaves had withdrawn: 1,664 and 2,749 stale copies, 795 and 621 tenant-VRF routes pointing at the wrong leaf |
| 4,000, 4 | soft inbound clear on all four spines | `83ec4369d44d` | 1 of 1 | 278 stale copies, 120 tenant-VRF routes wrong; a second clear on the same fabric raised it to 368 and 181 |
| 8,000, 2 | soft inbound clear on both spines | `ab47a9a1dd44`, `ce30c03343c9` | 1 of 2 | 1 stale route on leaf1 |
| 16,000, 2 | soft inbound clear on both spines | `b4ad5bb44784` | 1 of 1 | four leaves kept 111 to 644 routes the spines no longer had: 1,606 stale copies, 597 tenant-VRF routes pointing at the wrong leaf |

Two points from these rows. A clear on a single leaf is enough, and the
damage is not confined to that leaf: the spine that kept the routes
advertises them to every other leaf. And the trigger does not have to be a
`clear` command: turning on `soft-reconfiguration inbound`, which is a
configuration change, makes bgpd send the same refresh request.

**With hosts moving continuously** the window does not close, and the fault
appeared at 1,000 hosts. A random 10% of hosts (25% at 64 hosts) moved to a
random other leaf every 0.5 s for 20 to 28 s, and the soft inbound clear was
issued on both spines three times during that. Counted afterwards: routes a
leaf holds from a spine that the spine no longer has
(`campaigns/summarize/orphan_routes.py`), which is this finding's signature and excludes
hosts that are wrong for other reasons:

| Hosts | Moves | Run | Tries with the clear | Result |
|---|---|---|---|---|
| 64 | 640 | `f059946d285c` | 3 | none in any try |
| 400 | 1,600 | `72f0e57dcc60` | 3 | none in any try |
| 1,000 | 4,000 | `a22335bf50f6` | 3 | 18 such routes on three leaves after the first try, all from spine2; 4 and 3 present after the second and third |
| 1,000, same churn, no clear | 4,000 | `a22335bf50f6` | 1 | none |

The three tries at 1,000 hosts ran one after another on the same fabric, so
the routes counted after the second and third may be left over from the first
rather than new. Four more tries at 1,000 hosts, each on a newly started
fabric (`dad5179c5e03`, `162fdf4dea5b`, `dafe2d73c030`, `5a6b73042afc`), left
such routes in 2 of 4: 45 on two leaves and 56 on two leaves, all from spine2.
Counting only first tries on a fresh fabric, that is 3 of 5 at 1,000 hosts.

Separately from this finding, this fast churn left 1 to 6 hosts pointed at a
leaf they had left, on every router alike, in one try at 400 hosts and in all
four at 1,000 hosts, including the one without the clear. That is the fast
ping-pong pattern listed under "Control-plane checks with no defect found",
still not traced.

**What is left behind** (run `f87dac3b02ed`):

- leaf1, leaf4 and leaf5 each held about 250 MAC routes from leaf3 for hosts
  that had moved to leaf4, each received from one spine only.
- That spine no longer had the routes (`show bgp l2vpn evpn route rd
  10.0.0.3:1000 mac 02:42:00:00:01:01`: `% Network not in table`) but still
  listed them as advertised to the leaves.
- On spine1 the leaf sessions had ended up in two update subgroups: one with
  leaf2 and leaf3 holding 8,037 advertised routes, which is correct, and one
  with leaf1, leaf4 and leaf5, marked "Split from subgroup id: 2", holding
  8,286. The 249 extra are the stale routes. spine1's counters say the same:
  8,286 prefixes sent to leaf1, leaf4 and leaf5, and 8,037 to leaf2 and leaf3.
- In run `e36eee1b2bf9` a spine was left with 114 stale routes too: the leaf
  has the same fault when it answers the spine's refresh request.

**Effect on forwarding.** For the MAC itself the stale route loses to the new
leaf's route, which has a higher sequence number, so bridged traffic still
goes to the right leaf. Where the stale route is a MAC+IP route, the tenant
VRF gets both leaves as equal-cost next hops, because sequence numbers are not
compared there (see "During a move, a host's route can point at the old and
the new leaf"). In `e36eee1b2bf9`, 114 host routes on each of three leaves
pointed at both the right leaf and the old one, in bgpd and in zebra's routing
table, and stayed that way (`45.1.10.84/32 via 10.0.0.1 and via 10.0.0.4`,
host on leaf1). Whether routed packets sent to the old leaf are lost was not
measured. A stale route would also outlive a host that is removed entirely.

**Cause, step by step** (run `e36eee1b2bf9`, bgpd logs with `debug bgp
neighbor-events` and `debug bgp update-groups`, kept in
`/tmp/overnight/softin-evidence/r2/`):

| Time | Router | bgpd log |
|---|---|---|
| 17:23:50.99 | spine1 | `eth-leaf1 ... eth-leaf5 sending REFRESH_REQ for afi/safi: l2vpn/evpn` (the soft inbound clear) |
| 17:23:51.01 | leaf1 | `eth-spine1 rcvd route-refresh (REQUEST)`, `sending route-refresh (BoRR)`, then all its routes, then `(EoRR)` at 17:23:52.12 |
| 17:23:51.83 | leaf1 | `u2:s2 peer eth-spine1 split and moved into u2:s7`: to answer the request, the leaf moves spine1 out of the update subgroup it shares with spine2 |
| 17:23:51.02 to 17:23:52.87 | spine1 | `rcvd route-refresh (BoRR)` and `(EoRR)` from each leaf |
| 17:23:53.28 to 17:23:58.32 | spine1 | `u2:s6 peer eth-leaf5 split and moved into u2:s11`, then the same for leaf1, leaf3, leaf4 and leaf2: the spine sends its whole table back to each leaf, one leaf at a time |
| 17:23:57.27 to 17:23:59.20 | spine1 | `u2:s11 (1 peers) merged into u2:s6, trigger: advanced peer in queue` and so on: the subgroups merge again, stale entries included |

1. **A received BoRR or EoRR makes bgpd re-send its whole table.** In
   `bgp_route_refresh_receive()` (`bgpd/bgp_packet.c`) the branches for the
   BoRR and EoRR markers do not return, so they fall through to
   `bgp_announce_route()` at the end of the function, which is meant for a
   refresh *request*. The spine asked the leaves to re-send; each leaf's reply
   makes the spine re-send everything to that leaf as well.
2. **Splitting a peer out of its update subgroup drops queued withdrawals.**
   That re-send goes through `peer_af_announce_route()`, which calls
   `update_subgroup_split_peer()` (`bgpd/bgp_updgrp.c`) when the other peers
   in the subgroup are not being refreshed at the same moment.
   `update_subgroup_copy_adj_out()` copies the list of advertised routes to
   the new subgroup but not the withdrawals still waiting to be sent; the code
   says so ("Since queued advs were left behind, this new subgroup needs a
   refresh"). The refresh that follows walks the routing table, and a
   withdrawn route is no longer in the table, so nothing ever withdraws it
   from that peer.

During a move thousands of withdrawals are queued at any moment, so a split
at that time strands some of them. Step 2 alone is enough: anything that
splits one peer out of a busy subgroup (a route-refresh request from one
neighbor, a policy change on one neighbor) can do it. Step 1 is why a single
`soft in` causes a split for every leaf.

**Also a slowdown.** Because of step 1 a soft inbound clear costs about twice
the BGP work of the same move without it: 46 to 55 s of bgpd CPU across the
fabric against 28 to 34 s, and 3,960 to 5,444 UPDATEs received against about
2,900.

**Upstream.** Both faults are reported with fixes proposed, both still open
when checked on 2026-11-12:
- FRR PR #23990, "bgpd: handle BoRR and EoRR as receive-only markers" (step 1).
  https://github.com/FRRouting/frr/pull/23990
- FRR PR #24203, "bgpd: withdraw stale adj-out entries in
  subgroup_announce_table()" (step 2); it describes the same stranded
  withdrawal and says the peer keeps the route until its session is reset.
  https://github.com/FRRouting/frr/pull/24203

What these runs add: a routine operator command reproduces it on an EVPN
fabric under host mobility in about half the tries, on spines and leaves, and
the stale MAC+IP routes turn into lasting two-way host routes in the tenant
VRF.

**Reproduce.** `ROUNDS=3 sh campaigns/run_list.sh` with the `softin-spines-dbg` line of
`campaigns/lists/injected/bgpd-faults.list` (scenario `bgp:softin-spines` of
`injected_churn.bgp_fault_test`).

## 10. Under fast moves, a silent host that returns to a leaf too soon is left on the wrong leaf

**In one sentence: when a host moves back to a leaf before that leaf has
heard it left, the leaf's bridge entry is unchanged, so zebra sends no new
sequence number; the other leaf's older move then wins, and a host that sends
nothing stays pointed at the wrong leaf until it next sends a frame.**

**Classification:** an EVPN MAC-mobility race, made likely by BGP falling
seconds behind under load. FRR follows RFC 7432 here (a higher remote sequence
number wins). The trigger is that the kernel reports no event for a frame on
the port a MAC is already on, so zebra cannot tell that the host came back.
Traced in zebra's debug log.

**How often** (2 leaves, injected hosts moving back and forth, 60 s of churn,
then a 10 min wait; `campaigns/sustained.sh campaigns/lists/scaling/knee.list`, saved in
`results/scaling/knee_measured.json`):

| Spines | Moves/s offered (achieved) | Hosts left wrong after 10 min |
|---|---|---|
| 1 | 100 to 1,000 (91 to 981) | 0 (1 in one of 6 runs) |
| 1 | 1,500 to 2,000 (770 to 1,632) | 430 to 1,579 (5 of 5 runs) |
| 2 | 100 and 250 | 0 |
| 2 | 500 (475) | 11 |
| 2 | 1,000 to 2,000 (923 to 1,597) | 651 to 1,543 (3 of 3 runs) |

**Trace** (run `aeb4803a2c7b`, 1 spine, 2,000 hosts at 1,500 moves/s, zebra
`debug zebra kernel` and `debug zebra vxlan`; logs saved as
`leaf1.zebra-debug.log` and `leaf2.zebra-debug.log` in the run directory),
host `02:42:00:00:00:01`, whose last move was to leaf1:

| Time | Router | zebra log |
|---|---|---|
| 03:03:44.92 | leaf1 | local learn on `inj0`, `Send MACIP Add ... seq 2` |
| 03:03:47.48 | leaf2 | host moves to leaf2: local learn, `Send MACIP Add ... seq 3` |
| (before 03:04:01) | leaf1 | host moves back to leaf1. Its bridge entry is still on `inj0`, so the kernel sends no event and zebra logs nothing: no new learn, no `seq 4` |
| 03:04:01.51 | leaf1 | `Recv MACIP ADD ... seq 3 VTEP 10.0.0.2`, 14 s after leaf2 sent it; beats leaf1's `seq 2`: `Send MACIP Del`, kernel entry replaced by one towards leaf2 |
| to 03:14:33 (teardown) | leaf2 | keeps its old local entry with `seq 3`; every leaf sends the host to leaf2 |

**BGP lag opens the window.** The same log gives the delay from one leaf's
`Send MACIP Add` to the other leaf's `Recv MACIP ADD` for all 9,432
advertisements: median 0.6 s while hosts were first learned, then 3 to 12 s
(up to 16 s) during the churn. None were lost. At 1,500 moves/s each of the
2,000 hosts moves about every 1.3 s, so many return to a leaf long before it
hears they left.

**Duplicate-address detection is not involved.** With `no
dup-addr-detection` the same runs left 588 (1 spine) and 589 (2 spines) hosts
wrong, against 482 with it on.

**Traffic repairs it.** Learning each wrong host once more on its real leaf,
as its next frame would, fixed every one within 3.8 to 4.6 s (467, 572 and
586 hosts in 3 runs, `CAPSTONE_INJECT_SPEAK_STUCK=1`): the new learn moves the
bridge entry, zebra sends a higher sequence, and the old leaf gives the host
up. Only a host that sends nothing stays lost.

**Limits of the test.** The injected local entries carry zebra's
`extern_learn` flag (see finding 4), so the old leaf's entry never ages out
and the wrong state lasts for good. With bridge learning, the old entry would
age out after 300 s; we expect the host then to have no route on any leaf
until it sends, but this was not measured. The counts include a few hosts
whose MAC was correct but whose old leaf kept our injected neighbor entry: in
the three runs measured both ways, 97 to 99% were forwarded to the wrong
leaf.

**What would help.** Hosts that send something periodically (a gratuitous
ARP every few seconds) recover in that interval plus about 4 s. Keeping BGP
from falling behind (fewer route copies per move: see "UPDATE messages grow
much faster than the number of spines") narrows the window. In FRR, a leaf
that receives a higher sequence number for a MAC still on a local port could
check the host (an ARP probe) before giving it up; FRR does not do this.
Related upstream: FRR PR #23476 (a moved-back MAC's leftover VXLAN entry) and
issue #10468; neither covers this race. Finding 2 may be another form of it.

**Reproduce.** `campaigns/sustained.sh campaigns/lists/scaling/finding10.list`: the
`-speak` and `-dadoff` lines (DAD off, robots speak once) and the `-trace` line (zebra
debug).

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

### UPDATE messages grow much faster than the number of spines

**In one sentence: from 1 to 10 spines the routes exchanged per host move grow
in step with the spines, but bgpd packs them into ever smaller UPDATEs, so
the messages per move grow about 160-fold for 10 times the spines.**

4,000 injected hosts, every host moves one leaf once, no fault; fabrics that
differ only in the number of spines, each built fresh (scenario `bgp:none`).
UPDATEs and CPU are bgpd's own counters summed over every router:

| Spines | Run | UPDATEs received | vs 1 spine | bgpd CPU | Every leaf's kernel right after |
|---|---|---|---|---|---|
| 1 | `9c610787b808` | 962 | 1 | 15 s | 7 s |
| 2 | `8c31c9a80c8e`, `f2883c7b8f6d` | 2,932 and 5,134 | 3 to 5 | 30 and 27 s | 9 and 14 s |
| 3 | `d607fa5e0cb4` | 8,617 | 9 | 41 s | 14 s |
| 4 | `2d65e7b8a447` | 12,488 | 13 | 56 s | 19 s |
| 6 | `ec388ad96017` | 63,231 | 66 | 148 s | 60 s |
| 8 | `ea6cd82fe53e` | 75,875 | 79 | 188 s | 77 s |
| 10 | `2a46c566a66b` | 155,020 | 161 | 369 s | 110 s |

Counted with BMP route mirroring on leaves 1 to 4 and the spines (one counted
move each, `6dd3408bc8e2`, `552f633157c1`, `8454b9ad9a8e`, `ec2244dae5e8`):

| Spines | Routes advertised per host move | Withdrawn per host move | UPDATE messages per host move | Routes per UPDATE |
|---|---|---|---|---|
| 1 | 18 | 18 | 0.34 | about 106 |
| 2 | 36 | 36 | 1.01 | about 71 |
| 4 | 72 | 72 | 5.42 | about 27 |
| 6 | 108 | 108 | 13.55 | about 16 |

- The route counts are exactly 18 advertisements and 18 withdrawals per
  spine, so no route is sent more often than the topology requires. The
  growth is in the number of messages: each UPDATE carries fewer routes as
  spines are added.
- Where the poorer packing comes from. Every mirrored UPDATE of the same four
  moves was decoded per session (`campaigns/summarize/packing_probe.py`): routes in it,
  size, arrival time.

  | Spines | Sessions | UPDATEs | Routes per UPDATE | Time from first to last UPDATE |
  |---|---|---|---|---|
  | 1 | 9 | 1,368 | 105 | 8 s |
  | 2 | 18 | 4,058 | 71 | 14 s |
  | 4 | 36 | 21,688 | 27 | 37 s |
  | 6 | 54 | 54,214 | 16 | 67 s |

  The sessions negotiate BGP extended messages (up to 65,535 bytes); no
  UPDATE in these four moves came near that limit, so size never forced a
  split.

  - Attributes are ruled out: every session carried the same 4 attribute
    groups (one per origin leaf) at every spine count.
  - Each session sent at a similar pace, about 16 UPDATEs a second at 4 and
    6 spines, in bursts: two thirds of the gaps between UPDATEs are under
    10 ms, and a tenth are longer than 0.2 s.
  - The move lasts longer as spines are added (8 to 67 s), because every
    leaf processes each route once per spine; bgpd CPU for the move was 11,
    21, 56 and 108 s.
  - So UPDATEs scale roughly as sessions × pace × duration. Sessions and
    duration both grow with the spines, which makes the count grow about
    with the square of the spines (×3, ×16, ×40 against 4, 16, 36). Each
    session's fixed share of routes is spread over more, smaller UPDATEs.
  - Not proven: a feedback loop, where more and smaller UPDATEs cost more
    per route, which lengthens the move and shrinks the next UPDATEs again.
  - On this VM all routers share 4 CPUs (bgpd and zebra together used about
    2 of them during the move). On hardware with a CPU per router the move
    would be shorter, so the growth would likely be less steep.
- Every run ended with every router's tables correct and no session dropped.
  At 10 spines, when the leaves were already correct, spine1 and spine2
  still lacked or held outdated routes for about 1,370 hosts; 45 s later
  they were correct too. That lag was not seen at 8 spines or fewer.
- Each row is one run except 2 spines, and the two 2-spine runs differ by
  75% in messages, so the shape between rows is uncertain; the overall
  growth is not.

### BMP route mirroring adds a quarter to bgpd's CPU

The same two moves of every host, 2 spines, BMP route mirroring off
(`f69f63b15720`, `ec1c3ab480cd`) and on (`ec5251e9b080`, `b40cac440e76`), one
run each:

| Hosts | bgpd CPU per move, off / on | Convergence per move, off / on |
|---|---|---|
| 4,000 | 4.4 / 5.3 ms (+20%) | 10.6 / 15.5 s (+46%) |
| 8,000 | 4.4 / 5.7 ms (+28%) | 22.0 / 32.1 s (+46%) |

Runs that use BMP for route counts are therefore slower than the others, and
their timings are not compared with runs made without it.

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

**Measured per route** (run `b16eaff858c0`, 4,000 hosts, 2 spines; every
kernel route change in leaf1's VRF table recorded with `ip monitor route`
while every host moved one leaf; the 2,000 hosts that are remote to leaf1
before and after the move):

| | Move 1 | Move 2 |
|---|---|---|
| Host routes that pointed at the old and the new leaf together | 1,992 of 2,000 | 1,000 of 2,000 |
| For how long (median; 95th percentile; maximum) | 1.06 s; 1.74 s; 1.95 s | 1.63 s; 2.03 s; 2.03 s |
| Host routes that were absent for a time | 0 | 582 (median 0.11 s, maximum 2.4 s) |
| Routes still pointing at two leaves at the end | 0 | 0 |

So in a 4,000-host move, half to all of the host routes spend 1 to 2 s split
between the old and the new leaf. It is transient and clears by itself, unless
the old leaf's withdrawal is lost (finding 9), in which case it stays. Whether
traffic is lost during the split has not been measured.

**Why, in the code.** `bgp_path_info_cmp()` (`bgpd/bgp_route.c`) compares MAC
mobility sequence numbers only for EVPN MAC/IP routes (`safi == SAFI_EVPN`).
Once the routes are imported into the tenant VRF as IPv4 host routes that
check does not apply, so the old leaf's route and the new leaf's route are
equal and, with multipath on, both are installed until the old one is
withdrawn.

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

### One large `show` command holds bgpd's main thread for 1 to 4.5 s

**In one sentence: a single `show bgp ... json` of the whole EVPN table runs
to completion on bgpd's main thread, which does nothing else for 1 s at 4,000
hosts, 2 s at 8,000 and 4 to 4.5 s at 16,000; no BGP session dropped, even
with a 3 s hold time.**

No hosts moving. Five commands run three times each on leaf1 through vtysh,
the longest single call read from `show event cpu` (`vtysh_read`), session
drop counters read on every router before and after (scenario `showstall`):

| Hosts | Hold time | Run | `show bgp l2vpn evpn route detail json` (wall clock, output size) | Longest time the main thread was held | Sessions dropped |
|---|---|---|---|---|---|
| 4,000 | 3 s | `9840c9604716` | 1.3 s, 12 MB | 1.0 s | none |
| 8,000 | 3 s | `33828a8b8943` | 2.5 s, 24 MB | 2.1 s | none |
| 8,000 | 9 s | `ce15a88bceb5` | 2.4 s, 24 MB | 2.0 s | none |
| 16,000 | 9 s | `b7390219643e` | 4.5 s, 48 MB | 3.9 s | none |
| 16,000 | 3 s | `518763e880ba` | 5.3 s, 48 MB | 4.5 s | none |
| 16,000 | 3 s | `3bf30eb444ec` | 4.8 s, 48 MB | 4.1 s | none |

- The time doubles with the number of hosts. `show bgp l2vpn evpn route json`
  and `show bgp vni 1000 type 2 mac json` take about two thirds as long; the
  plain-text form and the tenant VRF table about one sixth.
- While the command runs, bgpd processes no received UPDATE and sends none.
  In `518763e880ba` bgpd logged `CPU starvation: ...
  (bgp_generate_updgrp_packets) ... getting executed 4042ms late`.
- The sessions survive a stall longer than the hold time because keepalives
  are sent from a separate thread, and `bgp_holdtime_timer()`
  (`bgpd/bgp_fsm.c`) does not expire a session while packets from that peer
  are waiting unread.
- So the cost is a pause in convergence of that length for every such command,
  on the router where it is typed. A monitoring script that polls the full
  table adds this pause on each poll.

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
`campaigns/summarize/move_timeline.py`. Times are medians, with the 95th percentile and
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

## Partitioned planes (multi-plane EVPN): route changes per leaf fall with the number of planes

**In one sentence: splitting the same robots and leaves into P independent EVPN planes, each robot
in one plane, divides every leaf's route changes per move by P exactly, and leaf CPU and UPDATE
messages fall faster than that.**

Setup (`Experiment.planes`, see `benchmark_topology.leaves_for`): each plane has its own spines,
robot leaves and controller leaf; spines peer only with their own plane's leaves; each plane has its
own route targets; the controller has one leg per plane. 2026-11-25, `frr-dev` container (16 CPUs).

### The fabric is isolated and correct

Small runs first (2 planes, 4 spines, 8 leaves):

- Topotest with 8 prewired robots: all tests pass, including the check that no leaf learns another
  plane's MACs.
- Live check mid-run (2,000 injected hosts): spine1 peers only with leaf1-4 and leaf9, spine3 only
  with leaf5-8 and leaf10; leaf1's EVPN table holds route distinguishers of leaf1-4 and leaf9 only,
  leaf6's of leaf5-8 and leaf10 only.
- `CAPSTONE_VERIFY_FINAL=1` after one move of every host: 14,000 per-robot checks, 0 wrong,
  0 entries for another plane's hosts. Each leaf held exactly the 12,000 remote entries of its own
  plane (one plane of 2,000 hosts would need 28,000).
- Controller probe (`probe=true`, 20 ms pings): every robot reached again after every move in both
  planes through the controller's per-plane legs, median outage 110 ms, max 151 ms (break before
  make). Robots never left their plane's leaves.

### Route counts, CPU and memory

`campaigns/sweep.sh campaigns/lists/planes/planes-bmp.list`: 8,000 injected hosts and 8 robot leaves in every
row, every host moves one leaf once, BMP mirroring counts the routes each leaf received. Two runs per
row; the table shows their mean (rows in `results/planes/planes_measured.json`). CPU is per router for the
move.

| Design | Spines x leaves per plane | Route changes per leaf | Model | UPDATEs per leaf | Leaf bgpd CPU | Leaf zebra CPU | Spine bgpd CPU | Convergence | Leaf bgpd RSS |
|---|---|---|---|---|---|---|---|---|---|
| 1 plane, 4 spines | 4 x 8 | 128,000 | 128,000 | 1,167 | 3.84 s | 3.46 s | 1.07 s | 8.3 s | 123 MB |
| 1 plane, 2 spines (control) | 2 x 8 | 64,000 | 64,000 | 330 | 1.91 s | 2.13 s | 0.95 s | 5.4 s | 83 MB |
| 2 planes | 2 x 4 | 32,000 | 32,000 | 87 | 0.81 s | 0.87 s | 0.31 s | 2.9 s | 52 MB |
| 4 planes | 2 x 2 | 16,000 | 16,000 | 29 | 0.34 s | 0.36 s | 0.11 s | 1.1 s | 34 MB |

- Route changes per leaf equal 4 x hosts per plane x spines per plane on every leaf of every run
  (minimum = maximum).
- Against the control, which has the same 2 spines per leaf: 2 planes cut leaf bgpd CPU by 58% and
  UPDATEs by 74%; 4 planes by 82% and 91%. Against 1 plane with 4 spines, 2 planes cut leaf bgpd
  CPU by 79% and UPDATEs by 93%.
- CPU falls faster than the route count because routes pack better: about 190 routes per UPDATE at
  1 plane with 2 spines, about 550 at 4 planes (see "UPDATE messages grow much faster than the
  number of spines").
- zebra CPU falls with bgpd's (fewer remote MACs to install), and each spine carries only its
  plane's hosts.
- The two runs of a row differ by at most about 20% in CPU and UPDATEs; route counts are identical.
- Every run: all tests passed, all entries correct, no session dropped.

Limits: one burst of moves, not a sustained rate (the stuck-robot runs in `campaigns/lists/planes/planes.list`
cover that); rows have 11 to 20 routers, but the container has 16 CPUs and no move took more than
9 s; at 4 planes each plane has only 2 robot leaves.

Runs (`~/capstone-runs/planes-bmp/runs` when run with the script; these were under `/tmp/phase1/runs`):
p1-s4 `9a95d53eac9b`, `b05b5102039f`; p1-s2 `63615798b91c`, `d40eca90a615`; 2 planes
`2f1612166aea`, `15f26ca01526`; 4 planes `675baafec691`, `a4de8428302b`.

### Sustained moves: the controls for the 10-plane runs

**In one sentence: at 1,500 moves/s for 60 s, the busiest leaf's bgpd was 67% busy on the original
fabric, 19% with one plane and one spine, and 1.6% with 10 planes, about the same as one of those planes
run on its own.**

`campaigns/sustained.sh campaigns/lists/planes/planes-ctl.list`, summarised by `campaigns/summarize/planes_stuck_summary.py`
(rows in `results/planes/planes_ctl_measured.json`). Same workload as `planes.list`: 2,000 robots
(200 for the single small plane), 60 one-second waves at the offered rate, seed 1, duplicate-address
detection on, then a per-robot check. `planes.list` compares 10 planes of 1 spine with 1 plane of 4
spines, which changes the robots per plane and the spine copies per leaf together; the controls
separate the two. Diagram: `docs/diagrams/6-ten-planes-tested.png`.

| Design | Spines x leaves per plane | Routers | Leaf bgpd busy at 1,000 moves/s | at 1,500 moves/s |
|---|---|---|---|---|
| 1 plane, 4 spines (original) | 4 x 8 | 13 | 50% | 67% |
| 1 plane, 1 spine (control) | 1 x 20 | 22 | 15% | 19% |
| 2 planes | 2 x 4 | 14 | 9% | 15% |
| 10 planes (p10) | 1 x 2 | 40 | 1.1% | 1.6% |
| one p10 plane alone (100 and 150 moves/s) | 1 x 2 | 4 | 1.1% | 1.5% |

Busy = the busiest robot leaf's bgpd CPU seconds over the 60 s of moves.

- Planes are independent: 10 planes together cost each leaf what one of them costs alone.
- Partitioning alone (10 planes against 1 plane, both with 1 spine per leaf): about 12x less.
- Spine copies alone (4 spines against 1, one plane): about 3.5x, close to the 4x in route changes.
- Busy follows route changes per leaf: 2 planes of 2 spines and 1 plane of 1 spine both give 4 route
  changes per leaf per move, and came out 15% and 19%. Across all rows a leaf handled 26,000 to
  46,000 route changes per bgpd CPU-second (median about 36,000).
- Every run achieved 96 to 99% of the offered rate, caught up within 1 s of the last wave, ended with
  every entry correct and dropped no session. No robot was left stuck in any run, including the
  original fabric at 1,500 moves/s, where an earlier run of `planes.list` recorded 504. This container
  has 16 CPUs; at these rates nothing saturated, so stuck robots do not tell the designs apart here.

Runs (`~/capstone-runs/planes-ctl/runs` in `frr-dev`), at 1,000 then 1,500 moves/s: original
`469f7cc0d58a`, `977f08384119`; 1 plane 1 spine `20c4fde763f0`, `a8012f32c7a0`; 2 planes
`1ba83d7eac85`, `c3363df739ed`; 10 planes `dae3d3e2e531`, `e9210695dd1c`; one plane alone (100 and
150 moves/s) `cc2a224c3736`, `db3b8e98b0a4`.

### One plane failing: the others do not notice

`CAPSTONE_INJECT_SCENARIOS=plane-down` (`injected_churn.plane_down_test`): every host moves one leaf
in its plane, bgpd is stopped on every spine of the last plane `CAPSTONE_PLANE_DOWN_AFTER` seconds in
and started again `CAPSTONE_PLANE_DOWN_SECONDS` later, and each plane's correctness and bgpd CPU are
sampled throughout. The test fails if any plane is not fully correct at the end.

2 planes (4 spines, 8 leaves), 8,000 hosts, spine3 and spine4 stopped 0.6 s into the move for 21 s
(`bbda714e864f`, saved as `results/planes/plane_down_measured.json`):

| | Plane 0 (healthy) | Plane 1 (spines stopped) |
|---|---|---|
| Move finished | 1.4 s | only after its spines returned |
| Correct entries while down | 100% throughout | 21% at lowest |
| Fully correct again | | 3.4 s after its spines returned, interrupted moves included |
| Leaf bgpd CPU | 0.68 s (a normal move: 0.71 s) | about 18 s (below) |
| Session drops | none | its 4 robot leaves and its controller leaf, 2 each |

Two earlier runs with 2,000 hosts (fault after the move had finished) gave the same picture:
healthy plane correct throughout, victim plane back 2.4 and 3.0 s after its spines returned. A run
started from the injected-churn page on 2026-11-26 (2 planes, 4 spines, 8 leaves, 2,000 hosts,
spines stopped 1.1 s in for 20.7 s, `922d7761344f`) did too: plane 1 100% correct throughout with
0.21 s of leaf bgpd CPU, plane 2 down to 17% and correct again 3.1 s after its spines returned,
sessions dropped only on plane 2's leaves.

**Route counts for a run with plane-down are counted into its last wave.** The scenario moves every
host again without starting a wave of its own, so the BMP counter (`inject_count.py`) adds that move
to the last wave. In `922d7761344f` the one wave showed 16,000 route changes on plane 1's leaves (two
moves of 8,000) and 20,000 on plane 2's (two moves plus about 4,000 routes sent again when its
spines returned), not the 8,000 of one move. Read route counts from runs without plane-down.

### The same switches, split into planes or not

**In one sentence: the same 2 spines and 4 robot leaves, run as one plane or as 2 planes of 1 spine
and 2 leaves, gave each leaf 32,000 or 8,000 route changes per move of 4,000 hosts, and 3.6x less
bgpd CPU.**

Two runs started from the injected-churn page on 2026-11-26: 4,000 hosts, 3 waves (every host moves
one leaf per wave), BMP route counting on. Means over the 3 waves, per robot leaf:

| | One plane (`ffb528297fe8`) | 2 planes of 1 spine and 2 leaves (`290f52e4b95e`) |
|---|---|---|
| Route changes per leaf per wave | 32,000 | 8,000 |
| Model (4 x hosts per plane x spines per plane) | 4 x 4,000 x 2 = 32,000 | 4 x 2,000 x 1 = 8,000 |
| UPDATEs per leaf per wave | 65 | 9 |
| Leaf bgpd CPU per wave | 0.83 s | 0.23 s |
| Leaf zebra CPU per wave | 0.70 s | 0.22 s |
| Convergence per wave | 1.37 s | 0.93 s |

- The route counts equal the model on every leaf in every wave, and the waves agree with each other.
- The 4x is two halvings: each leaf tracks half the hosts and hears each change from one spine
  instead of two. The route-count matrix above separates the two (same spines per leaf, 2 planes:
  half the route changes).
- No session drop and no duplicate-address flag in either run.

### Rate sweep against the hardware limit: each doubling of planes doubles the clean move rate

**In one sentence: with continuous moves, every design kept every robot correct up to the same
per-leaf load and failed above it, and the move rate at which it got there doubled with each
doubling of planes (750, 1,504, 2,980 and 5,841 moves/s).**

The target switches process at most 25,000 RT-2 routes per second (advertisements and withdrawals),
so each design was run at about 50%, 100% and 150% of the move rate that would ask each leaf for
that: 25,000 x planes / (4 x spines per plane). `campaigns/lists/planes/planes-rates.list`, run with
`PROFILE=bmp DAD_OFF=1 TIMEOUT=180 sh campaigns/sustained.sh` and summarised by
`campaigns/summarize/planes_rate_summary.py` (rows in `results/planes/planes_rates_measured.json`): 8,000 injected
robots, 8 robot leaves, 40 half-second waves (20 s of moves, a random subset each wave, each to a
random other leaf of its plane), duplicate-address detection off, BMP counting the routes each leaf
received per wave, then every robot checked on every leaf, giving up 3 minutes after the last wave.

| Design | Moves/s achieved | Demand per leaf vs 25,000/s | Routes per leaf per s (median) | Model | Wrong entries at the end |
|---|---|---|---|---|---|
| 1 plane, 4 spines | 750 | 50% | 12,408 | 12,408 | 0 |
| | 1,383 | 99% | 18,308 | 24,687 | 11,263 |
| | 2,046 | 147% | 16,780 | 36,839 | 22,309 |
| 1 plane, 2 spines | 1,504 | 50% | 12,379 | 12,379 | 0 |
| | 2,739 | 98% | 16,460 | 24,437 | 15,981 |
| | 3,935 | 145% | 16,208 | 36,157 | 30,386 |
| 2 planes, 2 spines each | 2,980 | 49% | 12,346 | 12,340 | 0 |
| | 5,308 | 95% | 16,512 | 23,829 | 5,223 |
| | 6,720 | 114% | 16,144 | 28,494 | 6,649 |
| 4 planes, 2 spines each | 5,841 | 49% | 12,274 | 12,274 | 0 |
| | 7,476 | 63% | 15,416 | 15,739 | 413 |

Demand = the model at the achieved rate (4 x spines per plane x moves/s / planes). Wrong entries =
(leaf, robot) pairs where the leaf's FDB or neighbor entry did not point at the robot's leaf.

- **The model holds whenever a leaf keeps up.** At every 50% point the measured per-second route rate
  equals the model to within 0.1% and every robot ends correct.
- **The clean move rate doubles with each doubling of planes:** 750 (1 plane, 4 spines), 1,504
  (1 plane, 2 spines), 2,980 (2 planes) and 5,841 moves/s (4 planes).
- **At the same move rate, more planes win:** at about 3,000 moves/s one plane with 2 spines left
  15,981 wrong entries and 2 planes none; at about 5,500 moves/s 2 planes left 5,223 and 4 planes none.
- **Every design fails at the same per-leaf load, about 16,000 to 18,000 routes per second.** That is
  this lab leaf's ceiling with BMP mirroring on (mirroring costs about a quarter of bgpd's CPU, see
  "BMP route mirroring adds a quarter to bgpd's CPU"), below the hardware's 25,000. On the target
  switches the same designs would fail at proportionally higher rates: 1,560, 3,125, 6,250 and
  12,500 moves/s.
- **A leaf that falls behind loses routes, not just time.** Above the ceiling a leaf received far
  fewer routes than the model, sometimes with no backlog after the moves (2 planes at 5,308 moves/s:
  16,512 against 23,829 a second, backlog 0): bgpd sends only the latest state of a robot that moved
  again before its update went out. The wrong entries did not clear within 3 minutes, as in "Fast
  moves leave robots on the wrong leaf for good" on the faults page.
- Leaf bgpd was 54 to 66% busy in the failing runs, not 100%: bgpd does its route work on one main
  thread (86 to 92% of its CPU in the proportional sweep, `results/scaling/ratio_measured.jsonl`), so it falls behind before the process
  total looks full.
- No session dropped and no BMP message was undecodable in any run.

Limits: one seed per point. The injector topped out at about 7,500 moves/s with 8,000 robots, so the
4-plane 100% point reached only 63% of its demand (it still left 413 wrong entries, close to the lab
ceiling). With a fixed robot count, faster rates also mean each robot moves more often (every 1 to
6 s here, real robots about every 10 s); the same-rate comparisons hold that roughly constant. With
BMP on, 16,000 robots ran out of memory on the lab VM.

Runs (`~/capstone-runs/planes-rates/runs` in `frr-dev`), in table order: `aa1747d4e2df`,
`d68b8f73598b`, `3d7b47ec6dd4`; `383bed8e18cf`, `b8709c02b92e`, `f64eb12924db`; `37ec8c88c3f6`,
`dcad241a9e52`, `6aee821edf05`; `05883b4f4bbf`, `c89f5938b0cf`.

### A leaf's bgpd spins while a spine's bgpd is down

**In one sentence: while the spines' bgpd was stopped, each leaf's bgpd in that plane used about 87%
of a CPU core for the whole outage, retrying the connection about 4,400 times a second, and stopped
the moment the spines returned.**

Seen in all three plane-down runs (16.8, 17.3 and 18 s of bgpd CPU per victim leaf in about 21 s).
The CPU timeline is flat at about 0.87 s per second from about 1.5 s after the stop until the
restart, and recovery itself costs almost nothing (0.04 s). FRR's own accounting on leaf5 over the
21 s outage (`show event cpu` before the stop and just before the restart):

| Callback | CPU | Calls |
|---|---|---|
| BGP keepalives thread (total) | 11.3 s | 374,645 |
| `bgp_event` | 10.3 s | 186,494 |
| `bgp_nht_ifp_initial` | 0.35 s | 93,246 |
| `bgp_connect_check` | 0.33 s | 93,247 |

93,247 connect checks in 21 s for 2 spines: each peer is retried about every 0.45 ms instead of
after the connect-retry timer. The spine's interface stays up with nothing listening, so each attempt
is refused at once.

**Not specific to planes.** One plane, 2 spines, 4 leaves, 4,000 hosts moving, `bgp:spine-kill`
(spine1's bgpd stopped for 22 s while spine2 stayed up, `85a4938b64ab`): leaf1's bgpd used 8.8 s of
CPU in 10 s while spine1 was down, with 49,464 `bgp_connect_check` calls for that one peer (about
4,900 a second); every leaf used about 20 s of bgpd CPU over the scenario, against 0.45 s on spine2.
The audit found no wrong routes. So rebooting one spine in today's fabric puts every leaf's bgpd
near a full core until the spine is back. Not yet checked: whether `timers connect` changes it, and
whether a numbered (non-interface) peer does the same.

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
- **bgpd disturbed 1.5 s into a move of 4,000 hosts, all BGP tables audited**
  (`8c31c9a80c8e`, `e8a785713822`, one try each unless noted). After each of
  these, every router held exactly the right routes for every host, with one
  path per spine, the same sequence number everywhere, and zebra matching
  bgpd: soft clear on a leaf; soft outbound clear on the spines (4 tries);
  the L2 VNI's import route-target removed for 5 s on a leaf, and the same
  for its export route-target and for the tenant VRF's import route-target;
  a leaf's VTEP address withdrawn from the underlay for 10 s; one spine
  session shut down for 10 s; the EVPN address family deactivated on a leaf
  for 5 s; and a deny-all outbound route-map on one spine for 10 s.
  Convergence took 10 to 19 s against 9 s for an undisturbed move. The soft
  inbound clear is finding 9.
- **More bgpd changes 1.5 s into a move of 4,000 hosts, all BGP tables
  audited**: an outbound route-map added to and removed from one neighbor
  (2 tries, `25bbada82d99`); one spine session shut down and brought back,
  and `bgp shutdown` of the whole of leaf2's bgpd for 10 s
  (`4fcf3f721e6a`); `advertise ipv4 unicast` removed and re-added in the
  tenant VRF, and the VNI's route distinguisher changed and changed back
  (`360f11000237`); `maximum-paths` changed and a `maximum-prefix` limit
  that tears the sessions down (`fb4684ed475c`); `frr-reload.py` with an
  unchanged configuration (`0177d22702c7`). Every router's tables were
  right afterwards. Removing and re-adding the L3 VNI was clean in 2 of 3
  runs (`2b4fcdb2c85e`, `6e7cb9c78b1d`); in the first (`360f11000237`)
  leaf2's bgpd kept a leftover local path, not selected as best, in the
  tenant VRF for 686 hosts that had moved away. It did not repeat and is
  not counted as a finding.
- **Keepalive 1 s and hold time 3 s during moves**: sessions dropped with
  "Hold Timer Expired" in one of the two moves in each of four runs
  (`1b88e823329e`, `34b6eab678d6`, `05552056bb87` at 8,000 hosts,
  `163478766a02` at 4,000). In each case several routers expired their
  sessions within the same 0.2 s, and bgpd on two different routers logged
  the same delay at the same moment (`CPU starvation ... getting executed
  4165ms late` on leaf1 and `4135ms late` on spine2, 26 ms apart), while the
  test was reading every router's tables. That points at the whole lab VM
  stalling for about 4 s, not at one bgpd. Every table was correct after the
  sessions came back. With the default 9 s hold time no session dropped in
  any run. Not counted as an FRR defect.
- **bgpd killed for 20 s during a move of 4,000 hosts, all BGP tables
  audited** (`b9708ae70296`): on a spine and on a leaf, each once without
  and once with BGP graceful restart enabled on every router. In all four
  tries every router's BGP tables and zebra were correct afterwards; the
  kernel view was right 25 to 33 s after the move started.
- **bgpd memory over add and remove cycles** (`f350ca5406ba`): all 4,000
  hosts removed and added back on the next leaf, six times. With no hosts
  present, every one of bgpd's 144 allocation counters (`show memory`) had the
  same value after each cycle on every router, and bgpd's resident memory did
  not change (42 MB per leaf, 24 MB per spine). No leak.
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
