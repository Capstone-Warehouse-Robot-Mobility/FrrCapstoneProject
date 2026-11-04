"""Low-frequency /proc readings and existing DAD warnings in one namespace."""
import argparse
import json
import os
from pathlib import Path
import re
import time

DAD = re.compile(r'VNI (\d+): MAC ([0-9a-fA-F:]{17})(?: IP ([0-9a-fA-F:.]+))? .*detected as duplicate')


def process_sample(pid):
    # comm is parenthesized and can contain spaces; fields after it begin at #3.
    fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK'), int(fields[21]) * os.sysconf('SC_PAGE_SIZE')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', type=Path, required=True)
    parser.add_argument('--interval', type=float, default=2)
    args = parser.parse_args()
    previous = {}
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
                except (OSError, ValueError, IndexError) as error:
                    emit('health', source='resources', status='unavailable', detail=f'{daemon}: {error}')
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
