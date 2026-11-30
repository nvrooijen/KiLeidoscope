"""Headless Blender checks of wires bent by hand (wire_paths.py: every wire is drawn along a
path): each plain wire runs on along a path curve of its own past its lead, a twisted pair
along one path for both; drawn by Geometry Nodes on the wire's own objects (no seam); the
path kept when shaped by hand (a KiCad update, its part gone and back), its length the wire's
Length, a Length typed moving its end; a click selecting it; the cut judging what it draws.

blender --background --factory-startup --python tests/blender/run_wire_bend.py
"""

import copy
import json
import math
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
from kileido import apply, cut, kicad_cli, pick, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"


def load(data):
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(data))))


def pieces():
    return {(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE]): obj
            for obj in state.board.collection.all_objects
            if obj.get(wires.FOOTPRINT) is not None and not obj.get(wire_paths.PARKED)}


def setting(reference, number="1"):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def drawn(obj):
    """What the object draws (its modifiers'), in its footprint's frame: (n, 3)."""
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    uv = [layer.name for layer in mesh.uv_layers]
    evaluated.to_mesh_clear()
    return co.reshape(-1, 3), uv


def rings(obj):
    co, _ = drawn(obj)
    return co[:len(co) // wire_paths.SIDES * wire_paths.SIDES].reshape(-1, wire_paths.SIDES, 3).mean(axis=1)


def run(line):
    return float(np.linalg.norm(np.diff(line, axis=0), axis=1).sum())


def path_points(path):
    return [tuple(round(value, 9) for value in point.co) for point in path.data.splines[0].bezier_points]


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_bend_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    load(data)
    joints = solder.last_build("THT")["joints"]

    # J2's wire runs on along its path, drawn by Geometry Nodes on its own objects
    found = pieces()
    item = setting("J2")
    path = wire_paths.find(item.footprint_id, item.pad_id)
    assert path is not None and path.type == "CURVE" and not wire_paths.shaped(path)
    assert path.parent == found[("J2", "1", "jacket")].parent and wires.bent(item) == path
    jacket, conductor = found[("J2", "1", "jacket")], found[("J2", "1", "conductor")]
    assert jacket.modifiers.get(wire_paths.MODIFIER) and conductor.modifiers.get(wire_paths.MODIFIER)
    co, uv = drawn(jacket)
    assert len(co) > 1000 and uv == ["kls_wire"], (len(co), uv)
    # in the wire's own material (its colour, Transparent jackets); a tinned conductor's copper
    # showing past its tinned end (a cut end)
    for obj in (jacket, conductor):
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        held = [material.original for material in evaluated.to_mesh().materials]
        inner = [state.board.materials[wires.BARE_KEY]] if obj == conductor else []
        assert held == [obj.data.materials[0], *inner], (obj.name, held)
        evaluated.to_mesh_clear()
    ends = [np.array(point.co) for point in path.data.splines[0].bezier_points]
    line = rings(jacket)
    assert np.allclose(line[-1], ends[-1], atol=1e-6), (line[-1], ends[-1])  # the jacket ends at the path's end
    tip = rings(conductor)
    assert np.linalg.norm(tip[-1] - ends[-1]) > 0.5 * wire_paths.STUB_M  # its conductor's cut end shows past it
    # Length: the lead's and the path's together
    assert math.isclose(jacket[wire_paths.LEAD] + wire_paths.length_of(path), item.length_mm * 1e-3, rel_tol=1e-6)
    # down through the hole as its lead's mesh (what the solder reads): the solder alike
    lead_z = min(v.co.z for v in conductor.data.vertices)
    assert math.isclose(drawn(conductor)[0][:, 2].min(), lead_z, abs_tol=1e-6), (drawn(conductor)[0][:, 2].min(), lead_z)
    assert solder.last_build("THT")["joints"] == joints

    # Shaped by hand (its end 8 mm aside, up 5 mm): the wire follows; its Length a moment after
    point = path.data.splines[0].bezier_points[-1]
    move = Vector((8e-3, 0.0, 5e-3))
    point.co, point.handle_left, point.handle_right = point.co + move, point.handle_left + move, point.handle_right + move
    path.data.update_tag()
    bpy.context.view_layer.update()
    assert wire_paths.shaped(path)
    assert np.allclose(rings(jacket)[-1], np.array(point.co), atol=1e-6)
    wire_paths._sync()
    assert math.isclose(item.length_mm * 1e-3, jacket[wire_paths.LEAD] + wire_paths.length_of(path), rel_tol=1e-6)
    shaped = path_points(path)
    # its start moved off the lead: drawn moved back (the wire stays on its pad)
    widest = np.linalg.norm(np.diff(rings(jacket), axis=0), axis=1).max()
    first = path.data.splines[0].bezier_points[0]
    nudge = Vector((0.0, 0.0, 3e-3))
    first.co, first.handle_left, first.handle_right = first.co + nudge, first.handle_left + nudge, first.handle_right + nudge
    path.data.update_tag()
    line = rings(jacket)
    assert np.linalg.norm(np.diff(line, axis=0), axis=1).max() <= widest + 1e-6  # no jump: one smooth line
    assert np.linalg.norm(line[-1] - np.array(path.data.splines[0].bezier_points[-1].co)) < 1e-6  # its end as shaped
    first.co, first.handle_left, first.handle_right = first.co - nudge, first.handle_left - nudge, first.handle_right - nudge

    # A KiCad update keeps the shape; a Length typed moves its end on along its way there
    load(data)
    path = wire_paths.find(item.footprint_id, item.pad_id)
    assert path_points(path) == shaped and path.visible_get()
    item = setting("J2")
    length = wire_paths.length_of(path)
    item.length_mm += 10.0
    assert math.isclose(wire_paths.length_of(path), length + 10e-3, rel_tol=1e-6)
    item.length_mm -= 10.0
    assert math.isclose(wire_paths.length_of(path), length, rel_tol=1e-6)

    # The cut plane judges a bent wire by what it draws: a plane past its lead but crossed by its
    # path leaves it shown; flipped, hidden only if all it draws is on the removed side
    scene.kileido_cut = True
    bpy.context.view_layer.update()
    found = pieces()
    two = (found[("J2", "1", "jacket")], found[("J2", "1", "conductor")])

    def world(obj, co):
        matrix = np.array(obj.matrix_world)
        return co @ matrix[:3, :3].T + matrix[:3, 3]

    lead = np.vstack([world(obj, np.array([tuple(v.co) for v in obj.data.vertices])) for obj in two])
    drawn_world = np.vstack([world(obj, drawn(obj)[0]) for obj in two])
    assert drawn_world[:, 0].max() > lead[:, 0].max() + 1e-3, "the bend should reach past the lead"
    cut.place("X")
    bpy.data.objects[cut.PLANE].location.x = lead[:, 0].max() + 0.5e-3
    mattered = False
    for flip in (False, True):
        scene.kileido_cut_flip = flip
        bpy.context.view_layer.update()
        cut.push()
        _, origin, normal = cut.plane_state()
        away = ((drawn_world - np.array(origin)) @ np.array(normal)).min() > 0
        lead_away = ((lead - np.array(origin)) @ np.array(normal)).min() > 0
        mattered |= away != lead_away
        assert all(obj.hide_get() == away for obj in two), (flip, away)
    assert mattered  # (judged by its lead alone, it would have been hidden)
    # all it draws on the removed side: hidden, its path too, and so through the next update
    bpy.data.objects[cut.PLANE].location.x = drawn_world[:, 0].max() + 1e-3
    for flip in (False, True):
        scene.kileido_cut_flip = flip
        bpy.context.view_layer.update()
        if cut.plane_state()[2][0] < 0.0:  # (the removed side towards -X: all of it)
            break
    cut.push()
    path = wire_paths.find(two[0][wires.FOOTPRINT], two[0][wires.PAD])
    assert all(obj.hide_get() for obj in (*two, path)), [obj.name for obj in (*two, path) if not obj.hide_get()]
    wire_libraries.refresh_all()
    assert all(obj.hide_get() and obj.hide_render for obj in (*two, path)), [obj.name for obj in (*two, path)
                                                                              if not obj.hide_get()]
    scene.kileido_cut_flip = False
    scene.kileido_cut = False
    assert not any(obj.hide_get() for obj in two)

    # J2 deleted in KiCad (a snapshot without it): its path hidden, kept; back: its shape again
    gone = copy.deepcopy(data)
    j2 = next(footprint for footprint in gone["footprints"] if footprint["reference"] == "J2")
    gone["footprints"] = [footprint for footprint in gone["footprints"] if footprint is not j2]
    gone["pads"] = [pad for pad in gone["pads"] if pad["footprint_id"] != j2["id"]]
    load(gone)
    kept = next(obj for obj in bpy.data.objects if obj.get(wires.PIECE) == wire_paths.PATH
                and obj.get(wires.FOOTPRINT) == j2["id"])
    assert kept.get(wire_paths.PARKED) and not kept.visible_get()
    load(data)
    path = wire_paths.find(item.footprint_id, item.pad_id)
    assert path == kept and not path.get(wire_paths.PARKED), (path, kept, path and path.get(wire_paths.PARKED))
    assert np.allclose(path_points(path), shaped, atol=1e-7), (path_points(path), shaped)

    # A click on the wire selects its path too, active: Tab bends it
    jacket = pieces()[("J2", "1", "jacket")]
    pick.select_part(bpy.context, jacket[wires.PAD], jacket)
    assert bpy.context.view_layer.objects.active == path and path.select_get() and jacket.select_get()
    # while selected, the path is drawn in front of its wire (it runs inside it: Tab shows its points);
    # behind it again once not
    bpy.context.view_layer.update()  # (a depsgraph update: wire_paths._front)
    assert path.show_in_front
    pick.select_part(bpy.context, None)  # a click on nothing: nothing selected
    bpy.context.view_layer.update()
    assert not path.show_in_front

    # J1's twisted pair: one path (its first wire's), both wires along it, a jacket apart all along
    one, two = setting("J1", "1"), setting("J1", "2")
    assert wires.last_pair(one.footprint_id, one.pad_id) is not None
    shared = wire_paths.find(one.footprint_id, one.pad_id)
    assert shared is not None and wire_paths.find(two.footprint_id, two.pad_id) is None
    assert wires.bent(one) == wires.bent(two) == shared
    found = pieces()
    first_line, second_line = rings(found[("J1", "1", "jacket")]), rings(found[("J1", "2", "jacket")])
    apart = np.linalg.norm(first_line[:, None, :] - second_line[None, :, :], axis=2).min()
    outside = found[("J1", "1", "jacket")].modifiers[wire_paths.MODIFIER]
    assert apart > 0.95 * 2 * jacket_radius(outside), apart
    # bent, both follow: their ends round the path's end
    point = shared.data.splines[0].bezier_points[-1]
    move = Vector((-10e-3, 0.0, 8e-3))
    point.co, point.handle_left, point.handle_right = point.co + move, point.handle_left + move, point.handle_right + move
    shared.data.update_tag()
    for number in ("1", "2"):
        end = rings(found[("J1", number, "jacket")])[-1]
        assert np.linalg.norm(end - np.array(point.co)) < 2.5e-3, (number, end, point.co)

    assert solder.last_build("THT")["joints"] == joints
    print("KLS_WIRE_BEND_OK")
    kileido.unregister()


def jacket_radius(modifier):
    socket = next(item for item in modifier.node_group.interface.items_tree
                  if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name == "Radius")
    from kileido import nodes
    return nodes.modifier_value(modifier, socket.identifier)


main()
