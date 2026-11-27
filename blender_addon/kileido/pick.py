"""Click picking: which KiCad item is under the mouse (for selecting it in KiCad).

A ray from the view passes overlays and highlights (mask, silkscreen, glow boxes,
solder, drill walls) and stops at the first KiCad item. The hit object says what
kind of item it is; its source mesh (the frames KiLeidoscope received) says which one:
point-to-segment distance for tracks, point in polygon for pads, nearest via.
Only the live board picks: view-only boards are not in KiCad. With the board cut open
(cut.py), the ray only counts where it runs through the side that is shown.
"""

import bpy
import numpy as np

from . import cut, fold, footprints, poses, wire_paths
from .objects import OUTLINE, lookup, read_attribute, read_coordinates, read_edges, role
from .state import SLOTS, board, boards, using

SKIP_PREFIXES = ("KLS overlay", "KLS footprint highlight")
WIRE, WIRE_PAD = "kls_wire_fp_id", "kls_wire_pad"  # on a wire's objects (wires.py): its footprint, its pad
TOLERANCE_M = 5e-6
STEP_M = 1e-7  # past a hit that is not an item, to the next one
FAR_M = 1e6  # a ray without an end


def _local_xy(obj, location):
    return np.array(tuple(obj.matrix_world.inverted() @ location)[:2])


def _track_at(obj, point):
    mesh = obj.data
    count = len(mesh.vertices)
    if count < 2:
        return None
    coords = read_coordinates(mesh)[:, :2].astype(np.float64)
    widths = read_attribute(mesh, "width", np.float32)
    items = read_attribute(mesh, "item", np.int32)
    start, end = coords[0::2], coords[1::2]
    span = end - start
    length = np.maximum((span * span).sum(axis=1), 1e-30)
    t = np.clip(((point - start) * span).sum(axis=1) / length, 0.0, 1.0)
    distance = np.hypot(*(start + t[:, None] * span - point).T)
    margin = distance - widths[0::2] / 2
    best = int(np.argmin(margin))
    return int(items[2 * best]) if margin[best] <= TOLERANCE_M else None


