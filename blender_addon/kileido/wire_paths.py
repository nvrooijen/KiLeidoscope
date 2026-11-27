"""Wires bent by hand (a trial, behind the Wires tab's "Bend by hand" switch, SWITCH).

A wire's way past its lead (wires._lead: up through the hole and its bend; a twisted pair's,
up to where its twist has set in) is a path: a Bezier curve object hanging from the
footprint, shaped with Blender's own tools (Tab on it, move its points and handles, add
some). The wire's objects stay what they were (its conductor, its jacket: their materials,
colour, Transparent jackets, a click, the solder), only drawn otherwise: their mesh is the
lead's tube as before (the solder's pin), its rings' middles marked (AXIS), and a Geometry
Nodes modifier (GROUP) sweeps a round along them and on along the path, as one line (no seam
where they meet). A twisted pair shares one path, its
middle: each wire turns round it.

- The path's start stays on the lead's end: moved away (the curve, or its first point), the
  path is drawn moved back there, fading out along its first PIN_SHARE.
- Made straight from the wire's Length and Direction; while not shaped by hand it follows
  them (MADE: the points it was made with). Shaped, it is kept: a Length typed then moves
  its end along the way it heads there; and its own length becomes the wire's Length (a
  moment after an edit, `_sync`).
- Not wanted (its wire gone, the switch off): hidden (PARKED), kept, so a part deleted in
  KiCad and brought back finds its shape again. Reset bend: made anew.
"""

import json
import math

import bpy
import numpy as np
from mathutils import Matrix, Vector

from . import components, nodes, solder
from .objects import link_owned, set_visible
from .state import board, each_loaded

SWITCH = "kileido_wires_bendable"  # the scene's switch (the Wires tab)
GROUP = "KLS_WirePath_v2"  # (v2: Material)
MODIFIER = "KLS wire path"
PATH = "path"  # a path's piece (wires.PIECE): a wire's, a twisted pair's
ROUTE = "cable path"  # a cable's path's piece (on its first core's wire): the cable model draws along it
ALONG_GROUP = "KLS_AlongPath_v1"
ALONG_MODIFIER = "KLS along path"
FOOTPRINT, PAD, PIECE = solder.WIRE_FOOTPRINT, "kls_wire_pad", "kls_wire_piece"  # (wires.py's)
TAG = "kls_wire_path"  # on a path's curve data: a depsgraph update of it is a path edited
MADE = "kls_path_made"  # on a path: its points as made (JSON); otherwise shaped by hand
WANTED = "kls_path_wanted"  # on a path: its length (m) as last made, stretched or read
PARKED = "kls_path_parked"  # on a path not wanted now: hidden, kept
LEAD = "kls_path_lead"  # on a wire's jacket: its length not along the path (m), as Length counts it
AXIS, AXIS_START = "kls_path_axis", "kls_path_axis_start"  # on a bent wire's mesh: its rings' middles, firsts
FACTOR = "kls_path_factor"  # on a wire's jacket: its length along the path per metre of path (a pair's: > 1)
SIDES = 24  # round a wire (wires.SIDES)
PIN_SHARE = 0.4  # of a path's length: how far a moved start's correction fades out
STEP_M = 0.5e-3  # a single wire's points along its path
STUB_M = 0.1e-3  # the conductor past the jacket at the far end: its cut end shows
MIN_PATH_M = 0.5e-3
_sync_due = False


def enabled(scene=None):
    return bool(getattr(scene or bpy.context.scene, SWITCH, False))


# --- The path -------------------------------------------------------------------------------

def find(footprint_id, pad_id, piece=PATH):
    """The path of the wire (its owner's, for a pair; `piece` ROUTE: a cable's, on its first
    core's wire) on the board in use, or None."""
    if board.collection is None:
        return None
    return next((obj for obj in board.collection.all_objects if obj.type == "CURVE" and obj.get(PIECE) == piece
                 and obj.get(FOOTPRINT) == footprint_id and obj.get(PAD) == pad_id), None)


def _points(path):
    """The path's first spline's Bezier points in the footprint's frame: [(co, left, right)]."""
    if not path.data.splines or path.data.splines[0].type != "BEZIER":
        return []
    to_frame = path.matrix_basis
    return [(to_frame @ point.co, to_frame @ point.handle_left, to_frame @ point.handle_right)
            for point in path.data.splines[0].bezier_points]


