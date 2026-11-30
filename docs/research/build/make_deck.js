// Build "Scaling EVPN for Warehouse Robots" (pptxgenjs). usage: node build.js <out.pptx>
const pptxgen = require('pptxgenjs');
const out = process.argv[2] || 'deck.pptx';
const pres = new pptxgen();
pres.layout = 'LAYOUT_WIDE'; // 13.333 x 7.5 in
pres.title = 'Scaling EVPN for Warehouse Robots';
pres.author = 'FRR capstone team';
pres.theme = { headFontFace: 'Arial', bodyFontFace: 'Calibri' };

// Palette: warehouse charcoal + safety orange; green = anchor, red = old/problem, blue = robot/new.
const K = { ink: '1F2A3C', muted: '5E6B7D', line: 'D5DCE6', bg: 'F3F5F8', white: 'FFFFFF',
  orange: 'E8811E', orangeSoft: 'FCEBD9', green: '178A68', greenSoft: 'DDF2EA',
  red: 'C0392B', redSoft: 'F8E1DE', blue: '2D6CD6', blueSoft: 'E1EAFB', purple: '6E48B8', purpleSoft: 'ECE5F8', grey: 'B9C2CF' };
const W = 13.333;

pres.defineSlideMaster({ title: 'CONTENT', background: { color: K.white },
  objects: [{ text: { text: 'Scaling EVPN for warehouse robots', options: { x: 0.6, y: 7.0, w: 6, h: 0.3, fontSize: 10, color: K.muted, fontFace: 'Calibri' } } }],
  slideNumber: { x: 12.2, y: 7.0, w: 0.6, h: 0.3, fontSize: 10, color: K.muted, align: 'right' } });
pres.defineSlideMaster({ title: 'DARK', background: { color: K.ink } });

const fitWarn = [];
const fit = (text, o) => { if (!o.w || !o.h) return; const pt = o.fontSize || 16, em = pt / 72, cw = em * ((o.bold || o.fontFace === 'Arial') ? 0.56 : 0.5);
  const paras = typeof text === 'string' ? [text] : [text.map((r) => r.text).join('')];
  let lines = 0; paras.forEach((t) => t.split('\n').forEach((ln) => { lines += Math.max(1, Math.ceil(ln.length * cw / o.w)); }));
  if (typeof text !== 'string' && text.some((r) => r.options && r.options.bullet)) lines = text.reduce((n, r) => n + Math.max(1, Math.ceil((r.text.length * cw + 0.35) / o.w)), 0) + text.length * 0.08;
  const need = lines * em * 1.2; if (need > o.h + 0.02) fitWarn.push(`${(typeof text === 'string' ? text : text.map((r) => r.text).join(' ')).slice(0, 50)} | need ${need.toFixed(2)} have ${o.h}`); };
const T = (s, text, o = {}) => { fit(text, o); return s.addText(text, { isTextBox: true, fontFace: 'Calibri', color: K.ink, fontSize: 16, valign: 'top', margin: 0, ...o }); };
const title = (s, text) => T(s, text, { x: 0.6, y: 0.4, w: 12.1, h: 0.8, fontFace: 'Arial', fontSize: 32, bold: true, valign: 'middle' });
const box = (s, x, y, w, h, fill, line, o = {}) => s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w, h, rectRadius: 0.08, fill: { color: fill }, line: { color: line || fill, width: o.lw || 1 }, ...o.extra });
const label = (s, x, y, w, h, text, fill, line, o = {}) => { box(s, x, y, w, h, fill, line, o); T(s, text, { x, y, w, h, align: 'center', valign: 'middle', fontSize: o.fs || 14, bold: o.bold !== false, color: o.color || K.ink }); };
const arrow = (s, x1, y1, x2, y2, color, o = {}) => s.addShape(pres.shapes.LINE, { x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.max(Math.abs(x2 - x1), 0.001), h: Math.max(Math.abs(y2 - y1), 0.001),
  flipH: x2 < x1, flipV: y2 < y1, line: { color, width: o.w || 2, dashType: o.dash || 'solid', endArrowType: o.noHead ? undefined : 'triangle' } });
