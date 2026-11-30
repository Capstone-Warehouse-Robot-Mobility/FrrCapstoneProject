"""Figures for RESEARCH_DIRECTIONS.docx (Pillow + DejaVu fonts). usage: python3 make_figures.py <out dir>"""
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
FD = '/usr/share/fonts/truetype/dejavu/'
def F(size, bold=False): return ImageFont.truetype(FD + ('DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf'), size)
INK, MUTED, LINE = '#1f2a37', '#66758a', '#d5dbe3'
BLUE, BLUE_L = '#2f6fde', '#e6eefc'
ORANGE, ORANGE_L = '#d9731f', '#fdf0e4'
GREEN, GREEN_L = '#178f69', '#e4f5ee'
RED, RED_L = '#c8423a', '#fbe9e7'
GREY_L = '#f3f5f8'
W = 1600

def canvas(h): im = Image.new('RGB', (W, h), 'white'); return im, ImageDraw.Draw(im)
def text(d, xy, s, size=30, bold=False, fill=INK, anchor='la'): d.text(xy, s, font=F(size, bold), fill=fill, anchor=anchor)
def box(d, x0, y0, x1, y1, fill, outline, r=18, w=3): d.rounded_rectangle((x0, y0, x1, y1), r, fill=fill, outline=outline, width=w)
def arrow(d, x0, y0, x1, y1, fill=INK, w=5, head=18):
    d.line((x0, y0, x1, y1), fill=fill, width=w)
    import math
    a = math.atan2(y1 - y0, x1 - x0)
    pts = [(x1, y1), (x1 - head * math.cos(a - .45), y1 - head * math.sin(a - .45)), (x1 - head * math.cos(a + .45), y1 - head * math.sin(a + .45))]
    d.polygon(pts, fill=fill)

# ---- 1: the multiplier
im, d = canvas(560)
text(d, (W / 2, 40), 'Route changes each leaf must process', 40, True, anchor='mm')
blocks = [('moves that', 'cross leaves', 'Direction 4', GREEN, GREEN_L),
          ('2 routes', 'per robot', 'Direction 2', ORANGE, ORANGE_L),
          ('2 updates', 'per route', 'Direction 2', ORANGE, ORANGE_L),
          ('S copies', '(one per spine)', 'Direction 1', BLUE, BLUE_L)]
bw, gap, x = 300, 70, 70
for i, (a, b, tag, c, cl) in enumerate(blocks):
    box(d, x, 110, x + bw, 300, cl, c)
    text(d, (x + bw / 2, 175), a, 36, True, c, 'mm'); text(d, (x + bw / 2, 225), b, 28, False, INK, 'mm')
    text(d, (x + bw / 2, 330), tag, 26, True, c, 'mm')
    if i < 3: text(d, (x + bw + gap / 2, 205), '×', 54, True, MUTED, 'mm')
    x += bw + gap
text(d, (W / 2, 400), 'Large warehouse (4 spines):   2,500 moves/s  ×  2  ×  2  ×  4   =   40,000 per leaf per second', 30, False, INK, 'mm')
text(d, (W / 2, 450), "4,000 leaves, 1,000 spines:   200 moves/s  ×  2  ×  2  ×  1,000   =   800,000 per leaf per second", 30, False, INK, 'mm')
text(d, (W / 2, 515), 'Direction 3 (batching) then packs these changes into fewer UPDATE messages.', 27, False, MUTED, 'mm')
im.save(OUT / 'fig1_multiplier.png')

# ---- 2: EVPN sessions to every spine vs to 2
im, d = canvas(560)
def fabric(ox, title, evpn, note):
    text(d, (ox + 360, 40), title, 34, True, anchor='mm')
    xs = [ox + 90 + i * 180 for i in range(4)]
    for i, sx in enumerate(xs):
        on = i < evpn
        d.line((sx, 170, ox + 360, 380), fill=BLUE if on else LINE, width=9 if on else 4)
    for i, sx in enumerate(xs):
        box(d, sx - 70, 110, sx + 70, 175, BLUE_L if i < evpn else GREY_L, BLUE if i < evpn else '#aab4c3', 14)
        text(d, (sx, 143), f'spine{i + 1}', 26, True, anchor='mm')
    box(d, ox + 270, 380, ox + 450, 450, GREY_L, INK, 14); text(d, (ox + 360, 415), 'leaf', 28, True, anchor='mm')
    text(d, (ox + 360, 495), note, 28, True, BLUE, 'mm')
