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
  const order = (routers) => [...routers].sort((a, b) => (a.startsWith('spine') ? 0 : 1) - (b.startsWith('spine') ? 0 : 1) || a.localeCompare(b, 'en', {numeric: true}));

  // Spines on the top row, leaves on the bottom row, every leaf linked to every spine.
  function fabric(check) {
    const box = $('fabric'); box.replaceChildren();
    const routers = order(check.routers), spines = routers.filter((r) => r.startsWith('spine')), leaves = routers.filter((r) => !r.startsWith('spine'));
    const W = 860, H = 250, w = 128, h = 52;
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const xs = (list, i) => W / (list.length + 1) * (i + 1);
    spines.forEach((s, i) => leaves.forEach((l, j) => el('line', {class: 'link', x1: xs(spines, i), y1: 30 + h, x2: xs(leaves, j), y2: 160}, svg)));
    const draw = (name, x, y) => {
      const wrong = check.per_router[name] || 0;
      const g = el('g', {class: 'node' + (wrong ? ' bad' : '') + (check.on.includes(name) ? ' trig' : '')}, svg);
      el('rect', {x: x - w / 2, y, width: w, height: h, rx: 8}, g);
      el('text', {class: 'name', x, y: y + 22, 'text-anchor': 'middle'}, g, name);
      el('text', {class: 'count' + (wrong ? '' : ' ok'), x, y: y + 41, 'text-anchor': 'middle'}, g, wrong ? fmt(wrong) + ' wrong' : 'correct');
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
    if (!run) { $('check-title').textContent = 'No fault runs yet'; $('summary').textContent = 'Start one with the controls on the right.'; return; }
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
      ? `${fmt(c.problems)} wrong entries on ${wrongRouters.length} of ${c.routers.length} routers` + (c.has_later ? ', still there 45 s after the network settled.' : '.')
      : `Every one of the ${c.routers.length} routers has the right route for all ${fmt(c.hosts)} robots.`;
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
    $('fault-command').textContent = f ? (f.command === 'none' ? 'Nothing is done to bgpd; use it as the baseline.' : `Runs: ${f.command}`) : '';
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
    $('spine-size-note').textContent = `${fmt(+sel.value)} robots, every one moving once.`;
    // The packing and wait-timer sections were measured at 4,000 robots only.
    ['pack-wrap', 'mrai-wrap'].forEach((id) => { $(id).dataset.size = sel.value === '4000' ? 'ok' : 'other'; });
    applySizeFilter();
    const rows = spineData[sel.value], m = METRICS.find((x) => x.id === spineMetric);
    const pick = $('spine-metrics'); pick.replaceChildren(...METRICS.map((x) => {
      const b = document.createElement('button'); b.type = 'button'; b.textContent = x.label; b.setAttribute('aria-pressed', x.id === spineMetric);
      b.addEventListener('click', () => { spineMetric = x.id; spineRender(); }); return b; }));
    const first = rows[0], last = rows[rows.length - 1], prop = (r) => first[m.id] * r.spines / first.spines;
    const grew = last[m.id] / first[m.id], spinesGrew = last.spines / first.spines;
    $('spine-summary').textContent = `${first.spines} to ${last.spines} spines is ${fmt(spinesGrew, 1)} times the spines and ${fmt(grew, 1)} times the ${m.label.startsWith('UPDATE') ? m.label : m.label.toLowerCase()}`
      + (grew > spinesGrew * 1.15 ? ': faster than the spine count.' : grew < spinesGrew * 0.85 ? ': slower than the spine count.' : ': in step with the spine count.');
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
    const split = spineRoutes[sel.value] || [];
    $('spine-routes-wrap').hidden = split.length < 2;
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
    const W = 860, rowH = 38, L = 360, R = 190, H = rows.length * rowH + 6, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const most = Math.max(...rows.map((r) => r.tries)), unit = (W - L - R) / most;
    rows.forEach((r, i) => {
      const y = i * rowH + 5;
      el('text', {class: 'lab', x: L - 12, y: y + 17, 'text-anchor': 'end'}, svg, name(r));
      el('rect', {class: 'track', x: L, y, width: r.tries * unit, height: 24, rx: 5}, svg);
      if (r.hits) el('rect', {class: 'hit', x: L, y, width: r.hits * unit, height: 24, rx: 5}, svg);
      el('text', {class: 'num', x: L + r.tries * unit + 10, y: y + 17}, svg, `${r.hits} of ${r.tries} ${r.tries === 1 ? 'try' : 'tries'} went wrong`);
      hit(svg, {x: 0, y: y - 4, width: W, height: rowH}, `${name(r)}: ${r.hits} of ${r.tries} ${r.tries === 1 ? 'try' : 'tries'} ended with wrong routes` + (r.worst ? `; the worst left ${fmt(r.worst)} wrong entries` : ''));
    });
  }
  function stallChart(rows) {
    const box = $('ov-stall'); box.replaceChildren(); if (!rows.length) return;
    const bySize = {}; rows.forEach((r) => { (bySize[r.hosts] = bySize[r.hosts] || []).push(r.held_s); });
    const pts = Object.keys(bySize).map(Number).sort((a, b) => a - b).map((h) => ({hosts: h, max: Math.max(...bySize[h]), min: Math.min(...bySize[h]), n: bySize[h].length}));
    const W = 860, H = 300, L = 56, R = 30, T = 26, B = 50, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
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
    el('text', {x: 4, y: 14}, svg, 'seconds bgpd was held');
  }
  async function overviewRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/overview'); } catch (err) { return; } if (!o) return;
    if (!(o.faults || []).length) return;
    const wrong = o.faults.filter((f) => f.hits), clean = o.faults.filter((f) => !f.hits);
    tryBars('ov-faults', wrong, (r) => r.label.length > 48 ? r.label.slice(0, 47) + '…' : r.label);
    $('ov-clean').textContent = clean.length ? `Always ended clean (${clean.reduce((n, f) => n + f.tries, 0)} tries): ` + clean.map((f) => f.label.charAt(0).toLowerCase() + f.label.slice(1)).join('; ') + '.' : '';
    tryBars('ov-hosts', o.softin_by_hosts, (r) => fmt(r.hosts) + ' robots');
    stallChart(o.stalls || []);
    const box = $('ov-split'); box.replaceChildren();
    const s = (o.splits || [])[0];
    const tile = (big, small) => { const d = document.createElement('div'), b = document.createElement('strong'), t = document.createElement('span'); b.textContent = big; t.textContent = small; d.append(b, t); return d; };
    if (s) box.append(tile(`${fmt(s.split_routes)} of ${fmt(s.routes)}`, 'routes were split'), tile(fmt(s.median_s, 2) + ' s', 'typical duration'), tile(fmt(s.max_s, 2) + ' s', 'longest'));
    else box.append(tile('—', 'no split-route run saved'));
  }


  // ---- shared chart helpers for the scaling tabs
  // Lines over a numeric x. series: [{key, label, cls}], ref: optional {value, label} horizontal line.
  function lineChart(id, rows, xKey, series, opt = {}) {
    const box = $(id); box.replaceChildren(); if (!rows.length) return;
    const W = 860, H = 360, L = 70, R = 30, T = 34, B = 56, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const has = (r, s) => r[s.key] != null && !Number.isNaN(r[s.key]);
    const maxX = Math.max(...rows.map((r) => r[xKey]));
    const maxY = Math.max(opt.ref ? opt.ref.value : 0, ...rows.flatMap((r) => series.filter((s) => has(r, s)).map((s) => r[s.key]))) * 1.18 || 1;
    const d = opt.digits == null ? 1 : opt.digits, unit = opt.unit || '';
    const x = (v) => L + (W - L - R) * v / (maxX || 1), y = (v) => T + (H - T - B) * (1 - v / maxY);
    if (opt.ytitle) el('text', {x: 4, y: 16}, svg, opt.ytitle);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 4, 'text-anchor': 'end'}, svg, fmt(v, maxY < 20 ? 1 : 0) + unit); }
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
    const W = 860, H = 340, L = 70, R = 20, T = 30, B = 62, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const maxY = Math.max(...groups.flatMap((g) => [g.a, g.b])) * 1.18 || 1, y = (v) => T + (H - T - B) * (1 - v / maxY);
    const gw = (W - L - R) / groups.length, bw = Math.min(70, gw / 2 - 14), d = opt.digits == null ? 1 : opt.digits;
    if (opt.ytitle) el('text', {x: 4, y: 16}, svg, opt.ytitle);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 4, 'text-anchor': 'end'}, svg, fmt(v, maxY < 20 ? 1 : 0)); }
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
  }

  // One bar per group, value labelled on top. rows: [{label, v}]
  function bars(id, rows, opt = {}) {
    const box = $(id); box.replaceChildren(); if (!rows.length) return;
    const W = 860, H = 330, L = 70, R = 20, T = 30, B = 62, svg = el('svg', {viewBox: `0 0 ${W} ${H}`}, box);
    const maxY = (opt.max || Math.max(...rows.map((r) => r.v)) * 1.18) || 1, y = (v) => T + (H - T - B) * (1 - v / maxY);
    const gw = (W - L - R) / rows.length, bw = Math.min(80, gw - 24), unit = opt.unit || '', d = opt.digits || 0;
    if (opt.ytitle) el('text', {x: 4, y: 16}, svg, opt.ytitle);
    for (let i = 0; i <= 4; i++) { const v = maxY * i / 4; el('line', {class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v)}, svg); el('text', {x: L - 8, y: y(v) + 4, 'text-anchor': 'end'}, svg, fmt(v) + unit); }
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
      pairBars('robot-routes', routes.map((r) => ({label: `${fmt(r.hosts)} robots`, a: r.adverts, b: r.withdrawals,
        tip: `${fmt(r.hosts)} robots: ${fmt(r.adverts)} advertisements and ${fmt(r.withdrawals)} withdrawals (${fmt(r.adverts_per_move, 0)} and ${fmt(r.withdrawals_per_move, 0)} per robot)`})),
        {digits: 0, ytitle: 'routes, whole fabric', names: ['advertisements', 'withdrawals']});
      const l = routes[routes.length - 1];
      $('robot-routes-note').textContent = `Grows in a straight line with the robots: about ${fmt(l.adverts_per_move, 0)} advertisements and ${fmt(l.withdrawals_per_move, 0)} withdrawals for each robot that moves, at every size.`;
    }
    if (msgs.length) {
      msgs.forEach((r) => { r.updates_tip = `${fmt(r.hosts)} robots: ${fmt(r.updates)} UPDATE messages (${fmt(r.updates_per_move, 2)} per robot)`; });
      lineChart('robot-msgs', msgs, 'hosts', [{key: 'updates', label: 'UPDATE messages', cls: 's0'}], {digits: 0, ytitle: 'UPDATE messages, all routers', xtitle: 'number of robots', xunit: 'robots'});
      const lo = Math.min(...msgs.map((r) => r.updates_per_move)), hi = Math.max(...msgs.map((r) => r.updates_per_move));
      $('robot-msgs-note').textContent = `UPDATE messages per robot that moved: ${msgs.map((r) => `${fmt(r.updates_per_move, 2)} at ${fmt(r.hosts)} robots`).join(', ')}. `
        + (hi < 1.5 ? `About ${fmt((lo + hi) / 2, 1)} per robot at every size, though each robot changes 72 routes: each UPDATE packs many robots' routes.` : '');
    }
  }

  async function packRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/packing'); } catch (err) { return; } if (!o) return;
    const rows = (o.rows || []).filter((r) => r.hosts === 4000);
    $('pack-wrap').dataset.has = rows.length < 2 ? 'no' : 'yes'; applySizeFilter(); if (rows.length < 2) return;
    bars('pack-chart', rows.map((r) => ({label: `${r.spines} spine${r.spines === 1 ? '' : 's'}`, v: r.routes_per_message,
      title: `${r.spines} spine${r.spines === 1 ? '' : 's'}: ${fmt(r.routes_per_message, 1)} routes per UPDATE (${fmt(r.messages)} messages for ${fmt(r.routes)} routes)`})), {digits: 0, ytitle: 'routes per UPDATE message'});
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
    const rows = o.rows || [];
    $('staggered-dad-status').textContent = `${o.status} · ${rows.length} / ${o.planned_runs} completed.`;
    const mean = (list) => list.length ? list.reduce((a, r) => a + r.peak_flags, 0) / list.length : null;
    const groups = [40, 400, 2000, 4000].map((hosts) => ({label: `${fmt(hosts)} robots`,
      a: mean(rows.filter((r) => r.hosts === hosts && r.timer_s === 0)),
      b: mean(rows.filter((r) => r.hosts === hosts && r.timer_s === 1))})).filter((r) => r.a != null && r.b != null);
    if (groups.length) pairBars('staggered-dad-flags', groups, {digits: 0, ytitle: 'peak duplicate-MAC flags (average across repeats)', names: ['0 s timer', '1 s timer']});
    else $('staggered-dad-flags').textContent = 'Awaiting a completed 0 s / 1 s pair; individual results appear below.';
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
    $('robot-dad-wait-status').textContent = `${o.status} · ${rows.length} / ${o.planned_runs} runs finished. Only completed runs are plotted.`;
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
      if (points.length) lineChart(id, points, 'round', [{key: 't0', label: '0 s timer', cls: 's0'}, {key: 't1', label: '1 s timer', cls: 's2'}], {digits: 0, ytitle: 'duplicate-MAC flags across 4 leaves', xtitle: 'movement round', xunit: 'round'});
      else $(id).textContent = 'Awaiting completed runs; no DAD result yet.';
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
    const comparisons = [4, 6].map((sp) => {
      const base = rows.find((r) => r.spines === sp && r.mrai_s === 0 && !r.earlier);
      const one = rows.find((r) => r.spines === sp && r.mrai_s === 1);
      return base && one && base.messages > 0 ? `${sp} spines: ${fmt(base.messages)} → ${fmt(one.messages)} UPDATEs with 1 s (${fmt(100 * (1 - one.messages / base.messages), 0)}% fewer)` : null;
    }).filter(Boolean);
    if ($('robot-wait-summary')) $('robot-wait-summary').textContent = comparisons.length ? comparisons.join(' · ') + '. Matched sweep runs; DAD reduction not measured.' : 'No matched 0 s / 1 s measurements available yet.';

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
    lineChart('mrai-msgs', wide('messages'), 'wait', series, {digits: 0, ytitle: 'UPDATE messages for the move', xtitle: 'wait between UPDATE runs (seconds)', xunit: 's wait', labelAll: true});
    if ($('robot-mrai-msgs')) lineChart('robot-mrai-msgs', wide('messages'), 'wait', series, {digits: 0, ytitle: 'UPDATE messages for the move', xtitle: 'wait between UPDATE runs (seconds)', xunit: 's wait', labelAll: true});
    lineChart('mrai-cpu', wide('bgpd_cpu_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: 'bgpd CPU seconds for the move, all routers added', xtitle: 'wait between UPDATE runs (seconds)', xunit: 's wait', labelAll: true});
    if ($('robot-mrai-cpu')) lineChart('robot-mrai-cpu', wide('bgpd_cpu_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: 'bgpd CPU seconds for the move, all routers added', xtitle: 'wait between UPDATE runs (seconds)', xunit: 's wait', labelAll: true});
    lineChart('mrai-time', wide('converge_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: 'seconds until every leaf is right', xtitle: 'wait between UPDATE runs (seconds)', xunit: 's wait', labelAll: true});
    if ($('robot-mrai-time')) lineChart('robot-mrai-time', wide('converge_s'), 'wait', series, {digits: 0, unit: ' s', ytitle: 'seconds until every leaf is right', xtitle: 'wait between UPDATE runs (seconds)', xunit: 's wait', labelAll: true});
    const body = $('mrai-table').tBodies[0]; body.replaceChildren();
    rows.forEach((r) => { const tr = body.insertRow();
      [r.spines, r.mrai_s + ' s' + (r.earlier ? ' (earlier spine run)' : ''), fmt(r.messages), fmt(r.routes_per_message, 0), fmt(r.routes), r.converge_s == null ? 'not within the limit' : fmt(r.converge_s, 1) + ' s', fmt(r.bgpd_cpu_s, 0) + ' s'].forEach((v) => { tr.insertCell().textContent = v; }); });
  }

  async function batchRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/batch-size'); } catch (err) { return; } if (!o) return;
    const rows = o.sizes || []; $('batch-empty').hidden = !!rows.length; if (!rows.length) return;
    const lab = (r) => `${fmt(r.moved_per_round)} per round`;
    pairBars('batch-routes', rows.map((r) => ({label: lab(r), a: r.adverts_per_move, b: r.withdrawals_per_move})), {digits: 0, ytitle: 'routes per robot that moved', names: ['advertisements', 'withdrawals']});
    const m = rows.filter((r) => r.updates_per_move != null);
    bars('batch-msgs', m.map((r) => ({label: lab(r), v: r.updates_per_move, title: `${fmt(r.moved_per_round)} robots per round: ${fmt(r.updates_per_move, 2)} UPDATE messages per robot`})), {digits: 2, ytitle: 'UPDATE messages per robot that moved'});
    const f = rows[0], l = rows[rows.length - 1];
    $('batch-note').textContent = `Routes per robot: ${fmt(f.adverts_per_move, 0)} advertisements at ${fmt(f.moved_per_round)} per round, ${fmt(l.adverts_per_move, 0)} at ${fmt(l.moved_per_round)}. `
      + (m.length > 1 ? `Messages per robot: ${fmt(m[0].updates_per_move, 2)} at ${fmt(m[0].moved_per_round)} per round, ${fmt(m[m.length - 1].updates_per_move, 2)} at ${fmt(m[m.length - 1].moved_per_round)}.` : '');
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
    $('host-traffic-note').textContent = traffic
      ? 'Robots sending traffic: a real Ethernet frame from each robot at its current leaf. Frame intervals are shown on each bar; bridge MAC ageing is 300 seconds. These runs are kept separate from silent robots.'
      : 'Silent robots: locations are injected at each move, with no traffic between moves. The harness uses one-day MAC ageing. These runs are kept separate from robots sending traffic.';
    if (!rows.length) {
      ['host-behind', 'host-stale'].forEach((id) => { $(id).textContent = 'No completed runs for this traffic behavior yet.'; });
      ['host-behind-note', 'host-stale-note'].forEach((id) => { $(id).textContent = ''; });
      return;
    }
    const period = rows[0].period_s, lab = (r) => `${fmt(r.hosts)} robots\n${r.talk_every_s ? 'frame every ' + fmt(r.talk_every_s) + ' s' : fmt(r.moves_per_s) + ' moves/s'}`;
    bars('host-behind', rows.map((r) => ({label: lab(r), v: 100 * r.share_two_or_more, cls: r.share_two_or_more > 0 ? 'b1' : 'b0',
      title: `${fmt(r.hosts)} robots (${fmt(r.moves_per_s)} moves/s): ${fmt(100 * r.share_two_or_more, 1)}% of robot-and-leaf pairs fell two or more moves behind at some point; ${fmt(r.kernel_wrong_at_end)} leaf entries still wrong when the test ended (${r.runs} run${r.runs === 1 ? '' : 's'})`})),
      {unit: '%', max: 100, ytitle: 'robot-and-leaf pairs that fell two or more moves behind'});
    const ok = rows.filter((r) => r.caught_within_period != null && r.caught_within_period >= 0.999), bad = rows.find((r) => r.caught_within_period != null && r.caught_within_period < 0.999);
    const stuck = rows.filter((r) => r.kernel_wrong_at_end);
    $('host-behind-note').textContent = (ok.length && bad ? `In this lab the fabric kept up at ${fmt(ok[ok.length - 1].hosts)} robots (${fmt(ok[ok.length - 1].moves_per_s)} moves per second) and started failing at ${fmt(bad.hosts)} (${fmt(bad.moves_per_s)} per second).` : '')
      + (stuck.length ? ` From ${fmt(stuck[0].hosts)} robots some leaf entries had not caught up at the end of observation: ${stuck.map((r) => `${fmt(r.kernel_wrong_at_end)} at ${fmt(r.hosts)}`).join(', ')}, still wrong when the test ended.` : ' Every leaf was right once the moves stopped.')
      + rows.filter((r) => r.late_check).map((r) => ` Looked again ${fmt(r.late_check.after_last_move_s)} s after the last move (past the 300 s ageing) at ${fmt(r.hosts)} robots: ${fmt(Object.values(r.late_check.kernel_wrong).reduce((a, b) => a + b, 0))} still wrong.`).join('');
    const cu = rows.filter((r) => r.caught_within_period != null);
    bars('host-stale', cu.map((r) => ({label: lab(r), v: 100 * r.caught_within_period, cls: r.caught_within_period < 0.999 ? 'b1' : 'b0',
      title: `${fmt(r.hosts)} robots (${fmt(r.moves_per_s)} moves/s): ${fmt(100 * r.caught_within_period, 1)}% of leaves caught up within ${fmt(+period, 0)} s, ${fmt(100 * r.caught_before_next, 1)}% before the robot's next move; median ${r.catch_up_median_s == null ? 'not reached (more than half never caught up in time)' : fmt(r.catch_up_median_s, 1) + ' s'}`})),
      {unit: '%', max: 100, ytitle: `leaves that caught up within ${fmt(+period, 0)} s of a move`});
    $('host-stale-note').textContent = cu.map((r) => `${fmt(r.hosts)}: median ${r.catch_up_median_s == null ? 'not reached' : fmt(r.catch_up_median_s, 1) + ' s'}`).join(' · ') + '. "Not reached" means more than half the leaves never caught up in time.';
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
    el('text', {x: 4, y: 16}, svg, `wrong entries on the leaves (of ${total} checked)`);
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
    $('dad-note').textContent = (on ? `With freeze on, ${endOn.wrong} entries were still wrong ${fmt(endOn.t - on.last_move_s)} s after the last move, all of them IP entries (${endOn.ip}).` : '')
      + (repeat.length ? ` The repeat run (${repeat[0].run_id}) gave the same numbers.` : '')
      + (off ? ` With freeze off, ${endOff.wrong} at the end.` : '');
  }

  async function bmpRefresh() {
    let o; try { o = await fetchChanged('/bgp-faults/bmp-cost'); } catch (err) { return; } if (!o) return;
    const sizes = o.sizes || []; $('bmp-empty').hidden = !!sizes.length; if (!sizes.length) return;
    pairBars('bmp-cpu', sizes.map((s) => ({label: `${fmt(s.hosts)} robots`, a: s.off.bgpd_ms, b: s.on.bgpd_ms})), {digits: 1, ytitle: 'ms of bgpd CPU per robot move', names: ['BMP off', 'BMP on'], unit: ' ms', pct: true});
    pairBars('bmp-conv', sizes.map((s) => ({label: `${fmt(s.hosts)} robots`, a: s.off.converge_s, b: s.on.converge_s})), {digits: 1, ytitle: 'seconds until every leaf is right', names: ['BMP off', 'BMP on'], unit: ' s', pct: true});
    const pct = (a, b) => (b >= a ? '+' : '') + fmt(100 * (b / a - 1)) + '%';
    $('bmp-note').textContent = 'With BMP on: ' + sizes.map((s) => `${fmt(s.hosts)} robots, CPU ${pct(s.off.bgpd_ms, s.on.bgpd_ms)} and time ${pct(s.off.converge_s, s.on.converge_s)}`).join('; ') + '. One run each way per size; times describe this 4-CPU VM.';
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
    $('request-status').textContent = res.ok ? 'Started. The result appears here when the run finishes.' : (out.error || 'The run did not start.');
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
      el('text', {class: 'lbl hl-label ' + (h.cls || ''), x: L + 8, y: y(h.y) - 7}, svg, h.label); });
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
  const WH = {small: {name: 'Small warehouse', robots: 100, aps: 10, spines: 2}, large: {name: 'Large warehouse', robots: 50000, aps: 5000, spines: 4}};
  const APS_PER_LEAF = 25, GRAPH_SPINES = 4, GRAPH_MAX = 60000;
  const leavesFor = (robots) => Math.max(2, Math.ceil(robots / 10 / APS_PER_LEAF));
  const timesText = (n) => n === 1 ? 'once a minute' : `${n} times a minute`;
  // First robot count (100..1,000,000) where an increasing need passes a limit.
  function crossRobots(need, limit) {
    if (need(100) >= limit(100)) return 100;
    if (need(1e6) < limit(1e6)) return null;
    let lo = 100, hi = 1e6; for (let i = 0; i < 60; i++) { const mid = (lo + hi) / 2; if (need(mid) >= limit(mid)) hi = mid; else lo = mid; } return hi;
  }
  const round = (n) => n >= 1000 ? Math.round(n / 100) * 100 : Math.round(n);

  function projRender() {
    const o = proj; if (!o || !(o.runs || []).length) return;
    const f = o.fits, C = o.rt2_per_bgpd_cpu_s, mem = f.leaf_bgpd_mem, cap = (id) => o.capacity.find((c) => c.id === id);
    const kern = cap('kernel_fdb'), inet = cap('inet_table'), old = cap('old_guidance'), spec = cap('spectrum_mac'), dadCap = cap('cumulus_dad'), cisco = cap('cisco_install');
    const mpm = +$('wh-mpm').value || 3, w = WH[$('wh-preset').value] || WH.large;
    const zebraAt = (leaves) => 1 / powerAt(f.zebra_s_per_mac, leaves / o.model.leaves_per_spine);
    const memMB = (copies) => mem ? (mem.base + mem.k * copies) / 1024 : null;
    const sizeMB = (mb) => mb >= 1024 ? `${fmt(mb / 1024, 1)} GB` : `${fmt(mb)} MB`;
    const per = (robots, S) => ({moves: robots * mpm / 60, rt2: robots * mpm / 60 * 4 * S, held: 2 * robots * S, mac: robots, leaves: leavesFor(robots)});

    // ---- the chosen warehouse, checked
    const L = leavesFor(w.robots), n = per(w.robots, w.spines), dad = 3 * mpm;
    const checks = [
      {what: 'RT2 routes to process per second', need: n.rt2, lim: C, src: "FRR bgpd, projected from this computer's CPU", fail: n.rt2 > C},
      {what: 'Routes to install per second, production router', need: n.rt2, lim: cisco.value, src: 'Real Cisco router (Patrice)', fail: n.rt2 > cisco.value},
      {what: 'FDB installs per second', need: n.moves, lim: zebraAt(L), src: `FRR zebra, projected from this computer${L > 16 ? ` (measured to 16 leaves, extended to ${fmt(L)})` : ''}`, fail: n.moves > zebraAt(L)},
      {what: 'Route copies held', need: n.held, lim: inet.value, src: 'Full IPv4 Internet table (Nov 2025)', fail: n.held > inet.value,
       extra: `${sizeMB(memMB(n.held))} in bgpd` + (n.held > old.value ? `; ${fmt(n.held / old.value, 1)}× older router sizing (${fmt(old.value)} routes)` : '')},
      {what: 'MAC entries in the switch', need: n.mac, lim: spec.value, src: 'NVIDIA Spectrum-1, default profile', fail: n.mac > spec.value},
      {what: 'Moves per robot in 180 s', need: dad, lim: dadCap.value, src: 'Cumulus duplicate-address detection default', fail: dad >= dadCap.value, dadRow: true},
    ];
    const tb = $('wh-table').tBodies[0]; tb.replaceChildren();
    checks.forEach((c) => {
      const tr = tb.insertRow(), x = c.need / c.lim; tr.className = c.fail ? 'bad-row' : 'ok-row';
      [c.what, fmt(c.need, c.need < 10 && c.need % 1 ? 1 : 0), fmt(c.lim), c.src,
       (c.fail ? (c.dadRow ? 'FAILS: every robot is flagged as a duplicate' : `FAILS: ${fmt(x, x < 10 ? 1 : 0)}× the limit`) : `OK: ${x < 0.01 ? 'under 1' : fmt(100 * x)}% of the limit`) + (c.extra ? ` (${c.extra})` : '')]
        .forEach((v) => { tr.insertCell().textContent = v; });
    });
    const failed = checks.filter((c) => c.fail);
    $('wh-headline').textContent = `${w.name}: ${fmt(w.robots)} robots on ${fmt(L)} leaves and ${w.spines} spines, each moving ${timesText(mpm)} (${fmt(n.moves)} moves per second). `
      + (failed.length ? `It fails ${failed.length} of ${checks.length} checks.` : 'It passes every check.');
    $('wh-note').textContent = `${fmt(L)} leaves: ${fmt(w.aps)} access points at ${APS_PER_LEAF} per leaf (the proposal counts access points, not leaves, so this is an assumption). Each check is per leaf: every leaf learns every robot's move.`;
    $('wh-fabric').textContent = `10 robots per access point (as in both of the proposal's warehouses) and ${APS_PER_LEAF} access points per leaf, so 250 robots per leaf, the ratio measured here. The small warehouse uses 2 spines, the large one ${WH.large.spines}; graphs 1 to 4 use ${GRAPH_SPINES} spines throughout.`;

    // ---- graphs 1-4: x = robots in the warehouse, 4 spines, leaves = robots / 250
    const S = GRAPH_SPINES, xs = span(0, GRAPH_MAX, 120).map((v) => Math.max(v, 100));
    const xTicks = [0, 10000, 20000, 30000, 40000, 50000, 60000].map((v) => ({v, label: v ? fmt(v) : '0', sub: v ? `${fmt(leavesFor(v))} leaves` : ''}));
    const measuredMax = Math.max(...o.runs.filter((r) => r.spines === S).map((r) => r.hosts), 0) || 4000;
    const wmarks = (fn) => [{x: WH.large.robots, y: fn(WH.large.robots), cls: 'wh'}];
    const wlabel = (fn, cls, text) => ({x: WH.large.robots - 600, y: fn(WH.large.robots), text, cls, anchor: 'end', dy: 26});  // under and left of the point, below the rising line
    const common = {xmin: 0, xmax: GRAPH_MAX, xticks: xTicks, xtitle: `robots in the warehouse (${S} spines, 250 robots per leaf)`, height: 400};
    const crossLine = (x, what) => x ? [{x, label: `${what} at ${fmt(round(x))} robots (${fmt(leavesFor(x))} leaves)`, cls: 'cross'}] : [];

    const rt2 = (h) => per(h, S).rt2, xRt2 = crossRobots(rt2, () => C), xProd = crossRobots(rt2, () => cisco.value);
    $('g-rt2-sub').textContent = `Robot moves per second × 16 RT2s per move (2 advertisements + 2 withdrawals from each of ${S} spines). Each robot moves ${timesText(mpm)}.`;
    plot('g-rt2', {...common, ymax: Math.max(rt2(GRAPH_MAX), cisco.value * 1.4),
      zone: {fn: () => C, label: 'FRR on this computer cannot keep up'}, hlines: [{y: C, label: `FRR bgpd, projected from this computer: ${fmt(C)}/s`, cls: 'limit'}, {y: cisco.value, label: `production router (real Cisco, per Patrice): ${fmt(cisco.value)}/s`, cls: 'prod'}],
      lines: [{cls: 's2', pts: xs.map((h) => ({x: h, y: rt2(h)})), from: measuredMax}],
      marks: wmarks(rt2), labels: [wlabel(rt2, 's2', `large warehouse: ${fmt(rt2(WH.large.robots))}/s, ${fmt(rt2(WH.large.robots) / C, 1)}× the limit`)],
      vlines: crossLine(xRt2, 'this computer fails').concat(crossLine(xProd, 'production router fails').map((v) => ({...v, cls: 'prod'}))), ytitle: 'RT2 routes per second, per leaf'});
    $('g-rt2-note').textContent = (xRt2 ? `FRR on this computer falls behind at about ${fmt(round(xRt2))} robots. ` : '') + (xProd ? `Even a production router installing ${fmt(cisco.value)} routes/s falls behind at about ${fmt(round(xProd))} robots (${fmt(leavesFor(xProd))} leaves). ` : '') + `The large warehouse needs ${fmt(rt2(WH.large.robots))}/s per leaf: ${fmt(rt2(WH.large.robots) / cisco.value, 1)} times a production router, ${fmt(rt2(WH.large.robots) / C, 1)} times this computer.`;

    const fdb = (h) => per(h, S).moves, zeb = (h) => zebraAt(leavesFor(h)), xFdb = crossRobots(fdb, zeb);
    plot('g-fdb', {...common, ymax: Math.max(fdb(GRAPH_MAX), zeb(4000)) * 1.1,
      zone: {fn: zeb, label: 'zebra cannot keep up'},
      notes: [`The Linux kernel installs ${fmt(kern.value)}–${fmt(kern.high)} per second on this computer, far above this chart: it is never the limit.`],
      lines: [{cls: 'zebra', pts: xs.map((h) => ({x: h, y: zeb(h)})), from: measuredMax, end: 'zebra limit'}, {cls: 's2', pts: xs.map((h) => ({x: h, y: fdb(h)})), from: measuredMax}],
      marks: wmarks(fdb), labels: [wlabel(fdb, 's2', `large warehouse: ${fmt(fdb(WH.large.robots))}/s`)],
      vlines: crossLine(xFdb, 'fails'), ytitle: 'FDB installs per second, per leaf'});
    $('g-fdb-note').textContent = (xFdb ? `zebra falls behind at about ${fmt(round(xFdb))} robots. ` : '') + `zebra gets slower per entry as leaves are added (measured up to 16 leaves, extended beyond), while the need grows with the robots.`;

    const held = (h) => per(h, S).held, hold = o.hold || [];
    plot('g-hold', {...common, ymax: Math.max(held(GRAPH_MAX), inet.value) * 1.12,
      zone: {fn: () => inet.value, label: 'more routes than the whole Internet'},
      hlines: [{y: inet.value, label: `full IPv4 Internet table: ${fmt(inet.value)} routes`, cls: 'limit'}, {y: old.value, label: `older router sizing: ${fmt(old.value)} routes in about 128 MB`, cls: 'warn'}],
      lines: [{cls: 's0', pts: xs.map((h) => ({x: h, y: held(h)})), from: measuredMax}],
      dots: o.runs.filter((r) => r.spines === S).map((r) => ({x: r.hosts, y: r.paths_per_leaf, cls: 's0', tip: `${r.label}: ${fmt(r.paths_per_leaf)} route copies per leaf, ${fmt(r.leaf_bgpd_rss_kb / 1024, 1)} MB, measured`}))
        .concat(hold.filter((r) => r.spines === S).map((r) => ({x: r.hosts, y: r.paths_per_leaf, cls: 's0', tip: `${r.label}: ${fmt(r.paths_per_leaf)} route copies, measured`}))),
      marks: wmarks(held), labels: [wlabel(held, 's0', `large warehouse: ${fmt(held(WH.large.robots))} copies, ${sizeMB(memMB(held(WH.large.robots)))} in bgpd`)],
      ytitle: 'route copies per leaf'});
    const xInet = crossRobots(held, () => inet.value);
    $('g-hold-note').textContent = `bgpd used ${mem ? fmt(mem.k * 1024) : '—'} bytes per route copy on this computer, close to the older guidance of about 1 KB per route. `
      + `The large warehouse stays under the Internet table (${fmt(100 * held(WH.large.robots) / inet.value)}%) but holds ${fmt(held(WH.large.robots) / old.value, 1)} times what older routers were sized for`
      + (xInet ? `; it would reach Internet-table size at about ${fmt(round(xInet))} robots.` : '.');

    const mac = (h) => h, spec6 = 88000;
    plot('g-mac', {...common, ymax: spec6 * 1.1, height: 340,
      zone: {fn: () => spec.value, label: 'MAC table full'},
      hlines: [{y: spec.value, label: `Spectrum-1 switch, default: ${fmt(spec.value)} MACs`, cls: 'limit'}, {y: spec6, label: `Spectrum-6: ${fmt(spec6)} MACs`, cls: 'warn'}],
      lines: [{cls: 's0', pts: xs.map((h) => ({x: h, y: mac(h)}))}],
      marks: wmarks(mac), labels: [wlabel(mac, 's0', `large warehouse: ${fmt(WH.large.robots)}`)],
      vlines: crossLine(spec.value, 'full'), ytitle: 'MAC entries per leaf'});
    $('g-mac-note').textContent = `Every leaf needs an entry for every robot, wherever it is. A Spectrum-1 switch's default table fills at ${fmt(spec.value)} robots; the large warehouse needs ${fmt(WH.large.robots)}. Newer switches (88,000 on Spectrum-6) would fit it.`;

    // ---- graph 5: measured RT2 vs UPDATE
    const runs = o.runs, bySize = {}; runs.forEach((r) => { (bySize[r.spines] = bySize[r.spines] || []).push(r); });
    const sizes = Object.keys(bySize).map(Number).sort((a, b) => a - b), avg = (l, k) => l.reduce((a, r) => a + r[k], 0) / (l.length || 1);
    const counted = {}; (o.rt2_counted || []).forEach((r) => { counted[r.spines] = r; });
    const rt2Of = (s) => counted[s] ? counted[s].adverts_per_leaf + counted[s].withdrawals_per_leaf : 4 * bySize[s][0].hosts * s;
    groupBars('g-msgs', sizes.map((s) => ({label: sp(s), sub: `${fmt(4 * s)} leaves, ${fmt(bySize[s][0].hosts)} robots`, bars: [
      {v: rt2Of(s), cls: 'b0', tip: `${sp(s)}: ${fmt(rt2Of(s))} RT2 routes per leaf`},
      {v: avg(bySize[s], 'move_updates_per_leaf'), cls: 'b1', tip: `${sp(s)}: ${fmt(avg(bySize[s], 'move_updates_per_leaf'))} UPDATE messages per leaf`}]})), {ytitle: 'per leaf, one move of every robot'});
    const rpu = (s) => rt2Of(s) / avg(bySize[s], 'move_updates_per_leaf');
    $('g-msgs-note').textContent = `RT2 routes grow with robots × spines. UPDATE messages grow faster, because each carries fewer routes as spines are added: about ${fmt(rpu(sizes[0]))} per message at ${sp(sizes[0])}, ${fmt(rpu(sizes[sizes.length - 1]), 1)} at ${sp(sizes[sizes.length - 1])}.`;

    // ---- 6: continuous movement
    const knee = o.knee || [];
    $('knee-empty').hidden = knee.length > 0;
    const kt = $('knee-table').tBodies[0]; kt.replaceChildren();
    knee.forEach((k) => { const tr = kt.insertRow(); tr.className = k.caught_up ? 'ok-row' : 'bad-row';
      [k.spines, fmt(k.hosts), k.seed || 1, fmt(k.achieved_moves_s), k.updates_per_leaf_s == null ? '—' : fmt(k.updates_per_leaf_s),
       k.caught_up ? `${fmt(k.catch_up_s, 2)} s` : 'never: robots left on the wrong leaf', k.run].forEach((v) => { tr.insertCell().textContent = v; }); });
    const stuck = knee.filter((k) => !k.caught_up);
    $('knee-note').textContent = knee.length ? (stuck.length
      ? `${stuck.length} of ${knee.length} runs left robots on the wrong leaf for good: a leaf replaced its own newer entry with an older route from another leaf. This happened at ${stuck.map((k) => fmt(k.achieved_moves_s)).join(', ')} moves per second, on a fabric of only 2 leaves.`
      : 'Every run ended with every leaf right.') : '';

    // ---- sources
    const ct = $('proj-capacity').tBodies[0]; ct.replaceChildren();
    const rows = [['FRR bgpd, EVPN routes', `${fmt(C)} RT2 per second`, 'Projected from this computer: one bgpd core.', 'This computer', null],
      ['FRR zebra, forwarding entries', `${fmt(zebraAt(2))} per second at 2 leaves, ${fmt(zebraAt(16))} at 16`, 'Projected from this computer; slower as leaves are added.', 'This computer', null],
      ['FRR bgpd memory', mem ? `${fmt(mem.k * 1024)} bytes per route copy` : '—', 'Straight-line fit against routes held.', 'This computer', null]];
    ['cisco_install', 'inet_table', 'old_guidance', 'spectrum_mac', 'cumulus_dad', 'kernel_fdb', 'frr_ipv4'].forEach((id) => { const c = cap(id); if (c) rows.push([c.what, `${fmt(c.value)}${c.high ? '–' + fmt(c.high) : ''} ${c.unit}`, c.note, c.source, c.url]); });
    rows.forEach(([what, value, note, source, url]) => {
      const tr = ct.insertRow(); [what, value, note].forEach((v) => { tr.insertCell().textContent = v; });
      const td = tr.insertCell();
      if (url) { const a = document.createElement('a'); a.href = url; a.target = '_blank'; a.rel = 'noopener'; a.className = 'text-link'; a.textContent = source + ' ↗'; td.append(a); } else td.textContent = source;
    });
  }
  async function projRefresh() {
    try { const o = await fetchChanged('/bgp-faults/projection'); if (!o) return; proj = o; projRender(); } catch (err) { /* keep the last picture */ }
  }

  document.querySelectorAll('.tabs button').forEach((b) => b.addEventListener('click', () => {
    document.querySelectorAll('.tabs button').forEach((o) => o.setAttribute('aria-selected', o === b));
    tipBox.hidden = true;
    ['summary', 'spines', 'hosts', 'bmp', 'proj', 'inspect'].forEach((t) => { $('tab-' + t).hidden = t !== b.dataset.tab; });
    try { localStorage.setItem('bgp-faults-tab', b.dataset.tab); } catch (err) { /* private window */ }
  }));
  try { const t = localStorage.getItem('bgp-faults-tab'); if (t) document.querySelector(`.tabs button[data-tab=${t}]`).click(); } catch (err) { /* keep the first tab */ }
  $('spine-hosts').addEventListener('change', spineRender);
  $('host-traffic-mode').addEventListener('change', renderHosts);
  staggeredDadRefresh(); setInterval(staggeredDadRefresh, 15000);
  robotDadWaitRefresh(); setInterval(robotDadWaitRefresh, 15000);
  refresh(); setInterval(refresh, 5000); spineRefresh(); setInterval(spineRefresh, 30000); overviewRefresh(); setInterval(overviewRefresh, 30000); hostsRefresh(); setInterval(hostsRefresh, 30000); bmpRefresh(); setInterval(bmpRefresh, 30000); robotsRefresh(); setInterval(robotsRefresh, 30000); batchRefresh(); setInterval(batchRefresh, 30000); packRefresh(); setInterval(packRefresh, 60000); mraiRefresh(); setInterval(mraiRefresh, 60000); dadRefresh(); projRefresh(); setInterval(projRefresh, 30000); ['wh-preset', 'wh-mpm'].forEach((id) => $(id).addEventListener('change', projRender));
})();
