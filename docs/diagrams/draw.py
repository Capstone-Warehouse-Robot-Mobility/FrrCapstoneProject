"""Four fabric diagrams (4 spines, 16 leaves each): our fabric, 5-stage Clos, EVPN Multi-Site, MRC multi-plane.
Grey = the same as our fabric, orange = new or different. Run: python3 draw.py (writes .svg and .png next to it)."""
import shutil
import subprocess
from pathlib import Path

OUT = Path(__file__).resolve().parent
W = 1400
GREY_FILL, GREY_LINE, GREY_TEXT, LINK = '#eef1f5', '#5b6573', '#2b313a', '#b3bcc8'
HI_FILL, HI_LINE, HI_TEXT = '#fff0e6', '#e8590c', '#b3410a'
FONT = "DejaVu Sans, Arial, sans-serif"


class Svg:
    def __init__(self, h):
        self.h, self.back, self.front = h, [], []

    def line(self, x1, y1, x2, y2, hi=False, width=None, dash=None):
        self.back.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{HI_LINE if hi else LINK}" '
                         f'stroke-width="{width or (2.2 if hi else 1.3)}"' + (f' stroke-dasharray="{dash}"' if dash else '') + '/>')

    def box(self, x, y, w, h, label, hi=False, size=13):
        self.front.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{HI_FILL if hi else GREY_FILL}" '
                          f'stroke="{HI_LINE if hi else GREY_LINE}" stroke-width="{2 if hi else 1.2}"/>')
        self.text(x + w / 2, y + h / 2 + size * 0.36, label, size=size, anchor='middle', color=HI_TEXT if hi else GREY_TEXT,
                  weight='bold' if hi else 'normal')
        return (x + w / 2, y, y + h)  # centre x, top, bottom

    def area(self, x, y, w, h, label, hi=True, fill='none', bottom=False):
        self.back.insert(0, f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{fill}" '
                            f'stroke="{HI_LINE if hi else GREY_LINE}" stroke-width="2" stroke-dasharray="8 6"/>')
        self.text(x + 14, y + h - 14 if bottom else y + 24, label, size=15, color=HI_TEXT if hi else GREY_TEXT, weight='bold')

    def text(self, x, y, s, size=14, anchor='start', color=GREY_TEXT, weight='normal'):
        s = s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        self.front.append(f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" text-anchor="{anchor}" '
                          f'fill="{color}" font-weight="{weight}">{s}</text>')

    def header(self, title, sub):
        self.text(40, 50, title, size=28, weight='bold')
        self.text(40, 80, sub, size=16, color=GREY_LINE)
        # legend, top right
        x = W - 400
        self.front.append(f'<rect x="{x}" y="32" width="26" height="18" rx="4" fill="{GREY_FILL}" stroke="{GREY_LINE}"/>')
        self.text(x + 34, 46, 'same as our fabric', size=14)
        self.front.append(f'<rect x="{x + 200}" y="32" width="26" height="18" rx="4" fill="{HI_FILL}" stroke="{HI_LINE}" stroke-width="2"/>')
        self.text(x + 234, 46, 'new / different', size=14, color=HI_TEXT, weight='bold')

    def notes(self, y, lines):
        self.front.append(f'<rect x="40" y="{y}" width="{W - 80}" height="{30 * len(lines) + 24}" rx="10" fill="#f7f8fa" stroke="#d5dae1"/>')
        for i, (s, hi) in enumerate(lines):
            self.text(62, y + 36 + 30 * i, ('▸ ' if hi else '• ') + s, size=16, color=HI_TEXT if hi else GREY_TEXT,
                      weight='bold' if hi else 'normal')

    def save(self, name):
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{self.h}" viewBox="0 0 {W} {self.h}">'
               f'<rect width="100%" height="100%" fill="#ffffff"/>' + ''.join(self.back) + ''.join(self.front) + '</svg>')
        (OUT / f'{name}.svg').write_text(svg)
        if not shutil.which('rsvg-convert'):
            print(f'{name}.svg written; rsvg-convert not installed, so no PNG')
            return
        subprocess.run(['rsvg-convert', '-w', str(W * 2), '-o', str(OUT / f'{name}.png'), str(OUT / f'{name}.svg')], check=True)


