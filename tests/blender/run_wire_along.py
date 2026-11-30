"""Headless Blender checks of a cable's path and along items (wire_paths.py, wire_libraries.py
API 4): J1's cable gets a path from its mouth, its model's Geometry Nodes "Path" set to it
and "Length" its length; Cable length typed stretches it, the path shaped sets Cable length.
A library's along item (a sleeve) sits Along at along J2's path, turned with it, and follows
the path as it is shaped; on the cable's path too. Along None: no along item. The solder
unchanged throughout.

blender --background --factory-startup --python tests/blender/run_wire_along.py
"""

import json
import math
import os
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, kicad_cli, nodes, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test along"
SLEEVE, CABLE = f"addon:{LIBRARY}|Test sleeve", f"addon:{LIBRARY}|2-core test"
HALF = 10e-3  # the sleeve's half length


def tube(name, radius, start, end, x=0.0, sides=16):
    angles = 2 * math.pi * np.arange(sides) / sides
    ring = [(x + radius * math.cos(a), radius * math.sin(a)) for a in angles]
    vertices = [(rx, start, rz) for rx, rz in ring] + [(rx, end, rz) for rx, rz in ring]
    faces = [(i, (i + 1) % sides, sides + (i + 1) % sides, sides + i) for i in range(sides)]
    faces += [tuple(range(sides - 1, -1, -1)), tuple(sides + i for i in range(sides))]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    return bpy.data.objects.new(name, mesh)


def make_library(path):
    """A sleeve (along item) and a 2-core cable model whose sheath reads Path and Length."""
    sleeve_collection = bpy.data.collections.new("Sleeve")
    sleeve = tube("Test sleeve", 6e-3, -HALF, HALF)
    sleeve["kls_role"] = "cover"
    sleeve_collection.objects.link(sleeve)
    group = bpy.data.node_groups.new("Test cable sheath", "GeometryNodeTree")
    group.is_modifier = True
    for name, kind in (("Geometry", "NodeSocketGeometry"), ("Length", "NodeSocketFloat"),
                       ("Path", "NodeSocketObject")):
        group.interface.new_socket(name=name, in_out="INPUT", socket_type=kind)
    group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    group.links.new(group.nodes.new("NodeGroupInput").outputs[0], group.nodes.new("NodeGroupOutput").inputs[0])
    model = bpy.data.collections.new("Cable_2C_test")
    sheath = tube("Test cable sheath", 2.8e-3, 0.0, 10e-3)
    sheath["kls_role"] = "case"
    sheath.modifiers.new("Sheath", "NODES").node_group = group
    model.objects.link(sheath)
    for core in (1, 2):
        attach = bpy.data.objects.new(f"attach {core}", None)
        attach.location = ((core - 1.5) * 2.1e-3, 1e-3, 0.0)
        attach[wire_libraries.ATTACH] = core
        model.objects.link(attach)
    index = bpy.data.texts.new(wire_libraries.INDEX)
    index.write(json.dumps({
        "along": [{"name": "Test sleeve", "collection": "Sleeve", "fits": [1.0, 7.0]}],
        "cables": [{"name": "2-core test", "collection": "Cable_2C_test", "cores": 2, "conductor": 0.9,
                    "outside": 2.1, "length": 120.0}]}))
    bpy.data.libraries.write(str(path), {sleeve_collection, model, index}, fake_user=True)
    bpy.data.texts.remove(index)
    return path


def pieces():
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None and not obj.get(wire_paths.PARKED):
            key = (obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])
            found.setdefault(key, []).append(obj)
    return found


def setting(reference, number="1"):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def drawn(obj):
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    evaluated.to_mesh_clear()
    return co.reshape(-1, 3)


def on_path(path, distance):
    """The path's point `distance` along it and its way on there (the footprint's frame)."""
    points = [(path.matrix_basis @ point.co, path.matrix_basis @ point.handle_left, path.matrix_basis @ point.handle_right)
              for point in path.data.splines[0].bezier_points]
    t = np.linspace(0.0, 1.0, 2001)[:, None]
    line = []
    for (a, _, out), (b, into, _) in zip(points, points[1:]):
        a, out, into, b = (np.array(vector) for vector in (a, out, into, b))
        line.append((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * out + 3 * (1 - t) * t ** 2 * into + t ** 3 * b)
    line = np.vstack(line)
    run = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))))
    index = min(int(np.searchsorted(run, distance)), len(line) - 2)
    ahead = line[index + 1] - line[index]
    return line[index], ahead / np.linalg.norm(ahead)