const circleNum = (s, x, y, n, color) => { s.addShape(pres.shapes.OVAL, { x, y, w: 0.5, h: 0.5, fill: { color }, line: { color } }); T(s, String(n), { x, y, w: 0.5, h: 0.5, align: 'center', valign: 'middle', bold: true, color: K.white, fontSize: 16 }); };
const stat = (s, x, y, w, big, small, color) => { T(s, big, { x, y, w, h: 0.9, fontFace: 'Arial', fontSize: 40, bold: true, color }); T(s, small, { x, y: y + 0.9, w, h: 0.6, fontSize: 14, color: K.muted }); };
const tag = (s, x, y, text, fill, color) => { const w = 0.13 * text.length + 0.4; box(s, x, y, w, 0.34, fill, fill); T(s, text, { x, y, w, h: 0.34, align: 'center', valign: 'middle', fontSize: 12, bold: true, color }); };
const bullets = (s, items, o) => T(s, items.map((t, i) => ({ text: t, options: { bullet: true, breakLine: i < items.length - 1, paraSpaceAfter: 6 } })), { fontSize: 16, ...o });

// ---------- 1 title
let s = pres.addSlide({ masterName: 'DARK' });
T(s, 'FRR CAPSTONE · WAREHOUSE ROBOT MOBILITY', { x: 0.8, y: 1.6, w: 11, h: 0.4, fontSize: 14, bold: true, color: K.orange, charSpacing: 2 });
T(s, 'Scaling EVPN for warehouse robots', { x: 0.8, y: 2.0, w: 11.9, h: 1.4, fontFace: 'Arial', fontSize: 44, bold: true, color: K.white });
T(s, 'Today every robot move costs every switch. Three overlay changes, and a recommendation.', { x: 0.8, y: 3.5, w: 11, h: 0.8, fontSize: 22, color: 'C9D3E1' });
// small fabric motif
const motif = [[8.6, 5.3], [9.6, 5.3], [10.6, 5.3], [11.6, 5.3]];
motif.forEach(([x, y]) => { s.addShape(pres.shapes.OVAL, { x, y: y + 0.9, w: 0.32, h: 0.32, fill: { color: '3A4A63' }, line: { color: '3A4A63' } }); });
[[9.1, 5.3], [11.1, 5.3]].forEach(([x, y]) => { s.addShape(pres.shapes.OVAL, { x, y, w: 0.32, h: 0.32, fill: { color: K.orange }, line: { color: K.orange } }); });
s.addNotes('Title. The project: emulate warehouse robot mobility on an IP fabric with FRR, BGP EVPN and VXLAN, find where it breaks, and propose fixes.');

// ---------- 2 problem
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Every robot move costs every switch');
const chips = [['moves/s, whole warehouse', K.blueSoft, K.blue], ['2 routes per robot', K.orangeSoft, K.orange], ['2 (add + remove)', K.orangeSoft, K.orange], ['spines', K.blueSoft, K.blue]];
T(s, 'EVPN updates per leaf =', { x: 0.6, y: 1.3, w: 6, h: 0.45, fontSize: 18, bold: true, valign: 'middle' });
let cx = 0.6; chips.forEach(([t, f, c], i) => { const w = 0.115 * t.length + 0.5; label(s, cx, 1.85, w, 0.5, t, f, f, { fs: 15, color: c }); cx += w; if (i < 3) { T(s, '×', { x: cx, y: 1.85, w: 0.35, h: 0.5, align: 'center', valign: 'middle', fontSize: 20, bold: true, color: K.muted }); cx += 0.35; } });
T(s, 'Large warehouse from the proposal: 50,000 robots · 200 leaves · 4 spines · 3 moves per robot per minute = 2,500 moves/s. BMP counts in our FRR lab match this formula exactly.', { x: 0.6, y: 2.6, w: 12, h: 0.7, fontSize: 16, color: K.muted });
stat(s, 0.6, 3.4, 3.6, '40,000/s', 'updates every leaf must process', K.red);
stat(s, 4.6, 3.4, 3.6, '4,000/s', 'what FRR handles in our lab', K.ink);
stat(s, 8.6, 3.4, 4.2, '63k–133k/s', 'production router (published)', K.green);
box(s, 0.6, 5.2, 12.1, 1.4, K.bg, K.bg);
T(s, [{ text: 'The real problem is growth. ', options: { bold: true } }, { text: 'A leaf serves 250 robots but processes the moves of all 50,000. A bigger warehouse or more spines multiplies every leaf’s load: 1,000 spines would mean 800,000 updates/s per leaf.' }],
  { x: 0.9, y: 5.35, w: 11.5, h: 1.1, fontSize: 17, valign: 'middle' });
