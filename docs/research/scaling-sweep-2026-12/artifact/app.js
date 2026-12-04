// Warehouse robot mobility report (leaf-hop test): charts and tables from the runs, projection, groups and helper sources.
(() => {
  const LIMIT = 25000; // RT-2 routes per second a production router processes (project reference)
  const TEST = 'Leaf hop';
  const SIZES = [1000, 2000, 4000, 8000, 16000, 50000];
  const NAME = {
    'plain': 'Plain EVPN (today)', 'planes': 'Multi-plane', 'anchor': 'Spine-filtered anchors, break-before-make',
    'rr-anchor': 'Route-server anchors, break-before-make', 'rr-late': 'Route-server anchors, disconnect 0.5 s late',
    'rr-miss': 'Route-server anchors, 1% of disconnects missed', 'rr-flush': 'Route-server anchors + flush helper',
    'rr-flush-1': 'Route-server anchors + flush helper, single anchor',
  };
  const ORDER = ['rr-anchor', 'rr-flush', 'anchor', 'planes', 'plain', 'rr-late', 'rr-miss', 'rr-flush-1'];
  const BEST = new Set(['rr-anchor', 'rr-flush', 'anchor', 'planes', 'plain']);
  const color = (key) => dash.colors[Math.max(0, ORDER.indexOf(key)) % dash.colors.length];
  const ROLE_COLOR = {'Robot leaf': () => dash.colors[0], 'Anchor': () => dash.colors[1 % dash.colors.length], 'Spine': () => dash.colors[2 % dash.colors.length]};
  const fmt = d3.format(',.0f');
  const fmt1 = d3.format(',.1f');
  const short = (v) => v >= 1e6 ? `${d3.format('.2~f')(v / 1e6)}M` : v >= 1e3 ? `${d3.format('.3~f')(v / 1e3)}k` : fmt(v);
  const sizeLabel = (v) => v >= 1000 ? `${v / 1000}k` : `${v}`;
  const val = (id) => { const e = document.getElementById(id); return e ? e.value : null; };

  const scope = document.getElementById('mx-scope');
  if (scope) scope.addEventListener('change', () => dash.draw('matrix'));

  function status(...ids) {
    for (const id of ids) {
      const s = dash.data(id).status;
      if (s !== 'ok') return s;
    }
    return 'ok';
  }
  function placeholder(el, st) {
    el.replaceChildren();
    const p = document.createElement('p');
    p.className = 'wr-note';
    p.textContent = st === 'error' ? 'This chart could not load its data.' : st === 'loading' ? '' : '—';
    if (st === 'loading') el.classList.add('dash-skeleton'); else el.classList.remove('dash-skeleton');
    el.append(p);
  }
  function tooltip(el) {
    const tt = document.createElement('div');
    tt.className = 'wr-tt'; tt.hidden = true; el.append(tt);
    return {
      show(ev, text) {
        tt.textContent = text; tt.hidden = false;
        const r = el.getBoundingClientRect();
        tt.style.left = `${Math.min(ev.clientX - r.left + 12, r.width - 220)}px`;
        tt.style.top = `${Math.max(0, ev.clientY - r.top - 44)}px`;
      },
      hide() { tt.hidden = true; },
    };
  }
  // Keep only ticks at least 16 px from the last kept one, so tick labels never collide on a squeezed log axis.
  function spaced(ticks, y) {
    const out = [];
    for (const t of ticks) if (!out.length || Math.abs(y(t) - y(out[out.length - 1])) >= 16) out.push(t);
    return out;
  }
  function legend(el, items, note) {
    const lg = document.createElement('div');
    lg.className = 'wr-legend';
    for (const it of items) {
      const sp = document.createElement('span'); const i = document.createElement('i');
      i.style.background = it.color;
      if (it.box) { i.style.height = '10px'; i.style.width = '10px'; }
      sp.append(i, document.createTextNode(it.name)); lg.append(sp);
    }
    if (note) { const n = document.createElement('span'); n.textContent = note; lg.append(n); }
    el.append(lg);
  }

  // Line chart: log x (robots), symlog y (so 0 shows); solid lines and dots are lab runs, dashed lines projection.
  function lineChart(el, cfg) {
    el.classList.remove('dash-skeleton');
    el.replaceChildren();
    const W = Math.max(280, el.clientWidth || 600), H = cfg.height || 320;
    const M = {l: 58, r: 16, t: 30, b: 38};
    const all = cfg.series.flatMap((s) => s.pts.map((p) => p.y)).filter((v) => v != null);
    let ymax = Math.max(1, d3.max(all) || 1);
    if (cfg.limit) ymax = Math.max(ymax, LIMIT * 1.6);
    const x = d3.scaleLog().domain(cfg.xDomain || [850, 60000]).range([M.l, W - M.r]);
    const y = d3.scaleSymlog().constant(10).domain([0, ymax * 1.15]).range([H - M.b, M.t]);
    const svg = d3.select(el).append('svg').attr('viewBox', `0 0 ${W} ${H}`).attr('height', H)
      .attr('role', 'img').attr('aria-label', cfg.aria || 'chart');
    const yt = spaced((cfg.yTicks || [0, 10, 100, 1e3, 1e4, 1e5, 1e6]).filter((v) => v <= ymax * 1.15), y);
    svg.append('g').attr('class', 'grid').selectAll('line').data(yt).join('line')
      .attr('x1', M.l).attr('x2', W - M.r).attr('y1', (d) => y(d)).attr('y2', (d) => y(d));
    svg.append('g').attr('class', 'ax').attr('transform', `translate(0,${H - M.b})`)
      .call(d3.axisBottom(x).tickValues(cfg.xTicks || SIZES).tickFormat(sizeLabel).tickSizeOuter(0));
    svg.append('g').attr('class', 'ax').attr('transform', `translate(${M.l},0)`)
      .call(d3.axisLeft(y).tickValues(yt).tickFormat(cfg.yFormat || short).tickSizeOuter(0));
    svg.append('text').attr('x', M.l).attr('y', H - 4).text('robots in the warehouse');
    if (cfg.yLabel) svg.append('text').attr('x', M.l + 4).attr('y', 12).text(cfg.yLabel);
    if (cfg.limit) {
      svg.append('line').attr('class', 'limit').attr('x1', M.l).attr('x2', W - M.r).attr('y1', y(LIMIT)).attr('y2', y(LIMIT));
    }
    const tip = tooltip(el);
    for (const s of cfg.series) {
      const pts = s.pts.filter((p) => p.y != null).sort((a, b) => a.x - b.x);
      if (!pts.length) continue;
      svg.append('path').attr('d', d3.line().x((p) => x(p.x)).y((p) => y(p.y))(pts))
        .attr('class', s.proj ? 'proj' : 'meas').style('stroke', s.color);
      svg.append('g').selectAll('circle').data(pts).join('circle')
        .attr('cx', (p) => x(p.x)).attr('cy', (p) => y(p.y)).attr('r', s.proj ? 7 : 4.5)
        .style('fill', (p) => (s.proj ? 'transparent' : p.bad ? 'var(--color-bg)' : s.color))
        .style('stroke', (p) => (s.proj ? 'none' : p.bad ? 'var(--color-bad)' : s.color))
        .style('stroke-width', (p) => (p.bad ? 2.5 : 1))
        .on('mousemove', (ev, p) => tip.show(ev, p.tip)).on('mouseleave', () => tip.hide());
    }
    const seen = new Set(), items = [];
    for (const s of cfg.series) if (!seen.has(s.name)) { seen.add(s.name); items.push({name: s.name, color: s.color}); }
    if (cfg.limit) items.push({name: 'router limit 25,000/s', color: 'var(--cds-chart-status-critical)'});
    legend(el, items, cfg.note);
  }

  // Grouped bars, symlog or linear y.
  function barChart(el, cfg) {
    el.classList.remove('dash-skeleton');
    el.replaceChildren();
    const W = Math.max(280, el.clientWidth || 600), H = cfg.height || 320;
    const M = {l: 58, r: 16, t: 30, b: 44};
    const ymax = Math.max(cfg.limit ? LIMIT * 1.6 : 1, d3.max(cfg.values, (v) => v.y) || 1);
    const x0 = d3.scaleBand().domain(cfg.categories).range([M.l, W - M.r]).padding(0.18);
    const x1 = d3.scaleBand().domain(cfg.groups.map((g) => g.key)).range([0, x0.bandwidth()]).padding(0.08);
    const y = cfg.linear ? d3.scaleLinear().domain([0, ymax * 1.12]).range([H - M.b, M.t]).nice()
      : d3.scaleSymlog().constant(10).domain([0, ymax * 1.15]).range([H - M.b, M.t]);
    const svg = d3.select(el).append('svg').attr('viewBox', `0 0 ${W} ${H}`).attr('height', H).attr('role', 'img').attr('aria-label', cfg.aria || 'chart');
    const yt = cfg.linear ? y.ticks(5) : spaced([0, 10, 100, 1e3, 1e4, 1e5, 1e6].filter((v) => v <= ymax * 1.15), y);
    svg.append('g').attr('class', 'grid').selectAll('line').data(yt).join('line').attr('x1', M.l).attr('x2', W - M.r).attr('y1', (d) => y(d)).attr('y2', (d) => y(d));
    svg.append('g').attr('class', 'ax').attr('transform', `translate(0,${H - M.b})`).call(d3.axisBottom(x0).tickSizeOuter(0));
    svg.append('g').attr('class', 'ax').attr('transform', `translate(${M.l},0)`).call(d3.axisLeft(y).tickValues(yt).tickFormat(short).tickSizeOuter(0));
    if (cfg.xLabel) svg.append('text').attr('x', M.l).attr('y', H - 4).text(cfg.xLabel);
    if (cfg.yLabel) svg.append('text').attr('x', M.l + 4).attr('y', 12).text(cfg.yLabel);
    if (cfg.limit) {
      svg.append('line').attr('class', 'limit').attr('x1', M.l).attr('x2', W - M.r).attr('y1', y(LIMIT)).attr('y2', y(LIMIT));
    }
    const tip = tooltip(el);
    const gcol = Object.fromEntries(cfg.groups.map((g) => [g.key, g.color]));
    svg.append('g').selectAll('rect').data(cfg.values).join('rect')
      .attr('x', (v) => x0(v.cat) + x1(v.group)).attr('width', x1.bandwidth())
      .attr('y', (v) => y(Math.max(0, v.y))).attr('height', (v) => Math.max(1, y(0) - y(Math.max(0, v.y))))
      .style('fill', (v) => gcol[v.group]).style('opacity', (v) => (v.proj ? 0.5 : 1))
      .on('mousemove', (ev, v) => tip.show(ev, v.tip)).on('mouseleave', () => tip.hide());
    if (cfg.labels) {
      svg.append('g').selectAll('text').data(cfg.values.filter((v) => v.label)).join('text')
        .attr('x', (v) => x0(v.cat) + x1(v.group) + x1.bandwidth() / 2).attr('y', (v) => y(Math.max(0, v.y)) - 4)
        .attr('text-anchor', 'middle').text((v) => v.label);
    }
    legend(el, cfg.groups.map((g) => ({name: g.name, color: g.color, box: true}))
      .concat(cfg.limit ? [{name: 'router limit 25,000/s', color: 'var(--cds-chart-status-critical)'}] : []), cfg.note);
  }

  const proj = (robots, key, router) => {
    const d = dash.data('projection');
    if (d.status !== 'ok') return null;
    return d.data.find((r) => r.robots === robots && r.key === key && r.test === TEST && r.router === router) || null;
  };

  // Headline numbers.
  for (const [name, key, router] of [['head-plain', 'plain', 'Robot leaf'], ['head-best', 'rr-anchor', 'Anchor']]) {
    dash.draw(name, (el) => {
      if (dash.data('projection').status === 'loading') { el.textContent = '—'; return; }
      el.classList.remove('dash-skeleton');
      const r = proj(50000, key, router);
      el.textContent = r ? fmt(r.rt2_per_s) : '—';
    });
  }

  // Design cards: busiest router at 8,000 and 50,000 robots.
  const KV = {
    'rr-anchor': [[8000, 'Anchor'], [50000, 'Anchor'], [50000, 'Robot leaf']],
    'rr-flush': [[8000, 'Anchor'], [50000, 'Anchor'], [50000, 'Robot leaf']],
    'anchor': [[8000, 'Anchor'], [50000, 'Anchor'], [50000, 'Robot leaf']],
    'planes': [[8000, 'Robot leaf'], [50000, 'Robot leaf']],
  };
  for (const [key, items] of Object.entries(KV)) {
    dash.draw(`kv-${key}`, (el) => {
      el.replaceChildren();
      const st = dash.data('projection').status;
      if (st !== 'ok') { el.textContent = st === 'error' ? 'Could not load.' : ''; return; }
      for (const [robots, router] of items) {
        const r = proj(robots, key, router);
        if (!r) continue;
        const dt = document.createElement('dt');
        dt.textContent = `RT-2/s per ${router.toLowerCase()} at ${fmt(robots)} robots${r.measured ? '' : ' (projected)'}`;
        const dd = document.createElement('dd');
        dd.dataset.source = 'projection'; dd.dataset.field = 'rt2_per_s';
        dd.dataset.where = `robots=${robots}&key=${key}&test=${TEST}&router=${router}`;
        dd.textContent = fmt(r.rt2_per_s);
        el.append(dt, dd);
      }
    });
  }

  const RUNFIELD = {'Robot leaf': 'rt2_per_leaf_6pm', 'Anchor': 'rt2_per_anchor_6pm', 'Spine': 'rt2_per_spine_6pm'};
  function seriesFor(key, router, runs, projRows, label, c) {
    const out = [];
    const pr = projRows.filter((r) => r.key === key && r.router === router);
    if (pr.length) out.push({name: label, color: c, proj: true,
      pts: pr.map((r) => ({x: r.robots, y: r.rt2_per_s, tip: `${label} at ${sizeLabel(r.robots)} robots: ${fmt(r.rt2_per_s)}/s projected`}))});
    const rr = runs.filter((r) => r.key === key && r[RUNFIELD[router]] != null && !(router === 'Anchor' && !r.anchors));
    if (rr.length) out.push({name: label, color: c,
      pts: rr.map((r) => ({x: r.robots, y: r[RUNFIELD[router]], bad: r.end_state !== 'Correct',
        tip: `${label} at ${sizeLabel(r.robots)} robots: ${fmt(r[RUNFIELD[router]])}/s measured · ${r.end_state}`}))});
    return out;
  }

  // The problem chart.
  dash.draw('chart-problem', (el) => {
    const st = status('projection', 'runs');
    if (st !== 'ok') return placeholder(el, st);
    const runs = dash.data('runs').data, pr = dash.data('projection').data;
    const series = [
      ...seriesFor('plain', 'Robot leaf', runs, pr, 'Plain EVPN, per leaf', color('plain')),
      ...seriesFor('anchor', 'Anchor', runs, pr, 'Spine-filtered anchors, per anchor', color('anchor')),
      ...seriesFor('planes', 'Robot leaf', runs, pr, 'Multi-plane, per leaf', color('planes')),
      ...seriesFor('rr-anchor', 'Anchor', runs, pr, 'Route-server anchors, per anchor', color('rr-anchor')),
    ];
    lineChart(el, {series, limit: true, yLabel: 'RT-2 per router per second (log scale)',
      aria: 'RT-2 routes per second on the busiest router against warehouse size, leaf hop',
      note: 'solid + dots: lab runs (hollow red = ended wrong) · dashed: projection'});
  });

  // Matrix.
  dash.draw('matrix', (el) => {
    el.replaceChildren();
    const d = dash.data('runs');
    if (d.status !== 'ok') {
      const tr = el.insertRow(); const td = tr.insertCell(); td.colSpan = 13;
      td.textContent = d.status === 'error' ? 'The run table could not load.' : '';
      return;
    }
    const sc = val('mx-scope') || 'best';
    const rows = d.data.filter((r) => sc === 'all' || BEST.has(r.key))
      .sort((a, b) => (ORDER.indexOf(a.key) - ORDER.indexOf(b.key)) || (a.robots - b.robots));
    for (const r of rows) {
      const tr = el.insertRow();
      tr.dataset.key = r.run;
      const cells = [
        [NAME[r.key] || r.setting], [fmt(r.robots), 'num'], [fmt(r.robot_leaves), 'num'], [fmt(r.spines), 'num'],
        [r.anchors ? fmt(r.anchors) : '–', 'num'], [r.rate_achieved_pct != null ? `${r.rate_achieved_pct}` : '–', 'num' + (r.rate_achieved_pct < 95 ? ' warn' : '')],
        [r.rt2_per_leaf_6pm != null ? fmt(r.rt2_per_leaf_6pm) : '–', 'num'],
        [r.rt2_per_anchor_6pm != null ? fmt(r.rt2_per_anchor_6pm) : '–', 'num'],
        [r.rt2_per_spine_6pm != null ? fmt(r.rt2_per_spine_6pm) : '–', 'num'],
        [r.ambiguous_p50_ms != null ? fmt(r.ambiguous_p50_ms) : '–', 'num'], [r.ambiguous_p95_ms != null ? fmt(r.ambiguous_p95_ms) : '–', 'num'],
        [r.end_state, r.end_state === 'Correct' ? 'ok' : 'bad'], [r.wrong_at_end != null ? fmt(r.wrong_at_end) : '–', 'num'],
      ];
      for (const [text, cls] of cells) { const td = tr.insertCell(); td.textContent = text; if (cls) td.className = cls; }
    }
  });

  // Per-design charts.
  const PD = {
    'rr-anchor': ['Anchor', 'Robot leaf', 'Spine'], 'rr-flush': ['Anchor', 'Robot leaf', 'Spine'],
    'anchor': ['Anchor', 'Robot leaf', 'Spine'], 'planes': ['Robot leaf', 'Spine'], 'plain': ['Robot leaf', 'Spine'],
  };
  for (const [key, roles] of Object.entries(PD)) {
    dash.draw(`pd-${key}`, (el) => {
      const st = status('projection', 'runs');
      if (st !== 'ok') return placeholder(el, st);
      const runs = dash.data('runs').data, pr = dash.data('projection').data;
      const series = roles.flatMap((role) => seriesFor(key, role, runs, pr, role, ROLE_COLOR[role]()));
      lineChart(el, {series, limit: key === 'plain' || key === 'anchor', height: 250, yLabel: 'RT-2/s per router (log scale)',
        aria: `RT-2 per router per second by role for ${NAME[key]}, leaf hop`});
    });
  }

  // Multi-plane vs anchors side by side.
  dash.draw('chart-side', (el) => {
    const st = status('projection');
    if (st !== 'ok') return placeholder(el, st);
    const pr = dash.data('projection').data;
    const groups = [
      {key: 'plain|Robot leaf', name: 'Plain EVPN, per leaf', color: color('plain')},
      {key: 'anchor|Anchor', name: 'Spine-filtered anchors, per anchor', color: color('anchor')},
      {key: 'planes|Robot leaf', name: 'Multi-plane, per leaf', color: color('planes')},
      {key: 'rr-anchor|Anchor', name: 'Route-server anchors, per anchor', color: color('rr-anchor')},
    ];
    const values = [];
    for (const R of SIZES) for (const g of groups) {
      const [k, router] = g.key.split('|');
      const r = pr.find((p) => p.robots === R && p.key === k && p.router === router);
      if (r) values.push({cat: sizeLabel(R), group: g.key, y: r.rt2_per_s, proj: !r.measured,
        tip: `${g.name} at ${sizeLabel(R)} robots: ${fmt(r.rt2_per_s)}/s${r.measured ? ' (sizes run in the lab)' : ' (projected)'}`});
    }
    barChart(el, {categories: SIZES.map(sizeLabel), groups, values, limit: true, yLabel: 'RT-2 per busiest router per second (log scale)',
      xLabel: 'robots in the warehouse (faded = projected)', aria: 'Busiest router RT-2 per second: plain EVPN, spine-filtered anchors, multi-plane and route-server anchors'});
  });

  // Stale routes chart.
  const STALE = ['rr-anchor', 'anchor', 'rr-late', 'rr-miss', 'rr-flush', 'rr-flush-1'];
  dash.draw('chart-stale', (el) => {
    const st = status('runs');
    if (st !== 'ok') return placeholder(el, st);
    const runs = dash.data('runs').data.filter((r) => r.anchors && r.ambiguous_p50_ms != null);
    const series = STALE.map((k) => ({name: NAME[k], color: color(k),
      pts: runs.filter((r) => r.key === k).map((r) => ({x: r.robots, y: r.ambiguous_p50_ms, bad: r.end_state !== 'Correct',
        tip: `${NAME[k]} at ${sizeLabel(r.robots)}: ${fmt(r.ambiguous_p50_ms)} ms typical, ${fmt(r.ambiguous_p95_ms)} ms p95 · ${r.end_state}`}))}))
      .filter((s) => s.pts.length);
    lineChart(el, {series, xDomain: [850, 9500], xTicks: [1000, 2000, 4000, 8000], yTicks: [0, 10, 100, 1e3, 1e4, 1e5],
      yFormat: (v) => (v >= 1000 ? `${v / 1000} s` : `${v} ms`), yLabel: 'time two leaves claimed a robot, typical (log scale)',
      aria: 'Typical time an anchor held a robot from two leaves, leaf hop', note: 'hollow red = ended with robots wrong'});
  });

  // Router ratios.
  dash.draw('chart-ratio', (el) => {
    const st = status('runs');
    if (st !== 'ok') return placeholder(el, st);
    const bySize = new Map();
    for (const r of dash.data('runs').data) if (r.anchors && r.key !== 'rr-flush-1' && !bySize.has(r.robots)) bySize.set(r.robots, r);
    const sizes = [...bySize.keys()].sort((a, b) => a - b);
    const groups = [
      {key: 'robot_leaves', name: 'Robot leaves', color: dash.colors[0]},
      {key: 'anchors', name: 'Anchors', color: dash.colors[1 % dash.colors.length]},
      {key: 'spines', name: 'Spines', color: dash.colors[2 % dash.colors.length]},
    ];
    const values = [];
    for (const R of sizes) {
      const r = bySize.get(R);
      for (const g of groups) values.push({cat: sizeLabel(R), group: g.key, y: r[g.key], label: fmt(r[g.key]),
        tip: `${sizeLabel(R)} robots: ${fmt(r.access_points)} access points, ${fmt(r.robot_leaves)} robot leaves, ${fmt(r.anchors)} anchors, ${fmt(r.spines)} spines · robot leaves per spine ${r.robot_leaves_per_spine}:1, all leaves per spine ${r.all_leaves_per_spine}:1`});
    }
    barChart(el, {categories: sizes.map(sizeLabel), groups, values, linear: true, labels: true, height: 280, yLabel: 'routers',
      xLabel: 'robots in the warehouse', aria: 'Number of robot leaves, anchors and spines used at each size'});
  });

  // 50k groups.
  dash.draw('chart-groups', (el) => {
    const st = status('groups');
    if (st !== 'ok') return placeholder(el, st);
    const rows = dash.data('groups').data;
    const cats = [...new Set(rows.map((r) => r.groups))].sort((a, b) => a - b);
    const designs = [...new Set(rows.map((r) => r.design))];
    const groups = designs.map((d, i) => ({key: d, name: d, color: i === 0 ? color('rr-anchor') : color('anchor')}));
    const values = rows.map((r) => ({cat: String(r.groups), group: r.design, y: r.rt2_per_anchor, label: short(r.rt2_per_anchor),
      tip: `${r.groups} groups (${r.anchors} anchors, ${fmt(r.robots_per_group)} robots each), ${r.design}: ${fmt(r.rt2_per_anchor)}/s per anchor, ${fmt1(r.share_of_limit_pct)}% of the limit`}));
    barChart(el, {categories: cats.map(String), groups, values, limit: true, limitAt: 'right', labels: false, yLabel: 'RT-2 per anchor per second (log scale)',
      xLabel: 'anchor groups (anchor pairs) at 50,000 robots', aria: 'RT-2 per anchor per second at 50,000 robots against the number of anchor groups'});
  });

  // Helper cost table.
  dash.draw('helper-table', (el) => {
    el.replaceChildren();
    const d = dash.data('helper');
    if (d.status !== 'ok') {
      const tr = el.insertRow(); const td = tr.insertCell(); td.colSpan = 12;
      td.textContent = d.status === 'error' ? 'The helper table could not load.' : ''; return;
    }
    for (const r of d.data) {
      const tr = el.insertRow();
      tr.dataset.key = [r.robots, r.test, r.anchors].map(encodeURIComponent).join(',');
      const cells = [[r.anchors], [fmt(r.robots), 'num'], [fmt(r.leaf_agents), 'num'], [fmt1(r.agent_cpu_pct), 'num'],
        [fmt1(r.agent_mb), 'num'], [r.extra_test_cpu_pct != null ? fmt1(r.extra_test_cpu_pct) : '–', 'num'], [fmt(r.drops), 'num'],
        [fmt(r.wrong_drops), 'num'], [fmt1(r.delay_p50_ms), 'num'], [fmt1(r.work_ms), 'num'], [fmt1(r.read_ms), 'num'], [fmt1(r.queue_ms), 'num']];
      for (const [text, cls] of cells) { const td = tr.insertCell(); td.textContent = text; if (cls) td.className = cls; }
    }
  });

  // Connected leaves (floor neighbours), floor-walk test.
  const FLOOR = ['rr-anchor', 'rr-flush', 'rr-floor', 'rr-flush-1', 'floor-spine'];
  const cmpSize = document.getElementById('cmp-size');
  if (cmpSize) cmpSize.addEventListener('change', () => dash.draw('cmp-table'));
  // Side by side, floor walk: one row per measure, one column per setting.
  dash.draw('cmp-table', (el) => {
    el.replaceChildren();
    const d = dash.data('floor');
    if (d.status !== 'ok') {
      const tr = el.insertRow(); const td = tr.insertCell(); td.colSpan = 4;
      td.textContent = d.status === 'error' ? 'This table could not load.' : ''; return;
    }
    const robots = +(val('cmp-size') || 4000);
    const cols = ['rr-anchor', 'rr-flush', 'rr-floor'];
    const MEASURES = [['Per robot leaf', 'rt2_per_leaf', fmt], ['Per anchor', 'rt2_per_anchor', fmt], ['Per spine', 'rt2_per_spine', fmt],
      ['Whole fabric', 'rt2_fabric', fmt], ['Ambiguous time at the anchor, ms (typical)', 'ambiguous_p50_ms', fmt], ['End state', 'end_state', (v) => v]];
    for (const [label, field, f] of MEASURES) {
      const tr = el.insertRow();
      const th = document.createElement('th'); th.textContent = label; tr.append(th);
      for (const k of cols) {
        const r = d.data.find((x) => x.key === k && x.robots === robots);
        const td = tr.insertCell();
        td.className = field === 'end_state' ? (r && r.end_state === 'Correct' ? 'num ok' : 'num bad') : 'num';
        if (!r || r[field] == null) { td.textContent = '–'; continue; }
        td.dataset.source = 'floor'; td.dataset.field = field; td.dataset.where = `key=${k}&robots=${robots}`;
        td.textContent = f(r[field]);
      }
    }
  });
  dash.draw('chart-floor', (el) => {
    const st = status('floor');
    if (st !== 'ok') return placeholder(el, st);
    const rows = dash.data('floor').data;
    const series = FLOOR.map((k, i) => {
      const rs = rows.filter((r) => r.key === k && r.rt2_per_leaf != null);
      const name = rs.length ? rs[0].setting : k;
      return {name, color: dash.colors[(i + 2) % dash.colors.length],
        pts: rs.map((r) => ({x: r.robots, y: r.rt2_per_leaf, bad: r.end_state !== 'Correct',
          tip: `${name} at ${sizeLabel(r.robots)}: ${fmt(r.rt2_per_leaf)}/s per robot leaf, ${fmt(r.rt2_per_anchor)}/s per anchor · ${r.end_state}`}))};
    }).filter((s) => s.pts.length);
    lineChart(el, {series, height: 250, xDomain: [850, 5000], xTicks: [1000, 2000, 4000], yTicks: [0, 10, 100, 1e3],
      yLabel: 'RT-2/s per robot leaf, floor walk (log scale)', aria: 'RT-2 per robot leaf per second for the connected-leaf settings, floor walk'});
  });
  dash.draw('floor-table', (el) => {
    el.replaceChildren();
    const d = dash.data('floor');
    if (d.status !== 'ok') {
      const tr = el.insertRow(); const td = tr.insertCell(); td.colSpan = 10;
      td.textContent = d.status === 'error' ? 'This table could not load.' : ''; return;
    }
    for (const r of d.data) {
      const tr = el.insertRow();
      tr.dataset.key = r.run;
      const cells = [[r.setting], [fmt(r.robots), 'num'], [fmt1(r.leaf_moves_per_s), 'num'], [fmt(r.rt2_per_leaf), 'num'],
        [r.rt2_per_anchor != null ? fmt(r.rt2_per_anchor) : '–', 'num'], [r.rt2_per_spine != null ? fmt(r.rt2_per_spine) : '–', 'num'],
        [r.rt2_fabric != null ? fmt(r.rt2_fabric) : '–', 'num'],
        [r.ambiguous_p50_ms != null ? fmt(r.ambiguous_p50_ms) : '–', 'num'], [r.ambiguous_p95_ms != null ? fmt(r.ambiguous_p95_ms) : '–', 'num'],
        [r.end_state, r.end_state === 'Correct' ? 'ok' : 'bad']];
      for (const [text, cls] of cells) { const td = tr.insertCell(); td.textContent = text; if (cls) td.className = cls; }
    }
  });
})();
