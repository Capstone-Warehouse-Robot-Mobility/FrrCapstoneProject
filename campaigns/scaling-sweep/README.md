# Scaling sweep tooling (December 2026)

Runs the anchor-groups scaling sweep in the `frr-dev` container. Results and report:
[docs/research/scaling-sweep-2026-12](../../docs/research/scaling-sweep-2026-12/).

The scripts expect to be copied to `/tmp/scale` in the container.

| File | What |
|---|---|
| `sweep.list`, `big16key.list` | runs (sustained.sh format): 1k-8k, and the key 16k settings |
| `runner.sh` | `campaigns/sustained.sh` with each run's BMP decoded right after it ends, never during a test; resumable |
| `campaign.sh`, `resume.sh` | run the lists, then decode and extract |
| `bmp_replay.py` | replay each router's BMP mirror: overlaps, ambiguous (tied sequence) windows, stale at end |
| `extract.py` | one JSON row per run from the result files and run directories |
| `post.sh` | decode any run not yet decoded (inject_count + bmp_replay) |
| `procmon.py` | `/proc` sampler for the test process and the flush helper's leaf agents |
| `helper_cost.py` | flush helper CPU, memory and delay per run |
| `build_data.py` | report data: runs, projection to 50,000 robots, anchor groups at 50,000, helper cost |
| `diskguard.sh` | frees disk between runs (old non-sweep runs, then gzip of decoded BMP) if under 15 GB |

Run, inside the container:

    cd ~/frr/tests/topotests/bgp_evpn_capstone/campaigns
    OUT=/tmp/scale sh -c ". /tmp/scale/runner.sh" sh /tmp/scale/sweep.list

Needs the host's neighbor table raised (`net.ipv4.neigh.default.gc_thresh3` above 2 x robots x leaves).
Large anchor-group topologies (8k robots and up) create thousands of interfaces; on an 8-core VM a teardown
stalled the kernel, so keep to 4k-8k there.
