# Route churn in a BGP EVPN fabric with moving warehouse robots

Warehouse robots roam between Wi-Fi access points, and every move is a BGP EVPN event: the new
leaf advertises the robot's MAC and MAC/IP routes, the old leaf withdraws them, and every spine
copies all four changes to every leaf. **Each leaf therefore handles 4 × spines × moves per second
route changes, which grows with the whole warehouse and passes the roughly 25,000 route changes
per second a production router can process.**

This repository is the lab that measures that churn on real FRRouting routers, and the research
on keeping it under the limit. Built for a Carleton University capstone in collaboration with Cisco.

![Route changes per leaf per second](docs/diagrams/route-churn-per-leaf.png)

## Results

### Route churn passes the router limit

- **Measured exactly.** BMP route counts matched 4 × spines × moves per second on every leaf in
  every run the routers could keep up with.
- **Where it breaks.** With robots moving 6 times a minute, a 4:1 leaf-to-spine fabric passes
  25,000 route changes per second per leaf at about 8,000 robots, and an 8:1 fabric at about 11,000.
  A 50,000-robot warehouse needs 1,000,000 per second per leaf, 40 times the limit.
- **In the lab.** A leaf running FRR fell behind at about 16,500 route changes per second. Past
  that, robots were left on the wrong leaf at the end of the run
  ([Finding 10](docs/FINDINGS.md)).
- **Messages grow faster than routes.** bgpd packs the routes into ever smaller UPDATEs as spines
  are added: 10 times the spines gave about 160 times the messages per move.

