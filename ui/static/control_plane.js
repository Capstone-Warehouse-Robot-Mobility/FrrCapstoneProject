'use strict';
// Graphs for one run. Every value comes from the server; null always means "not measured".
const $ = id => document.getElementById(id);
const SVG = 'http://www.w3.org/2000/svg';
const COLORS = {route: '#2a78d6', fdb: '#eb6834', advertised: '#1baf7a', neutral: '#898781',
  bgpd: '#2a78d6', zebra: '#eb6834', dplane: '#1baf7a', bad: '#d03b3b'};
const rt2StoredOn = localStorage.getItem('rt2FilterOn');
const rt2StoredSince = localStorage.getItem('rt2Since');
const state = {run: null, data: null, curve: [], charts: [], loading: false, showUntrusted: false,
  rt2FilterOn: rt2StoredOn === null ? true : rt2StoredOn === '1',
  rt2Since: rt2StoredSince === null || rt2StoredSince === '' ? Math.floor(new Date().setHours(0, 0, 0, 0) / 1000) : Number(rt2StoredSince)};
if (rt2StoredOn === null || rt2StoredSince === null) persistRt2Filter();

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
function localInput(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
function parseLocalInput(value) {
  return value ? Math.floor(new Date(value).getTime() / 1000) : null;
}
function persistRt2Filter() {
  localStorage.setItem('rt2FilterOn', state.rt2FilterOn ? '1' : '');
  localStorage.setItem('rt2Since', state.rt2Since === null ? '' : String(state.rt2Since));
}

async function api(url) {
  const response = await fetch(url, {cache: 'no-store'});
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `Request failed (${response.status})`);
  return body;
}