def _pad_at(obj, point):
    """Even-odd point in polygon over each pad's rings (its hole rings included)."""
    mesh = obj.data
    count = len(mesh.vertices)
    if not count or not len(mesh.edges):
        return None
    coords = read_coordinates(mesh)[:, :2].astype(np.float64)
    items = read_attribute(mesh, "item", np.int32)
    edges = read_edges(mesh)
    a, b = coords[edges[:, 0]], coords[edges[:, 1]]
    straddles = (a[:, 1] > point[1]) != (b[:, 1] > point[1])
    with np.errstate(divide="ignore", invalid="ignore"):
        cross_x = a[:, 0] + (point[1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
    crossing = straddles & (point[0] < cross_x)
    counts = np.bincount(items[edges[:, 0]][crossing], minlength=items.max() + 1)
    inside = np.flatnonzero(counts % 2 == 1)
    return int(inside[0]) if len(inside) else None


def _via_at(obj, point):
    mesh = obj.data
    count = len(mesh.vertices)
    if not count:
        return None
    diameters = read_attribute(mesh, "diameter", np.float32)
    distance = np.hypot(*(read_coordinates(mesh)[:, :2] - point).T)
    best = int(np.argmin(distance - diameters / 2))
    return best if distance[best] <= diameters[best] / 2 + TOLERANCE_M else None


def _item_on_copy(copy, depsgraph, location, face):
    """A hit on a flex board's copy (fold.py): the item at the same place on the flat original."""
    original = lookup(copy["kls_folded_from"])
    if original is None:
        return None, True  # a stiffener: in the way, but no KiCad item
    flat = fold.flat_point(copy, depsgraph, location, face)  # in the board root's space
    return _item(original, poses.to_world() @ flat) if flat is not None else (None, True)


def _item(obj, location):
    """(KiCad id or None, stop): stop=True ends the ray even without an item."""
    if obj.get("kls_phase_ids") is not None:  # just above the copper it measures
        return list(obj["kls_phase_ids"]) or None, True
    ids = list(obj.get("kls_ids", ()))
    placement = obj.get("kls_copper")
    if placement:
        kind = placement[1]
        if kind == "zones":  # the ray hit the fill itself (holes are open), so it is this pour
            return (ids[0] if ids else None), True
        finder = _track_at if kind == "tracks" else _pad_at
        index = finder(obj, _local_xy(obj, location))
        return (ids[index] if index is not None and index < len(ids) else None), index is not None
    if role(obj.name) == "KLS vias":
        index = _via_at(obj, _local_xy(obj, location))
        return (ids[index] if index is not None and index < len(ids) else None), index is not None
    if obj.get("kls_model_fp_id") is not None:
        return obj["kls_model_fp_id"], True
    if obj.get(WIRE) is not None:  # a wire: its pad (KiCad selects the pad; Blender, the wire)
        return obj.get(WIRE_PAD), True
    if obj.get("kls_footprint_placeholder") == 1:
        return obj.get("kls_footprint_id"), True
    if role(obj.name) == OUTLINE:
        return None, True
    return None, False  # overlays, highlights, solder, drill walls: look further


def describe(item_id):
    """"track", "via", "pad", "component" or "item", for the status bar."""
    if isinstance(item_id, list):
        return "a differential pair" if len(item_id) > 2 else "a pair's component or track"
    found = footprints.pad(item_id)
    if found is not None:  # "pad 3 of J1 (USB_D+)"
        frame, number, net = found
        name = f"pad {number}" if number else "an unnumbered pad"
        return f"{name} of {frame.get('kls_reference', '?')} ({net or 'no net'})"
    collection = board.collection
    if collection is not None:
        for obj in tuple(collection.all_objects):
            if item_id in list(obj.get("kls_ids", ())):
                placement = obj.get("kls_copper")
                if placement:
                    return {"tracks": "a track", "pads": "a pad's component", "zones": "a pour"}.get(placement[1], "an item")
                if role(obj.name) == "KLS vias":
                    return "a via"
    return "a component"


def item_at(scene, depsgraph, origin, direction, max_hits=32):
    """The KiCad id under a view ray on the board worked on, or None; a list of ids for a
    dynamic-phase ribbon (the pair's copper) or marker (its pads, or the track where it runs
    out of phase)."""
    found = board_at(scene, depsgraph, origin, direction, max_hits, only=board.slot)
    return found[1] if found is not None else None


def _slot_of(obj, slots):
    """The live board (slot) `obj` belongs to, among `slots`, or None: what it hangs from, at
    the top, is that board's root Empty (poses.ROOT_TAG); a view-only board's root has no tag."""
    top = obj
    while top.parent is not None:
        top = top.parent
    slot = top.get(poses.ROOT_TAG)
    return slot if slot in slots else None


def live_slot(obj):
    """The live board `obj` belongs to, or None (a view-only board's, the studio's, the user's)."""
    return _slot_of(obj, [slot for slot in SLOTS if boards[slot].loaded])


def footprint_frame(item_id):
    """The footprint Empty of KiCad id `item_id` on the board in use (`using`), or None: a
    track, a via, a pour, a pad (its id is the pad's own)."""
    if not isinstance(item_id, str) or board.collection is None:
        return None
    group = next((child for child in board.collection.children if child.get("kls_group") == "components"), None)
    if group is None:
        return None
    return next((obj for obj in group.objects if obj.get("kls_footprint") == 1 and obj.get("kls_id") == item_id),
                None)


def select_part(context, item_id, hit=None, extend=False):
    """Select in Blender too the part KiCad id `item_id` names, on the board in use: its
    footprint Empty and what hangs from it, the clicked object (`hit`) active, so the
    Outliner shows it, Properties its materials, and Frame Selected, Local View and Hide work
    on it; a clicked wire (`hit`), its conductor and jacket only. Without `extend`, Blender's
    selection is cleared first, as Blender's own click does. Returns the Empty, or None when
    the item is no part (a wire too)."""
    view_layer = context.view_layer
    if not extend:
        for obj in tuple(context.selected_objects):
            obj.select_set(False)
    if hit is not None and hit.get(WIRE) is not None:  # a wire: its conductor and jacket, the one clicked active
        chosen = [obj for obj in board.collection.all_objects  # (its paths: only the one it bends by, below)
                  if obj.get(WIRE) == hit[WIRE] and obj.get(WIRE_PAD) == hit.get(WIRE_PAD)
                  and obj.get("kls_wire_piece") not in (wire_paths.PATH, wire_paths.ROUTE)
                  and obj.visible_get(view_layer=view_layer)]
        path = wire_paths.path_for(hit)  # its path too, active (Tab bends it)
        if path is None and hit.get("kls_wire_piece") == "cable":  # a cable's model: the cable's own path
            path = wire_paths.find(hit[WIRE], hit.get(WIRE_PAD), wire_paths.ROUTE)
        elif path is None:  # an end item, an along item: its wire's path (not the library's shared mesh)
            jacket = next((obj for obj in chosen if obj.get("kls_wire_piece") == "jacket"), None)
            path = wire_paths.path_for(jacket) if jacket is not None else None
        if path is not None and path.visible_get(view_layer=view_layer) and path not in chosen:
            chosen.append(path)
        for obj in chosen:
            obj.select_set(True)
        if hit in chosen:
            view_layer.objects.active = path if path in chosen else hit
            # the wire clicked, for the Wires column (wires.chosen): a twisted pair's shared path is
            # its first wire's, active though the second was clicked
            context.scene[wire_paths.CHOSEN] = f"{hit[WIRE]}/{hit.get(WIRE_PAD)}"
            _show_in_outliners(context)
        return None
    frame = footprint_frame(item_id)
    if frame is None:
        return None
    chosen = [obj for obj in (frame, *frame.children_recursive) if obj.visible_get(view_layer=view_layer)]
    if not chosen:
        return None
    for obj in chosen:
        obj.select_set(True)
    view_layer.objects.active = hit if hit in chosen else chosen[0]
    _show_in_outliners(context)
    return frame


def _show_in_outliners(context):
    """Unfold every shown Outliner to the active object and scroll it into view."""
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            region = next((region for region in area.regions if region.type == "WINDOW"), None) \
                if area.type == "OUTLINER" else None
            if region is not None:
                try:  # a convenience: the click's KiCad selection must still go out
                    with context.temp_override(window=window, area=area, region=region):
                        bpy.ops.outliner.show_active()
                except RuntimeError:
                    pass


def board_at(scene, depsgraph, origin, direction, max_hits=32, only=None, space=None):
    """(slot, KiCad id or None, object hit) of the first live board a view ray meets
    (`only`: that board's), with the item there as `item_at` gives it; None when it meets
    none. With `space` (the clicked 3D View), the ray passes what that view does not show:
    objects outside its Local View, or hidden with H (the scene's ray sees them all)."""
    slots = [slot for slot in SLOTS if boards[slot].loaded and (only is None or slot == only)]
    if not slots:
        return None
    direction = direction.normalized()
    span = cut.shown_span(scene, origin, direction)
    if span is None:
        return None
    start, end = span
    origin = origin + direction * start
    reach = FAR_M if end is None else end - start
    for _ in range(max_hits):
        if reach <= 0:
            return None
        hit, location, _normal, _index, obj, _matrix = scene.ray_cast(depsgraph, origin, direction, distance=reach)
        if not hit:
            return None
        shown = space is None or obj.visible_get(viewport=space)
        slot = _slot_of(obj, slots) if shown and not role(obj.name).startswith(SKIP_PREFIXES) \
            and "highlight" not in obj.name else None
        if slot is not None:
            with using(slot):
                item, stop = _item_on_copy(obj, depsgraph, location, _index) if obj.get("kls_folded_from") is not None \
                    else _item(obj, location)
            if item is not None or stop:
                return slot, item, obj
        reach -= (location - origin).length + STEP_M
        origin = location + direction * STEP_M
    return None
