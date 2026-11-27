"""Headless Blender checks of stranded wire conductors (wires.py, Conductor: Stranded) on the
wire test board (tests/fixtures/wire_test.kicad_dump.json: J1 SolderWire-0.5sqmm 1x02 through
holes, J2/J3 strain relief, J4/J5 flat on KiCad's SMD wire pads).

The conductor's mesh stays the bundle's round outline, which the solder takes as the pin; a
Geometry Nodes modifier draws it: round and solid where solder wicks (and all along a tinned
stripped end), a bare stripped end's outer strands round a core, a core inside the jacket,
every strand as a repeated tile while the cut plane is on.

blender --background --factory-startup --python tests/blender/run_wire_strands.py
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
from kileido import apply, nodes, solder, state, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
REALIZE = "KLS test realize"


def conductors():
    """Each wire's conductor by (reference, pad number)."""
    return {(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0]): obj
            for obj in state.board.collection.all_objects
            if obj.get(wires.FOOTPRINT) is not None and obj.get(wires.PIECE) == wires.CONDUCTOR}


def setting(reference, number):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def inputs(obj):
    """The strands modifier's inputs by name (numbers and the Cut switch)."""
    modifier = obj.modifiers[wires.STRANDS_MODIFIER]
    return {item.name: nodes.modifier_value(modifier, item.identifier)
            for item in modifier.node_group.interface.items_tree
            if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.socket_type != "NodeSocketGeometry"}


def _realize_group():
    group = bpy.data.node_groups.get(REALIZE)
    if group is None:
        group = bpy.data.node_groups.new(REALIZE, "GeometryNodeTree")
        group.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        source, sink = group.nodes.new("NodeGroupInput"), group.nodes.new("NodeGroupOutput")
        made = group.nodes.new("GeometryNodeRealizeInstances")
        group.links.new(source.outputs[0], made.inputs[0])
        group.links.new(made.outputs[0], sink.inputs[0])
    return group


def drawn(obj):
    """The conductor as drawn, its tiles made real, in its own coordinates: {"co" (n, 3),
    "tris" (k, 3), "piece" per vertex, "closed" (every edge two faces'), "volumes" per piece,
    "caps": (centre, vertex count, normal, a corner's vertex) of each face of more than four corners}."""
    modifier = obj.modifiers.new(REALIZE, "NODES")
    modifier.node_group = _realize_group()
    try:
        bpy.context.view_layer.update()
        shown = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = shown.to_mesh()
        co = np.empty(len(mesh.vertices) * 3, np.float64)
        mesh.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        mesh.calc_loop_triangles()
        tris = np.empty(len(mesh.loop_triangles) * 3, np.int64)
        mesh.loop_triangles.foreach_get("vertices", tris)
        tris = tris.reshape(-1, 3)
        loops = np.empty(len(mesh.loops), np.int64)
        mesh.loops.foreach_get("vertex_index", loops)
        starts = np.empty(len(mesh.polygons), np.int64)
        totals = np.empty(len(mesh.polygons), np.int64)
        mesh.polygons.foreach_get("loop_start", starts)
        mesh.polygons.foreach_get("loop_total", totals)
        normals = np.empty(len(mesh.polygons) * 3, np.float64)
        mesh.polygons.foreach_get("normal", normals)
        normals = normals.reshape(-1, 3)
        shown.to_mesh_clear()
    finally:
        obj.modifiers.remove(modifier)
    nexts = np.arange(len(loops)) + 1
    ends = starts + totals
    nexts[ends - 1] = starts  # each polygon's last corner to its first
    edges = np.sort(np.column_stack((loops, loops[nexts])), axis=1)
    _, uses = np.unique(edges, axis=0, return_counts=True)
    labels = np.arange(len(co))
    while True:  # each vertex's piece: the smallest index it is joined to
        lowest = labels[tris].min(axis=1)
        moved = labels.copy()
        for corner in range(3):
            np.minimum.at(moved, tris[:, corner], lowest)
        moved = moved[moved]
        if np.array_equal(moved, labels):
            break
        labels = moved
    _, piece = np.unique(labels, return_inverse=True)
    piece = piece.ravel()
    corners = co[tris]
    volume = np.einsum("ij,ij->i", corners[:, 0], np.cross(corners[:, 1], corners[:, 2])) / 6
    volumes = np.bincount(piece[tris[:, 0]], weights=volume)
    caps = [(co[loops[start:start + total]].mean(axis=0), total, normal, loops[start])
            for start, total, normal in zip(starts, totals, normals) if total > 4]
    return {"co": co, "tris": tris, "piece": piece, "closed": bool(np.all(uses == 2)), "volumes": volumes,
            "caps": caps, "count": len(co)}


