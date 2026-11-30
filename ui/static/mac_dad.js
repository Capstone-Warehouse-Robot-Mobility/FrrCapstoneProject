/* One cached stream drives all panels. Browser refreshes never query FRR. */
'use strict';
const element = id => document.getElementById(id);
const colors = ['#39d0ff', '#ffd166', '#ef476f', '#06d6a0', '#c77dff'];
let meta = null;
let records = new Map();
let latest = new Map();
let dirty = false;
let connected = false;
let gaps = 0;

function makeChart(id) {
    return new Chart(element(id), {
        type: 'scatter', data: {datasets: []},
        options: {
            animation: false, maintainAspectRatio: false,
            plugins: {legend: {labels: {color: '#d2e5f8'}}},
            scales: {
                x: {type: 'linear', title: {display: true, text: 'Seconds since collection started', color: '#a8c1da'}, ticks: {color: '#a8c1da'}},
                y: {ticks: {color: '#a8c1da'}, beginAtZero: true}
            }
        }
    });
}
const routesChart = makeChart('routes');
const eventsChart = makeChart('events');
const stateChart = makeChart('state');
stateChart.options.scales.duplicate = {
    position: 'right', min: 0, max: 1,
    ticks: {stepSize: 1, color: '#ff9f76', callback: value => value ? 'Duplicate flagged' : 'Not flagged'},
    grid: {drawOnChartArea: false}
};

function startRun(value) {
    if (!value || (meta && value.run_id === meta.run_id)) return;
    meta = value;
    gaps = 0;
    records.clear(); latest.clear();
    element('robot').replaceChildren();
    meta.hosts.forEach(host => {
        const option = document.createElement('option');
        option.value = host.host; option.textContent = `${host.host} · ${host.mac} · VNI ${host.vni}`;
        element('robot').append(option);
    });
    element('enabled').disabled = false;
    element('enabled').checked = meta.enabled;
    element('run').textContent = `Run ${meta.run_id} · Observers: ${meta.observers.join(', ')} · Saved at ${meta.output}`;
    dirty = true;
}

function ingest(values) {
    values.forEach(record => {
        if (!meta || record.run_id !== meta.run_id) return;
        gaps = Math.max(gaps, record.gaps_total || 0);
        records.set(record.sequence, record);
        if (['state', 'health'].includes(record.kind)) {
            const key = [record.kind, record.observer, record.source, record.host].join('/');
            if (!latest.has(key) || latest.get(key).sequence < record.sequence) latest.set(key, record);
        }
    });
    if (records.size > 4000) {
        const keys = Array.from(records.keys()).sort((a, b) => a-b);
        keys.slice(0, keys.length-4000).forEach(key => records.delete(key));
    }
    dirty = true;
}

function row(target, cells) {
    const tr = document.createElement('tr');
    cells.forEach(value => {
        const td = document.createElement('td');
        td.textContent = value ?? 'Unknown'; // Never render collector data as HTML.
        tr.append(td);
    });
    target.append(tr);
}
const shown = value => value ?? 'Unknown';
const duplicate = value => typeof value === 'boolean' ? (value ? 'Flagged' : 'Not flagged') : 'Unknown';

function describe(record) {
    if (record.kind === 'move') return `${record.phase}: ${record.old_leaf} → ${record.new_leaf}${record.error ? ' · ' + record.error : ''}`;
    if (record.kind === 'fdb') return `${record.baseline ? 'Baseline' : record.operation} · ${shown(record.interface)} · ${record.remote_vtep || 'no remote VTEP'} · flags ${record.flags} / state ${record.state}${record.returned ? ' · OBSERVED RETURN' : ''}`;
    if (record.kind === 'health') return `${record.status}: ${record.detail || ''}`;
    const s = record.state;
    if (record.error || s.detail) return record.error || s.detail;
    if (record.source === 'dad') return `DAD settings: threshold ${shown(s.maxMoves)} / ${shown(s.detectionTime)}s`;
    return `${record.source} · ${shown(s.type)} · ${s.remoteVtep || s.intf || '—'} · seq ${shown(s.localSequence)}/${shown(s.remoteSequence)} · DAD count ${shown(s.detectionCount)} · ${duplicate(s.isDuplicate)}`;
}

function renderLatest() {
    const host = element('robot').value;
    element('entries').replaceChildren();
    const states = Array.from(latest.values());
    states.filter(r => r.kind === 'state' && r.host === host).forEach(r => {
        const s = r.state;
        const age = Math.max(0, (Date.now()-Date.parse(r.utc))/1000).toFixed(1);
        row(element('entries'), [r.observer, `FRR ${r.source}`, r.source === 'mac' ? r.mac : r.ip,
            r.error || s.detail || `${shown(s.type)} · ${s.remoteVtep || s.intf || s.remoteEs || '—'}`,
            `${shown(s.localSequence)} / ${shown(s.remoteSequence)}`, s.detectionCount,
            duplicate(s.isDuplicate), `${r.elapsed.toFixed(2)}s · ${age}s ago`]);
    });
    element('dad').textContent = states.filter(r => r.source === 'dad').map(r => {
        const s = r.state;
        return `${r.observer}: DAD ${typeof s.isDuplicateAddrDetection === 'boolean' ? (s.isDuplicateAddrDetection ? 'enabled' : 'disabled') : 'unknown'}; threshold ${shown(s.maxMoves)} / ${shown(s.detectionTime)}s; freeze policy ${typeof s.isDetectionFreeze === 'boolean' ? (s.isDetectionFreeze ? 'enabled' : 'disabled') : 'unknown'}${r.error ? ' · ' + r.error : ''}`;
    }).join(' | ');
    element('health').textContent = (gaps ? `Run has ${gaps} collection gap/error reports. Missing history cannot be recovered.\n` : '') + states.filter(r => r.kind === 'health').map(r =>
        `${r.observer || 'Collector'}: ${r.status}${r.detail ? ' · ' + r.detail : ''}`).join('\n');
}

