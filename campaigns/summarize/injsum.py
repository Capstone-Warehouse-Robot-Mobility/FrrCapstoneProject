import json,sys
d=sys.argv[1]
try: r=json.load(open(d+'/injected_churn.json'))
except Exception as e: print('  no injected_churn.json:',e); sys.exit()
W=r['waves']; n=r['hosts']
# Light (sustained-move) runs only snapshot counters before and after the whole churn: their waves
# have no per-wave counters, so missing fields print as '-'.
for w in W:
    for k in ('updates_received','bgpd_cpu_seconds','zebra_cpu_seconds','session_drops'): w.setdefault(k, None)
def rss(w,dm): return {k:v[dm] for k,v in (w.get('rss_kb') or {}).items() if v.get(dm)}
print('  hosts',n,'waves recorded',len(W))
print('  %5s %6s %8s %9s %9s %8s %8s %6s %s'%('wave','moves','conv_s','updates','upd/move','bgpdCPU','zebraCPU','drops','dad'))
for w in W:
    m=w['moves'] or 1
    upm='%.2f'%(w['updates_received']/m) if w['updates_received'] is not None else '-'
    print('  %5s %6s %8s %9s %9s %8s %8s %6s %s'%(w['wave'],w['moves'],w['converge_seconds'],w['updates_received'] if w['updates_received'] is not None else '-',upm,w['bgpd_cpu_seconds'],w['zebra_cpu_seconds'],w['session_drops'] if w['session_drops'] is not None else '-',sum((w.get('dad_macs') or {}).values())))
stuck=[w['wave'] for w in W if w['converge_seconds'] is None]
drops=sum(w['session_drops'] or 0 for w in W)
flags=[]
if stuck: flags.append('NOT CONVERGED waves %s'%stuck)
if drops: flags.append('BGP SESSION DROPS %d'%drops)
ws=[w for w in W if w['wave']>=0 and w['moves'] and w['updates_received'] is not None]
if len(ws)>=4:
    a=[w['updates_received']/w['moves'] for w in ws[:2]]; b=[w['updates_received']/w['moves'] for w in ws[-2:]]
    if sum(b)/2 > 1.3*sum(a)/2: flags.append('updates/move rose %.2f -> %.2f'%(sum(a)/2,sum(b)/2))
    c=[w['converge_seconds'] for w in ws if w['converge_seconds'] and w['converge_seconds']>0]
    if len(c)>=4 and sum(c[-2:])/2 > 2*sum(c[:2])/2: flags.append('convergence slowed %.1f -> %.1f s'%(sum(c[:2])/2,sum(c[-2:])/2))
for dm in ('bgpd','zebra'):
    first=rss(W[0],dm); second=rss(ws[0],dm) if ws else {}; last=rss(W[-1],dm)
    if first and last:
        tot=lambda x:sum(x.values())//1024
        print('  %s RSS total MB: after learn %s, after wave0 %s, end %s; per router end %s'%(dm,tot(first),tot(second) if second else '-',tot(last),{k:v//1024 for k,v in last.items()}))
        if second and len(ws)>=10 and tot(last) > 1.25*tot(second): flags.append('%s RSS grew %s -> %s MB over %d waves'%(dm,tot(second),tot(last),len(ws)))
print('  FLAGS:', '; '.join(flags) if flags else 'none')
