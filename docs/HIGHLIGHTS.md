# Highlights

Key commits by topic. Multi-plane EVPN was built by Sanil Srivastava and Hugo; the other sections are
Ahmed Al-Khazaali's work. Full history: [all commits](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commits/main).

## Route churn and the 25,000 routes/s limit

| Commit | Date | What |
|---|---|---|
| [`683834e`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/683834ee803ae8ec9f40d5a44e0e79d6193030ff) | 2026-11-06 | Count the exact RT-2 route changes each router receives per move, from BMP route mirroring |
| [`25cb89f`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/25cb89f64d8e661d9fc563710f968ebfe7df72cc) | 2026-11-09 | Injected churn: thousands of hosts moving at once, to drive route churn at scale |
| [`40782c4`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/40782c4329b0522d525f07f1c51a0098bde24634) | 2026-11-11 | Where the control plane slows down: CPU per function and how it scales with spines |
| [`27b97bd`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/27b97bdf1424d1fc302c9dd8c910b496e9d29080) | 2026-11-11 | One next hop per spine for every remote host, and split routes during moves |
| [`37d3baa`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/37d3baa9244354b78b74cc436d9101f8988fcf1f) | 2026-11-15 | Scaling projection and warehouse checks: route changes per leaf for real warehouse sizes |
| [`742329d`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/742329d0cc7016eeb30322065ccccbf5849d7611) | 2026-11-15 | The production router limit of 25,000 route changes/s, with published sources |

## BMP telemetry

| Commit | Date | What |
|---|---|---|
| [`b9427bc`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/b9427bcc2eaaee81b78f6daf692acf30c67c4149) | 2026-11-04 | Measure EVPN convergence from BMP Loc-RIB updates |
| [`a69ffbb`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/a69ffbb030eb7a99fa831f5dcb603238af421360) | 2026-11-05 | Decouple BMP receipt from disk writes; measure BMP delivery lag |
| [`045690d`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/045690dd08551865862987fcc245e37849e0af01) | 2026-11-05 | Report harness and collector overhead separately from control-plane time |

## Research: anchors, tracking zones and clock-stamped MAC mobility

| Commit | Date | What |
|---|---|---|
| [`b98e7f4`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/b98e7f4b497512d8b2cb4aca11df6f9a54e858a5) | 2026-11-30 | Anchor scoping, tracking zones, one update per move and clock-stamped MAC mobility (hybrid logical clock ordering of moves); lab test of EVPN to 2 spines and a shared RD |

## FRR defects

| Commit | Date | What |
|---|---|---|
| [`6cf3662`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/6cf3662113bc9a9e69da385a7451b3e966526e04) | 2026-11-09 | Finding 1: test a zebra fix for FRR #14156 |
| [`ae8aed0`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/ae8aed08e6a4239d44d00e5984dccc0bb8b80c4b) | 2026-11-10 | Finding 5: duplicate-address freeze recovery deletes a moved host's IP |
| [`0d26507`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/0d265078ba2a9df524a22ef09077325f9575cf4e) | 2026-11-10 | Finding 6: zebra silently loses kernel events on a netlink overflow |
| [`f735a4b`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/f735a4b1151db27c0382261aa7e3e4d33241a3f3) | 2026-11-11 | Finding 7: bgpd does not re-send EVPN routes after zebra alone restarts |
| [`8968e66`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/8968e66bb645f716b07e0fbc584c046d01155419) | 2026-11-11 | Finding 8: a leaf claims back moved hosts after its VXLAN device returns |

## Test suite

| Commit | Date | What |
|---|---|---|
| [`00c32f1`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/00c32f1c2c414787edd2b32c006683e834702bac) | 2026-11-05 | Prewired robot mobility: real robots moving break-before-make |
| [`70cef59`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/70cef5938216a0ec64bd5e0b25724ee97b1d306e) | 2026-11-10 | Control-plane test plan and campaign scripts |
| [`65e86d6`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/65e86d66eef090dd187db734d6a32a4afd13f82d) | 2026-11-30 | Clean up and reorganize the suite by role and by architecture |

## Multi-plane EVPN

Built by **Sanil Srivastava** and **Hugo**: the planes topology, the isolation checks, the route-count, sustained-move, plane-down and rate-sweep runs, and the planes view in the lab UI.

| Commit | Date | Author | What |
|---|---|---|---|
| [`4a06553`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/4a065531ec423dcc1b2a2fefbee4e8fc3a0c37df) | 2026-11-25 | Hugo | Planes in the topology: each plane with its own spines, leaves and route targets |
| [`ad5ad04`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/ad5ad048eace556249c5c76d0b7798c8a0d9fcca) | 2026-11-25 | Sanil Srivastava | Verify plane isolation and measure route counts per leaf |
| [`0f40ce8`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/0f40ce8a73f35fbf7327cdca2bb966b004e6151b) | 2026-11-25 | Sanil Srivastava | Sustained moves across planes and the plane-down scenario |
| [`2a38c44`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/2a38c44278ebcbec791b7be689eaaf467ea4fa4b) | 2026-11-26 | Sanil Srivastava | Planes in the lab UI |
| [`a2076ec`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/a2076ec79461dedead4b1ef17d49d16dd8445fbb) | 2026-11-26 | Sanil Srivastava | Rate sweep against the 25,000 route changes/s limit |

It builds on these parts of the suite, by Ahmed Al-Khazaali:

- [`37d3baa`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/37d3baa9244354b78b74cc436d9101f8988fcf1f) [`742329d`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/742329d0cc7016eeb30322065ccccbf5849d7611) The route-churn model, 4 × spines per plane × moves per second ÷ planes per leaf, and the 25,000 route changes/s router limit that every plane design is compared with.
- [`683834e`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/683834ee803ae8ec9f40d5a44e0e79d6193030ff) BMP route mirroring and per-router RT-2 counting: how the planes runs measure route changes per leaf exactly.
- [`25cb89f`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/25cb89f64d8e661d9fc563710f968ebfe7df72cc) The injected-churn harness the planes runs use: thousands of hosts moving between leaves.
- [`02eaa97`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/02eaa978d832c3fb12facde1389ffe09b319fd0e) [`37d3baa`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/37d3baa9244354b78b74cc436d9101f8988fcf1f) The sustained-rate (knee) method: overlapping waves of moves offered whether or not the fabric has caught up, reused by the planes sustained-move and rate-sweep runs.
- [`b98e7f4`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/b98e7f4b497512d8b2cb4aca11df6f9a54e858a5) Finding 10, which explains the robots the planes runs left on the wrong leaf above the limit; and the [Robot Move Load](reports/robot-move-load.html) analysis of how many robots each plane design carries.
- [`65e86d6`](https://github.com/Capstone-Warehouse-Robot-Mobility/FrrCapstoneProject/commit/65e86d66eef090dd187db734d6a32a4afd13f82d) Made multi-plane its own architecture in the suite: campaign lists, results and summaries under `planes/`.
