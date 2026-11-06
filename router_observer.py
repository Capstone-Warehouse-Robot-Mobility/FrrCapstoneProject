"""Low-frequency /proc readings, queue depths and DAD warnings in one namespace.

Everything except the dataplane query reads /proc, so it adds no work to FRR.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time

DAD = re.compile(r'VNI (\d+): MAC ([0-9a-fA-F:]{17})(?: IP ([0-9a-fA-F:.]+))? .*detected as duplicate')


def process_sample(pid):
    # comm is parenthesized and can contain spaces; fields after it begin at #3.
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK'), int(fields[21]) * os.sysconf('SC_PAGE_SIZE')


def thread_ticks(pid):
    """Return CPU seconds per thread name. One saturated thread can stall a daemon
    while whole-process CPU still looks modest."""
    ticks = {}
    per_second = os.sysconf('SC_CLK_TCK')
    for task in Path(f'/proc/{pid}/task').iterdir():
        try:
            raw = (task / 'stat').read_text()
        except OSError:
            continue  # The thread exited between listing and reading.
        name = raw[raw.index('(')+1:raw.rindex(')')]
        fields = raw[raw.rindex(')')+1:].split()
        ticks[name] = ticks.get(name, 0) + (int(fields[11]) + int(fields[12])) / per_second
    return ticks


def thread_waits(pid):
    """Return seconds each thread name spent runnable but waiting for a CPU.

    schedstat's second field is run-queue wait in nanoseconds. A daemon can show
    low CPU use while starved: then it is waiting, not idle.
    """
    waits = {}
    for task in Path(f'/proc/{pid}/task').iterdir():
        try:
            name = (task / 'comm').read_text().strip()
            wait = int((task / 'schedstat').read_text().split()[1]) / 1e9
        except (OSError, IndexError, ValueError):
            continue  # The thread exited, or the kernel lacks schedstat.
        waits[name] = waits.get(name, 0) + wait
    return waits


def thread_percentages(old, new, seconds):
    if not seconds or seconds <= 0:
        return {}
    return {name: round(100 * max(0, value - old.get(name, value)) / seconds, 2)
            for name, value in new.items()}


def bgp_socket_queues(*tables):
    """Sum send and receive bytes queued on established BGP sockets (port 179)."""
    send = receive = 0
    for table in tables:
        for line in table.splitlines()[1:]:
            fields = line.split()
            if len(fields) < 5 or fields[3] != '01':
                continue
            if fields[1].endswith(':00B3') or fields[2].endswith(':00B3'):
                tx_queue, rx_queue = fields[4].split(':')
                send += int(tx_queue, 16)
                receive += int(rx_queue, 16)
    return send, receive


def read_bgp_socket_queues():
    return bgp_socket_queues(*(Path(f'/proc/net/{name}').read_text() for name in ('tcp', 'tcp6')))


def parse_dplane(output):
    """Read the Route update queue and error counters from `show zebra dplane`."""
    wanted = {'Route update errors': 'dplane_errors', 'Route update queue depth': 'dplane_depth',
              'Route update queue max': 'dplane_max'}
    values = {}
    for line in output.splitlines():
        label, _, value = line.partition(':')
        if label.strip() in wanted and value.strip().isdigit():
            values[wanted[label.strip()]] = int(value)
    return values


def query_dplane():
    """Ask Zebra directly. This runs through the measured daemon, so keep it infrequent."""
    started = time.monotonic()
    output = subprocess.run(['vtysh', '-d', 'zebra', '-c', 'show zebra dplane'], capture_output=True,
                            text=True, timeout=2, check=True).stdout
    return dict(parse_dplane(output), dplane_query_ms=round((time.monotonic() - started) * 1000, 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', type=Path, required=True)
    parser.add_argument('--interval', type=float, default=1)
    parser.add_argument('--dplane-interval', type=float, default=5)
    args = parser.parse_args()
    previous = {}
    previous_threads = {}
    next_dplane = 0
    stream, identity = None, None
    def emit(kind, **fields):
        print(json.dumps(dict(kind=kind, monotonic=time.monotonic(), **fields)), flush=True)
    try:
        while True:
            now = time.monotonic()
            for daemon in ('bgpd', 'zebra'):
                try:
                    pid = int(Path(f'/var/run/frr/{daemon}.pid').read_text())
                    cpu, rss = process_sample(pid)
                    last = previous.get(daemon)
                    percent = 100 * (cpu-last[1]) / (now-last[2]) if last and last[0] == pid else None
                    previous[daemon] = pid, cpu, now
                    emit('resource', process=daemon, pid=pid, cpu_percent=percent, rss_bytes=rss)
                    ticks, waits = thread_ticks(pid), thread_waits(pid)
                    before = previous_threads.get(daemon)
                    if before and before[0] == pid:
                        emit('thread_cpu', process=daemon, pid=pid,
                             threads=thread_percentages(before[1], ticks, now - before[2]),
                             waits=thread_percentages(before[3], waits, now - before[2]))
                    previous_threads[daemon] = pid, ticks, now, waits
                except (OSError, ValueError, IndexError) as error:
                    emit('health', source='resources', status='unavailable', detail=f'{daemon}: {error}')
            try:
                send, receive = read_bgp_socket_queues()
                sample = dict(bgp_send_bytes=send, bgp_receive_bytes=receive)
                if now >= next_dplane:
                    next_dplane = now + args.dplane_interval
                    try:
                        sample.update(query_dplane())
                    except (OSError, subprocess.SubprocessError) as error:
                        sample['dplane_error'] = str(error)[:200]
                emit('queues', **sample)
            except (OSError, ValueError) as error:
                emit('health', source='queues', status='unavailable', detail=str(error)[:200])
            try:
                stat = args.log.stat()
                current = (stat.st_dev, stat.st_ino)
                if identity != current or stream and stat.st_size < stream.tell():
                    if stream:
                        stream.close()
                        emit('health', source='dad_log', status='gap', detail='DAD warning log rotated or truncated')
                    stream = args.log.open()
                    identity = current
                # Bound work even if an unrelated log storm occurs.
                for _ in range(10000):
                    line = stream.readline()
                    if not line:
                        break
                    match = DAD.search(line)
                    if match:
                        emit('dad_event', source='warning', vni=int(match[1]), mac=match[2].lower(),
                             ip=match[3], message=line.strip(), timestamp_basis='log_read_receipt')
            except OSError as error:
                emit('health', source='dad_log', status='unavailable', detail=str(error))
            time.sleep(args.interval)
    finally:
        if stream:
            stream.close()


if __name__ == '__main__':
    main()
