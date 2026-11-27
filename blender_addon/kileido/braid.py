"""Woven copper braid along a wire's path: a cable's shield or a braid sleeve round a
radius, or the same braid pressed flat into a strap (flat braid, a ground strap, is made so).

Two sets of carriers spiral round the path in opposite directions, each carrier a band of
parallel fine strands. They are woven two over, two under: a carrier rides out over two
carriers of the other set, dips in under the next two, and so on, each carrier one step on
from its neighbour. A carrier keeps its height across each crossing and changes it in the
gaps between the other set's carriers, so a crossing's two carriers are always a strand
apart and a little more. Every strand is its own closed tube with flat ends, its faces
turned outward and a hair clear of every other strand (the cut plane draws a closed
solid's back faces as its section: cut.inside_as_section).

The braid is woven straight along z first, then laid along the path. A flat strap's round
section is pressed into a stadium on the way (two flat faces, round edges, the walls
touching inside); as many braids, one in the other, as fill its thickness.
"""

import math

import numpy as np

# Typical, unverified: small braids have 16 or 24 carriers of 5 to 8 strands each, strands
# about 0.1 mm across, laid at 30 to 45 degrees to the cable
STRAND_M = 0.1e-3  # a strand's diameter
ANGLE_DEG = 30.0  # the braid angle: a strand's lay against the path
SETS = (4, 8, 12, 16, 24, 32, 48)  # carriers each way, the fewest that fit (a multiple of 4 closes the 2/2 weave)
MAX_STRANDS = 8  # strands in a carrier before the braid takes more carriers
FILL = 0.76  # of the surface each set covers (both together: 1 - 0.24^2, about 94 %)
MAX_FILL = 0.84  # at most: the rest is the gap a carrier dips through
PITCH = 1.12  # strands in a carrier this many diameters apart, centre to centre: no shared faces, room in a bend
LIFT = 0.6  # a carrier's rise over (and dip under) the braid's middle, in strand diameters
GAP_M = 10e-6  # the braid clear of what it lies on; a strap's two walls, and its layers, this far apart
SIDES = 6  # a strand's sides (shaded smooth)
DIP_STEPS = 3  # rings inside a carrier's dip from over to under
FOLD_STEP = math.radians(15.0)  # round a flat strap's edge, a strand's rings no further apart than this
PATH_STEP_M = 25e-6  # the path is followed this finely


def braid(points, tangents, radius, flat=0.0, strand=STRAND_M, angle=ANGLE_DEG):
    """A woven braid along the path (`points` (n, 3) and their tangents, metres, in a plane
    as wires.py's are), as wires._tube returns a tube: (vertices (n, 3), faces, smooth per
    face), each strand its own closed solid.

    `flat` 0: round, a sleeve or a cable's shield lying on `radius` (what it goes round: a
    jacket's outside radius), GAP_M clear of it. `flat` > 0: a strap that thick and 2 x
    `radius` wide, its width square to the path's plane (on a wire's path: lying on the
    board); as many braids one in the other as fill the thickness, the strands a little
    thicker or thinner than `strand` so that they do. `strand`: a strand's diameter;
    `angle`: the braid angle (degrees from the path)."""
    alpha = math.radians(angle)
    guide = _guide(points, tangents)
    length = float(guide[0][-1])
    diameter, core, braids = _braids(radius, flat, strand)
    blocks = []  # each strand's rings (k, SIDES, 3), laid out straight along z
    for middle, pressed in braids:
        strands = _strands(middle, diameter, alpha, length, core, pressed)
        if pressed is not None:
            strands = [_press(rings.reshape(-1, 3), core, pressed, middle).reshape(rings.shape) for rings in strands]
        blocks += strands
    vertices = _lay(np.concatenate([rings.reshape(-1, 3) for rings in blocks]), guide)
    quads, caps, start = [], [], 0
    side = np.arange(SIDES)[None, :]
    after = (side + 1) % SIDES
    for rings in blocks:
        ring = start + SIDES * np.arange(len(rings) - 1)[:, None]
        quads.append(np.stack((ring + side, ring + after, ring + SIDES + after, ring + SIDES + side),
                              axis=-1).reshape(-1, 4))
        caps.append(start + np.arange(SIDES - 1, -1, -1))  # the start's cap, facing back along the strand
        caps.append(start + SIDES * (len(rings) - 1) + np.arange(SIDES))  # the end's
        start += SIDES * len(rings)
    quads, caps = np.concatenate(quads), np.array(caps)
    return vertices, quads.tolist() + caps.tolist(), [True] * len(quads) + [False] * len(caps)


