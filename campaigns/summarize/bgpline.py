"""One line per bgpd scenario of a run, with finding 9's orphan-route count. usage: bgpline.py <run dir>"""
import json, subprocess, sys, glob, os
d = sys.argv[1].rstrip('/')
here = os.path.dirname(os.path.abspath(__file__))
try:
    s = json.load(open(d + '/scenarios.json'))
except Exception as e:
    print('  no scenarios.json', e); sys.exit()
dumps = sorted(glob.glob(d + '/bgpdump-*'))
for n, (name, r) in enumerate(s.items()):
    if isinstance(r, dict) and 'slowest_seconds' in r:
        print('  %-24s hold %s ms slowest %s' % (name, r['hold_time_ms'], r['slowest_seconds']))
        print('      drops: %s' % (json.dumps(r['session_drops'])[:700] or 'none'))
        print('      long calls ms: %s | %s' % (r['longest_single_call_ms'], r['starvation_log'][:300].replace('\n', ' | '))); continue
    if not isinstance(r, dict) or ('audit_problems' not in r):
        print('  %-24s %s' % (name, str(r)[:160].replace('\n', ' | '))); continue
    counts = r.get('audit_problems_45s_later') or r.get('audit_problems') or {}
    tot = {k: sum(v.values()) for k, v in counts.items()}
    mine = [x for x in dumps if os.path.basename(x).startswith('bgpdump-%02d-' % n)]
    orphan = subprocess.run([sys.executable, here + '/orphan_routes.py', mine[-1]], capture_output=True, text=True).stdout.strip().split(' ', 1)[-1] if mine else '?'
    print('  %-24s kernel_ok %-6s wrong %-28s drops %-22s dead %s cpu %s upd %s' % (name, r.get('kernel_correct_s'), r.get('kernel_wrong') or '-',
          {k: v for k, v in (r.get('session_drops') or {}).items() if v} or '-', [k for k, v in (r.get('bgpd_alive') or {}).items() if not v] or '-',
          round(sum(v or 0 for v in (r.get('bgpd_cpu_s') or {}).values())), sum((r.get('updates_received') or {}).values())))
    print('      orphans: %s | audit: %s' % (orphan, json.dumps(tot)[:300] if tot else 'clean'))
    if r.get('vtysh_output'): print('      vtysh:', str(r['vtysh_output'])[:300])
