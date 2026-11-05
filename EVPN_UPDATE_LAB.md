# EVPN update lab

The independent `/bgp-lab` page drives a fixed injector → FRR → receiver
benchmark. Its headline is captured ingress-to-egress RT-2 response time,
including host networking queues. It tests EVPN transit processing, not
local MAC learning, per-VNI import/selection or forwarding recovery.

The injector uses a persistent BGP socket and absolute monotonic deadlines.
It cycles a stable route set through announcement, sequence replacement and
withdrawal. Packet capture uses both interfaces of the same FRR namespace.
Traffic is decoded after the run; the web server reads status files only.
Route identity and sequence match advertisements. Repeated indistinguishable
withdrawals stay unknown. Missing output may reflect coalescing and is not
classified as a protocol failure. Capture gaps invalidate response timings.

Configuration: route count, route updates/second, duration, recovery window
and a user-chosen latency target. Results include requested/sent/captured
counts, source and ingress rates, scheduling lag, response quantiles,
coverage and capture health. Results live in `/tmp/capstone-injection`.

The integrated dashboard registers `/bgp-lab`. `injection_server.py` can
serve it independently on port 5001 when the mobility dashboard is busy.
Both launch paths refuse a benchmark while another pytest lab is running.
The test backend is `../bgp_evpn_injection/test_bgp_injection.py` and requires
an explicit `CAPSTONE_INJECTION_DIR`; it does not run as an ordinary test.

Validation so far: protocol and analysis unit tests, API validation/isolation,
Flask endpoint checks, desktop and mobile browser checks. No live injection
benchmark has been launched. Actual FRR session/topology behavior still needs
the first explicitly started benchmark. Do not treat unrun code as evidence
of capacity or correctness.

For physical mobility, retain a separate staged experiment: scheduled/issued
move → observed local FDB learning → source RT-2 egress → observer RT-2 ingress
→ remote FDB installation. Netlink receipt differences measure observed
forwarding-state convergence, not an internal bgpd duration. Existing code
already uses pre-created links, persistent namespace sockets and netlink
listeners. A future GARP stimulus needs validation of both MAC and MAC+IP
learning before replacing the currently acknowledged stimulus. Do not remove
break-before-make or interpret absent FDB evidence as a successful move.