def layout(radius, flat=0.0, strand=STRAND_M, angle=ANGLE_DEG):
    """How `braid` weaves it, for a look: [(carriers each way, strands per carrier, strand
    diameter, middle radius woven)] per braid, outermost last."""
    diameter, _, braids = _braids(radius, flat, strand)
    return [(*_sets(middle, diameter, math.radians(angle)), diameter, middle) for middle, _ in braids]


def _braids(radius, flat, strand):
    """(strand diameter, half the flat faces' width, [(middle radius woven, its stadium's
    middle out from the strap's, None when round)] innermost first). A strap's braids fill
    its thickness, walls touching: the strand scaled to fit a whole number of them."""
    if flat <= 0.0:
        return strand, 0.0, [(radius + GAP_M + (LIFT + 0.5) * strand, None)]
    half = 0.5 * flat
    layers = max(1, round((half - 0.5 * GAP_M) / (2.0 * (LIFT + 0.5) * strand + GAP_M)))
    wall = (half - 0.5 * GAP_M - (layers - 1) * GAP_M) / (2 * layers)  # a wall's middle to its outside
    core = max(radius - half, 0.0)
    middles = [0.5 * GAP_M + wall + layer * (2.0 * wall + GAP_M) for layer in range(layers)]
    return wall / (LIFT + 0.5), core, [(2.0 * core / math.pi + middle, middle) for middle in middles]


def _sets(middle, diameter, alpha):
    """(carriers each way, strands per carrier) for a braid woven at `middle` radius: the
    fewest carriers (SETS) whose bands of FILL cover take at most MAX_STRANDS strands."""
    around = 2.0 * math.pi * middle * math.cos(alpha)  # round the braid, square to its strands
    for count in SETS:
        strands = max(1, round((FILL * around / count - diameter) / (PITCH * diameter) + 1))
        while strands > 1 and ((strands - 1) * PITCH + 1) * diameter * count / around > MAX_FILL:
            strands -= 1
        if strands <= MAX_STRANDS:
            break
    return count, strands


def _level(x, plateau):
    """A carrier's height over the braid's middle (+1 over, -1 under) and its slope, at `x`:
    crossings at whole numbers, two over and two under (period 4: over at 0 and 1). Level
    across each crossing (within `plateau` of it), a half cosine through each gap where it
    changes."""
    y = np.mod(x, 4.0)
    span = 1.0 - 2.0 * plateau
    level, slope = np.ones_like(y), np.zeros_like(y)
    down = (y > 1.0 + plateau) & (y < 2.0 - plateau)
    phase = math.pi * (y[down] - 1.0 - plateau) / span
    level[down], slope[down] = np.cos(phase), -math.pi / span * np.sin(phase)
    level[(y >= 2.0 - plateau) & (y <= 3.0 + plateau)] = -1.0
    up = (y > 3.0 + plateau) & (y < 4.0 - plateau)
    phase = math.pi * (y[up] - 3.0 - plateau) / span
    level[up], slope[up] = -np.cos(phase), math.pi / span * np.sin(phase)
    return level, slope


def _samples(low, high, plateau):
    """Where along a carrier (in crossings, `low` to `high`) a strand takes a ring: both
    ends and the middle of each crossing's plateau (the braid's curve round, and the
    path's), and DIP_STEPS inside each dip."""
    knots = []
    inside = np.arange(1, DIP_STEPS + 1) / (DIP_STEPS + 1)  # of the gap past a plateau
    for at in range(math.floor(low) - 1, math.ceil(high) + 2):
        knots += [at - plateau, at, at + plateau]
        if at % 4 in (1, 3):  # the level changes in the gap after this crossing
            knots += list(at + plateau + (1.0 - 2.0 * plateau) * inside)
    knots = np.array(knots)
    knots = knots[(knots > low + 1e-6) & (knots < high - 1e-6)]
    return np.unique(np.concatenate(([low], knots, [high])))