// A card always has the same parts: question, optional headline, chart, three-line caption.
let chartTarget = null;
function card(spec) {
  const root = el('section', null, chartTarget || $('cp-charts'), 'cp-card');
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

function scatterByRobots(body, points, spec) {
  // One dot per run against moving robots; hollow dots failed a trust check.
  const robots = p => finite(p.active) ? p.active : p.robots;
  legend(body, spec.series.map(item => ({name: item.name, color: item.color, mark: 'dot'})));
  const plot = el('div', null, body, 'cp-plot');
  const width = Math.max(320, plot.clientWidth || 900), height = spec.height || 280;
  const box = {left: 58, right: width - 18, top: 30, bottom: height - 44};
  const root = svg('svg', {viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': spec.label}, plot);
  const maxX = niceMax(Math.max(...points.map(p => robots(p) || 0)) * 1.08);
  const maxY = niceMax(Math.max(...points.flatMap(p => spec.series.map(item => item.value(p)).filter(finite))) * 1.08);
  const X = v => box.left + v / maxX * (box.right - box.left), Y = v => box.bottom - v / maxY * (box.bottom - box.top);
  for (const v of ticks(maxY, 4)) {
    svg('line', {x1: box.left, x2: box.right, y1: Y(v), y2: Y(v), stroke: v ? 'var(--cp-grid)' : 'var(--cp-axis)'}, root);
    svg('text', {x: box.left - 8, y: Y(v) + 4, 'text-anchor': 'end'}, root, compact(v));
  }
  for (const v of ticks(maxX, 6)) svg('text', {x: X(v), y: box.bottom + 18, 'text-anchor': 'middle'}, root, number(v));
  svg('text', {x: 0, y: 14, class: 'title'}, root, spec.yTitle);
  svg('text', {x: (box.left + box.right) / 2, y: height - 7, 'text-anchor': 'middle', class: 'title'}, root, 'Moving robots');
  const tip = el('div', null, plot, 'cp-tip');
  tip.hidden = true;
  const dot = (point, item) => {
    const value = item.value(point);
    if (!finite(value)) return;
    const selected = point.run_id === state.run;
    const mark = svg('circle', {cx: X(robots(point)), cy: Y(value), r: selected ? 7 : 5,
      fill: point.valid ? item.color : 'var(--cp-surface)', stroke: point.valid ? (selected ? '#0b0b0b' : 'var(--cp-surface)') : item.color, 'stroke-width': 2}, root);
    mark.addEventListener('pointerenter', () => {
      tip.hidden = false; tip.replaceChildren();
      el('b', `${point.robots} robots, ${point.active ?? '?'} moving`, tip);
      for (const [label, text] of [['Rate', `${number(point.moves_per_second)} moves/s`], [item.name, `${number(value)}${item.unit || ''}`], ...spec.rows(point), ['Trusted', point.valid ? 'yes' : 'no']]) {
        const line = el('div', null, tip); el('span', label, line); el('em', text, line);
      }
      const scale = plot.clientWidth / width, left = X(robots(point)) * scale;
      tip.style.left = `${left + tip.offsetWidth + 22 > plot.clientWidth ? left - tip.offsetWidth - 12 : left + 12}px`;
      tip.style.top = `${Math.max(0, Y(value) * scale - 30)}px`;
    });
    mark.addEventListener('pointerleave', () => { tip.hidden = true; });
  };
  for (const point of [...points].sort((a, b) => (a.run_id === state.run) - (b.run_id === state.run))) {
    for (const item of spec.series) dot(point, item);
  }
}
function renderAdsPerMove() {
  const since = state.rt2FilterOn && state.rt2Since ? state.rt2Since : null;
  const visible = since === null ? state.curve : state.curve.filter(p => (p.started_utc || 0) >= since);
  // Exact counts from BMP route mirroring; runs without it are not shown.
  const every = visible.filter(p => p.mirror && finite(p.mirror_ads_per_move));
  const trusted = every.filter(p => p.valid);
  const points = state.showUntrusted ? every : trusted;
  const robots = p => finite(p.active) ? p.active : p.robots;
  const c = card({title: '1. RT-2 updates per move as robots scale', question: 'Does each robot move generate more and more route updates, and cost bgpd more CPU, as you move more robots?',
    headline: trusted.length ? `${trusted.length} trusted runs, up to ${number(Math.max(...trusted.map(p => robots(p) || 0)))} moving robots` : null,
    measures: 'RT-2 routes every router received (BMP route mirroring, every message, nothing merged) divided by completed moves, and bgpd CPU time summed over all routers per move. Each dot is one run.',
    matters: 'If updates per move climb with robot count, each move is becoming more expensive, not just more frequent. If CPU per move climbs while updates stay flat, the cost is in processing, not in extra messages.',
    bad: 'An upward slope as robot count grows. A flat line means the cost per move is stable.'});
  const filterRow = el('div', null, c.body, 'cp-filter');
  const filterToggle = el('label', null, filterRow, 'cp-toggle');
  const filterCheck = el('input', null, filterToggle);
  filterCheck.type = 'checkbox'; filterCheck.checked = state.rt2FilterOn;
  filterToggle.append(document.createTextNode(' Only runs since'));
  const filterInput = el('input', null, filterRow);
  filterInput.type = 'datetime-local';
  filterInput.value = localInput(state.rt2Since);
  filterInput.disabled = !state.rt2FilterOn;
  filterCheck.addEventListener('change', () => {
    state.rt2FilterOn = filterCheck.checked;
    filterInput.disabled = !state.rt2FilterOn;
    persistRt2Filter();
    render();
  });
  filterInput.addEventListener('change', () => {
    state.rt2Since = parseLocalInput(filterInput.value);
    persistRt2Filter();
    render();
  });
  const untrusted = every.length - trusted.length;
  if (untrusted) {
    const toggle = el('label', null, c.body, 'cp-toggle');
    const box = el('input', null, toggle);
    box.type = 'checkbox'; box.checked = state.showUntrusted;
    box.addEventListener('change', () => { state.showUntrusted = box.checked; render(); });
    toggle.append(document.createTextNode(`Also show ${untrusted} untrusted runs (hollow)`));
  }
  if (!points.length) return empty(c.body, every.length ? 'No trusted runs yet' : 'No finished runs with BMP mirroring yet', every.length ? 'Tick the box above to see untrusted runs.' : 'Finish a run to see it here. Try a few robot counts to draw the curve.');
  const selected = every.find(p => p.run_id === state.run);
  if (selected && !selected.valid && !state.showUntrusted) el('p', 'The selected run is not plotted because it failed a trust check.', c.body, 'cp-question');
  scatterByRobots(c.body, points, {label: 'RT-2 updates per move against moving robot count, one dot per run',
    yTitle: 'RT-2 routes received / move',
    rows: p => [['Total routes received', number(p.mirror_ads)], ['UPDATE messages / move', number(p.mirror_messages_per_move)]],
    series: [{name: 'Advertisements / move', color: COLORS.route, value: p => p.mirror_ads_per_move},
             {name: 'Withdrawals / move', color: COLORS.fdb, value: p => p.mirror_withdrawals_per_move}]});
  const cpuPoints = points.filter(p => finite(p.bgpd_cpu_ms_per_move));
  if (cpuPoints.length) {
    el('h3', 'bgpd CPU per move', c.body).style.cssText = 'margin:10px 0 0;font-size:13px';
    scatterByRobots(c.body, cpuPoints, {label: 'bgpd CPU time per move against moving robot count, one dot per run', height: 220,
      yTitle: 'bgpd CPU ms / move (all routers)', rows: () => [],
      series: [{name: 'bgpd CPU / move', color: COLORS.bgpd, value: p => p.bgpd_cpu_ms_per_move, unit: ' ms'}]});
  }
  table(c.body, ['Run', 'Robots / moving', 'Ads / move', 'Withdrawals / move', 'UPDATEs / move', 'bgpd CPU ms / move', 'Trusted'],
    [...points].sort((a, b) => (robots(a) || 0) - (robots(b) || 0)).map(p => [p.run_id, `${p.robots} / ${p.active}`, number(p.mirror_ads_per_move), number(p.mirror_withdrawals_per_move),
      number(p.mirror_messages_per_move), number(p.bgpd_cpu_ms_per_move), p.valid ? 'Yes' : 'No']));
}
function renderMessages(data) {
  const rates = data.series.messages_per_second;
  const exact = rates && hasData(rates.rt2_advertisements);
  const lines = [];
  if (exact) {
    lines.push({name: 'RT-2 advertisements received / s', color: COLORS.route, values: rates.rt2_advertisements},
               {name: 'RT-2 withdrawals received / s', color: COLORS.fdb, values: rates.rt2_withdrawals});
  }
  if (rates && hasData(rates.live_updates)) lines.push({name: 'BGP UPDATE messages received / s', color: COLORS.neutral, values: rates.live_updates, dashed: exact});
  const c = card({title: '2. RT-2 messages during this run', question: 'How many route messages are flowing through the fabric as the run happens?',
    headline: lines.length ? `Peak ${number(peakOf(lines[0].values))} ${exact ? 'RT-2 advertisements' : 'UPDATE messages'} per second across all routers` : null,
    measures: exact
      ? 'RT-2 routes all routers received each second, by FRR’s own timestamp (BMP route mirroring). The dashed line counts whole UPDATE messages; one message can carry several routes.'
      : 'BGP UPDATE messages all routers received each second, counted live by the BMP capture. Exact RT-2 counts appear when the run finishes.',
    matters: 'This is the message load behind every move. It should rise and fall with the move rate below.',
    bad: 'Messages that keep coming after robots stop moving, or that grow faster than the move rate.'});
  if (!lines.length) return notMeasured(c.body, 'Message rate', 'Runs with deferred BMP decoding and route mirroring collect this.');
  linePlot(c.body, data, {label: 'Route messages per second over time', yTitle: 'Per second, all routers', lines});
  el('h3', 'Robot moves per second', c.body).style.cssText = 'margin:10px 0 0;font-size:13px';
  linePlot(c.body, data, {label: 'Robot moves per second over time', yTitle: 'Moves per second', height: 170,
    lines: [{name: 'Moves', color: COLORS.neutral, values: data.series.moves_per_second}]});
}
function renderCostPerMove(data) {
  const updates = data.series.updates_per_move, cpu = data.series.bgpd_cpu_ms_per_move;
  const c = card({title: '3. Cost per move during this run', question: 'Within this run, does each move get more expensive as time goes on?',
    headline: updates ? `Peak ${number(peakOf(updates.advertisements))} advertisements · ${number(peakOf(updates.withdrawals))} withdrawals received per move` : null,
    measures: 'For moves starting in each interval: RT-2 routes all routers received about that robot until its next move (BMP route mirroring), and bgpd CPU across all routers divided by the moves started.',
    matters: 'This is the per-run view behind graph 1: amplification shows up here as a rising line while the move rate stays steady.',
    bad: 'Lines rising while moves per second stays flat.'});
  if (!updates && !hasData(cpu)) return notMeasured(c.body, 'Per-move cost', 'Runs with BMP route mirroring (deferred BMP decoding) collect this.');
  if (updates) linePlot(c.body, data, {label: 'RT-2 routes received per move over time', yTitle: 'Received per move', lines: [
    {name: 'Advertisements / move', color: COLORS.route, values: updates.advertisements},
    {name: 'Withdrawals / move', color: COLORS.fdb, values: updates.withdrawals},
    {name: 'UPDATE messages / move', color: COLORS.neutral, values: updates.messages, dashed: true}]});
  else el('p', data.ended ? 'This run had no BMP route mirroring, so updates per move were not measured.'
    : 'Updates per move appear when the run finishes: mirrored messages are decoded after the run.', c.body, 'cp-question');
  if (hasData(cpu)) {
    el('h3', 'bgpd CPU per move (all routers)', c.body).style.cssText = 'margin:10px 0 0;font-size:13px';
    linePlot(c.body, data, {label: 'bgpd CPU per move over time', yTitle: 'CPU ms per move', unit: ' ms', height: 200,
      lines: [{name: 'bgpd CPU / move', color: COLORS.bgpd, values: cpu}]});
  }
}
function renderFdb(data) {
  const fdb = data.series.fdb_delay;
  const c = card({title: '5. FDB install delay', question: 'How long until remote leaves forward traffic to the robot’s new location?',
    headline: hasData(fdb) ? `Peak P95 ${number(peakOf(fdb))} ms` : null,
    measures: 'P95 time from a robot’s first ARP until each remote leaf’s kernel FDB pointed to its new leaf.',
    matters: 'Traffic follows the FDB, not the route table, so this is when the move really takes effect.',
    bad: 'A line climbing during the run as more robots move.'});
  if (!hasData(fdb)) return notMeasured(c.body, 'FDB delay', 'The BMP + FDB profile collects this.');
  linePlot(c.body, data, {label: 'FDB install delay over time', yTitle: 'P95 delay (ms)', unit: ' ms',
    lines: [{name: 'FDB at remote leaves', color: COLORS.fdb, values: fdb}]});
}
function renderCpu(data) {
  const cpu = data.series.cpu, wait = data.series.cpu_wait;
  const threadLines = source => [{name: 'bgpd main thread', color: COLORS.bgpd, values: source.lines.bgpd},
    {name: 'zebra main thread', color: COLORS.zebra, values: source.lines.zebra},
    {name: 'zebra_dplane thread', color: COLORS.dplane, values: source.lines.zebra_dplane}];
  const used = cpu ? (cpu.kind === 'thread' ? threadLines(cpu) : [{name: 'bgpd process', color: COLORS.bgpd, values: cpu.lines.bgpd},
    {name: 'zebra process', color: COLORS.zebra, values: cpu.lines.zebra}]) : [];
  const waiting = wait ? threadLines(wait) : [];
  const busiest = used.filter(l => hasData(l.values)).sort((a, b) => peakOf(b.values) - peakOf(a.values))[0];
  const starved = waiting.filter(l => hasData(l.values)).sort((a, b) => peakOf(b.values) - peakOf(a.values))[0];
  const parts = [];
  if (busiest) parts.push(`Busiest: ${busiest.name}, peak ${number(peakOf(busiest.values))}%`);
  if (starved) parts.push(`longest wait: ${starved.name}, peak ${number(peakOf(starved.values))}%`);
  const c = card({title: '4. CPU used vs waiting for CPU', question: 'Are the routing daemons busy, or is the machine starving them?',
    headline: parts.join(' · ') || null,
    measures: 'Top: CPU each FRR thread used, on its busiest router (100% = one full core). Bottom: share of time the same thread was ready to run but had no free core (kernel scheduler wait).',
    matters: 'High use with low wait means FRR is doing more work: a real control-plane cost. Low use with high wait means the laptop is the limit, not FRR.',
    bad: 'A thread pinned near 100% used, or waiting climbing as robots increase. Waiting means results at that load say more about this machine than about FRR.'});
  if (!cpu) return notMeasured(c.body, 'Daemon CPU', lighterProfile);
  if (cpu.kind === 'process') el('p', 'This older run recorded whole-process CPU only, so a saturated thread could be hidden.', c.body, 'cp-question');
  if (hasData(data.series.host_cpu)) used.push({name: 'Whole host, all cores', color: COLORS.neutral, values: data.series.host_cpu, dashed: true});
  el('h3', 'CPU used', c.body).style.cssText = 'margin:10px 0 0;font-size:13px';
  linePlot(c.body, data, {label: 'CPU used by thread over time', yTitle: 'CPU used (%)', unit: '%', max: 100, lines: used, bridge: 3});
  el('h3', 'Waiting for a CPU', c.body).style.cssText = 'margin:10px 0 0;font-size:13px';
  if (!wait) return el('p', 'Scheduler wait was not recorded for this run; runs from now on collect it.', c.body, 'cp-question');
  linePlot(c.body, data, {label: 'Time waiting for a CPU by thread over time', yTitle: 'Waiting (% of time)', unit: '%', height: 200, lines: waiting, bridge: 3});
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
  chartTarget = charts;
  renderAdsPerMove();
  if (!data.time || !data.time.length) {
    empty(charts, data.ended ? 'This run never started moving robots' : 'Waiting for robots to start moving', data.ended ? 'It stopped during setup, so there is no workload to graph. Check the test log.' : 'Graphs appear once the workload begins.');
    chartTarget = null;
    return;
  }
  renderMessages(data); renderCostPerMove(data); renderCpu(data); renderFdb(data);
  chartTarget = null;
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
    // Each refresh rebuilds this run's graphs on the server; keep that off the routers' CPU.
    if (!data.ended) setTimeout(load, 15000);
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