def axis(obj):
    """The conductor's centre line (its outline's rings' middles), in its own coordinates."""
    co = np.empty(len(obj.data.vertices) * 3, np.float64)
    obj.data.vertices.foreach_get("co", co)
    return co.reshape(-1, wires.SIDES, 3).mean(axis=1)


def from_line(points, line):
    """Each point's distance from the polyline `line` (m)."""
    a, b = line[:-1], line[1:]
    along = b - a
    t = np.clip(np.einsum("pk,sk->ps", points, along) - np.einsum("sk,sk->s", a, along)[None, :], 0.0, None)
    t = np.minimum(t / np.maximum(np.einsum("sk,sk->s", along, along), 1e-30)[None, :], 1.0)
    nearest = a[None, :, :] + t[:, :, None] * along[None, :, :]
    return np.linalg.norm(points[:, None, :] - nearest, axis=2).min(axis=1)


def tiles(values, total):
    """How many tiles the modifier lays (as its group does: Solid to Strip, or the end with the cut)."""
    span = (total if values["Cut"] else values["Strip"]) - values["Solid"]
    return math.ceil(span / values["Tile"] - 1e-6) if span > 1e-7 else 0


def strand_pieces(shape, obj):
    """The pieces that are strands: not the wicked part (at the tip) nor the core (to the far end)."""
    line = axis(obj)
    others = set(range(shape["piece"].max() + 1))
    for first, end in ((True, line[0]), (False, line[-1])):
        nearest = int(np.argmin(np.linalg.norm(shape["co"] - end, axis=1)))
        if first or not inputs(obj)["Cut"]:
            others.discard(int(shape["piece"][nearest]))
    return np.array(sorted(others))


def caps_outward(shape):
    """Every cap faces away from its piece's middle."""
    middles = np.array([shape["co"][shape["piece"] == piece].mean(axis=0) for piece in range(shape["piece"].max() + 1)])
    return all(float(np.dot(normal, centre - middles[shape["piece"][corner]])) > 0
               for centre, _, normal, corner in shape["caps"])


def world(obj, co):
    matrix = np.array(obj.matrix_world)
    return co @ matrix[:3, :3].T + matrix[:3, 3]


def joint_near(obj, side_key, reach=1.6e-3):
    """The reflowed solder's vertices (world) within `reach` of the conductor's tip in xy."""
    solder_obj = next(item for item in state.board.collection.all_objects if item.get("kls_reflowed_side") == side_key)
    co = np.empty(len(solder_obj.data.vertices) * 3, np.float64)
    solder_obj.data.vertices.foreach_get("co", co)
    co = world(solder_obj, co.reshape(-1, 3))
    tip = world(obj, axis(obj)[:1])[0]
    return co[np.hypot(*(co[:, :2] - tip[:2]).T) < reach]


def check_closed(shape, label):
    assert shape["closed"], label
    assert np.all(shape["volumes"] > 0), (label, shape["volumes"].min())


