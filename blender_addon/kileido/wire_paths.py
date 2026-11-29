"""Wires bent by hand (Bend by hand: click a wire, Tab, move its path's points).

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
- Not wanted (its wire gone): hidden (PARKED), kept, so a part deleted in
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

GROUP ="KLS_WirePath_v5"  # (v5: a cable's core on through it along Route; v4: the seam rule only at the seam; v3: Inner and Plated, a trimmed end, a pair easing in and finishing)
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
CHOSEN = "kls_wire_chosen"  # on the scene: the wire last clicked ("footprint id/pad id"), its path maybe another's
LEAD = "kls_path_lead"  # on a wire's jacket: its length not along the path (m), as Length counts it
AXIS, AXIS_START = "kls_path_axis", "kls_path_axis_start"  # on a bent wire's mesh: its rings' middles, firsts
RESOLUTION = 64  # a path's points drawn per Bezier section (Blender's 12 show as straight pieces)
MOUTH = "kls_path_mouth"  # on a cable's path: where its mouth was placed (its start, its heading: 6 numbers)
RUN_ON = "kls_path_run_on"  # on a wire's jacket: how far it runs on straight past its path's end (m)
FACTOR = "kls_path_factor"  # on a wire's jacket: its length along the path per metre of path (a pair's: > 1)
SIDES = 24  # round a wire (wires.SIDES)
PIN_SHARE = 0.4  # of a path's length: how far a moved start's correction fades out
STEP_M = 0.5e-3  # a single wire's points along its path
STUB_M = 0.1e-3  # the conductor past the jacket at the far end: its cut end shows
MIN_PATH_M = 0.5e-3
_sync_due = False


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


def _fingerprint(controls):
    """Bezier points ((co, left, right, left kind, right kind), the footprint's frame) as JSON,
    to the micrometre (as Blender keeps them); an automatic handle's place left out (Blender
    works it out)."""
    rows = []
    for co, left, right, left_kind, right_kind in controls:
        row = [[round(float(np.float32(value)), 6) for value in co]]
        for handle, kind in ((left, left_kind), (right, right_kind)):
            row.append(kind if kind in ("AUTO", "VECTOR") else [round(float(np.float32(value)), 6) for value in handle])
        rows.append(row)
    return json.dumps(rows)


def _made(path):
    """The path's points as JSON (`_fingerprint`), to tell whether they were shaped since made."""
    spline = path.data.splines[0] if path.data.splines else None
    kinds = [(point.handle_left_type, point.handle_right_type) for point in spline.bezier_points] if spline else []
    return _fingerprint([(*point, *kind) for point, kind in zip(_points(path), kinds)])


def shaped(path):
    """Shaped by hand since it was made (or stretched)."""
    return path.get(MADE) != _made(path)


def start_of(path):
    """Where the path starts and the way it heads there (unit), in its footprint's frame:
    (numpy (3,), numpy (3,)), or None."""
    points = _points(path)
    if len(points) < 2:
        return None
    start = np.array(points[0][0], dtype=float)
    heading = np.array(points[0][2], dtype=float) - start  # (its handle; a vector handle: towards the next point)
    if np.linalg.norm(heading) < 1e-9:
        heading = np.array(points[1][1], dtype=float) - start
    size = float(np.linalg.norm(heading))
    return (start, heading / size) if size > 1e-12 else None


def pin_start(path, start, ahead):
    """A path shaped by hand kept starting at `start` heading `ahead` (unit; the footprint's
    frame), as a cable's from a plugged housing's mouth: its first point moved there, its handles
    turned along `ahead`, as long as they were; the rest of its shape kept. True when it moved.
    Open in Edit Mode, it waits (`_deferred`: the wires again once out of it)."""
    found = start_of(path)
    start, ahead = np.asarray(start, dtype=float), np.asarray(ahead, dtype=float)
    if found is None or (np.allclose(found[0], start, atol=1e-7) and np.allclose(found[1], ahead, atol=1e-6)):
        return False
    if _editing(path):
        _defer(path)
        return False
    co, left, right = (np.array(value, dtype=float) for value in _points(path)[0])
    out, back = max(float(np.linalg.norm(right - co)), 1e-6), max(float(np.linalg.norm(left - co)), 1e-6)
    inverse = path.matrix_basis.inverted()
    first = path.data.splines[0].bezier_points[0]
    first.handle_left_type = first.handle_right_type = "ALIGNED"
    first.co = inverse @ Vector(start)
    first.handle_right = inverse @ Vector(start + ahead * out)
    first.handle_left = inverse @ Vector(start - ahead * back)
    return True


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


