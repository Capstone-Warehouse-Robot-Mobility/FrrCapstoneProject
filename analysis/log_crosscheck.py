"""Cross-check old-leaf eviction debug records when precise logs exist.

Only FRR's explicit local-route eviction message is accepted. Other messages
are not best-path evidence. No debug is enabled by this reader.
"""
import datetime
import re
from experiment_results import percentile

STAMP = re.compile(r'(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}\.\d{3,6})')

def crosscheck(directory, meta, moves):
    unknown = dict(status='unavailable', reason='No correlatable precise bgpd eviction logs; millisecond observer noise is unbounded.')
    offset = meta.get('log_utc_offset_seconds')
    if offset is None: return unknown
    zone = datetime.timezone(datetime.timedelta(seconds=offset))
    hosts = {h['host']:h for h in meta['hosts']}
    samples = []
    for leaf in meta['observers']:
        path = directory / (leaf + '.bgpd.log')
        if not path.exists(): continue
        for line in path.read_text(errors='replace').splitlines():
            if 'evicting local evpn prefix' not in line: continue
            stamp = STAMP.search(line)
            if not stamp: continue
            utc = datetime.datetime.strptime(stamp[1], '%Y/%m/%d %H:%M:%S.%f').replace(tzinfo=zone).timestamp()
            elapsed = utc-meta['started_utc']
            candidates = [m for m in moves if m['old_leaf']==leaf and m['old_withdrawn'] is not None
                          and m['start'] <= elapsed <= m['old_withdrawn']
                          and re.search(r'(?<![0-9a-fA-F:])'+re.escape(hosts[m['host']].get('mac','!'))+r'(?![0-9a-fA-F:])', line)
                          and re.search(r'(?<![0-9.])'+re.escape(hosts[m['host']].get('ip','!'))+r'(?![0-9.])', line)]
            if len(candidates)==1:
                samples.append((candidates[0]['old_withdrawn']-elapsed)*1000)
    if not samples: return unknown
    return dict(status='sampled', samples=len(samples), p95_ms=percentile(samples), maximum_ms=max(samples),
                reason=f'{len(samples)} old-leaf eviction log matches: receipt lag P95 {percentile(samples):.1f} ms; sampled evidence only, not a bound for all observations.')
