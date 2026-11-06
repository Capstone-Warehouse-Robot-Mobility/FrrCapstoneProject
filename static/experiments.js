/* Artifact-only dashboard. Animation follows recorded attachments, never a simulation. */
'use strict';
const $ = id => document.getElementById(id);
const COLORS = ['#1496ab', '#596dcc', '#bb789b', '#d39334', '#4a9a70', '#9864bc', '#568db3', '#8a9462'];
const state = {runs: [], selected: null, data: null, running: false, managed: false,
    loading: false, playing: false, time: 0, lastFrame: 0, followNew: false, baseline: new Set(),
    nodes: new Map(), movesByHost: new Map(), chartKey: '', topologyKey: ''};
const finite = x => typeof x === 'number' && Number.isFinite(x);
const fmt = (x, n=1) => finite(x) ? x.toFixed(n) : '—';
const natural = (a,b) => a.localeCompare(b, undefined, {numeric:true});
function el(tag, text, parent, cls) {const n=document.createElement(tag); if(text!==undefined)n.textContent=text; if(cls)n.className=cls; if(parent)parent.append(n); return n;}
function svg(tag, attrs, parent, label) {const n=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);if(label!==undefined)n.textContent=label;parent.append(n);return n;}
async function api(url, options) {const r=await fetch(url,{cache:'no-store',...options});const text=await r.text();let body=null;try{body=text?JSON.parse(text):null;}catch(error){throw new Error(`Server returned a non-JSON response (HTTP ${r.status}) for ${url}. The dashboard may be down or the request failed.`);}if(!r.ok)throw new Error((body&&body.error)||`Request failed (${r.status})`);return body;}
function post(url,body) {return api(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});}
function settings() {const f=$('settings').elements;const s={profile:f.validate_state.checked?'full':'bmp_fdb',mobility:'prewired',pattern:f.pattern.value,capture:f.capture.checked};for(const k of ['robots','active','leaves','cycles','interval','deadline','recovery','seed','route_budget_ms'])s[k]=Number(f[k].value);return s;}
function workload() {const s=settings();$('settings').elements.active.setCustomValidity(s.active>s.robots?'Moving robots cannot exceed total robots.':'');$('load').textContent=s.pattern==='burst'?`${s.active} robots together, every ${fmt(s.interval)} s`:`${s.active} robots staggered across ${fmt(s.interval)} s`;$('load-detail').textContent=`${s.cycles} moves per robot · ${s.active*s.cycles} total moves · ${fmt(s.active/s.interval)} moves/s requested`;const labels=$('settings').querySelectorAll('label');for(const label of labels)if(label.contains($('settings').elements.interval))label.firstChild.textContent=s.pattern==='burst'?'Seconds between moves':'Seconds between each robot’s moves';}
$('settings').addEventListener('input',workload);workload();
$('settings').addEventListener('submit',async e=>{e.preventDefault();$('start').disabled=true;state.followNew=true;state.baseline=new Set(state.runs.map(r=>r.run_id));try{await post('/experiments/run',settings());$('request-status').textContent='Building the fabric. Routers and links usually need 3–4 minutes before movement begins.';await refreshRuns();}catch(error){state.followNew=false;$('request-status').textContent=error.message;$('start').disabled=false;}});
$('stop').addEventListener('click',async()=>{$('stop').disabled=true;try{await post('/experiments/stop',{});$('request-status').textContent='Stopping movement and cleaning up the fabric. Saved measurements remain available.';await refreshRuns();}catch(error){$('request-status').textContent=error.message;}});
$('run-select').addEventListener('change',()=>{state.followNew=false;choose($('run-select').value);});
function choose(id) {state.selected=id;state.data=null;state.playing=false;state.chartKey='';state.topologyKey='';state.nodes.clear();$('run-select').value=id;loadPerformance();}
async function refreshRuns() {
    try {
        const body=await api('/experiments/runs');state.running=body.running;state.managed=body.managed;state.runs=body.runs;
        $('start').disabled=body.running;$('stop').disabled=!body.managed||body.stopping;
        $('connection').textContent=body.stopping?'Stopping run':body.running?'● Lab running':'● Lab ready';$('connection').className='status-pill'+(body.running?' live':'');
        const select=$('run-select');select.replaceChildren();
        if(!body.runs.length)el('option','No experiments yet',select);
        for(const run of body.runs){const s=run.experiment||{};const date=run.started_utc?new Date(run.started_utc*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}):'';const o=el('option',`${date} · ${s.robots??'?'} robots · ${s.pattern==='burst'?'burst':s.pattern||'legacy'} · ${run.run_id.slice(0,6)}`,select);o.value=run.run_id;}
        const fresh=body.runs.find(r=>!state.baseline.has(r.run_id));
        const current=body.runs.find(r=>!r.ended && r.started_utc>=(body.started_utc||Infinity)-1);
        const next=state.followNew&&fresh?fresh.run_id:!state.selected?(current||body.runs[0])?.run_id:null;
        if(next&&next!==state.selected){state.followNew=false;choose(next);}else if(state.selected)select.value=state.selected;
        if(body.running&&!state.data?.moves.length){$('request-status').textContent=body.stopping?'Stopping and cleaning up the fabric.':'Building the fabric and waiting for initial routes. Movement appears here once the workload begins.';}
        if(!body.running&&body.exit_code && !body.stopping && !body.stopped)$('request-status').textContent='The lab test exited with an error. Saved measurements are still available; see '+(body.log_path||'the lab log')+'.';
    } catch(error){$('connection').textContent='Connection unavailable';$('connection').className='status-pill error';$('request-status').textContent=error.message;}
}
async function loadPerformance() {
    if(!state.selected||state.loading)return;state.loading=true;const id=state.selected;
    try{const data=await api(`/experiments/${id}/performance`);if(id!==state.selected)return;const first=!state.data;state.data=data;
        if(first)state.time=data.ended?data.start:data.elapsed;
        if(!data.ended)state.time=data.elapsed;
        state.movesByHost=new Map();for(const m of data.moves){if(!state.movesByHost.has(m.host))state.movesByHost.set(m.host,[]);state.movesByHost.get(m.host).push(m);}
        renderSummary();drawChart();buildTopology();drawTopology();
    }catch(error){if(id===state.selected){$('notice').hidden=false;$('notice').textContent=error.message;}}
    finally{state.loading=false;}
}
function stat(id,value){const target=$(id);target.replaceChildren();target.append(document.createTextNode(finite(value)?Math.round(value).toLocaleString():'—'));if(finite(value))el('em','ms',target);}
function renderSummary(){const d=state.data,m=d.metric,s=d.settings,r=d.summary;
    stat('median',m.median_ms);stat('p95',m.p95_ms);$('coverage').textContent=`${m.measured} / ${m.expected}`;$('coverage-note').textContent=m.expected?`${m.unavailable} ${d.ended?'unavailable':'awaiting or unavailable'} timings`:'Awaiting robot moves';
    $('run-description').textContent=`${s.robots??d.hosts.length} robots · ${s.leaves??d.observers.length} leaves · ${s.pattern==='burst'?'simultaneous bursts':'staggered moves'} · ${d.ended?'finished':d.phase}`;
    $('export').hidden=false;$('export').href=`/experiments/${d.run_id}/performance`;
    $('requested-rate').textContent=`${fmt(s.active/s.interval)} moves/s`;$('actual-rate').textContent=r.completed_moves?`${fmt(r.actual_moves_per_second)} moves/s`:'Awaiting moves';$('completed').textContent=`${r.completed_moves??0} / ${(s.active||0)*(s.cycles||0)}`;
    $('delivery-note').textContent='Achieved rate includes move preparation and completion. It is separate from the route-delay chart.';
    const notices=[];if(m.unavailable&&d.ended)notices.push(`${m.unavailable} of ${m.expected} local-to-remote route timings are unavailable; the chart shows measured samples only.`);
    if(r.collection_gaps)notices.push(`${r.collection_gaps} collection gaps were recorded.`);
    if(r.generator_misses)notices.push(`${r.generator_misses} robot moves failed or were skipped.`);
    if(r.moves_without_mac_ip)notices.push(`${r.moves_without_mac_ip} moves have no MAC+IP advertisement from the destination leaf; local IP learning is unconfirmed.`);
    if(r.bmp_reliable===false)notices.push(`The BMP collector fell behind (lag P95 ${fmt(r.bmp_pipeline_lag_p95_ms/1000)} s), so BMP timings and learning counts from this run are unreliable.`);
    if(r.moves_without_mobility_sequence)notices.push(`${r.moves_without_mobility_sequence} moves carried no EVPN mobility sequence, so they were not processed as MAC moves.`);
    if(r.unexplained_withdrawals)notices.push(`${r.unexplained_withdrawals} MAC+IP routes were withdrawn by the leaf hosting the robot without a move; check neighbor aging before interpreting this run.`);
    if(d.invalid_records)notices.push(`${d.invalid_records} unreadable journal records.`);
    if(d.ended&&finite(r.actual_moves_per_second)&&r.actual_moves_per_second<s.active/s.interval*.95)notices.push(`Requested load was not sustained: ${fmt(r.actual_moves_per_second)} of ${fmt(s.active/s.interval)} moves/s achieved.`);
    $('notice').hidden=!notices.length;$('notice').textContent=notices.join(' ');
    $('attachment-note').textContent=`The separate attachment-based assessment uses a ${s.deadline??2} s deadline. It recorded ${r.counts?.within_deadline||0} on time, ${r.counts?.late||0} late and ${r.unknown||0} unknown remote observations. That deadline is not applied to the local-to-remote chart.`;
    const live=!d.ended; $('view-mode').textContent=live?'LIVE EVENTS':'RECORDED REPLAY';$('view-mode').className='mode-tag'+(live?' live':'');
    $('play').disabled=live||!d.moves.length;$('scrub').disabled=live||!d.moves.length;$('speed').disabled=live;
    $('topology-subtitle').textContent=live?'Live attachment events. Animation follows the received measurements.':'Replay the recorded robot attachments. This does not move robots in the lab.';
    if(!state.running||d.moves.length){$('request-status').textContent=live?d.phase==='recovery'?'Movement finished. Observing final route updates.':d.moves.length?'Robots are moving. The chart updates as remote routes are observed.':'Waiting for the workload to begin.':d.phase==='interrupted'?'Run ended early. Replay shows the recorded portion of the movement.':'Run finished. Change the workload to start another run, or replay the recorded movement.';}
    renderBreakdown();
    renderDiagnostics();
    updatePlayLabel();
}
function drawChart(){const d=state.data;const key=`${d.run_id}:${d.elapsed}:${d.metric.measured}:${d.ended}`;if(key===state.chartKey)return;state.chartKey=key;const target=$('chart');target.replaceChildren();$('chart-legend').replaceChildren();
    d.observers.forEach((leaf,i)=>{const item=el('span','',$('chart-legend'));const dot=el('i','',item,'dot');dot.style.background=COLORS[i%COLORS.length];item.append(document.createTextNode(leaf));});
    if(!d.metric.measured){const empty=el('div','',target,'chart-empty');el('strong',d.moves.length?'Waiting for matching route observations':'Route measurements will appear here',empty);el('span',d.moves.length?'Both local and remote BMP receipts are needed.':'Start a run, or select a saved experiment.',empty);$('chart-count').textContent='No measured samples';return;}
    const w=900,h=295,l=61,right=27,top=22,bottom=48,maxId=Math.max(1,...d.moves.map(m=>m.move_id));const maxValue=Math.max(10,d.metric.maximum_ms*1.16);const power=10**Math.floor(Math.log10(maxValue/4));const unit=[1,2,5,10].find(n=>n*power>=maxValue/4)*power;const ymax=unit*4;
    const x=n=>l+(w-l-right)*(n-1)/Math.max(1,maxId-1),y=n=>h-bottom-(h-top-bottom)*n/ymax;
    const root=svg('svg',{viewBox:`0 0 ${w} ${h}`,role:'presentation'},target);
    for(let i=0;i<=4;i++){const yy=y(unit*i);svg('line',{x1:l,y1:yy,x2:w-right,y2:yy,stroke:'#e9eef4','stroke-dasharray':i?'3 5':''},root);svg('text',{x:l-11,y:yy+4,'text-anchor':'end'},root,Math.round(unit*i));const value=Math.round(1+(maxId-1)*i/4);svg('text',{x:x(value),y:h-bottom+22,'text-anchor':'middle'},root,value);}
    svg('text',{x:l,y:12,fill:'#8090a6'},root,'ms');svg('text',{x:w/2,y:h-4,'text-anchor':'middle'},root,'Robot move');
    if(finite(d.metric.p95_ms)){const yy=y(d.metric.p95_ms);svg('line',{x1:l,y1:yy,x2:w-right,y2:yy,stroke:'#adc5cf','stroke-dasharray':'5 5'},root);svg('text',{x:w-right,y:Math.max(12,yy-6),'text-anchor':'end'},root,`P95 ${Math.round(d.metric.p95_ms)} ms`);}
    for(let i=0;i<d.observers.length;i++){const leaf=d.observers[i],color=COLORS[i%COLORS.length];let path='',open=false;
        for(const move of d.moves){const r=move.remote.find(r=>r.observer===leaf);if(!finite(r?.delay_ms)){open=false;continue;}path+=`${open?' L':' M'}${x(move.move_id)} ${y(r.delay_ms)}`;open=true;}
        svg('path',{d:path,fill:'none',stroke:color,'stroke-width':1,opacity:.2},root);
        for(const move of d.moves){const r=move.remote.find(r=>r.observer===leaf);if(!finite(r?.delay_ms))continue;const label=`Move ${move.move_id} · ${move.host} · moved to ${move.new_leaf}; ${leaf} observed route: ${Math.round(r.delay_ms)} ms`;const point=svg('circle',{cx:x(move.move_id),cy:y(r.delay_ms),r:3.8,fill:color,opacity:.85,stroke:'white','stroke-width':1,tabindex:0,class:'point','aria-label':label},root);svg('title',{},point,label);}}
    $('chart-count').textContent=`${d.metric.measured} measured · ${d.metric.unavailable} ${d.ended?'unavailable':'pending / unavailable'}`;
}
function buildTopology(){const d=state.data;const key=d.run_id+':'+d.hosts.length;if(state.topologyKey===key)return;state.topologyKey=key;state.nodes.clear();const target=$('topology');target.replaceChildren();const leaves=d.observers,n=leaves.length,w=Math.max(700,n*190),cols=4,rows=Math.max(2,Math.ceil(d.hosts.length/Math.max(1,n)/cols)),height=Math.max(290,177+rows*39);state.layout={leaves,w,height,cols};
    const root=svg('svg',{viewBox:`0 0 ${w} ${height}`,role:'presentation'},target);state.robotLayer=root;
    svg('line',{x1:35,y1:42,x2:w-35,y2:42,stroke:'#dce6ee','stroke-width':2},root);svg('rect',{x:w/2-48,y:26,width:96,height:30,rx:8,fill:'#edf2f7',stroke:'#d7e2ec'},root);svg('text',{x:w/2,y:46,'text-anchor':'middle',fill:'#7d8fa5','font-size':10},root,'EVPN fabric');
    leaves.forEach((leaf,i)=>{const cx=(i+.5)*w/n;svg('line',{x1:cx,y1:43,x2:cx,y2:86,stroke:'#dce6ee','stroke-width':1.5},root);svg('rect',{x:i*w/n+10,y:85,width:w/n-20,height:height-111,rx:11,fill:'#fafcfe',stroke:'#e5edf4'},root);svg('rect',{x:cx-42,y:73,width:84,height:29,rx:7,fill:'#f0f6fa',stroke:'#d8e6ee'},root);svg('text',{x:cx,y:92,'text-anchor':'middle',fill:'#536c86','font-size':11,'font-weight':650},root,leaf);});
    for(const host of [...d.hosts].sort((a,b)=>natural(a.host,b.host))){const group=svg('g',{class:'robot','data-host':host.host},root);const title=svg('title',{},group,host.host);const circle=svg('circle',{cx:0,cy:0,r:13,fill:'#169bb2',stroke:'white','stroke-width':3},group);svg('text',{x:0,y:3,'text-anchor':'middle'},group,host.host.replace(/^robot/,''));state.nodes.set(host.host,{group,circle,title});}
}
function drawTopology(){const d=state.data;if(!d||!state.layout)return;const t=state.time,{leaves,w,cols}=state.layout;const states=[];
    for(const host of d.hosts){let current=null;for(const move of state.movesByHost.get(host.host)||[]){if((move.phases.started??Infinity)<=t)current=move;}
        let leaf=host.home_leaf,status='Attached',moving=false,progress=0,oldLeaf=leaf,newLeaf=leaf;
        if(current){const p=current.phases;oldLeaf=current.old_leaf;newLeaf=current.new_leaf;leaf=oldLeaf;
            if(finite(p.failed)&&p.failed<=t)status='Move failed';
            else if(finite(p.attached)&&p.attached<=t){leaf=newLeaf;const observed=current.remote.filter(r=>r.received!==null&&r.received<=t).length;status=current.remote.length&&observed===current.remote.length?'Routes observed':'Attached · awaiting remote routes';}
            else if(finite(p.detached)&&p.detached<=t){moving=true;status='Moving · disconnected';progress=finite(p.attached)?Math.min(1,(t-p.detached)/Math.max(.001,p.attached-p.detached)):.5;}
            else status='Preparing move';
        }
        states.push({host:host.host,leaf,status,moving,progress,oldLeaf,newLeaf,current});
    }
    const assignments=new Map();for(const leaf of leaves)assignments.set(leaf,states.filter(s=>!s.moving&&s.leaf===leaf).sort((a,b)=>natural(a.host,b.host)));
    function position(leaf,host){const index=leaves.indexOf(leaf);if(index<0)return [w/2,260];const members=assignments.get(leaf)||[];let rank=members.findIndex(s=>s.host===host);if(rank<0)rank=[...d.hosts].sort((a,b)=>natural(a.host,b.host)).findIndex(h=>h.host===host)%Math.max(1,Math.ceil(d.hosts.length/leaves.length));const count=Math.min(cols,Math.max(1,members.length));const width=w/leaves.length;return [(index+.5)*width+(rank%count-(count-1)/2)*34,134+Math.floor(rank/count)*37];}
    for(const s of states){const node=state.nodes.get(s.host);let [x,y]=position(s.leaf,s.host);if(s.moving){const a=position(s.oldLeaf,s.host),b=position(s.newLeaf,s.host);x=a[0]+(b[0]-a[0])*s.progress;y=a[1]+(b[1]-a[1])*s.progress-35*Math.sin(Math.PI*s.progress);}
        node.group.style.transform=`translate(${x}px, ${y}px)`;node.circle.setAttribute('fill',s.moving||s.status==='Move failed'?'#d69a35':s.status==='Routes observed'?'#25a184':'#169bb2');node.title.textContent=`${s.host} · ${s.moving?'between leaves':s.leaf||'initial attachment unavailable'} · ${s.status}`;node.group.setAttribute('aria-label',node.title.textContent);
    }
    $('clock').textContent=`${fmt(Math.max(0,t-d.start))} s`;$('scrub').max=Math.max(.01,d.end-d.start);$('scrub').value=Math.max(0,Math.min(d.end-d.start,t-d.start));
    const completed=d.moves.filter(m=>finite(m.phases.announcement_finished)&&m.phases.announcement_finished<=t).length;$('move-progress').textContent=`${completed} / ${d.moves.length} recorded moves completed`;
    const latest=d.moves.filter(m=>(m.phases.started??Infinity)<=t).slice(-3);$('movement-feed').replaceChildren();if(!latest.length)el('span',d.moves.length?'Ready to replay. Press play to follow the recorded moves.':'Waiting for movement events.',$('movement-feed'));for(const m of latest)el('span',`${m.host}: ${m.old_leaf} → ${m.new_leaf}`,$('movement-feed'),'feed-item');
}
function updatePlayLabel(){$('play').textContent=state.playing?'Ⅱ Pause replay':'▶ Play replay';$('topology').classList.toggle('replaying',state.playing);}
$('play').addEventListener('click',()=>{if(!state.data?.ended)return;if(state.time>=state.data.end-.01)state.time=state.data.start;state.playing=!state.playing;state.lastFrame=0;updatePlayLabel();});
$('scrub').addEventListener('input',()=>{if(!state.data)return;state.playing=false;state.time=state.data.start+Number($('scrub').value);updatePlayLabel();drawTopology();});
let lastDraw=0;function frame(now){if(state.playing&&state.data?.ended){if(state.lastFrame)state.time=Math.min(state.data.end,state.time+(now-state.lastFrame)/1000*Number($('speed').value));state.lastFrame=now;if(now-lastDraw>40){drawTopology();lastDraw=now;}if(state.time>=state.data.end){state.playing=false;updatePlayLabel();}}requestAnimationFrame(frame);}requestAnimationFrame(frame);
refreshRuns();setInterval(refreshRuns,2000);setInterval(()=>{if(state.selected&&(!state.data||!state.data.ended))loadPerformance();},800);

