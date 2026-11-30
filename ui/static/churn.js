// Route churn page: the formula for any warehouse, one chart, and the lab measurements behind it.
(() => {
  const LIMIT = 25000;              // route changes per second a production router processes
  const ROBOTS_PER_AP = 10;
  const $ = (id) => document.getElementById(id);
  const fmt = (n, d = 0) => Number(n).toLocaleString('en-US', {maximumFractionDigits: d, minimumFractionDigits: d});
  const short = (n) => n >= 1e6 ? `${fmt(n / 1e6, n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${fmt(n / 1e3, n >= 1e4 ? 0 : 1)}k` : fmt(n);
  const cell = (tr, text, cls) => { const td = tr.insertCell(); td.textContent = text; if (cls) td.className = cls; return td; };

  // Designs whose per-leaf churn the lab confirmed. A leaf receives a copy of each route change from every
  // spine it runs EVPN with, for the moves of its own plane only. With P planes the robots, leaves and spines
  // are split P ways: each leaf gets 1/P of the moves from 1/P of the spines.
  const DESIGNS = [
    {name: 'Today: every leaf peers with every spine', planes: 1, copies: (S) => S, color: '#c2412d', today: true},
    {name: 'EVPN to 2 spines only', planes: 1, copies: (S) => Math.min(2, S), color: '#7b5ea7'},
    {name: '2 planes', planes: 2, copies: (S) => Math.max(1, Math.ceil(S / 2)), color: '#087f9a'},
    {name: '4 planes', planes: 4, copies: (S) => Math.max(1, Math.ceil(S / 4)), color: '#1b9374'},
  ];

  function fabric(robots, rpl, ratio) {
    const leaves = Math.max(2, Math.ceil(robots / rpl));
    return {leaves, spines: Math.max(1, Math.ceil(leaves / ratio))};
  }
  const perLeaf = (moves, copies, planes = 1) => 4 * copies * moves / planes;

  function settings() {
    return {robots: Math.max(10, +$('robots').value || 0), mpm: +$('mpm').value, rpl: +$('rpl').value, ratio: +$('ratio').value};
  }

  function renderCalc() {
    const s = settings(), f = fabric(s.robots, s.rpl, s.ratio), moves = s.robots * s.mpm / 60;
    $('fabric').textContent = `${fmt(s.robots)} robots · ${fmt(s.rpl / ROBOTS_PER_AP)} access point${s.rpl > ROBOTS_PER_AP ? 's' : ''} per leaf · `
      + `${fmt(f.leaves)} leaves · ${fmt(f.spines)} spines · ${fmt(moves, moves < 10 ? 1 : 0)} robot moves per second`;
    const body = $('designs').tBodies[0]; body.replaceChildren();
    DESIGNS.forEach((d) => {
      const copies = d.copies(f.spines), need = perLeaf(moves, copies, d.planes), share = need / LIMIT;
      const tr = body.insertRow(); if (d.today) tr.className = 'today';
      cell(tr, d.name); cell(tr, fmt(copies, copies % 1 ? 1 : 0)); cell(tr, `${short(need)}/s`);
      cell(tr, share > 1 ? `✗ ${fmt(share, share < 10 ? 1 : 0)}× over` : `✓ ${share < 0.01 ? '<1' : fmt(100 * share)}%`, share > 1 ? 'bad' : 'ok');
    });
  }

  function renderChart() {
    const s = settings(), box = $('chart'); box.replaceChildren();
    const W = 900, H = 360, L = 64, R = 20, T = 16, B = 46, NS = 'http://www.w3.org/2000/svg';
    const xmax = Math.max(60000, Math.ceil(s.robots * 1.2 / 10000) * 10000), ymin = 10, ymax = 1e8;
    const x = (v) => L + (W - L - R) * v / xmax, y = (v) => T + (H - T - B) * (1 - (Math.log10(Math.max(v, ymin)) - 1) / (Math.log10(ymax) - 1));
    const svg = document.createElementNS(NS, 'svg'); svg.setAttribute('viewBox', `0 0 ${W} ${H}`); box.append(svg);
    const el = (name, attrs, text) => { const n = document.createElementNS(NS, name); Object.entries(attrs).forEach(([k, v]) => n.setAttribute(k, v)); if (text != null) n.textContent = text; svg.append(n); return n; };
    for (let p = 1; p <= 8; p++) {
      el('line', {class: 'grid', x1: L, x2: W - R, y1: y(10 ** p), y2: y(10 ** p)});
      el('text', {x: L - 8, y: y(10 ** p) + 4, 'text-anchor': 'end'}, short(10 ** p));
    }
    for (let i = 0; i <= 6; i++) {
      const v = xmax * i / 6; el('line', {class: 'grid', x1: x(v), x2: x(v), y1: T, y2: H - B});
      el('text', {x: x(v), y: H - B + 18, 'text-anchor': 'middle'}, short(v));
    }
    el('text', {x: (L + W - R) / 2, y: H - 6, 'text-anchor': 'middle'}, 'robots in the warehouse');
    el('text', {x: 14, y: (T + H - B) / 2, 'text-anchor': 'middle', transform: `rotate(-90 14 ${(T + H - B) / 2})`}, 'route changes per leaf per second');
    el('line', {class: 'limit', x1: L, x2: W - R, y1: y(LIMIT), y2: y(LIMIT)});
    el('text', {class: 'limit-text', x: L + 6, y: y(LIMIT) - 6}, 'router limit: 25,000/s');
    if (labBehind) {
      el('line', {class: 'lab', x1: L, x2: W - R, y1: y(labBehind), y2: y(labBehind)});
      el('text', {class: 'lab-text', x: L + 6, y: y(labBehind) + 15}, `FRR leaf in the lab tops out: ~${fmt(labBehind)}/s`);
    }
    DESIGNS.forEach((d) => {
      const pts = []; for (let i = 1; i <= 120; i++) {
        const r = xmax * i / 120, f = fabric(r, s.rpl, s.ratio);
        pts.push(`${x(r).toFixed(1)},${y(perLeaf(r * s.mpm / 60, d.copies(f.spines), d.planes)).toFixed(1)}`);
      }
      el('polyline', {points: pts.join(' '), fill: 'none', stroke: d.color, 'stroke-width': d.today ? 3 : 2});
      const f = fabric(s.robots, s.rpl, s.ratio);
      el('circle', {class: 'mark', cx: x(s.robots), cy: y(perLeaf(s.robots * s.mpm / 60, d.copies(f.spines), d.planes)), r: 5, fill: d.color});
    });
    $('chart-sub').textContent = `${s.mpm} move${s.mpm > 1 ? 's' : ''} per robot per minute · ${fmt(s.rpl)} robots per leaf · ${s.ratio} leaves per spine. Spines are added as the warehouse grows, so churn per leaf rises faster than the robot count. Dots: your warehouse.`;
    $('legend').replaceChildren(...DESIGNS.map((d) => { const sp = document.createElement('span'); sp.innerHTML = `<i style="background:${d.color}"></i>`; sp.append(d.name); return sp; }));
  }

  let labBehind = null;

  function renderMeasured(o) {
    const name = (P, S) => P > 1 ? `${P} planes, ${S} spines each` : `1 plane, ${S} spines`;
    // BMP counts against the formula, the two runs of each design together.
    const groups = {};
    (o.counts || []).filter((r) => !r.error).forEach((r) => { (groups[`${r.planes}/${r.spines_per_plane}`] = groups[`${r.planes}/${r.spines_per_plane}`] || []).push(r); });
    const cb = $('counts').tBodies[0]; cb.replaceChildren();
    Object.values(groups).sort((a, b) => a[0].planes - b[0].planes || b[0].spines_per_plane - a[0].spines_per_plane).forEach((rs) => {
      const r = rs[0], lo = Math.min(...rs.map((x) => x.routes_min)), hi = Math.max(...rs.map((x) => x.routes_max));
      const mean = (k) => rs.reduce((a, x) => a + x[k], 0) / rs.length, exact = lo === r.model && hi === r.model;
      const tr = cb.insertRow();
      cell(tr, name(r.planes, r.spines_per_plane)); cell(tr, rs.length); cell(tr, fmt(r.model));
      cell(tr, lo === hi ? fmt(lo) : `${fmt(lo)}–${fmt(hi)}`, exact ? 'ok' : 'bad');
      cell(tr, `${fmt(mean('leaf_bgpd_cpu'), 2)} s`); cell(tr, `${fmt(mean('converge_s'), 1)} s`);
    });
    // Rate sweep: measured route changes per leaf per second against the formula.
    const rates = (o.rates || []).filter((r) => !r.error);
    const rb = $('rates').tBodies[0]; rb.replaceChildren();
    rates.forEach((r) => {
      const tr = rb.insertRow(), ok = r.all_correct;
      cell(tr, name(r.planes, r.spines_per_plane)); cell(tr, fmt(r.achieved_moves_s));
      cell(tr, fmt(r.model_per_leaf_s)); cell(tr, fmt(r.routes_per_leaf_s_median), r.measured_vs_model >= 0.99 ? 'ok' : 'bad');
      cell(tr, ok ? '0' : fmt(r.wrong_entries), ok ? 'ok' : 'bad');
    });
    const kept = rates.filter((r) => r.all_correct), lost = rates.filter((r) => !r.all_correct);
    if (rates.length) {
      const got = lost.map((r) => r.routes_per_leaf_s_median).sort((a, c) => a - c);
      labBehind = got.length ? Math.round(got[Math.floor(got.length / 2)] / 100) * 100 : null;
      $('rates-note').textContent = `Every run up to ${fmt(Math.max(...kept.map((r) => r.routes_per_leaf_s_median)))} route changes per leaf per second matched the formula exactly and left every robot correct. `
        + (got.length ? `Asked for more, the leaves delivered only ${fmt(got[0])}–${fmt(got[got.length - 1])}/s (median ${fmt(labBehind)}), fell behind, and left robots on the wrong leaf (Finding 10). ` : '')
        + `Halving the copies each leaf receives (fewer spines per leaf, or more planes) doubled the move rate the fabric kept up with.`;
    }
    // Configuration changes that cut churn.
    const rows = o.cuts || [], base = rows.find((r) => r.name.startsWith('Today'));
    const pct = (r, k) => r === base ? '' : ` (${fmt(100 * (r[k] / base[k] - 1))}%)`;
    const kb = $('cuts').tBodies[0]; kb.replaceChildren();
    rows.forEach((r) => {
      const tr = kb.insertRow(); if (r === base) tr.className = 'today';
      cell(tr, r.name.replace(/ \(.*\)$/, '') + (r.n > 1 ? ` (${r.n} runs)` : ' (1 run)'));
      cell(tr, fmt(r.changes) + pct(r, 'changes')); cell(tr, fmt(r.updates) + pct(r, 'updates')); cell(tr, `${fmt(r.conv_s)} s`);
    });
  }

  async function load() {
    try {
      const o = await (await fetch('/churn/data')).json();
      renderMeasured(o);
    } catch (err) { /* the formula still works without saved results */ }
    renderCalc(); renderChart();
  }
  ['robots', 'mpm', 'rpl', 'ratio'].forEach((id) => $(id).addEventListener('input', () => { renderCalc(); renderChart(); }));
  load();
})();
