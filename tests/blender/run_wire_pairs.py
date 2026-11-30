"""Headless Blender checks of twisted pairs (wires.py): two wires whose nets KiCad pairs (a
final +/- or P/N) twist round each other, as do two wires chosen to (Twist with). On the wire
test board J1 (SolderWire-0.5sqmm_1x02_P4.6mm_D0.9mm_OD2.1mm, pad 1 on BAT+, pad 2 on BAT-) is
a pair; J2 to J5 (VIN, GND, VOUT, 0V) are not, until J4 and J5 (flat wires on SMD pads, two
footprints) are put on D+ and D-, or chosen to twist with each other.

blender --background --factory-startup --python tests/blender/run_wire_pairs.py
"""

import json
import math
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, kicad_cli, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
OUTSIDE = 2.1e-3  # J1's jackets
SINGLE = (("J2", "1"), ("J3", "1"), ("J4", "1"), ("J5", "1"))


def frames(snapshot):
    return b"".join(snapshot_frames(snapshot_from_jsonable(snapshot)))


def renamed(snapshot, names):
    """The snapshot with its pads' nets renamed (`names`: old -> new)."""
    return dict(snapshot, pads=[dict(pad, net=names.get(pad["net"], pad["net"])) for pad in snapshot["pads"]])


def shown(obj):
    """What a wire's object draws (its mesh as its modifiers leave it: the path's sweep), in its
    footprint's frame: (points (n, 3), faces (vertex index tuples), triangles (m, 3))."""
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    faces = [tuple(polygon.vertices) for polygon in mesh.polygons]
    mesh.calc_loop_triangles()
    corners = np.empty(len(mesh.loop_triangles) * 3, np.int64)
    mesh.loop_triangles.foreach_get("vertices", corners)
    evaluated.to_mesh_clear()
    return co.reshape(-1, 3), faces, corners.reshape(-1, 3)


def signed_volume(obj):
    """The closed drawn mesh's volume (m^3): positive when its faces turn outward."""
    co, _, corners = shown(obj)
    tris = co[corners]
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6)


def closed(obj):
    """Every edge of the drawn mesh shared by exactly two faces."""
    counts = {}
    for face in shown(obj)[1]:
        for edge in zip(face, face[1:] + face[:1]):
            edge = tuple(sorted(edge))
            counts[edge] = counts.get(edge, 0) + 1
    return all(count == 2 for count in counts.values())


def coordinates(obj):
    return shown(obj)[0]


def pieces():
    """Every wire's pieces (not the paths they are drawn along) by (reference, pad number, piece)."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None and obj.get(wires.PIECE) not in (wire_paths.PATH, wire_paths.ROUTE):
            found[(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])] = obj
    return found


def centres(jacket):
    """A jacket's centre line in its footprint's frame: the middle of each ring (SIDES a ring;
    drawn solid, no inner wall)."""
    co = coordinates(jacket)
    assert len(co) % wires.SIDES == 0, len(co)
    return co.reshape(-1, wires.SIDES, 3).mean(axis=1)


def along(line):
    return float(np.linalg.norm(np.diff(line, axis=0), axis=1).sum())


def closest(points, line):
    """Each point's distance to the polyline `line`."""
    start, step = line[:-1], np.diff(line, axis=0)
    t = np.einsum("psk,sk->ps", points[:, None, :] - start[None], step) / np.maximum((step * step).sum(1), 1e-30)
    nearest = start[None] + np.clip(t, 0.0, 1.0)[..., None] * step[None]
    return np.linalg.norm(points[:, None, :] - nearest, axis=2).min(axis=1)


def twisted_run(pair, line):
    """The points of a wire's centre line (in its frame) on the pair's twisted run: past the
    S, up to where the shorter wire ends."""
    y = line[:, 1]
    return line[(y <= pair["start"] - pair["converge"] - 1e-6) & (y >= pair["start"] - pair["end"] + 1e-6)]


