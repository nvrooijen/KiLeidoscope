"""Headless Blender checks of wire end items (wire_libraries.py "ends", wires.py End): a
library's ferrule placed on a wire's far end, its origin where the wire's Length ends, turned
to the wire's way on; the conductor running on into it, the jacket stopping where its entry
says; following Length; a note where it does not take the wire's conductor; Cut again; its
library gone and back; one with its wire for Transparent jackets, a click and the solder.

blender --background --factory-startup --python tests/blender/run_wire_ends.py
"""

import json
import math
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, focus, kicad_cli, pick, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test ends"
FERRULE = f"addon:{LIBRARY}|Ferrule 0.5"
STRIP, JACKET = 8e-3, -0.5e-3  # the ferrule's entry: the conductor 8 mm into it, the jacket stopping 0.5 mm short


def tube(name, radius, start, end, sides=16):
    """A closed tube along Y from `start` to `end` (m)."""
    angles = 2 * math.pi * np.arange(sides) / sides
    ring = [(radius * math.cos(a), 0.0, radius * math.sin(a)) for a in angles]
    vertices = [(x, start, z) for x, _, z in ring] + [(x, end, z) for x, _, z in ring]
    faces = [(i, (i + 1) % sides, sides + (i + 1) % sides, sides + i) for i in range(sides)]
    faces += [tuple(range(sides - 1, -1, -1)), tuple(sides + i for i in range(sides))]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    return bpy.data.objects.new(name, mesh)


def make_library(path):
    """A library with one end item: a ferrule, its metal sleeve along +Y from the origin, its
    plastic collar (a case) before it."""
    collection = bpy.data.collections.new("Ferrule_0p5")
    sleeve, collar = tube("Ferrule sleeve", 0.7e-3, 0.0, 8e-3), tube("Ferrule collar", 1.4e-3, -2e-3, 0.0)
    sleeve["kls_role"], collar["kls_role"] = "contacts", "case"
    for obj in (sleeve, collar):
        material = bpy.data.materials.new(f"{obj.name} material")
        material.use_nodes = True
        obj.data.materials.append(material)
        collection.objects.link(obj)
    index = bpy.data.texts.new(wire_libraries.INDEX)
    index.write(json.dumps({"ends": [{"name": "Ferrule 0.5", "collection": collection.name, "strip": 8.0,
                                      "jacket": -0.5, "conductor": [0.6, 1.0]},
                                     {"name": "Broken", "collection": "Not in the file"}]}))
    bpy.data.libraries.write(str(path), {collection, index}, fake_user=True)
    bpy.data.texts.remove(index)
    for obj in (sleeve, collar):
        bpy.data.materials.remove(obj.data.materials[0])
        mesh = obj.data
        bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(mesh)
    bpy.data.collections.remove(collection)
    return path


def pieces():
    """The board's wires' objects by (reference, pad number, piece), their paths left out."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None and obj.get(wires.PIECE) != wire_paths.PATH:
            key = (obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])
            found.setdefault(key, []).append(obj)
    return found


def setting(reference, number="1"):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def drawn(obj):
    """`obj`'s vertices as drawn (its modifiers applied: a wire's path sweep, an end item's
    placing along it), in its own coordinates."""
    shown = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = shown.to_mesh()
    try:
        co = np.empty(len(mesh.vertices) * 3, np.float64)
        mesh.vertices.foreach_get("co", co)
    finally:
        shown.to_mesh_clear()
    return co.reshape(-1, 3)


def centres(obj):
    """A wire's drawn tube's rings' middles in its footprint's frame (a jacket swept along its
    path is solid: one wall)."""
    co = drawn(obj)
    assert len(co) % wires.SIDES == 0, (obj.name, len(co))
    return co.reshape(-1, wires.SIDES, 3).mean(axis=1)


def place(obj):
    """An end item's object's origin and +Y in its footprint's frame, as drawn: its drawn
    vertices fitted to its own mesh's (a wire along a path: placed by its modifier, its
    matrix_basis identity; a twisted pair's: by its matrix_basis)."""
    local = np.empty(len(obj.data.vertices) * 3, np.float64)
    obj.data.vertices.foreach_get("co", local)
    local = local.reshape(-1, 3)
    basis = np.array(obj.matrix_basis)
    shown = drawn(obj) @ basis[:3, :3].T + basis[:3, 3]
    fit, *_ = np.linalg.lstsq(np.column_stack((local, np.ones(len(local)))), shown, rcond=None)
    assert np.allclose(np.column_stack((local, np.ones(len(local)))) @ fit, shown, atol=1e-8), obj.name  # moved whole
    return fit[3], fit[1]


