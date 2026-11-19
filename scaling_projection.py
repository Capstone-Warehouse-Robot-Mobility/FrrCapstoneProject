"""Fabric scaling projection for the UI (/bgp-faults/projection).

Two experiments feed it:

* Proportional sweep (campaign/ratio.sh): 1 to 4 spines with 4 leaves per spine and 250 robots
  per leaf. Every robot is learned, then every robot moves one leaf once. Each daemon's CPU
  seconds, UPDATE counts and memory are fitted against the spine count and projected to 16
  spines / 64 leaves.
* Sustained-rate sweep (campaign/knee.sh): a small fabric, robots moving continuously at a set
  rate. Where a leaf's bgpd becomes busy all the time is a measured per-router ceiling, not one
  derived from CPU-seconds.

RT2 counts are a model (two type-2 routes per robot, one copy per spine at every leaf), as in
campaign/ratio_analysis.py. Lab wall-clock times are not used for the ceilings: up to 21 routers
share the VM's 4 cores.
"""
import importlib.util
import json
import math
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAMPAIGN = HERE / 'campaign'
INJECT_ROOT = Path(os.environ.get('EVPN_INJECT_OUTPUT', '/tmp/capstone-inject'))
RATIO_LIST = Path(os.environ.get('EVPN_RATIO_LIST', '/tmp/overnight/ratio-results.txt'))
KNEE_LIST = Path(os.environ.get('EVPN_KNEE_LIST', '/tmp/overnight/knee-results.txt'))
ROBOTS_PER_LEAF = 250
LEAVES_PER_SPINE = 4
PROJECT_SPINES = [1, 2, 3, 4, 6, 8, 12, 16]
# How often each robot moves, for the demand lines and the "where it runs out" table.
MOVE_EVERY_S = [10, 60, 300]