def settings(reference):
    """A footprint's wires' settings by pad number."""
    return {label.split(" · ")[0].split(" pad ")[1]: item for label, item in wires.listing()
            if label.startswith(reference + " pad ")}


def frame_of(reference):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == reference)


def pad_id(reference, number):
    return next(key for key, (pad, _) in frame_of(reference)["kls_pads"].items() if pad == number)


def pair_of(reference, number):
    return wires.last_pair(frame_of(reference)["kls_id"], pad_id(reference, number))


def touching(run, other, outside):
    """The run's points all touch the other wire's jacket: its centre line `outside` away, to 2 %."""
    distance = closest(run, other)
    assert len(run) > 10 and np.all(np.abs(distance - outside) <= 0.02 * outside), \
        (len(run), distance.min(), distance.max())


def apart(one, other, matrix=None):
    """No face of one drawn jacket crosses one of the other's (`matrix`: the other's points into
    the one's frame)."""
    trees = []
    for obj, into in ((one, None), (other, matrix)):
        co, faces, _ = shown(obj)
        if into is not None:
            co = co @ into[:3, :3].T + into[:3, 3]
        trees.append(BVHTree.FromPolygons(co.tolist(), faces))
    return not trees[0].overlap(trees[1])


def vertices(keys):
    """Each of these wires' (reference, pad number) conductor's and jacket's points."""
    found = pieces()
    return {(*key, piece): coordinates(found[(*key, piece)]) for key in keys for piece in ("conductor", "jacket")}


def same(before, after):
    return before.keys() == after.keys() and all(np.array_equal(before[key], after[key]) for key in before)


def old_tube(points, tangents, radius):
    """The tube's outer wall as built before its rings turned with the path: each ring's
    first spoke square to the frame's X (the path in its frame's YZ plane)."""
    angles = 2.0 * math.pi * np.arange(wires.SIDES) / wires.SIDES
    across = np.array((1.0, 0.0, 0.0))
    rings = []
    for point, tangent in zip(points, tangents):
        tangent = tangent / np.linalg.norm(tangent)
        u = across - tangent * float(across @ tangent)
        u /= np.linalg.norm(u)
        rings.append(point + radius * (np.cos(angles)[:, None] * u + np.sin(angles)[:, None] * np.cross(tangent, u)))
    return np.concatenate(rings)


class FakeLayout:
    """Enough of bpy.types.UILayout to run the Wires column's draw headless (as
    run_wire_settings.py's): it logs each label and property with whether its row is active."""

    def __init__(self, log, active=True):
        self.log, self.active = log, active

    def _child(self, **_):
        return FakeLayout(self.log, self.active)

    box = column = row = split = _child

    def label(self, text="", **_):
        self.log.append(("label", text, self.active))

    def prop(self, data, name, **_):
        assert name in data.bl_rna.properties, name
        self.log.append(("prop", name, self.active, data))

    def operator(self, idname, **_):  # (each wire's Save look to My wires)
        return type("Button", (), {})()


