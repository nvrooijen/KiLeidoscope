"""EEVEE final renders: fit the camera's clip range to the scene, for depth precision.

EEVEE rasterizes against a depth buffer spread over the camera's whole clip range.
An orthographic camera at Blender's default 0.1..1000 m resolves ~60 um, coarser
than 35 um copper, the 10 um mask sheet and the 1-3 um lifts over it: the board
face hid the copper, or not, depending on the camera height (measured on the
synthetic fixture). Cycles traces rays and has no depth buffer; the viewport
has its own clip range.

For the render only, the scene camera's clip_start/clip_end are narrowed to the
render-visible objects' depth span plus a generous margin, never widened, and
restored when the frame is done. Nothing that was inside the range is clipped:
the margin covers stale bounding boxes and instances outside an object's own box.

A perspective camera's depth step grows with distance^2 / clip_start, so close up the
margin is no help: 150 mm from a board with clip_start 0.1 mm, sheets 2 um apart or less
swapped places (measured, tests/blender/run_render_depth.py), and a film capacitor's
0.5 um metal coat flickered. There clip_start goes to at least half the nearest depth.
That needs the camera where it is in the frame being rendered: at render_pre an animation
still has the frame before (a camera flying in would lose the board), so there only the
margin is applied, and the rest once the render has moved to its frame (`_frame_set`).
"""

import math

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector


MARGIN_M = 1.0  # a 2 m range still resolves ~0.1 um
NEAR_SHARE = 0.5  # perspective: clip_start at least this share of the nearest depth
GEOMETRY = {"MESH", "CURVE", "CURVES", "SURFACE", "META", "FONT", "POINTCLOUD", "VOLUME", "GREASEPENCIL"}
_saved = {}  # camera datablock name -> (clip_start, clip_end) set by the user
_rendering = {}  # scene name -> its view layers fitted in the frame being rendered


def rendered_objects(scene, layer=None):
    """The scene's objects that render (in the view layer named `layer`, else in any used): not hidden themselves, and
    in a collection that renders."""
    names = set()

    def visit(layer):
        if layer.exclude or layer.collection.hide_render:
            return
        names.update(obj.name for obj in layer.collection.objects if not obj.hide_render)
        for child in layer.children:
            visit(child)

    for view_layer in scene.view_layers:
        if view_layer.use if layer is None else view_layer.name == layer:
            visit(view_layer.layer_collection)
    return [obj for obj in scene.objects if obj.name in names]