s.addNotes('The formula is exact: BMP route mirroring in the lab counted 4 x spines updates per leaf per move. Blue factors are addressed by zones/anchors, orange by one-update-per-move.');

// ---------- 3 how a move travels today
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'How a robot move travels today');
label(s, 2.4, 1.5, 2.6, 0.6, 'spines', K.white, K.ink, { fs: 16 });
const leafX = [0.6, 1.75, 2.9, 4.05, 5.2, 6.35];
leafX.forEach((x, i) => { const isNew = i === 3, isOld = i === 2;
  label(s, x, 4.1, 1.0, 0.5, isNew ? 'leaf 4' : isOld ? 'leaf 3' : i === 5 ? 'leaf 200' : i === 4 ? '…' : `leaf ${i + 1}`, isNew ? K.blueSoft : isOld ? K.redSoft : K.white, isNew ? K.blue : isOld ? K.red : K.grey, { fs: 13 }); });
arrow(s, 4.55, 4.1, 3.9, 2.12, K.blue, { w: 3 });
leafX.forEach((x, i) => { if (i !== 3) arrow(s, 3.7, 2.12, x + 0.5, 4.08, K.red, { w: 1.5 }); });
s.addShape(pres.shapes.OVAL, { x: 4.4, y: 5.0, w: 0.3, h: 0.3, fill: { color: K.ink }, line: { color: K.ink } });
T(s, 'robot joins an access point on leaf 4', { x: 4.8, y: 4.98, w: 3, h: 0.45, fontSize: 13, color: K.muted });
T(s, 'copied to every leaf, from every spine', { x: 0.6, y: 2.9, w: 2.6, h: 0.6, fontSize: 13, color: K.red, bold: true });
const steps3 = ['The robot joins an access point on leaf 4; leaf 4 learns its address.',
  'Leaf 4 advertises 2 EVPN routes (MAC, MAC+IP) to the spines.',
  'Every spine sends them to all 199 other leaves.',
  'The old leaf (3) withdraws its 2 routes: again to every leaf.',
  'The fleet controller’s next message is tunnelled straight to leaf 4.'];
steps3.forEach((t, i) => { circleNum(s, 7.9, 1.5 + i * 1.0, i + 1, K.ink); T(s, t, { x: 8.55, y: 1.5 + i * 1.0, w: 4.2, h: 0.85, fontSize: 15 }); });
s.addNotes('Fleet controller = the warehouse server that gives robots tasks and receives their status (VDA 5050 over MQTT). Robots talk to it, not to each other.');

// ---------- 4 quick wins
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Quick wins, measured in the lab');
T(s, 'Configuration only, on unmodified FRR. 4 spines, 8 leaves, 2,000 robots each moving once, 2 runs per setting.', { x: 0.6, y: 1.3, w: 12, h: 0.55, fontSize: 16, color: K.muted });
const qw = [['−50%', 'route updates per leaf', 'EVPN sessions to 2 spines only (traffic still uses every spine)', K.blue],
  ['−39%', 'route updates per leaf', 'One route distinguisher for the robot VNI on every leaf', K.orange],
  ['−86%', 'UPDATE messages', 'Both together; convergence 69 s → 20 s', K.green]];
qw.forEach(([big, small, what, c], i) => { const x = 0.6 + i * 4.15; box(s, x, 2.1, 3.85, 3.6, K.bg, K.bg);
  T(s, big, { x: x + 0.35, y: 2.35, w: 3.2, h: 1.1, fontFace: 'Arial', fontSize: 54, bold: true, color: c });
  T(s, small, { x: x + 0.35, y: 3.45, w: 3.2, h: 0.4, fontSize: 15, color: K.muted });
  T(s, what, { x: x + 0.35, y: 4.05, w: 3.2, h: 1.4, fontSize: 16 }); });
T(s, 'These shrink the multiplier, but every leaf still hears every move. The three options change that.', { x: 0.6, y: 6.05, w: 12, h: 0.55, fontSize: 16, bold: true });
s.addNotes('Shared RD: a robot route has one key fabric-wide, so the new route replaces the old one at the spine and most withdrawals stop there. Combined run: -71% route updates, -86% UPDATEs, 20 s to converge.');