def row(n, x0, x1, w):
    """x positions of n boxes of width w spread evenly between x0 and x1."""
    gap = (x1 - x0 - n * w) / max(1, n - 1)
    return [x0 + i * (w + gap) for i in range(n)]


def ours():
    s = Svg(820)
    s.header('1 · Our fabric now (flat 3-stage)', '4 spines, 16 leaves · eBGP everywhere · one EVPN domain')
    spines = [s.box(x, 150, 150, 50, f'spine{i + 1}', size=15) for i, x in enumerate(row(4, 260, 1140, 150))]
    leaves = [s.box(x, 470, 66, 44, f'leaf{i + 1}', size=12) for i, x in enumerate(row(16, 60, 1340, 66))]
    for sx, _, sb in spines:
        for lx, lt, _ in leaves:
            s.line(sx, sb, lx, lt)
    s.text(W / 2, 560, 'access points / robots attach to every leaf', size=14, anchor='middle', color=GREY_LINE)
    s.notes(600, [('Every leaf connects to every spine: 64 links. Adding leaves means adding spines (4 leaves per spine).', False),
                  ('One EVPN domain: every leaf learns all robots and has a VXLAN tunnel to every other leaf.', False),
                  ('Each robot move reaches every leaf 4 times, once per spine: 16 route changes per leaf per move.', False),
                  ('Load per leaf grows with robots × spines, so with the square of the warehouse size.', False)])
    s.save('1-our-fabric')


def five_stage():
    s = Svg(900)
    s.header('2 · HPE/Juniper 5-stage Clos', '2 pods × (2 spines + 8 leaves) + 2 super spines · still one EVPN domain')
    supers = [s.box(x, 120, 170, 50, f'super-spine{i + 1}', hi=True, size=15) for i, x in enumerate(row(2, 480, 920, 170))]
    pods = []
    for p, (x0, x1) in enumerate(((50, 680), (720, 1350))):
        s.area(x0, 225, x1 - x0, 380, f'Pod {"AB"[p]}', hi=True, bottom=True)
        sp = [s.box(x, 290, 140, 48, f'spine{2 * p + i + 1}', size=15) for i, x in enumerate(row(2, x0 + 120, x1 - 120, 140))]
        lv = [s.box(x, 520, 62, 44, f'leaf{8 * p + i + 1}', size=12) for i, x in enumerate(row(8, x0 + 20, x1 - 20, 62))]
        for sx, _, sb in sp:
            for lx, lt, _ in lv:
                s.line(sx, sb, lx, lt)
        pods.append(sp)
    for ux, _, ub in supers:
        for sp in pods:
            for sx, st, _ in sp:
                s.line(ux, ub, sx, st, hi=True)
    s.notes(640, [('New super-spine tier joins the pods. Each super spine connects to every spine in each pod.', True),
                  ('A leaf connects only to its own pod\'s 2 spines, so it hears each move 2 times instead of 4 (8 route changes, not 16).', True),
                  ('Growing the warehouse adds pods, not spines per pod: load per leaf grows in a straight line, not with the square.', True),
                  ('Unchanged: one EVPN domain, every leaf still learns all robots (MAC table, routes stored).', False),
                  ('Moves between pods cross 2 more BGP hops (leaf → spine → super spine → spine → leaf).', False)])
    s.save('2-five-stage-clos')


