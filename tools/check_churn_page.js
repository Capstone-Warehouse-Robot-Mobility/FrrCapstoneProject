// Run the Route churn page's script against the live UI with a fake DOM and print every number it shows.
// usage (from bgp_evpn_capstone/, with the UI running): node tools/check_churn_page.js [robots] [moves/min] [robots/leaf] [leaves/spine]
const fs = require('fs');
const [robots = '50000', mpm = '3', rpl = '250', ratio = '4'] = process.argv.slice(2);
const html = fs.readFileSync('ui/templates/churn.html', 'utf8');
const js = fs.readFileSync('ui/static/churn.js', 'utf8');

class El {
  constructor(tag, id) { this.tag = tag; this.id = id; this.children = []; this.attrs = {}; this._text = ''; this.value = ''; this.className = ''; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...cs) { cs.forEach((c) => typeof c === 'string' ? this._text += c : this.children.push(c)); }
  replaceChildren(...cs) { this.children = []; this._text = ''; this.append(...cs); }
  set textContent(t) { this._text = String(t); this.children = []; }
  get textContent() { return this._text; }
  set innerHTML(t) { this._text = ''; }
  addEventListener() {}
  get tBodies() { return [this._tb || (this._tb = new Table())]; }
}
class Table extends El { insertRow() { const r = new Row(); this.children.push(r); return r; } }
class Row extends El { insertCell() { const c = new El('td'); this.children.push(c); return c; } }

const els = {};
for (const m of html.matchAll(/id="([^"]+)"/g)) els[m[1]] = new El('div', m[1]);
Object.assign(els.robots, {value: robots}); els.mpm.value = mpm; els.rpl.value = rpl; els.ratio.value = ratio;
global.document = {getElementById: (id) => els[id] || null, createElementNS: (ns, t) => new El(t), createElement: (t) => new El(t)};
const realFetch = fetch;
global.fetch = (u) => realFetch('http://localhost:5000' + u);
eval(js);

setTimeout(() => {
  const rows = (id) => els[id].tBodies[0].children.map((r) => '  ' + r.children.map((c) => c._text + (c.className ? ` [${c.className}]` : '')).join(' | ')).join('\n');
  console.log('fabric:', els.fabric._text);
  console.log('designs:\n' + rows('designs'));
  console.log('chart:', els['chart-sub']._text);
  const svg = els.chart.children[0];
  console.log('chart texts:', svg.children.filter((c) => c._text).map((c) => c._text).join(' · '));
  console.log('counts:\n' + rows('counts'));
  console.log('rates note:', els['rates-note']._text);
  console.log('rates:\n' + rows('rates'));
  console.log('cuts:\n' + rows('cuts'));
}, 1500);