def main():
    assert bpy.app.background
    kileido.register()
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(
        json.loads(FIXTURE.read_text(encoding="utf-8"))))))
    setting("J1", "1").twist_with = "NONE"  # J1's pair twists by default (run_wire_pairs.py): here each runs on its own
    found = conductors()
    assert len(found) == 6, sorted(found)

    # Stranded and tinned by default: the footprint's 0.5 mm² wire takes 20 AWG's 7 PVC strands,
    # as fine as fill its 0.9 mm; tinned, the stripped end is solid to the jacket, a core inside it
    assert all(item.conductor == "STRANDED" and item.finish == "TINNED" for _, item in wires.listing())
    assert wires.footprint_gauge(found[("J1", "1")].parent, 0.9e-3) == 20
    assert wires.footprint_gauge(found[("J5", "1")].parent, 0.65e-3) == 24
    for key, obj in found.items():
        values = inputs(obj)
        assert values["Count"] == 7 and not values["Cut"], (key, values)
        assert math.isclose(values["Solid"], values["Strip"]), (key, values)  # pre-tinned: solid to the jacket
        shape = drawn(obj)
        assert shape["piece"].max() == 1, (key, shape["piece"].max())  # the solid stripped end and the core
        check_closed(shape, key)
    obj = found[("J1", "1")]
    assert math.isclose(inputs(obj)["Radius"], 0.45e-3, rel_tol=1e-4)
    assert solder.last_build("THT")["joints"] == 4 and solder.last_build("HAND")["joints"] == 2

    # The through-hole joint meets one round wire: its faces along the pin lie on the outline,
    # and within the joint the conductor is one piece
    joint = joint_near(obj, "THT")
    tip = world(obj, axis(obj)[:1])[0]
    hug = float(np.median(np.hypot(*(joint[:, :2] - tip[:2]).T)[np.hypot(*(joint[:, :2] - tip[:2]).T) < 0.6e-3]))
    assert abs(hug - 0.45e-3) < 0.03e-3, hug
    top = float(joint[:, 2].max())
    shape = drawn(obj)
    inside = world(obj, shape["co"])[:, 2] < top
    assert len(np.unique(shape["piece"][inside])) == 1

    # Bare copper: past the solder's reach up to the jacket, the outer ring of strands round a core
    item = setting("J1", "1")
    item.finish = "BARE"
    obj = conductors()[("J1", "1")]
    values = inputs(obj)
    total = float(np.linalg.norm(np.diff(axis(obj), axis=0), axis=1).sum())
    assert 0 < values["Solid"] < values["Strip"], values
    shape = drawn(obj)
    check_closed(shape, "bare")
    outer = wires.strand_rings(7, values["Radius"] / values["Strand"])[0][0]
    strands = strand_pieces(shape, obj)
    assert outer == 6 and len(strands) == outer, (len(strands), tiles(values, total))
    assert shape["piece"].max() + 1 == len(strands) + 2 and caps_outward(shape)  # and the wicked part and the core
    # none of them where the solder is: the joint meets the round conductor only
    lowest = float(world(obj, shape["co"][np.isin(shape["piece"], strands)])[:, 2].min())
    joint = joint_near(obj, "THT")
    assert lowest > float(joint[:, 2].max()), (lowest, float(joint[:, 2].max()))
    assert solder.last_build("THT")["joints"] == 4

    # The cut plane on: every strand, from the wicked part to the wire's end, no core; each tile's
    # strands run on into the next's
    scene.kileido_cut = True
    bpy.context.view_layer.update()
    values = inputs(obj)
    assert values["Cut"], values
    shape = drawn(obj)
    check_closed(shape, "cut")
    strands = strand_pieces(shape, obj)
    # one closed tube a strand: the tiles' ends welded, so each helix runs on into the next tile
    assert tiles(values, total) > 10 and len(strands) == 7, (tiles(values, total), len(strands))
    assert shape["piece"].max() + 1 == len(strands) + 1 and caps_outward(shape)
    scene.kileido_cut = False
    bpy.context.view_layer.update()
    assert not inputs(obj)["Cut"] and drawn(obj)["piece"].max() + 1 == 6 + 2

    # Real stranding: an AWG gauge's count for its insulation, the bundle as wide as its strands make it;
    # what 30 mm of each draws, tinned and bare, the cut off and on
    assert math.isclose(item.length_mm, 30.0)
    counts = {}
    for insulation, gauge, count, strand in (("UL1007", 22, 7, 0.254e-3), ("SILICONE", 22, 60, 0.08e-3),
                                             ("SILICONE", 16, 252, 0.08e-3)):
        item.gauge, item.insulation = f"AWG{gauge}", insulation
        for finish in ("TINNED", "BARE"):
            item.finish = finish
            for on in (False, True):
                scene.kileido_cut = on
                bpy.context.view_layer.update()
                obj = conductors()[("J1", "1")]
                values = inputs(obj)
                assert values["Count"] == count and math.isclose(values["Strand"], 0.5 * strand, rel_tol=1e-4)
                diameter = strand * wires.bundle_size(count)
                assert math.isclose(2 * values["Radius"], diameter, rel_tol=1e-4)
                shape = drawn(obj)
                counts[(f"{gauge} AWG {insulation}", finish, "cut on" if on else "cut off")] = shape["count"]
                if count <= 60:
                    check_closed(shape, (gauge, insulation, finish, on))
                    total = float(np.linalg.norm(np.diff(axis(obj), axis=0), axis=1).sum())
                    drawn_count = count if on else wires.strand_rings(count, diameter / strand)[0][0]
                    expected = drawn_count if on or finish == "BARE" else 0
                    found = len(strand_pieces(shape, obj))
                    assert found == expected, (gauge, finish, on, found)
                if on and finish == "BARE" and count == 7:  # 7/30: 3 strands across, 0.76 mm
                    across = 2.0 * from_line(shape["co"], axis(obj)).max()
                    assert abs(across / (3 * 0.254e-3) - 1.0) < 0.02, across
        assert solder.last_build("THT")["joints"] == 4 and solder.last_build("HAND")["joints"] == 2
    scene.kileido_cut = False
    print("KLS_STRAND_VERTICES", json.dumps({" · ".join(key): value for key, value in counts.items()}))

    # Solid: today's tube, the gauge's solid conductor, drawn as it is
    item.gauge, item.insulation, item.finish, item.conductor = "AWG22", "UL1007", "TINNED", "SOLID"
    obj = conductors()[("J1", "1")]
    assert obj.modifiers.get(wires.STRANDS_MODIFIER) is None and wires.AXIS not in obj.data.attributes
    co = np.empty(len(obj.data.vertices) * 3, np.float64)
    obj.data.vertices.foreach_get("co", co)
    assert np.allclose(2.0 * from_line(co.reshape(-1, 3), axis(obj)), wires.awg_diameter(22), rtol=0.02)
    assert drawn(obj)["piece"].max() == 0
    assert solder.last_build("THT")["joints"] == 4 and solder.last_build("HAND")["joints"] == 2
    item.conductor = "STRANDED"

    # A flat wire, bare: solid along its pad, its strands only past it, clear of the hand joint
    flat = setting("J4", "1")
    flat.finish = "BARE"
    obj = conductors()[("J4", "1")]
    shape = drawn(obj)
    check_closed(shape, "flat")
    strands = strand_pieces(shape, obj)
    assert len(strands), inputs(obj)
    joint = joint_near(obj, "HAND", reach=3.0e-3)
    low, high = joint.min(axis=0), joint.max(axis=0)
    points = world(obj, shape["co"][np.isin(shape["piece"], strands)])
    within = np.all((points[:, :2] > low[:2]) & (points[:, :2] < high[:2]), axis=1) & (points[:, 2] < high[2])
    assert not within.any(), int(within.sum())
    assert solder.last_build("HAND")["joints"] == 2
    print("KLS_WIRE_STRANDS_OK")
    kileido.unregister()


main()