// ---------- 5 three options overview
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Three ways to fix the overlay');
const opts = [['1', 'Tracking zones', 'Moves inside a zone stay inside the zone', 'architecture', '10× per leaf', K.blue, K.blueSoft],
  ['2', 'One update per move', 'A move sends 1 route that replaces the old one, not 4', 'NLRI + procedure', 'up to 4× per move', K.orange, K.orangeSoft],
  ['3', 'Anchor scoping', 'Only the switch next to the fleet controller tracks robots', 'architecture + config', '~all of it for ordinary leaves', K.green, K.greenSoft]];
opts.forEach(([n, name, idea, kind, gain, c, soft], i) => { const x = 0.6 + i * 4.15;
  box(s, x, 1.5, 3.85, 4.9, soft, soft);
  s.addShape(pres.shapes.OVAL, { x: x + 0.35, y: 1.8, w: 0.8, h: 0.8, fill: { color: c }, line: { color: c } });
  T(s, n, { x: x + 0.35, y: 1.8, w: 0.8, h: 0.8, align: 'center', valign: 'middle', fontFace: 'Arial', fontSize: 28, bold: true, color: K.white });
  T(s, name, { x: x + 0.35, y: 2.85, w: 3.3, h: 0.5, fontFace: 'Arial', fontSize: 19, bold: true });
  T(s, idea, { x: x + 0.35, y: 3.45, w: 3.2, h: 1.1, fontSize: 16 });
  T(s, kind.toUpperCase(), { x: x + 0.35, y: 4.75, w: 3.2, h: 0.35, fontSize: 12, bold: true, color: c, charSpacing: 1 });
  T(s, gain, { x: x + 0.35, y: 5.15, w: 3.2, h: 0.9, fontSize: 18, bold: true }); });
s.addNotes('All three stay inside BGP EVPN. They combine: zones or anchors decide who hears a move; option 2 decides what each move costs.');

// ---------- 6 option 1 zones
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Option 1 · Tracking zones');
label(s, 2.6, 1.4, 2.8, 0.5, 'fleet controller’s leaf', K.white, K.ink, { fs: 13 });
T(s, 'knows only: robot 17 → zone 1', { x: 2.3, y: 1.95, w: 3.4, h: 0.35, fontSize: 12, color: K.muted, align: 'center' });
box(s, 0.6, 2.5, 3.3, 3.6, K.blueSoft, K.blue); box(s, 4.1, 2.5, 3.3, 3.6, K.greenSoft, K.green);
label(s, 1.3, 2.7, 1.9, 0.5, 'zone 1 gateway', K.white, K.blue, { fs: 13, lw: 2 });
label(s, 4.8, 2.7, 1.9, 0.5, 'zone 2 gateway', K.white, K.green, { fs: 13, lw: 2 });
arrow(s, 3.6, 1.9, 2.25, 2.68, K.grey, { noHead: true }); arrow(s, 4.4, 1.9, 5.75, 2.68, K.grey, { noHead: true });
[0.75, 1.55, 2.35, 3.15].forEach((x) => label(s, x, 4.4, 0.65, 0.4, 'leaf', K.white, K.grey, { fs: 11, bold: false }));
[4.25, 5.05, 5.85, 6.65].forEach((x) => label(s, x, 4.4, 0.65, 0.4, 'leaf', K.white, K.grey, { fs: 11, bold: false }));
arrow(s, 1.6, 5.3, 2.5, 5.3, K.ink, { w: 2.5 });
T(s, 'move inside zone 1', { x: 0.8, y: 5.45, w: 2.6, h: 0.35, fontSize: 12, align: 'center' });
arrow(s, 2.65, 4.38, 2.3, 3.22, K.blue, { dash: 'dash', w: 2 });
T(s, 'zone 2 hears nothing', { x: 4.3, y: 5.3, w: 2.9, h: 0.4, fontSize: 13, color: K.muted, align: 'center' });
bullets(s, ['Zones of neighbouring access points, each its own EVPN domain with a zone gateway.',
  'Outside a zone, its robots sit behind the gateway: a move inside the zone isn’t news outside it.',
  'A leaf’s load depends on its zone, not the warehouse.',
  'Standard EVPN: the RFC 9014 interconnect gateway, used today between data centers.'], { x: 7.8, y: 1.45, w: 5.0, h: 3.6 });