def _made(path):
    """The path's points and handle kinds as JSON, to tell whether they were shaped since made."""
    spline = path.data.splines[0] if path.data.splines else None
    kinds = [(point.handle_left_type, point.handle_right_type) for point in spline.bezier_points] if spline else []
    return json.dumps([[[round(value, 9) for value in vector] for vector in point] for point in _points(path)]
                      + kinds)


def shaped(path):
    """Shaped by hand since it was made (or stretched)."""
    return path.get(MADE) != _made(path)


def length_of(path):
    """The path's length (m), along its first spline as Blender draws it."""
    points = _points(path)
    t = np.linspace(0.0, 1.0, 65)[:, None]
    total = 0.0
    for (a, _, out), (b, into, _) in zip(points, points[1:]):
        a, out, into, b = (np.array(vector) for vector in (a, out, into, b))
        curve = (1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * out + 3 * (1 - t) * t ** 2 * into + t ** 3 * b
        total += float(np.linalg.norm(np.diff(curve, axis=0), axis=1).sum())
    return total


def _straight(path, start, ahead, length):
    """The path made anew: straight from `start` along `ahead` (unit) for `length` (m), in the
    footprint's frame, its handles a third of the way along, kept on that line."""
    path.matrix_basis = Matrix.Identity(4)
    curve = path.data
    curve.splines.clear()
    spline = curve.splines.new("BEZIER")
    spline.bezier_points.add(1)
    start, ahead = np.asarray(start, dtype=float), np.asarray(ahead, dtype=float)
    third = ahead * length / 3.0
    for point, at in zip(spline.bezier_points, (start, start + ahead * length)):
        point.handle_left_type = point.handle_right_type = "ALIGNED"
        point.co = Vector(at)
        point.handle_left, point.handle_right = Vector(at - third), Vector(at + third)
    path[MADE] = _made(path)
    path[WANTED] = length


def _stretch(path, length):
    """The path's end moved on (or back) along the way it heads there, its handles with it,
    until the path is `length` (m) long."""
    spline = path.data.splines[0]
    end = spline.bezier_points[-1]
    end.handle_left_type = end.handle_right_type = "ALIGNED"  # (an auto handle would turn as it moved)
    inverse = path.matrix_basis.inverted()
    for _ in range(12):
        points = _points(path)
        heading = np.array(points[-1][0]) - np.array(points[-1][1])
        if np.linalg.norm(heading) < 1e-12:
            heading = np.array(points[-1][0]) - np.array(points[-2][0])
        heading /= max(np.linalg.norm(heading), 1e-12)
        step = length - length_of(path)
        if abs(step) < 1e-8:
            break
        move = inverse.to_3x3() @ Vector(heading * step)
        end.co, end.handle_left, end.handle_right = end.co + move, end.handle_left + move, end.handle_right + move
    path[WANTED] = length


def ensure(frame, pad_id, reference, number, start, ahead, length, piece=PATH):
    """The wire's path (`pad_id`'s on `frame`; a pair's first wire's), as wanted now: made when
    missing; while not shaped by hand, straight from `start` along `ahead` (the footprint's
    frame) for `length` (m); shaped, its end moved on or back to `length` when that changed.
    Shown, part of this update (board.touched). `piece`: PATH, or ROUTE (a cable's)."""
    footprint_id = frame["kls_id"]
    length = max(length, MIN_PATH_M)
    path = find(footprint_id, pad_id, piece)
    if path is None:
        name = components.wire_name(reference, number, piece)
        curve = bpy.data.curves.new(name, "CURVE")
        curve.dimensions = "3D"
        curve[TAG] = 1
        path = bpy.data.objects.new(name, curve)
        path["kileido_owned"] = 1
        path[FOOTPRINT], path[PAD], path[PIECE] = footprint_id, pad_id, piece
        link_owned(path, "components")
        components.attach(path, frame, Matrix.Identity(4))
        _straight(path, start, ahead, length)
    else:
        if path.parent != frame:
            components.attach(path, frame, Matrix.Identity(4))
        if not shaped(path):
            wanted = _made_straight(start, ahead, length)
            if path.get(MADE) != wanted:
                _straight(path, start, ahead, length)
        elif abs(path.get(WANTED, 0.0) - length) > 1e-7:
            _stretch(path, length)
    path.pop(PARKED, None)
    components.rename(path, components.wire_name(reference, number, piece))
    set_visible(path, True)
    board.touched.add(path.name)
    return path


def _made_straight(start, ahead, length):
    """What MADE would read for a path made straight (`_straight`) from these."""
    start, ahead = np.asarray(start, dtype=float), np.asarray(ahead, dtype=float)
    third, end = ahead * length / 3.0, start + ahead * length
    points = [(start, start - third, start + third), (end, end - third, end + third)]
    return json.dumps([[[round(float(value), 9) for value in vector] for vector in point] for point in points]
                      + [("ALIGNED", "ALIGNED")] * 2)


def park(path):
    """A path not wanted now: hidden, kept (its wire may come back)."""
    path[PARKED] = 1
    set_visible(path, False)


def reset(footprint_id, pad_id, piece=PATH):
    """Its path made anew from Length and Direction at the next update."""
    path = find(footprint_id, pad_id, piece)
    if path is not None:
        curve = path.data
        bpy.data.objects.remove(path)
        if curve.users == 0:
            bpy.data.curves.remove(curve)


# --- A wire drawn along its path ------------------------------------------------------------

def hook(obj, path, anchor, offset, turns, radius, extra, step, material=None):
    """`obj` (a wire's conductor or jacket, its mesh the lead's centre line) drawn by GROUP:
    a round of `radius` along the lead and on along `path`, whose start is pinned to `anchor`
    (the footprint's frame, as the wire's mesh); a pair's wire `offset` from its middle there,
    turning `turns` a metre round it; on `extra` past the path's end; points `step` apart; in
    `material` (the object's own: what it draws has none of its own)."""
    modifier = obj.modifiers.get(MODIFIER)
    if modifier is None:
        modifier = obj.modifiers.new(MODIFIER, "NODES")
    group = path_group()
    if modifier.node_group != group:
        modifier.node_group = group
    values = {"Path": path, "Anchor": Vector(anchor), "Offset": Vector(offset), "Turns": float(turns),
              "Radius": float(radius), "Extra": float(extra), "Step": float(step), "Material": material}
    changed = False
    for item in group.interface.items_tree:
        if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name in values:
            now = nodes.modifier_value(modifier, item.identifier)
            wanted = values[item.name]
            same = (now == wanted if not isinstance(wanted, Vector)
                    else now is not None and (Vector(now) - wanted).length < 1e-12)
            if not same:
                nodes.set_modifier_value(modifier, item.identifier, wanted)
                changed = True
    if changed:
        obj.update_tag()  # (an input set from Python: drawn again)


def unhook(obj):
    modifier = obj.modifiers.get(MODIFIER)
    if modifier is not None:
        obj.modifiers.remove(modifier)


def hook_along(obj, path, anchor, up, distance):
    """An along item's object (its copy, at the footprint's frame's origin) placed by
    ALONG_GROUP where `path` (its start pinned to `anchor`, as the wire's or the cable's) is
    `distance` (m) along, its +Y the way on there, its +Z `up` at the path's start, turned
    along as little as it can."""
    modifier = obj.modifiers.get(ALONG_MODIFIER)
    if modifier is None:
        modifier = obj.modifiers.new(ALONG_MODIFIER, "NODES")
    group = along_group()
    if modifier.node_group != group:
        modifier.node_group = group
    values = {"Path": path, "Anchor": Vector(anchor), "Up": Vector(up), "Distance": float(distance)}
    changed = False
    for item in group.interface.items_tree:
        if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name in values:
            now, wanted = nodes.modifier_value(modifier, item.identifier), values[item.name]
            same = (now == wanted if not isinstance(wanted, Vector)
                    else now is not None and (Vector(now) - wanted).length < 1e-12)
            if not same:
                nodes.set_modifier_value(modifier, item.identifier, wanted)
                changed = True
    if changed:
        obj.update_tag()


def along_group():
    """ALONG_GROUP: the object's geometry (modelled round +Y through its origin, +Z up) moved
    onto Path where it is Distance along: Path read in this object's space, its start moved
    onto Anchor (fading out along PIN_SHARE of it, as GROUP's), resampled; there its +Y the
    way on, its +Z the least-twisting normal turned so that at the path's start it is Up."""
    group = bpy.data.node_groups.get(ALONG_GROUP)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(ALONG_GROUP, "GeometryNodeTree")
    group.is_modifier = True
    for socket, kind in (("Geometry", "Geometry"), ("Path", "Object"), ("Anchor", "Vector"), ("Up", "Vector"),
                         ("Distance", "Float")):
        group.interface.new_socket(name=socket, in_out="INPUT", socket_type=f"NodeSocket{kind}")
    group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    tree, links = group.nodes, group.links
    source, sink = tree.new("NodeGroupInput"), tree.new("NodeGroupOutput")
    get = source.outputs

    def put(value, socket):
        if isinstance(value, bpy.types.NodeSocket):
            links.new(value, socket)
        else:
            socket.default_value = value

    def new(kind, inputs=(), **properties):
        made = tree.new(kind)
        for name, value in properties.items():
            setattr(made, name, value)
        for name, value in dict(inputs).items():
            put(value, made.inputs[name])
        return made

    def op(operation, *values):
        made = new("ShaderNodeMath", operation=operation)
        for socket, value in zip(made.inputs, values):
            put(value, socket)
        return made.outputs[0]

    def vop(operation, *values, output=0):
        made = new("ShaderNodeVectorMath", operation=operation)
        for socket, value in zip(made.inputs, values):
            put(value, socket)
        return made.outputs[output]

    def scaled(vector, factor):
        made = new("ShaderNodeVectorMath", operation="SCALE")
        put(vector, made.inputs[0])
        put(factor, made.inputs["Scale"])
        return made.outputs["Vector"]

    def at(geometry, value, index=0):
        return new("GeometryNodeSampleIndex", {"Geometry": geometry, "Value": value, "Index": index},
                   data_type="FLOAT_VECTOR", domain="POINT").outputs["Value"]

    info = new("GeometryNodeObjectInfo", {"Object": get["Path"]}, transform_space="RELATIVE").outputs["Geometry"]
    path = new("GeometryNodeResampleCurve", {"Curve": info, "Mode": "Length", "Length": STEP_M}).outputs["Curve"]
    total = new("GeometryNodeCurveLength", {"Curve": path}).outputs["Length"]
    along = tree.new("GeometryNodeSplineParameter").outputs["Length"]
    position = tree.new("GeometryNodeInputPosition").outputs["Position"]
    fade = new("ShaderNodeMapRange", {"Value": op("DIVIDE", along, op("MAXIMUM", op("MULTIPLY", total, PIN_SHARE),
                                                                         1e-9)),
                                      "From Min": 0.0, "From Max": 1.0, "To Min": 1.0, "To Max": 0.0},
               interpolation_type="SMOOTHSTEP", clamp=True).outputs["Result"]
    path = new("GeometryNodeSetPosition", {"Geometry": path, "Offset": scaled(
        vop("SUBTRACT", get["Anchor"], at(path, position)), fade)}).outputs["Geometry"]
    tangent = tree.new("GeometryNodeInputTangent").outputs["Tangent"]
    normal = tree.new("GeometryNodeInputNormal").outputs["Normal"]
    first_tangent, first_normal = at(path, tangent), at(path, normal)
    up = vop("NORMALIZE", vop("SUBTRACT", get["Up"], scaled(first_tangent, vop(
        "DOT_PRODUCT", get["Up"], first_tangent, output=1))))
    turn = op("ARCTAN2", vop("DOT_PRODUCT", vop("CROSS_PRODUCT", first_normal, up), first_tangent, output=1),
              vop("DOT_PRODUCT", first_normal, up, output=1))
    sample = new("GeometryNodeSampleCurve", {"Curves": path, "Length": get["Distance"]}, mode="LENGTH")
    there, ahead, there_normal = sample.outputs["Position"], sample.outputs["Tangent"], sample.outputs["Normal"]
    lift = new("ShaderNodeVectorRotate", {"Vector": there_normal, "Axis": ahead, "Angle": turn},
               rotation_type="AXIS_ANGLE").outputs["Vector"]
    across = vop("CROSS_PRODUCT", ahead, lift)
    xyz = new("ShaderNodeSeparateXYZ", {"Vector": position}).outputs
    moved = vop("ADD", there, vop("ADD", scaled(across, xyz["X"]), vop("ADD", scaled(ahead, xyz["Y"]),
                                                                       scaled(lift, xyz["Z"]))))
    placed = new("GeometryNodeSetPosition", {"Geometry": get["Geometry"], "Position": moved}).outputs["Geometry"]
    links.new(placed, sink.inputs["Geometry"])
    return group


def path_for(obj):
    """The path a wire's object is drawn along, or None."""
    modifier = obj.modifiers.get(MODIFIER) if obj.type == "MESH" else None
    if modifier is None or modifier.node_group is None:
        return None
    socket = next((item for item in modifier.node_group.interface.items_tree
                   if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name == "Path"), None)
    return nodes.modifier_value(modifier, socket.identifier) if socket is not None else None


def path_group():
    """GROUP: the wire's lead (its mesh's rings' middles, AXIS where AXIS_START, in order)
    and on along Path, as one line,
    swept round (Radius, SIDES round, capped, smooth sides; in Material),
    with the UV map wires take (U round, V along in metres: wire_libraries.UV_MAP).

    Path: its start moved onto Anchor, the move fading out along PIN_SHARE of it; resampled
    every Step; a pair's wire `Offset` from it at its start (square to it), turning Turns a
    metre round it (right-handed about the way on, in its least-twisting frame); its first
    point dropped (the lead's last); Extra on past its end (the conductor's cut end)."""
    group = bpy.data.node_groups.get(GROUP)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(GROUP, "GeometryNodeTree")
    group.is_modifier = True
    for socket, kind in (("Geometry", "Geometry"), ("Path", "Object"), ("Anchor", "Vector"), ("Offset", "Vector"),
                         ("Turns", "Float"), ("Radius", "Float"), ("Extra", "Float"), ("Step", "Float"),
                         ("Material", "Material")):
        group.interface.new_socket(name=socket, in_out="INPUT", socket_type=f"NodeSocket{kind}")
    group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    tree, links = group.nodes, group.links
    source, sink = tree.new("NodeGroupInput"), tree.new("NodeGroupOutput")
    get = source.outputs

    def put(value, socket):
        if isinstance(value, bpy.types.NodeSocket):
            links.new(value, socket)
        else:
            socket.default_value = value

    def new(kind, inputs=(), **properties):
        made = tree.new(kind)
        for name, value in properties.items():
            setattr(made, name, value)
        for name, value in dict(inputs).items():
            put(value, made.inputs[name])
        return made

    def op(operation, *values):
        made = new("ShaderNodeMath", operation=operation)
        for socket, value in zip(made.inputs, values):
            put(value, socket)
        return made.outputs[0]

    def vop(operation, *values, output=0):
        made = new("ShaderNodeVectorMath", operation=operation)
        for socket, value in zip(made.inputs, values):
            put(value, socket)
        return made.outputs[output]

    def scaled(vector, factor):
        made = new("ShaderNodeVectorMath", operation="SCALE")
        put(vector, made.inputs[0])
        put(factor, made.inputs["Scale"])
        return made.outputs["Vector"]

    def at(geometry, value, index, kind="FLOAT_VECTOR"):  # `value` on `geometry`'s point `index`
        return new("GeometryNodeSampleIndex", {"Geometry": geometry, "Value": value, "Index": index},
                   data_type=kind, domain="POINT").outputs["Value"]

    def store(geometry, name, value, kind="FLOAT", domain="POINT"):
        return new("GeometryNodeStoreNamedAttribute", {"Geometry": geometry, "Name": name, "Value": value},
                   data_type=kind, domain=domain).outputs["Geometry"]

    index = tree.new("GeometryNodeInputIndex").outputs["Index"]
    along = tree.new("GeometryNodeSplineParameter").outputs["Length"]
    order = "kls_path_order"
    # the lead: the mesh's points, in order
    lead = new("GeometryNodeMeshToPoints", {
        "Mesh": get["Geometry"], "Radius": 0.0,
        "Selection": new("GeometryNodeInputNamedAttribute", {"Name": AXIS_START}, data_type="BOOLEAN").outputs[0],
        "Position": new("GeometryNodeInputNamedAttribute", {"Name": AXIS}, data_type="FLOAT_VECTOR").outputs[0]}
               ).outputs["Points"]
    lead = store(lead, order, index)
    # the path: as the object draws it, in this object's space, resampled
    info = new("GeometryNodeObjectInfo", {"Object": get["Path"]}, transform_space="RELATIVE").outputs["Geometry"]
    path = new("GeometryNodeResampleCurve", {"Curve": info, "Mode": "Length", "Length": get["Step"]}).outputs["Curve"]
    # its start on the anchor, the move fading out along PIN_SHARE of it
    total = new("GeometryNodeCurveLength", {"Curve": path}).outputs["Length"]
    position = tree.new("GeometryNodeInputPosition").outputs["Position"]
    moved = vop("SUBTRACT", get["Anchor"], at(path, position, 0))
    fade = new("ShaderNodeMapRange", {"Value": op("DIVIDE", along, op("MAXIMUM", op("MULTIPLY", total, PIN_SHARE),
                                                                         1e-9)),
                                      "From Min": 0.0, "From Max": 1.0, "To Min": 1.0, "To Max": 0.0},
               interpolation_type="SMOOTHSTEP", clamp=True).outputs["Result"]
    path = new("GeometryNodeSetPosition", {"Geometry": path, "Offset": scaled(moved, fade)}).outputs["Geometry"]
    # a pair's wire round it: Offset at its start, turning Turns a metre
    tangent = tree.new("GeometryNodeInputTangent").outputs["Tangent"]
    normal = tree.new("GeometryNodeInputNormal").outputs["Normal"]
    binormal = vop("CROSS_PRODUCT", tangent, normal)
    start_normal, start_binormal = at(path, normal, 0), at(path, binormal, 0)
    phase = op("ARCTAN2", vop("DOT_PRODUCT", get["Offset"], start_binormal, output=1),
               vop("DOT_PRODUCT", get["Offset"], start_normal, output=1))
    angle = op("ADD", phase, op("MULTIPLY", op("MULTIPLY", get["Turns"], 2.0 * math.pi), along))
    radius = vop("LENGTH", get["Offset"], output=1)
    round_ = vop("ADD", scaled(normal, op("MULTIPLY", radius, op("COSINE", angle))),
                 scaled(binormal, op("MULTIPLY", radius, op("SINE", angle))))
    path = new("GeometryNodeSetPosition", {"Geometry": path, "Offset": round_}).outputs["Geometry"]
    # its points after the lead's (its first is the lead's last), then a point Extra past its end
    count = new("GeometryNodeAttributeDomainSize", {"Geometry": path}, component="CURVE").outputs["Point Count"]
    last, before = at(path, position, op("SUBTRACT", count, 1)), at(path, position, op("SUBTRACT", count, 2))
    heading = vop("NORMALIZE", vop("SUBTRACT", last, before))
    points = new("GeometryNodeCurveToPoints", {"Curve": path}, mode="EVALUATED").outputs["Points"]
    points = new("GeometryNodeDeleteGeometry", {"Geometry": points, "Selection": new(
        "FunctionNodeCompare", {"A": index, "B": 0}, data_type="INT", operation="EQUAL").outputs["Result"]},
                 domain="POINT").outputs["Geometry"]
    points = store(points, order, op("ADD", index, 1.0e6))
    more = new("FunctionNodeCompare", {"A": get["Extra"], "B": 1e-9}, data_type="FLOAT",
               operation="GREATER_THAN").outputs["Result"]
    stub = new("GeometryNodePoints", {"Count": new("GeometryNodeSwitch", {"Switch": more, "True": 1, "False": 0},
                                                   input_type="INT").outputs[0],
                                      "Position": vop("ADD", last, scaled(heading, get["Extra"])),
                                      "Radius": 0.0}).outputs["Points"]
    stub = store(stub, order, 1.0e7)
    joined = new("GeometryNodeJoinGeometry").outputs["Geometry"]
    for part in (stub, points, lead):
        links.new(part, joined.node.inputs["Geometry"])
    line = new("GeometryNodePointsToCurves", {"Points": joined, "Weight": new(
        "GeometryNodeInputNamedAttribute", {"Name": order}, data_type="FLOAT").outputs["Attribute"]}).outputs["Curves"]
    # swept round, with its UV map
    line_capture = new("GeometryNodeCaptureAttribute", {"Geometry": line}, domain="POINT")
    line_capture.capture_items.new("FLOAT", "V")
    links.new(along, line_capture.inputs["V"])
    circle = new("GeometryNodeCurvePrimitiveCircle", {"Resolution": SIDES, "Radius": get["Radius"]},
                 mode="RADIUS").outputs["Curve"]
    circle_capture = new("GeometryNodeCaptureAttribute", {"Geometry": circle}, domain="POINT")
    circle_capture.capture_items.new("FLOAT", "U")
    links.new(tree.new("GeometryNodeSplineParameter").outputs["Factor"], circle_capture.inputs["U"])
    mesh = new("GeometryNodeCurveToMesh", {"Curve": line_capture.outputs["Geometry"],
                                           "Profile Curve": circle_capture.outputs["Geometry"], "Scale": 1.0,
                                           "Fill Caps": True}).outputs["Mesh"]
    sides = op("LESS_THAN", tree.new("GeometryNodeInputMeshFaceNeighbors").outputs["Vertex Count"], 4.5)
    mesh = new("GeometryNodeSetShadeSmooth", {"Mesh": mesh, "Shade Smooth": sides}, domain="FACE").outputs["Mesh"]
    u = circle_capture.outputs["U"]
    face_u = new("GeometryNodeFieldOnDomain", {"Value": u}, data_type="FLOAT", domain="FACE").outputs[0]
    seam = op("MULTIPLY", op("LESS_THAN", u, 0.25), op("GREATER_THAN", face_u, 0.25))  # a quad across the seam
    uv = new("ShaderNodeCombineXYZ", {"X": op("ADD", u, seam), "Y": line_capture.outputs["V"]}).outputs["Vector"]
    mesh = store(mesh, "kls_wire", uv, kind="FLOAT2", domain="CORNER")
    mesh = new("GeometryNodeSetMaterial", {"Geometry": mesh, "Material": get["Material"]}).outputs["Geometry"]
    links.new(mesh, sink.inputs["Geometry"])
    return group


# --- Its length, read a moment after an edit --------------------------------------------------

def _updated(_scene, depsgraph):
    """A path's curve changed (shaped by hand, an undo): its wires' Length read a moment after."""
    global _sync_due
    if _sync_due:
        return
    if any(isinstance(update.id, bpy.types.Curve) and update.id.get(TAG) for update in depsgraph.updates):
        _sync_due = True
        bpy.app.timers.register(_sync, first_interval=0.25)


def _sync():
    """Each shaped path's length into its wires' Length (no update: their shape is the path's)."""
    global _sync_due
    _sync_due = False
    from . import wires  # (wires imports this module)
    changed = False
    for _ in each_loaded():
        if board.collection is None:
            continue
        users = {}
        for obj in board.collection.all_objects:
            path = path_for(obj) if obj.get(PIECE) == "jacket" else None
            if path is not None:
                users.setdefault(path.name, []).append(obj)
        for obj in board.collection.all_objects:
            if obj.type != "CURVE" or obj.get(PIECE) not in (PATH, ROUTE) or obj.get(PARKED):
                continue
            length = length_of(obj)
            if abs(length - obj.get(WANTED, 0.0)) < 1e-7:
                continue
            obj[WANTED] = length
            if obj.get(PIECE) == ROUTE:  # a cable's: its Cable length, on every wire of its footprint
                for item in getattr(bpy.context.scene, "kileido_wires", ()):
                    if item.footprint_id == obj[FOOTPRINT] and item.board == wires._board_key():
                        item["cable_length_mm"] = round(length * 1e3, 4)
                        changed = True
                continue
            for jacket in users.get(obj.name, ()):
                item = wires.setting(jacket[FOOTPRINT], jacket[PAD])
                if item is not None and LEAD in jacket:
                    item["length_mm"] = round((jacket[LEAD] + jacket.get(FACTOR, 1.0) * length) * 1e3, 4)
                    changed = True
    if changed:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                area.tag_redraw()
    return None


def install():
    if _updated not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_updated)


def uninstall():
    if _updated in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_updated)
