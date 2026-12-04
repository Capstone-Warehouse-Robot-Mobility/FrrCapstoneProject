# Scaling sweep, December 2026: anchor groups vs multi-plane vs plain EVPN

Interactive report: https://claude.ai/artifact/XnzUhwQEbHBSuMUMgituiS (source in `artifact/`).

**Result.** At 50,000 robots moving 6 times a minute, plain EVPN needs about 1,000,000 RT-2 routes per
second on every leaf (40 times a router's 25,000). Anchor groups with route-reflector anchors need 400 per
anchor and none on robot leaves or spines.

## Designs

| | Design | Drawing |
|---|---|---|
| 1 | Anchor groups, anchors as route reflectors, break-before-make | [design-1-route-reflector-anchors.svg](design-1-route-reflector-anchors.svg) |
| 2 | Anchors as route reflectors + BMP flush helper | [design-2-route-reflector-anchors-flush-helper.svg](design-2-route-reflector-anchors-flush-helper.svg) |
| 3 | Anchor groups, anchors via spine filters, break-before-make | [design-3-spine-filtered-anchors.svg](design-3-spine-filtered-anchors.svg) |
| 4 | Multi-plane | [design-4-multi-plane.svg](design-4-multi-plane.svg) |
| – | Plain EVPN (today) | [reference-plain-evpn.svg](reference-plain-evpn.svg) |
| Option | Connected leaves (floor neighbours), floor-walk test | [option-connected-leaves.svg](option-connected-leaves.svg) |

## How it was tested

- 1k, 2k, 4k and 8k robots on FRR (topotest lab), 16k and 50k projected.
- Proposal ratios at every size: 10 robots per access point, 25 access points per leaf, 4 robot leaves
  per spine, 1 anchor group (anchor pair) per 1,000 robots, multi-plane 1 plane per 1,000 robots.
- Every robot moves 6 times a minute; leaf hop (every move changes leaf) and floor walk (neighbouring
  access points); seed 1, 60 s of moves per run. The report shows leaf hop only.
- RT-2 per router from BMP route mirroring, decoded after each run; stale routes by replaying BMP; every
  robot checked on every leaf and anchor after moves stop.

## Data (`data/`)

| File | What |
|---|---|
| `sweep-results.txt` | one line per run (settings, run id, pytest result, memory, wall time) |
| `superseded-results.txt` | runs replaced: anchor runs at 8k on the old injector, setup glitches |
| `rows.json` | per run, from `campaigns/scaling-sweep/extract.py` (all 65 runs, both movement tests) |
| `runs.json` | leaf-hop runs for the report, RT-2 scaled to 6 moves a minute |
| `projection.json` | RT-2 per router, 1k to 50k, from the measured cost per move (code inside) |
| `groups50k.json` | RT-2 per anchor at 50,000 robots for 1 to 50 anchor groups |
| `helper.json`, `helper-cost.json` | flush helper CPU, memory and delay per run |
| `floor.json` | connected-leaf (floor-neighbour) runs, floor-walk test |

Raw run directories (BMP captures, about 13 GB) stay in the lab container under `/tmp/capstone-inject`.

## Caveats

- Plain EVPN and multi-plane each left 2 robots on the wrong leaf in one leaf-hop run (a race).
- 1% of disconnect reports missed left robots stale for good: break-before-make needs a backstop.
- Plain EVPN at 8k ran the 8-core lab VM out of memory; the anchor designs at 8k were not rerun after
  the VM crashed (kernel stall tearing down thousands of interfaces), so they are projected.
- Measured cost per move was exactly 4 RT-2 per move per copy in every design (2 for MAC-only layer-2
  update), which is what the projection uses.
