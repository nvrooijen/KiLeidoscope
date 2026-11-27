"""Component objects' Outliner names, and finding those objects by footprint id.

A footprint's objects are named after what KiCad shows: its frame Empty "R12", its
placeholder box "R12 · R_0603_1608Metric (box)" and its model parts "R12 ·
R_0603_1608Metric", "R12 · R_0603_1608Metric 2". Boards 2 to 4 carry their slot behind the
reference, "R12 B2 · R_0603_1608Metric", as two boards share references and Blender names are
global. The names follow a changed reference, so code finds the objects by the ids they
carry, never by name.
"""

import re
from pathlib import PureWindowsPath

import bpy
from mathutils import Matrix

from .objects import lookup
from .state import board, slot_prefix

NAME_BYTES = 63  # Blender's longest object name
_SUFFIX = re.compile(r"\.\d{3,}$")  # Blender's ".001" on a taken name

FRAME = "frame"
PLACEHOLDER = "placeholder"
MODEL = "model"
WIRE = "wire"  # a wire's conductor or jacket (wires.py): (WIRE, footprint id, pad id, piece)


def _tagged(reference):
    """"R12", board 2's "R12 B2" (not a view-only board's, renamed when imported)."""
    prefix = slot_prefix(board.slot)
    return (reference or "?") + (f" {prefix.strip()}" if prefix and board.name_prefix == prefix else "")


def tagged(reference):
    """The reference as KiLeidoscope shows it: "R12", board 2's "R12 B2"."""
    return _tagged(reference)


def label(reference, model_paths):
    """"R12 · R_0603_1608Metric": the reference and the first 3D model's file name."""
    stem = next((PureWindowsPath(path).stem for path in model_paths if path), "")
    reference = _tagged(reference)
    return f"{reference} · {stem}" if stem else reference


def frame_name(reference):
    return _fit(_tagged(reference))


def placeholder_name(reference, model_paths):
    return _fit(label(reference, model_paths), " (box)")


def model_name(reference, model_paths, part):
    return _fit(label(reference, model_paths), "" if part == 0 else f" {part + 1}")


def part_name(reference, part, index):
    """"R12 · R_0603_1608Metric (part)", "... (part) 2": a library part's objects (parts.py),
    told from KiCad's model parts of the same name."""
    return _fit(f"{_tagged(reference)} · {part}", " (part)" + ("" if index == 0 else f" {index + 1}"))


def wire_name(reference, number, piece):
    """"J1 · wire 1 conductor", "J1 · wire 1 jacket": a wire's objects (wires.py)."""
    return _fit(f"{_tagged(reference)} · wire {number or '?'}", f" {piece}")


def _fit(name, tail=""):
    """`name` + `tail` in Blender's name length (a long model name gives way)."""
    room = NAME_BYTES - len(tail.encode())
    return name.encode()[:room].decode(errors="ignore") + tail


def key_of(obj):
    """(FRAME | PLACEHOLDER, footprint id), (MODEL, footprint id, part) or (WIRE, footprint
    id, pad id, piece), or None."""
    if obj.get("kls_footprint") == 1:
        return FRAME, obj.get("kls_id")
    if obj.get("kls_footprint_placeholder") == 1:
        return PLACEHOLDER, obj.get("kls_footprint_id")
    if obj.get("kls_wire_fp_id") is not None:
        return WIRE, obj["kls_wire_fp_id"], obj.get("kls_wire_pad"), obj.get("kls_wire_piece")
    footprint_id = obj.get("kls_model_fp_id")
    if footprint_id is None:
        return None
    part = obj.get("kls_model_part")
    if part is None:  # saved before parts had labels: "KLS model <id> <part>"
        tail = obj.name.rpartition(" ")[2]
        part = int(tail) if tail.isdigit() else -1
    return MODEL, footprint_id, int(part)


def find(*key):
    """The board's object for `key` (see `key_of`), or None."""
    pointer = board.collection.as_pointer()
    if board.component_names_of != pointer:
        _index(pointer)
    obj = lookup(board.component_names.get(key, ""))
    if obj is not None and key_of(obj) == key:
        return obj
    if key in board.component_names:  # renamed or removed since (the Outliner, a view-only board)
        _index(pointer)
        obj = lookup(board.component_names.get(key, ""))
    return obj


def remember(obj):
    """After creating or renaming a component object."""
    key = key_of(obj)
    if key is not None:
        board.component_names[key] = obj.name


def rename(obj, name):
    """Give `obj` its label. Blender adds ".001" to a taken name (two parts on one
    reference, R12 and R13 swapped): kept until the plain name is free."""
    stripped = _SUFFIX.sub("", obj.name)
    suffixed = stripped != obj.name and name.startswith(stripped)
    if obj.name != name and not (suffixed and name in bpy.data.objects):
        obj.name = name
    remember(obj)


def attach(obj, frame, local):
    """Parent `obj` to its footprint's frame at `local` (in the frame's axes): the Outliner
    shows it inside "R12", and it follows the frame (a move, a fold) by itself."""
    if obj.parent != frame:
        obj.parent = frame
        # a fold keyed on it before parts had frames; a library part's drivers are its own (parts.py)
        if obj.animation_data is not None and obj.get("kls_library_part") != 1:
            obj.animation_data_clear()
        for key in ("kls_flat_matrix", "kls_folded_matrix"):
            obj.pop(key, None)
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.matrix_basis = local


def _index(pointer):
    board.component_names = {}
    board.component_names_of = pointer
    for obj in board.collection.all_objects:
        key = key_of(obj)
        if key is not None:
            board.component_names[key] = obj.name