def multisite():
    s = Svg(960)
    s.header('3 · Cisco EVPN Multi-Site', '2 sites × (2 spines + 8 leaves) + 2 border gateways per site')
    bgws = []
    for p, (x0, x1) in enumerate(((40, 680), (720, 1360))):
        s.area(x0, 110, x1 - x0, 470, f'Site {"AB"[p]} · its own EVPN domain', hi=True)
        sp = [s.box(x, 190, 140, 48, f'spine{2 * p + i + 1}', size=15) for i, x in enumerate(row(2, x0 + 120, x1 - 120, 140))]
        names = [f'leaf{8 * p + i + 1}' for i in range(8)]
        xs = row(10, x0 + 18, x1 - 18, 54)
        if p == 0:  # gateways on the inner side, facing the other site
            nodes = [(x, n, False) for x, n in zip(xs[:8], names)] + [(xs[8], 'BGW1', True), (xs[9], 'BGW2', True)]
        else:
            nodes = [(xs[0], 'BGW3', True), (xs[1], 'BGW4', True)] + [(x, n, False) for x, n in zip(xs[2:], names)]
        boxes = [(s.box(x, 470, 54, 44, n, hi=h, size=11), h) for x, n, h in nodes]
        for sx, _, sb in sp:
            for (lx, lt, _), h in boxes:
                s.line(sx, sb, lx, lt)
        bgws += [b for b, h in boxes if h]
    isn = s.box(560, 640, 280, 54, 'inter-site network (any IP)', hi=True, size=14)
    for bx, _, bb in bgws:
        s.line(bx, bb, isn[0], isn[1], hi=True)
    s.text(W / 2, 724, 'eBGP EVPN between the BGWs of different sites', size=14, anchor='middle', color=HI_TEXT, weight='bold')
    s.notes(750, [('The fabric is split into sites, each with its own EVPN domain, spines and leaves.', True),
                  ('New border gateways (BGWs): they re-advertise the other site\'s robots with themselves as next hop.', True),
                  ('A leaf tunnels only to leaves in its own site plus its BGWs; failures and flooding stay inside a site.', True),
                  ('A leaf hears each move from its own site\'s 2 spines. Moves between sites go through the BGWs.', True),
                  ('Unchanged by default: leaves still learn the other site\'s robots (only hidden with RFC 9014 default MAC route or filters).', False)])
    s.save('3-evpn-multi-site')


def mrc():
    s = Svg(1130)
    s.header('4 · OpenAI MRC (multi-plane)', 'Drawn as 2 planes × (2 spines + 8 leaves) · real clusters use 4 or 8 planes · OpenAI calls leaf T0 and spine T1')
    xs = row(8, 70, 1330, 120)
    t0s = []
    for p, (top, sy, ly) in enumerate(((100, 140, 280), (520, 740, 560))):
        s.area(40, top, W - 80, 300, f'Plane {"AB"[p]} · 2 tiers (leaf, spine) · static SRv6 paths, dynamic routing disabled', hi=True, bottom=p == 1)
        t1 = [s.box(x, sy, 150, 46, f'spine{2 * p + i + 1} (T1)', size=14) for i, x in enumerate(row(2, 330, 920, 150))]
        t0 = [s.box(x, ly, 120, 44, f'leaf{8 * p + i + 1} (T0)', size=12) for i, x in enumerate(xs)]
        for sx, st, sb in t1:
            for lx, lt, lb in t0:
                s.line(sx, sb, lx, lt) if p == 0 else s.line(sx, st, lx, lb)
        t0s.append(t0)
    nics = [s.box(x + 5, 445, 110, 40, f'NIC {i + 1}', hi=True, size=13) for i, x in enumerate(xs)]
    for i, (hx, ht, hbm) in enumerate(nics):
        a, b = t0s[0][i], t0s[1][i]
        s.line(hx, ht, a[0], a[2], hi=True, width=3)
        s.line(hx, hbm, b[0], b[1], hi=True, width=3)
    s.notes(850, [('Each 800G NIC is split into ports (8 x 100G or 4 x 200G); each port goes to a leaf in a different plane.', True),
                  ('Inside a plane, every leaf links up to every spine (paper\'s 131K-GPU design: each leaf to 256 spines, each spine to 512 leaves).', False),
                  ('No BGP, no EVPN, no MAC learning: switch tables are static; the sender puts the whole path in the packet (SRv6).', True),
                  ('MRC on the NIC spreads packets over hundreds of paths on all planes and drops a failed path or plane in microseconds.', True),
                  ('Planes drawn separate; the paper only says T0 (leaf) switches of corresponding planes "are merged at T1 layer" (unclear).', False),
                  ('Sources: OpenAI blog "Supercomputer networking to accelerate large scale AI training" (May 2026); paper arXiv 2605.04333.', False)])
    s.save('4-mrc-multi-plane')


