"""Access-point grid mobility: robots roam between neighbouring Wi-Fi access points, and each access
point is cabled to one leaf.

Only a roam between access points on *different* leaves is a BGP EVPN move. A roam between two access
points on the same leaf only changes the bridge port the robot's MAC is learned on; zebra updates its
local entry without telling bgpd (zebra_evpn_add_update_local_mac: no sticky, ES or VLAN change, so no
client update). So how access points are mapped to leaves sets how many roams the fabric ever sees.

Layouts (CAPSTONE_AP_LAYOUT):
  zoned   each leaf owns one contiguous rectangle of the floor (cabling by area)
  rows    each leaf owns whole rows of the floor (zones aligned with the aisles robots drive along)
  random  access points assigned to leaves at random, balanced (cabling with no regard to the floor)

Movement: each roam is one step to a neighbouring access point. CAPSTONE_AP_AISLE_BIAS is the chance a
step runs along an aisle (the x axis); 0.5 is an unbiased random walk. CAPSTONE_AP_FLUTTER robots sit on a
leaf boundary and roam back and forth across it every wave (a "sticky" Wi-Fi client at a cell edge).
"""
import os
import random


class APGrid:
    def __init__(self, leaves, width, height, layout='zoned', aisle_bias=0.5, seed=1, diagonal=0.0):
        self.leaves = list(leaves)
        self.width, self.height = width, height
        self.layout = layout
        self.aisle_bias = aisle_bias
        self.diagonal = diagonal  # share of steps that cut a corner (to a diagonal access point)
        self.rng = random.Random(seed)
        n = len(self.leaves)
        cells = [(x, y) for y in range(height) for x in range(width)]
        if len(cells) % n:
            raise ValueError('{} access points do not split evenly over {} leaves'.format(len(cells), n))
        if layout == 'zoned':
            cols, rows = _zone_split(width, height, n)
            zw, zh = width // cols, height // rows
            owner = {(x, y): self.leaves[(y // zh) * cols + x // zw] for x, y in cells}
        elif layout == 'rows':
            if height % n and n % height:
                raise ValueError('rows layout needs height divisible by leaves or the reverse')
            if height >= n:
                per = height // n
                owner = {(x, y): self.leaves[y // per] for x, y in cells}
            else:  # several leaves per row: each row split into n/height aisle segments
                seg = n // height
                owner = {(x, y): self.leaves[y * seg + x * seg // width] for x, y in cells}
        elif layout == 'random':
            order = [self.leaves[i % n] for i in range(len(cells))]
            random.Random(seed + 101).shuffle(order)
            owner = dict(zip(cells, order))
        else:
            raise ValueError('unknown layout ' + layout)
        self.owner = owner
        self.index = {c: i for i, c in enumerate(cells)}

    def port(self, cell):
        """Bridge port name for an access point on its leaf (Linux names are at most 15 characters)."""
        return 'ap{}'.format(self.index[cell])

    def ports_of(self, leaf):
        return sorted(self.port(c) for c, l in self.owner.items() if l == leaf)

    def leaf(self, cell):
        return self.owner[cell]

    def place(self, count):
        """Initial access point for each of `count` robots, spread evenly over the floor."""
        cells = sorted(self.owner)
        return {i: cells[(i * 7919) % len(cells)] for i in range(count)}

    def step(self, cell):
        x, y = cell
        if self.diagonal and self.rng.random() < self.diagonal:
            moves = [(x + a, y + b) for a in (-1, 1) for b in (-1, 1)]
        elif self.rng.random() < self.aisle_bias:
            moves = [(x - 1, y), (x + 1, y)]
        else:
            moves = [(x, y - 1), (x, y + 1)]
        moves = [(a, b) for a, b in moves if 0 <= a < self.width and 0 <= b < self.height]
        return self.rng.choice(moves)

    def boundary_pairs(self):
        """Adjacent access point pairs on different leaves: where a robot at a cell edge can flutter."""
        pairs = []
        for (x, y), leaf in sorted(self.owner.items()):
            for other in ((x + 1, y), (x, y + 1)):
                if other in self.owner and self.owner[other] != leaf:
                    pairs.append(((x, y), other))
        return pairs

    def leaf_neighbours(self, diagonal=False):
        """Leaf -> leaves whose zones touch it: share an edge, or with diagonal=True also a corner."""
        near = {leaf: set() for leaf in self.leaves}
        steps = ((1, 0), (0, 1)) + (((1, 1), (1, -1)) if diagonal else ())
        for (x, y), leaf in self.owner.items():
            for dx, dy in steps:
                other = self.owner.get((x + dx, y + dy))
                if other is not None and other != leaf:
                    near[leaf].add(other)
                    near[other].add(leaf)
        return near

    def crossing_fraction(self, steps=200000, seed=7):
        """Fraction of roams that change leaf, by simulation of the same random walk."""
        saved, self.rng = self.rng, random.Random(seed)
        cells = sorted(self.owner)
        cell, cross = cells[len(cells) // 2], 0
        for _ in range(steps):
            nxt = self.step(cell)
            cross += self.owner[nxt] != self.owner[cell]
            cell = nxt
        self.rng = saved
        return cross / steps


def _zone_split(width, height, n):
    """cols x rows = n zones, each zone as close to square as the grid allows."""
    best = None
    for cols in range(1, n + 1):
        if n % cols:
            continue
        rows = n // cols
        if width % cols or height % rows:
            continue
        zw, zh = width // cols, height // rows
        score = max(zw, zh) / min(zw, zh)
        if best is None or score < best[0]:
            best = (score, cols, rows)
    if best is None:
        raise ValueError('cannot split a {}x{} grid into {} rectangular zones'.format(width, height, n))
    return best[1], best[2]


def from_env(leaves, seed=1):
    """CAPSTONE_AP_GRID=WxH turns access-point mobility on; None otherwise."""
    spec = os.environ.get('CAPSTONE_AP_GRID')
    if not spec:
        return None
    width, height = (int(v) for v in spec.lower().split('x'))
    return APGrid(leaves, width, height, layout=os.environ.get('CAPSTONE_AP_LAYOUT', 'zoned'),
                  aisle_bias=float(os.environ.get('CAPSTONE_AP_AISLE_BIAS', '0.5')), seed=seed,
                  diagonal=float(os.environ.get('CAPSTONE_AP_DIAGONAL') or 0))
