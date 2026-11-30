# Warehouse robot mobility on a BGP EVPN fabric

A test suite for the FRRouting control plane when thousands of hosts keep moving between
leaf switches, as warehouse robots do when they roam between access points. Every move goes
through the real EVPN path in FRR:

> the new leaf's zebra learns the MAC → its mobility sequence number goes up → bgpd sends a
> type-2 (MAC/IP) route through the spines → every other leaf installs it → the old leaf withdraws
> its route.

The suite measures how long that takes and what it costs as the fabric grows, injects faults while
it is happening, and checks afterwards that every router agrees on where every host is. It has
found nine FRR control-plane defects so far ([docs/FINDINGS.md](docs/FINDINGS.md)).
Readable summaries are in [docs/reports/](docs/reports/).

Built for a Carleton University capstone in collaboration with Cisco.

![The lab fabric](docs/diagrams/1-our-fabric.png)

## Results

### FRR defects found

Each has a reproducer, debug-log evidence and the code location. Details, run IDs and fixes are in
[docs/FINDINGS.md](docs/FINDINGS.md).

| # | Defect | Where |
|---|---|---|
| 1 | After a move the new leaf never learns the host's IP, so no MAC+IP route is sent (upstream [FRR #14156](https://github.com/FRRouting/frr/issues/14156)); a fix is tested in [patches/](patches/) | zebra |
| 2 | A leaf re-advertises a stale MAC and wins (under investigation) | not yet known |
| 3 | bgpd blocks for tens of seconds freeing a large clear-node queue | bgpd |
| 4 | A stale remote VXLAN FDB entry is left when a host becomes local (probable) | zebra |
| 5 | With duplicate-address detection freeze on, a moving host's IP is lost when the freeze ends | zebra |
| 6 | zebra silently loses kernel events when its netlink socket overflows; a proposed fix (not yet tested) is in [patches/](patches/) | zebra |
| 7 | After zebra alone restarts, bgpd does not send it the EVPN routes again | bgpd / zebra |
| 8 | A leaf whose VXLAN device was down claims back hosts that moved away | zebra |
| 9 | A soft inbound clear during moves leaves withdrawn routes advertised for good | bgpd |

### Where the control plane slows down

- The routes each leaf handles per move grow with the number of spines, and bgpd packs them into
  ever smaller UPDATE messages: 10 times the spines gave about 160 times the messages per move.
- Every router has no route for a moving robot's IP for about 0.3 s per move, because the old
  MAC+IP route is withdrawn before the new one arrives.
- A full `show bgp ... json` of the EVPN table stalls bgpd's main thread for 1 to 4.5 s.

### Multi-plane EVPN

Splitting the same robots and leaves into P independent EVPN planes, with each robot in one plane,
divides every leaf's route changes per move by exactly P. Leaf CPU and UPDATE messages fall faster
than that. Under continuous moves, the highest rate at which every robot stayed correct doubled
each time the route load per leaf halved: 750 moves/s with 1 plane of 4 spines, 1,504 with 1 plane
of 2 spines, 2,980 with 2 planes and 5,841 with 4 planes.

![Ten planes as tested](docs/diagrams/6-ten-planes-tested.png)

## How the suite works

### Three ways to move hosts

| | Robots | Injected churn | Multi-plane |
|---|---|---|---|
| A host is | a network namespace that sends real ARP | a MAC and IP added to a leaf's kernel with batched `bridge fdb` / `ip neigh` | injected hosts, as in the middle column |
| A move | turns the robot's port on the old leaf off, then the new one on (break before make) | moves the host's kernel entries to the next leaf | moves a host only within its own plane |
| Scale | 4 to 128 robots | up to 16,000 hosts on a 6 GB VM | up to 20 planes |
| Used for | accurate per-move timing | scale, sustained load and fault injection | comparing partitioned fabrics |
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
ui/                     lab web UI (Flask): start runs, live graphs, results pages
campaigns/              run scripts and their lists, one folder per architecture
  lists/injected/       bgpd/zebra faults, churn, stale-route replay, spine counts
  lists/scaling/        proportional sweep, route-table size, sustained-rate sweep
  lists/planes/         multi-plane route counts, sustained moves, rate sweep
  summarize/            one-run and per-campaign summaries
  robots/               sweep of robot experiments
results/                saved measurements behind the findings and the UI (scaling/, planes/)
docs/                   findings, test plan, measurement method, harness notes, diagrams
  reports/              stand-alone result pages (open in a browser)
patches/                zebra fixes: tested for finding 1, proposed for finding 6
tools/                  kernel FDB ceiling, netlink overflow reproducer, saved-run replay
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

# The lab UI on port 5000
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