stat(s, 7.8, 5.15, 2.7, '40k → 4k', 'updates/s per leaf (10 zones)', K.blue);
T(s, 'Draw zone edges where robots rarely cross: aisle ends, chokepoints.', { x: 10.6, y: 5.3, w: 2.2, h: 1.1, fontSize: 13, color: K.muted });
s.addNotes('Mobile networks do the same: a handover updates the local anchor, not the whole core. Risk: the gateway is critical (run a pair); FRR lacks the RFC 9014 gateway role, so a lab test emulates it with zone route targets.');

// ---------- 7 option 2
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Option 2 · One update per move');
T(s, 'TODAY: 4 UPDATES', { x: 0.6, y: 1.4, w: 5, h: 0.35, fontSize: 13, bold: true, color: K.red, charSpacing: 1 });
[['+ MAC (leaf 4)', K.blueSoft], ['+ MAC+IP (leaf 4)', K.blueSoft], ['− MAC (leaf 3)', K.redSoft], ['− MAC+IP (leaf 3)', K.redSoft]].forEach(([t, f], i) => label(s, 0.6 + i * 3.05, 1.8, 2.85, 0.55, t, f, f, { fs: 14 }));
T(s, 'PROPOSED: 1 UPDATE THAT REPLACES THE OLD ROUTE', { x: 0.6, y: 2.7, w: 8, h: 0.35, fontSize: 13, bold: true, color: K.green, charSpacing: 1 });
label(s, 0.6, 3.1, 4.2, 0.6, 'MAC+IP from leaf 4 · arrived 10:02:31.204', K.greenSoft, K.green, { fs: 14 });
arrow(s, 4.85, 3.4, 5.6, 3.4, K.green, { w: 2.5 });
label(s, 5.65, 3.1, 1.4, 0.6, 'spine', K.white, K.ink, { fs: 14 });
arrow(s, 7.1, 3.4, 7.85, 3.4, K.green, { w: 2.5 });
T(s, 'replaces leaf 3’s route at every leaf', { x: 7.95, y: 3.15, w: 4.8, h: 0.5, fontSize: 15, valign: 'middle' });
s.addTable([
  [{ text: 'Change', options: { bold: true, fill: { color: K.bg } } }, { text: 'Kind', options: { bold: true, fill: { color: K.bg } } }, { text: 'Effect', options: { bold: true, fill: { color: K.bg } } }],
  ['Advertise only the MAC+IP route (RFC 9721: MAC-only route optional)', 'NLRI', '2 routes → 1'],
  ['One route distinguisher for the robot VNI on every leaf', 'config', 'new route replaces old at the spine (measured −39%)'],
  ['Mobility sequence = arrival time in ms (fits the 32-bit field)', 'overlay procedure', 'newest arrival wins, even if the new leaf never saw the old route'],
], { x: 0.6, y: 4.1, w: 12.1, colW: [5.6, 1.9, 4.6], fontFace: 'Calibri', fontSize: 14, color: K.ink, border: { type: 'solid', color: K.line, pt: 1 }, margin: 0.08 });
s.addNotes('Worst case 2 updates: the old leaf’s withdrawal reaches the spine before the new route. Arrival time = last-writer-wins, the rule distributed databases use; needs clocks synced to about a millisecond (PTP or NTP). MAC+IP-only and arrival time are small C changes in zebra.');

