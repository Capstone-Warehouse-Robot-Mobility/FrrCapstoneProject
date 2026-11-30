/* Check chart data assembly without a browser or network dependencies.
 * Run with: node tests/topotests/bgp_evpn_capstone/unit/test_mac_dad_ui.js
 */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const elements = new Map();
const handlers = {};
const timers = [];
const charts = [];
function node() {
    return {value: '', children: [], textContent: '',
        append(child) { this.children.push(child); if (!this.value && child.value) this.value = child.value; },
        replaceChildren() { this.children = []; this.value = ''; }, addEventListener() {}};
}
const context = {
    document: {getElementById(id) { if (!elements.has(id)) elements.set(id, node()); return elements.get(id); },
        createElement: node},
    Chart: class { constructor(element, config) { Object.assign(this, config); charts.push(this); } update() {} },
    io: () => ({on(name, callback) { handlers[name] = callback; }}),
    setInterval(callback) { timers.push(callback); }, console, Date
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname, '../ui/static/mac_dad.js'), 'utf8'), context);
const start = {action: 'MONITOR_START', run_id: 'test', enabled: true,
    hosts: [{host: 'host11', mac: '00:00:00:00:00:11'}], observers: ['leaf1'], output: '/tmp/test'};
handlers.network_event(start);
const base = {run_id: 'test', observer: 'leaf1', host: 'host11', utc: new Date().toISOString()};
handlers.network_event({action: 'MONITOR_BATCH', records: [
    {...base, kind: 'routes', sequence: 1, elapsed: 1, metrics: {macip: {per_router: {leaf1: 8}}}},
    {...base, kind: 'move', sequence: 2, elapsed: 2, phase: 'started', old_leaf: 'leaf1', new_leaf: 'leaf2'},
    {...base, kind: 'fdb', sequence: 3, elapsed: 3, baseline: false, operation: 'update', returned: false,
        interface: 'vni1000', remote_vtep: '10.0.0.2', mac: start.hosts[0].mac, flags: 18, state: 2},
    {...base, kind: 'state', source: 'mac', sequence: 4, elapsed: 4,
        state: {type: 'remote', remoteVtep: '10.0.0.2', localSequence: 1, remoteSequence: 2, isDuplicate: true, detectionCount: 5}}
]});
timers[0]();
assert.equal(charts.length, 3);
assert.equal(charts[0].data.datasets[0].data[0].y, 8);
assert.equal(charts[1].data.datasets[0].data.length, 2);
assert.equal(charts[2].data.datasets.find(d => d.label.includes('isDuplicate')).data[0].y, 1);
charts.forEach(chart => { assert.equal(chart.options.scales.x.min, 0); assert.equal(chart.options.scales.x.max, 4); });
const count = charts[1].data.datasets[0].data.length;
handlers.network_event({action: 'MONITOR_BATCH', records: [{...base, run_id: 'old', sequence: 5, kind: 'move', elapsed: 100}]});
timers[0]();
assert.equal(charts[1].data.datasets[0].data.length, count);
console.log('PASS: route counts, move/FDB points, DAD flag, shared time axis, old-run rejection');
