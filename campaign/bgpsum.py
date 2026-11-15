"""One-screen summary of the bgpd scenarios of a run: python3 bgpsum.py <run dir>"""
import json, sys
try:
    s = json.load(open(sys.argv[1] + '/scenarios.json'))
except Exception as e:
    print('  no scenarios.json:', e); sys.exit()
for name, r in s.items():
    if not isinstance(r, dict):
        print(' ', name, str(r)[:300].replace('\n', ' | ')); continue
    if 'kernel_correct_s' not in r and 'cycles' not in r:
        print(' ', name, str(r)[:300]); continue
    if 'churn_seconds' in r:
        print('  %-22s hosts %s moves %s over %ss, fault at %s, kernel ok %s wrong %s dad %s' % (name, r['hosts'], r['moves'], r['churn_seconds'],
              r['fault_at_s'], r['kernel_correct_s'], r['kernel_wrong'] or '-', r['dad_macs']))
        for label in ('audit_problems', 'audit_problems_45s_later'):
            if r.get(label): print('     ', label, json.dumps(r[label])[:900])
        for check, rows in (r.get('examples') or {}).items():
            print('      e.g.', check, json.dumps(rows[0])[:400])
        continue
    if 'pointed_at_two_vteps' in r:
        print('  %-22s' % name, json.dumps({k: r[k] for k in r if k != 'log'})); continue
    if 'cycles' in r:
        for c in r['cycles']:
            print('  leak cycle', c['cycle'], 'emptied', c['emptied_s'], 's left', {k: v for k, v in c['routes_left'].items() if v},
                  'relearn', c['relearn_s'], 's wrong', c['kernel_wrong'], 'rss MB', {k: v // 1024 for k, v in c['bgpd_rss_kb_empty'].items()})
        print('  counts still rising:', json.dumps(r['counts_still_rising'])[:1500])
    else:
        print('  %-22s kernel ok %-6s wrong %s  drops %s  dead %s' % (name, r['kernel_correct_s'], r['kernel_wrong'] or '-',
              {k: v for k, v in r['session_drops'].items() if v} or '-', [k for k, v in r['bgpd_alive'].items() if not v] or '-'))
        print('      updates', sum(r['updates_received'].values()), 'bgpd cpu', round(sum(v or 0 for v in r['bgpd_cpu_s'].values()), 1),
              'slowest show', r['show_seconds_max'])
        if r.get('vtysh_output'): print('      vtysh said:', r['vtysh_output'])
    for label in ('audit_problems', 'audit_problems_45s_later'):
        if r.get(label): print('     ', label, json.dumps(r[label])[:900])
    for check, rows in (r.get('examples') or {}).items():
        print('      e.g.', check, json.dumps(rows[0])[:500])
