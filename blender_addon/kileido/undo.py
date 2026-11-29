"""Ctrl+Z and redo keep the boards.

Blender's undo reads back the data a step changed, and more: a changed object can bring its
collection, node groups and neighbours along. The data comes back under the same names, but
every Python reference the add-on held to it is dead (ReferenceError). So, just before an
undo or redo step, each loaded board's data is noted by name (`_before`), and right after it
the board takes its data back by those names (`_after`, run before every other undo handler)
and forgets what it kept of the old data by address or as last applied. Nothing is built
again: the step brought back the objects with the settings they were built from.

A board starts over (its state reset, a live KiCad asked for it again) only when the step
took its collection away (undone past its first load). A board whose KiCad
sent a change after the step is asked for again too: the undo took that change back in
Blender, not in KiCad. Each change KiCad sends is counted (`stamp`) on the board and on its
collection, where an undo takes the count back with what it undoes.
"""

import bpy

from .state import SLOTS, board, boards, log, using

STAMP = "kls_frame_stamp"  # on a board collection: the KiCad frames applied to it (BoardState.frame_stamp)
_names = {}  # slot -> its board's data by name just before an undo or redo step (None: already freed)
_remake = set()  # slots whose materials or node groups a step took away: made again after it (`_remade`)


def stamp():
    """KiCad changed the current board (apply.apply_frame): counted in Python and on its
    collection."""
    board.frame_stamp += 1
    if board.collection is not None:
        board.collection[STAMP] = board.frame_stamp


def _noted(held):
    """The names of a board's data, or None when some of it is freed already."""
    try:
        return {"collection": held.collection.name,
                "materials": {role: material.name for role, material in held.materials.items()
                              if material is not None},
                "groups": {role: group.name for role, group in held.groups.items() if group is not None},
                "mask_images": {side: (image.name, bounds) for side, (image, bounds) in held.mask_images.items()
                                if image is not None},
                "relief_images": {side: (image.name, bounds) for side, (image, bounds) in held.relief_images.items()
                                  if image is not None},
                "silk": {side: entry["image"].name for side, entry in held.silk.items()
                         if entry.get("image") is not None}}
    except ReferenceError:  # freed before this step (nothing noticed yet): it starts over after it
        return None


@bpy.app.handlers.persistent
def _before(*_):
    _names.clear()
    for slot in SLOTS:
        if boards[slot].collection is not None:
            _names[slot] = _noted(boards[slot])


@bpy.app.handlers.persistent
def _after(*_):
    from . import live  # (live imports the modules that import this one)
    for slot, names in tuple(_names.items()):
        with using(slot):
            collection = bpy.data.collections.get(names["collection"]) if names else None
            if collection is None:  # undone past its first load (or freed before the step)
                log("an undo or redo took the board's data away; state reset, resync requested")
                board.reset()
                live.request_resync()
                continue
            _rebind(collection, names)
            if collection.get(STAMP, 0) != board.frame_stamp:
                log("an undo or redo took back a change KiCad sent; resync requested")
                live.request_resync()
    _names.clear()


def _remade():
    """After a step that took some of a board's materials or node groups away: made again by
    name (the ones found are kept as they are)."""
    from . import materials, nodes
    for slot in tuple(_remake):
        with using(slot):
            if board.collection is not None:
                kept = dict(board.materials)
                board.groups = nodes.ensure_all()
                materials.create_all()  # the shared ones, found or made by name
                board.materials = {**board.materials, **kept}
    _remake.clear()
    return None


def _rebind(collection, names):
    """The current board takes its data back by name. A material or node group made after
    the step (by a snapshot the step took back) is made again by its name once the step is
    over (`_remade`: making data inside an undo handler crashes Blender 5.1's depsgraph); a
    layer's copper material is made again on its first use (materials.layer_material)."""
    from . import cut, laminate, parts
    board.collection = collection
    found = {role: bpy.data.materials.get(name) for role, name in names["materials"].items()}
    board.materials = {role: material for role, material in found.items() if material is not None}
    groups = {role: bpy.data.node_groups.get(name) for role, name in names["groups"].items()}
    board.groups = {role: group for role, group in groups.items() if group is not None}
    if len(board.materials) < len(found) or len(board.groups) < len(groups):
        _remake.add(board.slot)
        if not bpy.app.timers.is_registered(_remade):
            bpy.app.timers.register(_remade, first_interval=0.0)
    for key in ("mask_images", "relief_images"):
        setattr(board, key, {side: (bpy.data.images[name], bounds) for side, (name, bounds) in names[key].items()
                             if name in bpy.data.images})
    for side in tuple(board.silk):
        image = bpy.data.images.get(names["silk"].get(side, ""))
        if image is None:
            board.silk.pop(side)
        else:
            board.silk[side]["image"] = image
    # What was kept of the old data by address or as last applied: found again when next needed
    board.object_index, board.object_index_of = {}, 0
    board.component_names, board.component_names_of = {}, 0
    board.mask_open = {}
    board.footprint_state.clear()
    swapped, board.swapped = board.swapped, {}
    parts.adopt()  # the library parts the step left in place are the board's
    for footprint_id, entry in swapped.items():  # a part the step took away: KiCad's model is back
        if footprint_id not in board.swapped:
            if entry.get("kicad"):
                board.model_objects_by_fp[footprint_id] = list(entry["kicad"])
            else:
                board.model_objects_by_fp.pop(footprint_id, None)
                board.model_bound.discard(footprint_id)
    laminate.forget()
    cut.invalidate()


def install():
    """Its handlers first, ahead of every other module's: theirs read the board's data."""
    for handlers, function in ((bpy.app.handlers.undo_pre, _before), (bpy.app.handlers.redo_pre, _before),
                               (bpy.app.handlers.undo_post, _after), (bpy.app.handlers.redo_post, _after)):
        if function in handlers:
            handlers.remove(function)
        handlers.insert(0, function)


def uninstall():
    for handlers, function in ((bpy.app.handlers.undo_pre, _before), (bpy.app.handlers.redo_pre, _before),
                               (bpy.app.handlers.undo_post, _after), (bpy.app.handlers.redo_post, _after)):
        if function in handlers:
            handlers.remove(function)
    if bpy.app.timers.is_registered(_remade):
        bpy.app.timers.unregister(_remade)
    _names.clear()
    _remake.clear()
