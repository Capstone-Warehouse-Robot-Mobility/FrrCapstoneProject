# Evidence: moved host's IP not re-learned (FRR issue #14156)

What this file adds to the known issue, and the raw data behind each claim.
All timings were measured on one lab VM (4 CPUs, 5.9 GB RAM, Linux 5.15)
running every router, the test harness and the BMP collector; they describe
FRR on that machine. Raw files for the diagnostic run are kept in
`~/capstone-evidence/854adb83969f/` on the lab VM (`leaf2.zebra.log`,
`observations.jsonl.gz`, `run.json`).

**Background.** Before a host moves to a leaf, that leaf holds the host's IP as
a remote neighbor that zebra installs with `NUD_NOARP` (`state 0x40`). Linux
does not let a received ARP update a `NOARP` entry, so the host's ARPs on
arrival do not create a local neighbor. FRR issue #14156 (open since
2023-08-06) reports this root cause:
https://github.com/FRRouting/frr/issues/14156

> **Correction (later the same day).** The rates in section 3 were measured
> on an FRR build with `--enable-gcov`, which slows every daemon. On a normal
> build the same tests lost the IP in 0% of moves with 3 ARPs and 2 spines,
> 2.7% with 4 spines, and 53% with 1 ARP. See "Correction: build speed
> matters a lot" in `CONTROL_PLANE_FINDINGS.md`.

## 1. It is a race with BGP timing

The host's IP is learned only if the old leaf's MAC+IP withdrawal reaches the
new leaf, and zebra removes the stale `NOARP` entry, before the host's last
ARP. Otherwise no ARP is left to learn from.

### Across all moves

Runs `9260b0eb9bab` (16 robots) and `cc6439e81659` (64 robots), staggered
moves, 3 ARPs per move 200 ms apart, 2 spines. For each move: when the old
leaf's MAC+IP withdrawal appeared in the new leaf's BGP Loc-RIB (BMP), compared
with the robot's last ARP; and whether the new leaf advertised the robot's
MAC+IP within 2 s of its first ARP.

| Withdrawal reached the new leaf | IP learned within 2 s | IP not learned |
|---------------------------------|-----------------------|----------------|
| before the robot's last ARP     | 306                   | 0              |
| after the robot's last ARP      | 4                     | 10             |

Nine of the ten failures had the withdrawal arrive 20 to 250 ms after the last
ARP; the tenth is a different case (see `CONTROL_PLANE_FINDINGS.md`,
finding 2). In burst runs a few moves also failed with the withdrawal reaching
bgpd shortly before the last ARP (2 of 256 at 64 robots, 33 of 512 at 128);
zebra removes the kernel entry after bgpd processes the withdrawal, and under
burst load that lag is the likely reason. This has not been measured directly.

### Side by side: one failure and one success, same run, same leaf

Diagnostic run `854adb83969f` (64 robots, burst, `debug zebra vxlan` and
`debug zebra kernel`). Both robots move from leaf1 to leaf2. Times are
milliseconds after the robot's first ARP, from the harness and BMP; the
matching zebra log lines on leaf2 are below.

| Step                                                                | robot5 (45.0.1.5): IP lost                   | robot8 (45.0.1.8): IP learned                                                                   |
|---------------------------------------------------------------------|----------------------------------------------|-------------------------------------------------------------------------------------------------|
| Before the move, leaf2 holds the IP as remote `NOARP`               | yes (line 4539)                              | yes (line 7317)                                                                                 |
| Robot's MAC learned, MAC-only route sent                            | +16 ms (zebra), BMP +136 ms                  | −108 ms (zebra), BMP −38 ms: a frame from the robot reached leaf2 before its first recorded ARP |
| zebra runs the "remote neighbors TBD" step, nothing done for the IP | line 5997                                    | line 7590                                                                                       |
| Robot's three ARPs finish                                           | +561 ms                                      | +503 ms                                                                                         |
| Old leaf's MAC+IP withdrawal in leaf2's BGP table (BMP)             | **+859 ms, after the last ARP**              | **+240 ms, before the last ARP**                                                                |
| zebra deletes the stale neighbor                                    | +837 ms (line 6409)                          | +237 ms (line 7671)                                                                             |
| Kernel learns the IP from an ARP                                    | **never**                                    | +456 ms (line 7761)                                                                             |
| leaf2 advertises MAC+IP                                             | **+31,360 ms**, only when the robot moves on | +523 ms (BMP), line 7765                                                                        |

The only difference is whether a host ARP arrived after zebra removed the
stale entry.

**robot5 (fails), leaf2 `zebra.log`:**

```
4539 15:25:26.952887 Tx RTM_NEWNEIGH family ipv4 IF br1000(71) Neigh 45.0.1.5 MAC 02:00:00:00:00:05 flags 0x10 state 0x40 ext_flags 0x0
5990 15:26:41.066757 Rx RTM_NEWNEIGH AF_BRIDGE IF 5 st 0x2 fl 0x0 MAC 02:00:00:00:00:05 nhg 0 vni 0
5994 15:26:41.069606 UPD MAC 02:00:00:00:00:05 intf eth-robot5(5) VID 0 -> VNI 1000 curFlags REM
5996 15:26:41.069649 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:05 IP (null) seq 1 L2-VNI 1000 ESI - to bgp
5997 15:26:41.069864 Processing neighbors on local MAC 02:00:00:00:00:05 ADD, VNI 1000
6356 15:26:41.865441 Recv MACIP DEL VNI 1000 MAC 02:00:00:00:00:05 IP 45.0.1.5 Remote VTEP 10.0.0.1 from bgp
6378 15:26:41.882308 Tx RTM_DELNEIGH family ipv4 IF br1000(71) Neigh 45.0.1.5 MAC null flags 0x10 state 0x0 ext_flags 0x0
6409 15:26:41.887591 Del neighbor 45.0.1.5 intf br1000(71) -> L2-VNI 1000
      (no further entry for 45.0.1.5 until 15:27:12, when the robot moves on)
8350 15:27:12.276763 Rx RTM_NEWNEIGH family ipv4 IF 71 NSID 0 IP 45.0.1.5 MAC 02:00:00:00:00:05 state 0x4 flags 0x0 ext_flags 0x0, proto 0
8363 15:27:12.278515 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:05 IP 45.0.1.5 seq 1 L2-VNI 1000 ESI - to bgp
```