function renderBreakdown(){
 const d=state.data;if(!d.overhead||!d.control_plane)return;
 const g=d.overhead.generator||{},o=d.overhead.observer||{},c=d.control_plane||{};
 stat('ov-sched',g.scheduling_p95_ms);
 const achieved=finite(g.achieved_moves_per_second), requested=finite(g.requested_moves_per_second);
 $('ov-rate').textContent=achieved||requested?`${fmt(g.achieved_moves_per_second,2)} / ${fmt(g.requested_moves_per_second,2)} moves/s`:'—';
 stat('ov-pipeline',o.pipeline_p95_ms);
 stat('ov-delivery',o.bmp_delivery_lag_p95_ms);
 stat('cp-propagate',c.propagation_p95_ms);
 stat('cp-install',c.install_p95_ms);
 stat('cp-converge',c.convergence_p95_ms);
 const notes=[];
 if(finite(g.scheduling_p95_ms)&&g.scheduling_p95_ms>100)notes.push(`generator scheduling P95 ${fmt(g.scheduling_p95_ms)} ms`);
 if(finite(o.pipeline_p95_ms)&&o.pipeline_p95_ms>20)notes.push(`collector pipeline P95 ${fmt(o.pipeline_p95_ms)} ms`);
 $('breakdown-note').textContent=notes.length?'Overhead flags: '+notes.join('; ')+'. Compare control-plane numbers only under equal workload and profile.':'Separating harness and observer overhead from the control-plane signal. Compare runs under equal workload and profile.';
}
function renderDiagnostics(){
 const d=state.data,q=d.diagnostics;if(!q)return;
 const c=q.convergence,f=q.full_convergence;
 $('route-verdict').textContent=q.target.exceeded?`Observed route delay exceeded ${q.target.ms} ms on ${q.target.exceeded}/${q.target.measured} measured leaf/move pairs.`:`No measured route delay exceeded ${q.target.ms} ms. ${q.target.unknown} timings remain unknown.`;
 $('convergence-summary').textContent=`All-leaf RIB evidence: ${c.measured}/${c.expected} moves · P95 ${fmt(c.p95_ms)} ms. Full state checked: ${f.measured}/${f.expected} · P95 upper bound ${fmt(f.p95_ms)} ms.`;
 $('threshold-summary').textContent='Remote observations within: '+q.thresholds.map(t=>`${t.ms} ms: ${t.count}/${t.expected}`).join(' · ')+'. Missing timings remain in the denominator.';
 $('measurement-quality').textContent=`Collector pipeline P95: ${fmt(q.pipeline_p95_ms)} ms (excludes bgpd export delay). ${q.log_check.reason} Comparisons require the same collection profile and achieved workload. All-leaf RIB timing includes attachment and learning; full state checks also include polling delay.`;
 const body=$('route-details').querySelector('tbody');body.replaceChildren();
 for(const m of q.moves){const tr=el('tr',undefined,body);for(const value of [`${m.move_id} / ${m.host}`,`${m.advertisements} / ${m.withdrawals}`,m.sequences.join(', ')||'—',`${m.sequence_regressions} / ${m.path_reversals}`,fmt(m.scheduling_delay_ms),fmt(m.attachment_ms),fmt(m.propagation_p95_ms),fmt(m.install_p95_ms),fmt(m.convergence_ms),fmt(m.full_convergence_upper_ms)])el('td',value,tr);}
}
