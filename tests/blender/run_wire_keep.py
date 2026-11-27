"""Headless Blender checks that every wire, and its settings, outlives what happens to the
board around it: KiCad's models exported and bound again, a library part put in place of a
footprint's model (part libraries), and a footprint moved, turned and renumbered in KiCad.

On the wire test board with its KiCad file (tests/fixtures/wire_test.kicad_pcb, a copy of
_dev/boards/wire_test's), so kicad-cli exports KiCad's models: J6's pin header among them, a
DNP part with wires added to its pads. Set KILEIDO_KICAD_CLI to KiCad 10's kicad-cli.

blender --background --factory-startup --python tests/blender/run_wire_keep.py
"""

import json
import math
import sys
import tempfile
import time
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, kicad_cli, models, parts, solder, state, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
BOARD_FILE = ROOT / "tests" / "fixtures" / "wire_test.kicad_pcb"
LIBRARY = "Test header library"
HEADER = "PinHeader_1x02_P2.54mm_Vertical"
MM = 0.001
loads = []  # each models.load_glb call (KiCad's models bound)


def counted(load):
    def load_glb(*args, **kwargs):
        loads.append(args[0])
        return load(*args, **kwargs)
    return load_glb


def wait(condition, what, timeout=180):
    """Drain model exports until `condition()` holds."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        models.drain()
        time.sleep(0.2)


def make_library(folder):
    """A library with one part for J6's footprint: a 2.5 x 5 x 8.5 mm block (a header's
    housing), and its index."""
    collection = bpy.data.collections.new("Test_Header")
    body = bpy.data.objects.new("Test_Header: body", bpy.data.meshes.new("Test_Header: body"))
    size = Vector((2.5, 5.0, 8.5)) * MM
    corners = [(x * size.x / 2, y * size.y / 2, z * size.z) for x in (-1, 1) for y in (-1, 1) for z in (0, 1)]
    body.data.from_pydata(corners, [], [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4),
                                        (1, 5, 7, 3)])
    body["kls_role"] = "case"
    collection.objects.link(body)
    index = bpy.data.texts.new(parts.INDEX)
    index.write(json.dumps({HEADER: [{"part": "Test_Header"}]}))
    path = folder / "test_header_library.blend"
    bpy.data.libraries.write(str(path), {collection, index}, fake_user=True)
    bpy.data.texts.remove(index)
    bpy.data.objects.remove(body)
    bpy.data.collections.remove(collection)
    return path


def frame_by_id(footprint_id):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_id") == footprint_id)


def frame_of(reference):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == reference)


def ids(reference, number="1"):
    frame = frame_of(reference)
    return frame["kls_id"], next(key for key, (pad, _) in frame["kls_pads"].items() if pad == number)


def pieces():
    """Every wire object by (footprint id, pad id, piece)."""
    return {(obj[wires.FOOTPRINT], obj[wires.PAD], obj[wires.PIECE]): obj
            for obj in state.board.collection.all_objects if obj.get(wires.FOOTPRINT) is not None}


def coordinates(obj):
    co = np.empty(len(obj.data.vertices) * 3, np.float64)
    obj.data.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


def built():
    """Each wire object's key, points (in its footprint's frame) and place in the world."""
    return {key: (obj[wires.KEY], coordinates(obj), np.array(obj.matrix_world)) for key, obj in pieces().items()}


SETTINGS = ("length_mm", "gauge", "insulation", "finish", "conductor", "colour", "direction", "twist_partner",
            "twists_per_cm", "added")


def settings():
    return {(item.board, item.footprint_id, item.pad_id): tuple(getattr(item, name) for name in SETTINGS)
            for item in bpy.context.scene.kileido_wires}


def same_wires(before, moved=()):
    """Every wire as `before`: its key, points and place. The `moved` footprints' wires
    the same in their frame to within float32 positions (a key rounds to 1 nm: it may differ);
    where they went is checked by the caller."""
    after = built()
    assert after.keys() == before.keys(), (sorted(set(before) ^ set(after)))
    for key, (wire_key, points, world) in before.items():
        if key[0] in moved:
            assert np.allclose(after[key][1], points, atol=1e-6), (key, np.abs(after[key][1] - points).max())
        else:
            assert after[key][0] == wire_key and np.array_equal(after[key][1], points), key
            assert np.allclose(after[key][2], world, atol=1e-9), key
    return after


def edit(data, footprint_id, shift=0, quarter=False, reference=None):
    """The dump's data with a footprint and its pads moved `shift` nm along X, turned a
    quarter (counter-clockwise in KiCad) about its place, or renumbered, as KiCad sends them."""
    data = json.loads(json.dumps(data))
    footprint = next(f for f in data["footprints"] if f["id"] == footprint_id)
    cx, cy = footprint["pos"]

    def moved(point):
        x, y = point[0] - cx, point[1] - cy
        if quarter:  # KiCad's Y points down: counter-clockwise on screen takes +X to -Y
            x, y = y, -x
        return [cx + x + shift, cy + y]

    footprint["pos"] = moved(footprint["pos"])
    footprint["rotation_rad"] += 0.5 * math.pi if quarter else 0.0
    if footprint["bbox_nm"]:
        x, y, w, h = footprint["bbox_nm"]
        corners = [moved(corner) for corner in ((x, y), (x + w, y + h))]
        footprint["bbox_nm"] = [min(c[0] for c in corners), min(c[1] for c in corners),
                                abs(corners[1][0] - corners[0][0]), abs(corners[1][1] - corners[0][1])]
    footprint["reference"] = reference or footprint["reference"]
    for pad in data["pads"]:
        if pad["footprint_id"] == footprint_id:
            pad["pos"] = moved(pad["pos"])
            pad["drill_angle_rad"] += 0.5 * math.pi if quarter else 0.0
            pad["polygons"] = {layer: [[[moved(point) for point in ring] for ring in poly] for poly in polys]
                               for layer, polys in pad["polygons"].items()}
    return data


def main():
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_keep_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings, cache or My parts
    kileido.register()
    parts.set_my_parts_folder(folder / "my-parts")
    models.load_glb = counted(models.load_glb)
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(data), board_path=str(BOARD_FILE))))
    wait(lambda: loads, "KiCad's models")
    j6 = frame_of("J6")["kls_id"]
    assert state.board.model_objects_by_fp.get(j6), "J6's header model bound"

    # Wires added to TP1 and J6's pads, J6's twisted and turned; settings changed on others
    wires.add(*ids("TP1"))
    wires.add(*ids("J6", "1"))
    wires.add(*ids("J6", "2"))
    wires.setting(*ids("J6", "1")).twist_with = "/".join(ids("J6", "2"))
    wires.setting(*ids("J6", "1")).direction = math.radians(90.0)
    wires.setting(*ids("J1", "1")).length_mm = 55.0
    wires.setting(*ids("J2")).direction = math.radians(-45.0)
    wires.setting(*ids("J4")).gauge = "AWG24"
    assert wires.last_pair(*ids("J6", "1")) is not None
    # J6 is DNP: with wires in its pads, its header is not drawn (DNP components on or off)
    assert scene.kileido_show_dnp and frame_of("J6").get(wires.WIRED_DNP) == 1
    header = [state.board.collection.all_objects[name] for name in state.board.model_objects_by_fp[j6]]
    assert header and all(obj.hide_get() and obj.hide_render for obj in header)
    before, kept = built(), settings()
    assert len(before) == 26, sorted(before)  # 13 wires: KiCad's wire footprints' 10, 3 added
    joints = solder.last_build("THT")["joints"]

    # KiCad's models exported and bound again (Reset cache): every wire as it was
    count = len(loads)
    kicad_cli.clear_cache()
    models.export_again()
    wait(lambda: len(loads) > count, "KiCad's models again")
    assert state.board.model_objects_by_fp.get(j6), "J6's header model bound again"
    same_wires(before)
    assert settings() == kept and solder.last_build("THT")["joints"] == joints
    parts.refresh(rebind=True)  # (as after an undo or a file opened)
    same_wires(before)

    # A library part in place of J6's header (its library made the Default), then KiCad's again
    parts.add_library(LIBRARY, str(make_library(folder)))
    parts.set_default(f"addon:{LIBRARY}")
    bpy.context.view_layer.update()
    assert j6 in state.board.swapped, f"J6 carries the library's header: {sorted(state.board.swapped)}"
    same_wires(before)
    assert settings() == kept
    parts.set_default(parts.KICAD)
    bpy.context.view_layer.update()
    assert j6 not in state.board.swapped
    same_wires(before)
    assert settings() == kept and solder.last_build("THT")["joints"] == joints

    # J6 moved 3 mm and turned a quarter in KiCad: its wires follow, built as they were; renumbered
    # J7: they take its name; nothing else changes
    for change in ({"shift": 3_000_000}, {"quarter": True}, {"reference": "J9"}):
        data = edit(data, j6, **change)
        start = {key: np.array(pieces()[key].matrix_world) for key in before if key[0] == j6}
        apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(data), board_path=str(BOARD_FILE))))
        bpy.context.view_layer.update()
        after = same_wires(before, moved=(j6,))
        frame = frame_by_id(j6)
        for key, world in start.items():  # each hangs from its footprint, as it did
            assert np.allclose(np.array(pieces()[key].matrix_basis), np.identity(4)), key
            assert np.allclose(after[key][2], np.array(frame.matrix_world), atol=1e-9), key
        if "shift" in change:
            for key, world in start.items():
                assert np.allclose(after[key][2][:3, 3] - world[:3, 3], (3 * MM, 0.0, 0.0), atol=1e-7), key
        if "quarter" in change:
            for key, world in start.items():
                turn = after[key][2][:3, :3] @ world[:3, :3].T
                assert np.allclose(turn, ((0.0, -1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)), atol=1e-6), turn
        assert settings() == kept and solder.last_build("THT")["joints"] == joints, change
        assert wires.last_pair(j6, ids(frame["kls_reference"], "1")[1]) is not None, change
    assert {obj.name for key, obj in pieces().items() if key[0] == j6} == {
        f"J9 · wire {number} {piece}" for number in "12" for piece in ("conductor", "jacket")}
    assert [label for label, _ in wires.listing() if label.startswith("J9 ")] == ["J9 pad 1 · +12V", "J9 pad 2 · RTN"]
    # J6's wires off again: its header drawn again
    for number in ("1", "2"):
        wires.remove(*ids("J9", number))
    assert frame_of("J9").get(wires.WIRED_DNP) == 0
    assert all(not state.board.collection.all_objects[name].hide_get() for name in state.board.model_objects_by_fp[j6])
    print("KLS_WIRE_KEEP_OK")
    kileido.unregister()


main()