def _strands(middle, diameter, alpha, length, core, pressed):
    """Each strand of one braid woven at `middle` radius, straight along z from 0 to
    `length` about the z axis: its rings (k, SIDES, 3). `pressed`: the stadium middle of a
    braid to be pressed flat (`_press`; its edges get rings FOLD_STEP apart), or None."""
    count, strands = _sets(middle, diameter, alpha)
    turn = math.tan(alpha) / middle  # radians round per metre along
    rate = count * turn / math.pi  # crossings a carrier passes per metre along
    lift, unit = LIFT * diameter, 2.0 * math.pi * middle * math.cos(alpha) / count  # a crossing's width (m)
    plateau = min(0.5 * ((strands - 1) * PITCH + 1) * diameter / unit, 0.5 * MAX_FILL)  # (a braid too small: crowded)
    offsets = (np.arange(strands) - 0.5 * (strands - 1)) * PITCH * diameter / unit  # across a carrier, in crossings
    angles = 2.0 * math.pi * np.arange(SIDES) / SIDES
    found = []
    for sign in (1, -1):  # one set winding one way, the other the other
        for carrier in range(count):
            for offset in offsets:
                x0, theta0 = 2 * carrier + offset, 2.0 * math.pi * (carrier + offset) / count
                x = _samples(*sorted((x0, x0 + sign * rate * length)), plateau)
                if pressed is not None:
                    x = _fold_rings(x, theta0 - math.pi * x0 / count, count, core, pressed, middle)
                x = x[::sign]  # along the path
                along = sign * (x - x0) / rate
                theta = theta0 + sign * turn * along
                level, slope = _level(x, plateau)
                r = middle + sign * lift * level
                rise = lift * rate * slope  # dr/d(along): the sign twice
                cos, sin = np.cos(theta), np.sin(theta)
                centre = np.column_stack((r * cos, r * sin, along))
                tangent = np.column_stack((rise * cos - r * sign * turn * sin, rise * sin + r * sign * turn * cos,
                                           np.ones_like(r)))
                tangent /= np.linalg.norm(tangent, axis=1)[:, None]
                out = np.column_stack((cos, sin, np.zeros_like(r)))  # away from the braid's axis
                u = out - tangent * np.einsum("ij,ij->i", out, tangent)[:, None]
                u /= np.linalg.norm(u, axis=1)[:, None]
                v = np.cross(tangent, u)
                spokes = np.cos(angles)[None, :, None] * u[:, None, :] + np.sin(angles)[None, :, None] * v[:, None, :]
                found.append(centre[:, None, :] + 0.5 * diameter * spokes)
    return found


def _fold_angle(theta, core, pressed, middle):
    """Which way a pressed braid's surface faces (rad) at `theta` round its woven tube."""
    t = np.mod(theta, 2.0 * math.pi) * middle  # along its stadium's middle
    quarter = 0.5 * math.pi * pressed
    return np.select((t < quarter, t < quarter + 2.0 * core, t < 3.0 * quarter + 2.0 * core,
                      t < 3.0 * quarter + 4.0 * core),
                     (t / pressed, np.full_like(t, 0.5 * math.pi),
                      0.5 * math.pi + (t - quarter - 2.0 * core) / pressed, np.full_like(t, 1.5 * math.pi)),
                     1.5 * math.pi + (t - 3.0 * quarter - 4.0 * core) / pressed)


def _fold_rings(x, theta_at_zero, count, core, pressed, middle):
    """More rings where a strand goes round a pressed braid's edge: halved until no two are
    more than FOLD_STEP apart round it. `theta_at_zero` + pi x / `count`: where it is round."""
    for _ in range(8):
        facing = _fold_angle(theta_at_zero + math.pi * x / count, core, pressed, middle)
        turn = np.abs((np.diff(facing) + math.pi) % (2.0 * math.pi) - math.pi)
        wide = turn > FOLD_STEP
        if not wide.any():
            break
        x = np.sort(np.concatenate((x, 0.5 * (x[:-1] + x[1:])[wide])))
    return x