def straight(start, ahead, length):
    """A straight path's Bezier points: from `start` along `ahead` (unit) for `length` (m),
    its handles a third of the way along, kept on that line."""
    start, ahead = np.asarray(start, dtype=float), np.asarray(ahead, dtype=float)
    third, end = ahead * length / 3.0, start + ahead * length
    return [(start, start - third, start + third, "ALIGNED", "ALIGNED"), (end, end - third, end + third, "ALIGNED",
                                                                            "ALIGNED")]


def curved(start, ahead, end, onward, between=(), straight=0.0):
    """A path's Bezier points from `start` heading `ahead` to `end` heading `onward` (unit), as
    wires.py's `_joined` (its handles a third of the gap long), through `between` points (their
    handles automatic) where given; its last `straight` (m) straight along `onward` (a wire
    running into a cable's core: it enters it on its axis)."""
    start, ahead, end, onward = (np.asarray(value, dtype=float) for value in (start, ahead, end, onward))
    straight = min(max(straight, 0.0), 0.4 * float(np.linalg.norm(end - start)))
    entry = end - onward * straight
    third = float(np.linalg.norm(entry - start)) / 3.0
    points = [(start, start - ahead * third, start + ahead * third, "ALIGNED", "ALIGNED")]
    points += [(np.asarray(at, dtype=float),) * 3 + ("AUTO", "AUTO") for at in between]
    points.append((entry, entry - onward * third, entry + onward * (straight / 3.0 if straight > 1e-9 else third),
                   "ALIGNED", "ALIGNED"))
    if straight > 1e-9:
        points.append((end, end - onward * straight / 3.0, end + onward * straight / 3.0, "ALIGNED", "ALIGNED"))
    return points


def _write(path, controls):
    """The path made anew from Bezier points (`straight`, `curved`), in the footprint's frame."""
    path.matrix_basis = Matrix.Identity(4)
    curve = path.data
    curve.splines.clear()
    spline = curve.splines.new("BEZIER")
    spline.bezier_points.add(len(controls) - 1)
    for point, (co, left, right, left_kind, right_kind) in zip(spline.bezier_points, controls):
        point.handle_left_type, point.handle_right_type = left_kind, right_kind
        point.co = Vector(co)
        if left_kind not in ("AUTO", "VECTOR"):
            point.handle_left = Vector(left)
        if right_kind not in ("AUTO", "VECTOR"):
            point.handle_right = Vector(right)
    path[MADE] = _fingerprint(controls)
    path[WANTED] = length_of(path)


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


_deferred = {}  # board key -> names of its paths left as they were while open in Edit Mode (`_editing`):
#                 that board's wires again after (`_sync`)


def _defer(path):
    """`path`, of the board in use, left as it was while open in Edit Mode (`_deferred`)."""
    _deferred.setdefault(board.board_path or board.board_name, set()).add(path.name)


def _editing(path):
    """The path is open in Edit Mode: its curve is the user's to change now. Writing it from
    here (clearing its splines under the edit) can crash Blender: it waits (`_deferred`)."""
    try:
        return path.mode == "EDIT"
    except ReferenceError:
        return False


def ensure(frame, pad_id, reference, number, start, ahead, length, piece=PATH):
    """The wire's path (`pad_id`'s on `frame`; a pair's first wire's), as wanted now: made when
    missing; while not shaped by hand, straight from `start` along `ahead` (the footprint's
    frame) for `length` (m); shaped, its end moved on or back to `length` when that changed.
    Shown, part of this update (board.touched). `piece`: PATH, or ROUTE (a cable's)."""
    length = max(length, MIN_PATH_M)
    path, made = ensure_shape(frame, pad_id, reference, number, straight(start, ahead, length), piece)
    if not made and shaped(path) and abs(path.get(WANTED, 0.0) - length) > 1e-7:
        if _editing(path):
            _defer(path)
        else:
            _stretch(path, length)
    return path


