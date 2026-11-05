/* Cached artifacts only: this UI never queries a router. SVG needs no CDN. */
'use strict';
const $ = id => document.getElementById(id);
let runs = [], selected = null, snapshot = null, loading = false, lastEnded = new Set();
const fmt = (value, digits=2) => Number.isFinite(value) ? value.toFixed(digits) : 'Unknown';
function text(tag, value, parent, className) {
    const node = document.createElement(tag); node.textContent = value;
    if (className) node.className = className;
    if (parent) parent.append(node); return node;
}
function svgNode(tag, attrs, parent, label) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    Object.entries(attrs).forEach(([k,v]) => node.setAttribute(k, v));
    if (label !== undefined) node.textContent = label;
    parent.append(node); return node;
}
function chart(target, height) {
    target.replaceChildren(); return svgNode('svg', {viewBox: `0 0 1000 ${height}`}, target);
}
function settings() {
    const data = Object.fromEntries(new FormData($('settings')));
    ['robots','active','leaves','cycles','interval','deadline','recovery','seed'].forEach(k => data[k] = Number(data[k]));
    data.capture = $('settings').elements.capture.checked; return data;
}
function workload() {
    const s = settings(); $('load').textContent = `Requested average: ${fmt(s.active/s.interval)} moves/second; ${s.active*s.cycles} scheduled moves. Deadline: ${s.deadline}s after the learning stimulus starts.`;
}
$('settings').addEventListener('input', workload); workload();
$('settings').addEventListener('submit', async event => {
    event.preventDefault(); $('start').disabled = true;
    try {
        const response = await fetch('/experiments/run', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(settings())});
        const body = await response.json(); if (!response.ok) throw new Error(body.error);
        $('request-status').textContent = 'Starting topology. The new run will appear below; packet timing is decoded after teardown.';
    } catch(error) { $('request-status').textContent = error.message; $('start').disabled = false; }
});
function metric(run) {
    return {propagation: run.capture?.propagation_p95_ms, late: run.late_fraction == null ? null : 100*run.late_fraction,
        dad: run.dad_entities, sample: run.sampled_response_p95_upper_ms}[$('metric').value];
}
const SHAPES = {reference:'square', full:'circle', fdb:'triangle', state:'diamond', bmp:'hex'};
function pointShape(parent, run, cx, cy, r, fill, title) {
    const shape = SHAPES[run.experiment?.profile] || 'circle';
    let node;
    if (shape === 'square') node = svgNode('rect', {x:cx-r, y:cy-r, width:2*r, height:2*r, fill, stroke:'#fff'}, parent);
    else if (shape === 'triangle') node = svgNode('polygon', {points:`${cx},${cy-r} ${cx+r},${cy+r} ${cx-r},${cy+r}`, fill, stroke:'#fff'}, parent);
    else if (shape === 'diamond') node = svgNode('polygon', {points:`${cx},${cy-r} ${cx+r},${cy} ${cx},${cy+r} ${cx-r},${cy}`, fill, stroke:'#fff'}, parent);
    else if (shape === 'hex') node = svgNode('polygon', {points:`${cx},${cy-r} ${cx+r*.87},${cy-r*.5} ${cx+r*.87},${cy+r*.5} ${cx},${cy+r} ${cx-r*.87},${cy+r*.5} ${cx-r*.87},${cy-r*.5}`, fill, stroke:'#fff'}, parent);
    else node = svgNode('circle', {cx, cy, r, fill, stroke:'#fff'}, parent);
    node.setAttribute('tabindex','0'); node.setAttribute('role','button');
    svgNode('title', {}, node, title);
    node.addEventListener('click', ()=>choose(run.run_id));
    node.addEventListener('keydown', e=>{if(e.key==='Enter')choose(run.run_id);});
    return node;
}
function drawScale() {
    const svg = chart($('scale'), 300);
    const valid = runs.filter(r => Number.isFinite(r.actual_moves_per_second) && Number.isFinite(metric(r)));
    const xmax = Math.max(1, ...valid.map(r=>r.actual_moves_per_second)), ymax = Math.max(1, ...valid.map(metric));
    svgNode('path', {d:'M80 20 V245 H960', stroke:'#57728d', fill:'none'}, svg);
    for(let i=0;i<=4;i++) {
        const x=80+880*i/4, y=245-205*i/4;
        svgNode('text', {x,y:265,'text-anchor':'middle'}, svg, fmt(xmax*i/4,1));
        svgNode('text', {x:70,y:y+4,'text-anchor':'end'}, svg, fmt(ymax*i/4,1));
        svgNode('line',{x1:80,y1:y,x2:960,y2:y,stroke:'#233b50'},svg);
    }
    svgNode('text',{x:520,y:292,'text-anchor':'middle'},svg,'Actual robot moves / second');
    valid.forEach(run => {
        const cx=80+880*run.actual_moves_per_second/xmax, cy=245-205*metric(run)/ymax;
        const r=run.run_id===selected?9:6;
        const fill=run.collection_gaps?'#8798a8':run.counts?.late?'#ff657a':run.dad_entities?'#ffbc60':'#39d0ff';
        pointShape(svg, run, cx, cy, r, fill, `${run.run_id}: ${run.experiment.robots} robots, ${run.experiment.leaves} leaves; ${fmt(metric(run))}`);
    });
    $('scale-note').textContent = `${valid.length} measurable points. ${runs.length-valid.length} runs lack this metric. Blue means a measured point, not a declaration of health. Robot count is shown in the table and point details.`;
}
function renderRuns() {
    $('runs').replaceChildren();
    runs.forEach(r=>{
        const tr=text('tr','',$('runs')); const cell=text('td','',tr);
        const button=text('button',r.run_id,cell); button.addEventListener('click',()=>choose(r.run_id));
        if(r.ended){ const graph=text('a','BMP graph',cell); graph.href=`/experiments/${r.run_id}/bmp`; graph.target='_blank'; graph.className='bmp-link'; }
        [ `${r.experiment.robots ?? '—'} / ${r.experiment.leaves ?? '—'}`,fmt(r.actual_moves_per_second),r.experiment.profile || 'legacy',
          `${r.counts?.within_deadline || 0} / ${r.counts?.late || 0} / ${r.unknown || 0}`,r.collection_gaps || 0,r.generator_misses || 0,r.dad_entities,
          r.ended ? (r.capture ? 'Finished + packet timing' : 'Movement finished') : 'Collecting'].forEach(v=>text('td',v,tr));
    }); drawScale();
}
async function choose(id) {
    selected=id; snapshot=null; drawScale(); await loadSnapshot();
}
async function loadSnapshot() {
    if(!selected)return;
    const id=selected;
    const response=await fetch(`/experiments/${id}/snapshot`); if(!response.ok)return;
    const value=await response.json(); if(selected!==id)return;
    const old=$('tracked').value; snapshot=value;
    $('tracked').replaceChildren(); value.meta.hosts.forEach(h=>{const o=text('option',`${h.host} · ${h.mac}`,$('tracked'));o.value=h.host;});
    if(value.meta.hosts.some(h=>h.host===old))$('tracked').value=old;
    renderSelected();
}
function renderSelected() {
    if(!snapshot)return;
    const run=runs.find(r=>r.run_id===selected); if(!run)return;
    const meta=snapshot.meta;
    $('selected-title').textContent=`Run ${selected}`;
    $('coverage').textContent=`${meta.hosts.length} event-tracked robots; ${meta.observers.join(', ')}. ${meta.state_coverage || 'FRR state is sampled'}. BMP describes BGP state; it can combine intermediate changes.`;
    $('alerts').replaceChildren();
    const derived = [];
    if(meta.coverage_build)derived.push(['Code-coverage build: use this run for validation, not a production capacity claim.','warning']);
    if(run.collection_gaps)derived.push([`${run.collection_gaps} collection gap(s): timing across those windows is unknown, not healthy.`,'unknown']);
    if(run.generator_misses)derived.push([`${run.generator_misses} scheduled move(s) were missed by the generator; requested load was not achieved.`,'warning']);
    if(run.counts?.late)derived.push([`${run.counts.late} leaf/move observation(s) prove state was late beyond the configured deadline.`,'problem']);
    if(run.dad_entities)derived.push([`${run.dad_entities} MAC/IP entit(ies) were flagged by DAD.`,'warning']);
    if(run.capture?.errors?.length)derived.push([run.capture.errors.join('; '),'unknown']);
    (run.alerts||[]).forEach(a=>derived.push([a.message,a.level]));
    derived.forEach(([message,level])=>text('div',message,$('alerts'),`alert ${level}`));
    if(!derived.length)text('div','No issue has been established from the available observations. Check coverage and timing resolution.',$('alerts'),'alert');
    $('cards').replaceChildren();
    [[fmt(run.actual_moves_per_second),'Actual moves/s'],[fmt(run.capture?.propagation_p95_ms),'RT-2 propagation p95 (ms)'],
     [fmt(run.sampled_response_p95_upper_ms),'BMP response p95 upper bound (ms)'],[run.generator_misses,'Generator misses'],
     [run.unknown,'Unclassified leaf/move outcomes']].forEach(([v,l])=>{const c=text('div','',$('cards'),'card');text('strong',v,c);text('span',l,c);});
    const host=meta.hosts.find(h=>h.host===$('tracked').value);
    const events=snapshot.records.filter(r=>r.host===host?.host || r.mac===host?.mac || r.kind==='health');
    const lanes=['Move',...meta.observers,...(meta.bmp_observers||[]).filter(n=>!meta.observers.includes(n))];
    const svg=chart($('timeline-chart'),80+lanes.length*42);
    const end=Math.max(1,...events.map(r=>r.elapsed)), start=Math.max(0,end-300);
    lanes.forEach((name,index)=>{
        const y=30+index*42; svgNode('text',{x:100,y:y+4,'text-anchor':'end'},svg,name);
        svgNode('line',{x1:115,y1:y,x2:975,y2:y,stroke:'#31465a'},svg);
    });
    const colors={move:'#fff',rt2:'#39d0ff',state:'#06d6a0',dad_event:'#ffbc60',fdb:'#b695ff'};
    events.filter(r=>r.elapsed>=start && colors[r.kind]).slice(-1500).forEach(r=>{
        const lane=r.kind==='move'?0:lanes.indexOf(r.observer); if(lane<0)return;
        const x=115+860*(r.elapsed-start)/Math.max(1,end-start),y=30+lane*42;
        const state=r.state || {};
        const dot=svgNode('circle',{cx:x,cy:y,r:4,fill:state.isDuplicate?'#ffbc60':colors[r.kind]},svg);
        svgNode('title',{},dot,`${fmt(r.elapsed,3)}s · ${r.kind} · ${r.phase||r.operation||r.source||''} · ${r.new_leaf||state.remoteVtep||state.type||r.next_hop||r.remote_vtep||''}`);
    });
    svgNode('text',{x:115,y:65+lanes.length*42},svg,`${fmt(start,1)}s`);
    svgNode('text',{x:975,y:65+lanes.length*42,'text-anchor':'end'},svg,`${fmt(end,1)}s since collection started`);
    $('state-rows').replaceChildren();
    snapshot.state.filter(r=>r.kind==='state' && r.host===host?.host).forEach(r=>{
        const s=r.state||{},tr=text('tr','',$('state-rows'));
        [r.observer,r.source,s.availability==='available'?`${s.type}: ${s.remoteVtep||s.intf||'—'}`:'Unknown',
         `${s.localSequence??'—'} / ${s.remoteSequence??'—'}`,`${s.detectionCount??'—'} / ${s.isDuplicate===true?'Flagged':s.isDuplicate===false?'Not flagged':'Unknown'}`,
         `${fmt(r.elapsed,2)}s`].forEach(v=>text('td',v,tr));
    });
    $('policy').textContent=snapshot.state.filter(r=>r.source==='dad').map(r=>`${r.observer}: DAD ${r.state.isDuplicateAddrDetection?'enabled':'disabled/unknown'}; threshold ${r.state.maxMoves??'?'} / ${r.state.detectionTime??'?'}s; freeze ${r.state.isDetectionFreeze===true?'enabled':r.state.isDetectionFreeze===false?'disabled':'unknown'}`).join(' | ');
    $('downloads').replaceChildren();
    ['moves.csv','rt2.csv','mac_dad.csv','fdb.csv','resources.csv','health.csv','results.csv','packet_rt2.csv','propagation.csv','run.json'].forEach(name=>{
        if(['packet_rt2.csv','propagation.csv'].includes(name)&&!run.capture)return;
        if(name==='results.csv'&&!run.ended)return;
        const a=text('a',name,$('downloads'));a.href=`/experiments/${selected}/download/${name}`;
    });
    if(run.ended){ const graph=text('a','BMP graph',$('downloads'));graph.href=`/experiments/${selected}/bmp`;graph.target='_blank'; }
    const bmpSection=$('bmp-section'), bmpFrame=$('bmp-frame'), bmpOpen=$('bmp-open');
    if(run.ended){
        const url=`/experiments/${selected}/bmp`;
        if(bmpFrame.dataset.run!==selected){ bmpFrame.src=url; bmpFrame.dataset.run=selected; }
        bmpOpen.href=url;
        bmpSection.hidden=false;
    } else {
        bmpSection.hidden=true;
    }
}
async function renderOverhead() {
    const target=$('overhead'); if(!target)return;
    let summary;
    try {
        const response=await fetch('/experiments/summary'); if(!response.ok)throw new Error();
        summary=await response.json();
    } catch(_) { target.textContent='No sweep summary yet. Run a reference profile plus at least one monitored profile at the same workload.'; return; }
    const rows=[];
    for(const key of Object.keys(summary)) {
        if(key==='generated_at'||key==='run_root')continue;
        const group=summary[key], w=group.workload;
        if(!group.reference)continue;
        const label=`${w.robots} robots · ${w.leaves} leaves · ${w.interval}s · ${w.cycles} cycles`;
        for(const prof of group.profiles) {
            if(prof.profile==='reference')continue;
            rows.push({label, profile:prof.profile, repeats:prof.repeats, delta:prof.delta||{}, base:prof});
        }
    }
    target.replaceChildren();
    if(!rows.length){target.textContent='Run at least one reference profile plus one monitored profile at the same workload.';return;}
    const wrap=text('div','',target); wrap.className='scroll';
    const tbl=document.createElement('table'); wrap.append(tbl);
    const thead=document.createElement('thead'); const htr=text('tr','',thead); tbl.append(thead);
    ['Workload','Profile','Reps','Δ bgpd CPU','Δ zebra CPU','Δ collector CPU','Δ bgpd RSS','Δ zebra RSS','Δ RT-2 p95','Δ gaps'].forEach(h=>text('th',h,htr));
    const tbody=document.createElement('tbody'); tbl.append(tbody);
    const deltas=[['bgpd_cpu','%',1],['zebra_cpu','%',1],['collector_cpu','%',1],['bgpd_rss',' MB',1048576],['zebra_rss',' MB',1048576],['propagation_p95_ms',' ms',1],['gaps','',1]];
    rows.forEach(row=>{
        const tr=text('tr','',tbody); const cell=text('td','',tr); text('strong',row.label,cell);
        text('td',row.profile,tr); text('td',row.repeats,tr);
        deltas.forEach(([field,unit,scale])=>{
            const raw=row.delta[field];
            const v=raw==null?null:raw/scale;
            const label=v==null?'n/a':`${v>0?'+':''}${fmt(v)}${unit}`;
            const td=text('td',label,tr);
            if(v==null)td.className='delta-na';
            else if(field==='gaps')td.className=v>0?'delta-bad':'delta-good';
            else if(field==='propagation_p95_ms')td.className=v>0?'delta-warn':v<0?'delta-good':'delta-ok';
            else td.className=v>0.01?'delta-warn':v<-0.01?'delta-good':'delta-ok';
        });
    });
}
$('metric').addEventListener('change',drawScale);
$('tracked').addEventListener('change',renderSelected);
async function refresh() {
    if(loading)return; loading=true;
    try {
        const response=await fetch('/experiments/runs');if(!response.ok)throw new Error('Run list unavailable');
        const value=await response.json();runs=value.runs;$('start').disabled=value.running;
        if(value.exit_code && !value.running)$('request-status').textContent='The lab test failed. Inspect /tmp/visualizer_test.log; any saved observations remain available.';
        const nowEnded=new Set(runs.filter(r=>r.ended).map(r=>r.run_id));
        const newlyEnded=runs.filter(r=>r.ended&&!lastEnded.has(r.run_id));
        if(newlyEnded.length&&(!selected||runs.find(r=>r.run_id===selected)?.ended===false)){selected=newlyEnded[0].run_id;snapshot=null;}
        lastEnded=nowEnded;
        renderRuns(); renderOverhead(); if(!selected && runs.length)selected=runs[0].run_id;
        if(!snapshot || !runs.find(r=>r.run_id===selected)?.ended)await loadSnapshot();else renderSelected();
    } catch(error) {$('request-status').textContent=error.message;} finally {loading=false;}
}
refresh();setInterval(refresh,3000);
