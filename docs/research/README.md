# Research: keeping route churn under the router limit

The test suite measures the problem; this folder holds the research on fixing it.

## The problem

Every robot move costs each leaf 4 route changes from every spine: the new leaf advertises a MAC
route and a MAC/IP route, the old leaf withdraws both, and each spine reflects all four to every
leaf. So, per leaf:

```
route changes per second = 4 x spines x robot moves per second
```

The lab confirmed this exactly with BMP route counts, in every run where the routers kept up
([../FINDINGS.md](../FINDINGS.md), "Partitioned planes"). A production router processes about
25,000 route changes per second. With robots moving 6 times a minute and every leaf peering with
every spine:

![Route changes per leaf per second](../diagrams/route-churn-per-leaf.png)

| Warehouse | Leaves | Route changes per leaf (4:1 leaf-to-spine) | Against 25,000/s |
|---|---|---|---|
| Small: 100 robots | 10 | 120/s | fits |
| Large: 50,000 robots, 25 access points per leaf | 200 | 1,000,000/s | 40× over |
| Large: 50,000 robots, 1 access point per leaf | 5,000 | 25,000,000/s | 1,000× over |

A 4:1 fabric fails at about 8,000 robots, and 8:1 at about 11,000. In the lab, a leaf running FRR
fell behind at about 16,500 route changes per second
([robot-move-load.html](../reports/robot-move-load.html),
[warehouse-bottlenecks.html](../reports/warehouse-bottlenecks.html)).

## Where the churn can be cut

![The four factors](figures/fig1_multiplier.png)

Each factor in the formula can be reduced:

| Factor | Research | Status |
|---|---|---|
| Spines each route is copied through | **Multi-plane EVPN**: split the fabric into independent planes | Measured: route changes per leaf fall by exactly the number of planes ([../FINDINGS.md](../FINDINGS.md)) |
| | **EVPN to 2 spines**: leaves run EVPN with only 2 spines, the underlay still uses all | Measured: −50% route changes, −84% UPDATEs |
| Routes and updates per move | **Shared route distinguisher**: the new leaf's route replaces the old one at each spine | Measured: −39% route changes |
| | **One update per move** ([one-update-per-move.html](one-update-per-move.html)): one MAC/IP route that replaces the old one, ordered by arrival time | Design |
| Leaves that hear each move | **Anchor scoping** ([anchor-scoping.html](anchor-scoping.html)): only the fleet controller's leaves track robots | Design |
| | **Tracking zones** ([tracking-zones.html](tracking-zones.html)): a move is told only to its own zone | Design: about 10× fewer changes per leaf |
| Ordering when leaves miss updates | **Clock-stamped MAC mobility** ([CLOCK_STAMPED_MOBILITY.md](CLOCK_STAMPED_MOBILITY.md), [mac-mobility-race.html](mac-mobility-race.html)): order moves by the time each leaf saw the robot | Design |

The overview of all of them is [scaling-evpn-for-warehouse-robots.html](scaling-evpn-for-warehouse-robots.html),
also as slides ([Scaling_EVPN_Warehouse_Robots.pptx](Scaling_EVPN_Warehouse_Robots.pptx)) and a
report ([RESEARCH_DIRECTIONS.docx](RESEARCH_DIRECTIONS.docx)).

## Lab test of the two configuration changes

4 spines, 8 leaves, 2,000 robots, every robot moves one leaf once, BMP counting the routes each
leaf received. Runs: `campaigns/sweep.sh campaigns/lists/research/churn-reduction.list`; saved
results: `results/research/churn_reduction_measured.json`.

| Design | Runs | Route changes per leaf | UPDATEs | Convergence | bgpd CPU |
|---|---|---|---|---|---|
| Today | 2 | 32,000 | 71,586 | 69 s | 96 s |
| EVPN to 2 spines | 2 | 16,000 (−50%) | 11,335 (−84%) | 26 s | 33 s |
| Shared RD | 2 | 19,502 (−39%) | 49,650 (−31%) | 56 s | 78 s |
| Both | 1 | 9,173 (−71%) | 9,824 (−86%) | 20 s | 28 s |

![Lab test](figures/fig6_labtest.png)

The shared RD's time and CPU savings are within run-to-run noise, because each leaf still receives
a copy of every advertisement from each spine.

## Files

- `*.html`: one page per design; open them in a browser.
- `CLOCK_STAMPED_MOBILITY.md`: the clock-stamped MAC mobility design in full.
- `figures/`: figures for the report and slides.
- `build/`: scripts that rebuild them: `collect_results.py` (lab results to JSON),
  `make_figures.py` (Pillow), `make_docx.py` (standard library only) and `make_deck.js` (pptxgenjs).