// ---------- 8 option 3
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Option 3 · Anchor scoping');
label(s, 2.4, 1.35, 2.8, 0.5, 'fleet controller', K.purpleSoft, K.purple, { fs: 14 });
label(s, 1.6, 2.15, 1.9, 0.5, 'anchor A', K.greenSoft, K.green, { fs: 14, lw: 2 });
label(s, 4.1, 2.15, 1.9, 0.5, 'anchor B', K.greenSoft, K.green, { fs: 14, lw: 2 });
arrow(s, 3.8, 1.85, 3.8, 2.15, K.ink, { noHead: true });
[0.9, 2.5, 4.1, 5.7].forEach((x) => label(s, x, 3.3, 1.0, 0.4, 'spine', K.white, K.grey, { fs: 12, bold: false }));
const l3 = [[0.6, 'leaf', K.white, K.grey], [1.85, 'old leaf', K.redSoft, K.red], [3.1, 'new leaf', K.blueSoft, K.blue], [4.35, 'leaf', K.white, K.grey], [5.6, 'leaf', K.white, K.grey]];
l3.forEach(([x, t, f, c]) => label(s, x, 4.5, 1.05, 0.45, t, f, c, { fs: 12 }));
arrow(s, 3.62, 4.48, 3.1, 3.72, K.green, { w: 3 }); arrow(s, 3.0, 3.28, 2.6, 2.67, K.green, { w: 3 });
T(s, 'route → anchors only', { x: 3.75, y: 3.85, w: 2.6, h: 0.35, fontSize: 13, bold: true, color: K.green });
T(s, 'withdraws on Wi-Fi disconnect', { x: 1.2, y: 5.05, w: 2.5, h: 0.35, fontSize: 12, color: K.red });
T(s, 'other leaves hear nothing', { x: 4.3, y: 5.05, w: 2.6, h: 0.35, fontSize: 12, color: K.muted });
bullets(s, ['Robots only talk to the fleet controller, so only its leaf, the anchor, needs every robot’s location.',
  'Robot routes carry a "robot" label (route target) that only anchors import; spines pass them only to anchors.',
  'Every other leaf reaches robots through one default route from the anchor.',
  'The old leaf withdraws when the access point reports the robot left.'], { x: 7.3, y: 1.45, w: 5.5, h: 3.6 });
stat(s, 7.3, 5.2, 2.6, '~0', 'updates/s on an ordinary leaf', K.green);
stat(s, 10.1, 5.2, 2.7, '5,000/s', 'per anchor (with option 2)', K.ink);
s.addNotes('Anchor pair for redundancy; split robots into VNIs, each with its own anchor pair, if one pair gets busy. Any robot-to-robot traffic passes through the anchor.');

// ---------- 9 option 3 step by step
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Option 3, step by step: robot 17 moves');
const st = [['Robot drives to a new spot', 'Its Wi-Fi switches from an access point on leaf 3 to one on leaf 4.', K.blue],
  ['New leaf writes a note', '"Robot 17 is with me", labelled for anchors only.', K.blue],
  ['Spines read the label', 'They deliver the note to the two anchors and nobody else.', K.green],
  ['Old leaf cleans up', 'Its access point says the robot left, so leaf 3 withdraws its note.', K.red],
  ['Controller sends a task', 'Controller → anchor → spine → leaf 4 → access point → robot.', K.purple],
  ['Robot replies', 'Leaf 4 sends anything it doesn’t know to the anchor (default route).', K.purple]];
st.forEach(([h, d, c], i) => { const col = i % 3, row = Math.floor(i / 3); const x = 0.6 + col * 4.15, y = 1.5 + row * 2.65;
  box(s, x, y, 3.85, 2.35, K.bg, K.bg); circleNum(s, x + 0.3, y + 0.3, i + 1, c);
  T(s, h, { x: x + 0.95, y: y + 0.2, w: 2.75, h: 0.75, fontSize: 17, bold: true, valign: 'middle' });
  T(s, d, { x: x + 0.3, y: y + 1.0, w: 3.3, h: 1.2, fontSize: 15 }); });
s.addNotes('Front-desk analogy: today every employee gets an email when anyone changes desks; with anchor scoping only the front desk is told, and anyone who wants that person goes through the front desk.');