def input_value(obj, name):
    modifier = next(modifier for modifier in obj.modifiers if modifier.type == "NODES")
    socket = next(item for item in modifier.node_group.interface.items_tree
                  if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name == name)
    return nodes.modifier_value(modifier, socket.identifier)


def check_sleeve(objs, path, distance):
    """The sleeve's middle where the path is `distance` along, along the way on there, its own length kept."""
    co = drawn(objs[0])
    middle = co.mean(axis=0)
    point, ahead = on_path(path, distance)
    assert np.linalg.norm(middle - point) < 0.4e-3, (middle, point)
    axis = np.linalg.svd(co - middle)[2][0]  # its longest way: along the path
    assert abs(float(axis @ ahead)) > 0.99, (axis, ahead)
    assert math.isclose(float(np.ptp((co - middle) @ axis)), 2 * HALF, rel_tol=0.01)  # rigid: its own length


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_along_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(
        json.loads(FIXTURE.read_text(encoding="utf-8"))))))
    joints = solder.last_build("THT")["joints"]
    wire_libraries.add_library(LIBRARY, str(make_library(folder / "along.blend")))
    assert wire_libraries.API_VERSION >= 4
    assert [(key, name) for key, name, _, _ in wire_libraries.along_items()] == [(SLEEVE, "Test sleeve")]
    j2 = setting("J2")
    j2.length_mm = 80.0
    assert wires.along_rows(j2) == (("along", "Along"), ("along_mm", "Along at (mm)"))
    assert [entry[1] for entry in wires._along_entries()] == ["None", f"Test sleeve · {LIBRARY}"]

    # J2's sleeve 20 mm along its path, turned with it
    j2.along = SLEEVE
    j2.along_mm = 20.0
    path = wire_paths.find(j2.footprint_id, j2.pad_id)
    sleeve = pieces()[("J2", "1", wires.ALONG)]
    assert len(sleeve) == 1 and sleeve[0].get("kls_role") == "cover"
    check_sleeve(sleeve, path, 20e-3)
    # the path shaped: the sleeve follows; further along: it moves on
    point = path.data.splines[0].bezier_points[-1]
    move = Vector((10e-3, 0.0, -6e-3))
    point.co, point.handle_left, point.handle_right = point.co + move, point.handle_left + move, point.handle_right + move
    path.data.update_tag()
    check_sleeve(sleeve, path, 20e-3)
    j2.along_mm = 35.0
    check_sleeve(pieces()[("J2", "1", wires.ALONG)], path, 35e-3)
    assert solder.last_build("THT")["joints"] == joints

    # J1's cable: a path from its mouth; the model's Path and Length set; Cable length typed
    # stretches it, the path shaped sets Cable length
    one = setting("J1", "1")
    one.cable = CABLE
    route = wire_paths.find(one.footprint_id, one.pad_id, wire_paths.ROUTE)
    assert route.get(wire_paths.MOUTH) is not None  # (from the start: its first drag moves the mouth)
    # its first core's Length places it; the second's places nothing (the Wires column shows it fixed)
    assert wires.length_fixed(setting("J1", "1")) is None and wires.length_fixed(setting("J1", "2"))
    way_in = wire_paths.find(one.footprint_id, one.pad_id)  # (its first core's own path, into the model)
    assert route is not None and way_in is not None and way_in != route and not way_in.get(wire_paths.PARKED)
    sheath = next(obj for obj in pieces()[("J1", "1", wires.MODEL)] if obj.modifiers)
    assert input_value(sheath, "Path") == route
    assert math.isclose(input_value(sheath, "Length"), 120e-3, rel_tol=1e-6)
    start = np.array(route.data.splines[0].bezier_points[0].co)
    assert np.allclose(start, np.array(sheath.matrix_basis)[:3, 3], atol=1e-9)  # it starts at the mouth
    one.cable_length_mm = 90.0
    assert math.isclose(wire_paths.length_of(route), 90e-3, rel_tol=1e-6)
    sheath = next(obj for obj in pieces()[("J1", "1", wires.MODEL)] if obj.modifiers)  # (placed again)
    assert math.isclose(input_value(sheath, "Length"), 90e-3, rel_tol=1e-6) and input_value(sheath, "Path") == route
    point = route.data.splines[0].bezier_points[-1]
    move = Vector((-15e-3, 0.0, 10e-3))
    point.co, point.handle_left, point.handle_right = point.co + move, point.handle_left + move, point.handle_right + move
    route.data.update_tag()
    wire_paths._sync()
    assert math.isclose(setting("J1", "2").cable_length_mm * 1e-3, wire_paths.length_of(route), rel_tol=1e-6)
    # its start dragged (by hand): the mouth goes there, its cores routed into it again, the first
    # core's Length to it
    way_in = wire_paths.find(one.footprint_id, one.pad_id)
    end_before = np.array(way_in.data.splines[0].bezier_points[-1].co)
    length_before = setting("J1", "1").length_mm
    point = route.data.splines[0].bezier_points[0]
    shift = Vector((4e-3, -3e-3, 5e-3))
    point.co, point.handle_left, point.handle_right = (point.co + shift, point.handle_left + shift,
                                                       point.handle_right + shift)
    route.data.update_tag()
    wire_paths._sync()
    start, heading = wire_paths.start_of(route)
    sheath = next(obj for obj in pieces()[("J1", "1", wires.MODEL)] if obj.modifiers)
    assert np.allclose(np.array(sheath.matrix_basis)[:3, 3], start, atol=1e-7), (sheath.matrix_basis, start)
    assert np.allclose(np.array(sheath.matrix_basis)[:3, 1], heading, atol=1e-6)
    way_in = wire_paths.find(one.footprint_id, one.pad_id)
    end_after = np.array(way_in.data.splines[0].bezier_points[-1].co)
    assert np.allclose(end_after - end_before, np.array(shift), atol=1e-6), (end_after - end_before, shift)
    assert abs(setting("J1", "1").length_mm - length_before) > 0.5, (length_before, setting("J1", "1").length_mm)
    assert "curve" in wires.length_fixed(setting("J1", "1"))  # (dragged: the curve places it, not Length)
    # open in Edit Mode, a path is left as it is (writing it there can crash Blender); out of it,
    # Cable length typed meanwhile takes effect
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    route.select_set(True)
    bpy.context.view_layer.objects.active = route
    bpy.ops.object.mode_set(mode="EDIT")
    before = wire_paths.length_of(route)
    setting("J1", "1").cable_length_mm = 70.0
    assert math.isclose(wire_paths.length_of(route), before, rel_tol=1e-9)
    bpy.ops.object.mode_set(mode="OBJECT")
    wire_paths._sync()
    assert math.isclose(wire_paths.length_of(route), 70e-3, rel_tol=1e-6), wire_paths.length_of(route)
    # a sleeve on the cable, 30 mm from its mouth
    one = setting("J1", "1")
    assert wires.along_rows(one)  # (the cable's first core owns its path)
    one.along = SLEEVE
    one.along_mm = 30.0
    check_sleeve(pieces()[("J1", "1", wires.ALONG)], route, 30e-3)
    assert solder.last_build("THT")["joints"] == joints
    assert wires.along_rows(setting("J1", "2")) == ()  # (not on the second core's short way in)
    # its library's file saved again: the sleeve read anew, placed from the new copy
    held = pieces()[("J1", "1", wires.ALONG)][0][wires.END_SOURCE]
    saved = (folder / "along.blend").stat().st_mtime_ns + 1_000_000_000
    os.utime(folder / "along.blend", ns=(saved, saved))
    wire_libraries.refresh_all()
    anew = next(collection.name for collection in bpy.data.collections
                if collection.get(wire_libraries.END) == SLEEVE and collection.get(wire_libraries.KIND) == "along")
    assert anew != held and all(obj[wires.END_SOURCE] == anew for obj in pieces()[("J1", "1", wires.ALONG)])
    check_sleeve(pieces()[("J1", "1", wires.ALONG)], route, 30e-3)

    # Along None: no along items; the model still along its path
    for item in (setting("J1", "1"), setting("J2")):
        item.along = wires.NO_ALONG
    found = pieces()
    assert not any(key[2] == wires.ALONG for key in found)
    sheath = next(obj for obj in found[("J1", "1", wires.MODEL)] if obj.modifiers)
    assert input_value(sheath, "Path") == route
    assert solder.last_build("THT")["joints"] == joints
    print("KLS_WIRE_ALONG_OK")
    kileido.unregister()


main()