function redraw() {
    if (!meta) return;
    const all = Array.from(records.values()).sort((a, b) => a.elapsed-b.elapsed || a.sequence-b.sequence);
    const end = Math.max(1, ...all.map(r => r.elapsed));
    const start = Math.max(0, end-300);
    const visible = all.filter(r => r.elapsed >= start);
    const host = element('robot').value;
    const selected = visible.filter(r => r.host === host || (r.kind === 'fdb' && r.mac === meta.hosts.find(h => h.host === host)?.mac));
    const routeSamples = visible.filter(r => r.kind === 'routes');
    const leaves = Array.from(new Set(routeSamples.flatMap(r => Object.keys(r.metrics.macip.per_router)))).sort();
    routesChart.data.datasets = leaves.map((leaf, i) => ({label: leaf, borderColor: colors[i%colors.length],
        backgroundColor: colors[i%colors.length], showLine: true, spanGaps: false, pointRadius: 2,
        data: routeSamples.map(r => ({x: r.elapsed, y: r.metrics.macip.per_router[leaf] ?? null}))}));
    const lanes = ['Move action', ...meta.observers];
    eventsChart.options.scales.y.ticks = {stepSize: 1, color: '#a8c1da', callback: value => lanes[value] || ''};
    eventsChart.options.scales.y.max = lanes.length-1;
    const eventPoints = selected.filter(r => r.kind === 'move' || (r.kind === 'fdb' && !r.baseline));
    eventsChart.data.datasets = [{label: 'Move / FDB notification',
        data: eventPoints.map(r => ({x: r.elapsed, y: r.kind === 'move' ? 0 : lanes.indexOf(r.observer), detail: describe(r)})),
        pointRadius: 5, pointStyle: eventPoints.map(r => r.returned ? 'triangle' : 'circle'),
        backgroundColor: eventPoints.map(r => r.kind === 'move' ? '#fff' : r.returned ? '#ff794d' : r.operation === 'delete' ? '#ef476f' : '#39d0ff')}];
    eventsChart.options.plugins.tooltip = {callbacks: {label: ctx => ctx.raw.detail}};
    const samples = selected.filter(r => r.kind === 'state' && r.source === 'mac');
    stateChart.data.datasets = meta.observers.flatMap((leaf, i) => {
        const points = samples.filter(r => r.observer === leaf);
        return ['localSequence', 'remoteSequence', 'isDuplicate'].map(field => ({
            label: `${leaf} ${field}`, yAxisID: field === 'isDuplicate' ? 'duplicate' : 'y',
            backgroundColor: colors[i%colors.length], pointStyle: field === 'isDuplicate' ? 'triangle' : field === 'localSequence' ? 'rect' : 'circle',
            pointRadius: 4, data: points.filter(r => typeof r.state[field] === (field === 'isDuplicate' ? 'boolean' : 'number'))
                .map(r => ({x: r.elapsed, y: Number(r.state[field])}))
        }));
    });
    [routesChart, eventsChart, stateChart].forEach(chart => {
        chart.options.scales.x.min = start; chart.options.scales.x.max = end;
        chart.update('none');
    });
    element('timeline').replaceChildren();
    visible.filter(r => r.kind === 'health' || selected.includes(r) && ['move', 'fdb', 'state'].includes(r.kind)).slice(-100).reverse()
        .forEach(r => row(element('timeline'), [r.elapsed.toFixed(3), r.kind === 'fdb' ? 'Kernel FDB' : r.kind === 'state' ? 'FRR snapshot' : r.kind, r.observer || 'Move runner', describe(r)]));
    renderLatest();
}

const socket = io();
socket.on('connect', async () => {
    connected = true;
    element('connection').textContent = 'Connected';
    try {
        const snapshot = await (await fetch('/monitor/snapshot')).json();
        startRun(snapshot.meta);
        ingest([...snapshot.state, ...snapshot.records]);
        element('enabled').checked = snapshot.enabled;
    } catch (error) { element('connection').textContent = 'Snapshot unavailable'; }
});
socket.on('disconnect', () => { connected = false; element('connection').textContent = 'Disconnected · displayed state may be stale'; });
socket.on('network_event', event => {
    if (event.action === 'MONITOR_START') startRun(event);
    if (event.action === 'MONITOR_BATCH') ingest(event.records);
    if (event.action === 'MONITOR_ERROR') element('connection').textContent = event.detail;
});
element('robot').addEventListener('change', () => { dirty = true; });
element('enabled').addEventListener('change', async () => {
    if (!meta || !connected) return;
    try {
        const response = await fetch('/monitor/control', {method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({run_id: meta.run_id, enabled: element('enabled').checked})});
        if (!response.ok) throw new Error('Control request failed');
        element('connection').textContent = 'Setting requested; collector applies it after its current query';
    } catch (error) {
        element('enabled').checked = !element('enabled').checked;
        element('connection').textContent = error.message;
    }
});
setInterval(() => { if (dirty) { dirty = false; redraw(); } }, 500);
setInterval(renderLatest, 1000);
