'use strict';
// Graphs for one run. Every value comes from the server; null always means "not measured".
const $ = id => document.getElementById(id);
const SVG = 'http://www.w3.org/2000/svg';
const COLORS = {route: '#2a78d6', fdb: '#eb6834', advertised: '#1baf7a', neutral: '#898781',
  bgpd: '#2a78d6', zebra: '#eb6834', dplane: '#1baf7a', bad: '#d03b3b'};
const state = {run: null, data: null, curve: [], charts: [], loading: false, showUntrusted: false};

function el(tag, text, parent, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (className) node.className = className;
  if (parent) parent.append(node);
  return node;
}
function svg(tag, attrs, parent, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  if (parent) parent.append(node);
  return node;
}
const finite = v => typeof v === 'number' && Number.isFinite(v);
const number = v => finite(v) ? v.toLocaleString(undefined, {maximumFractionDigits: Math.abs(v) < 10 ? 1 : 0}) : '—';
function niceMax(value) {
  if (!(value > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (value <= step * power) return step * power;
  return 10 * power;
}
function ticks(max, count) {
  const raw = max / count, power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(s => s * power).find(s => s >= raw);
  const out = [];
  for (let v = 0; v <= max + step * 1e-6; v += step) out.push(Number(v.toFixed(6)));
  return out;
}
function compact(v) {
  if (v >= 1e6) return `${number(v / 1e6)}M`;
  if (v >= 1e4) return `${number(v / 1e3)}K`;
  return number(v);
}

async function api(url) {
  const response = await fetch(url, {cache: 'no-store'});
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `Request failed (${response.status})`);
  return body;
}

// A card always has the same parts: question, optional headline, chart, three-line caption.
function card(spec) {
  const root = el('section', null, $('cp-charts'), 'cp-card');
  root.setAttribute('aria-label', spec.title);
  el('h2', spec.title, root);
  el('p', spec.question, root, 'cp-question');
  const headline = spec.headline ? el('p', spec.headline, root, 'cp-headline') : null;
  const body = el('div', null, root);
  const caption = el('dl', null, root, 'cp-caption');
  for (const [label, text] of [['Measures', spec.measures], ['Why it matters', spec.matters], ['Bad looks like', spec.bad]]) {
    el('dt', label, caption);
    el('dd', text, caption);
  }
  return {root, body, headline};
}
function empty(target, title, detail) {
  const box = el('div', null, target, 'cp-empty');
  el('strong', title, box);
  el('span', detail, box);
}
function legend(target, items) {
  if (items.length < 2) return;
  const box = el('div', null, target, 'cp-legend');
  for (const item of items) {
    const row = el('span', null, box);
    const key = el('i', null, row, `cp-key ${item.mark || ''}`);
    if (item.mark !== 'dashed') key.style.background = item.color;
    row.append(document.createTextNode(item.name));
  }
}
function table(target, header, rows) {
  const box = el('details', null, target, 'cp-table');
  el('summary', 'View data as a table', box);
  const scroll = el('div', null, box);
  const grid = el('table', null, scroll);
  const head = el('tr', null, el('thead', null, grid));
  header.forEach(name => el('th', name, head));
  const tbody = el('tbody', null, grid);
  for (const row of rows.slice(0, 500)) {
    const tr = el('tr', null, tbody);
    row.forEach(value => el('td', value, tr));
  }
}

// Every time chart shares this frame, so the same moment lines up down the page.
function timeFrame(body, data, spec) {
  const plot = el('div', null, body, 'cp-plot');
  const width = Math.max(320, plot.clientWidth || body.clientWidth || 900);
  const height = (spec.height || 250) + 8;
  const box = {left: 58, right: width - 18, top: 38, bottom: height - 44};
  const root = svg('svg', {viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': spec.label}, plot);
  const times = data.time, span = Math.max(times[times.length - 1], 1);
  const X = t => box.left + t / span * (box.right - box.left);
  const Y = v => box.bottom - v / spec.max * (box.bottom - box.top);
  if (data.workload) {
    const edge = Math.min(data.workload[1], span);
    svg('rect', {x: X(0), y: box.top, width: X(edge) - X(0), height: box.bottom - box.top, fill: 'var(--cp-band)'}, root);
    svg('text', {x: X(0), y: box.top - 5, class: 'band'}, root, 'Robots moving');
    if (edge < span - span * .12) svg('text', {x: X(edge), y: box.top - 5, class: 'band'}, root, 'Moves stopped');
  }
  for (const v of ticks(spec.max, 4)) {
    svg('line', {x1: box.left, x2: box.right, y1: Y(v), y2: Y(v), stroke: v ? 'var(--cp-grid)' : 'var(--cp-axis)'}, root);
    svg('text', {x: box.left - 8, y: Y(v) + 4, 'text-anchor': 'end'}, root, compact(v));
  }
  for (const t of ticks(span, Math.min(10, Math.floor((box.right - box.left) / 80)))) {
    svg('text', {x: X(t), y: box.bottom + 18, 'text-anchor': 'middle'}, root, number(t));
  }
  svg('text', {x: 0, y: 14, class: 'title'}, root, spec.yTitle);
  svg('text', {x: (box.left + box.right) / 2, y: height - 7, 'text-anchor': 'middle', class: 'title'}, root, 'Seconds since robots started moving');
  return {plot, root, box, X, Y, times, width, height};
}
function attachHover(frame, data, rows) {
  const cross = svg('line', {y1: frame.box.top, y2: frame.box.bottom, stroke: '#52514e', 'stroke-width': 1, visibility: 'hidden'}, frame.root);
  const tip = el('div', null, frame.plot, 'cp-tip');
  tip.hidden = true;
  const chart = {
    set(index, active) {
      if (index === null) { cross.setAttribute('visibility', 'hidden'); tip.hidden = true; return; }
      const x = frame.X(data.time[index]);
      cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
      tip.hidden = !active;
      if (!active) return;
      tip.replaceChildren();
      el('b', `${number(data.time[index])} s`, tip);
      for (const row of rows) {
        const line = el('div', null, tip);
        el('span', row.name, line);
        const value = row.values[index];
        el('em', finite(value) ? `${number(value)}${row.unit || ''}` : 'not measured', line);
      }
      const scale = frame.plot.clientWidth / frame.width;
      const left = x * scale, wide = tip.offsetWidth;
      tip.style.left = `${left + wide + 22 > frame.plot.clientWidth ? left - wide - 12 : left + 12}px`;
      tip.style.top = `${frame.box.top * scale}px`;
    }
  };
  state.charts.push(chart);
  const hit = svg('rect', {x: frame.box.left, y: frame.box.top, width: frame.box.right - frame.box.left, height: frame.box.bottom - frame.box.top, fill: 'transparent'}, frame.root);
  hit.addEventListener('pointermove', event => {
    const bounds = frame.root.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width * frame.width;
    const t = (x - frame.box.left) / (frame.box.right - frame.box.left) * data.time[data.time.length - 1];
    const index = Math.max(0, Math.min(data.time.length - 1, Math.round(t / data.bin_seconds)));
    for (const other of state.charts) other.set(index, other === chart);
  });
  hit.addEventListener('pointerleave', () => { for (const other of state.charts) other.set(null); });
}
function linePlot(body, data, spec) {
  const peak = Math.max(0, ...spec.lines.flatMap(line => line.values.filter(finite)), spec.reference ? spec.reference.value : 0);
  const max = spec.max || Math.max(spec.minMax || 0, niceMax(peak * 1.08));
  legend(body, spec.lines.map(line => ({name: line.name, color: line.color, mark: line.dashed ? 'dashed' : ''})));
  const frame = timeFrame(body, data, {label: spec.label, yTitle: spec.yTitle, max, height: spec.height});
  if (spec.reference) {
    const y = frame.Y(spec.reference.value);
    svg('line', {x1: frame.box.left, x2: frame.box.right, y1: y, y2: y, stroke: '#52514e', 'stroke-width': 1}, frame.root);
    svg('text', {x: frame.box.right, y: y - 6, 'text-anchor': 'end', class: 'title'}, frame.root, spec.reference.label);
  }
  for (const line of spec.lines) {
    // Sampled series may skip bins. Bridge short gaps so sampling does not read as missing data.
    const bridge = spec.bridge || 1;
    const measured = line.values.flatMap((value, i) => finite(value) ? [i] : []);
    let path = '', previous = null;
    measured.forEach((i, position) => {
      const joined = previous !== null && i - previous <= bridge;
      path += `${joined ? 'L' : 'M'}${frame.X(data.time[i]).toFixed(1)} ${frame.Y(line.values[i]).toFixed(1)}`;
      const next = measured[position + 1];
      if (!joined && (next === undefined || next - i > bridge)) svg('circle', {cx: frame.X(data.time[i]), cy: frame.Y(line.values[i]), r: 3.5, fill: line.color}, frame.root);
      previous = i;
    });
    const attrs = {d: path, fill: 'none', stroke: line.color, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'};
    if (line.dashed) attrs['stroke-dasharray'] = '5 4';
    svg('path', attrs, frame.root);
  }
  attachHover(frame, data, spec.lines.map(line => ({name: line.name, values: line.values, unit: spec.unit})));
  table(body, ['Seconds', ...spec.lines.map(line => line.name + (spec.unit ? ` (${spec.unit.trim()})` : ''))],
    data.time.map((t, i) => [number(t), ...spec.lines.map(line => number(line.values[i]))]));
}
const peakOf = values => Math.max(0, ...values.filter(finite));
const hasData = values => values && values.some(finite);
const notMeasured = (body, what, how) => empty(body, `${what} not measured in this run`, how);
const lighterProfile = 'Runs started from the dashboard now collect this. Older runs and other profiles may not have it.';

function renderLoadCurve() {
  const every = state.curve.filter(p => finite(p.route_ms) || finite(p.fdb_ms));
  const trusted = every.filter(p => p.valid);
  const points = state.showUntrusted ? every : trusted;
  const c = card({title: '1. Load vs delay', question: 'Does delay stay flat as we add load, or does it bend upward?',
    headline: trusted.length ? `${trusted.length} trusted runs, up to ${number(Math.max(...trusted.map(p => p.moves_per_second)))} moves/s` : null,
    measures: 'P95 delay from a robot attaching until remote leaves had its MAC+IP route and FDB entry. Each dot is one run.',
    matters: 'This is the main result: it shows how much load the control plane handles before slowing down.',
    bad: 'A sharp upward bend. That is where overload begins.'});
  const untrusted = every.length - trusted.length;
  if (untrusted) {
    const toggle = el('label', null, c.body, 'cp-toggle');
    const box = el('input', null, toggle);
    box.type = 'checkbox'; box.checked = state.showUntrusted;
    box.addEventListener('change', () => { state.showUntrusted = box.checked; render(); });
    toggle.append(document.createTextNode(`Also show ${untrusted} untrusted runs (hollow)`));
  }
  if (!points.length) return empty(c.body, every.length ? 'No trusted runs yet' : 'No finished runs yet', every.length ? 'Tick the box above to see untrusted runs.' : 'Finish a run to see it here.');
  const selected = every.find(p => p.run_id === state.run);
  if (selected && !selected.valid && !state.showUntrusted) el('p', 'The selected run is not plotted because it failed a trust check.', c.body, 'cp-question');
  legend(c.body, [{name: 'Route at remote leaves', color: COLORS.route, mark: 'dot'}, {name: 'FDB at remote leaves', color: COLORS.fdb, mark: 'dot'}]);
  const plot = el('div', null, c.body, 'cp-plot');
  const width = Math.max(320, plot.clientWidth || 900), height = 280;
  const box = {left: 58, right: width - 18, top: 30, bottom: height - 44};
  const root = svg('svg', {viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'Delay against moves per second, one dot per run'}, plot);
  const maxX = niceMax(Math.max(...points.map(p => p.moves_per_second)) * 1.08);
  const maxY = niceMax(Math.max(...points.flatMap(p => [p.route_ms, p.fdb_ms].filter(finite))) * 1.08);
  const X = v => box.left + v / maxX * (box.right - box.left), Y = v => box.bottom - v / maxY * (box.bottom - box.top);
  for (const v of ticks(maxY, 4)) {
    svg('line', {x1: box.left, x2: box.right, y1: Y(v), y2: Y(v), stroke: v ? 'var(--cp-grid)' : 'var(--cp-axis)'}, root);
    svg('text', {x: box.left - 8, y: Y(v) + 4, 'text-anchor': 'end'}, root, compact(v));
  }
  for (const v of ticks(maxX, 6)) svg('text', {x: X(v), y: box.bottom + 18, 'text-anchor': 'middle'}, root, number(v));
  svg('text', {x: 0, y: 14, class: 'title'}, root, 'P95 delay (ms)');
  svg('text', {x: (box.left + box.right) / 2, y: height - 7, 'text-anchor': 'middle', class: 'title'}, root, 'Achieved moves per second');
  const tip = el('div', null, plot, 'cp-tip');
  tip.hidden = true;
  const dot = (point, value, color, name) => {
    if (!finite(value)) return;
    const selected = point.run_id === state.run;
    const mark = svg('circle', {cx: X(point.moves_per_second), cy: Y(value), r: selected ? 7 : 5,
      fill: point.valid ? color : 'var(--cp-surface)', stroke: point.valid ? (selected ? '#0b0b0b' : 'var(--cp-surface)') : color, 'stroke-width': 2}, root);
    mark.addEventListener('pointerenter', () => {
      tip.hidden = false; tip.replaceChildren();
      el('b', `${point.robots} robots, ${point.active} moving`, tip);
      for (const [label, text] of [['Rate', `${number(point.moves_per_second)} moves/s`], [name, `${number(value)} ms`], ['Trusted', point.valid ? 'yes' : 'no'], ['Leaves', number(point.leaves)]]) {
        const line = el('div', null, tip); el('span', label, line); el('em', text, line);
      }
      const scale = plot.clientWidth / width, left = X(point.moves_per_second) * scale;
      tip.style.left = `${left + tip.offsetWidth + 22 > plot.clientWidth ? left - tip.offsetWidth - 12 : left + 12}px`;
      tip.style.top = `${Math.max(0, Y(value) * scale - 30)}px`;
    });
    mark.addEventListener('pointerleave', () => { tip.hidden = true; });
  };
  for (const point of [...points].sort((a, b) => (a.run_id === state.run) - (b.run_id === state.run))) {
    dot(point, point.route_ms, COLORS.route, 'Route');
    dot(point, point.fdb_ms, COLORS.fdb, 'FDB');
  }
  table(c.body, ['Run', 'Robots / moving', 'Moves/s', 'Route (ms)', 'FDB (ms)', 'Trusted'],
    [...points].sort((a, b) => a.moves_per_second - b.moves_per_second).map(p => [p.run_id, `${p.robots} / ${p.active}`, number(p.moves_per_second), number(p.route_ms), number(p.fdb_ms), p.valid ? 'Yes' : 'No']));
}
function renderFlow(data) {
  const flow = data.series.in_progress || {};
  const lines = [];
  if (flow.advertised) lines.push({name: 'Waiting for new leaf to advertise', color: COLORS.advertised, values: flow.advertised});
  if (flow.routes) lines.push({name: 'Waiting for MAC+IP route at all leaves', color: COLORS.route, values: flow.routes});
  if (flow.fdb) lines.push({name: 'Waiting for FDB at all leaves', color: COLORS.fdb, values: flow.fdb});
  const busiest = lines.slice().sort((a, b) => peakOf(b.values) - peakOf(a.values))[0];
  const final = lines.map(line => line.values[line.values.length - 1]);
  const stuck = data.ended ? Math.max(0, ...final) : 0;
  const c = card({title: '2. Moves through the control plane', question: 'Is any stage falling behind?',
    headline: busiest ? `Peak ${number(peakOf(busiest.values))} moves in progress${stuck ? ` · ${number(stuck)} never finished` : ' · all finished'}` : null,
    measures: 'Moves started but not yet through each stage, averaged over each interval.',
    matters: 'This is work in progress, so it shows which stage is holding moves up.',
    bad: 'A line that keeps rising, or stays above zero after moves stop. If only the FDB line lags, BGP is fine and table programming is behind.'});
  if (!lines.length) return notMeasured(c.body, 'Move progress', lighterProfile);
  linePlot(c.body, data, {label: 'Moves in progress at each stage over time', yTitle: 'Average moves in progress', lines});
  if (!flow.fdb) el('p', 'FDB stage not measured in this run.', c.body, 'cp-question');
}
function renderDelay(data) {
  const route = data.series.route_delay, fdb = data.series.fdb_delay;
  const parts = [];
  if (hasData(route)) parts.push(`Route peak ${number(peakOf(route))} ms`);
  if (hasData(fdb)) parts.push(`FDB peak ${number(peakOf(fdb))} ms`);
  const c = card({title: '3. Route vs FDB delay', question: 'Are leaves slowing down as the run goes on?', headline: parts.join(' · ') || null,
    measures: 'P95 time from a robot’s first ARP until remote leaves received its MAC route and updated their FDB.',
    matters: 'Forwarding can lag even when routing is up to date. Traffic follows the FDB, not the route table.',
    bad: 'Either line climbing during the run, or the gap between them growing.'});
  if (!hasData(route) && !hasData(fdb)) return notMeasured(c.body, 'Delay', lighterProfile);
  const lines = [];
  if (hasData(route)) lines.push({name: 'Route at remote leaves', color: COLORS.route, values: route});
  if (hasData(fdb)) lines.push({name: 'FDB at remote leaves', color: COLORS.fdb, values: fdb});
  linePlot(c.body, data, {label: 'Route and FDB delay over time', yTitle: 'P95 delay (ms)', unit: ' ms', lines,
    reference: {value: data.route_budget_ms, label: `${number(data.route_budget_ms)} ms target`}});
}
function renderChurn(data) {
  const churn = data.series.churn;
  const c = card({title: '4. Route churn', question: 'How much routing change is the overlay handling?',
    headline: churn ? `Peak per leaf: ${number(peakOf(churn.advertisements))} advertisements/s · ${number(peakOf(churn.withdrawals))} withdrawals/s` : null,
    measures: 'BGP route messages each leaf receives per second, including MAC-only routes. Moves per second are shown beneath.',
    matters: 'This is the load behind every other graph.',
    bad: 'Messages continuing after robots stop moving, which means the overlay is still catching up.'});
  if (!churn) return notMeasured(c.body, 'Route churn', lighterProfile);
  linePlot(c.body, data, {label: 'Route messages per second over time', yTitle: 'Messages per second, per leaf', lines: [
    {name: 'Advertisements', color: COLORS.route, values: churn.advertisements},
    {name: 'Withdrawals', color: COLORS.fdb, values: churn.withdrawals}]});
  el('h3', 'Robot moves per second', c.body).style.cssText = 'margin:10px 0 0;font-size:13px';
  linePlot(c.body, data, {label: 'Robot moves per second over time', yTitle: 'Moves per second', height: 170,
    lines: [{name: 'Moves', color: COLORS.neutral, values: data.series.moves_per_second}]});
}
function renderCpu(data) {
  const cpu = data.series.cpu;
  const lines = cpu ? [{name: cpu.kind === 'thread' ? 'bgpd main thread' : 'bgpd process', color: COLORS.bgpd, values: cpu.lines.bgpd},
    {name: cpu.kind === 'thread' ? 'zebra main thread' : 'zebra process', color: COLORS.zebra, values: cpu.lines.zebra}] : [];
  if (cpu && cpu.kind === 'thread') lines.push({name: 'zebra_dplane thread', color: COLORS.dplane, values: cpu.lines.zebra_dplane});
  const busiest = lines.filter(l => hasData(l.values)).sort((a, b) => peakOf(b.values) - peakOf(a.values))[0];
  const c = card({title: '5. Busiest thread CPU', question: 'How close are the routing daemons to their limit?',
    headline: busiest ? `Busiest: ${busiest.name}, peak ${number(peakOf(busiest.values))}%` : null,
    measures: 'CPU used by each FRR thread on its busiest router. 100% means one full core.',
    matters: 'One saturated thread can stall the control plane while total CPU still looks fine.',
    bad: 'A line staying near 100%. Brief spikes are normal.'});
  if (!cpu) return notMeasured(c.body, 'Daemon CPU', lighterProfile);
  if (cpu.kind === 'process') el('p', 'This older run recorded whole-process CPU only, so a saturated thread could be hidden.', c.body, 'cp-question');
  if (hasData(data.series.host_cpu)) lines.push({name: 'Whole host, all cores', color: COLORS.neutral, values: data.series.host_cpu, dashed: true});
  linePlot(c.body, data, {label: 'CPU by thread over time', yTitle: 'CPU (%)', unit: '%', max: 100, lines, bridge: 3});
}
function renderQueues(data) {
  const socket = data.series.bgp_queue, dplane = data.series.dplane_queue;
  const c = card({title: '6. Backlog queues', question: 'Is work piling up faster than it is processed?',
    headline: hasData(socket) ? `BGP peak ${number(peakOf(socket))} bytes${hasData(dplane) ? ` · Zebra peak ${number(peakOf(dplane))} entries` : ''}` : null,
    measures: 'Bytes waiting on BGP sockets, and updates waiting in Zebra’s dataplane queue, on the busiest router.',
    matters: 'Queues grow before delay gets bad, so they give the earliest warning.',
    bad: 'A queue that keeps growing and only drains after moves stop. Brief spikes are normal.'});
  if (!hasData(socket) && !hasData(dplane)) return notMeasured(c.body, 'Queue depth', lighterProfile);
  const pair = el('div', null, c.body, 'cp-pair');
  // Both columns must exist before either chart measures its width.
  const left = hasData(socket) ? el('div', null, pair) : null;
  const right = hasData(dplane) ? el('div', null, pair) : null;
  if (left) {
    el('h3', 'BGP socket queue', left);
    linePlot(left, data, {label: 'BGP socket queue over time', yTitle: 'Bytes queued', height: 220, bridge: 3, minMax: 1000, lines: [{name: 'BGP sockets', color: COLORS.route, values: socket}]});
  }
  if (right) {
    el('h3', 'Zebra dataplane queue (sampled every 5 s)', right);
    linePlot(right, data, {label: 'Zebra dataplane queue over time', yTitle: 'Entries queued', height: 220, bridge: 8, minMax: 4, lines: [{name: 'Dataplane queue', color: COLORS.fdb, values: dplane}]});
  }
}
function renderDisagreement(data) {
  const values = data.series.disagreement;
  const c = card({title: '7. Leaf disagreement', question: 'How long do leaves disagree about where a robot is?',
    headline: hasData(values) ? `Peak ${number(peakOf(values))} ms` : null,
    measures: 'P95 time between the first and last remote leaf updating its FDB for the same move.',
    matters: 'During this window, some leaves may still send the robot’s traffic to its old location.',
    bad: 'A window that widens as load grows. Small gaps during churn are normal.'});
  if (!hasData(values)) return notMeasured(c.body, 'Leaf disagreement', lighterProfile);
  linePlot(c.body, data, {label: 'Leaf disagreement window over time', yTitle: 'P95 window (ms)', unit: ' ms', lines: [{name: 'Disagreement window', color: COLORS.route, values}]});
}
function renderMacHealth(data) {
  const mac = data.series.mac_moves;
  const dad = data.series.dad || [];
  const total = dad.reduce((a, b) => a + b, 0);
  const missing = mac ? mac.without_sequence.reduce((a, b) => a + b * data.bin_seconds, 0) : 0;
  const c = card({title: '8. MAC move health', question: 'Did FRR treat each event as a real MAC move?',
    headline: mac ? `${number(missing)} moves without a sequence · ${number(total)} DAD warnings` : null,
    measures: 'Moves per second, split by whether the route carried a mobility sequence, plus duplicate-address (DAD) warnings.',
    matters: 'Without sequence numbers, the test skips EVPN’s mobility logic and results do not reflect real roaming.',
    bad: 'Moves with no sequence, or DAD warnings spreading across robots.'});
  if (!mac) return notMeasured(c.body, 'MAC move health', lighterProfile);
  const peak = Math.max(1, ...mac.with_sequence.map((v, i) => v + mac.without_sequence[i]));
  legend(c.body, [{name: 'With sequence', color: COLORS.route}, {name: 'No sequence', color: COLORS.bad}, {name: 'DAD warnings (mark above bar)', color: COLORS.fdb, mark: 'dot'}]);
  const frame = timeFrame(c.body, data, {label: 'Moves with and without a sequence over time', yTitle: 'Moves per second', max: niceMax(peak * 1.15)});
  const step = (frame.box.right - frame.box.left) / Math.max(1, data.time.length - 1);
  const wide = Math.max(1, Math.min(24, step - 2));
  data.time.forEach((t, i) => {
    const good = mac.with_sequence[i], bad = mac.without_sequence[i], x = frame.X(t) - wide / 2;
    if (good) svg('rect', {x, y: frame.Y(good), width: wide, height: frame.Y(0) - frame.Y(good), fill: COLORS.route}, frame.root);
    if (bad) svg('rect', {x, y: frame.Y(good + bad), width: wide, height: Math.max(1, frame.Y(good) - frame.Y(good + bad) - (good ? 2 : 0)), fill: COLORS.bad}, frame.root);
    if (dad[i]) svg('circle', {cx: frame.X(t), cy: frame.Y(good + bad) - 8, r: 4, fill: COLORS.fdb, stroke: 'var(--cp-surface)', 'stroke-width': 2}, frame.root);
  });
  attachHover(frame, data, [{name: 'With sequence', values: mac.with_sequence, unit: '/s'}, {name: 'No sequence', values: mac.without_sequence, unit: '/s'},
    {name: 'DAD warnings', values: dad}]);
  table(c.body, ['Seconds', 'With sequence (/s)', 'No sequence (/s)', 'DAD warnings'], data.time.map((t, i) => [number(t), number(mac.with_sequence[i]), number(mac.without_sequence[i]), number(dad[i])]));
}

function renderTrust(data) {
  const box = $('cp-trust');
  box.replaceChildren();
  for (const check of data.trust || []) {
    const item = el('div', null, box, `cp-check ${check.status}`);
    el('span', {pass: '✓', fail: '!', unknown: '?'}[check.status], item, 'cp-icon');
    const text = el('div', null, item);
    el('strong', `${check.label}: ${{pass: 'yes', fail: 'no', unknown: 'not measured'}[check.status]}`, text);
    el('span', check.detail, text, 'cp-detail');
  }
  const alerts = (data.alerts || []).filter(message => !message.startsWith('DAD flagged'));
  const panel = $('cp-alerts');
  panel.hidden = !alerts.length;
  panel.replaceChildren();
  if (alerts.length) {
    const list = el('ul', null, panel);
    alerts.forEach(message => el('li', message, list));
  }
}
function render() {
  const data = state.data;
  state.charts = [];
  const charts = $('cp-charts');
  charts.replaceChildren();
  if (!data) return;
  const s = data.settings || {};
  $('cp-settings').textContent = `${s.robots ?? '?'} robots, ${s.active ?? '?'} moving · every ${s.interval ?? '?'} s · ${s.leaves ?? '?'} leaves · ${s.cycles ?? '?'} moves per robot · ${data.profile} profile${data.ended ? '' : ' · running'}`;
  renderTrust(data);
  renderLoadCurve();
  if (!data.time || !data.time.length) {
    empty(charts, data.ended ? 'This run never started moving robots' : 'Waiting for robots to start moving', data.ended ? 'It stopped during setup, so there is no workload to graph. Check the test log.' : 'Graphs appear once the workload begins.');
    return;
  }
  renderFlow(data); renderDelay(data); renderChurn(data); renderCpu(data); renderQueues(data); renderDisagreement(data); renderMacHealth(data);
}
async function load() {
  if (!state.run || state.loading) return;
  state.loading = true;
  const id = state.run;
  try {
    const [data, curve] = await Promise.all([api(`/experiments/${id}/timeseries`), api('/experiments/load-curve')]);
    if (id !== state.run) return;
    state.data = data; state.curve = curve.points;
    render();
    if (!data.ended) setTimeout(load, 5000);
  } catch (error) {
    if (id === state.run) {
      state.data = null; render();
      $('cp-trust').replaceChildren();
      empty($('cp-charts'), 'Graphs are not available for this run', error.message);
    }
  } finally { state.loading = false; }
}
function choose(id) {
  state.run = id;
  $('cp-bmp').href = `/experiments/${id}/bmp`;
  const url = new URL(location.href);
  url.searchParams.set('run', id);
  history.replaceState(null, '', url);
  load();
}
async function start() {
  const select = $('cp-run');
  try {
    const {runs} = await api('/experiments/runs');
    if (!runs.length) { empty($('cp-charts'), 'No runs yet', 'Start a movement run from the Control plane page.'); return; }
    for (const run of runs) {
      const s = run.experiment || {};
      const when = run.started_utc ? new Date(run.started_utc * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '';
      const option = el('option', `${when} · ${s.robots ?? '?'} robots, ${s.active ?? '?'} moving, every ${s.interval ?? '?'} s`, select);
      option.value = run.run_id;
    }
    const wanted = new URLSearchParams(location.search).get('run');
    const id = runs.some(run => run.run_id === wanted) ? wanted : runs[0].run_id;
    select.value = id;
    select.addEventListener('change', () => choose(select.value));
    choose(id);
  } catch (error) { empty($('cp-charts'), 'Could not load runs', error.message); }
}
let resizeTimer;
window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(render, 150); });
start();