def _press(points, core, pressed, middle):
    """Points of a braid woven at `middle` radius about z, pressed flat: each to the same
    share of the way round a stadium (flat faces 2 x `core` wide along x, round edges),
    its middle `pressed` out from the strap's middle, then as far out from that as it was
    from the woven middle. One to one (nothing pressed into anything else): the inside of
    an edge closes up, its outside opens."""
    theta = np.mod(np.arctan2(points[:, 1], points[:, 0]), 2.0 * math.pi)
    out = pressed + np.hypot(points[:, 0], points[:, 1]) - middle  # from the strap's middle line
    t = theta * middle
    quarter = 0.5 * math.pi * pressed
    facing = _fold_angle(theta, core, pressed, middle)
    # where the right edge's upper quarter, the top face, the left edge and the bottom face end
    ends = (quarter, quarter + 2.0 * core, 3.0 * quarter + 2.0 * core, 3.0 * quarter + 4.0 * core)
    which = [t < end for end in ends]
    x = np.select(which, (core + out * np.cos(facing), core - (t - ends[0]), -core + out * np.cos(facing),
                          -core + (t - ends[2])), core + out * np.cos(facing))
    y = np.select(which, (out * np.sin(facing), out, out * np.sin(facing), -out), out * np.sin(facing))
    return np.column_stack((x, y, points[:, 2]))


def _guide(points, tangents):
    """The path followed finely: (distance along it, points, unit tangents, unit `across`
    vectors square to it), each PATH_STEP_M apart at most; cubic between the given points,
    their tangents kept. `across` starts as near x as it can (the path's plane's normal for
    wires.py's paths) and is carried along without twisting."""
    points, tangents = np.asarray(points, dtype=float), np.asarray(tangents, dtype=float)
    tangents = tangents / np.linalg.norm(tangents, axis=1)[:, None]
    dense, ahead = [points[:1]], [tangents[:1]]
    for a, b, ta, tb in zip(points[:-1], points[1:], tangents[:-1], tangents[1:]):
        chord = float(np.linalg.norm(b - a))
        if chord < 1e-12:
            continue
        steps = max(1, math.ceil(chord / PATH_STEP_M))
        t = (np.arange(1, steps + 1) / steps)[:, None]
        dense.append((2 * t ** 3 - 3 * t ** 2 + 1) * a + (t ** 3 - 2 * t ** 2 + t) * chord * ta
                     + (3 * t ** 2 - 2 * t ** 3) * b + (t ** 3 - t ** 2) * chord * tb)
        ahead.append((6 * t ** 2 - 6 * t) * a + (3 * t ** 2 - 4 * t + 1) * chord * ta
                     + (6 * t - 6 * t ** 2) * b + (3 * t ** 2 - 2 * t) * chord * tb)
    dense, ahead = np.concatenate(dense), np.concatenate(ahead)
    ahead /= np.linalg.norm(ahead, axis=1)[:, None]
    along = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(dense, axis=0), axis=1))))
    across = np.empty_like(dense)
    u = np.array((1.0, 0.0, 0.0))
    if abs(float(u @ ahead[0])) > 0.99:
        u = np.array((0.0, 0.0, 1.0))
    for index, tangent in enumerate(ahead):
        u = u - tangent * float(u @ tangent)
        u /= np.linalg.norm(u)
        across[index] = u
    return along, dense, ahead, across


def _lay(points, guide):
    """Points woven straight along z (from 0 at the path's start) laid along the path: x
    along its `across`, y along tangent x across, z along it; straight on past its ends."""
    along, dense, ahead, across = guide
    s = points[:, 2]

    def at(table):
        return np.column_stack([np.interp(s, along, table[:, axis]) for axis in range(3)])

    centre, tangent, u = at(dense), at(ahead), at(across)
    tangent /= np.linalg.norm(tangent, axis=1)[:, None]
    u -= tangent * np.einsum("ij,ij->i", u, tangent)[:, None]
    u /= np.linalg.norm(u, axis=1)[:, None]
    v = np.cross(tangent, u)
    centre += np.minimum(s, 0.0)[:, None] * ahead[0] + np.maximum(s - along[-1], 0.0)[:, None] * ahead[-1]
    return centre + points[:, :1] * u + points[:, 1:2] * v