The lab UI's **Route churn** page shows these numbers for any warehouse size, next to the lab
measurements behind them; its **Churn runs** page starts a run and compares each wave's BMP counts
with the formula (`python3 ui/visualizer_server.py`, then http://localhost:5000).

### Designs that bring it back under the limit

| Design | Effect on route churn per leaf | Status |
|---|---|---|
| Multi-plane EVPN: independent planes, each robot in one | ÷ number of planes, exactly; the sustained move rate doubled with each halving of per-leaf load (750, 1,504, 2,980 and 5,841 moves/s) | Measured |
| EVPN sessions to 2 spines only | −50% route changes, −84% UPDATEs, convergence 69 s → 26 s | Measured |
| Shared route distinguisher | −39% route changes | Measured |
| Both of the above | −71% route changes, −86% UPDATEs | Measured |
| Anchor scoping: only the controller's leaves track robots | other leaves near zero | Research |
| Tracking zones: a move is told only to its zone | about 10× fewer | Research |
| One update per move | 4 route changes per move → 1 | Research |
| Clock-stamped MAC mobility: order moves by when each leaf saw the robot | removes sequence-number races when leaves miss updates | Research |

Details: [docs/research/](docs/research/) (designs, measurements, slides) and
[docs/FINDINGS.md](docs/FINDINGS.md) (multi-plane measurements).

![Ten planes as tested](docs/diagrams/5-multi-plane-evpn.png)

### FRR defects found along the way

Driving FRR with this much churn exposed ten control-plane defects. Each has a reproducer,
debug-log evidence and the code location ([docs/FINDINGS.md](docs/FINDINGS.md); plain-language
versions in [docs/reports/](docs/reports/)).

| # | Defect | Where |
|---|---|---|
| 1 | After a move the new leaf never learns the host's IP, so no MAC+IP route is sent (upstream [FRR #14156](https://github.com/FRRouting/frr/issues/14156)); a fix is tested in [patches/](patches/) | zebra |
| 2 | A leaf re-advertises a stale MAC and wins (under investigation) | not yet known |
| 3 | bgpd blocks for tens of seconds freeing a large clear-node queue | bgpd |
| 4 | A stale remote VXLAN FDB entry is left when a host becomes local (probable) | zebra |
| 5 | With duplicate-address detection freeze on, a moving host's IP is lost when the freeze ends | zebra |
| 6 | zebra silently loses kernel events when its netlink socket overflows; an untested fix is in [patches/](patches/) | zebra |
| 7 | After zebra alone restarts, bgpd does not send it the EVPN routes again | bgpd / zebra |
| 8 | A leaf whose VXLAN device was down claims back hosts that moved away | zebra |
| 9 | A soft inbound clear during moves leaves withdrawn routes advertised for good | bgpd |
| 10 | Under fast moves, a silent host that returns to a leaf too soon is left on the wrong leaf | zebra (MAC mobility race) |

Also measured: every router has no route for a moving robot's IP for about 0.3 s per move, and a
full `show bgp ... json` of the EVPN table stalls bgpd for 1 to 4.5 s.

## How the suite works

### Three ways to move hosts

| | Robots | Injected churn | Multi-plane |
|---|---|---|---|
| A host is | a network namespace that sends real ARP | a MAC and IP added to a leaf's kernel with batched `bridge fdb` / `ip neigh` | injected hosts, as in the middle column |
| A move | turns the robot's port on the old leaf off, then the new one on (break before make) | moves the host's kernel entries to the next leaf | moves a host only within its own plane |
| Scale | 4 to 128 robots | up to 16,000 hosts on a 6 GB VM | up to 20 planes |
| Used for | accurate per-move timing | route churn at scale, sustained load, fault injection | comparing partitioned fabrics |
| Code | `lab/mobility_io.py` | `scenarios/injected_churn.py` | `lab/benchmark_topology.py` (planes) |

### What is measured, and how

| Source | Code | What it shows |
|---|---|---|
| BMP (BGP Monitoring Protocol) from each router's bgpd, Loc-RIB with route mirroring | `collectors/bmp_stream.py`, `bgp_decode.py`, `inject_count.py` | When each RT-2 entered each router's table, and exactly how many each router received |
| Kernel bridge FDB events, read through netlink in each leaf | `collectors/fdb_listener.py`, `evpn_monitor.py` | When the remote leaf's forwarding state actually changed |
| Kernel FDB and neighbor tables, polled during injected waves | `scenarios/injected_churn.py` | Convergence: the time until every leaf points every host at the right VTEP |
| `vtysh` JSON table dumps after each scenario | `analysis/bgp_audit.py` | Correctness: every router's BGP, zebra and kernel tables agree, with the same mobility sequence everywhere |
| `/proc`, `show event cpu`, work-queue counters | `collectors/router_observer.py` | CPU per daemon and per function, memory, queue depths |
| BGP packet capture (optional) | `collectors/bgp_capture.py` | UPDATEs on the wire, as a cross-check |

Harness overhead, collector overhead and control-plane time are reported separately, so a slow test
tool is never reported as a slow router ([docs/MEASUREMENT.md](docs/MEASUREMENT.md)). BMP costs CPU
of its own, so route counts come from runs with BMP on, and CPU and timing from matching runs with
it off.

## Layout

```
test_evpn_capstone.py   the topotest: builds the fabric and runs one experiment
leaf1-5/, spine1-2/     router configurations for the default fabric
lab/                    topology generator, experiment settings, robot moves, reachability probe
collectors/             BMP, kernel FDB and /proc collectors, RT-2 decoder, route counter
scenarios/              injected churn, fault scenarios, robot traffic generator
analysis/               convergence analysis, BGP table audit, time series, scaling projection
ui/                     lab web UI (Flask): route churn against the router limit, and churn runs
campaigns/              run scripts and their lists, one folder per architecture
  lists/injected/       bgpd/zebra faults, churn, stale-route replay, spine counts
  lists/scaling/        proportional sweep, route-table size, sustained-rate sweep
  lists/planes/         multi-plane route counts, sustained moves, rate sweep
  lists/research/       the configuration changes that cut churn (EVPN to 2 spines, shared RD)
  summarize/            one-run and per-campaign summaries
  robots/               sweep of robot experiments
results/                saved measurements behind the findings and the UI (scaling/, planes/, research/)
docs/                   findings, test plan, measurement method, harness notes, diagrams
  reports/              stand-alone result pages (open in a browser)
  research/             designs for cutting route churn: anchors, zones, clock-stamped mobility
patches/                zebra fixes: tested for finding 1, untested for finding 6
tools/                  kernel FDB ceiling, netlink overflow reproducer, saved-run replay, UI page check
unit/                   unit tests (no routers needed)
```

## Running it

The suite is an FRR topotest. Put this folder at `tests/topotests/bgp_evpn_capstone/` in an FRR
source tree and build FRR as described in the
[topotest guide](https://docs.frrouting.org/projects/dev-guide/en/latest/topotests.html). The lab
was a 4-CPU, 6 GB Linux VM with FRR `10.8.0-dev` in a container.

```sh
cd tests/topotests

# Default fabric (2 spines, 4 robot leaves, 1 controller leaf) with 8 robots, BMP and every collector on
sudo -E python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py

# A chosen experiment
sudo -E CAPSTONE_EXPERIMENT='{"robots":16,"active":16,"cycles":5,"interval":5,"pattern":"burst","profile":"full"}' \
  python3 -m pytest -s bgp_evpn_capstone/test_evpn_capstone.py

cd bgp_evpn_capstone

# One injected run: 4,000 hosts, 2 waves of moves, 2 spines, BMP route counting on
sh campaigns/run.sh demo 4000 2 2 bmp

# A campaign: every bgpd fault scenario, 3 rounds
ROUNDS=3 sh campaigns/run_list.sh campaigns/lists/injected/bgpd-faults.list

# Multi-plane route counts, then the summary
sh campaigns/sweep.sh campaigns/lists/planes/planes-bmp.list
python3 campaigns/summarize/planes_summary.py

# The lab UI on port 5000: Route churn and Churn runs pages
python3 ui/visualizer_server.py

# Unit tests
cd unit && python3 -m pytest --noconftest .
```

Every script prints its usage when run without arguments. Results go to `/tmp/overnight` (result
lists and logs) and `/tmp/capstone-inject` (one folder per run), which the UI reads; set `OUT` and
`RUNS` to keep them somewhere else. Experiment settings are documented in `lab/experiment.py`, and
fault scenario names in `scenarios/injected_churn.py`.

## Credits

Ahmed Al-Khazaali, Sanil Srivastava and Hugo, Carleton University, with Patrice Brissette (Cisco),
who wrote the original topotest and visualizer. The test suite follows the FRR topotest license
(ISC); the patches in `patches/` modify FRR and are GPL-2.0-or-later, as FRR is.

Key commits, by topic (route churn, BMP, research, findings, multi-plane):
[docs/HIGHLIGHTS.md](docs/HIGHLIGHTS.md).