# Published figures and lab microbenchmarks; nothing here is fitted.
CAPACITY = [
    dict(id='frr_ipv4', what='FRR bgpd, plain IPv4 routes learned', value=168000, unit='routes/s', kind='published',
         note='Not EVPN: no zebra or kernel work per route.', source='Ze BGP benchmark (2026)',
         url='https://ze-software.net/performance/bgp/'),
    dict(id='bird_ipv4', what='BIRD, plain IPv4 routes learned', value=1500000, unit='routes/s', kind='published',
         note='Same benchmark, for scale.', source='Ze BGP benchmark (2026)', url='https://ze-software.net/performance/bgp/'),
    dict(id='acx_mac', what='Juniper ACX7100 hardware MAC learning', value=14000, unit='MACs/s', kind='published',
         note='700,000 MACs in 50 s, Junos-EVO 22.2R1.', source='Juniper community blog (2022)',
         url='https://community.juniper.net/blogs/suneesh-babu/2022/11/29/acx7000-l2-mac-scale-and-learning-rate'),
    dict(id='spectrum_mac', what='Typical leaf switch MAC table (default profile)', value=40000, unit='MACs held', kind='published',
         note='Spectrum-1 and Broadcom Tomahawk default profiles: 40,000. Trident II/3: 32,000. Layer-2-heavy profiles 72,000-160,000.', source='NVIDIA Cumulus Linux docs',
         url='https://docs.nvidia.com/networking-ethernet-software/cumulus-linux-518/Layer-3/Routing/Forwarding-Table-Size-and-Profiles/'),
    dict(id='cumulus_dad', what='Cumulus duplicate-address detection default', value=5, unit='moves in 180 s', kind='published',
         note='A robot moving more often than this is flagged as a duplicate.', source='NVIDIA Cumulus Linux docs',
         url='https://docs.nvidia.com/networking-ethernet-software/cumulus-linux-40/Network-Virtualization/Ethernet-Virtual-Private-Network-EVPN/EVPN-Enhancements/'),
    # Production routers, published measurements. BGP processing (route processor) and hardware programming are
    # separate limits: every spine's copy of a route is processed, but only the best one is programmed.
    dict(id='rib_rate', what='Production router BGP processing (route processor)', value=62639, high=133000, unit='route changes/s', kind='published',
         note='Cisco NCS5500: 62,639/s for a real Internet table, 133,000/s sorted. Juniper MX about 100,000/s.',
         source='xrdocs NCS5500 FIB programming speed (2018)', url='https://xrdocs.io/ncs5500/tutorials/ncs5500-fib-programming-speed'),
    dict(id='rib_top', what='Top-end multi-threaded BGP (estimate)', value=1000000, unit='route changes/s', kind='estimate',
         note='Our extrapolation: Juniper MX about 100,000/s, and up to 9x faster with RIB sharding over 12 threads. Not a published rate.',
         source='Juniper RIB sharding blog', url='https://community.juniper.net/blogs/ravindran-thangarajah/2022/10/24/bgp-rib-sharding'),
    dict(id='cisco_install', what='Production router hardware programming', value=25000, high=38000, unit='entries/s', kind='published',
         note='Patrice: about 25,000/s on a Cisco router. NCS5500 27,839-29,000/s, Jericho2 25-30k/s, Juniper PTX about 38,000/s.',
         source='Patrice; xrdocs NCS5500; Juniper PTX blog', url='https://xrdocs.io/ncs5500/tutorials/full-internet-in-j2'),
    dict(id='nexus_mac', what='Cisco Nexus 9300-EX/FX MAC table', value=90000, unit='MACs held', kind='published',
         note='64,000 on older Nexus 9300; about 471,000 IPv4 host entries on the FX family.',
         source='Cisco Nexus 9000 verified scalability guide 9.3(3)',
         url='https://www.cisco.com/c/en/us/td/docs/switches/datacenter/nexus9000/sw/93x/scalability/guide-933/b-Cisco_Nexus-9000-Series-NX-OS-Verified-Scalability-Guide-933.html'),
    dict(id='arista_mac', what='Arista 7280R (Jericho) MAC table', value=768000, unit='MACs held', kind='published',
         note='768,000 MACs and host routes, 1-2M IPv4 prefixes: a router-class data-center switch.',
         source='Arista 7280R datasheet', url='https://www.arista.com/assets/data/pdf/Datasheets/7280R-DataSheet.pdf'),
    dict(id='inet_table', what='Full IPv4 Internet routing table', value=1014091, unit='routes', kind='published',
         note='Passed 1 million in 2025 (1,002,006 in June 2025 per potaroo.net). Routers built for it carry multiple GB of RAM.',
         source='PacNOG 36 routing report, Nov 2025', url='https://bgp4all.com/pfs/_media/conferences/pacnog36-routingreport.pdf'),
    dict(id='old_guidance', what='Older router sizing guidance', value=135000, unit='routes in about 128 MB of RAM', kind='published',
         note='About 1 KB per route.', source='inetdaemon.com (older guidance)', url=None),
    dict(id='kernel_fdb', what='Linux kernel FDB, bridge -batch into a VXLAN device', value=16300, high=24500, unit='MACs/s',
         kind='lab', note='Kernel alone, no zebra. campaign/fdbceil.sh.', source='This lab', url=None),
]