def multiplane_evpn():
    s = Svg(1110)
    s.header('5 · Proposed: multi-plane EVPN', 'MRC\'s plane idea, EVPN kept inside each plane · 2 planes × (2 spines + 8 leaves)')
    xs = row(8, 70, 1330, 120)
    legs = []
    for p, (top, sy, ly) in enumerate(((100, 140, 280), (520, 740, 560))):
        s.area(40, top, W - 80, 300, f'Plane {"AB"[p]} · its own EVPN fabric (VNI 100{p + 1}, own route targets) · carries only group-{"AB"[p]} robots',
               hi=True, bottom=p == 1)
        sp = [s.box(x, sy, 150, 46, f'spine{2 * p + i + 1}', size=15) for i, x in enumerate(row(2, 330, 920, 150))]
        lv = [s.box(x, ly, 120, 44, f'leaf{8 * p + i + 1}', size=14) for i, x in enumerate(xs)]
        for sx, st, sb in sp:
            for lx, lt, lb in lv:
                s.line(sx, sb, lx, lt) if p == 0 else s.line(sx, st, lx, lb)
        legs.append(lv)
    mids = [s.box(x + 5, 445, 110, 40, f'AP {i + 1}' if i < 7 else 'controller', hi=True, size=13) for i, x in enumerate(xs)]
    for i, (hx, ht, hbm) in enumerate(mids):
        a, b = legs[0][i], legs[1][i]
        s.line(hx, ht, a[0], a[2], hi=True, width=3)
        s.line(hx, hbm, b[0], b[1], hi=True, width=3)
    s.text(xs[0] + 70, 428, 'VLAN A → plane A', size=12, color=HI_TEXT, weight='bold')
    s.text(xs[0] + 70, 508, 'VLAN B → plane B', size=12, color=HI_TEXT, weight='bold')
    s.notes(850, [('Each access point has an uplink into every plane; each robot is assigned to one plane by its VLAN / SSID (like an MRC NIC port per plane).', True),
                  ('Each plane is a normal EVPN fabric with its own spines and route targets: a leaf learns, and hears moves of, only its plane\'s robots.', True),
                  ('Spines per plane stay fixed (high-radix spines, ports split as MRC does); more robots means more planes, not more spines.', True),
                  ('The fleet controller has a leg in every plane, so it reaches every robot without crossing planes.', True),
                  ('Unchanged inside a plane: EVPN, VXLAN, sequence-number mobility. A robot moving between APs stays in its plane.', False),
                  ('New cost: if a plane fails, its robots are cut off until they re-associate onto another plane\'s VLAN.', False)])
    s.save('5-multi-plane-evpn')