# An object's box: the corners of its six faces, in Object.bound_box's order.
FACES = ((0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (3, 2, 6, 7), (0, 3, 7, 4), (1, 2, 6, 5))


def view_sides(scene, camera):
    """The four sides of a perspective camera's view, as normals pointing into it (camera space, through its eye)."""
    frame = camera.data.view_frame(scene=scene)
    middle = sum(frame, Vector())
    sides = [frame[k].cross(frame[(k + 1) % 4]).normalized() for k in range(4)]
    return [side if side.dot(middle) > 0 else -side for side in sides]


def nearest_in_view(box, sides):
    """Nearest depth of the part of `box` (8 corners, camera space) inside the view; inf if none is."""
    axes = Matrix((box[4] - box[0], box[3] - box[0], box[1] - box[0])).transposed()
    try:
        if all(0 <= t <= 1 for t in axes.inverted() @ -box[0]):
            return 0.0  # the eye is in the box
    except ValueError:
        pass  # a flat box
    low = math.inf
    for face in FACES:
        corners = [box[k] for k in face]
        for side in sides:
            kept = []
            for k, here in enumerate(corners):
                last = corners[k - 1]
                d_last, d_here = side.dot(last), side.dot(here)
                if (d_last >= 0) != (d_here >= 0):
                    kept.append(last.lerp(here, d_last / (d_last - d_here)))
                if d_here >= 0:
                    kept.append(here)
            corners = kept
        low = min([low] + [-corner.z for corner in corners])
    return low


def depth_range(scene, camera, depsgraph=None):
    """Nearest and farthest depth (m, along the view axis) of render-visible geometry. For a perspective camera the
    nearest is that of the part in view: a wall that runs on behind the camera is as near as what shows of it.
    `depsgraph`: a render's, everything taken where it is in the frame that renders."""
    def now(obj):
        return obj if depsgraph is None else obj.evaluated_get(depsgraph)

    seen = now(camera)
    to_camera = seen.matrix_world.inverted()
    boxes = []

    def visit(obj, matrix, level):
        if obj.instance_type == "COLLECTION" and obj.instance_collection is not None and level < 8:
            offset = matrix @ Matrix.Translation(-Vector(obj.instance_collection.instance_offset))
            for child in obj.instance_collection.all_objects:
                visit(child, offset @ now(child).matrix_world, level + 1)
        if obj.type not in GEOMETRY:
            return
        box = [to_camera @ (matrix @ Vector(corner)) for corner in now(obj).bound_box]
        depths = [-corner.z for corner in box]
        boxes.append((min(depths), max(depths), box))

    for obj in rendered_objects(scene, depsgraph.view_layer.name if depsgraph is not None else None):
        if obj != camera:
            visit(obj, now(obj).matrix_world, 0)
    low = min((box[0] for box in boxes), default=math.inf)
    high = max((box[1] for box in boxes), default=-math.inf)
    if camera.data.type == "PERSP" and boxes:
        sides, low = view_sides(scene, seen), math.inf
        for nearest, _farthest, box in sorted(boxes, key=lambda item: item[0]):
            if nearest >= low:
                break
            low = min(low, nearest_in_view(box, sides))
    return low, high


def fit(scene, depsgraph=None, close=True):
    """Narrow the scene camera's clip range for this frame; returns the range set, or None. `depsgraph`: as for
    `depth_range`. `close` False: by the margin alone, which a frame's move of the camera stays within."""
    camera = scene.camera
    if scene.render.engine != "BLENDER_EEVEE" or camera is None or camera.type != "CAMERA":
        return None
    data = camera.data
    low, high = depth_range(scene, camera, depsgraph)
    if not math.isfinite(low):
        return None
    near = max(data.clip_start, low - MARGIN_M)
    if data.type == "PERSP" and close:
        near = max(near, low * NEAR_SHARE)
    far = min(data.clip_end, high + MARGIN_M)
    if far <= near or (near, far) == (data.clip_start, data.clip_end):
        return None
    _saved.setdefault(data.name, (data.clip_start, data.clip_end))
    data.clip_start, data.clip_end = near, far
    return near, far


def restore():
    for name, (near, far) in _saved.items():
        data = bpy.data.cameras.get(name)
        if data is not None:
            data.clip_start, data.clip_end = near, far
    _saved.clear()


@persistent
def _render_pre(scene, *_unused):
    restore()  # a cancelled frame may not have reached render_post
    fit(scene, close=False)  # (an animation's objects are still where the frame before had them)
    _rendering[scene.name] = set()


@persistent
def _frame_set(scene, depsgraph=None, *_unused):
    """The render has moved to its frame: the range by where everything is in it, once per view layer (the other
    moments motion blur asks for keep the frame's). Blender takes a handler's change into the frame."""
    fitted = _rendering.get(scene.name)
    if fitted is None or depsgraph is None or depsgraph.mode != "RENDER" or depsgraph.view_layer.name in fitted:
        return
    fitted.add(depsgraph.view_layer.name)
    restore()
    fit(scene, depsgraph)


@persistent
def _render_done(_scene, *_unused):
    _rendering.clear()
    restore()


HANDLERS = (("render_pre", _render_pre), ("frame_change_post", _frame_set), ("render_post", _render_done),
            ("render_cancel", _render_done), ("render_complete", _render_done))


def install():
    """Idempotent, and replaces handlers left by an earlier copy of this module."""
    uninstall()
    for event, handler in HANDLERS:
        getattr(bpy.app.handlers, event).append(handler)


def uninstall():
    for event, _ in HANDLERS:
        handlers = getattr(bpy.app.handlers, event)
        for handler in [h for h in handlers if getattr(h, "__module__", None) == __name__]:
            handlers.remove(handler)
