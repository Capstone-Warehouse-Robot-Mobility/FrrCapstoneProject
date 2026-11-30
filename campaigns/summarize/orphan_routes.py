"""Finding 9's signature in a bgpdump directory: MAC/IP routes a leaf holds from a spine
that the spine itself no longer has. usage: python3 orphan_routes.py <bgpdump dir> ..."""
import json, sys
from pathlib import Path

def routes(path):
    out = {}
    for rd, table in json.loads(Path(path).read_text() or '{}').items():
        if isinstance(table, dict):
            for key, route in table.items():
                if isinstance(route, dict) and key.startswith('[2]'):
                    out[(rd, key)] = [p for group in route.get('paths', []) for p in (group if isinstance(group, list) else [group])]
    return out

for d in sys.argv[1:]:
    d = Path(d)
    spines = {f.name.split('.')[0]: routes(f) for f in d.glob('spine*.evpn.json')}
    report = {}
    for f in sorted(d.glob('leaf*.evpn.json')):
        leaf = f.name.split('.')[0]
        for key, paths in routes(f).items():
            for p in paths:
                via = (p.get('nexthops') or [{}])[0].get('hostname')
                if via in spines and key not in spines[via]:
                    report.setdefault(leaf, {}).setdefault(via, []).append(key)
    # and the other direction: routes a spine holds that the originating leaf no longer has
    leaves = {f.name.split('.')[0]: routes(f) for f in d.glob('leaf*.evpn.json')}
    owner = {'10.0.0.%d:1000' % i: 'leaf%d' % i for i in range(1, 6)}
    for spine, table in spines.items():
        for key in table:
            leaf = owner.get(key[0])
            if leaf in leaves and key not in leaves[leaf]:
                report.setdefault(spine, {}).setdefault(leaf, []).append(key)
    print(d.name, {r: {v: len(k) for v, k in per.items()} for r, per in report.items()} or 'none')