// ---------- 10 still BGP
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Still BGP EVPN: only the label changes');
box(s, 0.6, 1.6, 5.6, 2.3, K.white, K.grey, { lw: 2 }); box(s, 7.1, 1.6, 5.6, 2.3, K.white, K.green, { lw: 2 });
T(s, 'Today’s route', { x: 0.9, y: 1.8, w: 5, h: 0.4, fontSize: 16, bold: true, color: K.muted });
T(s, '"robot 17 is with leaf 4"', { x: 0.9, y: 2.35, w: 5, h: 0.5, fontSize: 20, bold: true });
T(s, 'label: everyone', { x: 0.9, y: 3.05, w: 5, h: 0.5, fontSize: 18, bold: true, color: K.red });
T(s, 'Anchor scoping', { x: 7.4, y: 1.8, w: 5, h: 0.4, fontSize: 16, bold: true, color: K.green });
T(s, '"robot 17 is with leaf 4"', { x: 7.4, y: 2.35, w: 5, h: 0.5, fontSize: 20, bold: true });
T(s, 'label: anchors only', { x: 7.4, y: 3.05, w: 5, h: 0.5, fontSize: 18, bold: true, color: K.green });
arrow(s, 6.3, 2.75, 7.0, 2.75, K.ink, { w: 2.5 });
const tools = [['The route', 'a normal EVPN type-2 route'], ['The label', 'a normal route target'], ['The filter', 'spine route-map, or RFC 4684 route-target filtering'], ['"Send unknown to me"', 'a normal EVPN type-5 default route']];
tools.forEach(([a, b], i) => { const x = 0.6 + i * 3.1; box(s, x, 4.4, 2.85, 1.7, K.bg, K.bg);
  T(s, a, { x: x + 0.2, y: 4.6, w: 2.5, h: 0.45, fontSize: 15, bold: true }); T(s, b, { x: x + 0.25, y: 5.05, w: 2.4, h: 0.9, fontSize: 14, color: K.muted }); });
T(s, 'Nothing new in the protocol: we only change who receives robot routes.', { x: 0.6, y: 6.35, w: 12, h: 0.45, fontSize: 16, bold: true });

// ---------- 11 comparison + recommendation
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Recommendation: focus on option 3');
const H = (t) => ({ text: t, options: { bold: true, fill: { color: K.bg } } });
s.addTable([
  [H(''), H('1 · Tracking zones'), H('2 · One update per move'), H('3 · Anchor scoping')],
  ['Gain for an ordinary leaf', '10×', 'up to 4×', { text: '~all of it', options: { bold: true, color: K.green } }],
  ['Fits warehouse traffic', 'general', 'general', { text: 'built on it: robots talk only to the controller', options: { bold: true } }],
  ['Testable in FRR now', 'emulation only', 'partly (rest is C)', { text: 'yes: config + Python harness', options: { bold: true, color: K.green } }],
  ['Role', 'if robots also talk to each other', 'add-on: shared RD now, C later', { text: 'main design', options: { bold: true } }],
], { x: 0.6, y: 1.5, w: 12.1, colW: [2.8, 3.1, 3.1, 3.1], fontFace: 'Calibri', fontSize: 15, color: K.ink, border: { type: 'solid', color: K.line, pt: 1 }, margin: 0.1 });
box(s, 0.6, 5.0, 12.1, 1.5, K.purpleSoft, K.purpleSoft);
T(s, [{ text: 'Question for you: ', options: { bold: true, color: K.purple } }, { text: 'do robots only talk to the fleet controller, or also to each other? Controller only → option 3. Lots of robot-to-robot traffic → option 1.' }],
  { x: 0.9, y: 5.15, w: 11.5, h: 1.2, fontSize: 18, valign: 'middle' });

// ---------- 12 lab plan
s = pres.addSlide({ masterName: 'CONTENT' });
title(s, 'Next: test option 3 in the lab');
const plan = [['Anchor', 'One leaf as anchor, fleet controller attached to it'], ['Labels', '"Robot" route target imported only by the anchor; spine route-maps; anchor default route'],
  ['Wi-Fi cleanup', 'Harness clears the old leaf’s entry on each move, as the access point would'], ['Compare', 'Today vs option 3, with and without shared RD: updates per leaf, anchor load, outage per move']];
plan.forEach(([h, d], i) => { const x = 0.6 + i * 3.1; circleNum(s, x, 1.7, i + 1, K.green);
  if (i < 3) arrow(s, x + 0.6, 1.95, x + 3.0, 1.95, K.grey, { w: 1.5 });
  T(s, h, { x, y: 2.5, w: 2.8, h: 0.5, fontSize: 20, bold: true }); T(s, d, { x, y: 3.05, w: 2.8, h: 2.0, fontSize: 15, color: K.muted }); });
box(s, 0.6, 5.3, 12.1, 1.2, K.greenSoft, K.greenSoft);
T(s, 'All of it is configuration plus our Python harness: no changes to FRR’s C code.', { x: 0.9, y: 5.45, w: 11.5, h: 0.9, fontSize: 18, bold: true, valign: 'middle' });

fitWarn.forEach((w) => console.log('FIT?', w));
pres.writeFile({ fileName: out }).then(() => console.log('wrote', out));