def ensure_shape(frame, pad_id, reference, number, controls, piece=PATH):
    """The wire's path as wanted now (`ensure`'s, any shape): made from `controls` (Bezier
    points: `straight`, `curved`) when missing, or while not shaped by hand when they
    changed; shaped, kept. (the path, whether it was made anew)."""
    footprint_id = frame["kls_id"]
    path = find(footprint_id, pad_id, piece)
    made = False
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
        _write(path, controls)
        made = True
    else:
        if path.parent != frame:
            components.attach(path, frame, Matrix.Identity(4))
        if not shaped(path) and path.get(MADE) != _fingerprint(controls):
            if _editing(path):
                _defer(path)
            else:
                _write(path, controls)
                made = True
    path.pop(PARKED, None)
    if path.data.resolution_u != RESOLUTION:  # (smooth bends: the wire is swept along what Blender draws)
        path.data.resolution_u = RESOLUTION
    components.rename(path, components.wire_name(reference, number, piece))
    set_visible(path, True)
    if path.show_in_front != path.select_get():  # (a file saved while it was selected: `_front`)
        path.show_in_front = path.select_get()
    board.touched.add(path.name)
    return path, made


def park(path):
    """A path not wanted now: hidden, kept (its wire may come back)."""
    path[PARKED] = 1
    set_visible(path, False)


def reset(footprint_id, pad_id, piece=PATH):
    """Its path made anew from Length and Direction at the next update."""
    path = find(footprint_id, pad_id, piece)
    if path is not None and not _editing(path):
        curve = path.data
        bpy.data.objects.remove(path)
        if curve.users == 0:
            bpy.data.curves.remove(curve)


# --- A wire drawn along its path ------------------------------------------------------------

