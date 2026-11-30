(() => {
  const $ = (id) => document.getElementById(id);
  const NS = 'http://www.w3.org/2000/svg';
  const fmt = (v, d = 0) => (v == null || Number.isNaN(v)) ? '—' : Number(v).toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d});
  let runs = [], state = {}, selectedRun = null, selectedCheck = 0;

  function el(name, attrs = {}, parent, content) {
    const n = document.createElementNS(NS, name);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (content != null) n.textContent = content;
    if (parent) parent.appendChild(n);
    return n;
  }
  const tipBox = document.createElement('div'); tipBox.className = 'chart-tip'; tipBox.hidden = true; document.body.append(tipBox);
  function tip(node, text) { node.setAttribute('data-tip', text); node.setAttribute('aria-label', text); return node; }
  // A transparent shape that is easier to hover than the mark it covers.
  const hit = (svg, attrs, text) => tip(el(attrs.r ? 'circle' : 'rect', {class: 'hitarea', ...attrs}, svg), text);
  document.addEventListener('mousemove', (e) => {
    const t = e.target.closest && e.target.closest('[data-tip]');
    if (!t) { tipBox.hidden = true; return; }
    tipBox.textContent = t.getAttribute('data-tip'); tipBox.hidden = false;
    const w = tipBox.offsetWidth, h = tipBox.offsetHeight;
    tipBox.style.left = Math.min(window.innerWidth - w - 8, e.clientX + 14) + 'px';
    tipBox.style.top = (e.clientY + h + 22 > window.innerHeight ? e.clientY - h - 12 : e.clientY + 16) + 'px';
  });
  document.addEventListener('scroll', () => { tipBox.hidden = true; }, true);
  // Fetch JSON, or null when the answer has not changed since last time (so charts are not redrawn under the mouse).
  const lastText = {};
  async function fetchChanged(url) {
    const text = await (await fetch(url)).text();
    if (lastText[url] === text) return null;
    lastText[url] = text; tipBox.hidden = true; return JSON.parse(text);
  }
  // Charts in a two- or three-column layout get a narrower canvas, so their text stays readable.
  const widthFor = (box, wide = 860) => box.closest('.three-col') ? 440 : box.closest('.two-col') ? 560 : wide;
  const order = (routers) => [...routers].sort((a, b) => (a.startsWith('spine') ? 0 : 1) - (b.startsWith('spine') ? 0 : 1) || a.localeCompare(b, 'en', {numeric: true}));

  // Spines on the top row, leaves on the bottom row, every leaf linked to every spine.
  function fabric(check) {
    const box = $('fabric'); box.replaceChildren();
    const routers = order(check.routers), spines = routers.filter((r) => r.startsWith('spine')), leaves = routers.filter((r) => !r.startsWith('spine'));
    const W = 860, H = 250, h = 52, w = Math.min(128, W / (Math.max(check.routers.length - 1, 1) + 1) - 10);
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const xs = (list, i) => W / (list.length + 1) * (i + 1);
    spines.forEach((s, i) => leaves.forEach((l, j) => el('line', {class: 'link', x1: xs(spines, i), y1: 30 + h, x2: xs(leaves, j), y2: 160}, svg)));
    const draw = (name, x, y) => {
      const wrong = check.per_router[name] || 0;
      const g = el('g', {class: 'node' + (wrong ? ' bad' : '') + (check.on.includes(name) ? ' trig' : '')}, svg);
      el('rect', {x: x - w / 2, y, width: w, height: h, rx: 8}, g);
      const tight = w < 90;
      el('text', {class: 'name', x, y: y + 22, 'text-anchor': 'middle'}, g, tight ? name.replace('spine', 'S').replace('leaf', 'L') : name);
      el('text', {class: 'count' + (wrong ? '' : ' ok'), x, y: y + 41, 'text-anchor': 'middle'}, g, wrong ? (tight ? short(wrong) : fmt(wrong) + ' wrong') : (tight ? '✓' : 'correct'));
      tip(g, wrong ? `${name}: ${fmt(wrong)} wrong entries` : `${name}: every route correct`);
    };
    spines.forEach((s, i) => draw(s, xs(spines, i), 30));
    leaves.forEach((l, i) => draw(l, xs(leaves, i), 160));
  }

  function fact(label, value) {
    const d = document.createElement('div'), s = document.createElement('span'), b = document.createElement('strong');
    s.textContent = label; b.textContent = value; d.append(s, b); return d;
  }

  function example(kind, e) {
    const li = document.createElement('li');
    const where = e.router || 'fabric', host = e.ip || e.mac || ('robot ' + e.host);
    let detail = '';
    if (e.paths) detail = 'holds a route via ' + [...new Set(e.paths.map((p) => p.nexthop))].join(' and ');
    else if (e.nexthops) detail = 'next hops ' + e.nexthops.join(' and ');
    else if (e.rib) detail = 'routing table next hops ' + [].concat(e.rib).join(' and ');
    li.textContent = `${host} lives on ${e.home || '?'}. ${where} ${detail || 'is wrong'}. `;
    const small = document.createElement('small'); small.textContent = (state.problem_text || {})[kind] || kind.replace(/_/g, ' ');
    li.append(small); return li;
  }

  function render() {
    const run = runs.find((r) => r.run_id === selectedRun);
    const list = $('checks'); list.replaceChildren();
    if (!run) { $('check-title').textContent = 'No fault runs yet'; $('summary').textContent = 'Start one on the right.'; return; }
    $('run-description').textContent = `${fmt(run.hosts)} robots · ${run.spines || '?'} spines · ${run.checks.length} check${run.checks.length === 1 ? '' : 's'}`;
    if (selectedCheck >= run.checks.length) selectedCheck = 0;
    run.checks.forEach((c, i) => {
      const b = document.createElement('button'); b.type = 'button'; b.setAttribute('aria-pressed', i === selectedCheck);
      const pip = document.createElement('i'); pip.className = 'pip' + (c.problems ? ' bad' : '');
      b.append(pip, `${i + 1}. ${c.label}`); b.addEventListener('click', () => { selectedCheck = i; render(); }); list.append(b);
    });
    const c = run.checks[selectedCheck];
    $('check-title').textContent = c.label;
    $('check-command').textContent = c.command && c.command !== 'none' ? `Command: ${c.command}` + (c.on.length ? `  ·  on ${c.on.join(', ')}` : '') : 'No command: a plain move.';
    const wrongRouters = Object.keys(c.per_router).filter((r) => c.per_router[r]);
    const v = $('verdict'); v.className = 'verdict ' + (c.problems ? 'bad' : 'ok'); v.textContent = c.problems ? 'WRONG ROUTES LEFT' : 'CLEAN';
    $('summary').textContent = c.problems
      ? `${fmt(c.problems)} wrong entries on ${wrongRouters.length} of ${c.routers.length} routers` + (c.has_later ? ', still there 45 s after settling.' : '.')
      : `All ${c.routers.length} routers right for all ${fmt(c.hosts)} robots.`;
    fabric(c);
    $('facts').replaceChildren(
      fact('Robots moved', fmt(c.hosts)),
      fact('Fault applied at', c.fault_at_s == null ? '—' : fmt(c.fault_at_s, 1) + ' s'),
      fact('Kernel correct after', c.kernel_correct_s == null ? '—' : fmt(c.kernel_correct_s, 1) + ' s'),
      fact('Sessions dropped', fmt(c.session_drops)));
    const kinds = Object.keys(c.counts), routers = order(c.routers);
    $('problem-panel').hidden = !kinds.length;
    if (!kinds.length) return;
    const head = $('problem-table').tHead, body = $('problem-table').tBodies[0]; head.replaceChildren(); body.replaceChildren();
    const hr = head.insertRow(); ['Problem', ...routers].forEach((t) => { const th = document.createElement('th'); th.textContent = t; hr.append(th); });
    kinds.forEach((k) => {
      const tr = body.insertRow(); tr.insertCell().textContent = (state.problem_text || {})[k] || k.replace(/_/g, ' ');
      routers.forEach((r) => { const n = c.counts[k][r] || 0, td = tr.insertCell(); td.textContent = n ? fmt(n) : '0'; if (!n) td.className = 'zero'; });
    });
    const ex = $('examples'); ex.replaceChildren();
    kinds.forEach((k) => (c.examples[k] || []).slice(0, 1).forEach((e) => ex.append(example(k, e))));
  }

  function faultNote() {
    const f = (state.faults || []).find((x) => x.id === $('f-fault').value);
    $('fault-command').textContent = f ? (f.command === 'none' ? 'Baseline: nothing done to bgpd.' : f.command) : '';
  }


  // ---- spine scaling: one metric against the number of spines, with a "proportional" reference line
  const METRICS = [
    {id: 'updates', label: 'UPDATE messages', unit: '', d: 0, note: 'BGP UPDATE messages received by all routers during the move'},
    {id: 'paths_per_leaf', label: 'Route copies held by a leaf', unit: '', d: 0, note: 'EVPN routes one leaf holds, counting the copy from every spine'},
    {id: 'bgpd_cpu_s', label: 'bgpd CPU', unit: ' s', d: 1, note: 'bgpd CPU seconds, all routers added'},
    {id: 'converge_s', label: 'Time to converge', unit: ' s', d: 1, note: 'seconds until every leaf\'s kernel is right'}];
  let spineData = {}, spineRoutes = {}, spineMetric = 'updates';

  function spineRender() {
    const sizes = Object.keys(spineData).sort((a, b) => a - b);
    if (!sizes.length) return;
    const sel = $('spine-hosts'), prev = sel.value;
    sel.replaceChildren(...sizes.map((h) => new Option(fmt(+h), h))); sel.value = sizes.includes(prev) ? prev : (sizes.includes('4000') ? '4000' : sizes[sizes.length - 1]);
    $('spine-picker').hidden = sizes.length < 2;
    $('spine-size-note').textContent = `${fmt(+sel.value)} robots, each moving once, no fault.`;
    // The packing and wait-timer sections were measured at 4,000 robots only.
    ['pack-wrap', 'mrai-wrap'].forEach((id) => { $(id).dataset.size = sel.value === '4000' ? 'ok' : 'other'; });
    applySizeFilter();
    const rows = spineData[sel.value], m = METRICS.find((x) => x.id === spineMetric);
    const pick = $('spine-metrics'); pick.replaceChildren(...METRICS.map((x) => {
      const b = document.createElement('button'); b.type = 'button'; b.textContent = x.label; b.setAttribute('aria-pressed', x.id === spineMetric);
      b.addEventListener('click', () => { spineMetric = x.id; spineRender(); }); return b; }));
    const first = rows[0], last = rows[rows.length - 1], prop = (r) => first[m.id] * r.spines / first.spines;
    const grew = last[m.id] / first[m.id], spinesGrew = last.spines / first.spines;
    $('spine-summary').textContent = `${fmt(spinesGrew, 0)}× the spines → ${fmt(grew, grew < 10 ? 1 : 0)}× the ${m.label.startsWith('UPDATE') ? m.label : m.label.toLowerCase()}`
      + (grew > spinesGrew * 1.15 ? ' (faster than the spines)' : grew < spinesGrew * 0.85 ? ' (slower than the spines)' : ' (in step)');
    const box = $('spine-chart'); box.replaceChildren();
    const W = 860, H = 380, L = 78, R = 30, T = 30, B = 56, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    el('text', {x: 4, y: 16}, svg, m.note);
    const maxS = last.spines, maxV = Math.max(...rows.map((r) => Math.max(r[m.id], prop(r)))) * 1.12;
    const x = (s) => L + (W - L - R) * s / maxS, y = (v) => T + (H - T - B) * (1 - v / maxV);
    for (let i = 0; i <= 4; i++) { const v = maxV * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 3, 'text-anchor': 'end'}, svg, fmt(v, v < 20 ? 1 : 0)); }
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    rows.forEach((r) => el('text', {x: x(r.spines), y: H - B + 22, 'text-anchor': 'middle'}, svg, r.spines));
    el('text', {x: (L + W - R) / 2, y: H - 6, 'text-anchor': 'middle'}, svg, 'number of spines');
    el('polyline', {class: 'prop', points: rows.map((r) => `${x(r.spines)},${y(prop(r))}`).join(' ')}, svg);
    el('polyline', {class: 'meas', points: rows.map((r) => `${x(r.spines)},${y(r[m.id])}`).join(' ')}, svg);
    const split = $('spine-routes-wrap') ? spineRoutes[sel.value] || [] : [];
    if (split.length >= 2) pairBars('spine-routes', split.map((r) => ({label: `${r.spines} spine${r.spines === 1 ? '' : 's'}`, a: r.adverts, b: r.withdrawals})), {ytitle: 'routes per robot move', digits: 0, names: ['advertisements', 'withdrawals']});
    if (split.length >= 2) { const f = split[0], l = split[split.length - 1], per = (r) => (r.adverts + r.withdrawals) / r.messages;
      $('spine-routes-note').textContent = `Routes grow in step with the spines (${fmt(l.adverts / f.adverts, 0)} times for ${fmt(l.spines / f.spines, 0)} times the spines). Messages grow faster because each one carries fewer routes: about ${fmt(per(f))} routes per UPDATE at ${f.spines} spine${f.spines === 1 ? '' : 's'}, about ${fmt(per(l))} at ${l.spines}.`; }
    rows.forEach((r) => {
      el('circle', {class: 'pt', cx: x(r.spines), cy: y(r[m.id]), r: 6.5}, svg);
      hit(svg, {cx: x(r.spines), cy: y(r[m.id]), r: 18}, `${r.spines} spine${r.spines === 1 ? '' : 's'}: ${fmt(r[m.id], m.d)}${m.unit} (${r.runs} run${r.runs === 1 ? '' : 's'}); in step with the spines it would be ${fmt(prop(r), m.d)}${m.unit}`);
      el('text', {class: 'val', x: x(r.spines), y: y(r[m.id]) - 13, 'text-anchor': r === last ? 'end' : 'middle'}, svg, fmt(r[m.id], m.d) + m.unit);
    });
    const head = $('spine-table').tHead, body = $('spine-table').tBodies[0]; head.replaceChildren(); body.replaceChildren();
    const hr = head.insertRow(); ['Spines', 'Runs', ...METRICS.map((x) => x.label), 'UPDATEs vs fewest spines'].forEach((t) => { const th = document.createElement('th'); th.textContent = t; hr.append(th); });
    rows.forEach((r) => { const tr = body.insertRow(); [r.spines, r.runs, ...METRICS.map((x) => fmt(r[x.id], x.d) + x.unit), '×' + fmt(r.updates / first.updates, 1)].forEach((v) => { tr.insertCell().textContent = v; }); });
  }
  // A section stays hidden while it has no data (data-has) or belongs to another robot count (data-size).
  function applySizeFilter() { ['pack-wrap', 'mrai-wrap'].forEach((id) => { const n = $(id); n.hidden = n.dataset.size === 'other' || n.dataset.has === 'no'; }); }
  async function spineRefresh() {
    try { const o = await fetchChanged('/bgp-faults/spine-scaling'); if (!o) return; spineData = o.sizes || {}; spineRoutes = o.routes || {}; spineRender(); } catch (err) { /* keep the last picture */ }
  }


  // ---- overview across all saved runs
  // Rows of "hits out of tries": a grey track as long as the tries, an orange part for the tries that went wrong.
  function tryBars(id, rows, name) {
    const box = $(id); box.replaceChildren(); if (!rows.length) return;
    const W = 860, rowH = 38, L = 360, R = 110, H = rows.length * rowH + 6, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const most = Math.max(...rows.map((r) => r.tries)), unit = (W - L - R) / most;
    rows.forEach((r, i) => {
      const y = i * rowH + 5;
      el('text', {class: 'lab', x: L - 12, y: y + 17, 'text-anchor': 'end'}, svg, name(r));
      el('rect', {class: 'track', x: L, y, width: r.tries * unit, height: 24, rx: 5}, svg);
      if (r.hits) el('rect', {class: 'hit', x: L, y, width: r.hits * unit, height: 24, rx: 5}, svg);
      el('text', {class: 'num', x: L + r.tries * unit + 10, y: y + 17}, svg, `${r.hits} / ${r.tries}`);
      hit(svg, {x: 0, y: y - 4, width: W, height: rowH}, `${name(r)}: ${r.hits} of ${r.tries} ${r.tries === 1 ? 'try' : 'tries'} ended with wrong routes` + (r.worst ? `; the worst left ${fmt(r.worst)} wrong entries` : ''));
    });
  }
  function stallChart(rows) {
    const box = $('ov-stall'); box.replaceChildren(); if (!rows.length) return;
    const bySize = {}; rows.forEach((r) => { (bySize[r.hosts] = bySize[r.hosts] || []).push(r.held_s); });
    const pts = Object.keys(bySize).map(Number).sort((a, b) => a - b).map((h) => ({hosts: h, max: Math.max(...bySize[h]), min: Math.min(...bySize[h]), n: bySize[h].length}));
    const W = widthFor(box), H = 300, L = 56, R = 30, T = 26, B = 50, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const maxX = pts[pts.length - 1].hosts, maxY = Math.max(...pts.map((p) => p.max)) * 1.25;
    const x = (v) => L + (W - L - R) * v / maxX, y = (v) => T + (H - T - B) * (1 - v / maxY);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 6, y: y(v) + 3, 'text-anchor': 'end'}, svg, fmt(v, 1)); }
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    el('polyline', {class: 'line', points: pts.map((p) => `${x(p.hosts)},${y(p.max)}`).join(' ')}, svg);
    pts.forEach((p) => {
      el('circle', {class: 'pt', cx: x(p.hosts), cy: y(p.max), r: 5}, svg);
      hit(svg, {cx: x(p.hosts), cy: y(p.max), r: 18}, `${fmt(p.hosts)} robots: bgpd held for ${p.n > 1 && p.min !== p.max ? fmt(p.min, 1) + ' to ' : ''}${fmt(p.max, 1)} s by one show command (${p.n} run${p.n === 1 ? '' : 's'})`);
      el('text', {class: 'num', x: x(p.hosts), y: y(p.max) - 9, 'text-anchor': p.hosts === maxX ? 'end' : 'middle'}, svg, (p.n > 1 && p.min !== p.max ? fmt(p.min, 1) + ' to ' : '') + fmt(p.max, 1) + ' s');
      el('text', {x: x(p.hosts), y: H - B + 20, 'text-anchor': p.hosts === maxX ? 'end' : 'middle'}, svg, fmt(p.hosts));
    });
    el('text', {x: (L + W - R) / 2, y: H - 6, 'text-anchor': 'middle'}, svg, 'number of robots');
  }
  async function overviewRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/overview'); } catch (err) { return; } if (!o) return;
    if (!(o.faults || []).length) return;
    const wrong = o.faults.filter((f) => f.hits), clean = o.faults.filter((f) => !f.hits);
    tryBars('ov-faults', wrong, (r) => r.label.length > 44 ? r.label.slice(0, 43) + '…' : r.label);
    $('ov-clean').textContent = clean.length ? `Always clean (${clean.reduce((n, f) => n + f.tries, 0)} tries): ` + clean.map((f) => f.label.charAt(0).toLowerCase() + f.label.slice(1)).join(' · ') : '';
    tryBars('ov-hosts', o.softin_by_hosts, (r) => fmt(r.hosts) + ' robots');
    stallChart(o.stalls || []);
    const box = $('ov-split'); box.replaceChildren();
    const s = (o.splits || [])[0];
    const tile = (big, small) => { const d = document.createElement('div'), b = document.createElement('strong'), t = document.createElement('span'); b.textContent = big; t.textContent = small; d.append(b, t); return d; };
    if (s) box.append(tile(`${fmt(s.split_routes)} / ${fmt(s.routes)}`, 'routes split'), tile(fmt(s.median_s, 2) + ' s', 'median'), tile(fmt(s.max_s, 2) + ' s', 'longest'));
    else box.append(tile('—', 'no split-route run saved'));
  }


  // ---- shared chart helpers for the scaling tabs
  // Lines over a numeric x. series: [{key, label, cls}], ref: optional {value, label} horizontal line.
  function lineChart(id, rows, xKey, series, opt = {}) {
    const box = $(id); box.replaceChildren(); if (!rows.length) return;
    const W = widthFor(box), H = W < 600 ? 330 : 360, L = 70, R = 30, T = 34, B = 56, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const has = (r, s) => r[s.key] != null && !Number.isNaN(r[s.key]);
    const maxX = Math.max(...rows.map((r) => r[xKey]));
    const maxY = opt.maxY || Math.max(opt.ref ? opt.ref.value : 0, ...rows.flatMap((r) => series.filter((s) => has(r, s)).map((s) => r[s.key]))) * 1.18 || 1;
    const d = opt.digits == null ? 1 : opt.digits, unit = opt.unit || '';
    const x = (v) => L + (W - L - R) * v / (maxX || 1), y = (v) => T + (H - T - B) * (1 - v / maxY);
    if (opt.ytitle) el('text', {x: 4, y: 16}, svg, opt.ytitle);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 4, 'text-anchor': 'end'}, svg, (v >= 1e4 ? short(v) : fmt(v, maxY < 20 ? 1 : 0)) + unit); }
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    // Skip an x label that would collide with the one to its right (every point keeps its tooltip).
    let lastX = Infinity; const shown = new Set();
    [...rows].sort((a, b) => b[xKey] - a[xKey]).forEach((r) => {
      const px = x(r[xKey]); if (lastX - px < 52) return;
      lastX = px; shown.add(r[xKey]);
      el('text', {x: px, y: H - B + 22, 'text-anchor': r[xKey] === maxX ? 'end' : px <= L + 1 ? 'start' : 'middle'}, svg, fmt(r[xKey], opt.xdigits || 0));
    });
    el('text', {x: (L + W - R) / 2, y: H - 6, 'text-anchor': 'middle'}, svg, opt.xtitle || '');
    if (opt.ref) { el('line', {class: 'ref', x1: L, x2: W - R, y1: y(opt.ref.value), y2: y(opt.ref.value)}, svg); el('text', {x: W - R, y: y(opt.ref.value) - 7, 'text-anchor': 'end'}, svg, opt.ref.label); }
    const labelled = opt.labelAll ? series.map((_, k) => k) : [opt.labelSeries == null ? series.length - 1 : opt.labelSeries];
    series.forEach((s, k) => {
      const pts = rows.filter((r) => has(r, s));
      if (pts.length > 1) el('polyline', {class: s.cls || 's' + k, points: pts.map((r) => `${x(r[xKey])},${y(r[s.key])}`).join(' ')}, svg);
      pts.forEach((r) => {
        const cx = x(r[xKey]), cy = y(r[s.key]);
        el('circle', {class: (s.cls || 's' + k).replace('s', 'p'), cx, cy, r: 6}, svg);
        if (shown.has(r[xKey]) && labelled.includes(k)) {
          // With several labelled series, the lower value at an x goes under its point.
          const others = series.filter((o, j) => j !== k && labelled.includes(j) && has(r, o)).map((o) => r[o.key]);
          const below = others.some((v) => v > r[s.key]) && cy < y(0) - 22;
          const anchor = r[xKey] === maxX ? 'end' : cx <= L + 1 ? 'start' : 'middle';
          el('text', {class: 'val', x: cx, y: below ? cy + 22 : cy - 12, 'text-anchor': anchor}, svg, fmt(r[s.key], d) + unit);
        }
      });
    });
    // Hover targets last, so they sit above every line and label.
    rows.forEach((r) => series.forEach((s) => { if (has(r, s))
      hit(svg, {cx: x(r[xKey]), cy: y(r[s.key]), r: 16}, r[s.key + '_tip'] || `${fmt(r[xKey], opt.xdigits || 0)} ${opt.xunit || ''}: ${s.label} ${fmt(r[s.key], d)}${unit}`); }));
  }
  // Pairs of bars per group. groups: [{label, a, b}]
  function pairBars(id, groups, opt = {}) {
    const box = $(id); box.replaceChildren(); if (!groups.length) return;
    const W = widthFor(box), H = 340, L = 70, R = 20, T = 30, B = 62, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const maxY = Math.max(...groups.flatMap((g) => [g.a, g.b])) * 1.18 || 1, y = (v) => T + (H - T - B) * (1 - v / maxY);
    const gw = (W - L - R) / groups.length, bw = Math.min(70, gw / 2 - 14), d = opt.digits == null ? 1 : opt.digits;
    if (opt.ytitle) el('text', {x: 4, y: 16}, svg, opt.ytitle);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 4, 'text-anchor': 'end'}, svg, v >= 1e4 ? short(v) : fmt(v, maxY < 20 ? 1 : 0)); }
    groups.forEach((g, i) => {
      const cx = L + gw * i + gw / 2;
      [['b0', g.a, cx - bw - 2], ['b1', g.b, cx + 2]].forEach(([cls, v, bx]) => {
        el('rect', {class: cls, x: bx, y: y(v), width: bw, height: Math.max(1, y(0) - y(v)), rx: 4}, svg);
        el('text', {class: 'val', x: bx + bw / 2, y: y(v) - 7, 'text-anchor': 'middle'}, svg, fmt(v, d));
      });
      String(g.label).split('\n').forEach((line, k) => el('text', {class: 'lab', x: cx, y: H - B + 20 + k * 17, 'text-anchor': 'middle'}, svg, line));
      const [na, nb] = opt.names || ['first', 'second'], u = opt.unit || '';
      hit(svg, {x: cx - gw / 2, y: T - 10, width: gw, height: H - T - B + 10}, g.tip || `${String(g.label).replace('\n', ' ')}: ${na} ${fmt(g.a, d)}${u}, ${nb} ${fmt(g.b, d)}${u}`
        + (opt.pct && g.a ? ` (${g.b >= g.a ? '+' : ''}${fmt(100 * (g.b / g.a - 1))}% with ${nb})` : ''));
    });
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    if (opt.xtitle) el('text', {x: (L + W - R) / 2, y: H - 4, 'text-anchor': 'middle'}, svg, opt.xtitle);
  }

  // One bar per group, value labelled on top. rows: [{label, v}]
  function bars(id, rows, opt = {}) {
    const box = $(id); box.replaceChildren(); if (!rows.length) return;
    const W = widthFor(box), H = 330, L = 70, R = 20, T = 30, B = 62, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const maxY = (opt.max || Math.max(...rows.map((r) => r.v)) * 1.18) || 1, y = (v) => T + (H - T - B) * (1 - v / maxY);
    const gw = (W - L - R) / rows.length, bw = Math.min(80, gw - 24), unit = opt.unit || '', d = opt.digits || 0;
    if (opt.ytitle) el('text', {x: 4, y: 16}, svg, opt.ytitle);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 4, 'text-anchor': 'end'}, svg, (v >= 1e4 ? short(v) : fmt(v)) + unit); }
    rows.forEach((r, i) => {
      const cx = L + gw * i + gw / 2;
      el('rect', {class: r.cls || 'b0', x: cx - bw / 2, y: y(r.v), width: bw, height: Math.max(2, y(0) - y(r.v)), rx: 4}, svg);
      el('text', {class: 'val', x: cx, y: y(r.v) - 8, 'text-anchor': 'middle'}, svg, fmt(r.v, d) + unit);
      String(r.label).split('\n').forEach((line, k) => el('text', {class: 'lab', x: cx, y: H - B + 20 + k * 16, 'text-anchor': 'middle'}, svg, line));
      hit(svg, {x: cx - gw / 2, y: T - 10, width: gw, height: H - T - B + 10}, r.title || `${String(r.label).replace('\n', ', ')}: ${fmt(r.v, d)}${unit}`);
    });
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    if (opt.xtitle) el('text', {x: (L + W - R) / 2, y: H - 4, 'text-anchor': 'middle'}, svg, opt.xtitle);
  }

  async function robotsRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/robot-traffic'); } catch (err) { return; } if (!o) return;
    const routes = (o.sizes || []).filter((r) => r.adverts != null), msgs = (o.sizes || []).filter((r) => r.updates != null);
    if (routes.length) {
      bars('robot-routes', routes.map((r) => ({label: short(r.hosts), v: r.adverts + r.withdrawals,
        title: `${fmt(r.hosts)} robots: ${fmt(r.adverts)} advertisements and ${fmt(r.withdrawals)} withdrawals (${fmt(r.adverts_per_move, 0)} and ${fmt(r.withdrawals_per_move, 0)} per robot)`})),
        {xtitle: 'robots', ytitle: 'whole fabric'});
      const l = routes[routes.length - 1];
      $('robot-routes-note').textContent = `${fmt(l.adverts_per_move, 0)} advertisements + ${fmt(l.withdrawals_per_move, 0)} withdrawals per robot moved, at every size.`;
    }
    if (msgs.length) {
      msgs.forEach((r) => { r.updates_tip = `${fmt(r.hosts)} robots: ${fmt(r.updates)} UPDATE messages (${fmt(r.updates_per_move, 2)} per robot)`; });
      lineChart('robot-msgs', msgs, 'hosts', [{key: 'updates', label: 'UPDATE messages', cls: 's0'}], {digits: 0, ytitle: 'all routers', xtitle: 'robots', xunit: 'robots'});
      const lo = Math.min(...msgs.map((r) => r.updates_per_move)), hi = Math.max(...msgs.map((r) => r.updates_per_move));
      $('robot-msgs-note').textContent = `${fmt(lo, 2)}–${fmt(hi, 2)} UPDATEs per robot moved.`;
    }
  }

  async function packRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/packing'); } catch (err) { return; } if (!o) return;
    const rows = (o.rows || []).filter((r) => r.hosts === 4000);
    $('pack-wrap').dataset.has = rows.length < 2 ? 'no' : 'yes'; applySizeFilter(); if (rows.length < 2) return;
    bars('pack-chart', rows.map((r) => ({label: `${r.spines} spine${r.spines === 1 ? '' : 's'}`, v: r.routes_per_message,
      title: `${r.spines} spine${r.spines === 1 ? '' : 's'}: ${fmt(r.routes_per_message, 1)} routes per UPDATE (${fmt(r.messages)} messages for ${fmt(r.routes)} routes)`})), {digits: 0, ytitle: 'routes per UPDATE'});
    const f = rows[0], body = $('pack-table').tBodies[0]; body.replaceChildren();
    rows.forEach((r) => { const tr = body.insertRow();
      [r.spines, fmt(r.sessions), `${fmt(r.routes)} (×${fmt(r.routes / f.routes, 0)})`, `${fmt(r.messages)} (×${fmt(r.messages / f.messages, 0)})`,
       fmt(r.routes_per_message, 0), fmt(r.span_s, 0) + ' s'].forEach((v) => { tr.insertCell().textContent = v; }); });
  }

  async function staggeredDadRefresh() {
    if (!$('staggered-dad-status')) return;
    let o; try { o = await fetchChanged('/static/robot_staggered_dad.json'); }
    catch (err) { $('staggered-dad-status').textContent = 'Follow-up status unavailable; no result inferred.'; return; }
    if (!o) return;
    const rows = o.rows || []; $('stag-wrap').hidden = !rows.length;
    $('staggered-dad-status').textContent = `${rows.length} of ${o.planned_runs} runs done.`;
    const mean = (list) => list.length ? list.reduce((a, r) => a + r.peak_flags, 0) / list.length : null;
    const groups = [40, 400, 2000, 4000].map((hosts) => ({label: `${fmt(hosts)} robots`,
      a: mean(rows.filter((r) => r.hosts === hosts && r.timer_s === 0)),
      b: mean(rows.filter((r) => r.hosts === hosts && r.timer_s === 1))})).filter((r) => r.a != null && r.b != null);
    if (groups.length) pairBars('staggered-dad-flags', groups, {digits: 0, ytitle: 'peak duplicate-MAC flags', names: ['0 s timer', '1 s timer']});
    else $('staggered-dad-flags').textContent = 'No complete 0 s / 1 s pair yet.';
    const body = $('staggered-dad-table').tBodies[0]; body.replaceChildren();
    rows.forEach((r) => {
      const tr = body.insertRow();
      [fmt(r.hosts), r.timer_s + ' s', r.repeat, fmt(r.actual_moves_per_s, 1), fmt(r.peak_flags), fmt(r.updates), fmt(r.cpu_s, 1), r.converge_s == null ? 'not within 120 s' : fmt(r.converge_s, 1), r.run_id]
        .forEach((v) => { tr.insertCell().textContent = v; });
    });
  }

  async function robotDadWaitRefresh() {
    if (!$('robot-dad-wait-status')) return;
    let o;
    try { o = await fetchChanged('/static/robot_wait_dad.json'); }
    catch (err) { $('robot-dad-wait-status').textContent = 'Comparison status unavailable; no result inferred.'; return; }
    if (!o) return;
    const rows = o.rows || [];
    $('robot-dad-wait-status').textContent = `${rows.length} of ${o.planned_runs} runs done.`;
    for (const hosts of [400, 2000]) {
      const points = Array.from({length: 12}, (_, i) => {
        const point = {round: i + 1};
        for (const timer of [0, 1]) {
          const vals = rows.filter((r) => r.hosts === hosts && r.timer_s === timer)
            .map((r) => r.samples.find((v) => v.round === i + 1)?.flagged).filter((v) => v != null);
          point['t' + timer] = vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
          point['t' + timer + '_tip'] = `${timer} s timer, round ${i + 1}: ${fmt(point['t' + timer], 1)} duplicate-MAC flags; ${vals.length} repeat(s), range ${fmt(Math.min(...vals))}–${fmt(Math.max(...vals))}`;
        }
        return point;
      }).filter((p) => p.t0 != null || p.t1 != null);
      const id = 'robot-dad-wait-' + hosts;
      if (points.length) lineChart(id, points, 'round', [{key: 't0', label: '0 s timer', cls: 's0'}, {key: 't1', label: '1 s timer', cls: 's2'}], {digits: 0, ytitle: 'duplicate-MAC flags', xtitle: 'round', xunit: 'round'});
      else $(id).textContent = 'No runs yet.';
    }
    const body = $('robot-dad-wait-table').tBodies[0]; body.replaceChildren();
    rows.forEach((r) => {
      const tr = body.insertRow();
      [fmt(r.hosts), r.timer_s + ' s', r.repeat, fmt(r.updates), fmt(r.cpu_s, 1), r.converge_s == null ? 'not within 120 s' : fmt(r.converge_s, 1), fmt(Math.max(...r.samples.map((v) => v.flagged))), r.run_id]
        .forEach((v) => { tr.insertCell().textContent = v; });
    });
  }

  async function mraiRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/mrai'); } catch (err) { return; } if (!o) return;
    const rows = o.rows || []; $('mrai-empty').hidden = !!rows.length;
    const comparisons = [4, 6].map((sp) => {  // averages over repeats (o.points)
      const base = (o.points || []).find((r) => r.spines === sp && r.mrai_s === 0);
      const one = (o.points || []).find((r) => r.spines === sp && r.mrai_s === 1);
      return base && one && base.messages > 0 ? `${sp} spines: ${fmt(100 * (1 - one.messages / base.messages), 0)}% fewer UPDATEs with a 1 s wait` : null;
    }).filter(Boolean);
    if ($('robot-wait-summary')) $('robot-wait-summary').textContent = comparisons.length ? comparisons.join(' · ') + '.' : '';

    $('mrai-wrap').dataset.has = 'yes'; applySizeFilter();
    if (!rows.length) { ['mrai-msgs', 'mrai-time', 'mrai-cpu'].forEach((id) => $(id).replaceChildren()); return; }
    // One row per wait value, a column per spine count (missing values stay empty).
    const waits = [...new Set(rows.map((r) => r.mrai_s))].sort((a, b) => a - b);
    const pts = o.points || [];
    const pick = (sp, w, k) => { const r = pts.find((x) => x.spines === sp && x.mrai_s === w); return r && r[k] != null ? r[k] : null; };
    const tip = (sp, w, k) => { const r = pts.find((x) => x.spines === sp && x.mrai_s === w); if (!r || r[k] == null) return null;
      const [lo, hi] = r[k + '_range'], dd = k === 'messages' ? 0 : 1, u = k === 'messages' ? ' messages' : k === 'bgpd_cpu_s' ? ' s of bgpd CPU' : ' s';
      return `${sp} spines, ${w} s wait: ${fmt(r[k], dd)}${u} (${r.runs > 1 ? `average of ${r.runs} runs, ${fmt(lo, dd)} to ${fmt(hi, dd)}` : '1 run'})`; };
    const wide = (k) => waits.map((w) => ({wait: w, s4: pick(4, w, k), s6: pick(6, w, k), s4_tip: tip(4, w, k), s6_tip: tip(6, w, k)})).filter((r) => r.s4 != null || r.s6 != null);
    const series = [{key: 's4', label: '4 spines', cls: 's0'}, {key: 's6', label: '6 spines', cls: 's2'}];
    lineChart('mrai-msgs', wide('messages'), 'wait', series, {digits: 0, ytitle: '', xtitle: 'wait (s)', xunit: 's wait'});
    if ($('robot-mrai-msgs')) lineChart('robot-mrai-msgs', wide('messages'), 'wait', series, {digits: 0, ytitle: '', xtitle: 'wait (s)', xunit: 's wait'});
    lineChart('mrai-cpu', wide('bgpd_cpu_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: '', xtitle: 'wait (s)', xunit: 's wait'});
    if ($('robot-mrai-cpu')) lineChart('robot-mrai-cpu', wide('bgpd_cpu_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: '', xtitle: 'wait (s)', xunit: 's wait'});
    lineChart('mrai-time', wide('converge_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: '', xtitle: 'wait (s)', xunit: 's wait'});
    if ($('robot-mrai-time')) lineChart('robot-mrai-time', wide('converge_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: '', xtitle: 'wait (s)', xunit: 's wait'});
    const body = $('mrai-table').tBodies[0]; body.replaceChildren();
    rows.forEach((r) => { const tr = body.insertRow();
      [r.spines, r.mrai_s + ' s' + (r.earlier ? ' (earlier spine run)' : ''), fmt(r.messages), fmt(r.routes_per_message, 0), fmt(r.routes), r.converge_s == null ? 'not within the limit' : fmt(r.converge_s, 1) + ' s', fmt(r.bgpd_cpu_s, 0) + ' s'].forEach((v) => { tr.insertCell().textContent = v; }); });
  }

  async function batchRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/batch-size'); } catch (err) { return; } if (!o) return;
    const rows = o.sizes || []; $('batch-empty').hidden = !!rows.length; if (!rows.length) return;
    const lab = (r) => `${fmt(r.moved_per_round)}`;
    pairBars('batch-routes', rows.map((r) => ({label: lab(r), a: r.adverts_per_move, b: r.withdrawals_per_move})), {digits: 0, xtitle: 'robots moved per round', names: ['advertisements', 'withdrawals']});
    const m = rows.filter((r) => r.updates_per_move != null);
    bars('batch-msgs', m.map((r) => ({label: lab(r), v: r.updates_per_move, title: `${fmt(r.moved_per_round)} robots per round: ${fmt(r.updates_per_move, 2)} UPDATE messages per robot`})), {digits: 2, xtitle: 'robots moved per round'});
    const f = rows[0], l = rows[rows.length - 1];
    $('batch-note').textContent = m.length > 1 ? `Routes per robot stay flat; UPDATEs per robot: ${fmt(m[0].updates_per_move, 2)} moving ${fmt(m[0].moved_per_round)} at a time, ${fmt(m[m.length - 1].updates_per_move, 2)} moving ${fmt(m[m.length - 1].moved_per_round)}.` : '';
  }

  let hostScalingData = null;
  async function hostsRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/host-scaling'); } catch (err) { return; }
    if (o) { hostScalingData = o; renderHosts(); }
  }
  function renderHosts() {
    if (!hostScalingData) return;
    const traffic = $('host-traffic-mode')?.value === 'traffic';
    const groups = hostScalingData.periods || {};
    const rows = Object.entries(groups).filter(([key]) => traffic ? key.startsWith('5/3/traffic/') : key === '5/3')
      .flatMap(([, values]) => values).sort((a, b) => a.hosts - b.hosts || (a.talk_every_s || 0) - (b.talk_every_s || 0));
    $('hosts-empty').hidden = !!rows.length;
    $('host-traffic-note').textContent = traffic ? 'Each robot sends a frame at its current leaf (interval under each bar); MAC ageing 300 s.' : 'Robots silent between moves; MAC ageing one day.';
    if (!rows.length) {
      ['host-behind', 'host-stale'].forEach((id) => { $(id).textContent = 'No completed runs for this traffic behavior yet.'; });
      ['host-behind-note', 'host-stale-note'].forEach((id) => { $(id).textContent = ''; });
      return;
    }
    const period = rows[0].period_s, lab = (r) => `${fmt(r.hosts)}\n${r.talk_every_s ? 'frame ' + fmt(r.talk_every_s) + ' s' : fmt(r.moves_per_s) + '/s'}`;
    bars('host-behind', rows.map((r) => ({label: lab(r), v: 100 * r.share_two_or_more, cls: r.share_two_or_more > 0 ? 'b1' : 'b0',
      title: `${fmt(r.hosts)} robots (${fmt(r.moves_per_s)} moves/s): ${fmt(100 * r.share_two_or_more, 1)}% of robot-and-leaf pairs fell two or more moves behind at some point; ${fmt(r.kernel_wrong_at_end)} leaf entries still wrong when the test ended (${r.runs} run${r.runs === 1 ? '' : 's'})`})),
      {unit: '%', max: 100, xtitle: 'robots, moves per second'});
    const ok = rows.filter((r) => r.caught_within_period != null && r.caught_within_period >= 0.999), bad = rows.find((r) => r.caught_within_period != null && r.caught_within_period < 0.999);
    const stuck = rows.filter((r) => r.kernel_wrong_at_end);
    $('host-behind-note').textContent = (ok.length && bad ? `Keeps up at ${fmt(ok[ok.length - 1].moves_per_s)} moves/s, falls behind at ${fmt(bad.moves_per_s)}/s. ` : '')
      + (stuck.length ? `From ${fmt(stuck[0].hosts)} robots, entries stay wrong after moves stop (${fmt(stuck[stuck.length - 1].kernel_wrong_at_end)} at ${fmt(stuck[stuck.length - 1].hosts)}).` : 'Every leaf right once moves stop.');
    const cu = rows.filter((r) => r.caught_within_period != null);
    bars('host-stale', cu.map((r) => ({label: lab(r), v: 100 * r.caught_within_period, cls: r.caught_within_period < 0.999 ? 'b1' : 'b0',
      title: `${fmt(r.hosts)} robots (${fmt(r.moves_per_s)} moves/s): ${fmt(100 * r.caught_within_period, 1)}% of leaves caught up within ${fmt(+period, 0)} s, ${fmt(100 * r.caught_before_next, 1)}% before the robot's next move; median ${r.catch_up_median_s == null ? 'not reached (more than half never caught up in time)' : fmt(r.catch_up_median_s, 1) + ' s'}`})),
      {unit: '%', max: 100, xtitle: 'robots, moves per second'});
    const never = cu.find((r) => r.catch_up_median_s == null);
    $('host-stale-note').textContent = 'Median catch-up: ' + cu.filter((r) => r.catch_up_median_s != null).map((r) => `${fmt(r.catch_up_median_s, 1)} s at ${fmt(r.hosts)}`).join(' · ') + (never ? ` · never from ${fmt(never.hosts)} robots` : '');
  }
  // Wrong entries over time for the DAD runs: a band while robots move, dashed markers when DAD
  // fires and when the freeze ends, one line per freeze setting.
  async function dadRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/dad'); } catch (err) { return; } if (!o) return;
    const runs = o.runs || []; $('dad-panel').hidden = !runs.length; if (!runs.length) return;
    const on = runs.find((r) => r.setting === 'on'), off = runs.find((r) => r.setting === 'off'), repeat = runs.filter((r) => r.setting === 'on').slice(1);
    const lines = [off && {run: off, cls: 's0', name: 'freeze off'}, on && {run: on, cls: 's2', name: 'freeze on'}].filter(Boolean);
    const box = $('dad-chart'); box.replaceChildren();
    const W = 860, H = 380, L = 64, R = 150, T = 40, B = 56, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const maxX = Math.max(...lines.flatMap((l) => l.run.checks.map((c) => c.t))), total = 128;
    const maxY = Math.max(20, ...lines.flatMap((l) => l.run.checks.map((c) => c.wrong))) * 1.2;
    const x = (v) => L + (W - L - R) * v / maxX, y = (v) => T + (H - T - B) * (1 - v / maxY);
    el('text', {x: 4, y: 16}, svg, `wrong entries (of ${total})`);
    const ref = on || off;
    el('rect', {class: 'band', x: x(0), y: T, width: x(ref.last_move_s) - x(0), height: H - T - B}, svg);
    el('text', {class: 'mark', x: x(ref.last_move_s / 2), y: T - 8, 'text-anchor': 'middle'}, svg, `robots moving (${ref.moves} moves)`);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 4, 'text-anchor': 'end'}, svg, fmt(v)); }
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    for (let t = 0; t <= maxX; t += 30) el('text', {x: x(t), y: H - B + 22, 'text-anchor': 'middle'}, svg, t + ' s');
    el('text', {x: (L + W - R) / 2, y: H - 6, 'text-anchor': 'middle'}, svg, 'seconds since the first move');
    const marker = (t, text, row) => { if (t == null) return; el('line', {class: 'ref', x1: x(t), x2: x(t), y1: T, y2: y(0)}, svg);
      el('text', {class: 'mark', x: x(t) + 5, y: T + 14 + row * 15}, svg, text); };
    marker(ref.dad_first_s, 'DAD flags the robots', 0);
    if (on && on.freeze_s) marker(on.dad_last_s + on.freeze_s, `freeze ends (${on.freeze_s} s)`, 1);
    lines.forEach((l) => {
      // Steps: each check holds until the next one.
      const pts = []; l.run.checks.forEach((c, k) => { if (k) pts.push(`${x(c.t)},${y(l.run.checks[k - 1].wrong)}`); pts.push(`${x(c.t)},${y(c.wrong)}`); });
      el('polyline', {class: l.cls, points: pts.join(' ')}, svg);
      l.run.checks.forEach((c) => { if (c.wrong) el('circle', {class: l.cls.replace('s', 'p'), cx: x(c.t), cy: y(c.wrong), r: 4}, svg);
        hit(svg, {cx: x(c.t), cy: y(c.wrong), r: 12}, `${l.name}, ${fmt(c.t)} s: ${c.wrong} wrong (${c.ip} IP, ${c.mac} MAC)`); });
      const last = l.run.checks[l.run.checks.length - 1];
      const ly = Math.min(y(0) - 18, Math.max(T + 30, y(last.wrong)));
      el('text', {class: 'val', x: x(last.t) + 8, y: ly}, svg, `${l.name}:`);
      el('text', {class: 'val', x: x(last.t) + 8, y: ly + 15}, svg, `${last.wrong} still wrong`);
    });
    const endOn = on && on.checks[on.checks.length - 1], endOff = off && off.checks[off.checks.length - 1];
    $('dad-note').textContent = (on ? `Freeze on: ${endOn.wrong} IP entries still wrong ${fmt(endOn.t - on.last_move_s)} s after the last move` + (repeat.length ? ' (repeated twice).' : '.') : '')
      + (off ? ` Freeze off: ${endOff.wrong}.` : '');
  }

  async function bmpRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/bmp-cost'); } catch (err) { return; } if (!o) return;
    const sizes = o.sizes || []; $('bmp-empty').hidden = !!sizes.length; if (!sizes.length) return;
    pairBars('bmp-cpu', sizes.map((s) => ({label: short(s.hosts), a: s.off.bgpd_ms, b: s.on.bgpd_ms})), {digits: 1, ytitle: 'ms', names: ['BMP off', 'BMP on'], unit: ' ms', pct: true, xtitle: 'robots'});
    pairBars('bmp-conv', sizes.map((s) => ({label: short(s.hosts), a: s.off.converge_s, b: s.on.converge_s})), {digits: 0, ytitle: 'seconds', names: ['BMP off', 'BMP on'], unit: ' s', pct: true, xtitle: 'robots'});
    const pct = (a, b) => (b >= a ? '+' : '') + fmt(100 * (b / a - 1)) + '%';
    const rng = (k) => { const v = sizes.map((s) => s.on[k] / s.off[k]); return `${pct(1, Math.min(...v))} to ${pct(1, Math.max(...v))}`; };
    $('bmp-note').textContent = `BMP on: bgpd CPU ${rng('bgpd_ms')}, convergence ${rng('converge_s')} (one run per size).`;
  }

  async function refresh() {
    try {
      const res = await fetch('/bgp-faults/runs'); const text = await res.text(); const same = text === lastText.runs; lastText.runs = text;
      if (!same) { state = JSON.parse(text); runs = state.runs || []; }
      $('connection').textContent = state.running ? 'Test running' : 'Connected'; $('connection').className = 'status-pill' + (state.running ? ' live' : '');
      if (same) return;
    } catch (err) { $('connection').textContent = 'Server unreachable'; $('connection').className = 'status-pill error'; return; }
    const sel = $('run-select'), prev = selectedRun;
    sel.replaceChildren(...(runs.length ? runs.map((r) => {
      const bad = r.checks.filter((c) => c.problems).length;
      return new Option(`${r.run_id.slice(0, 6)} · ${fmt(r.hosts)} robots · ${[...new Set(r.checks.map((c) => c.fault))].join(', ')} · ${bad ? bad + ' with wrong routes' : 'clean'}`, r.run_id);
    }) : [new Option('No fault runs yet', '')]));
    selectedRun = runs.some((r) => r.run_id === prev) ? prev : (runs[0] || {}).run_id;
    if (selectedRun) sel.value = selectedRun;
    const pick = $('f-fault');
    if (!pick.options.length && state.faults) { pick.replaceChildren(...state.faults.map((f) => new Option(f.label, f.id))); faultNote(); }
    $('start').disabled = !!state.running; $('stop').disabled = !state.managed || state.stopping;
    $('h-state').textContent = state.stopping ? 'Stopping' : state.running ? 'Running' : 'Idle';
    $('h-mem').textContent = state.memory_available_kb ? fmt(state.memory_available_kb / 1024) + ' MB' : '—';
    render();
  }

  $('run-select').addEventListener('change', (e) => { selectedRun = e.target.value; selectedCheck = 0; render(); });
  $('f-fault').addEventListener('change', faultNote);
  $('settings').addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = {fault: $('f-fault').value, hosts: +$('f-hosts').value, spines: +$('f-spines').value, tries: +$('f-tries').value};
    $('request-status').textContent = 'Starting…';
    const res = await fetch('/bgp-faults/run', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const out = await res.json().catch(() => ({}));
    $('request-status').textContent = res.ok ? 'Started.' : (out.error || 'The run did not start.');
    refresh();
  });
  $('stop').addEventListener('click', async () => {
    const res = await fetch('/experiments/stop', {method: 'POST'}); const out = await res.json().catch(() => ({}));
    $('request-status').textContent = res.ok ? 'Stopping the run…' : (out.error || 'Could not stop the run.'); refresh();
  });
  // ---- scaling projection (scaling_projection.py): linear charts, values printed, red zones past a limit
  const short = (v) => v == null ? '—' : Math.abs(v) >= 1e6 ? fmt(v / 1e6, v < 1e7 ? 2 : 1) + 'M' : Math.abs(v) >= 1e4 ? fmt(v / 1e3, 0) + 'k' : Math.abs(v) >= 1e3 ? fmt(v / 1e3, 1) + 'k' : fmt(v, v < 10 && v % 1 ? 1 : 0);
  function niceMax(v) { if (!(v > 0)) return 1; const e = Math.pow(10, Math.floor(Math.log10(v))); for (const m of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (m * e >= v) return m * e; return 10 * e; }
  // opt: {xmin, xmax, ymax, xticks: [{v, label, sub}], ytitle, xtitle, unit, lines: [{pts, cls, from (dash after this x), end}],
  //       dots: [{x, y, cls, tip}], labels: [{x, y, text, cls, anchor, dy}], hlines: [{y, label, cls}], vlines: [{x, label, cls}],
  //       zone: {fn (x -> y of the limit), label}, notes: [text at the top edge]}
  function plot(id, opt) {
    const box = $(id); box.replaceChildren();
    const W = 900, H = opt.height || 400, L = 84, R = opt.right || 28, T = 40 + 18 * (opt.notes || []).length, B = opt.xticks && opt.xticks.some((t) => t.sub) ? 64 : 48;
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const xmin = opt.xmin || 0, xmax = opt.xmax, ymax = niceMax(opt.ymax);
    const x = (v) => L + (W - L - R) * (v - xmin) / (xmax - xmin), y = (v) => T + (H - T - B) * (1 - Math.min(v, ymax * 1.02) / ymax);
    const unit = opt.unit || '';
    for (let i = 0; i <= 5; i++) { const v = ymax * i / 5; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {class: 'tick', x: L - 10, y: y(v) + 4, 'text-anchor': 'end'}, svg, short(v) + unit); }
    if (opt.zone) {
      const xs = Array.from({length: 61}, (_, i) => xmin + (xmax - xmin) * i / 60);
      el('polygon', {class: 'zone', points: [`${x(xmin)},${y(ymax)}`, ...xs.map((v) => `${x(v)},${y(Math.min(opt.zone.fn(v), ymax))}`), `${x(xmax)},${y(ymax)}`].join(' ')}, svg);
      el('text', {class: 'zone-label', x: W - R - 10, y: T + 18, 'text-anchor': 'end'}, svg, opt.zone.label);
    }
    (opt.bands || []).forEach((b) => { if (b.y0 > ymax) return; const top = y(Math.min(b.y1, ymax));
      el('rect', {class: 'band-' + (b.cls || 'prod'), x: L, width: W - L - R, y: top, height: y(b.y0) - top}, svg);
      el('text', {class: 'lbl hl-label ' + (b.cls || 'prod'), x: L + 8, y: top + 17}, svg, b.label); });
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    el('line', {class: 'axis', x1: L, x2: L, y1: T - 6, y2: y(0)}, svg);
    (opt.xticks || []).forEach((t) => {
      el('line', {class: 'axis', x1: x(t.v), x2: x(t.v), y1: y(0), y2: y(0) + 5}, svg);
      const anchor = t.v >= xmax ? 'end' : t.v <= xmin && t.label.length > 3 ? 'start' : 'middle';
      el('text', {class: 'tick', x: x(t.v), y: y(0) + 20, 'text-anchor': anchor}, svg, t.label);
      if (t.sub) el('text', {class: 'tick sub', x: x(t.v), y: y(0) + 36, 'text-anchor': anchor}, svg, t.sub);
    });
    if (opt.xtitle) el('text', {class: 'title', x: (L + W - R) / 2, y: H - 6, 'text-anchor': 'middle'}, svg, opt.xtitle);
    if (opt.ytitle) el('text', {class: 'title', x: L - 70, y: 18}, svg, opt.ytitle);
    (opt.notes || []).forEach((n, i) => el('text', {class: 'note', x: L, y: 38 + 18 * i}, svg, n));
    (opt.hlines || []).forEach((h) => { if (h.y > ymax) return;
      el('line', {class: 'hl ' + (h.cls || ''), x1: L, x2: W - R, y1: y(h.y), y2: y(h.y)}, svg);
      el('text', {class: 'lbl hl-label ' + (h.cls || ''), x: h.right ? W - R - 8 : L + 8, y: y(h.y) - 7, 'text-anchor': h.right ? 'end' : 'start'}, svg, h.label); });
    (opt.vlines || []).filter((v) => v.x >= xmin && v.x <= xmax).forEach((v, i) => {
      el('line', {class: 'vl ' + (v.cls || ''), x1: x(v.x), x2: x(v.x), y1: T - 4, y2: y(0)}, svg);
      const right = x(v.x) + 8 + v.label.length * 7.6 > W - R;  // flip left when it would run off the chart
      el('text', {class: 'lbl vl-label ' + (v.cls || ''), x: x(v.x) + (right ? -8 : 8), y: T + (opt.zone ? 40 : 10) + 20 * i, 'text-anchor': right ? 'end' : 'start'}, svg, v.label); });
    (opt.lines || []).forEach((s) => {
      const pts = s.pts.filter((p) => p.y != null && Number.isFinite(p.y));
      const part = (list, dashed) => { if (list.length > 1) el('polyline', {class: 'ln-' + s.cls + (dashed ? ' dashed' : ''), points: list.map((p) => `${x(p.x)},${y(p.y)}`).join(' ')}, svg); };
      part(pts.filter((p) => s.from == null || p.x <= s.from), false);
      if (s.from != null) part(pts.filter((p) => p.x >= s.from), true);
      if (s.end && pts.length) { const p = pts[pts.length - 1]; el('text', {class: 'lbl end c-' + s.cls, x: x(p.x) - 6, y: y(p.y) - 10, 'text-anchor': 'end'}, svg, s.end); }
    });
    (opt.dots || []).forEach((d) => { el('circle', {class: 'dot-' + d.cls, cx: x(d.x), cy: y(d.y), r: 4.5}, svg); if (d.tip) hit(svg, {cx: x(d.x), cy: y(d.y), r: 12}, d.tip); });
    (opt.labels || []).forEach((l) => el('text', {class: 'lbl val c-' + (l.cls || ''), x: x(l.x), y: y(l.y) + (l.dy == null ? -10 : l.dy), 'text-anchor': l.anchor || 'middle'}, svg, l.text));
    (opt.marks || []).forEach((m) => { el('circle', {class: 'mark-' + (m.cls || 'cross'), cx: x(m.x), cy: y(m.y), r: 6}, svg); if (m.tip) hit(svg, {cx: x(m.x), cy: y(m.y), r: 14}, m.tip); });
    return {x, y};
  }
  // Grouped bars: groups [{label, sub, bars: [{v, cls, text, tip}]}]
  function groupBars(id, groups, opt = {}) {
    const box = $(id); box.replaceChildren(); if (!groups.length) return;
    const W = 900, H = opt.height || 340, L = 84, R = 20, T = 30, B = 62, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const ymax = niceMax(Math.max(...groups.flatMap((g) => g.bars.map((b) => b.v || 0))) * 1.1), y = (v) => T + (H - T - B) * (1 - v / ymax);
    for (let i = 0; i <= 5; i++) { const v = ymax * i / 5; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {class: 'tick', x: L - 10, y: y(v) + 4, 'text-anchor': 'end'}, svg, short(v)); }
    const gw = (W - L - R) / groups.length, n = groups[0].bars.length, bw = Math.min(64, (gw - 30) / n);
    groups.forEach((g, i) => {
      const cx = L + gw * (i + 0.5);
      g.bars.forEach((b, k) => {
        const bx = cx - (n * bw) / 2 + k * bw + 2;
        el('rect', {class: b.cls, x: bx, y: y(b.v), width: bw - 4, height: Math.max(1.5, y(0) - y(b.v)), rx: 3}, svg);
        el('text', {class: 'lbl val', x: bx + (bw - 4) / 2, y: y(b.v) - 7, 'text-anchor': 'middle'}, svg, b.text || short(b.v));
        if (b.tip) hit(svg, {x: bx, y: T, width: bw - 4, height: y(0) - T}, b.tip);
      });
      el('text', {class: 'tick', x: cx, y: y(0) + 20, 'text-anchor': 'middle'}, svg, g.label);
      if (g.sub) el('text', {class: 'tick sub', x: cx, y: y(0) + 37, 'text-anchor': 'middle'}, svg, g.sub);
    });
    el('line', {class: 'axis', x1: L, x2: W - R, y1: y(0), y2: y(0)}, svg);
    if (opt.ytitle) el('text', {class: 'title', x: L - 70, y: 18}, svg, opt.ytitle);
  }

  const sp = (s) => `${s} spine${s === 1 ? '' : 's'}`;
  const powerAt = (f, s) => f ? f.a * Math.pow(s, f.b) : null;
  const span = (a, b, n = 60) => Array.from({length: n + 1}, (_, i) => a + (b - a) * i / n);
  const everyText = (t) => t >= 60 ? `${t / 60} min` : `${t} s`;
  // Where an increasing demand(s) first exceeds limit(s), by bisection on 1..64 spines.
  function crossing(demand, limit) {
    if (demand(1) >= limit(1)) return 1;
    if (demand(64) < limit(64)) return null;
    let lo = 1, hi = 64; for (let i = 0; i < 60; i++) { const mid = (lo + hi) / 2; if (demand(mid) >= limit(mid)) hi = mid; else lo = mid; } return hi;
  }
  let proj = null;
  // The proposal's warehouses. 10 robots per access point in both; 25 access points per leaf
  // gives 250 robots per leaf, the ratio measured on this computer.
  const WH = {small: {name: 'Small warehouse', robots: 100, aps: 10, spines: 2}, large: {name: 'Large warehouse', robots: 50000, aps: 5000, spines: 4},
    // One robot per access point, one access point per leaf, and a data-center leaf:spine ratio of 4:1.
    dense: {name: '4,000 leaves, 1,000 spines', robots: 4000, aps: 4000, leaves: 4000, spines: 1000}};
  const APS_PER_LEAF = 25, GRAPH_SPINES = 4, GRAPH_MAX = 200000;
  const leavesFor = (robots) => Math.max(2, Math.ceil(robots / 10 / APS_PER_LEAF));
  const timesText = (n) => n === 1 ? 'once a minute' : `${n} times a minute`;
  // First robot count (100..1,000,000) where an increasing need passes a limit.
  function crossRobots(need, limit) {
    if (need(100) >= limit(100)) return 100;
    if (need(1e6) < limit(1e6)) return null;
    let lo = 100, hi = 1e6; for (let i = 0; i < 60; i++) { const mid = (lo + hi) / 2; if (need(mid) >= limit(mid)) hi = mid; else lo = mid; } return hi;
  }
  const round = (n) => n >= 1000 ? Math.round(n / 100) * 100 : Math.round(n);

  // Runs at a sustained move rate: one row per spine count, a dot per run (green: every leaf right in the end).
  function stripChart(id, runs) {
    const box = $(id); box.replaceChildren(); if (!runs.length) return;
    const rowsBy = {}; runs.forEach((k) => { (rowsBy[k.spines] = rowsBy[k.spines] || []).push(k); });
    const spines = Object.keys(rowsBy).map(Number).sort((a, b) => a - b);
    const W = 900, rowH = 64, L = 96, R = 28, T = 16, B = 50, H = T + rowH * spines.length + B;
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const xmax = niceMax(Math.max(...runs.map((k) => k.achieved_moves_s)) * 1.05), x = (v) => L + (W - L - R) * v / xmax;
    for (let i = 0; i <= 5; i++) { const v = xmax * i / 5;
      el('line', {class: 'grid', x1: x(v), x2: x(v), y1: T, y2: H - B}, svg);
      el('text', {class: 'tick', x: x(v), y: H - B + 20, 'text-anchor': i === 5 ? 'end' : 'middle'}, svg, fmt(v)); }
    el('text', {class: 'title', x: (L + W - R) / 2, y: H - 6, 'text-anchor': 'middle'}, svg, 'robot moves per second (achieved)');
    spines.forEach((s, i) => {
      const cy = T + rowH * i + rowH / 2;
      el('line', {class: 'axis', x1: L, x2: W - R, y1: cy, y2: cy}, svg);
      el('text', {class: 'lab', x: L - 14, y: cy + 5, 'text-anchor': 'end'}, svg, sp(s));
      rowsBy[s].forEach((k) => {
        el('circle', {class: k.caught_up ? 'dot-ok' : 'dot-bad', cx: x(k.achieved_moves_s), cy, r: 9}, svg);
        hit(svg, {cx: x(k.achieved_moves_s), cy, r: 14}, `${sp(s)}, ${fmt(k.hosts)} robots, ${fmt(k.achieved_moves_s)} moves/s: ` + (k.caught_up ? `every leaf right after ${fmt(k.catch_up_s, 1)} s` : `${k.stuck_entries == null ? 'some' : fmt(k.stuck_entries)} entries stuck wrong`) + ` (run ${k.run})`);
      });
    });
  }

  function projRender() {
    const o = proj; if (!o || !(o.runs || []).length) return;
    const f = o.fits, C = o.rt2_per_bgpd_cpu_s, mem = f.leaf_bgpd_mem, cap = (id) => o.capacity.find((c) => c.id === id);
    const kern = cap('kernel_fdb'), inet = cap('inet_table'), old = cap('old_guidance'), spec = cap('spectrum_mac'), dadCap = cap('cumulus_dad');
    const hw = cap('cisco_install'), rib = cap('rib_rate'), top = cap('rib_top'), nexus = cap('nexus_mac'), arista = cap('arista_mac');
    const mpm = +$('wh-mpm').value || 3, w = WH[$('wh-preset').value] || WH.large;
    const zebraAt = (leaves) => 1 / powerAt(f.zebra_s_per_mac, leaves / o.model.leaves_per_spine);
    const memMB = (copies) => mem ? (mem.base + mem.k * copies) / 1024 : null;
    const sizeMB = (mb) => mb >= 1024 ? `${fmt(mb / 1024, 1)} GB` : `${fmt(mb)} MB`;
    // Per leaf: BGP receives 4 route changes per move from every spine (MAC and MAC+IP, advertised and withdrawn);
    // only the best copy is programmed, so hardware changes 2 entries per move whatever the spine count.
    const per = (robots, S) => ({moves: robots * mpm / 60, rt2: robots * mpm / 60 * 4 * S, hw: robots * mpm / 60 * 2, held: 2 * robots * S, mac: robots, leaves: leavesFor(robots)});

    // ---- the chosen warehouse: one tile per limit. A limit with a range (lo..hi) is "at risk" inside it.
    const L = w.leaves || leavesFor(w.robots), n = per(w.robots, w.spines), dad = 3 * mpm, zl = 2 * zebraAt(Math.min(L, 4 * w.spines));
    const checks = [
      {what: 'BGP processing', unit: 'changes/s', need: n.rt2, lo: rib.value, hi: rib.high, src: `published ${short(rib.value)}–${short(rib.high)}/s · top-end ~${fmt(top.value / 1e6)}M/s (estimate)`},
      {what: 'Hardware installs', unit: 'entries/s', need: n.hw, lo: hw.value, hi: hw.high, src: `about ${short(hw.value)}/s · vendors up to ${short(hw.high)}/s`},
      {what: 'BGP table', unit: 'stored routes', need: n.held, lo: inet.value, src: `~1M (full Internet table) · ${sizeMB(memMB(n.held))} in FRR`},
      {what: 'Hardware MAC table', unit: 'MACs', need: n.mac, lo: spec.value, hi: nexus.value, top: arista.value, src: `${short(spec.value)} typical leaf · ${short(nexus.value)} Nexus 9300-FX · ${short(arista.value)} Arista 7280R`},
      {what: 'Duplicate detection', unit: 'moves / 180 s', need: dad, lo: dadCap.value, src: 'FRR and Cumulus default · only flags, unless freeze is on', dadRow: true},
      {what: 'BGP processing', unit: 'changes/s', need: n.rt2, lo: C, src: 'FRR bgpd, measured here', lab: true},
      {what: 'FDB installs', unit: 'entries/s', need: n.hw, lo: zl, src: 'FRR zebra, measured here' + (Math.min(L, 4 * w.spines) > 16 ? ` (to 16 leaves, extended to ${fmt(Math.min(L, 4 * w.spines))}: rough)` : ''), lab: true},
    ];
    checks.forEach((c) => {
      const over = c.dadRow ? c.need >= c.lo : c.need > c.lo;
      c.state = !over ? 'ok' : c.dadRow ? 'warn' : c.top ? (c.need > c.top ? 'bad' : 'warn') : c.hi && c.need <= c.hi ? 'warn' : 'bad';
      const r = c.need / (c.hi || c.lo);
      c.verdict = c.state === 'ok' ? `✓ ${c.need / c.lo < 0.01 ? '<1' : fmt(100 * c.need / c.lo)}% of limit`
        : c.dadRow ? '! every robot flagged'
        : c.top ? (c.state === 'bad' ? `✗ ${fmt(c.need / c.top, 1)}× the biggest` : c.need > c.hi ? '! needs a router-class switch' : '! needs a bigger leaf switch')
        : c.state === 'warn' ? '! inside the limit range' : `✗ ${fmt(r, r < 10 ? 1 : 0)}× over`;
    });
    $('wh-tiles').replaceChildren(); $('wh-tiles-lab').replaceChildren();
    checks.forEach((c) => {
      const tiles = $(c.lab ? 'wh-tiles-lab' : 'wh-tiles');
      const t = document.createElement('div'); t.className = 'tile ' + c.state;
      const add = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; e.textContent = text; t.append(e); };
      add('span', 't-what', c.what);
      add('strong', 't-verdict', c.verdict);
      add('span', 't-nums', `${short(c.need)} vs ${short(c.lo)}${c.hi ? '–' + short(c.hi) : ''} ${c.unit}`);
      add('small', 't-src', c.src);
      tiles.append(t);
    });
    const prod = checks.filter((c) => !c.lab), bad = prod.filter((c) => c.state === 'bad').length, risk = prod.filter((c) => c.state === 'warn').length;
    $('wh-headline').textContent = `${w.name}: ` + (bad ? `a production leaf fails ${bad} of ${prod.length} limits` : 'a production leaf copes') + (risk ? `, ${risk} at risk` : '');
    $('wh-note').textContent = `${fmt(w.robots)} robots · ${fmt(L)} leaves · ${fmt(w.spines)} spines · ${fmt(n.moves, n.moves < 10 ? 1 : 0)} moves/s · numbers per leaf` + (w.leaves ? ' · assumes every leaf peers with all spines (upper bound)' : '');
    $('wh-fabric').textContent = (w.leaves ? "4,000-leaf design: one robot per access point, one access point per leaf, 4 leaves per spine, every leaf peering with every spine. A real fabric this size has 3 tiers and 4–8 uplinks per leaf, so each leaf would get 4–8 copies of a route, not 1,000: these numbers are an upper bound. " : '')
      + `Proposal warehouses: 10 robots per access point; assumed ${APS_PER_LEAF} access points per leaf (250 robots per leaf, as measured here). Small warehouse 2 spines, large ${WH.large.spines}; graphs use ${GRAPH_SPINES} spines. `
      + 'Per move, each leaf receives 4 route changes from every spine (MAC and MAC+IP, advertised and withdrawn) but programs only 2 hardware entries.';

    // ---- graphs: x = robots in the warehouse, 4 spines, leaves = robots / 250
    const S = GRAPH_SPINES, xs = span(0, GRAPH_MAX, 160).map((v) => Math.max(v, 100));
    const xTicks = [0, 50000, 100000, 150000, 200000].map((v) => ({v, label: v ? short(v) : '0', sub: v ? `${fmt(leavesFor(v))} leaves` : ''}));
    const measuredMax = Math.max(...o.runs.filter((r) => r.spines === S).map((r) => r.hosts), 0) || 4000;
    const big = WH.large.robots;
    const wmarks = (fn) => [{x: big, y: fn(big), cls: 'wh'}];
    const wlabel = (fn, cls, text, dy = 26) => ({x: big - 1500, y: fn(big), text, cls, anchor: 'end', dy});
    const common = {xmin: 0, xmax: GRAPH_MAX, xticks: xTicks, xtitle: `robots in the warehouse (${S} spines)`, height: 380};
    const vline = (x, label, cls = 'cross') => x && x <= GRAPH_MAX ? [{x, label, cls}] : [];
    const at = (x) => `${x >= 1e6 ? short(x) : fmt(round(x))} robots`;
    const perRobot = per(1, S);  // route changes and installs grow in a straight line with the robots
    $('g-rt2-sub').textContent = `Advertisements + withdrawals: ${4 * S} per move at ${S} spines · each robot moves ${timesText(mpm)}`;

    const rt2 = (h) => per(h, S).rt2, xRt2 = crossRobots(rt2, () => C), xLo = crossRobots(rt2, () => rib.value), xHi = crossRobots(rt2, () => rib.high), xTop = top.value / perRobot.rt2;
    plot('g-rt2', {...common, ymax: Math.max(rt2(GRAPH_MAX), rib.high * 1.15),
      zone: {fn: () => C, label: 'over FRR on this computer'},
      bands: [{y0: rib.value, y1: rib.high, label: `production router (published): ${short(rib.value)}–${short(rib.high)}/s`, cls: 'prod'}],
      hlines: [{y: C, label: `FRR, this computer: ${fmt(C)}/s`, cls: 'limit'}, {y: top.value, label: `top-end estimate: ~${fmt(top.value / 1e6)}M/s`, cls: 'warn'}],
      lines: [{cls: 's2', pts: xs.map((h) => ({x: h, y: rt2(h)})), from: measuredMax}],
      marks: wmarks(rt2), labels: [wlabel(rt2, 's2', `large: ${short(rt2(big))}/s`)],
      vlines: vline(xRt2, `this computer: ${short(round(xRt2))}`).concat(vline(xLo, `production: ${short(round(xLo))}–${xHi ? short(round(xHi)) : '…'}`, 'prod')), ytitle: 'route changes per second'});
    $('g-rt2-note').textContent = `This computer falls behind at ${at(xRt2)}; a production router between ${fmt(round(xLo))} and ${at(xHi)}; a top-end router (~${fmt(top.value / 1e6)}M/s, estimate) at about ${at(xTop)}.`;

    const ins = (h) => per(h, S).hw, zeb = (h) => 2 * zebraAt(leavesFor(h)), xZeb = crossRobots(ins, zeb), xHw = crossRobots(ins, () => hw.value);
    plot('g-fdb', {...common, ymax: Math.max(ins(GRAPH_MAX), hw.value) * 1.15,
      zone: {fn: zeb, label: 'zebra too slow'},
      hlines: [{y: hw.value, label: `switch hardware: ${short(hw.value)}/s`, cls: 'prod', right: true}],
      lines: [{cls: 'zebra', pts: xs.map((h) => ({x: h, y: zeb(h)})), from: measuredMax, end: 'zebra, this computer'}, {cls: 's2', pts: xs.map((h) => ({x: h, y: ins(h)})), from: measuredMax}],
      marks: wmarks(ins), labels: [wlabel(ins, 's2', `large: ${short(ins(big))}/s`)],
      vlines: vline(xZeb, `zebra: ${short(round(xZeb))}`).concat(vline(xHw, `hardware: ${short(round(xHw))}`, 'prod')), ytitle: 'entries per second'});
    $('g-fdb-note').textContent = `zebra on this computer falls behind at ${at(xZeb)}; switch hardware (${short(hw.value)}/s) at ${at(xHw)}. The Linux kernel installs ${short(kern.value)}–${short(kern.high)}/s.`;

    const held = (h) => per(h, S).held, hold = o.hold || [], xInet = crossRobots(held, () => inet.value);
    plot('g-hold', {...common, ymax: Math.max(held(GRAPH_MAX), inet.value) * 1.12,
      zone: {fn: () => inet.value, label: 'more than a full Internet table'},
      hlines: [{y: inet.value, label: `~1M: full Internet table`, cls: 'limit'}, {y: old.value, label: `older router sizing: ${short(old.value)}`, cls: 'warn'}],
      lines: [{cls: 's0', pts: xs.map((h) => ({x: h, y: held(h)})), from: measuredMax}],
      dots: o.runs.filter((r) => r.spines === S).map((r) => ({x: r.hosts, y: r.paths_per_leaf, cls: 's0', tip: `measured: ${fmt(r.paths_per_leaf)} routes, ${fmt(r.leaf_bgpd_rss_kb / 1024, 1)} MB`}))
        .concat(hold.filter((r) => r.spines === S).map((r) => ({x: r.hosts, y: r.paths_per_leaf, cls: 's0', tip: `measured: ${fmt(r.paths_per_leaf)} routes`}))),
      marks: wmarks(held), labels: [wlabel(held, 's0', `large: ${short(held(big))}`, -12)],
      vlines: vline(xInet, `full: ${short(round(xInet))}`), ytitle: 'routes stored per leaf'});
    $('g-hold-note').textContent = `Reaches a full Internet table (~1M routes) at ${at(xInet)}. The large warehouse stores ${short(held(big))} (${sizeMB(memMB(held(big)))} in FRR, about ${fmt(Math.round(mem.k * 102.4) * 10)} bytes per route).`;

    const mac = (h) => h;
    plot('g-mac', {...common, ymax: GRAPH_MAX * 1.1, height: 340,
      zone: {fn: () => spec.value, label: 'too big for a typical leaf'},
      hlines: [{y: spec.value, label: `typical leaf: ${short(spec.value)}`, cls: 'limit'}, {y: nexus.value, label: `Cisco Nexus 9300-FX: ${short(nexus.value)}`, cls: 'warn'}],
      lines: [{cls: 's0', pts: xs.map((h) => ({x: h, y: mac(h)}))}],
      marks: wmarks(mac), labels: [wlabel(mac, 's0', `large: ${short(big)}`)],
      vlines: vline(spec.value, `typical: ${short(spec.value)}`).concat(vline(nexus.value, `Nexus: ${short(nexus.value)}`, 'prod')), ytitle: 'MAC addresses per leaf'});
    $('g-mac-note').textContent = `A typical leaf switch is full at ${short(spec.value)} robots, a Cisco Nexus 9300-FX at ${short(nexus.value)}; a router-class Arista 7280R holds ${short(arista.value)}.`;

    // ---- measured RT2 vs UPDATE (Cost per move tab)
    const runs = o.runs, bySize = {}; runs.forEach((r) => { (bySize[r.spines] = bySize[r.spines] || []).push(r); });
    const sizes = Object.keys(bySize).map(Number).sort((a, b) => a - b), avg = (l, k) => l.reduce((a, r) => a + r[k], 0) / (l.length || 1);
    const counted = {}; (o.rt2_counted || []).forEach((r) => { counted[r.spines] = r; });
    const rt2Of = (s) => counted[s] ? counted[s].adverts_per_leaf + counted[s].withdrawals_per_leaf : 4 * bySize[s][0].hosts * s;
    groupBars('g-msgs', sizes.map((s) => ({label: sp(s), sub: `${fmt(4 * s)} leaves, ${fmt(bySize[s][0].hosts)} robots`, bars: [
      {v: rt2Of(s), cls: 'b0', tip: `${sp(s)}: ${fmt(rt2Of(s))} RT2 routes per leaf` + (counted[s] ? ' (counted with BMP)' : '')},
      {v: avg(bySize[s], 'move_updates_per_leaf'), cls: 'b1', tip: `${sp(s)}: ${fmt(avg(bySize[s], 'move_updates_per_leaf'))} UPDATE messages per leaf`}]})), {ytitle: 'per leaf'});
    const rpu = (s) => rt2Of(s) / avg(bySize[s], 'move_updates_per_leaf');
    $('g-msgs-note').textContent = `Routes grow with robots × spines; UPDATEs grow faster: ${fmt(rpu(sizes[0]))} routes per UPDATE at ${sp(sizes[0])}, ${fmt(rpu(sizes[sizes.length - 1]), 1)} at ${sp(sizes[sizes.length - 1])}.`;

    // ---- continuous movement (Continuous moves tab)
    const knee = o.knee || [];
    $('knee-empty').hidden = knee.length > 0;
    stripChart('knee-chart', knee);
    const kt = $('knee-table').tBodies[0]; kt.replaceChildren();
    knee.forEach((k) => { const tr = kt.insertRow(); tr.className = k.caught_up ? 'ok-row' : 'bad-row';
      [k.spines, fmt(k.hosts), k.seed || 1, fmt(k.achieved_moves_s), k.updates_per_leaf_s == null ? '—' : fmt(k.updates_per_leaf_s),
       k.caught_up ? `right after ${fmt(k.catch_up_s, 1)} s` : `${k.stuck_entries == null ? '' : fmt(k.stuck_entries) + ' '}entries stuck`, k.run].forEach((v) => { tr.insertCell().textContent = v; }); });
    const stuck = knee.filter((k) => !k.caught_up), clean = knee.filter((k) => k.caught_up);
    if (knee.length) {
      // Per spine count: the fastest clean run; every run above it got stuck.
      const above = [...new Set(knee.map((k) => k.spines))].sort((a, b) => a - b).map((s) => {
        const mine = knee.filter((k) => k.spines === s), ok = Math.max(0, ...mine.filter((k) => k.caught_up).map((k) => k.achieved_moves_s));
        return mine.some((k) => !k.caught_up && k.achieved_moves_s > ok) ? `${fmt(ok)} moves/s with ${sp(s)}` : null; }).filter(Boolean);
      const worst = Math.max(0, ...stuck.map((k) => k.stuck_entries || 0));
      $('knee-note').textContent = stuck.length
        ? `Stuck in ${stuck.length} of ${knee.length} runs, up to ${fmt(worst)} wrong entries.` + (above.length ? ` Every run above ${above.join(' or ')} got stuck.` : '') + ' One frame from each robot repairs it.'
        : 'Every run ended with every leaf right.';
    }

    // ---- sources
    const ct = $('proj-capacity').tBodies[0]; ct.replaceChildren();
    const rows = [['FRR bgpd route processing', `${fmt(C)} RT2/s`, 'This computer', null],
      ['FRR zebra FDB installs', `${fmt(zebraAt(2))}/s at 2 leaves, ${fmt(zebraAt(16))}/s at 16`, 'This computer', null],
      ['FRR bgpd memory', mem ? `${fmt(Math.round(mem.k * 102.4) * 10)} bytes per route` : '—', 'This computer', null]];
    ['rib_rate', 'rib_top', 'cisco_install', 'inet_table', 'old_guidance', 'spectrum_mac', 'nexus_mac', 'arista_mac', 'cumulus_dad', 'kernel_fdb', 'frr_ipv4'].forEach((id) => { const c = cap(id); if (c) rows.push([c.what, `${fmt(c.value)}${c.high ? '–' + fmt(c.high) : ''} ${c.unit}`, c.source, c.url]); });
    rows.forEach(([what, value, source, url]) => {
      const tr = ct.insertRow(); [what, value].forEach((v) => { tr.insertCell().textContent = v; });
      const td = tr.insertCell();
      if (url) { const a = document.createElement('a'); a.href = url; a.target = '_blank'; a.rel = 'noopener'; a.className = 'text-link'; a.textContent = source + ' ↗'; td.append(a); } else td.textContent = source;
    });
  }
  // ---------------------------------------------------------------- planes tab
  let planes = null;
  const PROD_RIB = 62639;  // Cisco NCS5500 route processing, route changes/s (scaling_projection.CAPACITY)
  const designName = (p, s, sep = '\n') => `${p} plane${p === 1 ? '' : 's'}${sep}${s} spine${s === 1 ? '' : 's'}${p > 1 ? ' each' : ''}`;
  function fillTable(id, rowsOfCells) {
    const body = $(id).tBodies[0]; body.replaceChildren();
    rowsOfCells.forEach((cells) => { const tr = body.insertRow(); cells.forEach((v) => { tr.insertCell().textContent = v; }); });
  }
  function planesRender() {
    const o = planes; if (!o) return;
    // One move of every robot: route counts against the model, and leaf CPU.
    const ds = o.designs || [];
    $('pl-burst-empty').hidden = ds.length > 0;
    if (ds.length) {
      pairBars('pl-routes', ds.map((d) => ({label: designName(d.planes, d.spines_per_plane), a: d.model / 1000, b: d.routes_per_leaf / 1000,
        tip: `${designName(d.planes, d.spines_per_plane, ', ')}: model ${fmt(d.model)}, measured ${fmt(d.routes_per_leaf)} route changes per leaf`})),
        {digits: 0, names: ['model', 'measured'], ytitle: 'thousands per leaf, one move of every robot'});
      bars('pl-cpu', ds.map((d) => ({label: designName(d.planes, d.spines_per_plane), v: d.leaf_bgpd_cpu, cls: d.planes > 1 ? 'b1' : 'b0',
        title: `${designName(d.planes, d.spines_per_plane, ', ')}: ${fmt(d.leaf_bgpd_cpu, 2)} s of leaf bgpd CPU, ${fmt(d.updates_per_leaf)} UPDATEs per leaf`})),
        {digits: 2, unit: ' s', ytitle: 'seconds per leaf'});
      const ctl = ds.find((d) => d.planes === 1 && d.spines_per_plane === 2), best = ds[ds.length - 1];
      $('pl-burst-note').textContent = ctl && best.planes > 1
        ? `Measured route changes match the model exactly. Against one plane with the same 2 spines per leaf, ${best.planes} planes cut leaf bgpd CPU by ${fmt(100 * (1 - best.leaf_bgpd_cpu / ctl.leaf_bgpd_cpu))}% and UPDATEs by ${fmt(100 * (1 - best.updates_per_leaf / ctl.updates_per_leaf))}%.`
        : '';
      fillTable('pl-burst-table', ds.map((d) => [designName(d.planes, d.spines_per_plane, ', ') + ` (${d.leaves_per_plane} leaves${d.planes > 1 ? ' each' : ''})`, fmt(d.hosts),
        `${fmt(d.routes_per_leaf)} (model ${fmt(d.model)})`, fmt(d.updates_per_leaf), fmt(d.leaf_bgpd_cpu, 2) + ' s', fmt(d.leaf_zebra_cpu, 2) + ' s',
        fmt(d.spine_bgpd_cpu, 2) + ' s', fmt(d.converge_s, 1) + ' s', fmt(d.leaf_bgpd_rss_mb, 0) + ' MB', d.all_correct ? `yes (${d.runs} runs)` : 'no']));
    }

    // Continuous moves: busiest leaf at the two rates, per design.
    const ss = o.sustained || [];
    $('pl-busy-empty').hidden = ss.length > 0;
    if (ss.length) {
      const groups = {};
      ss.forEach((r) => { const k = r.label.replace(/-r\d+$/, ''); (groups[k] = groups[k] || []).push(r); });
      const ordered = Object.values(groups).map((rs) => rs.sort((a, b) => a.offered_moves_s - b.offered_moves_s))
        .sort((a, b) => (a[0].hosts < 2000) - (b[0].hosts < 2000) || a[0].planes - b[0].planes || b[0].spines_per_plane - a[0].spines_per_plane);
      const name = (r) => r.hosts < 2000 ? `one ${r.leaves_per_plane}-leaf plane\nalone (${fmt(r.hosts)} robots)` : designName(r.planes, r.spines_per_plane);
      pairBars('pl-busy', ordered.filter((rs) => rs.length === 2).map(([lo, hi]) => ({label: name(lo), a: 100 * lo.leaf_bgpd_busy_max, b: 100 * hi.leaf_bgpd_busy_max,
        tip: `${name(lo).replace('\n', ' ')}: ${fmt(100 * lo.leaf_bgpd_busy_max, 1)}% busy at ${fmt(lo.offered_moves_s)} moves/s, ${fmt(100 * hi.leaf_bgpd_busy_max, 1)}% at ${fmt(hi.offered_moves_s)}`})),
        {digits: 1, unit: '%', names: ['lower rate', 'higher rate'], ytitle: 'busiest leaf bgpd, % of one core'});
      const top = ss.filter((r) => r.offered_moves_s === 1500), ref = top.find((r) => r.planes === 1 && r.spines_per_plane === 4), many = top.filter((r) => r.planes > 1).sort((a, b) => b.planes - a.planes)[0];
      $('pl-busy-note').textContent = ref && many
        ? `At 1,500 moves/s the busiest leaf was ${fmt(100 * ref.leaf_bgpd_busy_max)}% busy on the original fabric and ${fmt(100 * many.leaf_bgpd_busy_max, 1)}% with ${many.planes} planes. `
          + `Robots stuck: ${fmt(ss.reduce((a, r) => a + (r.stuck_robots || 0), 0))} in all runs.` : '';
      fillTable('pl-busy-table', ordered.flat().map((r) => [name(r).replace('\n', ' '), fmt(r.routers), fmt(r.offered_moves_s), fmt(r.achieved_moves_s, 0),
        fmt(r.route_changes_per_leaf_s), fmt(100 * r.leaf_bgpd_busy_max, 1) + '%', fmt(r.catch_up_s, 2) + ' s', fmt(r.stuck_robots), r.run]));
    }

    // Plane-down: share of each plane's entries that are right, over time.
    const pd = o.plane_down;
    $('pl-down-empty').hidden = !!pd;
    if (pd) {
      const keys = Object.keys(pd.planes);
      const rows = pd.timeline.map((row) => Object.fromEntries([['t', row.t], ...keys.map((p) => ['p' + p, row[p] && row[p][1] ? 100 * row[p][0] / row[p][1] : null])]));
      lineChart('pl-down', rows, 't', keys.map((p, k) => ({key: 'p' + p, label: `plane ${+p + 1}${pd.planes[p].victim ? ' (spines stopped)' : ''}`, cls: k ? 's2' : 's0'})),
        {digits: 0, unit: '%', maxY: 100, ytitle: 'correct entries', xtitle: `seconds · spines stopped ${fmt(pd.fault_at_s, 1)} s to ${fmt(pd.undone_at_s, 1)} s`, xunit: 's', xdigits: 0, labelSeries: -1});
      const s = pd.setup || {}, victim = pd.planes[String(pd.victim_plane)] || {};
      $('pl-down-sub').textContent = `${s.planes || keys.length} planes, ${fmt(s.hosts || pd.moves)} robots: plane ${+pd.victim_plane + 1}'s spines (${pd.victim_spines.join(', ')}) stopped mid-move, started again ${fmt(pd.undone_at_s - pd.fault_at_s, 0)} s later.`;
      const healthy = keys.filter((p) => !pd.planes[p].victim);
      $('pl-down-note').textContent = `The other plane${healthy.length === 1 ? ' stayed' : 's stayed'} 100% correct with normal CPU and no session drop; plane ${+pd.victim_plane + 1} was correct again ${fmt(victim.recovered_s - pd.undone_at_s, 1)} s after its spines returned.`;
      fillTable('pl-down-table', keys.map((p) => { const v = pd.planes[p], cpu = Object.values(v.leaf_bgpd_cpu_s || {});
        return [`Plane ${+p + 1}`, v.victim ? pd.victim_spines.join(', ') : '—', v.victim ? 'after recovery' : fmt(v.correct_s, 1) + ' s',
          fmt(100 * v.lowest_correct_while_down) + '%', v.victim && v.recovered_s != null ? fmt(v.recovered_s - pd.undone_at_s, 1) + ' s' : '—',
          fmt(cpu.reduce((a, b) => a + b, 0) / (cpu.length || 1), 2) + ' s']; }));
      const spin = pd.victim_leaf_bgpd_while_down;
      $('pl-spin-note').textContent = spin && spin.top ? `The stopped plane's leaves spend their CPU retrying the dead spines: on ${spin.leaf}, `
        + spin.top.slice(0, 3).map((t) => `${t[1] === 'TOTAL' ? t[0] : t[1]} ${fmt(t[2] / 1000, 1)} s (${fmt(t[3])} calls)`).join(', ')
        + ' while the spines were down. The same happens with one plane when one spine\'s bgpd stops.' : '';
    }
    planesScale();
  }
  // Route changes per leaf per second at warehouse scale, against this lab's FRR rate and a production route processor.
  function planesScale() {
    const o = planes; if (!o) return;
    const robots = +$('pl-robots').value, every = +$('pl-every').value, moves = robots / every, frr = o.frr_changes_per_cpu_s;
    const designs = [[1, 4], [1, 2], [2, 2], [4, 2], [10, 2], [10, 1]];
    const verdict = (need, cap) => cap ? `${need <= cap ? 'fits' : 'over'} (${fmt(100 * need / cap)}%)` : '—';
    fillTable('pl-scale-table', designs.map(([p, s]) => { const need = 4 * s * moves / p; return [designName(p, s, ', '), fmt(need), verdict(need, frr), verdict(need, PROD_RIB)]; }));
    const fitsFrr = designs.filter(([p, s]) => 4 * s * moves / p <= frr).map(([p, s]) => designName(p, s, ' '));
    $('pl-scale-note').textContent = `${fmt(robots)} robots each moving every ${every} s is ${fmt(moves)} moves/s. `
      + (fitsFrr.length ? `On this lab's FRR, a leaf keeps up with: ${fitsFrr.join('; ')}.` : 'No design shown keeps an FRR leaf below one core.');
    $('pl-scale-foot').textContent = frr ? `This lab's rate: a leaf's bgpd handled about ${fmt(frr)} route changes per CPU-second in the continuous-move runs (median; ${fmt(o.frr_changes_per_cpu_s_range[0])}–${fmt(o.frr_changes_per_cpu_s_range[1])}). `
      + 'Percentages are the share of one core (FRR) or of the published rate (production). Hardware installs (2 per move) do not depend on the design.' : '';
  }
  async function planesRefresh() {
    try { const o = await fetchChanged('/bgp-faults/planes'); if (!o) return; planes = o; planesRender(); } catch (err) { /* keep the last picture */ }
  }

  async function projRefresh() {
    try { const o = await fetchChanged('/bgp-faults/projection'); if (!o) return; proj = o; projRender(); } catch (err) { /* keep the last picture */ }
  }

  document.querySelectorAll('.tabs button').forEach((b) => b.addEventListener('click', () => {
    document.querySelectorAll('.tabs button').forEach((o) => o.setAttribute('aria-selected', o === b));
    tipBox.hidden = true;
    ['proj', 'moves', 'cost', 'planes', 'faults', 'inspect'].forEach((t) => { $('tab-' + t).hidden = t !== b.dataset.tab; });
    try { localStorage.setItem('bgp-faults-tab', b.dataset.tab); } catch (err) { /* private window */ }
  }));
  try { const t = localStorage.getItem('bgp-faults-tab'), b = t && document.querySelector(`.tabs button[data-tab=${t}]`); if (b) b.click(); } catch (err) { /* keep the first tab */ }
  $('spine-hosts').addEventListener('change', spineRender);
  $('host-traffic-mode').addEventListener('change', renderHosts);
  staggeredDadRefresh(); setInterval(staggeredDadRefresh, 15000);
  robotDadWaitRefresh(); setInterval(robotDadWaitRefresh, 15000);
  refresh(); setInterval(refresh, 5000); spineRefresh(); setInterval(spineRefresh, 30000); overviewRefresh(); setInterval(overviewRefresh, 30000); hostsRefresh(); setInterval(hostsRefresh, 30000); bmpRefresh(); setInterval(bmpRefresh, 30000); robotsRefresh(); setInterval(robotsRefresh, 30000); batchRefresh(); setInterval(batchRefresh, 30000); packRefresh(); setInterval(packRefresh, 60000); mraiRefresh(); setInterval(mraiRefresh, 60000); dadRefresh(); projRefresh(); setInterval(projRefresh, 30000); planesRefresh(); setInterval(planesRefresh, 60000); ['pl-robots', 'pl-every'].forEach((id) => $(id).addEventListener('change', planesScale)); ['wh-preset', 'wh-mpm'].forEach((id) => $(id).addEventListener('change', projRender));
})();
