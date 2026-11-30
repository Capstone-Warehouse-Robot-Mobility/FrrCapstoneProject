# Control-plane test plan

Goal: find FRR control-plane defects (bgpd, zebra) in the EVPN fabric, prove
each one, and test a fix. Written 2026-11-10 after the first churn campaign.

## What the first campaign taught us

- Every defect so far came from a small or medium run (64 robots to 16,000
  injected hosts) with a correctness check or a fault injected, not from
  pushing host count. Scale runs above 16,000 hosts mostly measured the lab VM.
- A defect is only useful to report once it has four things: a short
  reproducer, a debug trace that shows the faulty decision, the code location,
  and a fix or upstream reference. Findings 1 and 5 have all four; 2, 3, 4 and
  the new candidate 6 do not yet.
- The FRR under test is a development snapshot (`10.8.0-dev`). Without a run on
  the latest stable release we cannot say whether a defect is new or old.
- There is no sanitizer build. Bridge and neighbor events now cross from
  zebra's dataplane thread to its main thread, which is where memory and
  threading faults would hide.

## Rules for every run

- Lab limit: 16,000 hosts on this 6 GB VM. Larger runs only for a specific
  question.
- Every run ends with the final-state check: each host's MAC and MAC+IP on the
  right VTEP on every leaf, in the kernel and in zebra, plus no core files.
- Random runs take a seed and are repeated over at least 5 seeds.
- A failure is first checked against raw state (kernel bridge and neighbor
  tables, `show evpn mac`, `show bgp l2vpn evpn`). Harness or lab causes are
  fixed and kept out of `FINDINGS.md`.
- Reproduce with debug logging: `CAPSTONE_INJECT_DEBUG=1` writes
  `<leaf>/frr-debug.log` (zebra kernel and VXLAN debug).

## Phase A: close the open findings (first)

| Item | Question to answer | Run |
|---|---|---|
| Finding 6: zebra loses kernel events on a netlink overflow (cause found) | Does it occur with `zebra -s 90000000`? What burst size triggers it at each buffer size? Does a fix that checks the probe error and re-reads the kernel recover? | Bursts of 250 to 4,000 per leaf, 10 repeats, default and 90 MB buffers; then the same with the fix |
| Finding 2: a leaf re-advertises a stale MAC and wins | What makes zebra treat the MAC as local? | 64 robots, random moves, debug and FDB recording, seeds 1 to 10 |
| Finding 3: bgpd blocks freeing a clear-node queue | Does it block a running router? | 16,000 routes; `clear bgp *`, peer shutdown, peer-group delete; measure main-thread stall and whether other sessions hit hold time |
| Finding 4: stale remote VXLAN entry | Does traffic to the returned host fail? | Robot leaves and returns; ping from a host on another leaf and on the same leaf |

## Phase B: sanitizer builds

Build FRR with AddressSanitizer, then ThreadSanitizer. Run every scenario at
400 hosts (learn burst, full moves, random moves, overlapping moves, bgpd kill,
spine reset, link flap, duplicate host, DAD freeze). Any sanitizer report is a
candidate finding with a stack trace attached.

## Phase C: fault injection during churn

4,000 hosts, a fault 1 to 2 s into a move of every host, 5 seeds each.

Already clean: bgpd kill, spine BGP reset, one underlay link flap.

Not yet tested:
- zebra killed and restarted on a leaf (bgpd keeps running)
- both spine links of one leaf down, then up
- both spines' BGP reset at once
- VXLAN device or bridge down and up on a leaf
- VNI removed and re-added under load
- `clear bgp l2vpn evpn *` on a leaf and on a spine
- BGP graceful restart enabled, then bgpd restart
- config reload (`frr-reload.py`) with no change and with a VNI change

## Phase D: mobility races

- Overlapping moves: 4,000 and 16,000 hosts, a wave every 1 s and 0.25 s.
- Ping-pong: the same hosts between two leaves every 0.2 to 2 s (sequence
  number races, DAD on and off, freeze on).
- Same host learned on two leaves within 50 ms.
- Move during withdraw: host deleted on the old leaf, added on the new one
  after 0, 0.1, 0.5 and 2 s.
- Sticky MAC moved; frozen MAC cleared while moving.

## Phase E: coverage the topology lacks today

IPv6 hosts (neighbor discovery), a second VLAN and VNI, routed traffic through
the L3 VNI (VRF500) after moves, and real robot hosts sending traffic for any
finding first seen with injected hosts.

## Phase F: baseline and soak

- Rerun each reproducer on the latest FRR stable release; record new or old.
- One 2-hour soak at 8,000 hosts with random moves, for memory growth only.

## Where things are

- `campaigns/run.sh`: one guarded injected run (memory, disk and time limits).
- `campaigns/run_list.sh` with `campaigns/lists/injected/churn.list`: the first campaign's runs.
- `campaigns/summarize/injsum.py`: one-screen summary of a run.
- Results: `/tmp/capstone-inject/<run>` and `/tmp/overnight` in `frr-dev`.
