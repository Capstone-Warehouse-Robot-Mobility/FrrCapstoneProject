// Churn runs page: start an injected-churn run and compare each wave's route changes per leaf with the formula.
(() => {
  const $ = (id) => document.getElementById(id);
  const fmt = (n, d = 0) => n == null ? '—' : Number(n).toLocaleString('en-US', {maximumFractionDigits: d, minimumFractionDigits: d});
  const cell = (tr, text, cls) => { const td = tr.insertCell(); td.textContent = text; if (cls) td.className = cls; };
  let runs = [], selected = null;

  // Per robot leaf, averaged over the robot leaves: what the formula expects and what BMP counted.
  function waveRows(run) {
    const exp = run.experiment || {}, opt = run.churn.options || {};
    // Anchor groups split the robots like planes do, on one fabric: each anchor hears 1/G of the moves.
    const P = exp.planes || 1, G = opt.anchor_groups > 1 ? opt.anchor_groups : P;
    // EVPN to N spines only: each leaf gets N copies instead of one per spine of its plane.
    const spinesPerPlane = opt.overlay_spines ? Math.min(opt.overlay_spines, (exp.spines || 2) / P) : (exp.spines || 2) / P;
    const leaves = run.churn.leaves || [], counts = Object.fromEntries((run.counts || []).map((c) => [c.wave, c]));
    // Anchor scoping: robot routes reach only each plane's anchor, so the formula and BMP columns follow
    // the anchors, and the robot leaves' own count (which should be about zero) gets a column of its own.
    const anchors = Object.values(run.churn.anchors || {}), observed = anchors.length ? anchors : leaves;
    const mean = (f, over = leaves) => over.length ? over.reduce((a, l) => a + (f(l) || 0), 0) / over.length : null;
    const changes = (c) => (l) => (c.by_router[l + '_advertise'] || 0) + (c.by_router[l + '_withdraw'] || 0);
    return run.churn.waves.map((w) => {
      const c = counts[w.wave], perRoute = w.wave < 0 ? 2 : 4;  // the initial learn has nothing to withdraw
      return {
        wave: w.wave < 0 ? 'Initial learn' : `Wave ${w.wave + 1}`, moved: w.moves,
        formula: perRoute * spinesPerPlane * w.moves / G,
        measured: c ? mean(changes(c), observed) : null,
        robotLeaves: c && anchors.length ? mean(changes(c)) : null,
        updates: w.updates_by_router ? mean((l) => w.updates_by_router[l]) : null,
        converged: w.converge_seconds, cpu: w.cpu ? mean((l) => (w.cpu[l] || {}).bgpd) : null,
      };
    });
  }

  function render() {
    const run = runs.find((r) => r.run_id === selected) || runs[0];
    const body = $('waves').tBodies[0]; body.replaceChildren(); $('verdict').textContent = '';
    if (!run) { $('run-description').textContent = 'No runs yet.'; return; }
    const e = run.experiment || {}, opt = run.churn.options;
    $('run-description').textContent = `${run.run_id} · ${fmt(run.churn.hosts)} hosts · ${e.spines} spines · ${e.leaves} robot leaves`
      + ((e.planes || 1) > 1 ? ` · ${e.planes} planes` : '') + (opt && opt.overlay_spines ? ` · EVPN to ${opt.overlay_spines} spines` : '')
      + (opt && opt.shared_rd ? ' · shared RD' : '') + (opt && opt.anchor ? (opt.anchor_groups > 1 ? ` · ${opt.anchor_groups} anchor groups` : ' · anchor') : '') + (run.in_progress ? ' · running' : '');
    const rows = waveRows(run), anchored = !!(opt && opt.anchor);
    const head = $('waves').tHead.rows[0].cells, per = anchored ? 'per anchor' : 'per leaf';
    head[2].textContent = `Formula ${per}`; head[3].textContent = `Measured ${per} (BMP)`;
    $('robot-leaves-col').hidden = !anchored;
    rows.forEach((r) => {
      const tr = body.insertRow(), match = r.measured != null && Math.abs(r.measured - r.formula) <= 0.01 * r.formula;
      const expectedLess = !opt || opt.shared_rd;  // older runs may have used a research option
      cell(tr, r.wave); cell(tr, fmt(r.moved)); cell(tr, fmt(r.formula));
      cell(tr, r.measured == null ? (run.counting ? 'counting…' : run.has_capture ? '—' : 'not counted') : fmt(r.measured), r.measured == null ? '' : match ? 'ok' : expectedLess ? '' : 'bad');
      if (anchored) cell(tr, r.robotLeaves == null ? '—' : fmt(r.robotLeaves));
      cell(tr, fmt(r.updates)); cell(tr, r.converged == null ? 'not converged' : `${fmt(r.converged, 1)} s`, r.converged == null ? 'bad' : '');
      cell(tr, r.cpu == null ? '—' : `${fmt(r.cpu, 2)} s`);
    });
    const counted = rows.filter((r) => r.measured != null);
    if (counted.length) {
      const exact = counted.every((r) => Math.abs(r.measured - r.formula) <= 0.01 * r.formula);
      const quiet = anchored && counted.every((r) => r.robotLeaves != null && r.robotLeaves <= 0.01 * r.formula);
      $('verdict').textContent = anchored ? (exact && quiet ? 'Each anchor gets what the formula predicts, and robot leaves get almost none of the robot churn.'
          : 'Anchor scoping: the anchors or the robot leaves differ from what the design predicts on some waves.')
        : exact ? 'BMP counts match the formula on every wave.'
        : opt && opt.shared_rd ? 'Fewer than the formula, as expected with a shared RD: the new route replaces the old one, so most withdrawals never reach the leaves.'
        : opt ? 'BMP counts differ from the formula on some waves: the leaves did not receive every route change.'
        : 'BMP counts differ from the formula on some waves. This run predates the record of research options (EVPN to 2 spines, shared RD), which cut the count on purpose.';
    }
  }

  async function refresh() {
    let o; try { o = await (await fetch('/injected/runs')).json(); } catch (err) { $('status').textContent = 'The lab UI server is not answering.'; return; }
    runs = o.runs || [];
    const sel = $('run-select'), keep = selected || (runs[0] && runs[0].run_id);
    sel.replaceChildren(...runs.map((r) => { const opt = document.createElement('option'); opt.value = r.run_id;
      opt.textContent = `${new Date(r.started * 1000).toLocaleString()} · ${fmt(r.churn.hosts)} hosts`; return opt; }));
    if (keep) sel.value = keep; selected = sel.value || null;
    $('status').textContent = o.running ? (o.stopping ? 'Stopping the run…' : 'A run is in progress.')
      : `Ready. ${fmt(o.memory_available_kb / 1024)} MB of memory free.` + (o.stop_note ? ` Last run: ${o.stop_note}` : '');
    $('start').disabled = !!o.running; $('stop').disabled = !(o.running && o.managed && !o.stopping);
    render();
  }

  $('run-select').addEventListener('change', (e) => { selected = e.target.value; render(); });
  $('settings').addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = {hosts: +$('f-hosts').value, waves: +$('f-waves').value, spines: +$('f-spines').value,
                  leaves: +$('f-leaves').value, planes: +$('f-planes').value, anchor_groups: +$('f-anchor').value, count_routes: true, scenarios: []};
    const res = await fetch('/injected/run', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const out = await res.json().catch(() => ({}));
    $('status').textContent = res.ok ? 'Starting: building the fabric and learning the hosts…' : out.error || 'Could not start the run.';
    selected = null; refresh();
  });
  $('stop').addEventListener('click', async () => {
    const res = await fetch('/injected/stop', {method: 'POST'}); const out = await res.json().catch(() => ({}));
    $('status').textContent = res.ok ? 'Stopping the run…' : out.error || 'Could not stop the run.';
  });
  refresh(); setInterval(refresh, 5000);
})();
