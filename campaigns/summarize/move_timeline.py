# Per move, per router: when the new location is known, how long the IP has no route, and extra route events.
import csv,sys,collections,json,statistics as st
LO={"leaf1":"10.0.0.1","leaf2":"10.0.0.2","leaf3":"10.0.0.3","leaf4":"10.0.0.4"}
def rd_of(leaf): return "0001"+"".join("%02x"%int(x) for x in LO[leaf].split("."))+"03e8"
def q(v,p): v=sorted(v); return v[min(len(v)-1,int(len(v)*p))] if v else None
def f(x): return "  n/a" if x is None else "%5.0f"%(x*1000)
for d in sys.argv[1:]:
    R=collections.defaultdict(list)
    if not __import__("os").path.exists(d+"/rt2.csv"): continue
    for r in csv.DictReader(open(d+"/rt2.csv")): R[r["host"]].append((float(r["elapsed"]),r["observer"],r["operation"],bool(r["ip"]),r["rd"]))
    M=collections.defaultdict(dict)
    for m in csv.DictReader(open(d+"/moves.csv")): M[m["move_id"]][m["phase"]]=m; 
    moves=sorted((float(p["attached"]["elapsed"]),p["attached"]["host"],p["attached"]["old_leaf"],p["attached"]["new_leaf"],float(p.get("stimulus_sent",p["attached"])["elapsed"])) for p in M.values() if "attached" in p)
    nxt={}
    byhost=collections.defaultdict(list)
    for mv in moves: byhost[mv[1]].append(mv)
    mac_d=collections.defaultdict(list); ip_d=collections.defaultdict(list); gap=collections.defaultdict(list); nev=[]; never_ip=0; n=0; overlap=collections.defaultdict(list)
    for host,L in byhost.items():
        for i,(t0,_,old,new,ts) in enumerate(L):
            t1=L[i+1][0] if i+1<len(L) else t0+30
            ev=[e for e in R.get(host,[]) if t0-0.2<=e[0]<t1-0.2]
            n+=1; nev.append(len(ev))
            for obs in set(e[1] for e in R.get(host,[])):
                role="new leaf" if obs==new else "old leaf" if obs==old else "spine" if obs.startswith("spine") else "other leaf"
                def first(op,ip,rd): return next((e[0] for e in ev if e[1]==obs and e[2]==op and e[3]==ip and e[4]==rd),None)
                a_mac=first("advertise",False,rd_of(new)); a_ip=first("advertise",True,rd_of(new)); w_ip=first("withdraw",True,rd_of(old)); w_mac=first("withdraw",False,rd_of(old))
                if a_mac is not None: mac_d[role].append(a_mac-t0)
                if a_ip is not None: ip_d[role].append(a_ip-ts)
                elif role=="other leaf": never_ip+=1
                if a_ip is not None and w_ip is not None: gap[role].append(a_ip-w_ip)
                if a_mac is not None and w_mac is not None: overlap[role].append(w_mac-a_mac)
    run=json.load(open(d+"/run.json")) if False else {}
    print("==",d.rstrip("/").split("/")[-1],"moves",n,"| route events per move: median %d, p95 %d, max %d (24 = each of 6 routers sees 2 adds and 2 removes)"%(st.median(nev),q(nev,.95),max(nev)))
    print("   ms after the robot attached / after its ARP        median   p95    max")
    for role in ("new leaf","spine","other leaf","old leaf"):
        if mac_d[role]: print("   %-10s knows new MAC location                  %s %s %s"%(role,f(st.median(mac_d[role])),f(q(mac_d[role],.95)),f(max(mac_d[role]))))
    for role in ("spine","other leaf","old leaf"):
        if ip_d[role]: print("   %-10s knows new IP location (after ARP)       %s %s %s"%(role,f(st.median(ip_d[role])),f(q(ip_d[role],.95)),f(max(ip_d[role]))))
    for role in ("other leaf","old leaf","spine"):
        g=gap[role]
        if g: print("   %-10s time with NO route for the IP           %s %s %s   (moves with a gap: %d of %d)"%(role,f(st.median(g)),f(q(g,.95)),f(max(g)),sum(1 for x in g if x>0),len(g)))
    for role in ("other leaf",):
        o=overlap[role]
        if o: print("   %-10s time with BOTH old and new MAC route    %s %s %s"%(role,f(st.median(o)),f(q(o,.95)),f(max(o))))
    print("   (leaf, move) pairs where another leaf never got the new IP route before the next move:",never_ip)
