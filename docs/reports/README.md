# Reports

Stand-alone result pages written during the project. Open them in a browser; each is one HTML file.
The numbers behind them are in [../FINDINGS.md](../FINDINGS.md).

| Page | What it shows |
|---|---|
| [missing-robot-ip.html](missing-robot-ip.html) | Finding 1: after a move, a robot's IP can go missing. The race behind it, zebra's own log, FRR's source, and how often it happens |
| [bgp-bugs-explained.html](bgp-bugs-explained.html) | The BGP-side defects and slowdowns in plain language |
| [bgp-fault-viewer.html](bgp-fault-viewer.html) | Two bgpd defects, one design gap and five slowdowns, each with its trigger, a diagram and the numbers |
| [evpn-mass-churn-run.html](evpn-mass-churn-run.html) | 4,000 hosts moving to the next leaf at once, four times: convergence, CPU and UPDATEs per wave |
| [robot-move-load.html](robot-move-load.html) | Multi-plane: route changes per leaf against the 25,000/s hardware limit, and the rate sweep that confirms the formula |
| [warehouse-bottlenecks.html](warehouse-bottlenecks.html) | Route changes per leaf for small and large warehouses at 4:1 and 8:1 leaf-to-spine ratios |