fabric(40, 'Today: EVPN to every spine', 4, '4 copies of every route')
fabric(840, 'Direction 1: EVPN to 2 spines', 2, '2 copies, at any spine count')
d.line((800, 90, 800, 520), fill=LINE, width=3)
d.line((300, 535, 360, 535), fill=BLUE, width=9); text(d, (375, 535), 'EVPN session', 26, False, INK, 'lm')
d.line((700, 535, 760, 535), fill=LINE, width=4); text(d, (775, 535), 'underlay only (traffic still uses every spine)', 26, False, INK, 'lm')
im.save(OUT / 'fig2_peering.png')

# ---- 3: shared RD and one route per robot
im, d = canvas(700)
def spine_panel(ox, title, inputs, n_out, note, good):
    text(d, (ox + 370, 40), title, 32, True, anchor='mm')
    for k, (s_, c, cl) in enumerate(inputs):
        y = 95 + k * 85
        box(d, ox + 10, y, ox + 440, y + 60, cl, c, 12, 2); text(d, (ox + 225, y + 30), s_, 24, False, c, 'mm')
        arrow(d, ox + 440, y + 30, ox + 545, 175 + k * 30, MUTED, 3, 14)
    box(d, ox + 545, 140, ox + 735, 240, GREY_L, INK, 14); text(d, (ox + 640, 190), 'spine', 30, True, anchor='mm')
    for k in range(n_out):
        x = ox + 640 + (k - (n_out - 1) / 2) * 90
        arrow(d, x, 240, x, 330, [RED, BLUE][k] if n_out == 2 else BLUE, 5, 16)
    text(d, (ox + 640, 360), 'to every leaf', 24, False, MUTED, 'mm')
    text(d, (ox + 370, 430), note, 28, True, GREEN if good else RED, 'mm')
spine_panel(30, 'Today: one RD per leaf', [('withdraw A:robot (from leaf A)', RED, RED_L), ('advertise B:robot (from leaf B)', BLUE, BLUE_L)],
            2, '2 updates per route', False)
spine_panel(830, 'Shared RD: one key per robot', [('robot at B, seq 4: replaces A', BLUE, BLUE_L), ("A's withdraw: nothing to do", MUTED, GREY_L)],
            1, '1 update per route', True)
d.line((800, 80, 800, 460), fill=LINE, width=3)
d.line((60, 490, W - 60, 490), fill=LINE, width=3)
text(d, (W / 2, 535), 'One route per robot (RFC 9721: the MAC-only route is optional)', 32, True, anchor='mm')
for k, (lab, keep) in enumerate([('MAC-only route', False), ('MAC + IP route', True)]):
    x0 = 330 + k * 520
    box(d, x0, 580, x0 + 420, 660, GREEN_L if keep else RED_L, GREEN if keep else RED, 14)
    text(d, (x0 + 210, 620), ('✓ keep: ' if keep else '✗ drop: ') + lab, 28, True, GREEN if keep else RED, 'mm')
im.save(OUT / 'fig3_nlri.png')

# ---- 4: measured batching
pts = {4: [(0, 18226, 33.7), (1, 1808, 24.4), (2, 812, 21.1), (5, 588, 21.8)],
       6: [(0, 53004, 81.4), (1, 3166, 33.6), (2, 4060, 50.3), (5, 892, 24.2)]}
im, d = canvas(640)
text(d, (W / 2, 40), 'Measured: UPDATE messages for one move of 4,000 robots', 36, True, anchor='mm')
L0, B0, T0, R0 = 170, 520, 100, W - 60; ymax = 60000
for v in range(0, ymax + 1, 10000):
    y = B0 - (B0 - T0) * v / ymax; d.line((L0, y, R0, y), fill='#edf0f4', width=2)
    text(d, (L0 - 15, y), f'{v // 1000}k' if v else '0', 24, False, MUTED, 'rm')
groups = [0, 1, 2, 5]; gw = (R0 - L0) / 4
for gi, wait in enumerate(groups):
    cx = L0 + gw * (gi + .5)
    for k, (sp, col) in enumerate([(4, BLUE), (6, ORANGE)]):
        _, m, c = [p for p in pts[sp] if p[0] == wait][0]
        x0 = cx - 120 + k * 125; y = B0 - (B0 - T0) * m / ymax
        d.rectangle((x0, y, x0 + 110, B0), fill=col)
        text(d, (x0 + 55, y - 18), f'{m:,}', 24, True, INK, 'mm')
        text(d, (x0 + 55, B0 + 60), f'{c:.0f} s', 22, False, col, 'mm')
    text(d, (cx, B0 + 25), f'{wait} s wait', 27, True, INK, 'mm')