def _ratio_analysis():
    spec = importlib.util.spec_from_file_location('ratio_analysis', CAMPAIGN / 'ratio_analysis.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_cache = {}


def _cached(key, stamp, compute):
    """Parsing a run's CSVs takes seconds on a busy VM: keep each answer until its inputs change."""
    hit = _cache.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    value = compute()
    _cache[key] = (stamp, value)
    return value


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def measured_runs():
    """One row per proportional-sweep run: the saved copy (campaign/ratio_measured.jsonl) unless the
    live results list is newer, then the run directories."""
    saved = CAMPAIGN / 'ratio_measured.jsonl'
    return _cached('ratio', (_mtime(RATIO_LIST), _mtime(saved)), _measured_runs)


def _measured_runs():
    rows = []
    saved = CAMPAIGN / 'ratio_measured.jsonl'
    live = RATIO_LIST.exists() and INJECT_ROOT.exists() and (_mtime(RATIO_LIST) or 0) > (_mtime(saved) or 0)
    if live:
        ra = _ratio_analysis()
        for line in RATIO_LIST.read_text().splitlines():
            if not line.startswith('### '):
                continue
            parts = line.split()
            kv = dict(p.split('=', 1) for p in parts if '=' in p)
            try:
                row = ra.analyse(INJECT_ROOT / parts[5], int(kv['spines']), int(kv['leaves']), int(kv['hosts']))
            except (OSError, KeyError, ValueError, ZeroDivisionError):
                continue
            row['label'] = parts[1]
            rows.append(row)
    if not rows:
        if saved.exists():
            rows = [json.loads(l) for l in saved.read_text().splitlines() if l.strip()]
    return [r for r in rows if 'error' not in r and r.get('move_leaf_bgpd_cpu_s')]


def power_fit(xs, ys):
    """y = a * x**b by least squares on logs; returns (a, b, r2)."""
    pts = [(math.log(x), math.log(y)) for x, y in zip(xs, ys) if x and y and x > 0 and y > 0]
    n = len(pts)
    if n < 2 or len({p[0] for p in pts}) < 2:
        return None
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    b = sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx
    a = math.exp(my - b * mx)
    tot = sum((p[1] - my) ** 2 for p in pts)
    res = sum((p[1] - (math.log(a) + b * p[0])) ** 2 for p in pts)
    return dict(a=a, b=round(b, 2), r2=round(1 - res / tot, 3) if tot else 1.0, n=n)


def line_fit(xs, ys):
    """y = base + k * x by least squares."""
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if not sxx:
        return None
    k = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    tot = sum((y - my) ** 2 for y in ys)
    res = sum((y - (my + k * (x - mx))) ** 2 for x, y in zip(xs, ys))
    return dict(base=my - k * mx, k=k, r2=round(1 - res / tot, 3) if tot else 1.0, n=n)


def _at(fit, s):
    return fit['a'] * s ** fit['b'] if fit else None


def knee_runs():
    """Sustained-rate runs: offered vs achieved move rate, how busy each leaf's daemons were, backlog at the end."""
    if not KNEE_LIST.exists():
        return []
    return _cached('knee', _mtime(KNEE_LIST), _knee_runs)


def _knee_runs():
    out = []
    for line in KNEE_LIST.read_text().splitlines():
        if not line.startswith('### '):
            continue
        parts = line.split()
        kv = dict(p.split('=', 1) for p in parts if '=' in p)
        ids = [t for t in parts[2:] if re.fullmatch(r'[0-9a-f]{12}', t)]
        if not ids:
            continue
        run = INJECT_ROOT / ids[0]
        try:
            churn = json.loads((run / 'injected_churn.json').read_text())
        except (OSError, ValueError):
            continue
        waves = [w for w in churn['waves'] if w['wave'] >= 0]
        if len(waves) < 3:
            continue
        churn_waves, final = waves[:-1], waves[-1]
        # Wave start times from the observer log give the real duration of each wave.
        starts = {}
        try:
            for l in ([] if churn.get('churn') else (run / 'observations.jsonl').open()):
                if '"wave_start"' in l:
                    o = json.loads(l)
                    starts[o['wave']] = o['monotonic']
        except OSError:
            pass
        moves = sum(w['moves'] for w in churn_waves)
        leaves = churn['leaves']
        spines = int(kv['spines'])
        totals = churn.get('churn')  # light mode: one snapshot before and after the whole churn
        if totals:
            wall, cpu = totals['seconds'], totals['cpu']
            upd = totals.get('updates_by_router') or {}
        else:
            last = churn_waves[-1]['wave']
            if 0 in starts and last + 1 in starts:
                wall = starts[last + 1] - starts[0]
            else:
                wall = sum(max(float(kv.get('period', 1)), w['apply_seconds']) for w in churn_waves)
            cpu = {n: {d: sum((w['cpu'][n][d] or 0) for w in churn_waves) for d in ('bgpd', 'zebra')} for n in churn_waves[0]['cpu']}
            upd = {n: sum(w['updates_by_router'].get(n, 0) for w in churn_waves) for n in churn_waves[0]['cpu']}
        busy = lambda d, names: [(cpu[n][d] or 0) / wall for n in names]
        leaf_bgpd = busy('bgpd', leaves)
        leaf_zebra = busy('zebra', leaves)
        spine_names = [n for n in cpu if n.startswith('spine')]
        spine_bgpd = busy('bgpd', spine_names)
        achieved = moves / wall if wall else None
        stuck = None  # entries the consistency check found wrong at the end (stuck-wave<N>.txt)
        for f in sorted(run.glob('stuck-wave*.txt')):
            try:
                stuck = int(f.read_text().split(None, 1)[0])
            except (OSError, ValueError, IndexError):
                pass
        out.append(dict(
            label=parts[1], run=run.name, spines=spines, stuck_entries=stuck, leaves=len(leaves), hosts=churn['hosts'],
            offered_moves_s=float(kv['rate']), achieved_moves_s=round(achieved, 1) if achieved else None,
            churn_s=round(wall, 1), moves=moves,
            rt2_per_leaf_s=round(4 * spines * achieved) if achieved else None,  # model: overstates when a robot moves again before bgpd sends
            updates_per_leaf_s=round(sum(upd.get(n, 0) for n in leaves) / len(leaves) / wall, 1) if upd and wall else None,
            leaf_bgpd_ms_per_move=round(1000 * sum((cpu[n]['bgpd'] or 0) for n in leaves) / len(leaves) / moves, 3) if moves else None,
            seed=kv.get('seed'),
            leaf_bgpd_busy=round(max(leaf_bgpd), 3), leaf_bgpd_busy_mean=round(sum(leaf_bgpd) / len(leaf_bgpd), 3),
            leaf_zebra_busy=round(max(leaf_zebra), 3),
            spine_bgpd_busy=round(max(spine_bgpd), 3) if spine_bgpd else None,
            catch_up_s=final.get('converge_seconds'),
            caught_up=final.get('converge_seconds') is not None,
            session_drops=sum(w.get('session_drops', 0) for w in waves) + ((totals or {}).get('session_drops') or 0),
            leaf_bgpd_rss_kb=max((final['rss_kb'].get(n) or {}).get('bgpd') or 0 for n in leaves),
        ))
    out.sort(key=lambda r: (r['spines'], r['offered_moves_s']))
    return out


HOLD_LIST = Path(os.environ.get('EVPN_HOLD_LIST', '/tmp/overnight/hold-results.txt'))


def hold_runs():
    """Route-table size runs (campaign/hold.sh): route copies a leaf holds and its bgpd memory once every robot is learned."""
    saved = CAMPAIGN / 'hold_measured.json'
    return _cached('hold', (_mtime(HOLD_LIST), _mtime(saved)), lambda: _hold_runs(saved))


def _hold_runs(saved):
    rows = []
    if HOLD_LIST.exists():
        for line in HOLD_LIST.read_text().splitlines():
            if not line.startswith('### '):
                continue
            parts = line.split()
            kv = dict(p.split('=', 1) for p in parts if '=' in p)
            ids = [t for t in parts[2:] if re.fullmatch(r'[0-9a-f]{12}', t)]
            try:
                churn = json.loads((INJECT_ROOT / ids[0] / 'injected_churn.json').read_text())
            except (IndexError, OSError, ValueError):
                continue
            learn = next((w for w in churn['waves'] if w['wave'] == -1), None)
            move = next((w for w in churn['waves'] if w['wave'] == 0), None)
            if not learn:
                continue
            leaves, spines = churn['leaves'], int(kv['spines'])
            rss = learn.get('rss_kb') or {}
            mean = lambda xs: sum(xs) / len(xs) if xs else None
            rows.append(dict(label=parts[1], run=ids[0], spines=spines, leaves=len(leaves), hosts=churn['hosts'],
                             paths_per_leaf=2 * churn['hosts'] * spines,
                             leaf_bgpd_rss_kb=mean([rss[n]['bgpd'] for n in leaves if (rss.get(n) or {}).get('bgpd')]),
                             leaf_zebra_rss_kb=mean([rss[n]['zebra'] for n in leaves if (rss.get(n) or {}).get('zebra')]),
                             learn_s=learn.get('converge_seconds'), move_s=(move or {}).get('converge_seconds'),
                             session_drops=sum(w.get('session_drops', 0) for w in churn['waves'])))
        if rows:
            try:
                saved.write_text(json.dumps(rows, indent=1))
            except OSError:
                pass
    if not rows and saved.exists():
        rows = json.loads(saved.read_text())
    return rows


RATIO_BMP_LIST = Path(os.environ.get('EVPN_RATIO_BMP_LIST', '/tmp/overnight/ratio-bmp-results.txt'))
INJECT_CACHE = Path(os.environ.get('EVPN_INJECT_CACHE', '/tmp/capstone-ui-cache'))


def rt2_counted():
    """BMP-counted type-2 routes each leaf received for one move of every robot (campaign/ratio-bmp.sh)."""
    saved = CAMPAIGN / 'ratio_bmp_measured.json'
    return _cached('rt2', (_mtime(RATIO_BMP_LIST), _mtime(saved)), lambda: _rt2_counted(saved))


def _rt2_counted(saved):
    rows = []
    if RATIO_BMP_LIST.exists():
        for line in RATIO_BMP_LIST.read_text().splitlines():
            if not line.startswith('### '):
                continue
            parts = line.split()
            kv = dict(p.split('=', 1) for p in parts if '=' in p)
            ids = [t for t in parts[2:] if re.fullmatch(r'[0-9a-f]{12}', t)]
            if not ids:
                continue
            counts = None
            for f in (INJECT_CACHE / ids[0] / 'inject_count.json', INJECT_ROOT / ids[0] / 'inject_count.json'):
                try:
                    counts = json.loads(f.read_text())
                    break
                except (OSError, ValueError):
                    pass
            try:
                churn = json.loads((INJECT_ROOT / ids[0] / 'injected_churn.json').read_text())
            except (OSError, ValueError):
                churn = None
            wave = next((c for c in counts or [] if c.get('wave') == 0), None)
            if not wave or not churn:
                continue
            leaves = churn['leaves']
            br = wave['by_router']
            w0 = next(w for w in churn['waves'] if w['wave'] == 0)
            rows.append(dict(label=parts[1], run=ids[0], spines=int(kv['spines']), leaves=len(leaves), hosts=churn['hosts'],
                             adverts_per_leaf=sum(br.get(n + '_advertise', 0) for n in leaves) / len(leaves),
                             withdrawals_per_leaf=sum(br.get(n + '_withdraw', 0) for n in leaves) / len(leaves),
                             updates_per_leaf=sum(w0['updates_by_router'].get(n, 0) for n in leaves) / len(leaves),
                             model_rt2_per_leaf=4 * churn['hosts'] * int(kv['spines'])))
        if rows:
            try:
                saved.write_text(json.dumps(rows, indent=1))
            except OSError:
                pass
    if not rows and saved.exists():
        rows = json.loads(saved.read_text())
    return sorted(rows, key=lambda r: r['spines'])


def projection():
    runs = measured_runs()
    S = [r['spines'] for r in runs]
    fits = dict(
        leaf_cpu=power_fit(S, [r['move_leaf_bgpd_cpu_s'] for r in runs]),
        spine_cpu=power_fit(S, [r['move_spine_bgpd_cpu_s'] for r in runs]),
        updates=power_fit(S, [r['move_updates_per_leaf'] for r in runs]),
        wall=power_fit(S, [r['move_s'] for r in runs]),
        zebra_s_per_mac=power_fit(S, [1 / r['learn_fdb_per_zebra_cpu_s'] for r in runs if r.get('learn_fdb_per_zebra_cpu_s')]),
    )
    hold = hold_runs()
    mem_rows = [r for r in runs + hold if r.get('leaf_bgpd_rss_kb')]
    fits['leaf_bgpd_mem'] = line_fit([r['paths_per_leaf'] for r in mem_rows], [r['leaf_bgpd_rss_kb'] for r in mem_rows])
    spine_rows = [r for r in mem_rows if r.get('spine_bgpd_rss_kb')]
    fits['spine_bgpd_mem'] = line_fit([2 * r['hosts'] for r in spine_rows], [r['spine_bgpd_rss_kb'] for r in spine_rows])
    rates = [r['move_rt2_per_bgpd_cpu_s'] for r in runs]
    C = sum(rates) / len(rates) if rates else None  # RT2 one leaf's bgpd handles per CPU-second

    def point(s):
        leaves, hosts = LEAVES_PER_SPINE * s, ROBOTS_PER_LEAF * LEAVES_PER_SPINE * s
        # Packing gets worse with more spines, but a message carries at least one route: past the
        # point where the fit reaches one route per UPDATE, messages can only grow with the routes.
        upd = _at(fits['updates'], s)
        capped = bool(upd and upd > 4 * hosts * s)
        if capped:
            upd = 4 * hosts * s
        zps = _at(fits['zebra_s_per_mac'], s)
        paths = 2 * hosts * s
        mem = fits['leaf_bgpd_mem']
        return dict(
            spines=s, leaves=leaves, hosts=hosts,
            leaf_cpu_s=_at(fits['leaf_cpu'], s), spine_cpu_s=_at(fits['spine_cpu'], s), updates_per_leaf=upd,
            updates_capped=capped,
            routes_per_update=4 * hosts * s / upd if upd else None,
            rt2_per_leaf=4 * hosts * s,
            paths_per_leaf=paths,
            leaf_bgpd_mem_mb=(mem['base'] + mem['k'] * paths) / 1024 if mem else None,
            bgpd_moves_s=C / (4 * s) if C else None,
            zebra_moves_s=1 / zps if zps else None,
            demand={str(t): hosts / t for t in MOVE_EVERY_S},
        )

    crossing = []
    for t in MOVE_EVERY_S:
        if C:
            s = math.sqrt(C * t / (4 * ROBOTS_PER_LEAF * LEAVES_PER_SPINE))  # hosts/t = C/(4s)
            crossing.append(dict(every_s=t, spines=round(s, 1), leaves=round(LEAVES_PER_SPINE * s),
                                 hosts=round(ROBOTS_PER_LEAF * LEAVES_PER_SPINE * s)))
    knee = knee_runs()
    return dict(
        runs=sorted(runs, key=lambda r: (r['spines'], r['label'])),
        fits={k: (dict(v, a=round(v['a'], 6)) if v and 'a' in v else v) for k, v in fits.items()},
        rt2_per_bgpd_cpu_s=round(C) if C else None,
        rt2_per_bgpd_cpu_s_range=[min(rates), max(rates)] if rates else None,
        main_thread_share=[r['leaf_bgpd_main_thread_share'] for r in runs if r.get('leaf_bgpd_main_thread_share')],
        zebra_fdb_per_cpu_s=[r['learn_fdb_per_zebra_cpu_s'] for r in runs],
        projection=[point(s) for s in PROJECT_SPINES],
        crossing=crossing,
        capacity=CAPACITY,
        knee=knee,
        rt2_counted=rt2_counted(),
        hold=hold,
        model=dict(robots_per_leaf=ROBOTS_PER_LEAF, leaves_per_spine=LEAVES_PER_SPINE, move_every_s=MOVE_EVERY_S),
    )


if __name__ == '__main__':
    print(json.dumps(projection(), indent=1, default=str))
