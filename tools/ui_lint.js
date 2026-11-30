// Run bgp_faults.js against a tiny fake DOM with live data, then report overlapping or clipped SVG text.
// usage (from bgp_evpn_capstone/, with the UI running): node tools/ui_lint.js ui/templates/bgp_faults.html ui/static/bgp_faults.js <small|large|dense>
const fs = require('fs');
const BASE = 'http://localhost:5000';
const html = fs.readFileSync(process.argv[2], 'utf8');
const js = fs.readFileSync(process.argv[3], 'utf8');
const preset = process.argv[4] || 'large';

// ancestry classes per id, from a simple tag stack
const ancestry = {};
{
  const stack = [];
  const re = /<(\/?)([a-zA-Z0-9]+)([^>]*?)(\/?)>/g; let m;
  const voids = new Set(['meta', 'link', 'input', 'br', 'img', 'option']);
  while ((m = re.exec(html))) {
    const [, close, tag, attrs] = m;
    if (close) { while (stack.length && stack.pop().tag !== tag); continue; }
    const cls = (attrs.match(/class="([^"]*)"/) || [, ''])[1].split(/\s+/).filter(Boolean);
    const id = (attrs.match(/id="([^"]*)"/) || [])[1];
    if (id) ancestry[id] = stack.flatMap((s) => s.cls).concat(cls);
    if (!voids.has(tag.toLowerCase())) stack.push({tag, cls});
  }
}
class El {
  constructor(tag, id) { this.tag = tag; this.id = id; this.children = []; this.attrs = {}; this.dataset = {}; this.hidden = false; this.style = {}; this._text = ''; this.value = ''; this.options = []; this.className = ''; this.offsetWidth = 100; this.offsetHeight = 20; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  appendChild(c) { this.children.push(c); c.parent = this; return c; }
  append(...cs) { cs.forEach((c) => typeof c === 'string' ? this._text += c : this.appendChild(c)); }
  replaceChildren(...cs) { this.children = []; this._text = ''; this.options = []; cs.forEach((c) => { if (c instanceof Opt) this.options.push(c); else this.append(c); }); if (this.options.length && !this.options.some((o) => o.value === this.value)) this.value = this.options[0].value; }
  set textContent(t) { this._text = String(t); this.children = []; }
  get textContent() { return this._text; }
  addEventListener() {}
  closest(sel) { const c = sel.replace('.', ''); return (ancestry[this.rootId()] || []).includes(c) ? {} : null; }
  rootId() { let n = this; while (n && !n.id) n = n.parent; return n && n.id; }
  get tHead() { return this._th || (this._th = new Table()); }
  get tBodies() { return [this._tb || (this._tb = new Table())]; }
  get clientWidth() { return 0; }
}
class Table extends El { insertRow() { const r = new Row(); this.children.push(r); return r; } }
class Row extends El { insertCell() { const c = new El('td'); this.children.push(c); return c; } }
class Opt { constructor(t, v) { this.text = t; this.value = v; } }
const els = {};
for (const id of Object.keys(ancestry)) els[id] = new El('div', id);
els['wh-preset'].value = preset; els['wh-mpm'].value = '3'; els['host-traffic-mode'].value = 'silent';
global.document = {
  getElementById: (id) => els[id] || null,
  createElementNS: (ns, t) => new El(t), createElement: (t) => new El(t),
  body: new El('body'), addEventListener() {}, querySelectorAll: () => [], querySelector: () => null,
};
global.window = {innerWidth: 1400, innerHeight: 900};
global.Option = Opt;
global.localStorage = {getItem() { throw new Error('none'); }, setItem() {}};
global.setInterval = () => 0;
const realFetch = fetch;
global.fetch = (u, o) => realFetch(u.startsWith('http') ? u : BASE + u, o);
eval(js);

const FONT = {tick: 12.5, title: 12.5, lbl: 12.5, val: 13.5, lab: 13.5, num: 13.5, mark: 11, note: 12};
setTimeout(() => {
  let problems = 0;
  for (const [id, e] of Object.entries(els)) {
    const svg = e.children.find((c) => c.tag === 'svg'); if (!svg) continue;
    const [, , W, H] = svg.attrs.viewBox.split(' ').map(Number);
    const texts = [];
    const walk = (n) => { n.children.forEach((c) => { if (c.tag === 'text' && c._text) texts.push(c); walk(c); }); };
    walk(svg);
    const boxes = texts.map((t) => {
      const cls = (t.attrs.class || '').split(' ');
      const fs = cls.map((c) => FONT[c]).find(Boolean) || 13;
      const w = t._text.length * fs * (cls.includes('lbl') || cls.includes('val') || cls.includes('num') ? 0.6 : 0.55);
      const x = +t.attrs.x, y = +t.attrs.y, a = t.attrs['text-anchor'] || 'start';
      const x0 = a === 'end' ? x - w : a === 'middle' ? x - w / 2 : x;
      return {t: t._text, x0, x1: x0 + w, y0: y - fs * 0.8, y1: y + fs * 0.2};
    });
    const out = [];
    boxes.forEach((b) => { if (b.x0 < -1 || b.x1 > W + 1 || b.y0 < -1 || b.y1 > H + 1) out.push(`clipped: "${b.t}" x ${b.x0.toFixed(0)}..${b.x1.toFixed(0)} of ${W}`); });
    for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i], b = boxes[j];
      if (a.x0 < b.x1 - 2 && b.x0 < a.x1 - 2 && a.y0 < b.y1 - 2 && b.y0 < a.y1 - 2) out.push(`overlap: "${a.t}" / "${b.t}"`);
    }
    console.log(`${id} (${W}x${H}, ${texts.length} texts)` + (out.length ? '\n  ' + out.join('\n  ') : ' ok'));
    problems += out.length;
  }
  const show = (id) => els[id] && console.log(`#${id}: ${els[id]._text || els[id].children.map((c) => c.children.map((x) => x._text).join(' | ')).join('\n   ')}`);
  ['wh-headline', 'wh-note', 'wh-tiles', 'wh-tiles-lab', 'g-rt2-sub', 'g-rt2-note', 'g-fdb-note', 'g-hold-note', 'g-mac-note', 'g-msgs-note', 'knee-note', 'ho-note', 'spine-summary', 'spine-size-note', 'robot-routes-note', 'robot-msgs-note', 'host-behind-note', 'host-stale-note', 'dad-note', 'bmp-note', 'robot-wait-summary', 'batch-note', 'ov-clean', 'staggered-dad-status', 'robot-dad-wait-status'].forEach(show);
  console.log('problems', problems);
  process.exit(0);
}, 6000);
