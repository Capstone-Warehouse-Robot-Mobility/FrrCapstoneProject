#!/usr/bin/env python3
"""Light process sampler for the sweep: every 2 s, read /proc for the topotest (pytest) processes and the
BMP flush helper's leaf agents, and when one exits write its total CPU seconds and peak RSS.
Costs one /proc scan every 2 s; decodes nothing.

Usage: procmon.py OUT_JSONL   (run inside the frr-dev container, as root, in the background)
"""
import json
import os
import sys
import time

TICK = os.sysconf('SC_CLK_TCK')


def scan():
    found = {}
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            cmd = open(f'/proc/{pid}/cmdline', 'rb').read().replace(b'\0', b' ').decode(errors='replace')
        except OSError:
            continue
        if 'leaf_agent.py' in cmd:
            kind = 'leaf_agent'
        elif cmd.startswith('python3 -m pytest -s'):
            kind = 'pytest'
        else:
            continue
        try:
            stat = open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()
            status = open(f'/proc/{pid}/status').read()
        except OSError:
            continue
        hwm = next((int(l.split()[1]) for l in status.splitlines() if l.startswith('VmHWM:')), 0)
        found[pid] = dict(kind=kind, cpu_s=(int(stat[11]) + int(stat[12])) / TICK, rss_peak_kb=hwm)
    return found


def main(out):
    live = {}
    with open(out, 'a') as f:
        while True:
            now = time.time()
            cur = scan()
            for pid, v in cur.items():
                rec = live.setdefault(pid, dict(pid=int(pid), kind=v['kind'], start=now))
                rec.update(cpu_s=v['cpu_s'], rss_peak_kb=max(rec.get('rss_peak_kb', 0), v['rss_peak_kb']), last=now)
            for pid in [p for p in live if p not in cur]:
                f.write(json.dumps(live.pop(pid)) + '\n')
                f.flush()
            time.sleep(2)


if __name__ == '__main__':
    main(sys.argv[1])