**robot8 (succeeds), leaf2 `zebra.log`:**

```
7317 15:26:44.221475 Tx RTM_NEWNEIGH family ipv4 IF br1000(71) Neigh 45.0.1.8 MAC 02:00:00:00:00:08 flags 0x10 state 0x40 ext_flags 0x0
7585 15:27:10.010400 Rx RTM_NEWNEIGH AF_BRIDGE IF 53 st 0x2 fl 0x0 MAC 02:00:00:00:00:08 nhg 0 vni 0
7589 15:27:10.012689 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:08 IP (null) seq 2 L2-VNI 1000 ESI - to bgp
7590 15:27:10.013961 Processing neighbors on local MAC 02:00:00:00:00:08 ADD, VNI 1000
7659 15:27:10.338165 Recv MACIP DEL VNI 1000 MAC 02:00:00:00:00:08 IP 45.0.1.8 Remote VTEP 10.0.0.1 from bgp
7667 15:27:10.353830 Tx RTM_DELNEIGH family ipv4 IF br1000(71) Neigh 45.0.1.8 MAC null flags 0x10 state 0x0 ext_flags 0x0
7671 15:27:10.355091 Del neighbor 45.0.1.8 intf br1000(71) -> L2-VNI 1000
7761 15:27:10.574272 Rx RTM_NEWNEIGH family ipv4 IF 71 NSID 0 IP 45.0.1.8 MAC 02:00:00:00:00:08 state 0x4 flags 0x0 ext_flags 0x0, proto 0
7765 15:27:10.574560 Send MACIP Add f None  state 1 MAC 02:00:00:00:00:08 IP 45.0.1.8 seq 2 L2-VNI 1000 ESI - to bgp
```

Excerpts drop the date (2026/11/09), the `ZEBRA:` prefix and the message ID;
the text is otherwise as logged. Flags: `state 0x40` is `NUD_NOARP`,
`flags 0x10` is `NTF_EXT_LEARNED`, `state 0x4` is `NUD_STALE` (learned from a
received ARP).

## 2. FRR does not recover on its own

robot5's log shows zebra deleting the stale entry (line 6409) and then nothing
for 45.0.1.5 for 31 s: no probe and no new neighbor. In the source, zebra
leaves remote neighbors alone when the MAC becomes local, and deletes the
remote neighbor on withdrawal without probing:

- `zebra/zebra_dplane.c:5973`: remote neighbors are installed with
  `DPLANE_NUD_NOARP`.
- `zebra/zebra_evpn_neigh.c:901` (`zebra_evpn_process_neigh_on_local_mac_change`):
  "The action for remote neighbors is TBD. NOTE: We can't simply uninstall
  remote neighbors as the kernel may accidentally end up deleting a just-learnt
  local neighbor."
- `zebra/zebra_evpn_neigh.c:2207` (`zebra_evpn_neigh_remote_uninstall`): the
  remote neighbor is uninstalled and deleted (line 2237); nothing asks the host
  to answer.

Source: the lab's FRR checkout (pbrisset/frr, commit 8cee71accd); none of these
files has local changes.

## 3. How often it happens

Each row is one run of robot moves on the lab VM. "IP not learned" means the
destination leaf did not advertise the robot's MAC+IP within 2 s of its first
ARP (from BMP Loc-RIB monitoring). Rates depend on this machine's speed; the
trends are the result.

| Run            | Robots | Spines | Pattern   | ARPs per move         | Moves          | IP not learned                  |
|----------------|--------|--------|-----------|-----------------------|----------------|---------------------------------|
| `9260b0eb9bab` | 16     | 2      | staggered | 3                     | 64             | 3 (4.7%)                        |
| `cc6439e81659` | 64     | 2      | staggered | 3                     | 256            | 6 (2.3%), plus 1 finding-2 case |
| `00d20b009818` | 64     | 2      | burst     | 3                     | 256            | 9 (3.5%)                        |
| `6b87c6fad6fd` | 128    | 2      | burst     | 3                     | 512            | 66 (12.9%)                      |
| `76988c4ecd3c` | 64     | 4      | burst     | 3                     | 256            | 74 (29%)                        |
| `513b923f3fac` | 64     | 6      | burst     | 3                     | 256            | 129 (50%)                       |
| `84e093cca599` | 64     | 2      | burst     | **1**                 | 248 classified | 141 (57%)                       |
| `854adb83969f` | 64     | 2      | burst     | 3, with debug logging | 256            | 55 (21%)                        |

- More spines: 3.5% with 2, 29% with 4, 50% with 6. On this VM extra spines
  also add routers sharing the same 4 CPUs, so fan-out and CPU contention are
  not separated.
- One ARP per move, like a typical host's single gratuitous ARP: 57%.
- A slower zebra (debug logging on): 3.5% rose to 21% in an otherwise identical
  run.
- When the IP is not learned, it stays unadvertised until the host next sends
  ARP; in these runs, its next move (8 to 64 s later).