def ten_planes():
    """The p10 design as built by benchmark_topology.leaves_for(planes=10, spines=10, leaves=20)."""
    s = Svg(900)
    s.header('6 · Tested: 10-plane EVPN (p10)',
             '10 planes × (1 spine + 2 robot leaves + 1 controller leaf) = 40 routers · planes 1-3 and 10 drawn')
    ctl = s.box(560, 540, 280, 46, 'fleet controller  20.0.0.51', hi=True, size=15)
    targets = [600, 650, 700, 750, 800]  # where each plane's leg meets the controller, left to right
    shown = ((0, 40), (1, 340), (2, 640), (9, 1080))
    for k, (p, x0) in enumerate(shown):
        s.area(x0, 120, 280, 330, f'Plane {p + 1} · RT 1000:{p + 1}', hi=True)
        sx, _, sb = s.box(x0 + 80, 160, 120, 44, f'spine{p + 1}', size=15)
        robot_leaves = [s.box(x0 + 15 + 85 * i, 280, 70, 40, f'leaf{2 * p + i + 1}', size=13) for i in range(2)]
        cx, ct, cb = s.box(x0 + 185, 280, 80, 40, f'leaf{21 + p}', hi=True, size=13)
        for lx, lt, _ in robot_leaves + [(cx, ct, cb)]:
            s.line(sx, sb, lx, lt)
        rx, rt, _ = s.box(x0 + 15, 375, 155, 40, f'200 robots · group {p + 1}', hi=True, size=12)
        for lx, _, lb in robot_leaves:
            s.line(lx, lb, lx, rt, hi=True)
        s.text(x0 + 92, 352, 'moves', size=11, anchor='middle', color=HI_TEXT)
        # The controller leg drops straight out of the plane, then turns toward the controller.
        leg = targets[k if k < 3 else 4]
        s.line(cx, cb, cx, 480, hi=True, width=2.5)
        s.line(cx, 480, leg, ctl[1], hi=True, width=2.5)
        s.text(cx + 8, 345, f'eth{p}', size=12, color=HI_TEXT, weight='bold')
    s.text(1000, 270, 'planes 4-9', size=16, anchor='middle', weight='bold')
    s.text(1000, 294, 'same layout:', size=13, anchor='middle', color=GREY_LINE)
    s.text(1000, 314, 'spine4-9, leaf7-18,', size=13, anchor='middle', color=GREY_LINE)
    s.text(1000, 334, 'leaf24-29', size=13, anchor='middle', color=GREY_LINE)
    s.text(1000, 362, 'eth3 … eth8', size=12, anchor='middle', color=HI_TEXT, weight='bold')
    s.line(1000, 374, 1000, 480, hi=True, width=2.5, dash='6 5')
    s.line(1000, 480, targets[3], ctl[1], hi=True, width=2.5, dash='6 5')
    s.text(W / 2, 612, 'one leg per plane, same address on every leg; a /32 route per robot points at its plane\'s leg',
           size=13, anchor='middle', color=HI_TEXT)
    s.notes(640, [('10 independent EVPN fabrics. Each spine peers only with its own plane\'s 3 leaves; no link or BGP session joins two planes.', True),
                  ('Each robot belongs to one plane for good and only moves between that plane\'s 2 leaves: a leaf tracks 200 robots, not 2,000.', True),
                  ('Each plane has its own route targets (1000:p, 500:p), so a route that leaked into another plane would not be imported.', True),
                  ('Tested: 2,000 robots, 1,500 moves/s for 60 s: busiest leaf bgpd 1.6% busy, 0 stuck, about the same as one plane alone (1.5%).', False),
                  ('Same work with 1 plane and 1 spine: 19% busy. Original fabric (1 plane, 4 spines, 8 leaves): 67% busy.', False),
                  ('Cost: 10 spines and 10 controller leaves; with one spine per plane, a failed spine cuts off that plane\'s 200 robots.', False)])
    s.save('6-ten-planes-tested')


GROUP_A, GROUP_B = '#1c6dd0', '#0b8a5f'


