(() => {
  const $ = (id) => document.getElementById(id);
  const NS = 'http://www.w3.org/2000/svg';
  const fmt = (v, d = 0) => (v == null || Number.isNaN(v)) ? '—' : Number(v).toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d});
  let runs = [], selected = null, state = {};

  function el(name, attrs = {}, parent) {
    const n = document.createElementNS(NS, name);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (parent) parent.appendChild(n);
    return n;
  }
  function text(parent, x, y, s, attrs = {}) { const t = el('text', {x, y, ...attrs}, parent); t.textContent = s; return t; }
  function tip(box) {
    let t = box.querySelector('.tip');
    if (!t) { t = document.createElement('div'); t.className = 'tip'; t.hidden = true; box.appendChild(t); }
    return {show(s, e) { t.textContent = s; t.hidden = false; const b = box.getBoundingClientRect();
      t.style.left = Math.min(e.clientX - b.left + 12, box.clientWidth - t.offsetWidth - 4) + 'px'; t.style.top = (e.clientY - b.top - 34) + 'px'; },
      hide() { t.hidden = true; }};
  }
  const waveName = (w) => w.wave < 0 ? 'Learn' : 'W' + (w.wave + 1);

  // Joins each wave with its route counts (from the raw BMP captures) and works out per-move figures.
  function rows(run) {
    const counts = Object.fromEntries((run.counts || []).map((c) => [c.wave, c]));
    return (run.churn.waves || []).map((w) => {
      const c = counts[w.wave], n = w.moves || 1;
      return {...w, name: waveName(w), rate: w.converge_seconds ? n / w.converge_seconds : null,
        adv: c ? c.adverts / n : null, wd: c ? c.withdrawals / n : null, msgs: c ? c.update_messages / n : null,
        bgpd: w.bgpd_cpu_seconds * 1000 / n, zebra: w.zebra_cpu_seconds * 1000 / n,
        dad: Object.values(w.dad_macs || {}).reduce((a, b) => a + b, 0)};
    });
  }

  function convChart(rs) {
    const box = $('conv-chart'); box.querySelectorAll('svg').forEach((s) => s.remove());
    if (!rs.length) return;
    const W = Math.max(300, box.clientWidth - 44), H = 170, top = 20, bottom = 24, left = 44;
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': 'Seconds to converge per wave'}, box);
    const max = Math.max(...rs.map((r) => r.converge_seconds || 0), 1), nice = Math.ceil(max / 10) * 10;
    const ih = H - top - bottom, y = (v) => top + ih - v / nice * ih, band = (W - left) / rs.length, bw = Math.min(46, band * .55);
    for (const t of [0, nice / 2, nice]) { el('line', {x1: left, x2: W, y1: y(t), y2: y(t), stroke: '#eef2f6'}, svg); text(svg, left - 6, y(t) + 3, fmt(t) + ' s', {'text-anchor': 'end'}); }
    const tp = tip(box);
    rs.forEach((r, i) => {
      const cx = left + band * i + band / 2, v = r.converge_seconds;
      if (v != null) {
        el('rect', {x: cx - bw / 2, y: y(v), width: bw, height: Math.max(1, top + ih - y(v)), rx: 3, fill: r.wave < 0 ? '#c3ccd8' : '#169bb2'}, svg);
        text(svg, cx, y(v) - 5, fmt(v, 1) + ' s', {'text-anchor': 'middle', class: 'val'});
      } else text(svg, cx, top + ih - 6, 'not converged', {'text-anchor': 'middle', class: 'val'});
      text(svg, cx, H - 6, r.name, {'text-anchor': 'middle'});
      const hit = el('rect', {x: left + band * i, y: top, width: band, height: ih, fill: 'transparent'}, svg);
      hit.addEventListener('pointermove', (e) => tp.show(`${r.name}: ${fmt(r.moves)} moves in ${fmt(v, 1)} s · ${fmt(r.rate)} moves/s`, e));
      hit.addEventListener('pointerleave', () => tp.hide());
    });
  }

  function cpuChart(run) {
    const box = $('cpu-chart'); box.querySelectorAll('svg').forEach((s) => s.remove());
    const moveWaves = (run.churn.waves || []).filter((w) => w.wave >= 0);
    const source = moveWaves.length ? moveWaves : (run.churn.waves || []);
    const moves = source.reduce((a, w) => a + w.moves, 0); if (!moves) return;
    const routers = {};
    for (const w of source) for (const [r, c] of Object.entries(w.cpu || {})) {
      routers[r] = routers[r] || {bgpd: 0, zebra: 0}; routers[r].bgpd += c.bgpd || 0; routers[r].zebra += c.zebra || 0;
    }
    const list = Object.entries(routers).map(([r, c]) => ({r, b: c.bgpd * 1000 / moves, z: c.zebra * 1000 / moves}))
      .sort((a, b) => a.r.localeCompare(b.r, 'en', {numeric: true}));
    const W = Math.max(300, box.clientWidth - 44), row = 26, H = list.length * row + 24, left = 58, right = 64;
    const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': 'CPU per move on each router'}, box);
    const max = Math.max(...list.map((x) => x.b + x.z), .1), x = (v) => left + v / max * (W - left - right);
    const tp = tip(box);
    list.forEach((d, i) => {
      const yy = i * row + 4;
      text(svg, left - 8, yy + 13, d.r, {'text-anchor': 'end'});
      el('rect', {x: x(0), y: yy, width: Math.max(1, x(d.b) - x(0)), height: row - 10, fill: '#169bb2'}, svg);
      if (d.z > 0) el('rect', {x: x(d.b) + 1, y: yy, width: Math.max(1, x(d.b + d.z) - x(d.b) - 1), height: row - 10, rx: 2, fill: '#d69a35'}, svg);
      text(svg, x(d.b + d.z) + 6, yy + 13, fmt(d.b + d.z, 2) + ' ms', {class: 'val'});
      const hit = el('rect', {x: 0, y: yy - 3, width: W, height: row, fill: 'transparent'}, svg);
      hit.addEventListener('pointermove', (e) => tp.show(`${d.r}: bgpd ${fmt(d.b, 2)} ms · zebra ${fmt(d.z, 2)} ms per move`, e));
      hit.addEventListener('pointerleave', () => tp.hide());
    });
  }

  function cell(tr, v) { const td = document.createElement('td'); td.textContent = v; tr.appendChild(td); }
  function table(head, body) {
    const wrap = document.createElement('div'); wrap.className = 'table-wrap';
    const t = document.createElement('table'), th = t.createTHead().insertRow();
    head.forEach((h) => { const c = document.createElement('th'); c.textContent = h; th.appendChild(c); });
    const tb = t.createTBody(); body.forEach((r) => { const tr = tb.insertRow(); r.forEach((v) => cell(tr, v)); });
    wrap.appendChild(t); return wrap;
  }
  function verdict(label, kind) { const s = document.createElement('span'); s.className = 'verdict ' + kind; s.textContent = label; return s; }
  const total = (o) => Object.values(o || {}).reduce((a, b) => a + b, 0);

  function scenarios(run) {
    const sc = run.scenarios, box = $('scenarios'); box.replaceChildren();
    $('scenario-panel').hidden = !sc;
    if (!sc) return;
    const section = (title, v, kind) => { const d = document.createElement('div'); const h = document.createElement('h3'); h.textContent = title; if (v) h.appendChild(verdict(v, kind)); d.appendChild(h); box.appendChild(d); return d; };
    if (sc.flap) {
      const bad = sc.flap.reduce((a, f) => a + total(f.wrong_after_settle), 0), stale = sc.flap.reduce((a, f) => a + total(f.stale_vxlan_after_settle), 0);
      const d = section('Move away and back', bad ? 'misforwarded hosts' : stale ? 'stale VXLAN entries' : 'clean', bad ? 'bad' : stale ? 'warn' : 'ok');
      d.appendChild(table(['Returned after', 'Hosts', 'All leaves correct after', 'Misforwarded (leaf × host)', 'Stale VXLAN entries'],
        sc.flap.map((f) => [fmt(f.delay, f.delay < 1 ? 2 : 0) + ' s', fmt(f.hosts), f.converged_s == null ? 'not within 60 s' : fmt(f.converged_s, 1) + ' s',
          fmt(total(f.wrong_after_settle)), fmt(total(f.stale_vxlan_after_settle))])));
    }
    for (const [key, title] of [['move', 'One-way move, checked host by host'], ['reset', "Reset spine1's BGP sessions mid-move"]]) {
      const r = sc[key]; if (!r) continue;
      const bad = total(r.wrong), stale = total(r.stale);
      const d = section(title, bad ? 'misforwarded hosts' : stale ? 'stale VXLAN entries' : 'clean', bad ? 'bad' : stale ? 'warn' : 'ok');
      const peers = Object.entries(r.prefixes_per_spine || {}).map(([leaf, p]) => leaf + ': ' + Object.values(p).join(' / ')).join(' · ');
      d.appendChild(table(['Hosts moved', key === 'reset' ? 'Reset at' : '', 'All leaves correct after', 'Misforwarded (leaf × host)', 'Stale VXLAN entries'],
        [[fmt(r.moves), key === 'reset' ? fmt(r.reset_at_s, 1) + ' s' : '', r.converged_s == null ? 'not within window' : fmt(r.converged_s, 1) + ' s', fmt(bad), fmt(stale)]]));
      const p = document.createElement('p'); p.textContent = 'EVPN routes received from each spine, per leaf: ' + peers; d.appendChild(p);
    }
    if (sc.restart) {
      const r = sc.restart, bad = total(r.wrong), stale = total(r.stale);
      const d = section(`Kill and restart ${r.victim}'s bgpd mid-move`, bad ? 'misforwarded hosts' : stale ? 'stale VXLAN entries' : 'clean', bad ? 'bad' : stale ? 'warn' : 'ok');
      d.appendChild(table(['Hosts moved', 'Killed at', 'Restarted at', 'Misforwarded (leaf × host)', 'Stale VXLAN entries'],
        [[fmt(r.moves), fmt(r.killed_at_s, 1) + ' s', fmt(r.restarted_at_s, 1) + ' s', fmt(bad), fmt(stale)]]));
      const p = document.createElement('p');
      p.textContent = 'Sessions and EVPN routes per spine after restart: ' + Object.entries(r.peers_after || {}).map(([leaf, peers]) => leaf + ': ' + Object.values(peers).map((v) => v.join(' ')).join(' / ')).join(' · ');
      d.appendChild(p);
    }
    if (sc.dup) {
      const r = sc.dup, dad = total(r.dad_macs);
      const d = section('Duplicate hosts on two leaves', dad ? 'duplicates detected' : 'no detection', dad ? 'ok' : 'warn');
      d.appendChild(table(['Hosts', 'Winner seen from ' + r.observer, 'Flagged by duplicate detection'],
        [[fmt(r.hosts), Object.entries(r.winner || {}).map(([k, v]) => `${k}: ${v}`).join(', '), fmt(dad)]]));
    }
    if (sc.peerdel) {
      const r = sc.peerdel, a = r.after || {}, drops = (a.other_from_leaf || {}).drops || 0;
      const up = (a.other_from_leaf || {}).state === 'Established' && (a.leaf_from_other || {}).state === 'Established';
      const d = section(`Delete ${r.leaf}'s BGP peer ${r.deleted}`, up && !drops ? 'other sessions held' : 'session dropped', up && !drops ? 'ok' : 'bad');
      d.appendChild(table(['Command took', 'Slowest bgpd response', 'Other session after', 'Drops'],
        [[fmt(r.command_seconds, 2) + ' s', fmt(r.worst_vtysh_response_s, 2) + ' s', (a.other_from_leaf || {}).state || '—', fmt(drops)]]));
    }
  }

  function render() {
    const run = runs.find((r) => r.run_id === selected);
    if (!run) return;
    const rs = rows(run), moves = rs.filter((r) => r.wave >= 0), e = run.experiment || {};
    $('run-description').textContent = `${fmt(run.churn.hosts)} hosts · ${e.spines || 2} spines · ${new Date(run.started * 1000).toLocaleString()}` + (run.in_progress ? ' · running' : '');
    const all = moves.length ? moves : rs;
    $('s-moves').textContent = fmt(all.reduce((a, r) => a + r.moves, 0));
    $('s-moves-note').textContent = moves.length ? `${moves.length} waves of ${fmt(run.churn.hosts)}` : 'Initial learn only';
    const conv = all.map((r) => r.converge_seconds).filter((v) => v != null);
    $('s-conv').textContent = conv.length ? `${fmt(Math.min(...conv), 1)}–${fmt(Math.max(...conv), 1)} s` : '—';
    const rates = all.map((r) => r.rate).filter((v) => v);
    $('s-rate').textContent = rates.length ? `${fmt(Math.min(...rates))}–${fmt(Math.max(...rates))} moves/s on this VM` : 'Moves per second';
    const adv = moves.map((r) => r.adv).filter((v) => v != null), wd = moves.map((r) => r.wd).filter((v) => v != null);
    $('s-routes').textContent = adv.length ? `${fmt(adv.reduce((a, b) => a + b) / adv.length, 1)} / ${fmt(wd.reduce((a, b) => a + b) / wd.length, 1)}` : '—';
    $('s-routes-note').textContent = run.counts ? 'RT-2 adverts / withdrawals, all routers' : run.counting ? 'Counting routes from the captures…' : run.has_capture ? 'Counts pending' : 'Route counting was off for this run';
    const tb = $('wave-table').tBodies[0]; tb.replaceChildren();
    for (const r of rs) {
      const tr = tb.insertRow();
      [r.name, fmt(r.moves), r.converge_seconds == null ? 'not converged' : fmt(r.converge_seconds, 1) + ' s', fmt(r.rate), fmt(r.adv, 1), fmt(r.wd, 1), fmt(r.msgs, 2),
        fmt(r.bgpd, 1), fmt(r.zebra, 1), fmt(r.session_drops), fmt(r.dad)].forEach((v) => cell(tr, v));
    }
    $('count-note').textContent = run.counts ? 'Route and message counts come from BMP route mirroring on leaves 1–4 and the spines. CPU covers every router, including the routing-only leaf.'
      : 'Route and message columns need BMP mirroring. CPU covers every router, including the routing-only leaf.';
    convChart(rs); cpuChart(run); scenarios(run);
  }

  function preview() {
    const h = +$('f-hosts').value || 0, w = +$('f-waves').value || 0, s = +$('f-spines').value;
    $('preview').textContent = `${fmt(h)} hosts × ${w} wave${w === 1 ? '' : 's'}, ${s} spines`;
    const picks = [...document.querySelectorAll('input[name=scenario]:checked')].map((c) => c.parentElement.textContent.trim().toLowerCase());
    $('preview-detail').textContent = `${fmt(h * w)} moves` + (picks.length ? ' · then ' + picks.join(', ') : '') + ($('f-count').checked ? ' · routes counted' : '');
  }

  async function refresh() {
    try {
      const res = await fetch('/injected/runs'); state = await res.json(); runs = state.runs || [];
      $('connection').textContent = state.running ? 'Test running' : 'Connected'; $('connection').className = 'status-pill' + (state.running ? ' live' : '');
    } catch (err) { $('connection').textContent = 'Server unreachable'; $('connection').className = 'status-pill error'; return; }
    const sel = $('run-select'), prev = selected;
    sel.replaceChildren(...(runs.length ? runs.map((r) => new Option(`${r.run_id.slice(0, 6)} · ${fmt(r.churn.hosts)} hosts · ${(r.churn.waves || []).filter((w) => w.wave >= 0).length} waves${r.in_progress ? ' · running' : ''}`, r.run_id)) : [new Option('No injected runs yet', '')]));
    selected = runs.some((r) => r.run_id === prev) ? prev : (runs[0] || {}).run_id;
    if (selected) sel.value = selected;
    $('start').disabled = !!state.running; $('stop').disabled = !state.managed || state.stopping;
    $('h-state').textContent = state.stopping ? 'Stopping' : state.running ? 'Running' : 'Idle';
    $('h-mem').textContent = state.memory_available_kb ? fmt(state.memory_available_kb / 1024) + ' MB' : '—';
    $('h-count').textContent = runs.some((r) => r.counting) ? 'Counting…' : 'Idle';
    $('notice').hidden = !state.stop_note; if (state.stop_note) $('notice').textContent = state.stop_note;
    render();
  }

  $('run-select').addEventListener('change', (e) => { selected = e.target.value; render(); });
  document.querySelectorAll('#settings input, #settings select').forEach((c) => c.addEventListener('input', preview));
  $('settings').addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = {hosts: +$('f-hosts').value, waves: +$('f-waves').value, spines: +$('f-spines').value, timeout: +$('f-timeout').value,
      count_routes: $('f-count').checked, scenarios: [...document.querySelectorAll('input[name=scenario]:checked')].map((c) => c.value)};
    $('request-status').textContent = 'Starting…';
    const res = await fetch('/injected/run', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const out = await res.json().catch(() => ({}));
    $('request-status').textContent = res.ok ? 'Started. Topology setup takes about 3 minutes, then the hosts are learned and moved.' : (out.error || 'The run did not start.');
    refresh();
  });
  $('stop').addEventListener('click', async () => {
    const res = await fetch('/experiments/stop', {method: 'POST'}); const out = await res.json().catch(() => ({}));
    $('request-status').textContent = res.ok ? 'Stopping the run…' : (out.error || 'Could not stop the run.'); refresh();
  });
  new ResizeObserver(() => { if (selected) { const run = runs.find((r) => r.run_id === selected); if (run) { convChart(rows(run)); cpuChart(run); } } }).observe(document.querySelector('.results-column'));
  preview(); refresh(); setInterval(refresh, 5000);
})();
