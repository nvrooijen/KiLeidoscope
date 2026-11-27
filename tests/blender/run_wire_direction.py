"""Headless Blender checks of a wire's Direction (wires.py): turned from the way KiCad's
footprint gives it, counter-clockwise seen from the footprint's side. On the wire test board
(run_wires.py): J1's pad 1, a plain through wire (here not twisted), turns about its hole's
axis; J2's, a strain relief, runs on past its holes in a level bend; J4's, flat on an SMD pad,
likewise past its pad, lying on the board. (A twisted pair's Direction: run_wire_pairs.py.)

blender --background --factory-startup --python tests/blender/run_wire_direction.py
"""

import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, solder, state, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
J4_WIRE = (0.9e-3, 2.1e-3)  # J4's flat wire: conductor, jacket outside (its 2 mm wide pad's)


def frames(snapshot):
    return b"".join(snapshot_frames(snapshot_from_jsonable(snapshot)))


def coordinates(obj):
    co = np.empty(len(obj.data.vertices) * 3, np.float64)
    obj.data.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


def signed_volume(obj):
    """The closed mesh's volume (m^3): positive when its faces turn outward."""
    mesh = obj.data
    mesh.calc_loop_triangles()
    corners = np.empty(len(mesh.loop_triangles) * 3, np.int64)
    mesh.loop_triangles.foreach_get("vertices", corners)
    tris = coordinates(obj)[corners.reshape(-1, 3)]
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6)


def closed(obj):
    """Every edge of the mesh shared by exactly two faces."""
    counts = {}
    for polygon in obj.data.polygons:
        for edge in polygon.edge_keys:
            counts[edge] = counts.get(edge, 0) + 1
    return all(count == 2 for count in counts.values())


def pieces():
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None:
            found[(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])] = obj
    return found


def line(obj):
    """A conductor's centre line in its footprint's frame: the middle of each of its rings."""
    return coordinates(obj).reshape(-1, wires.SIDES, 3).mean(axis=1)


def jacket_line(obj):
    """A jacket's centre line: the middle of each ring of its outer wall (the first half of its points)."""
    co = coordinates(obj)
    return co[:len(co) // 2].reshape(-1, wires.SIDES, 3).mean(axis=1)


def along(points):
    return float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum())


def through_length(conductor):
    """A through wire's length as its Length counts it: along its centre line from the board's face."""
    centres = line(conductor)
    return along(centres) - (centres[1, 2] - centres[0, 2]) + centres[1, 2]


def heading(points):
    """Which way a centre line's last straight runs in its frame's XY (unit), and how level it is."""
    step = points[-1] - points[-2]
    return step[:2] / np.linalg.norm(step[:2]), abs(step[2])


def turned(angle):
    """The way a wire turned by `angle` (degrees) from the frame's -Y runs: (sin, -cos)."""
    return np.array((math.sin(math.radians(angle)), -math.cos(math.radians(angle))))


def settings(reference):
    return next(item for label, item in wires.listing() if label.startswith(reference + " pad 1 "))


def meshes():
    return {key: coordinates(obj) for key, obj in pieces().items()}


def kept(before, *changed):
    """Every wire's meshes but the `changed` footprints' as they were."""
    after = meshes()
    assert all(np.array_equal(before[key], after[key]) for key in before if key[0] not in changed), \
        [key for key in before if key[0] not in changed and not np.array_equal(before[key], after[key])]


def main():
    assert bpy.app.background
    kileido.register()
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(frames(json.loads(FIXTURE.read_text(encoding="utf-8"))))
    one = settings("J1")
    one.twist_with = "NONE"  # J1's pair twists by default (run_wire_pairs.py): here each runs on its own
    assert one.direction == 0.0
    start = meshes()
    found = pieces()
    straight = line(found[("J1", "1", "conductor")])
    way, rise = heading(straight)
    assert np.allclose(way, turned(0.0)) and rise < 1e-12, (way, rise)  # KiCad's way: the frame's -Y

    # A plain through wire turns about its hole's axis: the same rise out of the hole, then its
    # bend and straight heading the new way; just as long; the other wires as they were
    one.direction = math.radians(90.0)
    found = pieces()
    centres = line(found[("J1", "1", "conductor")])
    way, rise = heading(centres)
    assert np.allclose(way, turned(90.0), atol=1e-6) and rise < 1e-9, (way, rise)
    assert np.allclose(centres[:3], straight[:3], atol=1e-9)  # through the hole and up to the bend
    assert math.isclose(through_length(found[("J1", "1", "conductor")]), one.length_mm * 1e-3, rel_tol=0.005)
    kept(start, "J1")
    assert solder.last_build("THT")["joints"] == 4, solder.last_build("THT")
    one.direction = 0.0
    kept(start)  # back on KiCad's way: the very meshes it had

    # A strain relief's way is fixed by its holes: past them it turns on the level, in a bend of
    # 3 x its outside, and runs on; just as long
    relief = settings("J2")
    before = line(pieces()[("J2", "1", "conductor")])
    relief.direction = math.radians(-90.0)
    found = pieces()
    centres = line(found[("J2", "1", "conductor")])
    assert np.allclose(centres[:len(before) - 1], before[:-1], atol=1e-9)  # its way through the holes
    bend = centres[len(before) - 1:-1]
    assert len(bend) == wires.BEND_STEPS and np.ptp(bend[:, 2]) < 1e-9  # level
    radius = wires.BEND_TIMES_OD * 2.1e-3
    middle = centres[len(before) - 2, :2] + (-radius, 0.0)  # a right turn: round a centre on its right (-X)
    assert np.allclose(np.linalg.norm(bend[:, :2] - middle, axis=1), radius, rtol=1e-6)
    way, rise = heading(centres)
    assert np.allclose(way, turned(-90.0), atol=1e-6) and rise < 1e-9, (way, rise)
    assert math.isclose(through_length(found[("J2", "1", "conductor")]), relief.length_mm * 1e-3, rel_tol=0.005)
    kept(start, "J2")

    # A flat wire's way is fixed by its pad: past its ramp it turns lying on the board
    flat = settings("J4")
    flat.direction = math.radians(45.0)
    found = pieces()
    jacket = found[("J4", "1", "jacket")]
    centres = jacket_line(jacket)
    way, rise = heading(centres)
    assert np.allclose(way, turned(45.0), atol=1e-6) and rise < 1e-9, (way, rise)
    assert coordinates(jacket)[:, 2].min() > -1e-6  # on the board, not through it
    assert math.isclose(along(centres) + wires._ramp_length(*J4_WIRE), flat.length_mm * 1e-3, rel_tol=0.005)
    kept(start, "J2", "J4")
    assert solder.last_build("HAND")["joints"] == 2, solder.last_build("HAND")
    assert solder.last_build("THT")["joints"] == 4, solder.last_build("THT")
    assert all(closed(obj) and signed_volume(obj) > 0 for obj in pieces().values())

    # Kept with the board: a second snapshot builds the same wires, turned as they were
    keys, before = {key: obj[wires.KEY] for key, obj in pieces().items()}, meshes()
    apply.load_frames(frames(json.loads(FIXTURE.read_text(encoding="utf-8"))))
    assert {key: obj[wires.KEY] for key, obj in pieces().items()} == keys
    kept(before)
    print("KLS_WIRE_DIRECTION_OK")
    kileido.unregister()


main()
