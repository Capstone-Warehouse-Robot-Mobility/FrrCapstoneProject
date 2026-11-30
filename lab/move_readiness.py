"""Check access-port readiness before sending a measured learning stimulus."""
import json
import time


def wait_for_access_port(node, host, bridge, timeout=2):
    port = 'eth-' + host
    until = time.monotonic() + timeout
    while True:
        links = json.loads(node.cmd_raises('ip -j -d link show dev ' + port))
        if links:
            link = links[0]
            slave = link.get('linkinfo', {}).get('info_slave_data', {})
            state = slave.get('state')
            if (link.get('master') == bridge and 'UP' in link.get('flags', [])
                    and 'LOWER_UP' in link.get('flags', []) and state in ('forwarding', 3)):
                return
        if time.monotonic() >= until:
            raise RuntimeError('Access port did not become ready: ' + port)
        time.sleep(.05)