def anchor_groups():
    """Anchor groups with an anchor pair per group, as built by benchmark_topology (CAPSTONE_ANCHOR_GROUPS=2,
    CAPSTONE_ANCHOR_PAIR=1), with the review's fixes in the notes."""
    s = Svg(1110)
    s.header('7 · Proposed: anchor groups with anchor pairs',
             'One shared fabric · 2 spines + 8 robot leaves + 2 anchor pairs · robots split into groups by VNI and route target')
    halo = ' stroke="#ffffff" stroke-width="4" paint-order="stroke"'

    def label(x, y, t, color, size=13, weight='bold', anchor='start'):
        s.front.append(f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" text-anchor="{anchor}" fill="{color}" '
                       f'font-weight="{weight}"{halo}>{t}</text>')

    def dot(x, y, color, r=6, hollow=False):
        s.front.append(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{"#ffffff" if hollow else color}" stroke="{color}" '
                       f'stroke-width="2"' + (' stroke-dasharray="2 2"' if hollow else '') + '/>')

    # group legend under the colour legend
    x = W - 400
    dot(x + 13, 100, GROUP_A)
    s.text(x + 26, 105, 'group A robots', size=13, color=GROUP_A, weight='bold')
    dot(x + 213, 100, GROUP_B)
    s.text(x + 226, 105, 'group B robots', size=13, color=GROUP_B, weight='bold')

    spines = [s.box(x, 120, 150, 46, f'spine{i + 1}', size=15) for i, x in enumerate(row(2, 480, 920, 150))]
    leaves = [s.box(x, 330, 90, 44, f'leaf{i + 1}', size=13) for i, x in enumerate(row(8, 50, 860, 90))]
    anchors = []
    for g, (x0, color) in enumerate(((905, GROUP_A), (1135, GROUP_B))):
        ab = 'AB'[g]
        s.area(x0, 296, 215, 204, f'Group {ab} anchor pair', hi=True, bottom=True)
        pair = [s.box(x0 + 10 + 100 * i, 330, 95, 44, f'{ab}{i + 1}', hi=True, size=15) for i in range(2)]
        ctl = s.box(x0 + 25, 420, 165, 38, f'controller {ab}', hi=True, size=14)
        s.line(pair[0][0], ctl[1], pair[0][0], pair[0][2], hi=True, width=2.5)
        s.line(pair[1][0], ctl[1], pair[1][0], pair[1][2], hi=True, width=2, dash='6 4')
        s.text(pair[0][0] + 6, 402, 'active', size=11, color=HI_TEXT)
        s.text(pair[1][0] + 6, 402, 'standby', size=11, color=HI_TEXT)
        anchors += pair
    for sx, _, sb in spines:
        for lx, lt, _ in leaves + anchors:
            s.line(sx, sb, lx, lt)

    # one move: robot R (group A) roams from leaf3's zone into leaf4's
    l3, l4 = leaves[2], leaves[3]
    for sx, _, sb in spines:
        s.back.append(f'<line x1="{l4[0]}" y1="{l4[1]}" x2="{sx}" y2="{sb}" stroke="{GROUP_A}" stroke-width="3.5"/>')
        s.back.append(f'<line x1="{l3[0]}" y1="{l3[1]}" x2="{sx}" y2="{sb}" stroke="{GROUP_A}" stroke-width="2" stroke-dasharray="7 5"/>')
        for ax, at, _ in anchors[:2]:
            s.back.append(f'<line x1="{sx}" y1="{sb}" x2="{ax}" y2="{at}" stroke="{GROUP_A}" stroke-width="3.5"/>')
    label(436, 262, "R's routes, group A's RT", GROUP_A)
    label(196, 236, 'leaf3 sees seq + 1 from its', GROUP_A, size=12, weight='normal')
    label(196, 252, 'floor neighbour: drops R at once', GROUP_A, size=12, weight='normal')
    # floor neighbours: leaf3 and leaf4 own touching access-point zones, so they swap robot routes (via the spines)
    mx = (l3[0] + l4[0]) / 2
    s.front.append(f'<path d="M {l3[0] + 20} {l3[1]} Q {mx} {l3[1] - 34} {l4[0] - 20} {l4[1]}" fill="none" '
                   f'stroke="{HI_LINE}" stroke-width="2.5" stroke-dasharray="5 4"/>')
    label(mx, l3[1] - 24, 'floor neighbours', HI_TEXT, size=12, anchor='middle')
    label(1000, 222, 'only to A1, A2', GROUP_A)

    # spine filter callout
    for i, t in enumerate(("Spine filter on the group's L2VNI route target:",
                           'RT 1000 (group A) → A1, A2',
                           'RT 1001 (group B) → B1, B2',
                           "robot leaves: floor neighbours' robots only")):
        s.text(1000, 132 + 18 * i, t, size=13, color=HI_TEXT if i == 0 else GREY_TEXT, weight='bold' if i == 0 else 'normal')

    # access-point zones with robots of both groups
    pattern = 'ABAABB', 'BAABAB', 'AABBAB', 'AABAAB', 'ABBABA', 'BAABBA', 'AABABB', 'BBAAAB'
    for k, (lx, _, lb) in enumerate(leaves):
        s.front.append(f'<rect x="{lx - 45}" y="420" width="90" height="62" rx="8" fill="#f7f8fa" stroke="{LINK}" stroke-width="1.3"/>')
        s.line(lx, lb, lx, 420)
        for j, gch in enumerate(pattern[k]):
            cx, cy = lx - 28 + 28 * (j % 3), 440 + 22 * (j // 3)
            if k == 2 and j == 2:
                dot(cx, cy, GROUP_A, hollow=True)  # R's old spot
            else:
                dot(cx, cy, GROUP_A if gch == 'A' else GROUP_B)
    rx = l4[0] - 28
    s.front.append(f'<line x1="{l3[0] + 36}" y1="440" x2="{rx - 10}" y2="440" stroke="{GROUP_A}" stroke-width="2.5"/>')
    s.front.append(f'<polygon points="{rx - 9},435 {rx - 1},440 {rx - 9},445" fill="{GROUP_A}"/>')
    dot(rx, 440, GROUP_A, r=7)  # R, group A
    s.text(rx, 444, 'R', size=9, anchor='middle', color='#ffffff', weight='bold')
    s.text(455, 510, "access-point zones · a robot joins its group's VLAN by SSID or 802.1X (A → VNI 1000, B → VNI 1001)",
           size=13, anchor='middle', color=GREY_LINE)

    floor_plan(s, label, dot)

    s.notes(800, [("Robots are split into groups; each group is its own L2VNI and route target on every robot leaf.", True),
                  ("Spines match the group's L2VNI route target: robot MAC/IP routes reach only its two anchors.", True),
                  ("Each group: an anchor pair and its own controller, active/standby. A2 already holds every group-A route: warm failover.", True),
                  ("Robot sends a gratuitous ARP on every roam, so the new leaf learns its MAC+IP and advertises its /32.", True),
                  ("Floor-neighbour route targets: each leaf also tags robot routes 9000:leaf; a leaf gets its touching zones' routes.", True),
                  ("So EVPN MAC mobility works: new leaf sends seq + 1, old leaf drops R at once. 3 s ageing catches far reconnects.", True),
                  ("Robot floods stay on the leaf: the anycast gateway answers ARP and controller traffic is routed (symmetric IRB).", False),
                  ("Unchanged: EVPN, VXLAN, anycast gateway. A roam inside one leaf's zone sends no BGP update. DAD tuned for VNI 1000/1001.", False),
                  ("Assumes robots talk only to their group's controller: robot-to-robot traffic is out of scope.", False)])
    s.save('7-anchor-groups')


ZONE_TINTS = ('#dbe7f7', '#f3e3d3', '#dcefe4', '#ece0f2', '#f6efcc', '#d9eef0', '#f2dbe0', '#e4e7ea')


def floor_plan(s, label, dot):
    """Diagram 7's floor panel: the access-point grid seen from above (16 x 8, as in the lab), zoned into one block
    per leaf, with leaf3's floor neighbours and R's crossing; and zoned vs scattered cabling side by side."""
    import random
    s.front.append(f'<rect x="40" y="536" width="{W - 80}" height="250" rx="10" fill="none" stroke="#d5dae1"/>')
    s.text(60, 562, 'Floor plan from above · zoned cabling: each leaf owns one block of access points', size=15,
           color=GREY_TEXT, weight='bold')
    c, x0, y0 = 14, 70, 584  # 16 x 8 access points, 4 x 4 per zone, zones 4 across and 2 down
    near = {2, 4, 6, 7, 8}  # edge and corner neighbours: robots can cut a corner
    for zy in range(2):
        for zx in range(4):
            leaf = zy * 4 + zx + 1
            fill = HI_FILL if leaf == 3 else '#fff7f0' if leaf in near else '#f7f8fa'
            stroke = HI_LINE if leaf == 3 or leaf in near else LINK
            zx0, zy0 = x0 + zx * 168, y0 + zy * 86
            s.front.append(f'<rect x="{zx0}" y="{zy0}" width="160" height="78" rx="6" fill="{fill}" stroke="{stroke}" '
                           f'stroke-width="{2 if stroke == HI_LINE else 1.2}"' + (' stroke-dasharray="5 4"' if leaf in near else '') + '/>')
            for ay in range(4):
                for ax in range(4):
                    s.front.append(f'<rect x="{zx0 + 8 + ax * 16}" y="{zy0 + 8 + ay * 15}" width="9" height="9" rx="2" fill="{LINK}"/>')
            s.text(zx0 + 115, zy0 + 36, f'leaf{leaf}', size=13, anchor='middle',
                   color=HI_TEXT if stroke == HI_LINE else GREY_TEXT, weight='bold' if leaf == 3 else 'normal')
            if leaf == 3:
                s.text(zx0 + 115, zy0 + 54, 'R was here', size=11, anchor='middle', color=GROUP_A)
            elif leaf in near:
                s.text(zx0 + 115, zy0 + 54, 'neighbour', size=11, anchor='middle', color=HI_TEXT)
    # R crosses from leaf3's zone into leaf4's
    l3x = x0 + 2 * 168 + 8 + 3 * 16 + 4
    l4x = x0 + 3 * 168 + 8 + 4
    ry = y0 + 8 + 2 * 15 + 4
    s.front.append(f'<line x1="{l3x}" y1="{ry}" x2="{l4x - 8}" y2="{ry}" stroke="{GROUP_A}" stroke-width="2.5"/>')
    s.front.append(f'<polygon points="{l4x - 9},{ry - 5} {l4x - 1},{ry} {l4x - 9},{ry + 5}" fill="{GROUP_A}"/>')
    dot(l4x + 2, ry, GROUP_A, r=7)
    s.text(l4x + 2, ry + 4, 'R', size=9, anchor='middle', color='#ffffff', weight='bold')
    s.text(70, 774, 'A robot that changes leaf steps into a zone touching an edge or corner, so leaf3 needs only these five leaves\' robot routes.',
           size=13, color=GREY_LINE)
    # zoned vs scattered, coloured by leaf
    def mini(xm, ym, owner, title, stat, good):
        s.text(xm, ym - 10, title, size=13, color=GREY_TEXT, weight='bold')
        for (x, y), leaf in owner.items():
            s.front.append(f'<rect x="{xm + x * 9}" y="{ym + y * 9}" width="9" height="9" fill="{ZONE_TINTS[leaf]}"/>')
        s.front.append(f'<rect x="{xm}" y="{ym}" width="144" height="72" fill="none" stroke="{GREY_LINE}"/>')
        s.text(xm + 72, ym + 94, stat, size=13, anchor='middle', color=HI_TEXT if good else GREY_TEXT, weight='bold')
    zoned = {(x, y): (y // 4) * 4 + x // 4 for y in range(8) for x in range(16)}
    order = [i % 8 for i in range(128)]
    random.Random(102).shuffle(order)
    scattered = {(x, y): order[y * 16 + x] for y in range(8) for x in range(16)}
    mini(1000, 600, zoned, 'Zoned', '16% of roams change leaf', True)
    mini(1190, 600, scattered, 'Scattered', '88% change leaf', False)
    s.text(1000, 724, 'One colour = one leaf. A roam inside a', size=13, color=GREY_LINE)
    s.text(1000, 742, "leaf's zone sends no BGP update.", size=13, color=GREY_LINE)


if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['anchor-groups']:
        anchor_groups()
        raise SystemExit
    ours(); five_stage(); multisite(); mrc(); multiplane_evpn(); ten_planes(); anchor_groups()
    print('\n'.join(sorted(p.name for p in OUT.glob('*.png'))))
