"""Break down mirrored BMP UPDATEs of one move wave by hop: who received from whom,
routes per message, message size, attribute groups and timing. usage: packing_probe.py <run dir> [wave]"""
import bisect, collections, json, statistics, struct, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import capstone_paths  # noqa: E402,F401
from bmp_stream import iter_captured_frames
from bgp_decode import decode_update
from injected_churn import MAC_PREFIX

run = Path(sys.argv[1]); want = int(sys.argv[2]) if len(sys.argv) > 2 else 0
starts = sorted((r['monotonic'], r['wave']) for r in map(json.loads, (l for l in (run / 'observations.jsonl').open() if '"inject"' in l)) if r.get('phase') == 'wave_start')
edges = [t for t, _ in starts]
meta = json.load(open(run / 'run.json'))['experiment']


def as_path(msg):
    withdrawn = int.from_bytes(msg[19:21], 'big'); off = 21 + withdrawn
    alen = int.from_bytes(msg[off:off + 2], 'big'); a = msg[off + 2:off + 2 + alen]
    while a:
        flags, code = a[:2]; h = 4 if flags & 16 else 3; ln = int.from_bytes(a[2:h], 'big'); v = a[h:h + ln]; a = a[h + ln:]
        if code == 2:
            out = []
            while v:
                n = v[1]; out += [int.from_bytes(v[2 + 4 * i:6 + 4 * i], 'big') for i in range(n)]; v = v[2 + 4 * n:]
            return tuple(out)
    return ()


asn_of = {}
hops = collections.defaultdict(lambda: dict(msgs=0, routes=0, sizes=[], per=[], times=[], attrs=set(), sessions=set()))
for raw in sorted(run.glob('*.bmp')):
    rx = raw.stem
    with raw.open('rb') as s, raw.with_suffix('.bmp.frames').open() as f:
        for kind, _, body, received, epoch in iter_captured_frames(s, f):
            if kind != 6 or received is None:
                continue
            at = bisect.bisect_right(edges, received) - 1
            if at < 0 or starts[at][1] != want:
                continue
            peer_as = struct.unpack('!I', body[26:30])[0]
            off = 42
            while off + 4 <= len(body):
                tlv, ln = struct.unpack_from('!HH', body, off); v = body[off + 4:off + 4 + ln]; off += 4 + ln
                if tlv != 0 or len(v) < 19 or v[18] != 2:
                    continue
                routes = [r for r in decode_update(v) if (r.get('mac') or '').startswith(MAC_PREFIX)]
                if not routes:
                    continue
                op = routes[0]['operation']
                txrole = 'spine' if rx.startswith('leaf') else 'leaf'
                key = (('spine' if rx.startswith('spine') else 'leaf') + '<-' + txrole, op)
                h = hops[key]
                h['msgs'] += 1; h['routes'] += len(routes); h['sizes'].append(len(v)); h['per'].append(len(routes)); h['times'].append(received)
                h['sessions'].add((rx, body[30:34]))  # peer BGP ID: spines share one AS
                h['attrs'].add((rx, peer_as, as_path(v), routes[0].get('next_hop'), routes[0].get('mobility_sequence')))

moves = next(w['moves'] for w in json.load(open(run / 'injected_churn.json'))['waves'] if w['wave'] == want)
print('run', run.name, 'spines', meta['spines'], 'wave', want, 'moves', moves)
tot_m = tot_r = 0
for key in sorted(hops):
    h = hops[key]; tot_m += h['msgs']; tot_r += h['routes']
    t = sorted(h['times']); span = t[-1] - t[0]
    full = sum(1 for x in h['sizes'] if x > 60000)
    print('  %-14s %-9s sessions=%2d msgs=%6d routes=%7d routes/msg=%6.1f median=%4d full(>60KB)=%5.1f%% msgs/session=%7.1f attr-groups/session=%5.1f span=%5.1fs'
          % (key[0], key[1], len(h['sessions']), h['msgs'], h['routes'], h['routes'] / h['msgs'], statistics.median(h['per']),
             100 * full / h['msgs'], h['msgs'] / len(h['sessions']), len(h['attrs']) / len(h['sessions']), span))
print('  TOTAL msgs=%d routes=%d routes/msg=%.1f msgs/move=%.2f routes/move=%.1f' % (tot_m, tot_r, tot_r / tot_m, tot_m / moves, tot_r / moves))
# Save next to the other derived results. Run directories belong to root, so write to the UI cache.
alltimes = sorted(t for h in hops.values() for t in h['times'])
allsizes = [x for h in hops.values() for x in h['sizes']]
cache = Path('/tmp/capstone-ui-cache') / run.name; cache.mkdir(parents=True, exist_ok=True)
mrai = json.load(open(run / 'mrai.json'))['seconds'] if (run / 'mrai.json').exists() else None
json.dump(dict(mrai=mrai, spines=meta['spines'], hosts=json.load(open(run / 'injected_churn.json'))['hosts'], wave=want, moves=moves,
               routes=tot_r, messages=tot_m, routes_per_message=round(tot_r / tot_m, 1),
               full_share=round(sum(1 for x in allsizes if x > 60000) / len(allsizes), 3),
               sessions=len({s for h in hops.values() for s in h['sessions']}),
               attr_groups_per_session=round(max(len(h['attrs']) / len(h['sessions']) for h in hops.values()), 1),
               span_s=round(alltimes[-1] - alltimes[0], 1)),
          open(cache / 'packing.json', 'w'))

# Per session pace: messages per second while the wave was in flight, and the gap between messages.
if '--pace' in sys.argv:
    per = collections.defaultdict(list)
    for raw in sorted(run.glob('*.bmp')):
        rx = raw.stem
        with raw.open('rb') as s, raw.with_suffix('.bmp.frames').open() as f:
            for kind, _, body, received, epoch in iter_captured_frames(s, f):
                if kind != 6 or received is None:
                    continue
                at = bisect.bisect_right(edges, received) - 1
                if at < 0 or starts[at][1] != want or body[42 + 4 + 18:42 + 4 + 19] != b'\x02':
                    continue
                v = body[46:]
                if [r for r in decode_update(v) if (r.get('mac') or '').startswith(MAC_PREFIX)]:
                    src_ts = struct.unpack('!II', body[34:42]); per[(rx, body[30:34])].append(src_ts[0] + src_ts[1] / 1e6)
    gaps, rates = [], []
    for k, t in per.items():
        t.sort(); gaps += [b - a for a, b in zip(t, t[1:])]
        if t[-1] > t[0]: rates.append(len(t) / (t[-1] - t[0]))
    gaps.sort()
    print('  sessions=%d msgs/s per session median=%.1f  gap p10=%.3f median=%.3f p90=%.3f s  share of gaps<10ms=%.0f%%'
          % (len(per), statistics.median(rates), gaps[len(gaps) // 10], statistics.median(gaps), gaps[9 * len(gaps) // 10], 100 * sum(g < 0.01 for g in gaps) / len(gaps)))
    w = next(w for w in json.load(open(run / 'injected_churn.json'))['waves'] if w['wave'] == want)
    print('  wave: converge_s=%s bgpd_cpu_s=%s zebra_cpu_s=%s' % (w.get('converge_seconds'), w.get('bgpd_cpu_seconds'), w.get('zebra_cpu_seconds')))