def hook(obj, path, anchor, offset, turns, radius, extra, step, material=None, inner=None, plated=-1.0,
         ease=0.0, finish=None, finish_radius=None, route=None):
    """`obj` (a wire's conductor or jacket, its mesh the lead's centre line) drawn by GROUP:
    a round of `radius` along the lead and on along `path`, whose start is pinned to `anchor`
    (the footprint's frame, as the wire's mesh); a pair's wire `offset` from its middle there,
    turning `turns` a metre round it; on `extra` past the path's end (below 0: short of it), straight
    along the way it heads there;
    points `step` apart; in `material` (the object's own: what it draws has none of its own),
    past `plated` along it (m; below 0: none) in `inner` (a conductor's copper core).

    A cable's core: `finish` its end (its attach point, pinned there), `finish_radius` its
    distance from the path's end (a pair's: half their attach points' spacing; else 0), the
    twist fitted to end there, coming in from `offset` over `ease` (m). `route` (a cable's
    core): {"path": the cable's path, "up": the cable's up at its mouth (this object's space),
    "at": (across, up) of the core's place in the cable at its mouth (its pair's axis), "around",
    "phase", "twist" (turns a metre), "short" (m: ending this short of the cable's end), "step"}:
    the core on through the cable along its path, its Finish where that starts (live)."""
    modifier = obj.modifiers.get(MODIFIER)
    if modifier is None:
        modifier = obj.modifiers.new(MODIFIER, "NODES")
    group = path_group()
    if modifier.node_group != group:
        modifier.node_group = group
    offset = Vector(offset)
    values = {"Path": path, "Anchor": Vector(anchor), "Offset": offset, "Turns": float(turns),
              "Radius": float(radius), "Extra": float(extra), "Step": float(step), "Material": material,
              "Inner": inner if inner is not None else material, "Plated": float(plated), "Ease": float(ease),
              "Finish": Vector(finish) if finish is not None else Vector(), "Finishing": float(finish is not None),
              "Finish Radius": float(offset.length if finish_radius is None else finish_radius),
              "Routing": float(route is not None)}
    if route is not None:
        values.update({"Route": route["path"], "Route Up": Vector(route["up"]),
                       "Core Axis": Vector((route["at"][0], 0.0, route["at"][1])), "Core Around": float(route["around"]),
                       "Core Phase": float(route["phase"]), "Core Twist": float(route["twist"]),
                       "Route Short": float(route["short"]), "Route Step": float(route["step"])})
    else:
        values.update({"Route": None})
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
    and on along Path, as one line, swept round (Radius, SIDES round, capped, smooth sides;
    in Material, past Plated along it in Inner), with the UV map wires take (U round, V
    along in metres: wire_libraries.UV_MAP).

    Path: its start moved onto Anchor, the move fading out along PIN_SHARE of it; resampled
    every Step; a pair's wire `Offset` from it at its start (square to it), turning Turns a
    metre round it (right-handed about the way on, in its least-twisting frame).

    Finishing (1: a cable's core): its end pinned on Finish (fading in along PIN_SHARE); its
    distance from the path going from Offset's to Finish Radius over Ease, the twist easing
    in after Ease and out at the end, as many turns as Turns gives, give or take what ends it
    on Finish. Its first point dropped (the lead's last); Extra on past its end, or (below 0)
    cut back from it.

    Routing (1: a cable's core, on through the cable): after its Path, on along Route (the
    cable's path, read in this object's space) to Route Short short of its end, resampled every
    Route Step, at its place in the cable: Core Axis's X across and Z up from it (its pair's
    axis), Core Around round that turning Core Twist a metre from Core Phase (radians, from
    across towards up); the cable's frame Route Up up at its mouth, turning along as little as
    it can (as the cable model's own). Finish then is where that starts: live, as Route moves."""
    group = bpy.data.node_groups.get(GROUP)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(GROUP, "GeometryNodeTree")
    group.is_modifier = True
    for socket, kind in (("Geometry", "Geometry"), ("Path", "Object"), ("Anchor", "Vector"), ("Offset", "Vector"),
                         ("Turns", "Float"), ("Radius", "Float"), ("Extra", "Float"), ("Step", "Float"),
                         ("Material", "Material"), ("Inner", "Material"), ("Plated", "Float"), ("Ease", "Float"),
                         ("Finish", "Vector"), ("Finishing", "Float"), ("Finish Radius", "Float"),
                         ("Route", "Object"), ("Routing", "Float"), ("Route Up", "Vector"), ("Core Axis", "Vector"),
                         ("Core Around", "Float"), ("Core Phase", "Float"), ("Core Twist", "Float"),
                         ("Route Short", "Float"), ("Route Step", "Float")):
        group.interface.new_socket(name=socket, in_out="INPUT", socket_type=f"NodeSocket{kind}")
    group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    group.interface.items_tree["Route Step"].default_value = STEP_M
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

    def ramp(value, low, high, interpolation="SMOOTHSTEP"):  # 0 at `low`, 1 at `high`, eased, clamped
        return new("ShaderNodeMapRange", {"Value": value, "From Min": low, "From Max": high, "To Min": 0.0,
                                          "To Max": 1.0}, interpolation_type=interpolation, clamp=True).outputs["Result"]

    def last_of(geometry):
        count = new("GeometryNodeAttributeDomainSize", {"Geometry": geometry}, component="CURVE").outputs["Point Count"]
        return op("SUBTRACT", count, 1)

    index = tree.new("GeometryNodeInputIndex").outputs["Index"]
    along = tree.new("GeometryNodeSplineParameter").outputs["Length"]
    position = tree.new("GeometryNodeInputPosition").outputs["Position"]
    order = "kls_path_order"
    # the lead: the mesh's points, in order
    lead = new("GeometryNodeMeshToPoints", {
        "Mesh": get["Geometry"], "Radius": 0.0,
        "Selection": new("GeometryNodeInputNamedAttribute", {"Name": AXIS_START}, data_type="BOOLEAN").outputs[0],
        "Position": new("GeometryNodeInputNamedAttribute", {"Name": AXIS}, data_type="FLOAT_VECTOR").outputs[0]}
               ).outputs["Points"]
    lead = store(lead, order, index)
    # a cable's core on through the cable: along Route, at its place in it, to Route Short short of its end
    route = new("GeometryNodeObjectInfo", {"Object": get["Route"]}, transform_space="RELATIVE").outputs["Geometry"]
    route_total = new("GeometryNodeCurveLength", {"Curve": route}).outputs["Length"]
    route_trim = new("GeometryNodeTrimCurve", {"Curve": route}, mode="LENGTH")
    put(0.0, route_trim.inputs[4])
    put(op("MAXIMUM", op("SUBTRACT", route_total, get["Route Short"]), 1e-6), route_trim.inputs[5])
    route = new("GeometryNodeResampleCurve", {"Curve": route_trim.outputs["Curve"], "Mode": "Length",
                                              "Length": op("MAXIMUM", get["Route Step"], 1e-5)}).outputs["Curve"]
    route_tangent = tree.new("GeometryNodeInputTangent").outputs["Tangent"]
    route_normal = tree.new("GeometryNodeInputNormal").outputs["Normal"]
    first_tangent, first_normal = at(route, route_tangent, 0), at(route, route_normal, 0)
    route_up = vop("NORMALIZE", vop("SUBTRACT", get["Route Up"], scaled(first_tangent, vop(
        "DOT_PRODUCT", get["Route Up"], first_tangent, output=1))))
    route_turn = op("ARCTAN2", vop("DOT_PRODUCT", vop("CROSS_PRODUCT", first_normal, route_up), first_tangent,
                                   output=1), vop("DOT_PRODUCT", first_normal, route_up, output=1))
    lift = new("ShaderNodeVectorRotate", {"Vector": route_normal, "Axis": route_tangent, "Angle": route_turn},
               rotation_type="AXIS_ANGLE").outputs["Vector"]
    side = vop("CROSS_PRODUCT", route_tangent, lift)
    core_axis = new("ShaderNodeSeparateXYZ", {"Vector": get["Core Axis"]}).outputs
    core_angle = op("ADD", get["Core Phase"], op("MULTIPLY", op("MULTIPLY", get["Core Twist"], 2.0 * math.pi), along))
    core_place = vop("ADD", scaled(side, op("ADD", core_axis["X"], op("MULTIPLY", get["Core Around"],
                                                                        op("COSINE", core_angle)))),
                     scaled(lift, op("ADD", core_axis["Z"], op("MULTIPLY", get["Core Around"], op("SINE", core_angle)))))
    route = new("GeometryNodeSetPosition", {"Geometry": route, "Offset": core_place}).outputs["Geometry"]
    routing = new("FunctionNodeCompare", {"A": get["Routing"], "B": 0.5}, data_type="FLOAT",
                  operation="GREATER_THAN").outputs["Result"]
    finish_at = new("GeometryNodeSwitch", {"Switch": routing, "True": at(route, position, 0), "False": get["Finish"]},
                    input_type="VECTOR").outputs[0]  # (routing: where the core goes on through the cable, live)
    # the path: as the object draws it, in this object's space, resampled; its start on the anchor
    info = new("GeometryNodeObjectInfo", {"Object": get["Path"]}, transform_space="RELATIVE").outputs["Geometry"]
    path = new("GeometryNodeResampleCurve", {"Curve": info, "Mode": "Length", "Length": get["Step"]}).outputs["Curve"]
    total = new("GeometryNodeCurveLength", {"Curve": path}).outputs["Length"]
    pin = op("MAXIMUM", op("MULTIPLY", total, PIN_SHARE), 1e-9)
    moved = vop("SUBTRACT", get["Anchor"], at(path, position, 0))
    path = new("GeometryNodeSetPosition", {"Geometry": path, "Offset": scaled(moved, op(
        "SUBTRACT", 1.0, ramp(along, 0.0, pin)))}).outputs["Geometry"]
    # a pair's wire round it: from Offset at its start; a cable's core's, to its Finish
    total = new("GeometryNodeCurveLength", {"Curve": path}).outputs["Length"]
    tangent = tree.new("GeometryNodeInputTangent").outputs["Tangent"]
    normal = tree.new("GeometryNodeInputNormal").outputs["Normal"]
    binormal = vop("CROSS_PRODUCT", tangent, normal)
    end = last_of(path)
    start_normal, start_binormal = at(path, normal, 0), at(path, binormal, 0)
    end_normal, end_binormal, end_point = at(path, normal, end), at(path, binormal, end), at(path, position, end)
    begin = op("ARCTAN2", vop("DOT_PRODUCT", get["Offset"], start_binormal, output=1),
               vop("DOT_PRODUCT", get["Offset"], start_normal, output=1))
    finish_offset = vop("SUBTRACT", finish_at, end_point)
    finish = op("ARCTAN2", vop("DOT_PRODUCT", finish_offset, end_binormal, output=1),
                vop("DOT_PRODUCT", finish_offset, end_normal, output=1))
    ease = op("MAXIMUM", get["Ease"], 1e-9)
    twisting = op("MAXIMUM", op("SUBTRACT", total, get["Ease"]), 1e-9)  # (the length the twist turns along)
    plain_angle = op("ADD", begin, op("MULTIPLY", op("MULTIPLY", get["Turns"], 2.0 * math.pi), along))
    turned = op("SUBTRACT", finish, begin)
    wanted = op("MULTIPLY", op("MULTIPLY", get["Turns"], 2.0 * math.pi), twisting)
    turned = op("ADD", turned, op("MULTIPLY", 2.0 * math.pi, op("ROUND", op("DIVIDE", op(
        "SUBTRACT", wanted, turned), 2.0 * math.pi))))
    fitted_angle = op("ADD", begin, op("MULTIPLY", turned, ramp(along, get["Ease"], total, "SMOOTHERSTEP")))
    angle = op("ADD", plain_angle, op("MULTIPLY", get["Finishing"], op("SUBTRACT", fitted_angle, plain_angle)))
    near = vop("LENGTH", get["Offset"], output=1)
    far = op("ADD", near, op("MULTIPLY", get["Finishing"], op("SUBTRACT", get["Finish Radius"], near)))
    radius = op("ADD", near, op("MULTIPLY", op("SUBTRACT", far, near), ramp(along, 0.0, ease)))
    round_ = vop("ADD", scaled(normal, op("MULTIPLY", radius, op("COSINE", angle))),
                 scaled(binormal, op("MULTIPLY", radius, op("SINE", angle))))
    path = new("GeometryNodeSetPosition", {"Geometry": path, "Offset": round_}).outputs["Geometry"]
    # exactly from the lead's end, and a cable's core exactly onto its Finish
    end = last_of(path)
    from_start = vop("SUBTRACT", vop("ADD", get["Anchor"], get["Offset"]), at(path, position, 0))
    onto = vop("SUBTRACT", finish_at, at(path, position, end))
    lead_in = op("SUBTRACT", 1.0, ramp(along, 0.0, op("MAXIMUM", ease, pin)))
    lead_out = op("MULTIPLY", get["Finishing"], ramp(along, op("SUBTRACT", total, pin), total))
    path = new("GeometryNodeSetPosition", {"Geometry": path, "Offset": vop(
        "ADD", scaled(from_start, lead_in), scaled(onto, lead_out))}).outputs["Geometry"]
    # its points after the lead's (its first is the lead's last); a cable's core's on through the
    # cable after them (its first is the path's last); then a point Extra past the line's end
    points = new("GeometryNodeCurveToPoints", {"Curve": path}, mode="EVALUATED").outputs["Points"]
    points = new("GeometryNodeDeleteGeometry", {"Geometry": points, "Selection": new(
        "FunctionNodeCompare", {"A": index, "B": 0}, data_type="INT", operation="EQUAL").outputs["Result"]},
                 domain="POINT").outputs["Geometry"]
    points = store(points, order, op("ADD", index, 1.0e6))
    onward = new("GeometryNodeCurveToPoints", {"Curve": route}, mode="EVALUATED").outputs["Points"]
    onward = new("GeometryNodeDeleteGeometry", {"Geometry": onward, "Selection": op(
        "MAXIMUM", op("LESS_THAN", get["Routing"], 0.5), new("FunctionNodeCompare", {"A": index, "B": 0},
                                                              data_type="INT", operation="EQUAL").outputs["Result"])},
                 domain="POINT").outputs["Geometry"]
    onward = store(onward, order, op("ADD", index, 3.0e6))
    so_far = new("GeometryNodeJoinGeometry").outputs["Geometry"]
    for part in (onward, points, lead):
        links.new(part, so_far.node.inputs["Geometry"])
    so_far = new("GeometryNodePointsToCurves", {"Points": so_far, "Weight": new(
        "GeometryNodeInputNamedAttribute", {"Name": order}, data_type="FLOAT").outputs["Attribute"]}).outputs["Curves"]
    end = last_of(so_far)
    last, before = at(so_far, position, end), at(so_far, position, op("SUBTRACT", end, 1))
    heading = vop("NORMALIZE", vop("SUBTRACT", last, before))
    more = new("FunctionNodeCompare", {"A": get["Extra"], "B": 1e-9}, data_type="FLOAT",
               operation="GREATER_THAN").outputs["Result"]
    stub = new("GeometryNodePoints", {"Count": new("GeometryNodeSwitch", {"Switch": more, "True": 1, "False": 0},
                                                   input_type="INT").outputs[0],
                                      "Position": vop("ADD", last, scaled(heading, get["Extra"])),
                                      "Radius": 0.0}).outputs["Points"]
    stub = store(stub, order, 1.0e7)
    joined = new("GeometryNodeJoinGeometry").outputs["Geometry"]
    for part in (stub, onward, points, lead):
        links.new(part, joined.node.inputs["Geometry"])
    line = new("GeometryNodePointsToCurves", {"Points": joined, "Weight": new(
        "GeometryNodeInputNamedAttribute", {"Name": order}, data_type="FLOAT").outputs["Attribute"]}).outputs["Curves"]
    # cut back by -Extra (an end item's jacket stopping short of it)
    whole = new("GeometryNodeCurveLength", {"Curve": line}).outputs["Length"]
    trim = new("GeometryNodeTrimCurve", {"Curve": line}, mode="LENGTH")
    put(0.0, trim.inputs[4])
    put(op("ADD", whole, op("MINIMUM", get["Extra"], 0.0)), trim.inputs[5])
    line = trim.outputs["Curve"]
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
    u, v = circle_capture.outputs["U"], line_capture.outputs["V"]
    face_u = new("GeometryNodeFieldOnDomain", {"Value": u}, data_type="FLOAT", domain="FACE").outputs[0]
    # a quad across the seam: its corners at U 0 (the profile's first point), the quad's others near 1
    seam = op("MULTIPLY", op("LESS_THAN", u, 0.5 / SIDES), op("GREATER_THAN", face_u, 0.4))
    uv = new("ShaderNodeCombineXYZ", {"X": op("ADD", u, seam), "Y": v}).outputs["Vector"]
    mesh = store(mesh, "kls_wire", uv, kind="FLOAT2", domain="CORNER")
    # Material; past Plated along it (a conductor's stripped, tinned end), Inner (its copper)
    mesh = new("GeometryNodeSetMaterial", {"Geometry": mesh, "Material": get["Material"]}).outputs["Geometry"]
    face_v = new("GeometryNodeFieldOnDomain", {"Value": v}, data_type="FLOAT", domain="FACE").outputs[0]
    inside = op("MULTIPLY", op("GREATER_THAN", face_v, get["Plated"]), op("GREATER_THAN", get["Plated"], 0.0))
    mesh = new("GeometryNodeSetMaterial", {"Geometry": mesh, "Selection": inside,
                                           "Material": get["Inner"]}).outputs["Geometry"]
    links.new(mesh, sink.inputs["Geometry"])
    return group


# --- Its length, read a moment after an edit --------------------------------------------------

_in_front = set()  # the paths `_front` drew in front of their wires, by name


def _front():
    """A selected path drawn in front of its wire or cable (it runs inside it: Tab would show
    its points hidden there); back behind it once no longer selected."""
    try:
        selected = [obj for obj in bpy.context.view_layer.objects.selected
                    if obj.type == "CURVE" and obj.get(PIECE) in (PATH, ROUTE)]
    except AttributeError:  # (no view layer at hand)
        return
    names = {obj.name for obj in selected}
    for name in tuple(_in_front - names):
        _in_front.discard(name)
        obj = bpy.data.objects.get(name)
        if obj is not None and obj.show_in_front:
            obj.show_in_front = False
    for obj in selected:
        _in_front.add(obj.name)
        if not obj.show_in_front:
            obj.show_in_front = True


@bpy.app.handlers.persistent
def _updated(_scene, depsgraph):
    """A path's curve changed (shaped by hand, an undo): its wires' Length read a moment after.
    A path selected or no longer: drawn in front of its wire, or behind it again (`_front`)."""
    global _sync_due
    _front()
    if _sync_due:
        return
    if any(isinstance(update.id, bpy.types.Curve) and update.id.get(TAG) for update in depsgraph.updates):
        _sync_due = True
        bpy.app.timers.register(_sync, first_interval=0.25)


def _sync():
    """Each shaped path's length into its wires' Length (no update: their shape is the path's);
    a cable's path whose start moved: the wires again (its mouth goes where the path starts)."""
    global _sync_due
    _sync_due = False
    from . import wires  # (wires imports this module)
    changed = False
    for _ in each_loaded():
        if board.collection is None or board.drop_if_freed("wire sync"):
            continue
        # a cable's path whose start moved: its mouth there, its cores routed into it again; a path
        # left as it was while in Edit Mode, now out of it: the wires again
        held = board.board_path or board.board_name  # (this board's: `_deferred`)
        moved = bool(_deferred.get(held)) and not any(_editing(obj) for obj in board.collection.all_objects
                                                      if obj.type == "CURVE" and obj.get(PIECE) in (PATH, ROUTE))
        if moved:
            _deferred.pop(held, None)
        users = {}
        for obj in board.collection.all_objects:
            path = path_for(obj) if obj.get(PIECE) == "jacket" else None
            if path is not None:
                users.setdefault(path.name, []).append(obj)
        for obj in board.collection.all_objects:
            if obj.type != "CURVE" or obj.get(PIECE) not in (PATH, ROUTE) or obj.get(PARKED):
                continue
            if obj.get(PIECE) == ROUTE:
                start = start_of(obj)
                mouth = obj.get(MOUTH)
                moved |= start is not None and (mouth is None or not np.allclose(np.concatenate(start), list(mouth),
                                                                                 atol=1e-6))
            length = length_of(obj)
            if abs(length - obj.get(WANTED, 0.0)) < 1e-7:
                continue
            obj[WANTED] = length
            if obj.get(PIECE) == ROUTE:  # a cable's: its Cable length, on every wire of it (a joining footprint's too)
                owner = next((item for item in getattr(bpy.context.scene, "kileido_wires", ())
                              if item.footprint_id == obj[FOOTPRINT] and item.board == wires._board_key()), None)
                for item in wires._cable_members(owner) if owner is not None else ():
                    item["cable_length_mm"] = round(length * 1e3, 4)
                    changed = True
                continue
            for jacket in users.get(obj.name, ()):
                item = wires.setting(jacket[FOOTPRINT], jacket[PAD])
                if item is not None and LEAD in jacket:
                    item["length_mm"] = round((jacket[LEAD] + jacket.get(FACTOR, 1.0) * length
                                               + jacket.get(RUN_ON, 0.0)) * 1e3, 4)
                    changed = True
        if moved:
            wires.refresh()
            changed = True
    if changed:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                area.tag_redraw()
    return None


# --- Undo and redo ------------------------------------------------------------------------------

@bpy.app.handlers.persistent
def _undone(*_):
    """An undo or redo step read back the data it changed: what this module held from before is
    dropped (a pending length sync would read freed data: Blender can crash on it). A board
    whose data the step freed starts over (state.drop_if_freed: its live KiCad sends it again,
    and that snapshot builds its wires); one whose data is all still there gets its wires
    again (`_rewire`), as the step left their settings."""
    global _sync_due
    if bpy.app.timers.is_registered(_sync):
        bpy.app.timers.unregister(_sync)
    _sync_due = False
    _in_front.clear()
    _deferred.clear()
    kept = False
    for _ in each_loaded():
        kept |= not board.drop_if_freed("undo")
    if kept and not bpy.app.timers.is_registered(_rewire):
        bpy.app.timers.register(_rewire, first_interval=0.05)


def _rewire():
    """The wires again after an undo or redo step, on each board whose data it left in place."""
    from . import wires  # (wires imports this module)
    for _ in each_loaded():
        try:
            if board.collection is not None and not board.drop_if_freed("undo, wires", resync=True):
                wires.refresh()
        except ReferenceError:  # (freed after all: its next snapshot starts over)
            continue
    return None


def install():
    if _updated not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_updated)
    for handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _undone not in handlers:
            handlers.append(_undone)


def uninstall():
    if _updated in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_updated)
    for handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _undone in handlers:
            handlers.remove(_undone)
