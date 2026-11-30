"""Headless Blender checks of wire library cables (wire_libraries.py "cables", wires.py
Cable): a library's 2-core cable model picked for J1 (SolderWire 1x02: two pads, two wires).
The model is placed where the first core's Length ends, along the wires' way on, its +Z up;
each wire takes the cable's core size and runs into its core's attach point, on along its +Y;
the model's core objects take their wires' colours, its Geometry Nodes "Length" the cable's
length (one for the footprint). Part of the wires: never cut, faded with Transparent
jackets, no solder. A footprint whose wires are not as many as the cable's cores, a model
without a core's attach point, the library gone, Cable None: single wires again.

blender --background --factory-startup --python tests/blender/run_wire_cables.py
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
from kileido import (apply, focus, kicad_cli, nodes, pick, shading, solder, state,  # noqa: E402
                     wire_libraries, wire_paths, wires)
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test cables"
CABLE = f"addon:{LIBRARY}|2-core test"
THREE, NO_ATTACH = f"addon:{LIBRARY}|3-core test", f"addon:{LIBRARY}|No attach"
CORE, PITCH, STUB, LENGTH = 2.1e-3, 2.1e-3, 6e-3, 150e-3  # the model: cores 2.1 mm side by side, stubs 6 mm


def tube(name, radius, start, end, x=0.0, sides=16):
    """A closed tube along Y from `start` to `end` (m), at `x`."""
    angles = 2 * math.pi * np.arange(sides) / sides
    ring = [(x + radius * math.cos(a), radius * math.sin(a)) for a in angles]
    vertices = [(rx, start, rz) for rx, rz in ring] + [(rx, end, rz) for rx, rz in ring]
    faces = [(i, (i + 1) % sides, sides + (i + 1) % sides, sides + i) for i in range(sides)]
    faces += [tuple(range(sides - 1, -1, -1)), tuple(sides + i for i in range(sides))]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    return bpy.data.objects.new(name, mesh)


def length_group():
    """A Geometry Nodes group with a "Length" input (its geometry passed through)."""
    group = bpy.data.node_groups.new("Test sheath", "GeometryNodeTree")
    group.is_modifier = True
    group.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    group.interface.new_socket(name="Length", in_out="INPUT", socket_type="NodeSocketFloat")
    group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    source, sink = group.nodes.new("NodeGroupInput"), group.nodes.new("NodeGroupOutput")
    group.links.new(source.outputs[0], sink.inputs[0])
    return group


def model(name, attaches, group):
    """A cable model: its sheath (a case, its Length from Geometry Nodes), two core stubs
    (CORE: their wires' colours) and an attach Empty for each of `attaches`."""
    collection = bpy.data.collections.new(name)
    sheath = tube(f"{name} sheath", 2.8e-3, 0.0, 10e-3)
    sheath["kls_role"] = "case"
    sheath.modifiers.new("Sheath", "NODES").node_group = group
    collection.objects.link(sheath)
    for core in (1, 2):
        x = (core - 1.5) * PITCH
        stub = tube(f"{name} core {core}", CORE / 2, -STUB, 3e-3, x=x)
        stub[wire_libraries.CORE], stub["kls_role"] = core, "jacket"
        collection.objects.link(stub)
        if core in attaches:
            attach = bpy.data.objects.new(f"{name} attach {core}", None)
            attach.location = (x, 0.0, 0.0)  # (at the mouth: its wire runs on through the cable from there)
            attach[wire_libraries.ATTACH] = core
            collection.objects.link(attach)
    material = bpy.data.materials.new(f"{name} PVC")
    material.use_nodes = True
    for obj in collection.objects:
        if obj.type == "MESH":
            obj.data.materials.append(material)
    return collection


def make_library(path):
    group = length_group()
    whole, short = model("Cable_2C_test", (1, 2), group), model("Cable_no_attach", (1,), group)
    index = bpy.data.texts.new(wire_libraries.INDEX)
    entry = {"cores": 2, "conductor": 0.9, "outside": 2.1, "length": 150.0}
    index.write(json.dumps({"cables": [
        {"name": "2-core test", "collection": whole.name, **entry},
        {"name": "3-core test", "collection": whole.name, **entry, "cores": 3},
        {"name": "No attach", "collection": short.name, **entry},
        {"name": "Broken", "collection": "Not in the file", **entry}]}))  # passed over
    bpy.data.libraries.write(str(path), {whole, short, index}, fake_user=True)
    bpy.data.texts.remove(index)
    for collection in (whole, short):
        for obj in tuple(collection.objects):
            data = obj.data
            bpy.data.objects.remove(obj)
            if data is not None:
                bpy.data.meshes.remove(data)
        bpy.data.collections.remove(collection)
    bpy.data.node_groups.remove(group)
    for material in [material for material in bpy.data.materials if material.name.endswith(" PVC")]:
        bpy.data.materials.remove(material)
    return path


def pieces():
    """The wires' pieces (their paths left out: curves, not what is drawn)."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None and obj[wires.PIECE] not in (wire_paths.PATH, wire_paths.ROUTE):
            key = (obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])
            found.setdefault(key, []).append(obj)
    return found


def setting(reference, number="1"):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def coordinates(obj):
    """What the object draws (its modifiers': a wire's sweep along its path), in its footprint's frame."""
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    evaluated.to_mesh_clear()
    return co.reshape(-1, 3)


def centres(obj):
    """A drawn wire's rings' middles in its footprint's frame."""
    return coordinates(obj).reshape(-1, wires.SIDES, 3).mean(axis=1)


def across(obj):
    ring = coordinates(obj)[:wires.SIDES]
    return float(np.linalg.norm(ring - ring.mean(axis=0), axis=1).max() * 2)


def length_input(obj):
    modifier = next(modifier for modifier in obj.modifiers if modifier.type == "NODES")
    socket = next(item for item in modifier.node_group.interface.items_tree
                  if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name == "Length")
    return nodes.modifier_value(modifier, socket.identifier)


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_cables_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(
        json.loads(FIXTURE.read_text(encoding="utf-8"))))))
    joints = solder.last_build("THT")["joints"]
    single = {key: [coordinates(obj) for obj in objs] for key, objs in pieces().items() if key[0] == "J1"}

    # The library's cables (one naming no collection passed over); Cable None to start
    library = make_library(folder / "cables.blend")
    wire_libraries.add_library(LIBRARY, str(library))
    assert wire_libraries.API_VERSION >= 3
    assert [(key, name) for key, name, _, _ in wire_libraries.cables()] == [
        (CABLE, "2-core test"), (THREE, "3-core test"), (NO_ATTACH, "No attach")]
    assert setting("J1").cable == "NO_CABLE" and [entry[1] for entry in wires._cable_entries()] == [
        "None", f"2-core test · {LIBRARY}", f"3-core test · {LIBRARY}", f"No attach · {LIBRARY}"]

    # Picked on J1's pad 2: both of J1's wires take it, its cores in their pads' order
    length = setting("J1", "1").length_mm
    setting("J1", "1").colour, setting("J1", "2").colour = "BLUE", "ORANGE"
    setting("J1", "1").length_mm = 70.0  # the first core's Length: where the cable starts
    setting("J1", "2").cable = CABLE
    assert setting("J1", "1").cable_key == setting("J1", "2").cable_key == CABLE
    assert wires.cabled(setting("J1", "1")) and wires.cabled(setting("J1", "2"))
    assert wires.cable_note(setting("J1")).startswith("A core of cable “2-core test”")
    found = pieces()
    placed = found[("J1", "1", wires.MODEL)]  # the model: pieces of the first core's wire, its Empties not placed
    assert ("J1", "2", wires.MODEL) not in found
    assert sorted(obj.get(wire_libraries.CORE, 0) for obj in placed) == [0, 1, 2], [obj.name for obj in placed]
    sheath = next(obj for obj in placed if obj.get(wire_libraries.CORE) is None)
    place = np.array(sheath.matrix_basis)  # the model's place in J1's frame (the sheath sits at its origin)
    assert all(obj.parent == sheath.parent == found[("J1", "1", "jacket")][0].parent for obj in placed)
    # each core's object its wire's colour (linear), for its material to read
    for obj in placed:
        if obj.get(wire_libraries.CORE) is not None:
            name = ("blue", "orange")[obj[wire_libraries.CORE] - 1]
            expected = (*shading.srgb_to_linear(wires._jacket_srgb(name)), 1.0)
            assert np.allclose(obj[wire_libraries.COLOUR_ATTRIBUTE], expected, atol=1e-5), (obj.name, name)
    # its Length the cable's own to start with
    assert math.isclose(length_input(sheath), LENGTH, rel_tol=1e-6)
    # its +Y the wires' way on (along the board), turned about it so each core's attach point
    # lies on its wire's side: J1's pads side by side across, so its +Z up or down
    ahead = place[:3, 1]
    assert abs(float(ahead[2])) < 1e-6 and abs(abs(float(place[2, 2])) - 1.0) < 1e-6, place[:3, :3]
    # each wire the cable's core size, through its core's attach point at the mouth and on through
    # the cable along +Y, one tube, to just short of its far end (the board wires are its cores)
    for core, number in ((1, "1"), (2, "2")):
        jacket = found[("J1", number, "jacket")][0]
        assert math.isclose(across(jacket), CORE, rel_tol=0.02), (number, across(jacket))
        line = centres(jacket)
        attach = place @ np.array(((core - 1.5) * PITCH, 0.0, 0.0, 1.0))
        assert np.linalg.norm(line - attach[:3], axis=1).min() < 1e-6, (number, attach[:3])
        far = attach[:3] + ahead * (LENGTH - wires.CORE_SHORT_M)
        assert np.allclose(line[-1], far, atol=1e-6), (number, line[-1], far)
        last = (line[-1] - line[-2]) / np.linalg.norm(line[-1] - line[-2])
        assert float(last @ ahead) > 0.999, (number, last, ahead)
        # its conductor through the attach point, on wire_paths.STUB_M past the jacket's end (its cut end)
        conductor = centres(found[("J1", number, "conductor")][0])
        assert np.linalg.norm(conductor - attach[:3], axis=1).min() < 1e-6, (number, conductor[-2:], attach[:3])
        assert math.isclose(np.linalg.norm(conductor[-1] - far), wire_paths.STUB_M, rel_tol=0.01)
    # the two wires never through each other on their way in (they touch at the mouth)
    first, second = (centres(found[("J1", number, "jacket")][0]) for number in "12")
    apart = np.linalg.norm(first[:, None, :] - second[None, :, :], axis=2).min()
    assert apart > 0.99 * CORE, apart
    assert solder.last_build("THT")["joints"] == joints  # the model holds no joint

    # Longer: the model moves on with the first core's Length, along the wires' way on
    setting("J1", "1").length_mm = 80.0
    moved = np.array(next(obj for obj in pieces()[("J1", "1", wires.MODEL)]
                          if obj.get(wire_libraries.CORE) is None).matrix_basis)
    assert np.allclose(moved[:3, 3] - place[:3, 3], ahead * 10e-3, atol=1e-6), moved[:3, 3] - place[:3, 3]
    # Cable length: one for the footprint (set on either wire), the model's Length
    setting("J1", "2").cable_length_mm = 60.0
    assert setting("J1", "1").cable_length_mm == 60.0
    sheath = next(obj for obj in pieces()[("J1", "1", wires.MODEL)] if obj.get(wire_libraries.CORE) is None)
    assert math.isclose(length_input(sheath), 60e-3, rel_tol=1e-6)

    # Part of the wires: never cut; Transparent jackets fades its sheath (a case) and its cores
    # (jackets); a click on it selects the whole wire
    placed = pieces()[("J1", "1", wires.MODEL)]
    assert all(tuple(obj[focus.FOCUS]) == (0.0, 0.0, 1.0) for obj in placed)
    scene.kileido_wires_see_through = True
    assert all(tuple(obj[focus.FOCUS]) == (0.0, 1.0, 1.0) for obj in placed)
    scene.kileido_wires_see_through = False
    assert all(tuple(obj[focus.FOCUS]) == (0.0, 0.0, 1.0) for obj in placed)
    pad = sheath[wires.PAD]
    assert pick._item(sheath, sheath.matrix_world.translation) == (pad, True)
    pick.select_part(bpy.context, pad, sheath)
    found = pieces()
    assert set(bpy.context.selected_objects) >= {*found[("J1", "1", "conductor")], *found[("J1", "1", "jacket")],
                                                 *found[("J1", "1", wires.MODEL)]}

    # J2 has one wire: the 2-core cable drawn all the same, its wire core 1, core 2 without one
    # (grey: the cable gives no colours)
    setting("J2").cable = CABLE
    assert wires.cabled(setting("J2")) and wires.cable_note(setting("J2")).startswith("A core of cable")
    placed = pieces()[("J2", "1", wires.MODEL)]
    spare = next(obj for obj in placed if obj.get(wire_libraries.CORE) == 2)
    grey = (*shading.srgb_to_linear(wires._jacket_srgb("grey")), 1.0)
    assert np.allclose(spare[wire_libraries.COLOUR_ATTRIBUTE], grey, atol=1e-5)
    setting("J2").cable = "NO_CABLE"
    assert ("J2", "1", wires.MODEL) not in pieces()
    # J1 with a 3-core cable whose model marks no attach point for core 3, or one without core 2's:
    # single wires, said so
    setting("J1").cable = THREE
    assert wires.cable_note(setting("J1")).endswith("its model marks no attach point for core 3: single wires")
    assert ("J1", "1", wires.MODEL) not in pieces() and not wires.cabled(setting("J1"))
    setting("J1").cable = NO_ATTACH
    assert wires.cable_note(setting("J1")).endswith("its model marks no attach point for core 2: single wires")
    assert ("J1", "1", wires.MODEL) not in pieces()
    setting("J1").cable = CABLE
    assert len(pieces()[("J1", "1", wires.MODEL)]) == 3

    # The library gone: single wires, said so, the cable kept; the appended model gone with
    # the last wire that had it; back, the cable again
    wire_libraries.remove_library(LIBRARY)
    assert ("J1", "1", wires.MODEL) not in pieces() and setting("J1").cable_key == CABLE
    assert wires.cable_note(setting("J1")).endswith("is not installed: single wires")
    assert not any(wire_libraries.END in collection for collection in bpy.data.collections)
    wire_libraries.add_library(LIBRARY, str(library))
    assert len(pieces()[("J1", "1", wires.MODEL)]) == 3 and wires.cabled(setting("J1"))

    # Cable None (on either wire, both take it): J1's wires as they were before
    setting("J1", "1").cable = "NO_CABLE"
    setting("J1", "1").length_mm = length
    setting("J1", "1").colour = setting("J1", "2").colour = "NET"
    assert not setting("J1", "2").cable_key and ("J1", "1", wires.MODEL) not in pieces()
    after = {key: [coordinates(obj) for obj in objs] for key, objs in pieces().items() if key[0] == "J1"}
    assert after.keys() == single.keys(), (after.keys(), single.keys())
    assert all(len(after[key]) == len(single[key]) and all(np.allclose(a, b) for a, b in zip(after[key], single[key]))
               for key in single)
    assert solder.last_build("THT")["joints"] == joints
    print("KLS_WIRE_CABLES_OK")
    kileido.unregister()


main()