d.line((L0, B0, R0, B0), fill=INK, width=3)
d.rectangle((L0, 600, L0 + 30, 625), fill=BLUE); text(d, (L0 + 45, 612), '4 spines', 25, False, INK, 'lm')
d.rectangle((L0 + 220, 600, L0 + 250, 625), fill=ORANGE); text(d, (L0 + 265, 612), '6 spines', 25, False, INK, 'lm')
text(d, (R0, 612), 'under each bar: seconds until every leaf was right', 22, False, MUTED, 'rm')
im.save(OUT / 'fig4_batching.png')

# ---- 5: geography-aware AP-to-leaf mapping
im, d = canvas(620)
text(d, (W / 2, 40), 'Direction 4: neighbouring access points share a leaf', 36, True, anchor='mm')
cols, rows, cell = 12, 6, 62; ox, oy = 50, 110
zc = [(BLUE_L, BLUE), (ORANGE_L, ORANGE), (GREEN_L, GREEN), ('#efe8fb', '#7a4fc9')]
for r in range(rows):
    for c in range(cols):
        z = (c // 6) + 2 * (r // 3)
        x, y = ox + c * cell, oy + r * cell
        d.rectangle((x + 4, y + 4, x + cell - 4, y + cell - 4), fill=zc[z][0], outline=zc[z][1], width=2)
for z, (cx, cy) in enumerate([(3, 1.5), (9, 1.5), (3, 4.5), (9, 4.5)]):
    text(d, (ox + cx * cell, oy + cy * cell), f'leaf {z + 1}', 30, True, zc[z][1], 'mm')
arrow(d, ox + 1.5 * cell, oy + 0.5 * cell, ox + 3.5 * cell, oy + 0.5 * cell, INK, 6)
arrow(d, ox + 5.5 * cell, oy + 4.5 * cell, ox + 6.5 * cell, oy + 4.5 * cell, RED, 6)
tx = ox + cols * cell + 45
text(d, (tx, 150), 'Same leaf: a port change only.', 28, True, INK)
text(d, (tx, 192), 'zebra does not tell BGP → 0 messages', 27, False, INK)
text(d, (tx, 270), 'Crosses a leaf: a normal EVPN move.', 28, True, RED)
text(d, (tx, 312), 'Only moves on a zone edge pay.', 27, False, INK)
text(d, (tx, 400), 'Square zone of k × k access points,', 27, False, MUTED)
text(d, (tx, 440), 'random move to a neighbour:', 27, False, MUTED)
text(d, (tx, 485), 'share that crosses ≈ 1 / k', 30, True, INK)
text(d, (tx, 530), '25 APs per leaf: 20%  ·  100 APs: 10%', 25, False, MUTED)
im.save(OUT / 'fig5_zones.png')

# ---- 6: lab test of directions 1 and 2a (results.json from collect_results.py)
import json
if len(sys.argv) > 2:
    rows = json.load(open(sys.argv[2]))['rows']
    im, d = canvas(660)
    text(d, (W / 2, 40), 'Lab test: 2,000 robots each move once (4 spines, 8 leaves)', 34, True, anchor='mm')
    metrics = [('route changes per leaf', 'changes'), ('UPDATE messages (fabric)', 'updates'), ('seconds to converge', 'conv_s'), ('bgpd CPU seconds', 'cpu_s')]
    cols = [BLUE, ORANGE, GREEN, '#7a4fc9']
    pw = (W - 80) / len(metrics)
    for mi, (title, key) in enumerate(metrics):
        x0 = 40 + mi * pw; base = rows[0][key]; top = max(r[key] for r in rows) * 1.15
        text(d, (x0 + pw / 2, 110), title, 25, True, anchor='mm')
        bw = (pw - 60) / len(rows)
        for k, r in enumerate(rows):
            h = 360 * r[key] / top; bx = x0 + 30 + k * bw
            d.rectangle((bx + 6, 520 - h, bx + bw - 6, 520), fill=cols[k])
            v = r[key]; lab = f'{v / 1000:.1f}k' if v >= 10000 else f'{v:,.0f}'
            text(d, (bx + bw / 2, 520 - h - (34 if k else 14)), lab, 21, True, INK, 'mm')
            if k: text(d, (bx + bw / 2, 520 - h - 12), f'{100 * (v / base - 1):+.0f}%', 19, False, GREEN if v < base else RED, 'mm')
        d.line((x0 + 25, 520, x0 + pw - 25, 520), fill=INK, width=2)
    lx = 120
    for k, r in enumerate(rows):
        d.rectangle((lx, 590, lx + 28, 614), fill=cols[k]); text(d, (lx + 40, 602), r['name'], 25, False, INK, 'lm'); lx += 80 + d.textlength(r['name'], font=F(25))
    im.save(OUT / 'fig6_labtest.png')
print('ok', sorted(p.name for p in OUT.glob('*.png')))