def through_length(line):
    """A through wire's Length along its conductor's centre line `line`, from the board's face."""
    return float(np.linalg.norm(np.diff(line, axis=0), axis=1).sum() - (line[1, 2] - line[0, 2]) + line[1, 2])


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_ends_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(
        json.loads(FIXTURE.read_text(encoding="utf-8"))))))
    joints = solder.last_build("THT")["joints"]

    # No library: End is Cut only; a library's end items listed (one naming no collection passed over)
    assert [entry[1] for entry in wires._end_entries()] == ["Cut"] and setting("J2").end == "CUT"
    library = make_library(folder / "ends.blend")
    wire_libraries.add_library(LIBRARY, str(library))
    assert wire_libraries.API_VERSION >= 2
    assert [(key, name) for key, name, _, _ in wire_libraries.ends()] == [(FERRULE, "Ferrule 0.5")]
    assert [entry[1] for entry in wires._end_entries()] == ["Cut", f"Ferrule 0.5 · {LIBRARY}"]

    # J2's wire ends in the ferrule: its two objects on J2's frame, the wire's pieces, their roles kept
    setting("J2").end = FERRULE
    found = pieces()
    ends = found[("J2", "1", "end")]
    assert sorted(obj.get("kls_role") for obj in ends) == ["case", "contacts"], [obj.name for obj in ends]
    frame = ends[0].parent
    assert all(obj.parent == frame and obj[wires.PAD] == found[("J2", "1", "conductor")][0][wires.PAD] for obj in ends)
    # its origin where Length ends, its Y the wire's way on there; the conductor 8 mm on into it,
    # the jacket stopping 0.5 mm short of it; Length as set, to the origin
    line = centres(found[("J2", "1", "conductor")][0])
    at, tip = line[-2], line[-1]
    ahead = (tip - at) / np.linalg.norm(tip - at)
    assert math.isclose(float(np.linalg.norm(tip - at)), STRIP, rel_tol=1e-6)
    for obj in ends:
        origin, y = place(obj)
        assert np.allclose(origin, at, atol=1e-9), (obj.name, origin, at)
        assert np.allclose(y, ahead, atol=1e-6), (obj.name, y, ahead)
    jacket = centres(found[("J2", "1", "jacket")][0])
    assert np.allclose(jacket[-1], at + ahead * JACKET, atol=1e-7), (jacket[-1], at + ahead * JACKET)
    assert math.isclose(through_length(line[:-1]), setting("J2").length_mm * 1e-3, rel_tol=0.005)
    assert wires.end_note(setting("J2")) is None  # a 0.9 mm conductor: the ferrule takes 0.6 to 1.0 mm
    assert solder.last_build("THT")["joints"] == joints  # the ferrule holds no joint
    # the next update keeps it all: the ferrule's copies carry the wire's key (nothing built again)
    kept = {obj.name: obj.as_pointer() for obj in (*found[("J2", "1", "conductor")], *ends)}
    calls, invalidate = [], solder.invalidate
    solder.invalidate = lambda *args, **kwargs: calls.append(1)
    try:
        wire_libraries.refresh_all()
    finally:
        solder.invalidate = invalidate
    again = pieces()
    assert not calls and {obj.name: obj.as_pointer() for obj in (*again[("J2", "1", "conductor")],
                                                                 *again[("J2", "1", "end")])} == kept
    assert all(obj[wires.KEY] == again[("J2", "1", "conductor")][0][wires.KEY] for obj in again[("J2", "1", "end")])

    # Longer: the ferrule moves on with the wire's end
    setting("J2").length_mm += 10.0
    found = pieces()
    line = centres(found[("J2", "1", "conductor")][0])
    assert np.allclose(place(found[("J2", "1", "end")][0])[0], line[-2], atol=1e-9)
    assert math.isclose(through_length(line[:-1]), setting("J2").length_mm * 1e-3, rel_tol=0.005)

    # A conductor it does not take: said so (16 AWG solid, 1.29 mm)
    setting("J2").gauge = "AWG16"
    assert wires.end_note(setting("J2")).endswith("takes 0.60 to 1.00 mm conductors; this wire's is 1.29 mm")
    setting("J2").gauge = "FOOTPRINT"

    # One with its wire: Transparent jackets fades its case; a click on it selects the whole wire
    found = pieces()
    collar = next(obj for obj in found[("J2", "1", "end")] if obj.get("kls_role") == "case")
    sleeve = next(obj for obj in found[("J2", "1", "end")] if obj.get("kls_role") == "contacts")
    scene.kileido_wires_see_through = True
    assert tuple(collar[focus.FOCUS]) == (0.0, 1.0, 1.0) and tuple(sleeve[focus.FOCUS]) == (0.0, 0.0, 1.0)
    scene.kileido_wires_see_through = False
    assert tuple(collar[focus.FOCUS]) == (0.0, 0.0, 1.0)
    assert all(focus.STEADY_NODE in slot.material.node_tree.nodes for slot in collar.material_slots)
    pad = collar[wires.PAD]
    assert pick._item(collar, collar.matrix_world.translation) == (pad, True)
    pick.select_part(bpy.context, pad, collar)
    path = wire_paths.find(collar[wires.FOOTPRINT], pad)  # (the wire's path too, as a click on the wire selects it)
    assert path is not None
    assert set(bpy.context.selected_objects) == {*found[("J2", "1", "conductor")], *found[("J2", "1", "jacket")],
                                                  path, collar, sleeve}, [obj.name for obj in bpy.context.selected_objects]

    # J1's twisted pair, each wire with a ferrule on its own end
    for number in ("1", "2"):
        setting("J1", number).end = FERRULE
    found = pieces()
    assert len(found[("J1", "1", "end")]) == 2 and len(found[("J1", "2", "end")]) == 2
    assert wires.last_pair(*(setting("J1").footprint_id, setting("J1").pad_id)) is not None
    for number in ("1", "2"):
        line = centres(found[("J1", number, "conductor")][0])
        assert np.allclose(place(found[("J1", number, "end")][0])[0], line[-2], atol=1e-9)

    # The library gone: the wires end cut, said so; their End kept, the ferrules back with it;
    # the appended ferrule gone with the last wire that had it
    wire_libraries.remove_library(LIBRARY)
    found = pieces()
    assert not any(key[2] == "end" for key in found)
    assert wires.end_note(setting("J2")).endswith("is not installed: the wire ends cut")
    assert setting("J2").end_key == FERRULE
    assert not any(wire_libraries.END in collection for collection in bpy.data.collections)
    wire_libraries.add_library(LIBRARY, str(library))
    assert len(pieces()[("J2", "1", "end")]) == 2 and wires.end_note(setting("J2")) is None

    # Cut again: no ferrule, the jacket to the wire's end, its conductor's cut end just past it
    setting("J2").end = "CUT"
    found = pieces()
    assert ("J2", "1", "end") not in found
    line = centres(found[("J2", "1", "conductor")][0])
    jacket = centres(found[("J2", "1", "jacket")][0])
    assert np.allclose(jacket[-1], line[-2], atol=1e-9), (jacket[-1], line[-2])
    assert math.isclose(float(np.linalg.norm(line[-1] - line[-2])), wire_paths.STUB_M, rel_tol=1e-4)
    assert solder.last_build("THT")["joints"] == joints
    print("KLS_WIRE_ENDS_OK")
    kileido.unregister()


main()
