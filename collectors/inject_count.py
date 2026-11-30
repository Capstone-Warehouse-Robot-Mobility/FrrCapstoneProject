#!/usr/bin/env python3
"""Count mirrored RT-2 churn per injected-churn wave straight from raw BMP captures.

For runs too large to decode into the journal (CAPSTONE_SKIP_BMP_DECODE=1).
Streams each router's capture, so memory stays flat. Wave boundaries come from
the journal's `inject` markers; both sides use the host's monotonic clock.

Usage: inject_count.py RUN_DIR   (writes RUN_DIR/inject_count.json)
"""
import bisect
import collections
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capstone_paths  # noqa: E402,F401
from bmp_stream import decode_mirror, iter_captured_frames  # noqa: E402
from injected_churn import MAC_PREFIX  # noqa: E402


def main(run, out_path=None):
    run = Path(run)
    starts = []
    with (run / 'observations.jsonl').open() as journal:
        for line in journal:
            if '"inject"' in line:
                r = json.loads(line)
                if r.get('phase') == 'wave_start':
                    starts.append((r['monotonic'], r['wave']))
    starts.sort()
    edges = [t for t, _ in starts]
    counts = collections.defaultdict(collections.Counter)
    messages = collections.defaultdict(set)
    for raw in sorted(run.glob('*.bmp')):
        router = raw.stem
        with raw.open('rb') as stream, raw.with_suffix('.bmp.frames').open() as frames:
            for index, (kind, _, body, received, epoch) in enumerate(iter_captured_frames(stream, frames)):
                if kind != 6 or received is None:
                    continue
                at = bisect.bisect_right(edges, received) - 1
                if at < 0:
                    continue
                try:
                    events = decode_mirror(body)
                except (ValueError, struct.error, IndexError):
                    counts[starts[at][1]]['undecodable'] += 1
                    continue
                for event in events:
                    if (event.get('mac') or '').startswith(MAC_PREFIX):
                        wave = starts[at][1]
                        counts[wave][(event['operation'], 'macip' if event.get('ip') else 'mac')] += 1
                        counts[wave][('router', router, event['operation'])] += 1
                        messages[wave].add((router, epoch, index))
    out = []
    for _, wave in starts:
        c = counts[wave]
        out.append(dict(wave=wave,
                        adverts=sum(v for k, v in c.items() if isinstance(k, tuple) and len(k) == 2 and k[0] == 'advertise'),
                        withdrawals=sum(v for k, v in c.items() if isinstance(k, tuple) and len(k) == 2 and k[0] == 'withdraw'),
                        by_type={'%s_%s' % k: v for k, v in c.items() if isinstance(k, tuple) and len(k) == 2},
                        by_router={'%s_%s' % k[1:]: v for k, v in c.items() if isinstance(k, tuple) and len(k) == 3},
                        update_messages=len(messages[wave]), undecodable=c.get('undecodable', 0)))
    Path(out_path or run / 'inject_count.json').write_text(json.dumps(out, indent=1))
    return out


def report(out):
    for w in out:
        print(w['wave'], 'adverts', w['adverts'], 'withdrawals', w['withdrawals'], 'messages', w['update_messages'],
              'undecodable', w['undecodable'], w['by_type'])


if __name__ == '__main__':
    report(main(sys.argv[1]))