def drawn(item):
    assert bpy.ops.kileido.wire_select(footprint_id=item.footprint_id, pad_id=item.pad_id) == {"FINISHED"}
    bpy.context.scene.kileido_wire_more = True
    log = []
    kileido._draw_wires(FakeLayout(log), bpy.context.scene)
    return [(entry[1], entry[2]) for entry in log if entry[0] == "prop" and entry[3] == item]


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_pairs_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    snapshot = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(frames(snapshot))
    found = pieces()
    one, two = settings("J1")["1"], settings("J1")["2"]
    j1 = frame_of("J1")["kls_id"]

    # KiCad's naming rule pairs J1's BAT+ and BAT-; no other wire has a partner
    assert wires.pair_partner("BAT+", {"BAT+", "BAT-"}) == "BAT-"
    assert wires.pair_partner("/usb/DN", {"/usb/DP", "/usb/DN"}) == "/usb/DP"
    assert wires.pair_partner("VIN", {"VIN", "GND"}) is None and wires.pair_partner("GND", {"GND"}) is None
    assert one[wires.PARTNER] == f"{j1}/{pad_id('J1', '2')}" and two[wires.PARTNER] == f"{j1}/{pad_id('J1', '1')}"
    assert (one.twist_with, two.twist_with, one.twists_per_cm) == ("AUTO", "AUTO", wires.TWISTS_PER_CM)
    assert all(wires.pair_rows(settings(reference)[number]) == (("twist_with", "Twist with"),)
               for reference, number in SINGLE)
    assert all(pair_of(reference, number) is None for reference, number in SINGLE)
    pair, partner = pair_of("J1", "1"), pair_of("J1", "2")
    assert pair is not None and partner is not None and not pair["on"] and not partner["on"]

    # Twisted: the jackets touch all along the twisted run (their centre lines a jacket's
    # outside apart) and never cut into each other; wire 1 turns round the axis, out of its plane
    a, b = centres(found[("J1", "1", "jacket")]), centres(found[("J1", "2", "jacket")])
    run = twisted_run(pair, a)
    touching(run, b, OUTSIDE)
    assert closest(a, b).min() >= 0.98 * OUTSIDE, closest(a, b).min()
    assert apart(found[("J1", "1", "jacket")], found[("J1", "2", "jacket")])
    turned = np.unwrap(np.arctan2(run[:, 2] - pair["axis"][1], run[:, 0] - pair["axis"][0]))
    assert abs(turned[-1] - turned[0]) > math.pi, turned[-1] - turned[0]
    assert np.ptp(a[:, 0]) > 2e-3 and np.ptp(b[:, 0]) > 2e-3
    # Each wire as long as its Length, along its centre line from the board's face
    for line in (a, b):
        assert math.isclose(wires.STRIP_GAP_M + along(line), 30e-3, rel_tol=0.01), along(line)
    # Every wire closed and turned outward; each wire pad's hole holds its joint
    assert all(closed(obj) and signed_volume(obj) > 0 for obj in found.values())
    assert solder.last_build("THT")["joints"] == 8, solder.last_build("THT")
    # The others single wires, each in its own frame's YZ plane
    for reference, number in SINGLE:
        assert np.ptp(centres(found[(reference, number, "jacket")])[:, 0]) < 1e-9, reference
    single = vertices(SINGLE)

    # Length: the twisted run ends with the shorter wire (the pair's one path is as long as it
    # lets it be); the longer one runs on past there alone, untwisted and straight, for the rest
    # of its own Length. The shorter one drawn as it was
    kept = vertices((("J1", "2"),))
    one.length_mm = 60.0
    found = pieces()
    assert same(kept, vertices((("J1", "2"),)))
    pair, partner = pair_of("J1", "1"), pair_of("J1", "2")
    assert pair["end"] == partner["end"]
    a, b = centres(found[("J1", "1", "jacket")]), centres(found[("J1", "2", "jacket")])
    assert math.isclose(wires.STRIP_GAP_M + along(a), 60e-3, rel_tol=0.01), along(a)
    assert math.isclose(wires.STRIP_GAP_M + along(b), 30e-3, rel_tol=0.01), along(b)
    tail = a[a[:, 1] < b[-1, 1] + 1e-6]  # from beside the shorter one's cut end on: one straight line
    assert len(tail) >= 2 and along(tail) > 25e-3, (len(tail), along(tail))
    heading = (tail[-1] - tail[0]) / np.linalg.norm(tail[-1] - tail[0])
    off = (tail - tail[0]) - np.outer((tail - tail[0]) @ heading, heading)
    assert np.linalg.norm(off, axis=1).max() < 1e-6, np.linalg.norm(off, axis=1).max()
    touching(twisted_run(pair, a), b, OUTSIDE)
    assert closest(a, b).min() >= 0.98 * OUTSIDE
    assert solder.last_build("THT")["joints"] == 8

    # Twists per cm: one for the pair, both wires take it; fewer turns along the same run
    one.twists_per_cm = 0.5
    assert math.isclose(two.twists_per_cm, 0.5) and pair_of("J1", "2")["turns"] == 50.0
    found = pieces()
    a, b = centres(found[("J1", "1", "jacket")]), centres(found[("J1", "2", "jacket")])
    touching(twisted_run(pair_of("J1", "1"), a), b, OUTSIDE)
    # Tighter than the jackets allow (they would cut into each other between where they lie
    # opposite): a turn at least TIGHTEST of their centre distance, still just touching
    two.twists_per_cm = 5.0
    pair = pair_of("J1", "1")
    radius = 0.5 * OUTSIDE * (1.0 + wires.PAIR_GAP)  # (a hair apart: their faces bulge where the rings bend)
    assert math.isclose(pair["turns"], 1.0 / (wires.TIGHTEST * 2.0 * radius), rel_tol=1e-5), pair["turns"]
    assert math.isclose(pair["radius"], radius), pair["radius"]
    found = pieces()
    a, b = centres(found[("J1", "1", "jacket")]), centres(found[("J1", "2", "jacket")])
    touching(twisted_run(pair, a), b, OUTSIDE)
    assert closest(a, b).min() >= 0.98 * OUTSIDE
    assert apart(found[("J1", "1", "jacket")], found[("J1", "2", "jacket")])
    assert all(closed(obj) and signed_volume(obj) > 0 for obj in found.values())
    one.twists_per_cm = 1.0

    # Twist with None (on either wire, both take it): both straight, as single wires are
    two.twist_with = "NONE"
    assert one.twist_with == "NONE" and pair_of("J1", "1") is None and pair_of("J1", "2") is None
    found = pieces()
    for number in "12":
        assert np.ptp(centres(found[("J1", number, "jacket")])[:, 0]) < 1e-9, number
    untwisted = vertices((("J1", "1"), ("J1", "2")))
    assert solder.last_build("THT")["joints"] == 8
    # ... the very meshes J1's wires get on nets that do not pair (today's straight wires)
    apply.load_frames(frames(renamed(snapshot, {"BAT+": "BAT1", "BAT-": "BAT2"})))
    assert same(untwisted, vertices((("J1", "1"), ("J1", "2"))))
    assert len(wires.pair_rows(settings("J1")["1"])) == 1 and settings("J1")["1"][wires.PARTNER] == ""
    assert same(single, vertices(SINGLE))  # the single wires as they were beside the pair
    apply.load_frames(frames(snapshot))
    one, two = settings("J1")["1"], settings("J1")["2"]
    assert len(wires.pair_rows(one)) == 2 and one.twist_with == "NONE"
    assert same(untwisted, vertices((("J1", "1"), ("J1", "2"))))
    assert wires.twist_note(one) is None  # (None: not twisted on purpose)
    one.twist_with = "AUTO"
    assert two.twist_with == "AUTO" and pair_of("J1", "1") is not None
    assert same(single, vertices(SINGLE))
    assert solder.last_build("THT")["joints"] == 8

    # The Wires column: Cable, Direction and Twist with after Colour, Twists per cm after them for a
    # paired wire only, greyed while it does not twist (Look under More)
    rows = drawn(one)
    names = [name for name, _ in rows]
    assert names.index("twist_with") == names.index("direction") + 1 == names.index("cable") + 2 == \
        names.index("colour") + 3 < names.index("look"), rows
    assert ("twist_with", True) in rows and ("twists_per_cm", True) in rows, rows
    one.twist_with = "NONE"
    assert ("twists_per_cm", False) in drawn(two), drawn(two)
    one.twist_with = "AUTO"
    assert all("twists_per_cm" not in [name for name, _ in drawn(settings(reference)[number])]
               for reference, number in SINGLE)
    # Twist with lists Automatic, None and every other wire
    labels = [entry[1] for entry in wires._twist_items(one, None)]
    assert labels[:2] == ["Automatic", "None"] and len(labels) == 11 and "J1 pad 1 · BAT+" not in labels, labels
    # ... each listing's items the very ones listed first: Blender holds their strings past the call
    # (freed, the box drew garbage after a redraw), and reading the value lists none anew
    first = wires._twist_items(one, None)
    assert one.twist_with == "AUTO" and all(a is b for a, b in zip(first, wires._twist_items(one, None)))

    # Direction: one for a twisted pair, both take it; turned about their holes, still twisted
    # (in the turned frame: their jackets touch); back to 0, the very meshes they had
    before = vertices((("J1", "1"), ("J1", "2")))
    one.direction = math.radians(20.0)
    assert math.isclose(two.direction, one.direction) and pair_of("J1", "1") is not None
    found = pieces()
    tip = coordinates(found[("J1", "1", "conductor")]).reshape(-1, wires.SIDES, 3).mean(axis=1)[0]
    back = wires._turn(-one.direction, tip)  # into wire 1's straight's own frame
    a, b = (centres(found[("J1", number, "jacket")]) @ back[:3, :3].T + back[:3, 3] for number in "12")
    touching(twisted_run(pair_of("J1", "1"), a), b, OUTSIDE)
    assert apart(found[("J1", "1", "jacket")], found[("J1", "2", "jacket")])
    assert solder.last_build("THT")["joints"] == 8
    two.direction = 0.0
    assert one.direction == 0.0 and same(before, vertices((("J1", "1"), ("J1", "2"))))

    # A planar path's rings as they were before (the first spoke square to X all along), a
    # through wire's, a strain relief's and a flat wire's
    wire = {"diameter": 0.9e-3, "outside": OUTSIDE}
    for shape, length in ((("through", 0.0, 0.0, 1.6e-3, ()), 30e-3),
                          (("through", 0.0, 0.0, 1.6e-3, (12.6e-3, 25.2e-3)), 90e-3),
                          (("flat", 0.0, 2e-3, -2e-3), 20e-3)):
        points, tangents, _ = wires._centre_line(shape, dict(wire, length=length))
        built, _, _ = wires._tube(points, tangents, OUTSIDE / 2)
        assert np.array_equal(built, old_tube(points, tangents, OUTSIDE / 2))
    # Along a twisted path, no flipped or twisting ring: each first spoke turns little from the last
    points, tangents, _ = wires._centre_line(("through", 0.0, 0.0, 1.6e-3, ()),
                                             dict(wire, length=60e-3, pair=pair_of("J1", "1")))
    _, spokes = wires._rings(points, tangents)
    assert min(float(u @ v) for u, v in zip(spokes[:-1], spokes[1:])) > 0.9

    # A flat pair across two footprints: J4 (a 2.1 mm wire) and J5 (1.7 mm) on D+ and D-. Their
    # axis rises off the board so the twist lies on it; their jackets touch (1.9 mm apart)
    apply.load_frames(frames(renamed(snapshot, {"VOUT": "D+", "0V": "D-"})))
    for reference in ("J4", "J5"):
        settings(reference)["1"].length_mm = 40.0  # (20 mm: a short twist after their long S)
    found = pieces()
    pair, partner = pair_of("J4", "1"), pair_of("J5", "1")
    assert pair is not None and partner is not None and pair["lift"] > 0
    j4, j5 = frame_of("J4"), frame_of("J5")
    relative = np.array(j4.matrix_basis.inverted() @ j5.matrix_basis)
    a = centres(found[("J4", "1", "jacket")])
    b = centres(found[("J5", "1", "jacket")]) @ relative[:3, :3].T + relative[:3, 3]  # in J4's frame
    touching(twisted_run(pair, a), b, 1.9e-3)
    assert closest(a, b).min() >= 0.98 * 1.9e-3
    assert apart(found[("J4", "1", "jacket")], found[("J5", "1", "jacket")], relative)
    drawn_length = {}
    for reference, outside in (("J4", 2.1e-3), ("J5", 1.7e-3)):
        jacket = found[(reference, "1", "jacket")]
        assert coordinates(jacket)[:, 2].min() > -1e-6, reference  # on the board, not through it
        drawn_length[reference] = along(centres(jacket)) + wires._ramp_length(*{"J4": (0.9e-3, 2.1e-3),
                                                                                "J5": (0.65e-3, 1.7e-3)}[reference])
    # Both Lengths 40 mm, along the centre line from the pad's end: J5's way in is the longer,
    # so their path is as long as J5's Length lets it be, and J4 runs on past J5's end alone,
    # straight, by as much as its way in is shorter: both as long as their Length
    lead = {reference: found[(reference, "1", "jacket")][wire_paths.LEAD] for reference in ("J4", "J5")}
    assert lead["J5"] > lead["J4"], lead
    for reference in ("J4", "J5"):
        assert math.isclose(drawn_length[reference], 40e-3, rel_tol=0.01), drawn_length
    assert math.isclose(found[("J4", "1", "jacket")][wire_paths.RUN_ON], lead["J5"] - lead["J4"], rel_tol=1e-3)
    assert all(closed(obj) and signed_volume(obj) > 0 for obj in found.values())
    assert solder.last_build("HAND")["joints"] == 2, solder.last_build("HAND")
    assert solder.last_build("THT")["joints"] == 8, solder.last_build("THT")

    # Twist with a chosen wire: J4 and J5 back on VOUT and 0V (no KiCad pair), chosen to twist
    apply.load_frames(frames(snapshot))
    assert pair_of("J4", "1") is None and pair_of("J5", "1") is None
    j4, j5 = settings("J4")["1"], settings("J5")["1"]
    j4_id, j5_id = (f"{frame_of(reference)['kls_id']}/{pad_id(reference, '1')}" for reference in ("J4", "J5"))
    j4.twists_per_cm = 0.5
    j4.twist_with = j5_id
    assert (j4.twist_partner, j5.twist_partner, j5.twists_per_cm) == (j5_id, j4_id, 0.5)
    pair = pair_of("J4", "1")
    assert pair is not None and pair_of("J5", "1") is not None and pair["turns"] == 50.0
    found = pieces()
    a = centres(found[("J4", "1", "jacket")])
    b = centres(found[("J5", "1", "jacket")]) @ relative[:3, :3].T + relative[:3, 3]
    touching(twisted_run(pair, a), b, 1.9e-3)
    assert wires.twist_note(j4) is None and len(wires.pair_rows(j4)) == 2
    # ... then J4 with J1's pad 1, too far off to twist (J1's runs high above the board): J5
    # falls back to Automatic, J1's pad 2 loses its pair, and the column says why
    one, two = settings("J1")["1"], settings("J1")["2"]
    j4.twist_with = f"{frame_of('J1')['kls_id']}/{pad_id('J1', '1')}"
    assert j5.twist_partner == "AUTO" and one.twist_partner == j4_id
    assert all(pair_of(*key) is None for key in (("J4", "1"), ("J1", "1"), ("J1", "2"), ("J5", "1")))
    assert wires.twist_note(j4) and wires.twist_note(one) and not wires.twist_note(two)
    drawn(one)
    log = []
    kileido._draw_wires(FakeLayout(log), bpy.context.scene)
    assert any(entry[0] == "label" and entry[1].startswith("Not twisted") for entry in log)
    # ... and back to Automatic: J1's pads pair again, by their nets
    j4.twist_with = "AUTO"
    assert one.twist_partner == "AUTO" and pair_of("J1", "1") is not None and pair_of("J4", "1") is None
    assert all(closed(obj) and signed_volume(obj) > 0 for obj in pieces().values())
    print("KLS_WIRE_PAIRS_OK")
    kileido.unregister()


main()
