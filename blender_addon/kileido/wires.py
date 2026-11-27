"""Wires soldered into a footprint's plated holes.

So far: KiCad's own wire footprints (Connector_Wire, "SolderWire-0.5sqmm_1x02_P4.6mm_D0.9mm_
OD2.1mm"), recognised by name, get a wire in each plated pad, sized from the name (conductor
D, jacket OD). The tinned conductor runs from just past the solder side up through the hole;
the jacket starts a little above the pad, rises, bends at 3 times its outside (the rule
KiCad's footprint descriptions give) towards the footprint's +Y in KiCad, and runs along the
board. Its colour comes from the pad's net: ground and nets ending in "-" black, supplies
and nets ending in "+" red, others the next colour of a fixed sequence.

Any other plated through-hole pad with nothing in its hole (a DNP part's, one without a
part) takes a wire when clicked and added in the Wires column (`note_click`, `offer`, `add`):
the largest of KiCad's own wires its drill takes, heading away from its footprint's origin.

Direction turns a wire from the footprint's way (`_lead`): a plain through wire about its
hole's axis, a strain relief's or flat wire's past its fixed way, in a level bend.

Two wires whose nets KiCad pairs (a final "+"/"-" or "P"/"N") and whose wires run side by
side twist round each other by default (Twist with: Automatic), as do any two wires chosen
to (Twist with: the other wire) (`_pairs`, `_pair_shape`: its Length rule), each its own
route first, then together, their jackets touching; Twist with: None, both single wires.

A wire is two closed meshes, children of its footprint's frame (components.attach), so they
follow it: the conductor, with the contacts role, which the through-hole solder takes as the
pin in the hole (solder._parts reads wires by WIRE_FOOTPRINT), and the jacket. Neither is a
model part: board.model_objects_by_fp belongs to KiCad's models and library parts, and is
cleared, hidden and rewritten by their code. Wires have no cross-section: the cut plane leaves
them whole (cut.materials), so what makes a wire's look need not be a closed solid; a wire
lying wholly on the removed side is hidden (`follow_cut`), not left standing in front of the cut.

A stranded conductor (the default; Conductor: Solid is one tube) keeps that mesh as the
bundle's round outline the solder takes as the pin, never drawn: a Geometry Nodes modifier
draws in its place the gauge's typical strands (STRANDING) as one tile repeated along it
(`_strands`): round and solid where solder wicks between them (and all along a tinned one's
stripped end), the outer ring round a plain core where a bare one shows them, a plain core
inside the jacket.
"""

import functools
import hashlib
import json
import math
import re

import bpy
import numpy as np
from bpy.props import FloatProperty, StringProperty
from mathutils import Matrix, Vector

from . import components, cut, focus, materials, models, nodes, shading, solder, wire_libraries, wire_paths
from .objects import link_owned, lookup, owned_name, set_visible
from .state import board, boards, each_loaded

SOLDER_WIRE = re.compile(r"^SolderWire-(?P<area>[\d.]+)sqmm_1x\d+(?:_P[\d.]+mm)?_D(?P<d>[\d.]+)mm"
                         r"_OD(?P<od>[\d.]+)mm(?P<relief>_Relief2x|_Relief)?$")
WIRE_PAD = re.compile(r"^SolderWirePad_1x01_SMD_(?P<w>[\d.]+)x(?P<l>[\d.]+)mm$")  # KiCad's SMD pad for a wire
# KiCad's SolderWire footprints' wires (conductor, jacket outside; mm), for a wire pad's wire
KICAD_WIRES = ((0.4, 1.0), (0.5, 1.5), (0.65, 1.7), (0.9, 2.1), (1.25, 2.3), (1.4, 2.7), (1.7, 3.0), (2.0, 3.9),
               (2.4, 3.6), (3.0, 6.0), (3.5, 7.0))
PAD_FILL = 0.5  # a wire pad's wire: the largest of KICAD_WIRES whose conductor is at most this much of its width
DRILL_CLEAR_M = 0.2e-3  # a clicked pad's wire: its conductor this much narrower than the drill at least
                        # (KiCad's own wire footprints: 0.2 to 0.35 mm; 0.9 mm in a 1.15 mm drill)
FOOTPRINT, PAD, PIECE, KEY = solder.WIRE_FOOTPRINT, "kls_wire_pad", "kls_wire_piece", solder.WIRE_KEY
CUT_AWAY = "kls_cut_away"  # on a wire object: hidden, lying wholly on the cut plane's removed side (`follow_cut`)
FLAT = solder.WIRE_FLAT  # on a flat wire's objects: its pad takes a hand-soldered joint
FLAT_FILM_M = 20e-6  # solder under a flat wire's conductor, on the pad
FLAT_TIP = 0.1  # a flat wire's tip this much of the pad's length short of its far end
RAMP_M = 1.5e-3  # past the pad, a flat wire rises from the pad to lie on the board in its jacket
RAMP_STEPS = 8
WIRED = "kls_wired"  # on a footprint's frame while it has wires: no missing-model box (models.placeholder_visible)
WIRED_DNP = "kls_wired_dnp"  # on a DNP footprint's frame while its pads have wires of their own: its model
                             # not drawn, the wires take its place (models.wired_dnp)
CONDUCTOR, JACKET, END = "conductor", "jacket", "end"  # a wire's pieces; END: its end item's objects
MODEL = "cable"  # a cable model's placed objects (wire_libraries cables): pieces of its first core's wire
HOUSING = "housing"  # a plugged housing's placed objects (wire_libraries housings): pieces of its first pad's wire
PLUG = "kls_wire_plug"  # on a wire's conductor and jacket: it starts at a plugged housing's contact (no joint)
PLUG_FAN_MM = 5.0  # a plugged housing's wires into their cable: this far past their bend (Length, to start with)
CABLE_STEPS = 32  # points along a cable core's way from its straight into its model's attach point
CORE_STRAIGHT_M = 2e-3  # a cable core's way in ends this straight: it enters the cable on its axis
CORE_SHORT_M = 0.2e-3  # a cable's core ends this short of the cable's far end (inside a sheath's rounded end)
END_SOURCE = "kls_wire_end_source"  # on an end item's placed object: the collection it was copied from
JACKET_ROLE = "jacket"  # a role the solder reads as body, never as metal (solder._metal_tree)
VERSION = 5  # of the geometry below: a change builds every wire again (5: a look's UV map and colour)
JACKET_GAP_M = 10e-6  # between the conductor and the jacket's inside: no faces shared, no flicker

STRIP_GAP_M = 1.0e-3  # bare conductor between the pad and the jacket
PROTRUDE_M = 1.0e-3  # the conductor past the solder side's face
RISE_M = 1.5e-3  # straight jacket above the strip, before the bend
BEND_TIMES_OD = 3.0  # bend radius: 3 times the jacket's outside (KiCad's wire footprints)
DEFAULT_LENGTH_MM = 30.0  # a wire from the board's face to its cut end, along it
DEFAULT_RUN_MM = 20.0  # a new wire's straight after its route (rounded to ROUND_MM): 30 mm for a plain one
ROUND_MM = 5.0
MIN_RUN_M = 0.5e-3  # a wire set shorter than its route still ends in a short straight
ALIGN_M = 0.1e-3  # a strain-relief hole in line with its pad (KiCad's: straight along the footprint's Y)
SIDES = 24
BEND_STEPS = 16
ARCH_STEPS = 32

# Twisted pairs: two wires on nets KiCad pairs (a final "+"/"-" or "P"/"N") twist round each other
TWISTS_PER_CM = 1.0  # full turns of a twisted pair per cm along it: typical, unverified
PAIR_GAP = 0.005  # of their centre distance, between a pair's jackets: where a wire's rings bend round
                  # the pair's axis, its faces between them reach a little past its round (a cut shows each)
TIGHTEST = math.pi  # a pair's turn at least this many jacket centre distances long: tighter, the two would
                    # cut into each other between where they lie opposite (their helices' closest points)
UNTWISTED_M = 2.0e-3  # straight past the later route's end before the two come together: untwisted at the board
CONVERGE_TIMES = 3.0  # the S in which the two come together: this many times the way each moves in,
CONVERGE_OD = 2.0  # and at least this many jacket centre distances long (no kink in a thick wire)
UNWIND_M = 3.0e-3  # past the shorter wire's end, the longer one's twist eases out over this
PAIR_REACH_M = 15e-3  # two wires twist when their straights run side by side at most this far apart
PARTNER = "kls_partner"  # on a wire's settings: its pair's other wire ("footprint id/pad id"), "" without one
AUTO, NONE = "AUTO", "NONE"  # Twist with: KiCad's pairs, or never; else the other wire's "footprint id/pad id"
CONVERGE_STEPS = 24
TWIST_STEPS = 32  # rings in a turn
UNWIND_STEPS = 12

# Standard wire colours (sRGB), and the order nets that are neither ground nor supply take them
COLOURS = {"red": (0.78, 0.06, 0.05), "black": (0.035, 0.035, 0.035), "white": (0.86, 0.86, 0.84),
           "blue": (0.05, 0.22, 0.72), "green": (0.05, 0.48, 0.16), "yellow": (0.93, 0.78, 0.05),
           "orange": (0.96, 0.42, 0.05), "brown": (0.36, 0.19, 0.08), "grey": (0.47, 0.47, 0.47),
           "violet": (0.46, 0.16, 0.62)}
SEQUENCE = ("white", "blue", "green", "yellow", "orange", "brown", "grey", "violet")
GROUNDS = ("GND", "0V", "VSS", "AGND", "DGND", "PGND", "GNDA", "GNDD")
SUPPLIES = ("VCC", "VDD", "VBAT", "VIN", "VBUS", "VSYS", "+")
TINNED = (0.80, 0.80, 0.77)  # tin over the strands
TINNED_KEY = "wire:tinned"
TIN_ROUGHNESS = 0.35
COPPER = (0.80, 0.48, 0.30)  # the strands themselves
JACKET_ROUGHNESS = 0.45  # PVC


def _length_changed(_item, _context):
    """A length typed or dragged in the Wires column: the wires again."""
    for _ in each_loaded():
        refresh()


_syncing = False  # a pair's setting being copied to its other wire (`_shared_changed`)


def _wire_id(item):
    """A wire's settings' "footprint id/pad id" (Twist with, PARTNER)."""
    return f"{item.footprint_id}/{item.pad_id}"


def _find(item, wire_id):
    """The settings of the wire `wire_id` ("footprint id/pad id") on `item`'s board, or None."""
    footprint_id, _, pad_id = str(wire_id).partition("/")
    return next((other for other in getattr(bpy.context.scene, "kileido_wires", ())
                 if other.board == item.board and other.footprint_id == footprint_id and other.pad_id == pad_id),
                None) if pad_id else None


def _shared_changed(item, context):
    """Twists per cm or Direction changed: one setting for a pair, so its other wire (PARTNER)
    takes it too (Direction unless Twist with is None: they run apart), then the wires again."""
    global _syncing
    if _syncing:
        return
    partner = _find(item, item.get(PARTNER, ""))
    if partner is not None:
        _syncing = True
        try:
            partner.twists_per_cm = item.twists_per_cm
            if item.twist_partner != NONE:
                partner.direction = item.direction
        finally:
            _syncing = False
    _length_changed(item, context)


_twist_kept = {}  # every Twist with item ever listed, kept: Blender holds on to their strings past the call


def _twist_entries_of(item):
    """Twist with's choices: Automatic, None, then each other wire on this board, numbered in turn."""
    entries = [(AUTO, "Automatic", "Twist with the wire on the net KiCad pairs with this one's (a final +/- or "
                                   "P/N), if they run side by side", 0),
               (NONE, "None", "Never twisted: a single wire", 1)]
    for label, other in listing():
        if (other.footprint_id, other.pad_id) != (item.footprint_id, item.pad_id):
            entries.append((_wire_id(other), label, f"Twist with {label}", len(entries)))
    return entries


def _twist_items(item, _context):
    """Twist with's items for Blender: each the very tuple it was the first time it was
    listed (`_twist_kept`), so its strings outlive every later listing."""
    return [_twist_kept.setdefault(entry, entry) for entry in _twist_entries_of(item)]


def _twist_get(item):
    return next((entry[3] for entry in _twist_entries_of(item) if entry[0] == item.twist_partner), 0)


def _twist_set(item, value):
    twist_with(item, next((entry[0] for entry in _twist_entries_of(item) if entry[3] == value), AUTO))


def twist_with(item, wanted):
    """Twist this wire (`item`: its settings) with `wanted`: AUTO, NONE or another wire's
    "footprint id/pad id"; then the wires again. One choice for a pair: the wire it was with
    (chosen, or KiCad's pair) takes AUTO or NONE alike; a chosen wire takes this one, its
    Direction and Twists per cm, and the wires they were each chosen with fall back to AUTO."""
    own, current = _wire_id(item), item.twist_partner
    if wanted in (AUTO, NONE):
        others = {_wire_id(other): other for other in (_find(item, current), _find(item, item.get(PARTNER, "")))
                  if other is not None}
        for other in others.values():
            if other.twist_partner in (own, AUTO, NONE):
                other.twist_partner = wanted
        item.twist_partner = wanted
    else:
        target = _find(item, wanted)
        if target is None:
            return
        for other in (_find(item, current), _find(item, target.twist_partner)):
            if other is not None and _wire_id(other) not in (own, wanted) and other.twist_partner in (own, wanted):
                other.twist_partner = AUTO
        item.twist_partner, target.twist_partner = wanted, own
        target["direction"], target["twists_per_cm"] = item.direction, item.twists_per_cm  # (no update)
    _length_changed(item, None)


# A wire's looks from wire libraries (wire_libraries.py): Look for its jacket, Conductor look for
# its conductor; "" (PLAIN) draws it as KiLeidoscope does. Kept by key ("library|look"), so a look
# whose library is gone comes back with it
PLAIN = "PLAIN"
_look_kept = {}  # every look item ever listed, kept: Blender holds on to their strings past the call
LOOK_KEYS = {"jacket": "look_key", "conductor": "conductor_look_key"}
CUT_END = "CUT"  # End: no item, the wire's end cut


def _look_entries(kind):
    """A Look list: Plain, then every library's looks for `kind`, numbered in turn."""
    entries = [(PLAIN, "Plain", "As KiLeidoscope draws it: its colour, or its finish", 0)]
    for key, name, library in wire_libraries.looks(kind):
        entries.append((key, f"{name} · {library}", f"{name}, from {library}", len(entries)))
    return entries


def _look_property(kind):
    """The items, get and set of a Look list for `kind`, kept in its key property."""
    attribute = LOOK_KEYS[kind]

    def items(_item, _context):
        return [_look_kept.setdefault(entry, entry) for entry in _look_entries(kind)]

    def get(item):
        held = getattr(item, attribute) or PLAIN
        return next((entry[3] for entry in _look_entries(kind) if entry[0] == held), 0)

    def put(item, value):
        key = next((entry[0] for entry in _look_entries(kind) if entry[3] == value), PLAIN)
        setattr(item, attribute, "" if key == PLAIN else key)
        _length_changed(item, None)

    return {"items": items, "get": get, "set": put}


def _end_entries():
    """The End list: Cut, then every library's end items, numbered in turn."""
    entries = [(CUT_END, "Cut", "The wire ends cut, as stripped for the board", 0)]
    for key, name, library, _entry in wire_libraries.ends():
        entries.append((key, f"{name} · {library}", f"{name}, from {library}", len(entries)))
    return entries


def _end_items(_item, _context):
    return [_look_kept.setdefault(entry, entry) for entry in _end_entries()]


def _end_get(item):
    held = item.end_key or CUT_END
    return next((entry[3] for entry in _end_entries() if entry[0] == held), 0)


def _end_set(item, value):
    key = next((entry[0] for entry in _end_entries() if entry[3] == value), CUT_END)
    item.end_key = "" if key == CUT_END else key
    _length_changed(item, None)


NO_ALONG = "NO_ALONG"  # Along: none


def _along_entries():
    """The Along list: None, then every library's along items, numbered in turn."""
    entries = [(NO_ALONG, "None", "Nothing along the way", 0)]
    for key, name, library, _entry in wire_libraries.along_items():
        entries.append((key, f"{name} · {library}", f"{name}, from {library}", len(entries)))
    return entries


def _along_items(_item, _context):
    return [_look_kept.setdefault(entry, entry) for entry in _along_entries()]


def _along_get(item):
    held = item.along_key or NO_ALONG
    return next((entry[3] for entry in _along_entries() if entry[0] == held), 0)


def _along_set(item, value):
    key = next((entry[0] for entry in _along_entries() if entry[3] == value), NO_ALONG)
    item.along_key = "" if key == NO_ALONG else key
    _length_changed(item, None)


def along_rows(item):
    """The Wires column's Along rows: on a wire that owns a path (Bend by hand: a wire, a
    twisted pair's first, a cable's first core), while a library offers along items or it
    has one."""
    owns = any(path is not None and not path.get(wire_paths.PARKED)
               for path in (wire_paths.find(item.footprint_id, item.pad_id),
                            wire_paths.find(item.footprint_id, item.pad_id, wire_paths.ROUTE)))
    if not wire_paths.enabled() or not owns or not (item.along_key or wire_libraries.along_items()):
        return ()
    return (("along", "Along"), ("along_mm", "Along at (mm)"))


_conductors = {}  # board key -> {(footprint id, pad id): its conductor's diameter (m)}, as last built
NO_CABLE = "NO_CABLE"  # Cable: none, single wires
_cable_notes = {}  # board key -> {footprint id: why its cable is not drawn}


JOIN = "join:"  # Cable's choice on a footprint whose wires join another footprint's cable: JOIN + its id
_cable_cores = {}  # board key -> {footprint id: (cable name, its first footprint's reference, first core, last
#                   core, joined)}: what `_cable_up` made of each footprint's wires


def _cable_owners(item):
    """Other footprints on `item`'s board whose wires run into a library's cable (Cable: a
    cable, not a join): [(footprint id, reference, cable name)], by reference."""
    found = {}
    for other in getattr(bpy.context.scene, "kileido_wires", ()):
        if (other.board == item.board and other.footprint_id != item.footprint_id and other.cable_key
                and not other.cable_key.startswith(JOIN) and other.footprint_id not in found):
            frame = components.find(components.FRAME, other.footprint_id)
            found[other.footprint_id] = (frame.get("kls_reference", "?") if frame is not None else "?",
                                         other.cable_key.partition(wire_libraries.SEPARATOR)[2])
    return sorted(((owner, reference, name) for owner, (reference, name) in found.items()), key=lambda row: row[1])


def _cable_entries(item=None):
    """The Cable list: None, every library's cables, then (for `item`'s footprint) each other
    footprint's cable to join, numbered in turn."""
    entries = [(NO_CABLE, "None", "Single wires", 0)]
    for key, name, library, _entry in wire_libraries.cables():
        entries.append((key, f"{name} \u00b7 {library}", f"{name}, from {library}: this footprint's wires its cores, in "
                                                         f"their pads' order", len(entries)))
    if item is not None:
        for owner, reference, name in _cable_owners(item):
            entries.append((JOIN + owner, f"Join {reference}'s cable",
                            f"This footprint's wires join {reference}'s cable ({name}): its next cores, in their pads' "
                            f"order", len(entries)))
    return entries


def _cable_items(item, _context):
    return [_look_kept.setdefault(entry, entry) for entry in _cable_entries(item)]


def _cable_members(item):
    """The settings of every wire in `item`'s cable: its first footprint's and those joining it."""
    owner = item.cable_key[len(JOIN):] if item.cable_key.startswith(JOIN) else item.footprint_id
    return [other for other in getattr(bpy.context.scene, "kileido_wires", ())
            if other.board == item.board and (other.footprint_id == owner or other.cable_key == JOIN + owner
                                              or other.footprint_id == item.footprint_id)]


def _cable_length_changed(item, context):
    """One cable length for a cable: every wire of it (a joining footprint's too) takes it,
    then the wires again."""
    global _syncing
    if _syncing:
        return
    _syncing = True
    try:
        for other in _cable_members(item):
            if other != item:
                other.cable_length_mm = item.cable_length_mm
    finally:
        _syncing = False
    _length_changed(item, context)


def _cable_get(item):
    held = item.cable_key or NO_CABLE
    return next((entry[3] for entry in _cable_entries(item) if entry[0] == held), 0)


def _cable_set(item, value):
    """One cable for a footprint: every wire of it takes the choice."""
    key = next((entry[0] for entry in _cable_entries(item) if entry[3] == value), NO_CABLE)
    key = "" if key == NO_CABLE else key
    for other in getattr(bpy.context.scene, "kileido_wires", ()):
        if other.board == item.board and other.footprint_id == item.footprint_id:
            other.cable_key = key
    _length_changed(item, None)


def cable_note(item):
    """Why a wire's cable is not drawn, or that the wire is one of its cores, for the Wires
    column; else None."""
    if not item.cable_key:
        return None
    found = _cable_notes.get(_board_key(), {}).get(item.footprint_id)
    if found:
        return found
    if not cabled(item):
        return None
    name, owner, first, last, joined = _cable_cores.get(_board_key(), {}).get(item.footprint_id, ("", "", 0, 0, False))
    if joined:
        return f"Cores {first} to {last} of {owner}'s cable \u201c{name}\u201d: they run into it"
    return (f"A core of cable \u201c{name}\u201d: it runs into the cable. Length: how far from the board the "
            f"cable starts (its first core's)")


_cabled = {}  # board key -> {(footprint id, pad id)}: wires running into a cable model, as last built
_length_fixed = {}  # board key -> {(footprint id, pad id): why}: a cable's wires whose Length places nothing


def length_fixed(item):
    """Why a wire's Length changes nothing now, or None: a cable's core but its first (the
    first core's Length places the cable), or the first once the cable's curve was dragged (the
    cable starts where its curve starts). The Wires column shows it, not to be changed."""
    return _length_fixed.get(_board_key(), {}).get((item.footprint_id, item.pad_id))


def cabled(item):
    """The wire is a core of a cable model, drawn so (its size the cable's, it runs into it)."""
    return (item.footprint_id, item.pad_id) in _cabled.get(_board_key(), set())


def _cable_colour(colour):
    """A cable entry's core colour as a wire's choice takes it (a COLOURS name, "#rrggbb", or
    two of them striped: "white/orange"), or None."""
    colour = str(colour).strip().lower().replace(" ", "")
    parts = colour.split("/")
    known = all(part in COLOURS or re.fullmatch(r"#[0-9a-f]{6}", part) for part in parts)
    return colour if known and len(parts) <= 2 else None


def _cable_up(jobs):
    """Footprints whose wires run into a cable model (Cable, on any of them: wire_libraries
    cables): each wire a core, in its pad's order, taking the cable's core size, its first
    core's Direction, and its core colour where the cable gives one (unless the wire's Colour
    or a KiCad field sets one). Other footprints' wires may join it (Cable: Join J7's cable):
    the next cores, footprint by footprint (by reference), each in its pads' order. The model
    is placed, in the first footprint's frame, where the first core's Length ends past its
    way up (along the wires' Direction, its +Z up from the board, turned about its +Y so each
    core's attach point lies on its wire's side: no wires crossing), and each core's choice
    takes "cable": where it joins the model ("to", "toward": its core's attach point and the
    way on there, in its own footprint's frame) and, on the first core, the model
    ("collection", "model": its place in the frame, "length": the cable's, "tints": each
    core's colour; one with fewer wires than cores, the first cores, the others without a wire
    in the cable's own colours or grey). A cable that is gone, with more wires than cores, or whose
    model has no attach point for a core, leaves them single wires, with why (`cable_note`)."""
    notes = _cable_notes.setdefault(_board_key(), {})
    notes.clear()
    cores_of = _cable_cores.setdefault(_board_key(), {})
    cores_of.clear()
    cabled_now = _cabled.setdefault(_board_key(), set())
    cabled_now.clear()
    length_fixed_now = _length_fixed.setdefault(_board_key(), {})
    length_fixed_now.clear()
    by_footprint = {}
    for index, job in enumerate(jobs):
        by_footprint.setdefault(job[0]["kls_id"], []).append(index)
    keys, items_of = {}, {}
    for footprint_id, indices in by_footprint.items():
        indices.sort(key=lambda index: _number_order(jobs[index][2]))
        items_of[footprint_id] = [setting(footprint_id, jobs[index][1]) for index in indices]
        keys[footprint_id] = next((item.cable_key for item in items_of[footprint_id]
                                   if item is not None and item.cable_key), "")
    reference_of = {footprint_id: jobs[indices[0]][0].get("kls_reference", "?")
                    for footprint_id, indices in by_footprint.items()}
    for footprint_id, key in keys.items():  # joining a footprint that has no cable (or joins one itself)
        owner = key[len(JOIN):] if key.startswith(JOIN) else None
        if owner is not None and (not keys.get(owner) or keys[owner].startswith(JOIN)):
            notes[footprint_id] = (f"Joins {reference_of.get(owner, 'a footprint')}'s cable, which it does not have: "
                                   f"single wires")
    for owner, key in keys.items():
        if not key or key.startswith(JOIN):
            continue
        members = [owner] + sorted((footprint_id for footprint_id, other in keys.items() if other == JOIN + owner),
                                   key=lambda footprint_id: reference_of[footprint_id])
        indices = [index for footprint_id in members for index in by_footprint[footprint_id]]
        items = [item for footprint_id in members for item in items_of[footprint_id]]
        name, reference = key.partition(wire_libraries.SEPARATOR)[2], " and ".join(reference_of[fid] for fid in members)

        def fail(why):
            for footprint_id in members:
                notes[footprint_id] = why

        found = wire_libraries.cable(key)
        if found is None:
            fail(f"Cable \u201c{name}\u201d is not installed: single wires")
            continue
        entry, collection = found
        if len(indices) > entry["cores"]:  # (fewer: the first cores have wires, the others none)
            fail(f"Cable \u201c{name}\u201d has {entry['cores']} cores; {reference} {'have' if len(members) > 1 else 'has'} "
                 f"{len(indices)} wires: single wires")
            continue
        attach = {int(obj[wire_libraries.ATTACH]): np.array(_world(obj)) for obj in collection.all_objects
                  if obj.get(wire_libraries.ATTACH) is not None}
        missing = [core for core in range(1, entry["cores"] + 1) if core not in attach]
        if missing:
            fail(f"Cable \u201c{name}\u201d: its model marks no attach point for core {missing[0]}: single wires")
            continue
        first = jobs[indices[0]][5]
        colours = list(entry.get("colours") or ())
        for core, (index, item) in enumerate(zip(indices, items)):  # before their ways up are worked out
            choice = jobs[index][5]
            choice["diameter"], choice["outside"] = round(entry["conductor"], 9), round(entry["outside"], 9)
            if core:  # the cable's cores run one way: its first core's Direction
                if "direction" in first:
                    choice["direction"] = first["direction"]
                else:
                    choice.pop("direction", None)
            colour = _cable_colour(colours[core]) if core < len(colours) else None
            field = field_of(item) if item is not None else None
            if colour and (item is None or item.colour == "NET") and "colour" not in (field[1] if field else {}):
                choice["colour"] = colour
        origin = np.array(jobs[indices[0]][0].matrix_basis)
        into = [np.linalg.solve(origin, np.array(jobs[index][0].matrix_basis)) for index in indices]  # in the first's
        leads = [_lead(jobs[index][4], jobs[index][5]) for index in indices]
        ahead = leads[0]["heading"][:3, :3] @ np.array((0.0, -1.0, 0.0))  # the wires' way on (Direction)
        ends = np.array([(move @ np.append(lead["points"][-1], 1.0))[:3] for move, lead in zip(into, leads)])
        # its path shaped by hand: the mouth where the path starts, heading its way (else where the
        # first core's Length ends, on along the wires' way)
        route = wire_paths.find(jobs[indices[0]][0]["kls_id"], jobs[indices[0]][1], wire_paths.ROUTE)
        mouth = wire_paths.start_of(route) if route is not None and not route.get(wire_paths.PARKED) \
            and wire_paths.shaped(route) else None
        if mouth is not None:
            ahead = mouth[1]
        up = np.array((0.0, 0.0, 1.0)) if abs(ahead[2]) < 0.99 else np.array((0.0, -1.0, 0.0))
        across = np.cross(ahead, up)
        across /= np.linalg.norm(across)
        up = np.cross(across, ahead)
        # turned about its +Y so each core's attach point lies on its wire's side (no wires
        # crossing on their way in): the turn laying the attach points, round their middle,
        # best over the wires' ends, round theirs (each a complex number: across + i up)
        spots = np.array([attach[core + 1][[0, 2], 3] for core in range(len(indices))])
        spots = spots[:, 0] - spots[:, 0].mean() + 1j * (spots[:, 1] - spots[:, 1].mean())
        offsets = ends - ends.mean(axis=0)
        fit = complex(np.sum((offsets @ across + 1j * (offsets @ up)) * np.conj(spots)))
        if abs(fit) > 1e-12:  # (none: the wires' ends in a line along the way on, or one core: kept up)
            turn = fit / abs(fit)
            across, up = turn.real * across + turn.imag * up, turn.real * up - turn.imag * across
        reach = max(first["length"] - leads[0]["length"], MIN_RUN_M)
        model = np.identity(4)
        model[:3, 0], model[:3, 1], model[:3, 2] = across, ahead, up
        model[:3, 3] = mouth[0] if mouth is not None else ends.mean(axis=0) + ahead * reach
        if mouth is not None and items[0] is not None:  # its first core's Length: to the mouth, as it is now
            items[0]["length_mm"] = round((leads[0]["length"] + float(np.linalg.norm(
                mouth[0] - ends.mean(axis=0)))) * 1e3, 1)
        if route is not None:  # (wire_paths._sync: a start moved since, the mouth goes there)
            route[wire_paths.MOUTH] = [round(float(value), 7) for value in (*model[:3, 3], *ahead)]
        length = (items[0].cable_length_mm if items[0] is not None and items[0].cable_length_mm > 0
                  else entry["length"] * 1e3) * 1e-3
        spare = [_cable_colour(colours[core]) if core < len(colours) else None  # a core without a wire
                 for core in range(len(indices), entry["cores"])]
        tints = [[round(value, 6) for value in (*shading.srgb_to_linear(_jacket_srgb(colour)), 1.0)]
                 for colour in [jobs[index][5]["colour"] for index in indices] + [colour or "grey" for colour in spare]]
        joints = [model @ attach[core + 1] for core in range(len(indices))]  # in the first footprint's frame
        pairs = {}  # core -> (its pair's other core, turns a metre): they twist on their way in
        for (one, two), turns in entry.get("pairs", ()):
            if max(one, two) <= len(indices):
                pairs[one - 1], pairs[two - 1] = (two - 1, turns), (one - 1, turns)
        bows = _bows(ends, [joint[:3, 3] for joint in joints], model,
                     [jobs[index][5]["outside"] for index in indices], pairs)
        places = {}  # core -> (across, up of its axis; round it; phase; turns a metre): at the mouth, the model's
        for core in range(len(indices)):
            x, z = (float(value) for value in attach[core + 1][[0, 2], 3])
            other, turns = pairs.get(core, (None, 0.0))
            if other is None:
                places[core] = (x, z, 0.0, 0.0, 0.0)
                continue
            ox, oz = (float(value) for value in attach[other + 1][[0, 2], 3])
            ax, az = 0.5 * (x + ox), 0.5 * (z + oz)
            places[core] = (ax, az, math.hypot(x - ax, z - az), math.atan2(z - az, x - ax), turns)
        owner_pad = jobs[indices[0]][1]
        for core, (index, move) in enumerate(zip(indices, into)):
            footprint_id, pad_id, choice = jobs[index][0]["kls_id"], jobs[index][1], jobs[index][5]
            joint = np.linalg.solve(move, joints[core])  # in its own footprint's frame
            toward = joint[:3, 1] / np.linalg.norm(joint[:3, 1])
            lift = np.linalg.solve(move[:3, :3], model[:3, 2])  # the cable's up, in its own frame
            choice["cable"] = {"core": core, "to": [round(float(value), 9) for value in joint[:3, 3]],
                               "toward": [round(float(value), 9) for value in toward],
                               "up": [round(float(value), 9) for value in lift],
                               # on through the cable, along its path (on its first core's wire), at its place
                               "owner": [owner, owner_pad], "place": [round(value, 9) for value in places[core]]}
            if bows[core]:  # passing another core on the way in: over or under it
                choice["cable"]["over"] = bows[core]
            if core in pairs:  # twisting with its pair's other core on the way in (`_twisted_in`)
                other, turns = pairs[core]
                start = np.linalg.solve(move, np.append(ends[other], 1.0))[:3]
                end = np.linalg.solve(move, joints[other])[:3, 3]
                choice["cable"]["twist"] = {"from": [round(float(value), 9) for value in start],
                                            "to": [round(float(value), 9) for value in end], "turns": round(turns, 6),
                                            "core": other, "with": [jobs[indices[other]][0]["kls_id"],
                                                                    jobs[indices[other]][1]]}
            if core == 0:
                choice["cable"].update(collection=collection.name, length=round(length, 9), tints=tints,
                                       model=[round(float(value), 9) for value in model.ravel()])
            fits = _fits.get(_board_key(), {})
            if (footprint_id, pad_id) in fits:  # the drill fit: the core's conductor
                fits[(footprint_id, pad_id)] = (choice["diameter"], fits[(footprint_id, pad_id)][1])
            _conductors.get(_board_key(), {})[(footprint_id, pad_id)] = choice["diameter"]
            cabled_now.add((footprint_id, pad_id))
            if core:
                length_fixed_now[(footprint_id, pad_id)] = "The cable starts where its first wire's Length says"
            elif mouth is not None:
                length_fixed_now[(footprint_id, pad_id)] = ("The cable starts where its curve starts: Tab, then "
                                                            "drag the curve's first point")
            held = cores_of.get(footprint_id)
            cores_of[footprint_id] = (name, reference_of[owner], held[2] if held else core + 1, core + 1,
                                      footprint_id != owner)


def _hermite_weight_at(weight):
    """Where along `_joined`'s curve (0 to 1) its end's weight (3 s^2 - 2 s^3) is `weight`."""
    low, high = 0.0, 1.0
    for _ in range(40):
        middle = 0.5 * (low + high)
        if 3 * middle ** 2 - 2 * middle ** 3 < weight:
            low = middle
        else:
            high = middle
    return 0.5 * (low + high)


def _bows(starts, ends, model, outsides, pairs=None):
    """How each cable core bows on its way in (`_joined`, from `starts` to `ends`: the first
    footprint's frame) to pass another core that swaps sides with it across the cable (the
    model's X), as a twisted pair's wires do: where the two pass, one over the other (along
    the model's Z), their jackets apart; not a twisted pair's two (`pairs`: core -> (its
    other, turns): they twist round each other). Per core: [(where along, 0 to 1; how far, m)]."""
    side, rise = model[:3, 0], model[:3, 2]
    bows = [[] for _ in starts]
    for one in range(len(starts)):
        for two in range(one + 1, len(starts)):
            if (pairs or {}).get(one, (None,))[0] == two:
                continue
            before, after = float((starts[one] - starts[two]) @ side), float((ends[one] - ends[two]) @ side)
            if before * after >= 0.0:
                continue
            weight = before / (before - after)  # where they pass, by the curve's end weight
            apart = (1.0 - weight) * float((starts[one] - starts[two]) @ rise) + weight * float((ends[one] - ends[two]) @ rise)
            need = 0.5 * (outsides[one] + outsides[two]) * (1.0 + PAIR_GAP) - abs(apart)
            if need <= 0.0:
                continue
            at, sign = round(_hermite_weight_at(weight), 6), 1.0 if apart >= 0.0 else -1.0
            bows[one].append((at, round(sign * 0.5 * need, 9)))
            bows[two].append((at, round(-sign * 0.5 * need, 9)))
    return bows


def _twisted_in(start, ahead, end, onward, twist, outside):
    """A twisted pair's core's way into its cable (`_cable_up`'s "twist": its other core's
    "from" and "to", "turns" a metre): both round one axis, `_joined`'s way from the middle of
    their starts to the middle of their attach points; coming together from their pads'
    spacing to their attach points' over a short way (as `_pair_shape`'s S), then turning
    round each other, the twist easing in and out, as many turns as the lay gives (whole
    half turns more or less, to end on their attach points). (points, tangents)."""
    with_start, with_end, turns = np.array(twist["from"]), np.array(twist["to"]), twist["turns"]
    first, last = 0.5 * (start + with_start), 0.5 * (end + with_end)
    span = float(np.linalg.norm(last - first))
    count = max(CABLE_STEPS, math.ceil(1.5 * turns * span * TWIST_STEPS) + 8)
    axis, axis_tangents = _joined(first, ahead, last, onward, count)
    units, spokes = _rings(axis, axis_tangents)
    units, spokes = np.asarray(units, dtype=float), np.asarray(spokes, dtype=float)
    binormals = np.cross(units, spokes)
    run = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(axis, axis=0), axis=1))))
    total = max(float(run[-1]), 1e-9)
    near, far = 0.5 * float(np.linalg.norm(start - with_start)), 0.5 * float(np.linalg.norm(end - with_end))
    converge = min(0.45 * total, max(CONVERGE_TIMES * abs(near - far), CONVERGE_OD * outside))
    step, _, _ = _smooth(run / converge)
    radius = far + (near - far) * (1.0 - step)
    begin = math.atan2(float((start - first) @ binormals[0]), float((start - first) @ spokes[0]))
    finish = math.atan2(float((end - last) @ binormals[-1]), float((end - last) @ spokes[-1]))
    wanted = 2.0 * math.pi * turns * max(total - converge, 0.0)
    turned = finish - begin + 2.0 * math.pi * round((wanted - (finish - begin)) / (2.0 * math.pi))
    ease, _, _ = _smooth((run - converge) / max(total - converge, 1e-9))
    angle = begin + turned * ease
    points = axis + radius[:, None] * (np.cos(angle)[:, None] * spokes + np.sin(angle)[:, None] * binormals)
    lead_in, _, _ = _smooth(run / converge)  # exactly from its start, exactly onto its attach point
    lead_out, _, _ = _smooth((run - (total - converge)) / converge)
    points += (1.0 - lead_in)[:, None] * (start - points[0]) + lead_out[:, None] * (end - points[-1])
    tangents = np.gradient(points, axis=0)
    tangents[0], tangents[-1] = ahead * float(np.linalg.norm(tangents[0])), onward * float(np.linalg.norm(tangents[-1]))
    return points, tangents


def _bowed(points, tangents, bows, lift):
    """A cable core's way in (`_joined`'s points and tangents) bowed along `lift` (unit), each
    of `bows` ((where along, 0 to 1; how far, m)) a smooth bump at its place, none at the ends."""
    s = np.linspace(0.0, 1.0, len(points))
    points, tangents = np.array(points, dtype=float), np.array(tangents, dtype=float)
    for at, far in bows:
        at = min(max(at, 0.05), 0.95)
        t = np.where(s <= at, s / (2.0 * at), 0.5 + (s - at) / (2.0 * (1.0 - at)))
        rate = np.where(s <= at, 1.0 / (2.0 * at), 1.0 / (2.0 * (1.0 - at)))
        points += (far * np.sin(math.pi * t) ** 2)[:, None] * lift
        tangents += (far * 2.0 * math.pi * np.sin(math.pi * t) * np.cos(math.pi * t) * rate)[:, None] * lift
    return points, tangents


def end_note(item):
    """Why a wire's end item is not drawn (its library gone), or that it does not take this
    wire's conductor, for the Wires column; else None."""
    if not item.end_key:
        return None
    name = item.end_key.partition(wire_libraries.SEPARATOR)[2]
    found = wire_libraries.end(item.end_key)
    if found is None:
        return f"End \u201c{name}\u201d is not installed: the wire ends cut"
    fits = found[0]["conductor"]
    diameter = _conductors.get(_board_key(), {}).get((item.footprint_id, item.pad_id))
    if fits is not None and diameter is not None and not fits[0] - 1e-9 <= diameter <= fits[1] + 1e-9:
        return (f"End \u201c{name}\u201d takes {fits[0] * 1e3:.2f} to {fits[1] * 1e3:.2f} mm conductors; "
                f"this wire's is {diameter * 1e3:.2f} mm")
    return None


def look_note(item):
    """Why a wire's look is not drawn (its library gone), for the Wires column; else None."""
    for kind, attribute in LOOK_KEYS.items():
        key = getattr(item, attribute)
        if key and wire_libraries.material(key) is None:
            name = key.partition(wire_libraries.SEPARATOR)[2]
            return f"{kind.capitalize()} look \u201c{name}\u201d is not installed: drawn plain"
    return None


def look_rows(item):
    """The Wires column's Look rows: Look, and Conductor look while a library offers one or
    the wire has one."""
    rows = [("look", "Look")]
    if item.conductor_look_key or wire_libraries.looks("conductor"):
        rows.append(("conductor_look", "Conductor look"))
    return tuple(rows)


# A wire's own settings (KILEIDO_PG_wire); each default keeps the wire as the footprint and its net give it
AWG_GAUGES = tuple(range(30, 9, -2))  # the Gauge list after Footprint: 30 AWG to 10 AWG
# The jacket's wall round an AWG conductor (m): its outside is the conductor's diameter and twice this
WALLS_M = {"UL1007": 0.38e-3,  # typical, unverified: check a UL 1007 hook-up wire datasheet
           "SILICONE": 0.6e-3}  # typical, unverified: check a silicone hook-up wire datasheet
BARE_KEY = "wire:bare"  # a bare copper conductor's material (COPPER); a tinned one's is TINNED_KEY
COPPER_ROUGHNESS = 0.3

# A stranded conductor (Conductor: Stranded): its strands twisted about its centre line in rings
# (`strand_rings`), the bundle as wide as its strands make it (an AWG gauge's), or the footprint's D.
# Hook-up wire's strands per AWG gauge, by insulation: (count, one strand's diameter in mm).
# Typical, unverified: check a UL 1007 datasheet (PVC: 7/30 at 22 AWG) and a silicone wire's (fine
# 0.08 mm strands: 60 at 22 AWG, 150 at 18 AWG, 252 at 16 AWG)
STRANDING = {"UL1007": {30: (7, 0.10), 28: (7, 0.127), 26: (7, 0.16), 24: (7, 0.20), 22: (7, 0.254), 20: (7, 0.32),
                        18: (16, 0.254), 16: (26, 0.254), 14: (41, 0.254), 12: (65, 0.254), 10: (105, 0.254)},
             "SILICONE": {30: (11, 0.08), 28: (16, 0.08), 26: (30, 0.08), 24: (40, 0.08), 22: (60, 0.08),
                          20: (100, 0.08), 18: (150, 0.08), 16: (252, 0.08), 14: (400, 0.08), 12: (680, 0.08),
                          10: (1050, 0.08)}}
# KiCad's wire pads' wires (KICAD_WIRES, by conductor mm): their cross section (mm²), as KiCad's
# SolderWire footprints name it; a footprint's wire takes the PVC stranding of the nearest AWG area
KICAD_AREAS = {0.4: 0.1, 0.48: 0.127, 0.5: 0.15, 0.65: 0.25, 0.9: 0.5, 1.25: 0.75, 1.4: 1.0, 1.7: 1.5, 2.0: 2.0,
               2.4: 2.5, 3.0: 4.0, 3.5: 6.0}
LAY_TIMES_D = 12.0  # lay length (one full turn of a strand) over the bundle's diameter: typical, unverified
STRAND_FILL = 0.96  # of the room each strand has: a hair between strands, so a cut shows each strand's own circle
ROOM_MARGIN = 0.002  # of a strand radius: the bundle a little wider than its rings need (float32 in the nodes)
# Where solder wicks, the strands are one round conductor (`_strands`): in and past the hole up to
# the part side's fillet and this much more, along a flat pad and this much past it
WICK_MARGIN_M = 0.15e-3
FLAT_WICK_M = 0.2e-3
RIDGE_SHARE, RIDGE_MAX_M = 0.1, 12e-6  # a wicked part's helical ridges: this share of a strand's radius, at most
RIDGE_STRAND_M = 0.12e-3  # finer strands than this leave a wicked part round (their ridges would not show)
RIDGE_STEPS = 4  # points along a wicked part per ridge it turns past
# The strands drawn as one tile repeated along the wire (`_strands_group`): at most TILE_MAX_M long, and
# an eighth of the tightest bend's radius at most (a bend stays smooth), TILE_TURN_DEG of twist a step
TILE_MAX_M, TILE_MIN_M, TILE_BENDS, TILE_TURN_DEG = 1.0e-3, 0.1e-3, 8.0, 10.0
TILE_WELD_M = 1e-7  # a tile's strand ends this near the next's are welded: one closed tube each strand
CORE_SIDES = 16  # the plain core under the outer strands and inside the jacket
STRANDS_GROUP = "KLS_WireStrands_v3"  # the Geometry Nodes group drawing a stranded conductor (v3: no Cut)
STRANDS_MODIFIER = "KLS wire strands"
AXIS, AXIS_START = "kls_axis", "kls_axis_start"  # on a stranded conductor's mesh: each ring's middle, its first point
AXIS_CUTS = "kls_axis_cuts"  # and the points added between it and the next ring's (a wicked part's ridges)
STRANDS = False  # Conductor: Stranded greyed out for now (the user, 2026-11-27: the strands need rethinking):
                 # every conductor drawn solid; the strands' code kept, and tested with this on
CONDUCTOR_ITEMS = (("STRANDED", "Stranded", "Strands twisted together, as many as the gauge typically has"),
                   ("SOLID", "Solid", "One solid conductor of the gauge's size"))


def awg_diameter(gauge):
    """A solid conductor's diameter for an AWG gauge (m): 0.127 mm x 92^((36 - n) / 39)."""
    return 0.127e-3 * 92.0 ** ((36 - gauge) / 39)


GAUGE_ITEMS = (("FOOTPRINT", "Footprint", "The wire the footprint gives: from its name, its pad's width, or a "
                                           "clicked pad's drill", 0),
               *((f"AWG{gauge}", f"{gauge} AWG · {math.pi / 4 * (awg_diameter(gauge) * 1e3) ** 2:.2f} mm²",
                  f"{gauge} AWG: a {awg_diameter(gauge) * 1e3:.2f} mm conductor, in the insulation chosen below",
                  gauge) for gauge in AWG_GAUGES))
INSULATION_ITEMS = (("UL1007", "UL 1007", "PVC hook-up wire: a 0.38 mm wall round an AWG gauge's conductor"),
                    ("SILICONE", "Silicone", "Silicone hook-up wire: a 0.6 mm wall round an AWG gauge's conductor"))
FINISH_ITEMS = (("TINNED", "Tinned", "Tin over the copper strands"),
                ("BARE", "Bare copper", "The copper strands bare"))
COLOUR_ITEMS = (("NET", "From net", "From the pad's net: ground black, supplies red, others in turn", 0),
                *((name.upper(), name.capitalize(), f"A {name} jacket", number)
                  for number, name in enumerate(COLOURS, start=1)),
                ("CUSTOM", "Custom", "A colour of your own", 100))


class KILEIDO_PG_wire(bpy.types.PropertyGroup):
    """One wire's own settings, kept in the .blend (Scene.kileido_wires): by its board's file
    and KiCad's ids for its footprint and pad, so a renumbered part keeps them."""
    board: StringProperty()
    footprint_id: StringProperty()
    pad_id: StringProperty()
    length_mm: FloatProperty(
        name="Length", default=DEFAULT_LENGTH_MM, min=1.0, max=5000.0, soft_max=500.0, precision=1,
        description="The wire from the board's face to its cut end, along the wire (mm). A wire shorter "
                    "than its rise and bend keeps them and ends just past the bend",
        update=_length_changed)
    gauge: bpy.props.EnumProperty(
        name="Gauge", items=GAUGE_ITEMS, default="FOOTPRINT",
        description="The conductor's size: the footprint's own wire, or an AWG gauge (stranded: its typical strands)",
        update=_length_changed)
    insulation: bpy.props.EnumProperty(
        name="Insulation", items=INSULATION_ITEMS, default="UL1007",
        description="The jacket round an AWG gauge's conductor (the footprint's own wire keeps its jacket)",
        update=_length_changed)
    finish: bpy.props.EnumProperty(
        name="Finish", items=FINISH_ITEMS, default="TINNED", description="The conductor's surface",
        update=_length_changed)
    conductor: bpy.props.EnumProperty(
        name="Conductor", items=CONDUCTOR_ITEMS, default="SOLID",
        description="Strands twisted together (an AWG gauge's typical count for its insulation, their bundle a "
                    "little wider than its solid conductor), or one solid conductor", update=_length_changed)
    colour: bpy.props.EnumProperty(
        name="Colour", items=COLOUR_ITEMS, default="NET", description="The jacket's colour",
        update=_length_changed)
    custom_colour: bpy.props.FloatVectorProperty(
        name="Custom colour", subtype="COLOR_GAMMA", size=3, min=0.0, max=1.0, default=COLOURS["white"],
        description="The jacket's colour when Colour is Custom", update=_length_changed)
    look_key: StringProperty()  # Look's choice: "" (Plain), or "library key|look name"
    look: bpy.props.EnumProperty(
        name="Look", description="The jacket's look: Plain, or one from a wire library (My wires, or an "
                                 "add-on's). A look takes the wire's colour where its material reads it",
        **_look_property("jacket"))
    housing_key: StringProperty()  # on each wire of a footprint a housing is plugged onto (`plug`): its key
    cable_key: StringProperty()  # Cable's choice, the same on every wire of a footprint: "" (None), or a key
    cable: bpy.props.EnumProperty(
        name="Cable", items=_cable_items, get=_cable_get, set=_cable_set,
        description="A cable from a wire library: this footprint's wires become its cores, in their pads' order, "
                    "and run on together in its sheath. None: single wires")
    cable_length_mm: FloatProperty(
        name="Cable length", default=0.0, min=0.0, max=10000.0, soft_max=1000.0, precision=1,
        description="The cable's length from where its cores join it (mm), the same for every wire of the "
                    "footprint; 0: the cable's own", update=_cable_length_changed)
    along_key: StringProperty()  # Along's choice: "" (None), or "library key|along item name"
    along: bpy.props.EnumProperty(
        name="Along", items=lambda item, context: _along_items(item, context), get=lambda item: _along_get(item),
        set=lambda item, value: _along_set(item, value),
        description="An item along the wire's or cable's way (a ferrite sleeve), from a wire library: with Bend by "
                    "hand, on this wire's path (a twisted pair's, a cable's)")
    along_mm: FloatProperty(
        name="Along at", default=40.0, min=0.0, max=10000.0, soft_max=500.0, precision=1,
        description="How far along its path the along item sits (mm), from where the path starts (a cable's: its "
                    "mouth)", update=lambda item, context: _length_changed(item, context))
    end_key: StringProperty()  # End's choice: "" (Cut), or "library key|end name"
    end: bpy.props.EnumProperty(
        name="End", items=_end_items, get=_end_get, set=_end_set,
        description="What the wire's far end ends in: Cut, or an end item from a wire library (a ferrule, a "
                    "crimp terminal, a plug). Length runs to where the wire meets it")
    conductor_look_key: StringProperty()  # Conductor look's choice, as look_key
    conductor_look: bpy.props.EnumProperty(
        name="Conductor look", description="The conductor's look: Plain (its finish), or one from a wire library",
        **_look_property("conductor"))
    direction: FloatProperty(
        name="Direction", subtype="ANGLE", default=0.0, min=-math.pi, max=math.pi,
        description="Which way the wire runs, turned from the way KiCad's footprint gives it (0°), counter-"
                    "clockwise seen from the footprint's side. A plain wire turns about its hole; a strain "
                    "relief's or flat wire's turns on the level past its holes or pad. A twisted pair's wires "
                    "take one direction",
        update=_shared_changed)
    added: bpy.props.BoolProperty(default=False)  # a wire added to a clicked pad (`add`), not a wire footprint's
    twist_partner: StringProperty(default=AUTO)  # Twist with's choice: AUTO, NONE or "footprint id/pad id"
    twist_with: bpy.props.EnumProperty(
        name="Twist with", items=_twist_items, get=_twist_get, set=_twist_set,
        description="The wire this one twists with: Automatic, the wire on the net KiCad pairs with its own (a "
                    "final +/- or P/N); None; or any other wire. The two twist where they run the same way "
                    "side by side, at most 15 mm apart")
    twists_per_cm: FloatProperty(
        name="Twists per cm", default=TWISTS_PER_CM, min=0.1, max=5.0, soft_max=3.0, precision=2, step=10,
        description="Full turns of the pair per cm along it, one setting for both wires. A turn stays at least "
                    "π jacket outsides long: tighter, the wires would cut into each other",
        update=_shared_changed)


def _board_key():
    return board.board_path or board.board_name


def setting(footprint_id, pad_id, create=False):
    """A wire's settings (KILEIDO_PG_wire) on this board, added with the defaults when
    `create`; None without one, or before the add-on registered its properties."""
    items = getattr(bpy.context.scene, "kileido_wires", None)
    if items is None:
        return None
    key = _board_key()
    found = next((item for item in items
                  if item.board == key and item.footprint_id == footprint_id and item.pad_id == pad_id), None)
    if found is None and create:
        found = items.add()
        found.board, found.footprint_id, found.pad_id = key, footprint_id, pad_id
    return found


def listing():
    """The board's wires for the Wires column, in reference and pad order: (label, settings)."""
    rows = []
    for obj in board.collection.all_objects if board.collection is not None else ():
        if obj.get(FOOTPRINT) is None or obj.get(PIECE) != CONDUCTOR or obj.parent is None:
            continue
        number, net = obj.parent.get("kls_pads", {}).get(obj[PAD], ("?", ""))
        item = setting(obj[FOOTPRINT], obj[PAD])
        if item is not None:
            reference = obj.parent.get("kls_reference", "?")
            rows.append(((reference, _number_order(number)), f"{reference} pad {number} · {net or 'no net'}", item))
    return [(label, item) for _, label, item in sorted(rows, key=lambda row: row[0])]


def has_wires():
    """Any wire on this board (the Wires tab lit)."""
    return board.collection is not None and any(obj.get(FOOTPRINT) is not None
                                                for obj in board.collection.all_objects)


# A wire added by hand: the user clicks a pad (pick.py: `note_click`), and the Wires column
# offers it a wire when it can take one (`offer`)
_clicked = {}  # the pad last clicked: {"board": its board's key, "pad": its KiCad id}


def note_click(item_id):
    """A click picked KiCad item `item_id` on the board in use: a pad is kept for the Wires
    column (`clicked`); anything else forgets the last one."""
    from . import footprints  # (it imports this module where it builds wires)
    found = footprints.pad(item_id) if isinstance(item_id, str) else None
    _clicked.clear()
    if found is not None:
        _clicked.update(board=_board_key(), pad=item_id)
    elif isinstance(item_id, str) and components.find(components.FRAME, item_id) is not None:
        _clicked.update(board=_board_key(), footprint=item_id)  # a part: a housing may plug onto it (`plug_offer`)


def clicked():
    """The pad last clicked on this board: (its label, its footprint's id, its id, why it can
    take no wire or None), or None."""
    from . import footprints
    found = footprints.pad(_clicked.get("pad")) if _clicked.get("board") == _board_key() else None
    if found is None:
        return None
    frame, number, net = found
    label = f"{frame.get('kls_reference', '?')} pad {number or '?'} · {net or 'no net'}"
    return label, frame["kls_id"], _clicked["pad"], offer(frame, _clicked["pad"])


# A KiCad footprint field sets a pad's wire, and wins over the Wires column (decided
# 2026-11-27): "KiLeidoscope Wire 1" = "22 AWG red silicone 50 mm", its words in any order; on a
# footprint that is no wire footprint it adds the wire too, where the pad can take one
WIRE_FIELD = re.compile(r"^\s*kileidoscope\s+wire\s+(?P<pad>\S+)\s*$", re.IGNORECASE)
AIMED = "kls_aimed"  # on an added wire's settings: its Direction was aimed away from its footprint once
_FIELD_WORDS = {"pvc": ("insulation", "UL1007"), "ul1007": ("insulation", "UL1007"),
                "silicone": ("insulation", "SILICONE"), "solid": ("conductor", "SOLID"),
                "stranded": ("conductor", "STRANDED"), "bare": ("finish", "BARE"), "tinned": ("finish", "TINNED"),
                **{name: ("colour", name.upper()) for name in COLOURS}}
AREA_REACH = 0.5 * math.log(1.6)  # an area in mm² takes the AWG gauge nearest it, half a step off at most
_FIELD_NUMBERS = (  # (pattern, kind), in turn: an area's "mm2" before a length's "mm"
    (re.compile(r"(?<![\w.])(\d+)\s*-?\s*awg\b|\bawg\s*-?\s*(\d+)(?![\w.])"), "awg"),
    (re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(?:mm²|mm2|sqmm|sq\.?\s*mm)(?!\w)"), "area"),
    (re.compile(r"(?<![\w.])([-+]?\d+(?:[.,]\d+)?)\s*(?:°|deg\b|degrees?\b)"), "angle"),
    (re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(mm|cm)\b"), "length"),
    (re.compile(r"#[0-9a-f]{6}\b"), "hex"),
)


def parse_field(value):
    """A "KiLeidoscope Wire" field's value: ({setting: value, as KILEIDO_PG_wire holds it},
    the words it does not take). Gauge: "22 AWG" (30 to 10, even), or an area in mm² ("0.5
    mm2": the AWG gauge nearest it); a colour's name or "#rrggbb"; PVC (UL 1007) or silicone;
    solid or stranded; bare or tinned; a length ("50 mm", "5 cm"); a direction ("90°", "-45
    deg")."""
    rest, fixed, unknown = str(value).casefold().replace("ul 1007", "ul1007"), {}, []

    def take(found, kind):
        if kind == "hex":
            fixed["colour"] = "CUSTOM"
            fixed["custom_colour"] = tuple(int(found.group(0)[at:at + 2], 16) / 255 for at in (1, 3, 5))
            return " "
        number = float((found.group(1) or found.group(2) if kind == "awg" else found.group(1)).replace(",", "."))
        if kind == "length":
            number *= 10.0 if found.group(2) == "cm" else 1.0
        nearest = min(AWG_GAUGES, key=lambda gauge: abs(math.log(max(number, 1e-9) / _awg_area(gauge))))
        if kind == "awg" and number in AWG_GAUGES:
            fixed["gauge"] = f"AWG{int(number)}"
        elif kind == "area" and number > 0 and abs(math.log(number / _awg_area(nearest))) <= AREA_REACH:
            fixed["gauge"] = f"AWG{nearest}"
        elif kind == "angle":
            fixed["direction"] = round(math.remainder(math.radians(number), 2.0 * math.pi), 6)
        elif kind == "length" and 1.0 <= number <= 5000.0:
            fixed["length_mm"] = number
        else:
            unknown.append(found.group(0).strip())
        return " "

    for pattern, kind in _FIELD_NUMBERS:
        rest = pattern.sub(lambda found, kind=kind: take(found, kind), rest)
    for word in re.split(r"[\s,;]+", rest):
        if word and word in _FIELD_WORDS:
            fixed[_FIELD_WORDS[word][0]] = _FIELD_WORDS[word][1]
        elif word:
            unknown.append(word)
    return fixed, unknown


def _awg_area(gauge):
    """An AWG gauge's cross section (mm²)."""
    return math.pi / 4 * (awg_diameter(gauge) * 1e3) ** 2


def _field(frame, pad_id):
    """The pad's "KiLeidoscope Wire <its number>" field on its footprint: (the field's name,
    its value), or None."""
    number = frame.get("kls_pads", {}).get(pad_id, ("",))[0]
    for name, value in dict(frame.get("kls_fields", {})).items():
        found = WIRE_FIELD.match(name)
        if found and number and found["pad"] == str(number):
            return name, str(value)
    return None


def field_of(item):
    """A wire's KiCad field, for the Wires column: (its name, {setting: value} it fixes, the
    words it does not take), or None."""
    frame = components.find(components.FRAME, item.footprint_id)
    found = _field(frame, item.pad_id) if frame is not None else None
    return None if found is None else (found[0], *parse_field(found[1]))


def _field_pads(frame):
    """A footprint's pads its "KiLeidoscope Wire" fields name, in their numbers' order, and
    those fields' names that name no pad of it."""
    pads = frame.get("kls_pads", {})
    numbers = {str(number): pad_id for pad_id, (number, _) in pads.items()}
    named, missing = [], []
    for name in dict(frame.get("kls_fields", {})):
        found = WIRE_FIELD.match(name)
        if found and found["pad"] in numbers:
            named.append(numbers[found["pad"]])
        elif found:
            missing.append(name)
    return sorted(set(named), key=lambda pad_id: _number_order(pads[pad_id][0])), missing


class _Settings:
    """A wire's settings as they stand: its KiCad field's (`fixed`) over its own (`item`)."""

    def __init__(self, item, fixed):
        self._item, self._fixed = item, fixed

    def __getattr__(self, name):
        return self._fixed[name] if name in self._fixed else getattr(self._item, name)


def field_text(name, value):
    """How the Wires column shows a setting a KiCad field fixes."""
    items = {"gauge": GAUGE_ITEMS, "insulation": INSULATION_ITEMS, "finish": FINISH_ITEMS,
             "conductor": CONDUCTOR_ITEMS, "colour": COLOUR_ITEMS}.get(name)
    if items is not None:
        return next((entry[1] for entry in items if entry[0] == value), str(value))
    if name == "custom_colour":
        return _hex(value)
    if name == "direction":
        return f"{math.degrees(value):g}°"
    return f"{value:g}"


_field_notes = {}  # board key -> [(label, why)]: KiCad fields that give no wire


def field_notes():
    """The board's "KiLeidoscope Wire" fields that give no wire, for the Wires column: [(the
    footprint and field, why)]."""
    return list(_field_notes.get(_board_key(), ()))


def _drill(pad_id):
    """A pad's plated drill, or None (an SMD pad, a hole that is not plated)."""
    obj = lookup(owned_name(f"KLS F.Cu drill {pad_id}"))
    return obj if obj is not None and obj.get("kls_plated") and len(obj.data.vertices) else None


def _fitted(frame):
    """The footprint's part is on the board: a model KiCad shows, not DNP."""
    flags = list(frame.get("kls_model_visible", ()))
    return frame.get("kls_dnp") != 1 and bool(frame.get("kls_model_paths")) and (not flags or any(flags))


def offer(frame, pad_id):
    """Why the pad (`pad_id`, on footprint `frame`) can take no wire added by hand, or None
    when it can: a plated through-hole pad with nothing in its hole (its part not fitted:
    DNP, or no part)."""
    reference = frame.get("kls_reference", "?")
    if wire_spec(frame) or pad_spec(frame):
        return f"{reference} is a KiCad wire footprint: each of its pads has its wire"
    found = _field(frame, pad_id)
    if found is not None:
        why = _cannot(frame, pad_id)
        return f"KiCad's field \u201c{found[0]}\u201d " + (f"gives it no wire: {why}" if why
                                                             else "gives its wire (below)")
    item = setting(frame["kls_id"], pad_id)
    if item is not None and item.added:
        return "It has a wire (below)"
    return _cannot(frame, pad_id)


def _cannot(frame, pad_id):
    """Why a pad can take no wire of its own (a clicked one, a KiCad field's), or None."""
    reference = frame.get("kls_reference", "?")
    if lookup(owned_name(f"KLS F.Cu drill {pad_id}")) is None:
        return "Only plated through-hole pads take a wire so far"
    if _drill(pad_id) is None:
        return "Its hole is not plated"
    if _fitted(frame):
        return f"{reference}'s part is fitted: its pin is in the hole (a DNP part's pads take wires)"
    return None


def drill_spec(drill):
    """A clicked pad's wire (conductor diameter, jacket outside; m): the largest of KiCad's
    own wires (KICAD_WIRES) whose conductor is at least DRILL_CLEAR_M narrower than the drill,
    else the smallest."""
    room = min(drill["kls_drill_size"]) - DRILL_CLEAR_M
    fitting = [wire for wire in KICAD_WIRES if wire[0] * 1e-3 <= room + 1e-9] or KICAD_WIRES[:1]
    return fitting[-1][0] * 1e-3, fitting[-1][1] * 1e-3


def add(footprint_id, pad_id):
    """Give a clicked pad a wire (`offer`): its settings marked added, heading away from its
    footprint's origin (along the footprint's way when the pad is on it), then the wires
    again. Its settings, or None when the pad can take none. (Settings held from before an
    add or `remove` may point at moved memory: find them again with `setting`.)"""
    from . import footprints
    found = footprints.pad(pad_id)
    if found is None or found[0]["kls_id"] != footprint_id or offer(found[0], pad_id) is not None:
        return None
    item = setting(footprint_id, pad_id, create=True)
    item.added = True
    _length_changed(item, None)  # (its Direction aimed there: `_aim`)
    return setting(footprint_id, pad_id)  # found again: adding to Scene.kileido_wires may move its items


def _aim(frame, pad_id, drill):
    """A new wire of its own on a pad (a clicked one, a KiCad field's) heads away from its
    footprint's origin (along the footprint's way when the pad is on it): its Direction set
    once (AIMED), then as the user or a field leaves it."""
    item = setting(frame["kls_id"], pad_id, create=True)
    if item is None or item.get(AIMED):
        return
    local = frame.matrix_basis.inverted() @ drill.location
    # Direction turns the frame's -Y (KiCad's +Y) to (sin, -cos): away from the origin
    item["direction"] = round(math.atan2(local.x, -local.y), 6) if math.hypot(local.x, local.y) > ALIGN_M else 0.0
    item[AIMED] = 1  # (IDProperties: no update)


def remove(footprint_id, pad_id):
    """Take a wire added by hand off its pad: its settings go (a wire chosen to twist with it
    back to Automatic), then the wires again."""
    items = getattr(bpy.context.scene, "kileido_wires", None)
    item = setting(footprint_id, pad_id)
    if items is None or item is None or not item.added:
        return
    partner = _find(item, item.twist_partner)
    if partner is not None and partner.twist_partner == _wire_id(item):
        partner.twist_partner = AUTO
    key = (item.board, item.footprint_id, item.pad_id)
    items.remove(next(index for index, other in enumerate(items)
                      if (other.board, other.footprint_id, other.pad_id) == key))
    for _ in each_loaded():
        refresh()


class KILEIDO_OT_wire_add(bpy.types.Operator):
    bl_idname = "kileido.wire_add"
    bl_label = "Add a wire"
    bl_description = "Solder a wire into this pad: sized to its drill, heading away from its footprint"
    bl_options = {"REGISTER", "UNDO"}

    footprint_id: StringProperty()
    pad_id: StringProperty()

    def execute(self, context):
        if add(self.footprint_id, self.pad_id) is None:
            self.report({"WARNING"}, "KiLeidoscope: this pad cannot take a wire")
            return {"CANCELLED"}
        return {"FINISHED"}


class KILEIDO_OT_wire_remove(bpy.types.Operator):
    bl_idname = "kileido.wire_remove"
    bl_label = "Remove the wire"
    bl_description = "Take this wire off its pad, and its settings with it"
    bl_options = {"REGISTER", "UNDO"}

    footprint_id: StringProperty()
    pad_id: StringProperty()

    def execute(self, context):
        remove(self.footprint_id, self.pad_id)
        return {"FINISHED"}


# A housing plugged onto a footprint (wire_libraries housings: a crimp housing on a pin
# header): the user clicks the part, the Wires column offers the housings that mate with it
# (`plug_offer`), and each of its contacts' pads gets a wire starting there (`plug`)

def plugged(footprint_id):
    """The key of the housing plugged onto footprint `footprint_id` on this board, or ""."""
    key = _board_key()
    return next((item.housing_key for item in getattr(bpy.context.scene, "kileido_wires", ())
                 if item.board == key and item.footprint_id == footprint_id and item.housing_key), "")


def plug_offer():
    """The part last clicked (or the clicked pad's) when a wire library's housing plugs onto
    it, or one is plugged on: (its reference, its id, [(key, name, library name)] of the
    housings that mate with it, the key of the one plugged on or ""), else None."""
    from . import footprints
    if _clicked.get("board") != _board_key():
        return None
    footprint_id = _clicked.get("footprint")
    if footprint_id is None and _clicked.get("pad"):
        found = footprints.pad(_clicked["pad"])
        footprint_id = found[0]["kls_id"] if found is not None else None
    frame = components.find(components.FRAME, footprint_id) if footprint_id else None
    if frame is None:
        return None
    offers = [(key, name, library) for key, name, library, _entry
              in wire_libraries.housings(frame.get("kls_library_id", ""))]
    held = plugged(footprint_id)
    return (frame.get("kls_reference", "?"), footprint_id, offers, held) if offers or held else None


def _contacts(collection):
    """A housing's contacts: {its pad's number (text): where its wire leaves it, in the
    footprint's frame (numpy (3,))}."""
    return {str(int(obj[wire_libraries.ATTACH])): np.array(_world(obj))[:3, 3] for obj in collection.all_objects
            if obj.get(wire_libraries.ATTACH) is not None}


def plug(footprint_id, key):
    """Plug housing `key` onto footprint `footprint_id`: each pad it has a contact for gets a
    wire from there (its settings marked with the housing), heading across the contacts' row
    (the way a flat cable bends), into the housing's own cable when it names one, its Length
    PLUG_FAN_MM past its bend; then the wires again. False when it cannot."""
    frame = components.find(components.FRAME, footprint_id)
    found = wire_libraries.housing(key) if frame is not None and frame.get("kls_pads") is not None else None
    if found is None:
        return False
    entry, collection = found
    contacts = _contacts(collection)
    pads = {pad_id: str(number) for pad_id, (number, _net) in frame["kls_pads"].items() if str(number) in contacts}
    if not pads:
        return False
    row = [contacts[number] for number in sorted(pads.values(), key=_number_order)]
    across = 0.5 * math.pi if abs(row[-1][1] - row[0][1]) >= abs(row[-1][0] - row[0][0]) else 0.0
    cable, outside = "", entry["outside"]
    if entry["cable"]:  # the housing's own cable, from its library
        wanted = wire_libraries.SEPARATOR.join((key.partition(wire_libraries.SEPARATOR)[0], entry["cable"]))
        held = next((found for found in wire_libraries.cables() if found[0] == wanted), None)
        if held is not None:
            cable, outside = wanted, held[3]["outside"]
    for pad_id in pads:
        item = setting(footprint_id, pad_id, create=True)
        item.housing_key, item.cable_key, item.added = key, cable, False
        if not item.get(AIMED):
            item["direction"], item[AIMED] = round(across, 6), 1  # (IDProperties: no update)
        item["length_mm"] = round(_plug_length(outside) * 1e3 + PLUG_FAN_MM, 1)
        item["kls_sized"] = 1
    for _ in each_loaded():
        refresh()
    return True


def unplug(footprint_id):
    """Take the housing off footprint `footprint_id`: its wires' settings go (a wire chosen to
    twist with one of them back to Automatic), then the wires again."""
    items = getattr(bpy.context.scene, "kileido_wires", None)
    if items is None:
        return
    key = _board_key()
    going = {_wire_id(item) for item in items
             if item.board == key and item.footprint_id == footprint_id and item.housing_key}
    for item in items:
        if item.twist_partner in going:
            item.twist_partner = AUTO
    for index in reversed([index for index, item in enumerate(items) if _wire_id(item) in going
                           and item.board == key]):
        items.remove(index)
    for _ in each_loaded():
        refresh()


class KILEIDO_OT_wire_plug(bpy.types.Operator):
    bl_idname = "kileido.wire_plug"
    bl_label = "Plug in"
    bl_description = "Plug this housing onto the part: a wire from each of its contacts"
    bl_options = {"REGISTER", "UNDO"}

    footprint_id: StringProperty()
    key: StringProperty()

    def execute(self, context):
        if not plug(self.footprint_id, self.key):
            self.report({"WARNING"}, "KiLeidoscope: this housing cannot be plugged in here")
            return {"CANCELLED"}
        return {"FINISHED"}


class KILEIDO_OT_wire_unplug(bpy.types.Operator):
    bl_idname = "kileido.wire_unplug"
    bl_label = "Unplug"
    bl_description = "Take the housing off the part, and its wires with it"
    bl_options = {"REGISTER", "UNDO"}

    footprint_id: StringProperty()

    def execute(self, context):
        unplug(self.footprint_id)
        return {"FINISHED"}


def save_look(footprint_id, pad_id, material, name, kind="jacket"):
    """Save `material` to My wires as look `name` for a wire's `kind` (wire_libraries.save_look),
    then give this wire (its settings by `footprint_id`, `pad_id`) that look, as saving a part
    to My parts does: what was saved is what it shows. Returns the file."""
    file = wire_libraries.save_look(material, name, kind)
    item = setting(footprint_id, pad_id)
    if item is not None:
        item[LOOK_KEYS[kind]] = wire_libraries.SEPARATOR.join((wire_libraries.MY_KEY, name))  # (no update)
        _length_changed(item, None)
    return file


def chosen(context=None):
    """The wire whose settings the Wires column shows: the active object's (one of a wire's
    pieces: its conductor, jacket, path, end item, cable model or along item; a path or a
    cable's its first wire's), on the board in use; else None."""
    context = context or bpy.context
    obj = context.active_object
    if obj is None or obj.get(FOOTPRINT) is None or obj.get(PAD) is None or board.collection is None:
        return None
    if obj.name not in board.collection.all_objects:
        return None
    clicked = str(context.scene.get(wire_paths.CHOSEN, ""))
    if obj.get(PIECE) == wire_paths.PATH and clicked:  # a shared path: the wire clicked, if it runs along it
        footprint_id, _, pad_id = clicked.partition("/")
        jacket = components.find(components.WIRE, footprint_id, pad_id, JACKET)
        if jacket is not None and wire_paths.path_for(jacket) == obj:
            return setting(footprint_id, pad_id)
    return setting(obj[FOOTPRINT], obj[PAD])


class KILEIDO_OT_wire_select(bpy.types.Operator):
    bl_idname = "kileido.wire_select"
    bl_label = "Choose this wire"
    bl_description = "Select this wire in the view, its settings shown here (as a click on it does)"
    bl_options = {"REGISTER", "UNDO"}

    footprint_id: StringProperty()
    pad_id: StringProperty()

    def execute(self, context):
        from . import pick  # (it does not import this module: no loop)
        jacket = components.find(components.WIRE, self.footprint_id, self.pad_id, JACKET)
        if jacket is None:
            return {"CANCELLED"}
        pick.select_part(context, self.pad_id, jacket)
        return {"FINISHED"}


class KILEIDO_OT_wire_save_look(bpy.types.Operator):
    bl_idname = "kileido.wire_save_look"
    bl_label = "Save look to My wires"
    bl_description = ("Save a material, as it is now, to My wires as a wire look (this wire's jacket material, or "
                      "any other): every wire can then take it in its Look list, and this wire takes it now")
    bl_options = {"REGISTER"}

    footprint_id: StringProperty()
    pad_id: StringProperty()
    material: StringProperty(name="Material", description="The material to save as the look")
    name: StringProperty(name="Name", description="The look's name in the Look lists")
    kind: bpy.props.EnumProperty(name="For", items=(("jacket", "Jacket", "A look for a wire's jacket"),
                                                    ("conductor", "Conductor", "A look for a wire's conductor")))

    def invoke(self, context, event):
        jacket = components.find(components.WIRE, self.footprint_id, self.pad_id, JACKET)
        if not self.material and jacket is not None and len(jacket.data.materials):
            self.material = jacket.data.materials[0].name  # this wire's: a start, any material will do
        if not self.name:
            own = self.material.startswith("KLS ") or not self.material  # KiLeidoscope's own: a name of yours
            self.name = "My jacket" if own else self.material
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop_search(self, "material", bpy.data, "materials")
        layout.prop(self, "name")
        layout.prop(self, "kind")

    def execute(self, context):
        material = bpy.data.materials.get(self.material)
        if material is None or not self.name.strip():
            self.report({"WARNING"}, "KiLeidoscope: pick a material and give the look a name")
            return {"CANCELLED"}
        try:
            file = save_look(self.footprint_id, self.pad_id, material, self.name.strip(), self.kind)
        except OSError as error:
            self.report({"ERROR"}, f"KiLeidoscope: the look could not be saved: {error}")
            return {"CANCELLED"}
        self.report({"INFO"}, f"KiLeidoscope: look saved to {file}")
        return {"FINISHED"}


CLASSES = (KILEIDO_PG_wire, KILEIDO_OT_wire_add, KILEIDO_OT_wire_remove, KILEIDO_OT_wire_save_look,
           KILEIDO_OT_wire_select, KILEIDO_OT_wire_plug, KILEIDO_OT_wire_unplug)


def wire_spec(frame):
    """(conductor diameter, jacket outside, strain relief) from a KiCad wire footprint's name
    (metres; relief True for _Relief and _Relief2x), or None."""
    name = str(frame.get("kls_library_id", "")).rpartition(":")[2]
    found = SOLDER_WIRE.match(name)
    return None if found is None else (float(found["d"]) * 1e-3, float(found["od"]) * 1e-3, bool(found["relief"]))


def pad_spec(frame):
    """(conductor diameter, jacket outside) in metres for KiCad's SMD wire pad footprint
    (SolderWirePad_1x01_SMD_2x4mm), from its pad's width (its name gives no wire): the
    largest of KiCad's own wires whose conductor is at most PAD_FILL of it; or None."""
    name = str(frame.get("kls_library_id", "")).rpartition(":")[2]
    found = WIRE_PAD.match(name)
    if found is None:
        return None
    fitting = [wire for wire in KICAD_WIRES if wire[0] <= PAD_FILL * float(found["w"]) + 1e-9] or KICAD_WIRES[:1]
    return fitting[-1][0] * 1e-3, fitting[-1][1] * 1e-3


def _reliefs(local, pads, holes, to_frame):
    """A relief footprint's strain-relief holes in line with this pad (`local`, in the
    frame), as distances from it along KiCad's +Y (the frame's -Y), nearest first. KiCad's
    footprints draw the wire's way in their fab layers: over the board from the pad into
    the first hole, under it into the second (_Relief2x), out on top; each hole two bend
    radii (3 x the jacket's outside) from the last."""
    found = []
    for hole_id in pads.keys():
        hole = holes.get(hole_id)
        if hole is None:
            continue
        at = to_frame @ Vector(hole.location)
        along = local.y - at.y
        if abs(at.x - local.x) < ALIGN_M and along > 0:
            found.append(round(along, 9))
    return tuple(sorted(found))


def default_colour(net, index):
    """A wire's colour (a COLOURS name) from its pad's net: ground black, supply red, others
    the `index`-th of SEQUENCE."""
    name = net.rpartition("/")[2].upper()  # a hierarchical net: its own name
    if name.endswith("-") or name.startswith(GROUNDS):
        return "black"
    if name.endswith("+") or name.startswith(SUPPLIES):
        return "red"
    return SEQUENCE[index % len(SEQUENCE)]


def refresh():
    """Every wire as the board is now: built where its inputs changed, kept where not,
    removed where its footprint or pad went; the solder is built again when a wire changed."""
    if board.collection is None:
        return
    group = next((child for child in board.collection.children if child.get("kls_group") == "components"), None)
    frames = [obj for obj in (group.objects if group is not None else ())
              if obj.get("kls_footprint") == 1 and obj.get("kls_active") == 1]
    drills, holes = {}, {}  # plated: a wire's pad; not: a strain-relief hole
    for obj in board.collection.all_objects:
        if obj.get("kls_drill") and len(obj.data.vertices):
            (drills if obj.get("kls_plated") else holes)[obj.get("kls_id")] = obj
    outlines = {}  # copper layer -> {pad id: its outline}, read once
    wanted, changed, sequence, jobs = set(), False, 0, []  # jobs: each wire, built once its pair is known
    # What to wire, in turn: each wire footprint's pads, then pads given a wire by hand (`add`) in
    # the order they were (a net's colour from SEQUENCE: an added wire never recolours another)
    work = [(frame, sorted(frame["kls_pads"], key=lambda pad: _number_order(frame["kls_pads"][pad][0])))
            for frame in frames if (wire_spec(frame) or pad_spec(frame)) and frame.get("kls_pads") is not None]
    notes, fielded = _field_notes.setdefault(_board_key(), []), set()
    notes.clear()
    for frame in frames:  # a KiCad field's wire on any other footprint's pad that can take one
        if wire_spec(frame) or pad_spec(frame) or frame.get("kls_pads") is None:
            continue
        named, missing = _field_pads(frame)
        reference = frame.get("kls_reference", "?")
        notes.extend((f"{reference}: \u201c{name}\u201d", "No pad of that number") for name in missing)
        taking = []
        for pad_id in named:
            why = _cannot(frame, pad_id)
            if why:
                notes.append((f"{reference}: \u201c{_field(frame, pad_id)[0]}\u201d", why))
            else:
                taking.append(pad_id)
                fielded.add((frame["kls_id"], pad_id))
        if taking:
            work.append((frame, taking))
    by_id = {frame["kls_id"]: frame for frame in frames}
    plugs = {frame["kls_id"] for frame in frames if plugged(frame["kls_id"])}
    for item in getattr(bpy.context.scene, "kileido_wires", ()):
        frame = by_id.get(item.footprint_id) if item.added and item.board == _board_key() else None
        frame = None if frame is not None and frame["kls_id"] in plugs else frame  # (a housing's wires: below)
        if (frame is not None and not (wire_spec(frame) or pad_spec(frame)) and item.pad_id in frame.get("kls_pads", {})
                and (item.footprint_id, item.pad_id) not in fielded):
            work.append((frame, [item.pad_id]))
    wired = set()  # wire footprints with a wire: no missing-model box (a clicked pad's footprint keeps its own)
    own = set()  # other footprints with wires of their own (clicked, a field's): a DNP one's model not drawn
    fits = _fits.setdefault(_board_key(), {})
    fits.clear()
    diameters = _conductors.setdefault(_board_key(), {})  # (`end_note`)
    diameters.clear()
    for frame, pad_ids in work:
        through, flat = wire_spec(frame), pad_spec(frame)
        pads = frame["kls_pads"]
        to_frame = frame.matrix_basis.inverted()  # frames, drills and copper all hang from the board's root
        layer = "B.Cu" if frame.get("kls_side") == "bottom" else "F.Cu"
        for pad_id in pad_ids:
            number, net = pads[pad_id]
            if not flat:  # a wire footprint's through-hole pad, or a clicked one
                drill = drills.get(pad_id)
                if drill is None:
                    continue
                local = to_frame @ Vector(drill.location)
                reliefs = _reliefs(local, pads, holes, to_frame) if through and through[2] else ()
                shape = ("through", round(local.x, 9), round(local.y, 9), round(board.thickness_m, 9), reliefs)
                if not through:  # a clicked pad's, a field's: heading away from the footprint
                    _aim(frame, pad_id, drill)
                size = through[:2] if through else drill_spec(drill)
                route = _route_length(board.thickness_m, size[1], reliefs)
            else:
                if layer not in outlines:
                    outlines[layer] = _outlines(layer)
                outline = outlines[layer].get(pad_id)
                if outline is None:
                    continue
                ring, matrix = outline
                local = np.array([tuple(to_frame @ (matrix @ Vector((x, y, 0.0)))) for x, y in ring])
                shape = ("flat", round(float(local[:, 0].mean()), 9), round(float(local[:, 1].max()), 9),
                         round(float(local[:, 1].min()), 9))
                size, route = flat, _ramp_length(*flat)
            found = _field(frame, pad_id)
            choice = _choices(frame, pad_id, str(net), sequence, size, route,
                              parse_field(found[1])[0] if found is not None else None)
            if shape[0] == "through":  # the drill fit (`fit_note`)
                fits[(frame["kls_id"], pad_id)] = (choice["diameter"], min(drill["kls_drill_size"]))
            if shape[0] == "through" and choice["strands"] is not None:  # how far up the solder wicks
                if layer not in outlines:
                    outlines[layer] = _outlines(layer)
                choice["wick"] = _wick(outlines[layer].get(pad_id), drill, choice["diameter"])
            sequence += choice.pop("sequenced")
            jobs.append((frame, pad_id, str(number), str(net), shape, choice))
            wanted.update(((frame["kls_id"], pad_id, CONDUCTOR), (frame["kls_id"], pad_id, JACKET)))
            if "end" in choice:
                wanted.add((frame["kls_id"], pad_id, END))
            diameters[(frame["kls_id"], pad_id)] = choice["diameter"]
            if through or flat:
                wired.add(frame["kls_id"])
            else:
                own.add(frame["kls_id"])
    for frame in frames:  # a housing plugged onto the footprint: a wire from each of its contacts
        key = plugged(frame["kls_id"]) if frame["kls_id"] in plugs else ""
        found = wire_libraries.housing(key) if key and frame.get("kls_pads") is not None else None
        if found is None:  # (its library gone: no wires; the Wires column says so, `plug_offer`)
            continue
        entry, collection = found
        contacts, pads, first = _contacts(collection), frame["kls_pads"], True
        for pad_id in sorted(pads, key=lambda pad: _number_order(pads[pad][0])):
            number, net = pads[pad_id]
            at = contacts.get(str(number))
            if at is None:
                continue
            shape = ("plug", *(round(float(value), 9) for value in at), round(entry["strip"], 9),
                     round(entry["jacket"], 9))
            size = (entry["conductor"], entry["outside"])
            choice = _choices(frame, pad_id, str(net), sequence, size, _plug_length(size[1]))
            if first:  # the housing: placed with its first pad's wire
                choice["housing"] = {"collection": collection.name}
                wanted.add((frame["kls_id"], pad_id, HOUSING))
                first = False
            sequence += choice.pop("sequenced")
            jobs.append((frame, pad_id, str(number), str(net), shape, choice))
            wanted.update(((frame["kls_id"], pad_id, CONDUCTOR), (frame["kls_id"], pad_id, JACKET)))
            if "end" in choice:
                wanted.add((frame["kls_id"], pad_id, END))
            diameters[(frame["kls_id"], pad_id)] = choice["diameter"]
    for frame in frames:
        changed_box = (frame["kls_id"] in wired) != (frame.get(WIRED) == 1)
        changed_dnp = (frame["kls_id"] in own) != (frame.get(WIRED_DNP) == 1)
        if changed_box:
            frame[WIRED] = int(frame["kls_id"] in wired)
        if changed_dnp:  # a DNP part's model: not drawn while its pads have wires (models.wired_dnp)
            frame[WIRED_DNP] = int(frame["kls_id"] in own)
            for name in board.model_objects_by_fp.get(frame["kls_id"], ()):
                model = board.collection.all_objects.get(name)
                if model is not None:
                    set_visible(model, models.model_is_visible(frame, model))
        if changed_box or changed_dnp:
            box = components.find(components.PLACEHOLDER, frame["kls_id"])
            if box is not None:
                set_visible(box, models.placeholder_visible(frame, frame["kls_id"]))
    _cable_up(jobs)  # a cable's cores: its size, where its model is, "cable" in their choices
    twisted = _pairs(jobs)  # a twisted pair's way on: "pair" in both its wires' choices (a cable's cores too)
    _bend_up(jobs, twisted, wanted)  # Bend by hand: "bend" in their choices, their paths as wanted
    for frame, pad_id, number, _net, shape, choice in jobs:
        if "model" in choice.get("cable", {}):
            wanted.add((frame["kls_id"], pad_id, MODEL))
        inputs = (VERSION, shape, choice)  # `choice`: named settings, each feature its own keys
        changed |= _wire(frame, pad_id, number, inputs, (VERSION, shape, _keyed(choice)))
        if "bend" in choice:
            _hook_bend(frame["kls_id"], pad_id, choice)
            _end_up(frame, pad_id, number, choice)
        if "model" in choice.get("cable", {}):
            _hook_model(frame["kls_id"], pad_id, choice["cable"])
        _along_up(frame, pad_id, number, choice, wanted)
    for obj in [obj for obj in board.collection.all_objects if obj.get(FOOTPRINT) is not None]:
        if (obj[FOOTPRINT], obj.get(PAD), obj.get(PIECE)) not in wanted:
            if obj.get(PIECE) in (wire_paths.PATH, wire_paths.ROUTE):  # a path: kept, hidden (it may come back)
                if not obj.get(wire_paths.PARKED):
                    wire_paths.park(obj)
                continue
            mesh = obj.data
            bpy.data.objects.remove(obj)
            if isinstance(mesh, bpy.types.Mesh) and mesh.users == 0:  # (an end item's: the library's, kept)
                bpy.data.meshes.remove(mesh)
            changed = True
    _follow_cut_here(cut.plane_state())  # a wire on the cut plane's removed side hidden
    _drop_unused_looks()
    _drop_unused_ends()
    if changed:
        solder.invalidate()


_last_pairs = {}  # (board, footprint id, pad id) -> the "pair" its wire was last built with (`last_pair`)


def pair_partner(net, nets):
    """KiCad's differential-pair naming rule (kileido_bridge/selection.py diff_pair_partner;
    copied, as the add-on never imports the bridge): a final "+"/"-" or "P"/"N" pairs with
    the other suffix, if a net of that name is in `nets`."""
    if not net:
        return None
    swap = {"+": "-", "-": "+", "P": "N", "N": "P"}.get(net[-1])
    if swap is None:
        return None
    partner = net[:-1] + swap
    return partner if partner in nets and partner != net else None


def pair_rows(item):
    """The Wires column's rows for twisting: (property, label) for Twist with, and Twists per
    cm for a wire with a pair."""
    return (("twist_with", "Twist with"), *((("twists_per_cm", "Twists per cm"),) if item.get(PARTNER) else ()))


def twisted(item):
    """This wire (`item`: its settings) twists with its pair's other wire."""
    return last_pair(item.footprint_id, item.pad_id) is not None


_fits = {}  # board key -> {(footprint id, pad id): (its through-hole wire's conductor, its drill's narrowest; m)}


def fit_note(item):
    """Why a through-hole wire (`item`: its settings) cannot go through its hole as built
    (its conductor wider than the drill: an AWG gauge too thick for it), for the Wires column; else None."""
    found = _fits.get(_board_key(), {}).get((item.footprint_id, item.pad_id))
    if found is None or found[0] <= found[1] + 1e-9:
        return None
    return f"Too thick for its hole: a {found[0] * 1e3:.2f} mm conductor in a {found[1] * 1e3:.2f} mm drill"


def twist_note(item):
    """Why a wire with a pair (chosen, or KiCad's) does not twist, for the Wires column; else None."""
    if not item.get(PARTNER) or item.twist_partner == NONE or twisted(item):
        return None
    return (f"Not twisted: the two must run the same way, side by side at most {PAIR_REACH_M * 1e3:.0f} mm "
            f"apart, and be long enough to come together")


def last_pair(footprint_id, pad_id):
    """The twisted pair (`_pair_shape`) a wire on this board was last built with, or None."""
    return _last_pairs.get((_board_key(), footprint_id, pad_id))


def _pairs(jobs):
    """Twisted pairs among the wires (`jobs`: refresh's (frame, pad id, number, net, shape,
    choice) each): two wires chosen for each other (Twist with: the other wire, in both), then
    among the rest two whose nets KiCad pairs (`pair_partner`) and whose straights run side by
    side (`_lineup`); a net with several wires pairs each with the nearest of its partner
    net's. Each wire's settings learn its partner (PARTNER: the Wires column's Twists per cm).
    Unless Twist with is None in either, each one's choice takes "pair" (`_pair_shape`; Twists
    per cm the chosen pair's first wire's, KiCad's pair's "+"/"P" wire's) where they line up;
    not lined up, or too short to come together, both stay single wires. Returns the pairs
    that twist: [(first's job index, second's)]."""
    ids = [f"{job[0]['kls_id']}/{job[1]}" for job in jobs]
    items = [setting(job[0]["kls_id"], job[1]) for job in jobs]
    wants = [item.twist_partner if item is not None else AUTO for item in items]
    index_of = {wire: index for index, wire in enumerate(ids)}
    partners, found = {}, []  # job index -> its partner's; (first, second, lineup) each pair
    cabled_jobs = {index for index, job in enumerate(jobs) if "cable" in job[5]}  # they run into its model
    for first, wanted in enumerate(wants):
        second = index_of.get(wanted)
        if (second is not None and second > first and wants[second] == ids[first]
                and not {first, second} & cabled_jobs):
            partners[first], partners[second] = second, first
            found.append((first, second, _lineup(jobs[first], jobs[second])))
    free = [index for index in range(len(jobs))  # (a chosen wire gone: Automatic)
            if index not in partners and index not in cabled_jobs]
    nets = {jobs[index][3] for index in free}
    for net in sorted(nets):
        other = pair_partner(net, nets)
        if other is None or net[-1] not in "+P":  # each pair once, from its "+"/"P" wire
            continue
        options = []
        for first in free:
            for second in free:
                if jobs[first][3] == net and jobs[second][3] == other:
                    lineup = _lineup(jobs[first], jobs[second])
                    if lineup is not None:
                        options.append((lineup["apart"], first, second, lineup))
        for _, first, second, lineup in sorted(options, key=lambda option: option[:3]):
            if first in partners or second in partners:
                continue
            partners[first], partners[second] = second, first
            found.append((first, second, lineup))
    twisted = []
    for first, second, lineup in found:
        if lineup is not None and NONE not in (wants[first], wants[second]):
            turns = 100.0 * (items[first].twists_per_cm if items[first] is not None else TWISTS_PER_CM)
            shapes = _pair_shape(lineup, (jobs[first][5], jobs[second][5]), turns)
            for index, shape in zip((first, second), shapes or ()):
                jobs[index][5]["pair"] = shape
            if shapes:
                twisted.append((first, second))
    key = _board_key()
    for stale in [stale for stale in _last_pairs if stale[0] == key]:
        del _last_pairs[stale]
    for index, (frame, pad_id, _, _, _, choice) in enumerate(jobs):
        if "pair" in choice:
            _last_pairs[(key, frame["kls_id"], pad_id)] = choice["pair"]
        item = setting(frame["kls_id"], pad_id)
        mark = f"{jobs[partners[index]][0]['kls_id']}/{jobs[partners[index]][1]}" if index in partners else ""
        if item is not None and item.get(PARTNER, "") != mark:
            item[PARTNER] = mark  # (an IDProperty: no update)
    return twisted


def _choices(frame, pad_id, net, sequence, size, route, fixed=None):
    """A wire's settings as they stand: its own (the Wires column: KILEIDO_PG_wire), else
    the defaults: the footprint's wire (`size`: conductor diameter, jacket outside, m), the
    colour its net gives (`sequence`: how many wires before it took one of SEQUENCE), and
    its route (`route`, m) and DEFAULT_RUN_MM long, tinned. An AWG gauge sizes the conductor
    (awg_diameter; stranded, its strands' bundle: STRANDING, `bundle_size`) and the jacket
    round it (its insulation's wall, WALLS_M). A KiCad field's settings (`fixed`:
    `parse_field`'s) win over the wire's own. {"diameter",
    "outside", "colour" (a COLOURS name, or "#rrggbb" for a custom one), "length" (m),
    "finish" ("tinned" or "bare"), "jacket_look", "conductor_look" (a wire library's look's
    material, by its name in this file: only with one), "direction" (radians; only when turned: a wire on the
    footprint's way keeps its key), "sequenced" (1 when its net's colour is one of SEQUENCE:
    a colour of its own leaves the other wires' colours as they were)}."""
    from_net = default_colour(net, sequence)
    item = setting(frame["kls_id"], pad_id, create=True)
    if item is not None and not item.get("kls_sized"):  # new: its route and DEFAULT_RUN_MM
        item["length_mm"] = max(ROUND_MM, round((route * 1e3 + DEFAULT_RUN_MM) / ROUND_MM) * ROUND_MM)
        item["kls_sized"] = 1  # (set as IDProperties: no update, which would refresh again)
    if item is not None and fixed:
        item = _Settings(item, fixed)
    length = (item.length_mm if item is not None else DEFAULT_LENGTH_MM) * 1e-3
    (diameter, outside), colour, finish = size[:2], from_net, "tinned"
    if item is not None:
        if item.gauge != "FOOTPRINT":
            gauge = int(item.gauge[3:])
            diameter = awg_diameter(gauge)
            if STRANDS and item.conductor == "STRANDED":  # its strands' bundle, a little wider than a solid one
                count, strand = STRANDING[item.insulation][gauge]
                diameter = strand * 1e-3 * bundle_size(count)
            outside = diameter + 2.0 * WALLS_M[item.insulation]
        if item.colour == "CUSTOM":
            colour = _hex(item.custom_colour)
        elif item.colour != "NET":
            colour = item.colour.lower()
        finish = item.finish.lower()
    direction = round(item.direction, 6) if item is not None else 0.0
    looks = {}  # a look's material, by its name in this file (read again: a new name, the wire built again)
    for kind, attribute in LOOK_KEYS.items():
        found = wire_libraries.material(getattr(item, attribute)) if item is not None and getattr(item, attribute) \
            else None
        if found is not None:
            looks[f"{kind}_look"] = found.name
    ending = {}  # an end item: its collection by its name in this file (read again: built again), where the
    found = wire_libraries.end(item.end_key) if item is not None and item.end_key else None  # jacket stops,
    if found is not None:  # how far the conductor runs on into it
        entry, collection = found
        ending["end"] = {"collection": collection.name, "strip": round(entry["strip"], 9),
                         "jacket": round(entry["jacket"], 9)}
    return {**looks, **ending, "diameter": round(diameter, 9), "outside": round(outside, 9), "colour": colour,
            "length": round(length, 9), "finish": finish, "sequenced": int(from_net not in ("red", "black")),
            **({"direction": direction} if direction else {}), **_conductor_choice(frame, item, diameter)}


def _hex(srgb):
    """A custom colour as "#rrggbb" (rounded to 8 bits a channel: its jacket material's key)."""
    return "#" + "".join(f"{min(255, max(0, round(channel * 255))):02x}" for channel in srgb[:3])


def _outlines(layer):
    """Each pad's outline on a copper layer: {pad id: (its largest ring (n, 2), the pads
    object's matrix into the board root's space)}."""
    obj = lookup(owned_name(f"KLS {layer} pads"))
    if obj is None:
        return {}
    matrix = obj.matrix_basis.copy()
    return {pad_id: (ring, matrix) for pad_id, ring in solder.pad_rings(obj).items()}


def _number_order(number):
    """Pads in their numbers' order: 1, 2, ..., 10, then the others by name."""
    number = str(number)
    return (0, int(number), "") if number.isdigit() else (1, 0, number)


def _wire(frame, pad_id, number, inputs, keyed=None):
    """One pad's wire, from `inputs`: (VERSION, its shape, its choice). The shape: ("through",
    its pad in the frame, the board's thickness, strain-relief holes) or ("flat", its pad's
    middle across, far and near end along the frame's Y). The choice (`_choices`): a dict of
    named settings, "diameter", "outside", "colour" (a COLOURS name or a custom colour's
    key), "length", "finish" ("tinned" or "bare"), and whatever a feature adds. Built again
    only when they changed or its meshes were emptied (a snapshot clears what it did not
    touch). True when built. `keyed`: what to tell a change by, when not all of `inputs` (a
    bent wire's Length: its path's)."""
    key = hashlib.sha1(json.dumps(keyed or inputs, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    footprint_id = frame["kls_id"]
    cable = inputs[2].get("cable") or {}
    names = (CONDUCTOR, JACKET)
    pieces = [components.find(components.WIRE, footprint_id, pad_id, piece) for piece in names]
    reference = frame.get("kls_reference", "")
    ends = _end_objects(footprint_id, pad_id)
    models = _placed_objects(footprint_id, pad_id, MODEL)
    housings = _placed_objects(footprint_id, pad_id, HOUSING)
    if (all(obj is not None and obj.get(KEY) == key and len(obj.data.vertices) for obj in pieces)
            and all(obj.get(KEY) == key for obj in ends) and bool(ends) == ("end" in inputs[2])
            and all(obj.get(KEY) == key for obj in models) and bool(models) == ("model" in cable)
            and all(obj.get(KEY) == key for obj in housings) and bool(housings) == ("housing" in inputs[2])):
        for obj, piece in zip(pieces, names):
            components.rename(obj, components.wire_name(reference, number, piece))  # a renumbered part
            board.touched.add(obj.name)
        for index, obj in enumerate(ends):
            components.rename(obj, components.wire_name(reference, number, f"{END} {index + 1}"))
            board.touched.add(obj.name)
        for index, obj in enumerate(models):
            components.rename(obj, components.wire_name(reference, number, f"{MODEL} {index + 1}"))
            board.touched.add(obj.name)
        for index, obj in enumerate(housings):
            components.rename(obj, components.wire_name(reference, number, f"{HOUSING} {index + 1}"))
            board.touched.add(obj.name)
        return False
    _, shape, choice = inputs
    diameter, outside, colour, finish = (choice[key] for key in ("diameter", "outside", "colour", "finish"))
    if "bend" in choice:  # bent by hand: the lead's centre line, swept on along the path by `_hook_bend`
        return _bent_wire(frame, pad_id, number, choice, key, _bend_line(shape, choice)[:3], shape[0])
    points, tangents, strip = _centre_line(shape, choice)
    conductor, jacket = (points, tangents), (points[strip:], tangents[strip:])
    ending = choice.get("end")
    if ending is not None:  # the conductor runs on into the item; the jacket stops where its entry says
        ahead = np.asarray(tangents[-1], dtype=float) / np.linalg.norm(tangents[-1])
        if ending["strip"] > 1e-9:
            conductor = (np.vstack((points, points[-1] + ahead * ending["strip"])), np.vstack((tangents, ahead)))
        jacket = _trimmed(*jacket, ending["jacket"])
    meshes = {CONDUCTOR: (_tube(*conductor, diameter / 2),
                          _look_material(choice.get("conductor_look")) or _material_conductor(finish), conductor[0]),
              JACKET: (_tube(*jacket, outside / 2, diameter / 2 + JACKET_GAP_M),
                       _look_material(choice.get("jacket_look")) or _material_jacket(colour), jacket[0])}
    tint = (*shading.srgb_to_linear(_jacket_srgb(colour)), 1.0)  # what a look reads (wire_libraries.COLOUR_ATTRIBUTE)
    for obj, piece in zip(pieces, names):
        (vertices, faces, smooth), material, line = meshes[piece]
        if obj is not None:
            wire_paths.unhook(obj)  # (bent by hand before)
        name = components.wire_name(reference, number, piece)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(vertices.tolist(), [], faces)
        mesh.polygons.foreach_set("use_smooth", smooth)
        mesh.materials.append(material)
        _uv_map(mesh, line)
        mesh.update()
        if obj is None:
            obj = bpy.data.objects.new(name, mesh)
            obj["kileido_owned"] = 1
            obj[FOOTPRINT], obj[PAD], obj[PIECE] = footprint_id, pad_id, piece
            link_owned(obj, "components")
        else:
            old = obj.data
            obj.data = mesh  # a new mesh: the solder sees the wire changed (solder._parts)
            if old is not None and old.users == 0:
                bpy.data.meshes.remove(old)
        obj[KEY] = key
        obj[wire_libraries.COLOUR_ATTRIBUTE] = tint
        obj[FLAT] = int(shape[0] == "flat")  # its pad takes a hand-soldered joint (solder._build_hand)
        obj[PLUG] = int(shape[0] == "plug")  # from a housing's contact: no joint (solder._parts)
        obj["kls_side"] = frame.get("kls_side", "top")
        obj["kls_role"] = solder.CONTACTS if piece == CONDUCTOR else JACKET_ROLE
        if piece == CONDUCTOR:  # stranded: this mesh is the bundle's outline, the strands drawn on it
            _strands(obj, choice, material, shape[0], strip)
        components.attach(obj, frame, Matrix.Identity(4))
        components.rename(obj, name)
        focus.wire_focus(obj)  # never cut; its jacket see-through with Transparent jackets
        set_visible(obj, True)
        obj[CUT_AWAY] = 0  # (`refresh` hides it again where the cut plane leaves it)
        board.touched.add(obj.name)
    _place_end(frame, pad_id, reference, number, key, ending, points, tangents)
    _place_model(frame, pad_id, reference, number, key, cable)
    _place_housing(frame, pad_id, reference, number, key, choice.get("housing"))
    return True


def _keyed(choice):
    """What tells a wire's change (`_wire`'s `keyed`): a bent one's Length and a pair's end
    are its path's (wire_paths.ensure), not its meshes'."""
    if "bend" not in choice:
        return choice
    keyed = {name: value for name, value in choice.items() if name != "length"}
    if "pair" in keyed:
        keyed["pair"] = {name: value for name, value in keyed["pair"].items() if name not in ("end", "on")}
    return keyed


def _bend_line(shape, choice):
    """A bent wire's centre line up to its path (wire_paths): its lead (`_lead`); a pair's on
    to where its twist has set in. (points, tangents, the index where the jacket starts, its
    length there as Length counts it)."""
    lead = _lead(shape, choice)
    pair = choice.get("pair")
    if pair is None:
        return lead["points"], lead["tangents"], lead["strip"], lead["length"]
    set_in = pair["onset"] + pair["settle"]
    w = _pair_samples(pair, set_in)
    tail, onward = _pair_at(pair, np.append(w[w < set_in - 1e-9], set_in))
    tail, onward = _moved(lead["heading"], tail, onward)
    run = np.vstack((lead["points"][-1:], tail))
    return (np.vstack((lead["points"], tail)), np.vstack((lead["tangents"], onward)), lead["strip"],
            lead["length"] + float(np.linalg.norm(np.diff(run, axis=0), axis=1).sum()))


def _bend_up(jobs, twisted, wanted):
    """Bend by hand (wire_paths): each plain wire and twisted pair (no end item, no cable)
    takes "bend" in its choice: its path's owner (the wire; a pair's first), where the path
    starts ("anchor", in its own footprint's frame) and the wire's "offset" from it there
    (a pair's), "turns" a metre, "step", "lead" (its length before the path) and "factor"
    (its length along the path per metre of path). Its path made, kept or stretched to its
    Length (the shorter wire's, a pair's), and wanted."""
    for frame, pad_id, number, _net, shape, choice in jobs:  # a cable's path, on its first core's wire
        cable = choice.get("cable", {})
        if "model" in cable:
            model = np.array(cable["model"]).reshape(4, 4)
            cable["route"] = 1  # (its model drawn along it: `_hook_model`)
            route = wire_paths.ensure(frame, pad_id, frame.get("kls_reference", ""), number, model[:3, 3],
                                      model[:3, 1], cable["length"], wire_paths.ROUTE)
            if route.get(wire_paths.MOUTH) is None:  # (new: where its mouth is, for wire_paths._sync)
                route[wire_paths.MOUTH] = [round(float(value), 7) for value in (*model[:3, 3], *model[:3, 1])]
            wanted.add((frame["kls_id"], pad_id, wire_paths.ROUTE))
    for frame, pad_id, number, _net, shape, choice in jobs:  # a cable's cores, each on its own way in
        if "cable" in choice:
            _core_up(frame, pad_id, number, shape, choice, wanted)
    partner = {}
    for first, second in twisted:
        partner[first], partner[second] = second, first
    for index, (frame, pad_id, number, _net, shape, choice) in enumerate(jobs):
        other = partner.get(index)
        stranded = choice.get("strands") is not None or (other is not None and jobs[other][5].get("strands") is not None)
        if "cable" in choice or stranded or (other is not None and ("end" in choice or "end" in jobs[other][5])):
            continue  # (a cable's core: above; stranded, a twisted pair with an end item: drawn as before)
        if other is not None and other < index:
            continue  # (made with its pair's first)
        wires_here = [index] if other is None else [index, other]
        owner = [frame["kls_id"], pad_id]
        reaches, parts = [], []
        for each in wires_here:
            each_shape, each_choice = jobs[each][4], jobs[each][5]
            lead = _lead(each_shape, each_choice)
            ahead = lead["heading"][:3, :3] @ np.array((0.0, -1.0, 0.0))
            pair = each_choice.get("pair")
            before = _bend_line(each_shape, each_choice)[3]
            if pair is None:
                anchor, offset, turns, factor, step = lead["points"][-1], np.zeros(3), 0.0, 1.0, wire_paths.STEP_M
            else:
                set_in = pair["onset"] + pair["settle"]
                middle = np.array((pair["axis"][0], pair["start"] - set_in, pair["axis"][1] + pair["lift"]))
                on, _ = _pair_at(pair, (set_in,))
                (anchor, at), _ = _moved(lead["heading"], np.vstack((middle, on[0])), np.zeros((2, 3)))
                offset, turns = at - anchor, pair["turns"]
                factor = math.hypot(1.0, 2.0 * math.pi * pair["radius"] * turns)
                step = 1.0 / (turns * TWIST_STEPS)
            each_choice["bend"] = {"owner": owner, "anchor": [round(float(value), 9) for value in anchor],
                                   "offset": [round(float(value), 9) for value in offset], "turns": round(turns, 6),
                                   "step": round(step, 9), "lead": round(before, 9), "factor": round(factor, 9),
                                   "plated": _plated(each_shape, each_choice)}
            reaches.append((each_choice["length"] - before) / factor)
            parts.append((anchor, ahead))
        anchor, ahead = parts[0]
        for each, reach in zip(wires_here, reaches):  # a pair's longer wire (by Length or its lead) runs on, untwisted
            bend = jobs[each][5]["bend"]
            bend["run_on"] = round(max(reach - min(reaches), 0.0) * bend["factor"], 9)
        wire_paths.ensure(frame, pad_id, frame.get("kls_reference", ""), number, anchor, ahead, min(reaches))
        wanted.add((frame["kls_id"], pad_id, wire_paths.PATH))


def _plated(shape, choice):
    """How far along a bent wire's conductor (m, from its tip) its finish covers it: its
    stripped end, up to where its jacket starts; past there, its copper shows (a cut end)."""
    points, _, strip, _ = _bend_line(shape, choice)
    return round(float(np.linalg.norm(np.diff(points[:strip + 1], axis=0), axis=1).sum()), 9)


def _core_up(frame, pad_id, number, shape, choice, wanted):
    """A cable's core's way in (Bend by hand: its "bend", its path): from its way up into its
    attach point (`_cable_up`'s "cable": "to", "toward"), a curve made as `_joined`'s, through
    where it bows over or under another core (`_bows`); a twisted pair's two round one path,
    their middle's (its first core's), coming together from their pads' spacing over a short
    way, then twisting into their attach points (wire_paths' Finish). Its path wanted, made
    while not shaped by hand."""
    cable = choice["cable"]
    lead = _lead(shape, choice)
    ahead = lead["heading"][:3, :3] @ np.array((0.0, -1.0, 0.0))
    start, to, toward = lead["points"][-1], np.array(cable["to"]), np.array(cable["toward"])
    twist = cable.get("twist")
    owner = [frame["kls_id"], pad_id]
    if twist is None:
        lift = np.array(cable.get("up", (0.0, 0.0, 1.0)))
        between = []
        for at, far in sorted(cable.get("over", ())):  # (the bows: a point there, raised or lowered)
            points, _ = _joined(start, ahead, to, toward, 64)
            between.append(points[int(round(at * 64))] + far * lift)
        controls = wire_paths.curved(start, ahead, to, toward, between, CORE_STRAIGHT_M)
        anchor, offset, turns, step, ease, radius = start, np.zeros(3), 0.0, wire_paths.STEP_M, 0.0, 0.0
        mine = True
    else:
        first = 0.5 * (start + np.array(twist["from"]))
        last = 0.5 * (to + np.array(twist["to"]))
        controls = wire_paths.curved(first, ahead, last, toward)
        anchor, offset, turns = first, start - first, twist["turns"]
        step = 1.0 / (turns * TWIST_STEPS)
        near, radius = float(np.linalg.norm(offset)), float(np.linalg.norm(to - last))
        ease = min(0.45 * float(np.linalg.norm(last - first)),
                   max(CONVERGE_TIMES * abs(near - radius), CONVERGE_OD * choice["outside"]))
        mine = cable["core"] < twist["core"]
        owner = owner if mine else list(twist["with"])
    choice["bend"] = {"owner": owner, "anchor": [round(float(value), 9) for value in anchor],
                      "offset": [round(float(value), 9) for value in offset], "turns": round(turns, 6),
                      "step": round(step, 9), "lead": round(lead["length"], 9), "factor": 1.0,
                      "plated": _plated(shape, choice), "ease": round(ease, 9),
                      "finish": [round(float(value), 9) for value in to], "finish_radius": round(radius, 9),
                      "sync": 0}  # (its Length is where its cable starts, not its way in)
    if "owner" in cable:  # on through the cable along its path, at its place in it
        twist_on = cable["place"][4]
        choice["bend"]["route"] = {"owner": cable["owner"], "up": cable["up"], "place": cable["place"],
                                   "short": CORE_SHORT_M, "step": round(min(wire_paths.STEP_M, 1.0 / (
                                       twist_on * TWIST_STEPS)) if twist_on > 1e-9 else wire_paths.STEP_M, 9)}
    if mine:
        wire_paths.ensure_shape(frame, pad_id, frame.get("kls_reference", ""), number, controls)
        wanted.add((frame["kls_id"], pad_id, wire_paths.PATH))


def _bent_wire(frame, pad_id, number, choice, key, line, kind):
    """A bent wire's conductor and jacket (`_wire`, "bend" in `choice`): their meshes the lead's
    tubes as a wire's (`line`: its centre line up to the path, `_bend_line`: points, tangents,
    the index where the jacket starts), each ring's middle marked for the path's sweep
    (`_hook_bend`, wire_paths.AXIS) that draws them on; so the solder finds the same pin in its
    hole whether the sweep has run yet or not. Everything else as a wire's (`kind`: its
    shape's, "through" or "flat")."""
    points, tangents, strip = line
    footprint_id, reference = frame["kls_id"], frame.get("kls_reference", "")
    colour, finish, diameter = choice["colour"], choice["finish"], choice["diameter"]
    tint = (*shading.srgb_to_linear(_jacket_srgb(colour)), 1.0)
    made = {CONDUCTOR: (_tube(points, tangents, diameter / 2), points,
                        _look_material(choice.get("conductor_look")) or _material_conductor(finish)),
            JACKET: (_tube(points[strip:], tangents[strip:], choice["outside"] / 2, diameter / 2 + JACKET_GAP_M),
                     points[strip:], _look_material(choice.get("jacket_look")) or _material_jacket(colour))}
    for piece, ((vertices, faces, smooth), line_points, material) in made.items():
        obj = components.find(components.WIRE, footprint_id, pad_id, piece)
        name = components.wire_name(reference, number, piece)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(vertices.tolist(), [], faces)
        mesh.polygons.foreach_set("use_smooth", smooth)
        mesh.materials.append(material)
        _uv_map(mesh, line_points)
        rings = len(line_points) * SIDES  # the outer wall's points: each ring's first marks its middle
        middles = np.zeros((len(vertices), 3))
        middles[:rings] = np.repeat(np.asarray(line_points, dtype=float), SIDES, axis=0)
        firsts = np.zeros(len(vertices), bool)
        firsts[:rings:SIDES] = True
        mesh.attributes.new(wire_paths.AXIS, "FLOAT_VECTOR", "POINT").data.foreach_set("vector", middles.ravel())
        mesh.attributes.new(wire_paths.AXIS_START, "BOOLEAN", "POINT").data.foreach_set("value", firsts.tolist())
        mesh.update()
        if obj is None:
            obj = bpy.data.objects.new(name, mesh)
            obj["kileido_owned"] = 1
            obj[FOOTPRINT], obj[PAD], obj[PIECE] = footprint_id, pad_id, piece
            link_owned(obj, "components")
        else:
            old = obj.data
            obj.data = mesh  # a new mesh: the solder sees the wire changed (solder._parts)
            if old is not None and old.users == 0:
                bpy.data.meshes.remove(old)
        obj[KEY] = key
        obj[wire_libraries.COLOUR_ATTRIBUTE] = tint
        obj[FLAT] = int(kind == "flat")  # its pad takes a hand-soldered joint (solder._build_hand)
        obj[PLUG] = int(kind == "plug")  # from a housing's contact: no joint (solder._parts)
        obj["kls_side"] = frame.get("kls_side", "top")
        obj["kls_role"] = solder.CONTACTS if piece == CONDUCTOR else JACKET_ROLE
        if piece == CONDUCTOR:
            _strands(obj, {**choice, "strands": None}, material, kind, strip)  # (solid: no strands modifier)
        components.attach(obj, frame, Matrix.Identity(4))
        components.rename(obj, name)
        focus.wire_focus(obj)
        set_visible(obj, True)
        obj[CUT_AWAY] = 0
        board.touched.add(obj.name)
    _place_end(frame, pad_id, reference, number, key, None, points, points)  # (an end item: `_end_up`)
    _place_model(frame, pad_id, reference, number, key, choice.get("cable") or {})
    _place_housing(frame, pad_id, reference, number, key, choice.get("housing"))
    return True


def _hook_bend(footprint_id, pad_id, choice):
    """A bent wire's conductor and jacket drawn on along its path (wire_paths.hook), every
    update (the path may be new: Reset bend)."""
    bend = choice["bend"]
    path = wire_paths.find(*bend["owner"])
    if path is None:
        return
    ending = choice.get("end")
    copper = _material_conductor("bare")  # (past the stripped end: a cut end shows copper)
    run_on = bend.get("run_on", 0.0)  # (a pair's longer wire: on past the path, straight)
    route = None
    if "route" in bend:  # a cable's core, on through the cable
        route_path = wire_paths.find(*bend["route"]["owner"], wire_paths.ROUTE)
        place = bend["route"]["place"]
        if route_path is not None:
            route = {"path": route_path, "up": bend["route"]["up"], "at": place[:2], "around": place[2],
                     "phase": place[3], "twist": place[4], "short": bend["route"]["short"],
                     "step": bend["route"]["step"]}
    for piece, radius, extra in ((CONDUCTOR, 0.5 * choice["diameter"],
                                  run_on + (ending["strip"] if ending else wire_paths.STUB_M)),
                                 (JACKET, 0.5 * choice["outside"], run_on + (ending["jacket"] if ending else 0.0))):
        obj = components.find(components.WIRE, footprint_id, pad_id, piece)
        if obj is None:
            continue
        material = obj.data.materials[0] if len(obj.data.materials) else None
        looked = piece == CONDUCTOR and choice.get("conductor_look") is not None
        plated = bend.get("plated", -1.0) if piece == CONDUCTOR and choice["finish"] == "tinned" and not looked else -1.0
        wire_paths.hook(obj, path, bend["anchor"], bend["offset"], bend["turns"], radius, extra, bend["step"],
                        material, copper if piece == CONDUCTOR and not looked else material, plated,
                        bend.get("ease", 0.0), bend.get("finish"), bend.get("finish_radius"), route)
        if piece == JACKET:
            if bend.get("sync", 1):
                obj[wire_paths.LEAD], obj[wire_paths.FACTOR] = bend["lead"], bend["factor"]
                obj[wire_paths.RUN_ON] = run_on
            else:
                obj.pop(wire_paths.LEAD, None)


def _hook_model(footprint_id, pad_id, cable):
    """A cable model's placed objects (`_place_model`), every update: their Geometry Nodes'
    "Path" the cable's path (Bend by hand; else empty: straight), "Length" its length."""
    route = wire_paths.find(footprint_id, pad_id, wire_paths.ROUTE) if cable.get("route") else None
    length = wire_paths.length_of(route) if route is not None else cable["length"]
    for obj in _placed_objects(footprint_id, pad_id, MODEL):
        for modifier in obj.modifiers:
            group = modifier.node_group if modifier.type == "NODES" else None
            if group is None:
                continue
            names = {item.name: item.identifier for item in group.interface.items_tree
                     if item.item_type == "SOCKET" and item.in_out == "INPUT"}
            changed = False
            for name, value in (("Path", route), ("Length", length)):
                if name in names and nodes.modifier_value(modifier, names[name]) != value:
                    nodes.set_modifier_value(modifier, names[name], value)
                    changed = True
            if changed:
                obj.update_tag()


def _end_up(frame, pad_id, number, choice):
    """A bent wire's end item (its library's objects, END), every update: copied once (again
    when the item changed), each placed by wire_paths.ALONG_GROUP where its path ends, its +Y
    the way on there (the wire's conductor `strip` on into it, its jacket stopping where the
    item says: `_hook_bend`). A wire drawn as before places its own (`_place_end`)."""
    ending, bend = choice.get("end"), choice.get("bend")
    if ending is None or bend is None or bend["owner"] != [frame["kls_id"], pad_id]:
        return
    path = wire_paths.find(frame["kls_id"], pad_id)
    collection = bpy.data.collections.get(ending["collection"])
    if path is None or collection is None:
        return
    footprint_id, reference = frame["kls_id"], frame.get("kls_reference", "")
    placed = _end_objects(footprint_id, pad_id)
    if not placed or any(obj.get(END_SOURCE) != collection.name for obj in placed):
        for obj in placed:
            bpy.data.objects.remove(obj)
        placed = []
        for index, source in enumerate(source for source in collection.all_objects if source.type in SHAPED_TYPES):
            obj = source.copy()  # (its data shared: the library's mesh, its materials)
            obj["kileido_owned"] = 1
            obj[FOOTPRINT], obj[PAD], obj[PIECE] = footprint_id, pad_id, END
            obj[END_SOURCE], obj["kls_wire_end_index"] = collection.name, index
            link_owned(obj, "components")
            components.attach(obj, frame, Matrix.Identity(4))
            focus.wire_focus(obj)
            placed.append(obj)
    for index, obj in enumerate(placed):
        wire_paths.hook_along(obj, path, bend["anchor"], (0.0, 0.0, 1.0), 1e3)  # (past its end: at its end)
        obj[KEY] = choice.get("end_key", obj.get(KEY, ""))
        components.rename(obj, components.wire_name(reference, number, f"{END} {index + 1}"))
        set_visible(obj, True)
        obj[CUT_AWAY] = 0
        board.touched.add(obj.name)


ALONG = "along"  # an along item's placed objects (wire_libraries along items): pieces of its path's owner


def _along_up(frame, pad_id, number, choice, wanted):
    """The along item on the path this wire owns (Bend by hand: its own, a twisted pair's
    first wire's, a cable's first core's), every update: its library's objects copied once
    (again when the item changed), each placed by wire_paths.ALONG_GROUP Along at along the
    path, its start pinned where the wire's or cable's is, its +Z up there (the footprint's
    +Z; a cable's, its model's)."""
    footprint_id = frame["kls_id"]
    item = setting(footprint_id, pad_id)
    cable = choice.get("cable", {})
    bend = choice.get("bend")
    path, anchor, up = None, None, (0.0, 0.0, 1.0)
    if cable.get("route"):
        path = wire_paths.find(footprint_id, pad_id, wire_paths.ROUTE)
        model = np.array(cable["model"]).reshape(4, 4)
        anchor, up = model[:3, 3], model[:3, 2]
    elif bend is not None and bend["owner"] == [footprint_id, pad_id]:
        path, anchor = wire_paths.find(footprint_id, pad_id), bend["anchor"]
    found = wire_libraries.along_item(item.along_key) if item is not None and item.along_key and path else None
    placed = _placed_objects(footprint_id, pad_id, ALONG)
    if found is None:
        for obj in placed:
            bpy.data.objects.remove(obj)
        return
    entry, collection = found
    if any(obj.get(KEY) != item.along_key for obj in placed) or not placed:
        for obj in placed:
            bpy.data.objects.remove(obj)
        sources = [source for source in collection.all_objects if source.type in SHAPED_TYPES]
        placed = []
        for index, source in enumerate(sources):
            obj = source.copy()  # (its data shared: the library's mesh, its materials)
            obj["kileido_owned"] = 1
            obj[FOOTPRINT], obj[PAD], obj[PIECE], obj[KEY] = footprint_id, pad_id, ALONG, item.along_key
            obj[END_SOURCE], obj["kls_wire_end_index"] = collection.name, index
            link_owned(obj, "components")
            components.attach(obj, frame, Matrix.Identity(4))  # (as modelled round the origin: the modifier places it)
            focus.wire_focus(obj)
            placed.append(obj)
    reference = frame.get("kls_reference", "")
    for index, obj in enumerate(placed):
        wire_paths.hook_along(obj, path, anchor, up, item.along_mm * 1e-3)
        components.rename(obj, components.wire_name(reference, number, f"{ALONG} {index + 1}"))
        set_visible(obj, True)
        obj[CUT_AWAY] = 0
        board.touched.add(obj.name)
    wanted.add((footprint_id, pad_id, ALONG))


def bent(item):
    """The path a wire is bent along (Bend by hand), or None."""
    jacket = components.find(components.WIRE, item.footprint_id, item.pad_id, JACKET)
    return wire_paths.path_for(jacket) if jacket is not None else None


class KILEIDO_OT_wire_reset_bend(bpy.types.Operator):
    bl_idname = "kileido.wire_reset_bend"
    bl_label = "Reset bend"
    bl_description = "Make this wire's path straight again, from its Length and Direction (a pair's, both wires')"
    bl_options = {"REGISTER", "UNDO"}

    footprint_id: StringProperty()
    pad_id: StringProperty()

    def execute(self, context):
        item = setting(self.footprint_id, self.pad_id)
        path = bent(item) if item is not None else None
        if path is not None:
            wire_paths.reset(path[FOOTPRINT], path[PAD])
            _length_changed(item, context)
        return {"FINISHED"}


CLASSES = (*CLASSES, KILEIDO_OT_wire_reset_bend)


def _end_objects(footprint_id, pad_id):
    """A wire's end item's placed objects, in the order they were placed."""
    return _placed_objects(footprint_id, pad_id, END)


def _placed_objects(footprint_id, pad_id, piece):
    """A wire's placed objects of a library's (an end item's: END, a cable model's: MODEL), in order."""
    found = [obj for obj in board.collection.all_objects
             if obj.get(FOOTPRINT) == footprint_id and obj.get(PAD) == pad_id and obj.get(PIECE) == piece]
    return sorted(found, key=lambda obj: obj.get("kls_wire_end_index", 0))


def _place_model(frame, pad_id, reference, number, key, cable):
    """A cable's model (`cable`: the first core's choice's "cable"; without "model", none)
    placed again on that core's wire: copies of its collection's objects (their meshes and
    materials shared), on the footprint's frame where `_cable_up` put it. A CORE object takes
    its core's wire's colour (wire_libraries.COLOUR_ATTRIBUTE); a Geometry Nodes modifier's
    "Length" input, the cable's length. Part of the wire: never cut, see-through with
    Transparent jackets where a case or cover (focus.wire_focus)."""
    footprint_id = frame["kls_id"]
    for obj in _placed_objects(footprint_id, pad_id, MODEL):
        bpy.data.objects.remove(obj)  # (its mesh the library's: kept)
    collection = bpy.data.collections.get(cable.get("collection", "")) if "model" in cable else None
    if collection is None:
        return
    place = Matrix([cable["model"][row * 4:row * 4 + 4] for row in range(4)])
    placed = [source for source in collection.all_objects if source.type in SHAPED_TYPES]  # (a list: adding objects
    for index, source in enumerate(placed):  # to the file while walking the collection would lose its place)
        obj = source.copy()  # (its data shared; its modifiers its own: their Length set here)
        obj["kileido_owned"] = 1
        obj[FOOTPRINT], obj[PAD], obj[PIECE], obj[KEY] = footprint_id, pad_id, MODEL, key
        obj[END_SOURCE], obj["kls_wire_end_index"] = collection.name, index
        core = obj.get(wire_libraries.CORE)
        if core is not None and 1 <= int(core) <= len(cable["tints"]):
            obj[wire_libraries.COLOUR_ATTRIBUTE] = cable["tints"][int(core) - 1]
        for modifier in obj.modifiers:
            group = modifier.node_group if modifier.type == "NODES" else None
            if group is not None and any(item.item_type == "SOCKET" and item.in_out == "INPUT" and item.name == "Length"
                                         for item in group.interface.items_tree):
                nodes.modifier_input(modifier, group, "Length", cable["length"])
        link_owned(obj, "components")
        components.attach(obj, frame, place @ _world(source))  # (a library's object: never evaluated)
        components.rename(obj, components.wire_name(reference, number, f"{MODEL} {index + 1}"))
        focus.wire_focus(obj)
        set_visible(obj, True)
        obj[CUT_AWAY] = 0
        board.touched.add(obj.name)


def _place_housing(frame, pad_id, reference, number, key, housing):
    """A plugged housing (`housing`: its first pad's choice's "housing"; None: none) placed
    again on that pad's wire: copies of its collection's objects (their meshes and materials
    shared), on the footprint's frame as the library models it. Part of the wire: never cut,
    see-through with Transparent jackets where a case or cover (focus.wire_focus)."""
    footprint_id = frame["kls_id"]
    for obj in _placed_objects(footprint_id, pad_id, HOUSING):
        bpy.data.objects.remove(obj)  # (its mesh the library's: kept)
    collection = bpy.data.collections.get(housing["collection"]) if housing else None
    if collection is None:
        return
    placed = [source for source in collection.all_objects if source.type in SHAPED_TYPES]
    for index, source in enumerate(placed):
        obj = source.copy()  # (its data shared)
        obj["kileido_owned"] = 1
        obj[FOOTPRINT], obj[PAD], obj[PIECE], obj[KEY] = footprint_id, pad_id, HOUSING, key
        obj[END_SOURCE], obj["kls_wire_end_index"] = collection.name, index
        link_owned(obj, "components")
        components.attach(obj, frame, _world(source))  # (a library's object: never evaluated)
        components.rename(obj, components.wire_name(reference, number, f"{HOUSING} {index + 1}"))
        focus.wire_focus(obj)
        set_visible(obj, True)
        obj[CUT_AWAY] = 0
        board.touched.add(obj.name)


def _place_end(frame, pad_id, reference, number, key, ending, points, tangents):
    """The wire's end item (`ending`: `_choices`' "end"), its objects placed again: copies of
    its collection's (their meshes and materials shared), on the footprint's frame, the
    collection's origin at the wire's end (`points`, `tangents`: its centre line, Length
    long), its Y along the wire's way on, its X the wire's ring's (`_rings`: as the tube is
    turned there). Part of the wire: its pieces (END), never cut, see-through with
    Transparent jackets where a case or cover (focus.wire_focus). Without one, none."""
    footprint_id = frame["kls_id"]
    for obj in _end_objects(footprint_id, pad_id):
        bpy.data.objects.remove(obj)  # (its mesh the library's: kept)
    collection = bpy.data.collections.get(ending["collection"]) if ending else None
    if collection is None:
        return
    units, spokes = _rings(points, tangents)
    ahead, across = np.asarray(units[-1], dtype=float), np.asarray(spokes[-1], dtype=float)
    place = np.identity(4)
    place[:3, 0], place[:3, 1], place[:3, 2] = across, ahead, np.cross(across, ahead)
    place[:3, 3] = points[-1]
    placed = [source for source in collection.all_objects if source.type in SHAPED_TYPES]
    for index, source in enumerate(placed):
        obj = source.copy()  # (its data shared: the library's mesh, its materials)
        obj["kileido_owned"] = 1
        obj[FOOTPRINT], obj[PAD], obj[PIECE], obj[KEY] = footprint_id, pad_id, END, key
        obj[END_SOURCE], obj["kls_wire_end_index"] = collection.name, index
        link_owned(obj, "components")
        components.attach(obj, frame, Matrix(place.tolist()) @ _world(source))
        components.rename(obj, components.wire_name(reference, number, f"{END} {index + 1}"))
        focus.wire_focus(obj)
        set_visible(obj, True)
        obj[CUT_AWAY] = 0
        board.touched.add(obj.name)


SHAPED_TYPES = ("MESH", "CURVE", "SURFACE", "META", "FONT")  # what of an end item's collection is placed


def _trimmed(points, tangents, by):
    """A path (`points`, `tangents`) ending `by` further on (m): run on straight along its
    last way, or, below 0, cut back along it (two points at least kept)."""
    points, tangents = np.asarray(points, dtype=float), np.asarray(tangents, dtype=float)
    if by > 1e-9:
        ahead = tangents[-1] / np.linalg.norm(tangents[-1])
        return np.vstack((points, points[-1] + ahead * by)), np.vstack((tangents, ahead))
    if by > -1e-9:
        return points, tangents
    steps = np.linalg.norm(np.diff(points, axis=0), axis=1)
    from_end = np.concatenate((np.cumsum(steps[::-1])[::-1], [0.0]))  # each point's way to the end
    keep = max(int(np.searchsorted(-from_end, by)), 1)  # the points more than -by from the end
    keep = min(keep, len(points) - 1)
    over = -by - from_end[keep]  # how far past the last kept point, towards the next, the cut falls
    share = 1.0 - over / max(steps[keep - 1], 1e-30) if keep < len(points) else 1.0
    share = min(max(share, 0.0), 1.0)
    cut_at = points[keep - 1] + (points[keep] - points[keep - 1]) * share
    return np.vstack((points[:keep], cut_at)), np.vstack((tangents[:keep], tangents[keep]))


def _uv_map(mesh, line):
    """A tube's (`_tube`'s) UV map wire_libraries.UV_MAP: U round it (0 to 1, from each ring's
    first point), V along it in metres from its first ring (`line`: its rings' centres)."""
    line = np.asarray(line, dtype=float)
    along = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))))
    loops = np.empty(len(mesh.loops), np.int64)
    mesh.loops.foreach_get("vertex_index", loops)
    rings = len(along) * SIDES  # the outer wall's points, then a hollow tube's inner wall's
    u = (loops % SIDES) / SIDES
    v = along[(loops % rings) // SIDES]
    starts = np.empty(len(mesh.polygons), np.int64)
    totals = np.empty(len(mesh.polygons), np.int64)
    mesh.polygons.foreach_get("loop_start", starts)
    mesh.polygons.foreach_get("loop_total", totals)
    quads = starts[totals == 4][:, None] + np.arange(4)
    round_ = u[quads]
    seam = (round_.max(axis=1) > 0.5)[:, None] & (round_ == 0.0)  # a quad across the seam: its first points at 1
    round_[seam] = 1.0
    u[quads] = round_
    layer = mesh.uv_layers.new(name=wire_libraries.UV_MAP)
    layer.data.foreach_set("uv", np.column_stack((u, v)).astype(np.float32).ravel())


def _ramp(near, diameter, outside):
    """Past a flat wire's pad (its near end at `near` along the frame's Y): from on the pad
    up to lying on the board in its jacket, a smooth step over RAMP_M towards the frame's
    -Y. (along Y, height) points, the first at the pad's end."""
    on_pad, resting = FLAT_FILM_M + 0.5 * diameter, 0.5 * outside
    steps = np.arange(RAMP_STEPS + 1) / RAMP_STEPS
    return np.column_stack((near - RAMP_M * steps,
                            on_pad + (resting - on_pad) * 0.5 * (1.0 - np.cos(math.pi * steps))))


def _ramp_length(diameter, outside):
    """How long a flat wire's ramp (`_ramp`) is (m): its route, before its straight."""
    return float(np.linalg.norm(np.diff(_ramp(0.0, diameter, outside), axis=0), axis=1).sum())


def _turn(angle, pivot):
    """A turn by `angle` (radians, counter-clockwise from the frame's +Z) about the frame's Z
    through `pivot` (x, y): a 4x4 matrix (numpy)."""
    cos, sin = math.cos(angle), math.sin(angle)
    matrix = np.identity(4)
    matrix[:2, :2] = ((cos, -sin), (sin, cos))
    matrix[:2, 3] = np.asarray(pivot[:2], dtype=float) - matrix[:2, :2] @ np.asarray(pivot[:2], dtype=float)
    return matrix


def _moved(matrix, points, tangents):
    """`points` (n, 3) and `tangents` (n, 3) moved by a 4x4 `matrix`."""
    return points @ matrix[:3, :3].T + matrix[:3, 3], tangents @ matrix[:3, :3].T


def _lead(shape, choice):
    """A wire's way up to its straight, in its footprint's frame (metres; z from the part
    side's face, away from the board), as Direction turns it (`choice`'s "direction").

    A through wire: its route (`_route`) from the pad, heading for KiCad's +Y (the frame's
    -Y); turned, a plain one turns about its hole's axis. A plugged housing's: its way up out
    of the housing (`_plug_route`), turned about its contact's axis. A flat wire: its stripped end lying
    along the pad on a film of solder, from FLAT_TIP of the pad's length short of its far end
    (along the frame's Y) to its near end, then up the ramp (`_ramp`) to lie on the board.
    A strain relief's way is fixed by its holes, a flat wire's by its pad: turned, each runs
    on in a level bend of BEND_TIMES_OD its outside.

    {"points", "tangents" (unit), "strip": the index where the jacket starts, "length": how
    long it is as Length counts it (a through wire from the board's face, a flat wire from
    its pad's near end, a housing's from where it leaves the housing), "heading": the 4x4 matrix (numpy) taking the frame its straight runs
    along -Y in (where it runs at Direction 0) into the footprint's}."""
    angle, diameter, outside = choice.get("direction", 0.0), choice["diameter"], choice["outside"]
    if shape[0] == "flat":
        _, px, far, near = shape
        ramp = _ramp(near, diameter, outside)
        steps = np.arange(RAMP_STEPS + 1) / RAMP_STEPS
        rise = (ramp[-1, 1] - ramp[0, 1]) * 0.5 * math.pi / RAMP_M * np.sin(math.pi * steps)  # up a metre along
        flat = np.vstack(((far - FLAT_TIP * (far - near), ramp[0, 1]), ramp))
        along = np.vstack(((-1.0, 0.0), np.column_stack((-np.ones(len(ramp)), rise))))
        strip, length, pivot = len(ramp), _ramp_length(diameter, outside), None
    elif shape[0] == "plug":
        _, px, py, top, into, sunk = shape
        route, ahead = _plug_route(top, into, outside, sunk)
        flat, along = np.column_stack((py - route[:, 0], route[:, 1])), np.column_stack((-ahead[:, 0], ahead[:, 1]))
        strip, length, pivot = 1, _plug_length(outside), (px, py)
    else:
        _, px, py, thickness, reliefs = shape
        route, ahead = _route(thickness, outside, reliefs)
        flat, along = np.column_stack((py - route[:, 0], route[:, 1])), np.column_stack((-ahead[:, 0], ahead[:, 1]))
        strip, length = 1, _route_length(thickness, outside, reliefs)
        pivot = None if reliefs else (px, py)
    points = np.column_stack((np.full(len(flat), px), flat))
    tangents = np.column_stack((np.zeros(len(along)), along))
    tangents /= np.linalg.norm(tangents, axis=1)[:, None]
    if pivot is not None or abs(angle) < 1e-9:  # about the hole's axis (none: no turn)
        heading = _turn(angle, pivot or (px, 0.0))
        points, tangents = _moved(heading, points, tangents)
        return {"points": points, "tangents": tangents, "strip": strip, "length": length, "heading": heading}
    radius = BEND_TIMES_OD * outside  # on the level: round a centre beside the way it heads (-Y)
    count = max(1, math.ceil(BEND_STEPS * abs(angle) / (0.5 * math.pi)))
    centre = points[-1, :2] + (math.copysign(radius, angle), 0.0)
    bend = [_moved(_turn(angle * step / count, centre), points[-1:], np.array(((0.0, -1.0, 0.0),)))
            for step in range(1, count + 1)]
    points = np.vstack((points, *(moved for moved, _ in bend)))
    tangents = np.vstack((tangents, *(onward for _, onward in bend)))
    return {"points": points, "tangents": tangents, "strip": strip, "length": length + radius * abs(angle),
            "heading": _turn(angle, points[-1])}


def _centre_line(shape, choice):
    """A wire's centre line in its footprint's frame: its way up to its straight (`_lead`),
    then straight on (where Direction heads it) or a twisted pair's way (`choice`'s "pair":
    `_pair_tail`), `choice`'s "length" in all as Length counts it (a wire shorter than its
    way keeps it and ends in a MIN_RUN_M straight). (points, unit tangents (a pair's: not
    unit), the index where the jacket starts)."""
    lead = _lead(shape, choice)
    cable = choice.get("cable")
    if cable is not None:  # a cable's core: on from its way up into its core's attach point in the model
        ahead = lead["heading"][:3, :3] @ np.array((0.0, -1.0, 0.0))
        if "twist" in cable:  # twisting with its pair's other core on the way in
            tail, onward = _twisted_in(lead["points"][-1], ahead, np.array(cable["to"]), np.array(cable["toward"]),
                                       cable["twist"], choice["outside"])
        else:
            tail, onward = _joined(lead["points"][-1], ahead, np.array(cable["to"]), np.array(cable["toward"]))
        if cable.get("over"):  # passing another core: over or under it (`_bows`)
            tail, onward = _bowed(tail, onward, cable["over"], np.array(cable["up"]))
        return np.vstack((lead["points"], tail[1:])), np.vstack((lead["tangents"], onward[1:])), lead["strip"]
    heading, remaining = lead["heading"], choice["length"] - lead["length"]
    end = np.linalg.solve(heading, np.append(lead["points"][-1], 1.0))[:3]  # in the straight's own frame
    if choice.get("pair") is None:
        tail, onward = (end - (0.0, max(remaining, MIN_RUN_M), 0.0))[None], np.array(((0.0, -1.0, 0.0),))
    else:
        tail, onward = _pair_tail(choice["pair"], end, remaining)
    tail, onward = _moved(heading, tail, onward)
    return np.vstack((lead["points"], tail)), np.vstack((lead["tangents"], onward)), lead["strip"]


def _joined(start, ahead, end, onward, count=CABLE_STEPS):
    """A smooth way from `start` heading `ahead` to `end` heading `onward` (unit vectors): a
    cubic Hermite curve, its handles as long as the gap. (points (count + 1, 3), tangents)."""
    span = float(np.linalg.norm(end - start))
    s = np.linspace(0.0, 1.0, count + 1)[:, None]
    weights = (2 * s ** 3 - 3 * s ** 2 + 1, s ** 3 - 2 * s ** 2 + s, -2 * s ** 3 + 3 * s ** 2, s ** 3 - s ** 2)
    rates = (6 * s ** 2 - 6 * s, 3 * s ** 2 - 4 * s + 1, -6 * s ** 2 + 6 * s, 3 * s ** 2 - 2 * s)
    ends = (start, ahead * span, end, onward * span)
    points = sum(weight * value for weight, value in zip(weights, ends))
    tangents = sum(rate * value for rate, value in zip(rates, ends))
    return points, tangents


def _route(thickness, outside, reliefs):
    """A wire's way up to its straight, in its plane: (along KiCad's +Y from the pad, height
    from the part side's face) points and unit tangents. From the conductor's tip past the
    solder side straight up through the hole; over the board in a half circle down into each
    strain-relief hole (`reliefs`: their distances from the pad) and through it, the next
    one under the board, and so on; then a bend of BEND_TIMES_OD x `outside` on the side it
    is on, to run along the board away from the pad."""
    lift = STRIP_GAP_M + RISE_M
    starts = {1: lift, -1: -thickness - RISE_M}  # where a bend starts: above the top face, below the bottom
    points = [(0.0, -thickness - PROTRUDE_M), (0.0, STRIP_GAP_M), (0.0, lift)]
    tangents = [(0.0, 1.0)] * 3
    side, at = 1, 0.0
    for hole in reliefs:
        half = 0.5 * (hole - at)
        for step in range(1, ARCH_STEPS + 1):
            angle = math.pi * step / ARCH_STEPS
            points.append((at + half - half * math.cos(angle), starts[side] + side * half * math.sin(angle)))
            tangents.append((math.sin(angle), side * math.cos(angle)))
        side = -side
        points.append((hole, starts[side]))  # through the hole to the other side
        tangents.append((0.0, float(side)))
        at = hole
    radius = BEND_TIMES_OD * outside
    for step in range(1, BEND_STEPS + 1):
        angle = 0.5 * math.pi * step / BEND_STEPS
        points.append((at + radius - radius * math.cos(angle), starts[side] + side * radius * math.sin(angle)))
        tangents.append((math.sin(angle), side * math.cos(angle)))
    return np.array(points), np.array(tangents)


def _plug_route(top, into, outside, sunk=0.0):
    """A plugged housing's wire's way up to its straight, in its plane (as `_route`'s): from
    its conductor's tip `into` below where its jacket starts, `sunk` down in the housing, up
    out of the housing's back (`top`: its attach point's height), RISE_M on straight up, then
    a bend of BEND_TIMES_OD x `outside` to run level away from it."""
    points = [(0.0, top - sunk - max(into, 1e-4)), (0.0, top - sunk), *(((0.0, top),) if sunk > 1e-9 else ()),
              (0.0, top + RISE_M)]
    tangents = [(0.0, 1.0)] * len(points)
    radius = BEND_TIMES_OD * outside
    for step in range(1, BEND_STEPS + 1):
        angle = 0.5 * math.pi * step / BEND_STEPS
        points.append((radius - radius * math.cos(angle), top + RISE_M + radius * math.sin(angle)))
        tangents.append((math.sin(angle), math.cos(angle)))
    return np.array(points), np.array(tangents)


def _plug_length(outside):
    """How long a plugged housing's wire's way up (`_plug_route`) is, from where it leaves the
    housing (m)."""
    return RISE_M + 0.5 * math.pi * BEND_TIMES_OD * outside


def _route_length(thickness, outside, reliefs):
    """How long a wire's route (`_route`) is from the part side's face (metres)."""
    points, _ = _route(thickness, outside, reliefs)
    return float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum()) - thickness - PROTRUDE_M


def _route_end(shape, choice):
    """Where a wire's way up to its straight (`_lead`) ends, in its straight's own frame
    (level and heading along -Y), its heading into its footprint's frame, and how long it is
    to there as its Length counts (m): ((x, y, z), heading, length)."""
    lead = _lead(shape, choice)
    end = np.linalg.solve(lead["heading"], np.append(lead["points"][-1], 1.0))[:3]
    return end, lead["heading"], lead["length"]


def _lineup(one, two):
    """How two wires' straights lie (`one`, `two`: refresh's jobs), when they could twist:
    their straights' frames (`_route_end`: as Direction turns them) turned alike (they run the
    same way), both on the same side of the board, side by side more than their jackets'
    centre distance apart and at most PAIR_REACH_M. {"ends": each route's end in `one`'s
    straight's frame, "routes": each route's length, "shift": `two`'s straight's frame's
    origin in `one`'s, "apart": how far apart they run}; None when they cannot."""
    (end, heading, route), (end_two, heading_two, route_two) = _route_end(one[4], one[5]), _route_end(two[4], two[5])
    relative = np.linalg.solve(np.array(one[0].matrix_basis) @ heading, np.array(two[0].matrix_basis) @ heading_two)
    if np.abs(relative[:3, :3] - np.identity(3)).max() > 1e-6:
        return None
    shift = relative[:3, 3]
    end_two = end_two + shift
    apart = math.hypot(end_two[0] - end[0], end_two[2] - end[2])
    centre, middle = 0.5 * (one[5]["outside"] + two[5]["outside"]), -0.5 * board.thickness_m
    if (end[2] > middle) != (end_two[2] > middle) or not centre < apart <= PAIR_REACH_M:
        return None
    return {"ends": (end, end_two), "routes": (route, route_two), "shift": shift, "apart": apart}


def _pair_shape(lineup, choices, turns):
    """Two lined-up wires' twisted pair (`lineup`; `choices`: theirs; `turns` per metre, at
    most a turn TIGHTEST jacket centre distances long): from the later route's end both run
    on UNTWISTED_M, come together in an S to a common axis midway between them (raised clear
    of the board where they lie on it), then twist round it as a double helix whose jackets
    touch (centre lines their jackets' centre distance apart), on along the frame's -Y.

    Length: each wire keeps its own Length, along its centre line from the board's face (a
    flat wire's from its pad's end) as a single wire's. The twisted run is as long as the
    shorter wire lets it be: that one's cut end is in the twist; there the longer one's twist
    eases out (UNWIND_M) and it runs on straight for the rest of its own Length. If the
    shorter one ends before the twist has set in, the pair is not twisted (None): both run
    on as single wires.

    Each wire's "pair", in its straight's own frame (`_route_end`): {"axis": the axis's (x,
    z) where the S starts, "lift": how far the axis rises in z over the S, "start": the y
    where the S starts, "spread": each wire's distance from the axis there, "phase": this
    wire's angle round the axis there (from +X towards +Z), "radius": its distance from the
    axis in the twist,
    "converge": the S's length along the axis, "turns": per metre (right-handed about -Y),
    "onset", "settle": where along the axis the twist starts to set in, and over how long,
    "end": how far along the axis from the S's start the shorter wire ends, "on": this wire
    runs on past there}."""
    (end, end_two), routes, shift = lineup["ends"], lineup["routes"], lineup["shift"]
    outsides = [choice["outside"] for choice in choices]
    centre = 0.5 * sum(outsides)
    # Two helices `radius` round one axis, opposite: their centre lines' closest points are the
    # opposite ones, 2 x radius apart, while a radian of turn is at least `radius` along the axis
    # (2 r^2 (1 + cos d) + (p d)^2 >= 4 r^2 for p >= r): a turn of TIGHTEST times 2 x radius
    radius = 0.5 * centre * (1.0 + PAIR_GAP)
    turns = min(turns, 1.0 / (TIGHTEST * 2.0 * radius))
    middle = 0.5 * (end + end_two)
    thickness, clear = board.thickness_m, radius + 0.5 * max(outsides)  # the axis this far off the board at least
    lift = max(0.0, clear - middle[2]) if middle[2] > -0.5 * thickness else min(0.0, -thickness - clear - middle[2])
    start = min(end[1], end_two[1]) - UNTWISTED_M
    spread = 0.5 * lineup["apart"]
    converge = max(CONVERGE_TIMES * math.hypot(spread - radius, lift), CONVERGE_OD * centre)
    phase = math.atan2(end[2] - middle[2], end[0] - middle[0])
    # The twist sets in over the S, unless a wire swung round at its start could reach the
    # board (a pair lying on it): then once the S has brought them together, over a short way
    swing = spread + 0.5 * max(outsides)
    free = middle[2] - swing >= 0.0 if middle[2] > -0.5 * thickness else middle[2] + swing <= -thickness
    onset, settle = (0.0, converge) if free else (converge, CONVERGE_OD * centre)
    shapes, reach = [], []
    for index, (choice, at, route) in enumerate(zip(choices, (end, end_two), routes)):
        offset = shift if index else np.zeros(3)  # this wire's frame's origin in the first's
        shape = {"axis": [round(float(middle[0] - offset[0]), 9), round(float(middle[2] - offset[2]), 9)],
                 "lift": round(lift, 9), "start": round(float(start - offset[1]), 9), "spread": round(spread, 9),
                 "phase": round(math.remainder(phase + math.pi * index, 2.0 * math.pi), 9),
                 "radius": round(radius, 9), "converge": round(converge, 9), "turns": round(turns, 6),
                 "onset": round(onset, 9), "settle": round(settle, 9)}
        remaining = choice["length"] - route - float(at[1] - start)  # its length past the S's start
        reach.append(float(_pair_cut(shape, remaining)[-1]) if remaining > 0.0 else -1.0)
        shapes.append(shape)
    if min(reach) < shapes[0]["onset"] + shapes[0]["settle"]:  # short of the full twist
        return None
    for shape, own in zip(shapes, reach):
        shape["end"], shape["on"] = round(min(reach), 9), own > min(reach) + 1e-7
    return shapes


def _smooth(t):
    """A smooth step from 0 to 1 over t in [0, 1], level at both ends (its first and second
    derivatives 0 there): (its value, its derivative, its integral from 0), each clipped."""
    t = np.clip(t, 0.0, 1.0)
    return t ** 3 * (10.0 - 15.0 * t + 6.0 * t * t), 30.0 * t * t * (1.0 - t) ** 2, t ** 4 * (2.5 - 3.0 * t + t * t)


def _pair_at(pair, w):
    """One wire of a twisted pair (`pair`: `_pair_shape`'s) at `w` (m along the axis from the
    S's start), in its frame: (points (n, 3), tangents (n, 3), not unit). Over the S it comes
    in from "spread" to "radius" round the axis while the axis rises "lift", and from "onset"
    over "settle" the twist sets in, each a smooth step (`_smooth`): the S leaves the straight
    and meets the helix with no kink. Then it turns "turns" a metre; in the wire that runs
    "on", past "end" the twist eases out over UNWIND_M and it runs straight on."""
    w = np.asarray(w, dtype=float)
    converge, radius, spread = pair["converge"], pair["radius"], pair["spread"]
    onset, settle = pair["onset"], pair["settle"]
    step, slope, _ = _smooth(w / converge)
    spin, _, spun = _smooth((w - onset) / settle)  # the twist's rate, of its full one, and its integral
    spun = settle * spun + np.maximum(w - onset - settle, 0.0)  # (along the axis)
    if pair.get("on"):
        end = pair["end"]
        ease, _, eased = _smooth((w - end) / UNWIND_M)
        past = w > end
        spin = np.where(past, 1.0 - ease, spin)
        spun = np.where(past, 0.5 * settle + end - onset - settle + np.minimum(w - end, UNWIND_M) - UNWIND_M * eased,
                        spun)
    rate = 2.0 * math.pi * pair["turns"]
    angle = pair["phase"] + rate * spun
    distance, outward = radius + (spread - radius) * (1.0 - step), -(spread - radius) * slope / converge
    cos, sin = np.cos(angle), np.sin(angle)
    points = np.column_stack((pair["axis"][0] + distance * cos, pair["start"] - w,
                              pair["axis"][1] + pair["lift"] * step + distance * sin))
    tangents = np.column_stack((outward * cos - distance * rate * spin * sin, -np.ones_like(w),
                                pair["lift"] * slope / converge + outward * sin + distance * rate * spin * cos))
    return points, tangents


def _pair_samples(pair, reach):
    """Where one wire's rings go along a twisted pair (m along the axis from the S's start),
    at least as far as `reach` along the wire: CONVERGE_STEPS over the S, TWIST_STEPS a turn
    in the twist, UNWIND_STEPS while the longer one's twist eases out, then one far along its
    straight (along the wire is never shorter than along the axis)."""
    converge, step = pair["converge"], 1.0 / (pair["turns"] * TWIST_STEPS)
    parts = [np.linspace(0.0, converge, CONVERGE_STEPS + 1)]
    if pair.get("on"):
        end = pair["end"]
        count = math.ceil((end - converge) / step - 1e-9)
        if count > 0:
            parts.append(np.linspace(converge, end, count + 1)[1:])
        parts.append(end + np.linspace(0.0, UNWIND_M, UNWIND_STEPS + 1)[1:])
        if reach > end + UNWIND_M:
            parts.append(np.array((reach,)))
    else:
        parts.append(converge + step * np.arange(1, math.ceil((max(reach, converge) - converge) / step) + 2))
    return np.concatenate(parts)


def _pair_cut(pair, remaining):
    """One wire's samples along a twisted pair (`_pair_samples`), cut where its length runs
    out: `remaining` along its centre line from the S's start."""
    w = _pair_samples(pair, remaining)
    points, _ = _pair_at(pair, w)
    run = np.concatenate(((0.0,), np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))))
    last = min(int(np.searchsorted(run, remaining)), len(w) - 1)  # the first sample at or past it
    if last == 0:
        return w[:1]
    low, high, short = w[last - 1], w[last], remaining - run[last - 1]
    for _ in range(48):
        middle = 0.5 * (low + high)
        if np.linalg.norm(_pair_at(pair, (middle,))[0][0] - points[last - 1]) < short:
            low = middle
        else:
            high = middle
    keep = last - 1 if short < 1e-7 and last > 1 else last  # no ring a hair from the end's
    return np.append(w[:keep], 0.5 * (low + high))


def _pair_tail(pair, end, remaining):
    """One wire of a twisted pair past its route's end (`end`, in its straight's frame; `remaining` of
    its length left there): straight on along -Y to the S's start, then the pair's way
    (`_pair_at`) until its length runs out. (points, tangents) from the S's start."""
    return _pair_at(pair, _pair_cut(pair, remaining - (end[1] - pair["start"])))


def _rings(points, tangents):
    """Each ring's unit tangent and first spoke along a path: rotation-minimising frames
    (double reflection, Wang et al. 2008), each spoke the last one turned only as much as the
    path turns, so a path out of its plane (a twisted pair) makes no twisting seam and no
    flipped ring. The first spoke is square to the frame's X (its Y for a path starting along
    X), and a path in the frame's YZ plane keeps that spoke to its end, exactly."""
    units = [tangent / np.linalg.norm(tangent) for tangent in np.asarray(tangents, dtype=float)]
    across = np.array((1.0, 0.0, 0.0)) if abs(units[0][0]) < 0.9 else np.array((0.0, 1.0, 0.0))
    spoke = across - units[0] * float(across @ units[0])
    spokes = [spoke / np.linalg.norm(spoke)]
    for here, there, tangent, ahead in zip(points[:-1], points[1:], units[:-1], units[1:]):
        spoke, step = spokes[-1], np.asarray(there, dtype=float) - here
        size = float(step @ step)
        if size > 1e-24:  # mirrored in the plane square to the step, then in the one between the tangents
            spoke = spoke - (2.0 / size) * float(step @ spoke) * step
            tangent = tangent - (2.0 / size) * float(step @ tangent) * step
        turn = ahead - tangent
        size = float(turn @ turn)
        if size > 1e-24:
            spoke = spoke - (2.0 / size) * float(turn @ spoke) * turn
        spoke = spoke - ahead * float(spoke @ ahead)
        spokes.append(spoke / np.linalg.norm(spoke))
    return units, spokes


def _tube(points, tangents, radius, inner=0.0):
    """A closed tube of SIDES about the path, square to it at each point, capped at both
    ends, its faces turned outward: (vertices (n, 3), faces, smooth per face). Its rings turn
    with the path as little as it does (`_rings`), in or out of its plane. `inner`: a hollow
    tube's inside radius (a jacket round its conductor: its ends are rings, so a cut shows
    the conductor's own section, not the jacket's end crossing it)."""
    angles = 2.0 * math.pi * np.arange(SIDES) / SIDES
    frames = [(point, np.cos(angles)[:, None] * u + np.sin(angles)[:, None] * np.cross(tangent, u))
              for point, tangent, u in zip(points, *_rings(points, tangents))]
    count = len(points)
    outer = np.concatenate([point + radius * spoke for point, spoke in frames])

    def wall(offset, inward):
        quads = [(offset + ring * SIDES + side, offset + ring * SIDES + (side + 1) % SIDES,
                  offset + (ring + 1) * SIDES + (side + 1) % SIDES, offset + (ring + 1) * SIDES + side)
                 for ring in range(count - 1) for side in range(SIDES)]
        return [quad[::-1] for quad in quads] if inward else quads

    faces = wall(0, False)
    if inner <= 0.0:
        faces.append(tuple(range(SIDES - 1, -1, -1)))  # the start's cap, facing back along the path
        faces.append(tuple((count - 1) * SIDES + side for side in range(SIDES)))  # the end's
        return outer, faces, [True] * (len(faces) - 2) + [False, False]
    inside = count * SIDES  # the inner wall's first point
    faces += wall(inside, True)
    smooth = [True] * len(faces)
    last = (count - 1) * SIDES
    for side in range(SIDES):
        after = (side + 1) % SIDES
        faces.append((inside + side, inside + after, after, side))  # the start's ring, facing back
        faces.append((last + side, last + after, inside + last + after, inside + last + side))  # the end's
    smooth += [False] * (2 * SIDES)
    return np.concatenate((outer, np.concatenate([point + inner * spoke for point, spoke in frames]))), faces, smooth


def follow_cut(scene=None):
    """The cut plane switched, moved or flipped (cut.push): on every board, a wire lying wholly
    on the removed side is hidden, as it has no section and would stand whole in front of the
    cut; one the plane crosses (through its joint, say) or reaching the shown side shows whole.
    Off, every wire shows."""
    state = cut.plane_state(scene)
    for _ in each_loaded():
        _follow_cut_here(state)


def _follow_cut_here(state):
    """`follow_cut` on the board in use, for the plane's state (cut.plane_state)."""
    if board.collection is None:
        return
    on, origin, normal = state
    origin, normal = np.array(origin), np.array(normal)
    pieces = {}
    for obj in board.collection.all_objects:
        if obj.get(FOOTPRINT) is not None and not obj.get(wire_paths.PARKED):
            pieces.setdefault((obj[FOOTPRINT], obj.get(PAD)), []).append(obj)
    for wire in pieces.values():
        removed = on and all(_beyond(obj, origin, normal) for obj in wire)
        for obj in wire:
            if bool(obj.get(CUT_AWAY)) != removed:
                obj[CUT_AWAY] = int(removed)
                set_visible(obj, not removed)


def _beyond(obj, origin, normal):
    """Every point of the object's mesh on the plane's removed side (`normal` points there)."""
    if obj.type != "MESH":
        return True
    if any(modifier.type == "NODES" for modifier in obj.modifiers):  # bent by hand, along, a cable: as drawn
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        mesh = evaluated.to_mesh()
        try:
            co = np.empty(len(mesh.vertices) * 3, np.float64)
            mesh.vertices.foreach_get("co", co)
        finally:
            evaluated.to_mesh_clear()
        if not len(co):
            return True
    else:
        count = len(obj.data.vertices)
        if not count:
            return True
        co = np.empty(count * 3, np.float64)
        obj.data.vertices.foreach_get("co", co)
    matrix = np.array(_world(obj))
    return bool(((co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3] - origin) @ normal).min() > 0.0)


def _world(obj):
    """The object's world matrix from its parents' as they are set now (`matrix_world` waits
    for the next depsgraph update: a wire just built, a footprint just moved; a library's
    appended object, in no scene, never has one)."""
    matrix = obj.matrix_basis.copy()
    while obj.parent is not None:
        matrix = obj.parent.matrix_basis @ obj.matrix_parent_inverse @ matrix
        obj = obj.parent
    return matrix


def repaint():
    """The colour mode changed (materials.set_color_mode): each wire material lit (Realistic)
    or flat, as the board's own."""
    for key, material in board.materials.items():
        if key.startswith("wire:") and not key.startswith(LOOK_PREFIX):  # a look: as its library made it
            _surface(key, material)


def _surface(key, material):
    """A wire material's surface for the colour mode now: a conductor, tinned or bare, is
    metal. No section: set_surface links the surface straight to the first stage, so a
    section a wire material from before had is left aside, and goes."""
    jacket = key.startswith("wire:jacket:")
    materials.set_surface(material, board.color_mode == "REALISTIC", 0.0 if jacket else 1.0,
                          JACKET_ROUGHNESS if jacket else COPPER_ROUGHNESS if key == BARE_KEY else TIN_ROUGHNESS)
    old = material.node_tree.nodes.get(cut.SECTION_INSIDE)
    if old is not None:
        material.node_tree.nodes.remove(old)


def _material(key, name, colour):
    """A wire material of this board (board.materials, so X-ray takes it; the cut plane
    leaves it out: cut.materials), on the steady stage (focus.make_steady), made once and
    painted for the colour mode now."""
    material = board.materials.get(key)
    if material is None:
        material = materials.make(name, colour)
        board.materials[key] = material
    cut.remove_from(material)  # (a wire material from before took the cut's stage)
    focus.make_steady(material)  # X-ray, and Transparent jackets for a jacket; never the cut (focus.WHOLE)
    materials.paint(material, colour)
    _surface(key, material)
    return material


LOOK_PREFIX = "wire:look:"  # board.materials: a look's material (X-ray takes it, the cut leaves it out)


def _drop_unused_ends():
    """End items' collections (wire_libraries.end) no placed object on any board comes from
    any more go, with what of theirs nothing else uses: an End changed, its library gone, its
    file read anew."""
    used = {obj.get(END_SOURCE) for obj in bpy.data.objects if obj.get(END_SOURCE)}
    for collection in [held for held in bpy.data.collections
                       if wire_libraries.END in held and held.name not in used]:
        blocks = [obj.data for obj in collection.all_objects if obj.data is not None]
        materials_used = [slot.material for obj in collection.all_objects for slot in obj.material_slots
                          if slot.material is not None]
        for obj in tuple(collection.all_objects):
            if obj.users <= 1:
                bpy.data.objects.remove(obj)
        bpy.data.collections.remove(collection)
        for block in blocks + materials_used:
            try:
                if block.users == 0:
                    owner = {"MESH": bpy.data.meshes, "CURVE": bpy.data.curves, "MATERIAL": bpy.data.materials}
                    if block.id_type in owner:
                        owner[block.id_type].remove(block)
            except ReferenceError:  # removed already (shared)
                continue


def _drop_unused_looks():
    """Look materials (wire_libraries.material) no wire on any board uses any more go, with
    every board's listing of them: a look changed, its library gone, its file read anew."""
    for material in [material for material in bpy.data.materials
                     if "kls_wire_look" in material and material.users <= int(material.use_fake_user)]:
        for state in boards.values():
            for key in [key for key, held in state.materials.items() if held == material]:
                del state.materials[key]
        bpy.data.materials.remove(material)


def _look_material(name):
    """A look's material, by its name in this file (`_choices`), or None: listed with the
    board's materials, so X-ray fades it and the cut plane leaves it out."""
    material = bpy.data.materials.get(name) if name else None
    if material is not None:
        board.materials[LOOK_PREFIX + material.name] = material
        cut.remove_from(material)
    return material


def _material_tinned():
    return _material(TINNED_KEY, "KLS Wire tinned", TINNED)


def _material_conductor(finish):
    """The conductor's material for its finish: "tinned" (TINNED_KEY) or "bare" (BARE_KEY)."""
    return _material(BARE_KEY, "KLS Wire bare copper", COPPER) if finish == "bare" else _material_tinned()


def _material_jacket(colour):
    """A jacket's material: one per COLOURS name, and one per custom colour ("#rrggbb"); a
    striped one ("white/orange": white, an orange stripe, as a network cable's cores) one per
    pair of them. A custom one no wire uses any more goes when another is made: dragging the
    picker makes one at each step."""
    key = f"wire:jacket:{colour}"
    if colour.startswith("#") and key not in board.materials:
        for old in [old for old, material in board.materials.items()
                    if old.startswith("wire:jacket:#") and material.users == 0]:
            bpy.data.materials.remove(board.materials.pop(old))
    material = _material(key, f"KLS Wire jacket {colour}", _jacket_srgb(colour))
    if "/" in colour:
        _stripe(material, _jacket_srgb(colour), _jacket_srgb(colour.partition("/")[2]))
    return material


def _jacket_srgb(colour):
    """A jacket colour's sRGB: a COLOURS name's, or a custom one's ("#rrggbb"); a striped
    one's ("white/orange"), its own (white)."""
    colour = colour.partition("/")[0]
    return COLOURS.get(colour) or tuple(int(colour[at:at + 2], 16) / 255 for at in (1, 3, 5))


STRIPE = "KLS stripe"  # a striped jacket's colour node (`_stripe`)
STRIPE_PITCH_M = 12e-3  # a stripe turns once round its wire this far along (typical, unverified)
STRIPE_SHARE = 0.3  # of the way round the stripe covers


def _stripe(material, base, stripe):
    """A jacket material striped (sRGB `base`, `stripe`): a band STRIPE_SHARE of the way round
    the wire, turning once each STRIPE_PITCH_M along it, by the wire's UV map
    (wire_libraries.UV_MAP: U round, V along in metres); lit and flat alike."""
    tree = material.node_tree
    nodes, links = tree.nodes, tree.links
    mix = nodes.get(STRIPE)
    if mix is None:
        uv = nodes.new("ShaderNodeUVMap")
        uv.uv_map = wire_libraries.UV_MAP
        split = nodes.new("ShaderNodeSeparateXYZ")
        links.new(uv.outputs["UV"], split.inputs[0])

        def math_node(operation, first, second=None):
            node = nodes.new("ShaderNodeMath")
            node.operation = operation
            for socket, value in zip(node.inputs, (first, second)):
                if isinstance(value, bpy.types.NodeSocket):
                    links.new(value, socket)
                elif value is not None:
                    socket.default_value = value
            return node.outputs[0]

        turned = math_node("ADD", split.outputs["X"], math_node("DIVIDE", split.outputs["Y"], STRIPE_PITCH_M))
        band = math_node("LESS_THAN", math_node("FRACT", turned), STRIPE_SHARE)
        mix = nodes.new("ShaderNodeMix")
        mix.data_type, mix.name = "RGBA", STRIPE
        links.new(band, mix.inputs["Factor"])
        result = next(socket for socket in mix.outputs if socket.identifier == "Result_Color")
        for node in nodes:
            if node.type == "EMISSION":
                links.new(result, node.inputs["Color"])
            elif node.type == "BSDF_PRINCIPLED":
                links.new(result, node.inputs["Base Color"])
    colour_in = {socket.identifier: socket for socket in mix.inputs}
    colour_in["A_Color"].default_value = (*shading.srgb_to_linear(base), 1.0)
    colour_in["B_Color"].default_value = (*shading.srgb_to_linear(stripe), 1.0)
    _surface(next(key for key, held in board.materials.items() if held == material), material)


# --- Stranded conductors ---------------------------------------------------------------------

def footprint_gauge(frame, diameter):
    """The AWG gauge whose area is nearest that of KiCad's footprint's wire (for its
    stranding): as its name gives it (SolderWire-0.5sqmm: 0.5 mm²), else a wire pad's wire's
    (KICAD_AREAS), else a solid conductor of `diameter` (m)."""
    name = str(frame.get("kls_library_id", "")).rpartition(":")[2]
    found = SOLDER_WIRE.match(name)
    area = float(found["area"]) if found else KICAD_AREAS.get(round(diameter * 1e3, 2),
                                                              math.pi / 4 * (diameter * 1e3) ** 2)
    return min(AWG_GAUGES, key=lambda gauge: abs(math.log(area / (math.pi / 4 * (awg_diameter(gauge) * 1e3) ** 2))))


def _conductor_choice(frame, item, diameter):
    """A wire's conductor, for `_choices`: {"conductor": "stranded" or "solid", "strands":
    (count, a strand's diameter (m), lay length (m), STRANDS_GROUP) for a stranded one, else
    None}. An AWG gauge's: its insulation's STRANDING (`diameter`: their bundle); the
    footprint's wire: the PVC stranding of the nearest AWG area (`footprint_gauge`), its
    strands as fine as fill its D (`diameter`). Laid LAY_TIMES_D its diameter."""
    if not STRANDS or (item is not None and item.conductor == "SOLID"):  # (STRANDS: greyed out for now)
        return {"conductor": "solid", "strands": None}
    if item is not None and item.gauge != "FOOTPRINT":
        count = STRANDING[item.insulation][int(item.gauge[3:])][0]
    else:
        count = STRANDING["UL1007"][footprint_gauge(frame, diameter)][0]
    return {"conductor": "stranded", "strands": (count, round(diameter / bundle_size(count), 9),
                                                 round(LAY_TIMES_D * diameter, 9), STRANDS_GROUP)}


def _room(rho):
    """How many strands a ring holds whose centres lie `rho` strand radii from the middle,
    each two radii from the next: as many as fit round it; one at the middle (a ring smaller
    than a strand); none past it. `_strands_group` counts alike."""
    if rho >= 1.0 - 1e-6:
        return int(math.pi / math.asin(min(1.0 / rho, 1.0)) + 1e-3)
    return 1 if rho > -1e-6 else 0


def strand_rings(count, outside):
    """How `count` strands lie in a bundle `outside` strand radii in radius: [(strands, radius
    of their centres in strand radii)] per ring from the outside in, each two strand radii
    inside the last and as full as it can be, the innermost holding what is left (spread
    evenly round it), as `_strands_group` lays them."""
    rings, left, ring = [], count, 0
    while left > 0 and outside - 1.0 - 2.0 * ring > -1e-6:
        rho = outside - 1.0 - 2.0 * ring
        held = min(_room(rho), left)
        if held:
            rings.append((held, rho if rho >= 1.0 - 1e-6 else 0.0))
            left -= held
        ring += 1
    return rings


@functools.lru_cache(maxsize=None)
def bundle_size(count):
    """The bundle's outside radius in strand radii (its diameter in strand diameters) for
    `count` strands: the smallest, in steps of 0.005, whose rings (`strand_rings`) hold them
    all, and ROOM_MARGIN more."""
    outside = 1.0
    while sum(_room(outside - 1.0 - 2.0 * ring) for ring in range(int(0.5 * outside + 1.5))) < count:
        outside += 0.005
    return round(outside + ROOM_MARGIN, 6)


def _wick(outline, drill, diameter):
    """How far above the part side's face solder wicks up a stranded wire in a hole (m): to
    the top of the part side's fillet as the through-hole solder makes it (solder._hole:
    PART_SIDE_CLIMB of the pad's narrowest width round the pin, MAX_THT_CLIMB_M at most), and
    WICK_MARGIN_M more. `outline`: the pad's on that side (`_outlines`), or None."""
    width = solder.MIN_FILLET_M
    if outline is not None:
        ring, matrix = outline
        corners = np.array([tuple(matrix @ Vector((x, y, 0.0)))[:2] for x, y in ring])
        centre = np.array(drill.location[:2])
        along = np.roll(corners, -1, axis=0) - corners
        at = np.clip(((centre - corners) * along).sum(axis=1) / np.maximum((along ** 2).sum(axis=1), 1e-30), 0.0, 1.0)
        reach = float(np.linalg.norm(corners + at[:, None] * along - centre, axis=1).min())
        width = max(reach - 0.5 * diameter, solder.MIN_FILLET_M)
    return round(min(solder.PART_SIDE_CLIMB * width, solder.MAX_THT_CLIMB_M) + WICK_MARGIN_M, 9)


def _rise_to(points, along, height):
    """How far along the centre line (`points`, `along`: their distance from its start) it
    first reaches `height` (its frame's z); its whole length if never."""
    for index in range(len(points) - 1):
        low, high = points[index, 2], points[index + 1, 2]
        if high >= height > low or low >= height:
            share = 0.0 if low >= height else (height - low) / (high - low)
            return float(along[index] + share * (along[index + 1] - along[index]))
    return float(along[-1])


def _strands(obj, choice, material, kind, strip):
    """A conductor's strands (`choice`'s "strands"), drawn by a Geometry Nodes modifier
    (`_strands_group`) in place of its mesh: that stays the bundle's round outline, never drawn,
    what the solder takes as the pin (solder._shape reads a mesh as it is, not what its
    modifiers make). Along it, from its tip:

    - where solder wicks between the strands (`kind` "through": in and past the hole, up to
      `choice`'s "wick" over the part side's face; "flat": along the pad and FLAT_WICK_M on),
      and the whole stripped end of a tinned one: one round conductor, with faint ridges
      where its outer strands lie (RIDGE_SHARE; none for fine strands), in tin;
    - a bare one's stripped end past that, up to the jacket (`strip`: the index of the path
      point where it starts): the outer ring of strands round a plain core;
    - inside the jacket: the plain core.

    The centre line comes from the mesh's rings
    (`_tube`'s, SIDES each): each ring's middle on its first point (AXIS, AXIS_START), and how
    many points to add before the next along the wicked part (AXIS_CUTS: its ridges turn
    smoothly). A solid conductor: the modifier gone, the mesh drawn as it is."""
    modifier = obj.modifiers.get(STRANDS_MODIFIER)
    if choice.get("strands") is None:
        if modifier is not None:
            obj.modifiers.remove(modifier)
        return
    count, strand, lay, _ = choice["strands"]
    radius = 0.5 * choice["diameter"]
    mesh = obj.data
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    middles = co.reshape(-1, SIDES, 3).mean(axis=1)
    steps = np.linalg.norm(np.diff(middles, axis=0), axis=1)
    along = np.concatenate(([0.0], np.cumsum(steps)))
    covered = float(along[min(strip, len(along) - 1)])  # where the jacket starts
    if choice["finish"] == "tinned":
        wicked = covered
    elif kind == "flat":
        wicked = min(float(along[1]) + FLAT_WICK_M, covered)  # the path's second point: the pad's near end
    else:
        wicked = min(_rise_to(middles, along, choice.get("wick", 0.0)), covered)
    outer = strand_rings(count, radius / (0.5 * strand))[0][0]
    flutes = outer if strand >= RIDGE_STRAND_M and count > 1 else 0
    if flutes:  # the wicked part in steps of a RIDGE_STEPS-th of a ridge's turn
        step = lay / (RIDGE_STEPS * flutes)
        cuts = np.where(along[:-1] < wicked, np.maximum(np.ceil(steps / step) - 1, 0), 0)
    else:
        cuts = np.zeros(len(steps))
    # the tile: at most an eighth of the tightest bend's radius past the wicked part
    ahead = np.diff(middles, axis=0) / np.maximum(steps, 1e-30)[:, None]
    turns = np.arccos(np.clip((ahead[:-1] * ahead[1:]).sum(axis=1), -1.0, 1.0))
    bends = 0.5 * (steps[:-1] + steps[1:]) / np.maximum(turns, 1e-9)
    past = bends[along[1:-1] > wicked - 1e-9]
    tile = float(np.clip((past.min() if len(past) else np.inf) / TILE_BENDS, TILE_MIN_M, TILE_MAX_M))
    mesh.attributes.new(AXIS, "FLOAT_VECTOR", "POINT").data.foreach_set(
        "vector", np.repeat(middles, SIDES, axis=0).ravel())
    mesh.attributes.new(AXIS_START, "BOOLEAN", "POINT").data.foreach_set(
        "value", (np.arange(len(co) // 3) % SIDES == 0).tolist())
    mesh.attributes.new(AXIS_CUTS, "INT", "POINT").data.foreach_set(
        "value", np.repeat(np.append(cuts, 0).astype(np.int32), SIDES))
    if modifier is None:
        modifier = obj.modifiers.new(STRANDS_MODIFIER, "NODES")
    group = _strands_group()
    modifier.node_group = group
    for socket, value in (
            ("Material", material), ("Tin", _material_tinned()), ("Radius", radius), ("Strand", 0.5 * strand),
            ("Count", count), ("Lay", lay), ("Solid", wicked), ("Strip", covered), ("Tile", tile),
            ("Steps", max(2, math.ceil(math.degrees(2.0 * math.pi * tile / lay) / TILE_TURN_DEG) + 1)),
            ("Sides", 12 if strand >= 0.2e-3 else 8 if strand >= 0.1e-3 else 6), ("Flutes", flutes),
            ("Ridge", min(RIDGE_SHARE * 0.5 * strand, RIDGE_MAX_M) if flutes else 0.0),
            ("Profile", max(24, 4 * flutes))):
        nodes.modifier_input(modifier, group, socket, value)


HELD, CENTRE, RING = "kls_strands_held", "kls_strands_centre", "kls_strands_ring"  # on the rings, in the group


def _strands_group():
    """The Geometry Nodes group (STRANDS_GROUP) drawing a stranded conductor (`_strands`).

    Its centre line: the mesh's AXIS points in order, AXIS_CUTS more after each. The strands
    lie in rings from the outside in (`strand_rings`: Count strands of radius Strand in a
    bundle of Radius), each strand STRAND_FILL of its room. They are one tile repeated: a piece
    Tile long, each strand a tube along a helix turning once each Lay (Steps points along it,
    Sides round it), laid end to end along z from Solid to Strip, each
    turned on as far as the helix has by then, the last shortened to end with the span; their
    ends welded (TILE_WELD_M) into one closed tube a strand, capped at the span's ends, then
    bent onto the line (z: how far along it; x: where its normal points), so a bend stays
    smooth. Only the outer ring, round a plain core (CORE_SIDES) from Solid to the end.
    From the tip to Solid: one round conductor (Profile points round), Flutes shallow grooves
    Ridge deep where its outer strands meet, turning with them, in Tin."""
    group = bpy.data.node_groups.get(STRANDS_GROUP)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(STRANDS_GROUP, "GeometryNodeTree")
    for socket, kind in (("Geometry", "Geometry"), ("Material", "Material"), ("Tin", "Material"),
                         ("Radius", "Float"), ("Strand", "Float"), ("Count", "Int"), ("Lay", "Float"),
                         ("Solid", "Float"), ("Strip", "Float"), ("Tile", "Float"), ("Steps", "Int"),
                         ("Sides", "Int"), ("Flutes", "Int"), ("Ridge", "Float"), ("Profile", "Int")):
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

    def new(kind, inputs=(), **properties):  # a node: its properties first (they decide its sockets)
        made = tree.new(kind)
        for name, value in properties.items():
            setattr(made, name, value)
        for name, value in dict(inputs).items():
            put(value, made.inputs[name])
        return made

    def op(operation, *values, clamp=False):
        made = new("ShaderNodeMath", operation=operation, use_clamp=clamp)
        for socket, value in zip(made.inputs, values):
            put(value, socket)
        return made.outputs[0]

    def named(attribute, kind="FLOAT"):
        return new("GeometryNodeInputNamedAttribute", {"Name": attribute}, data_type=kind).outputs["Attribute"]

    def xyz(x=0.0, y=0.0, z=0.0):
        return new("ShaderNodeCombineXYZ", {"X": x, "Y": y, "Z": z}).outputs["Vector"]

    def either(condition, true, false=None, kind="GEOMETRY"):
        made = new("GeometryNodeSwitch", input_type=kind)
        put(condition, made.inputs["Switch"])
        put(true, made.inputs["True"])
        if false is not None:
            put(false, made.inputs["False"])
        return made.outputs[0]

    def swept(curve, profile, scale, material, caps=True):  # tubes, capped flat, their sides smooth
        made = new("GeometryNodeCurveToMesh", {"Curve": curve, "Profile Curve": profile, "Scale": scale,
                                               "Fill Caps": caps}).outputs["Mesh"]
        sides = op("LESS_THAN", tree.new("GeometryNodeInputMeshFaceNeighbors").outputs["Vertex Count"], 4.5)
        made = new("GeometryNodeSetShadeSmooth", {"Mesh": made, "Shade Smooth": sides}).outputs["Mesh"]
        return new("GeometryNodeSetMaterial", {"Geometry": made, "Material": material}).outputs["Geometry"]

    index = tree.new("GeometryNodeInputIndex").outputs["Index"]
    along = tree.new("GeometryNodeSplineParameter").outputs["Length"]
    turn = op("DIVIDE", 2.0 * math.pi, get["Lay"])  # the helix's turn per metre
    # The centre line
    points = new("GeometryNodeMeshToPoints", {"Mesh": get["Geometry"], "Selection": named(AXIS_START, "BOOLEAN"),
                                               "Position": named(AXIS, "FLOAT_VECTOR")})
    line = new("GeometryNodePointsToCurves", {"Points": points.outputs["Points"], "Weight": index})
    line = new("GeometryNodeSubdivideCurve", {"Curve": line.outputs["Curves"],
                                              "Cuts": named(AXIS_CUTS, "INT")}).outputs["Curve"]
    total = new("GeometryNodeCurveLength", {"Curve": line}).outputs["Length"]

    # The wicked part: one round conductor, its ridges turning with the strands
    wicked = new("GeometryNodeTrimCurve", {"Curve": line, 4: 0.0, 5: get["Solid"]}, mode="LENGTH").outputs["Curve"]
    wicked = new("GeometryNodeSetCurveTilt", {"Curve": wicked, "Tilt": op("MULTIPLY", along, turn)}).outputs["Curve"]
    rim = new("GeometryNodeCurvePrimitiveCircle", {"Resolution": get["Profile"], "Radius": 1.0}, mode="RADIUS")
    position = tree.new("GeometryNodeInputPosition").outputs["Position"]
    split = new("ShaderNodeSeparateXYZ", {"Vector": position})
    groove = op("MULTIPLY", op("SUBTRACT", 1.0, op("COSINE", op("MULTIPLY", op(
        "ARCTAN2", split.outputs["Y"], split.outputs["X"]), get["Flutes"]))), 0.5)  # 0 on a strand, 1 between two
    depth = op("SUBTRACT", 1.0, op("MULTIPLY", groove, op("DIVIDE", get["Ridge"], get["Radius"])))
    rim = new("GeometryNodeSetPosition", {"Geometry": rim.outputs["Curve"], "Position": new(
        "ShaderNodeVectorMath", {0: position, 3: depth}, operation="SCALE").outputs["Vector"]})
    solid = either(op("GREATER_THAN", get["Solid"], 1e-7), swept(wicked, rim.outputs["Geometry"], get["Radius"],
                                                                 get["Tin"]))

    # The plain core, from the wicked part on, under the outer strands
    rest = new("GeometryNodeTrimCurve", {"Curve": line, 4: get["Solid"], 5: total}, mode="LENGTH").outputs["Curve"]
    core = new("GeometryNodeCurvePrimitiveCircle", {"Resolution": CORE_SIDES, "Radius": op(
        "MAXIMUM", op("SUBTRACT", get["Radius"], get["Strand"]), op("MULTIPLY", get["Radius"], 0.5))}, mode="RADIUS")
    shown = op("GREATER_THAN", op("SUBTRACT", total, get["Solid"]), 1e-7)
    core = either(shown, swept(rest, core.outputs["Curve"], 1.0, get["Material"]))

    # The strands' section: rings from the outside in (as `strand_rings`), each as full as it can be
    size = op("DIVIDE", get["Radius"], get["Strand"])  # the bundle's outside in strand radii
    rings = new("GeometryNodePoints", {"Count": op("FLOOR", op("MULTIPLY_ADD", size, 0.5, 1.5))})
    rho = op("MULTIPLY_ADD", index, -2.0, op("SUBTRACT", size, 1.0))
    round_ = op("GREATER_THAN", rho, 1.0 - 1e-6)
    fits = op("FLOOR", op("ADD", op("DIVIDE", math.pi, op("ARCSINE", op("MINIMUM", op("DIVIDE", 1.0, rho), 1.0))),
                          1e-3))
    room = op("MULTIPLY_ADD", round_, fits, op("MULTIPLY", op("GREATER_THAN", rho, -1e-6), op("SUBTRACT", 1.0, round_)))
    before = new("GeometryNodeAccumulateField", {"Value": room}, data_type="FLOAT", domain="POINT").outputs["Trailing"]
    held = op("MAXIMUM", op("MINIMUM", op("SUBTRACT", get["Count"], before), room), 0.0)
    stored = rings.outputs["Points"]
    for attribute, value in ((HELD, held), (CENTRE, op("MULTIPLY", op("MULTIPLY", rho, round_), get["Strand"])),
                             (RING, index)):
        stored = new("GeometryNodeStoreNamedAttribute", {"Geometry": stored, "Name": attribute, "Value": value},
                     data_type="FLOAT", domain="POINT").outputs["Geometry"]
    drawn = op("LESS_THAN", index, 0.5)  # the outer ring
    strands = new("GeometryNodeDuplicateElements", {"Geometry": stored, "Selection": drawn, "Amount": named(HELD)},
                  domain="POINT")
    angle = op("MULTIPLY_ADD", op("DIVIDE", strands.outputs["Duplicate Index"], named(HELD)), 2.0 * math.pi,
               op("MULTIPLY", op("DIVIDE", math.pi, named(HELD)), op("FLOORED_MODULO", named(RING), 2.0)))
    centres = new("GeometryNodeSetPosition", {"Geometry": strands.outputs["Geometry"], "Position": xyz(
        op("MULTIPLY", op("COSINE", angle), named(CENTRE)), op("MULTIPLY", op("SINE", angle), named(CENTRE)))})
    circle = new("GeometryNodeCurvePrimitiveCircle", {"Resolution": get["Sides"], "Radius": op(
        "MULTIPLY", get["Strand"], STRAND_FILL)}, mode="RADIUS")
    section = new("GeometryNodeInstanceOnPoints", {"Points": centres.outputs["Geometry"],
                                                   "Instance": circle.outputs["Curve"]})
    section = new("GeometryNodeRealizeInstances", {"Geometry": section.outputs["Instances"]}).outputs["Geometry"]

    # The tile: a piece of the strands Tile long along z, open; a first one capped at its start,
    # a last one at its end, a single one at both
    piece = new("GeometryNodeCurvePrimitiveLine", {"Start": (0.0, 0.0, 0.0), "End": xyz(z=get["Tile"])},
                mode="POINTS")
    piece = new("GeometryNodeResampleCurve", {"Curve": piece.outputs["Curve"], "Mode": "Count",
                                              "Count": get["Steps"]})
    piece = new("GeometryNodeSetCurveNormal", {"Curve": piece.outputs["Curve"], "Mode": "Free",
                                               "Normal": (1.0, 0.0, 0.0)})
    piece = new("GeometryNodeSetCurveTilt", {"Curve": piece.outputs["Curve"], "Tilt": op("MULTIPLY", along, turn)})
    capped = swept(piece.outputs["Curve"], section, 1.0, get["Material"])
    cap = op("GREATER_THAN", tree.new("GeometryNodeInputMeshFaceNeighbors").outputs["Vertex Count"], 4.5)
    high = op("GREATER_THAN", new("ShaderNodeSeparateXYZ", {"Vector": position}).outputs["Z"],
              op("MULTIPLY", get["Tile"], 0.5))  # (a face's position: its middle)
    kinds = (swept(piece.outputs["Curve"], section, 1.0, get["Material"], caps=False),
             new("GeometryNodeDeleteGeometry", {"Geometry": capped, "Selection": op("MULTIPLY", cap, high)},
                 domain="FACE", mode="ONLY_FACE").outputs["Geometry"],
             new("GeometryNodeDeleteGeometry", {"Geometry": capped, "Selection": op(
                 "MULTIPLY", cap, op("SUBTRACT", 1.0, high))}, domain="FACE", mode="ONLY_FACE").outputs["Geometry"],
             capped)  # by `which`: open, the first, the last, both

    # Laid every Tile along z from Solid on, turned on with the helix, the last shortened to end with the
    # span; their joints welded, then the whole bent onto the line (x where its normal points)
    end = get["Strip"]
    span = op("SUBTRACT", end, get["Solid"])
    count = op("MULTIPLY", op("CEIL", op("DIVIDE", span, get["Tile"])), op("GREATER_THAN", span, 1e-7))
    at = op("MULTIPLY_ADD", index, get["Tile"], get["Solid"])
    spots = new("GeometryNodePoints", {"Count": count, "Position": xyz(z=at)})
    which = op("ADD", op("COMPARE", index, 0.0, 0.5), op("MULTIPLY", op("COMPARE", index, op(
        "SUBTRACT", count, 1.0), 0.5), 2.0))  # 0 open, 1 the first, 2 the last, 3 both
    twist = new("FunctionNodeAxisAngleToRotation", {"Axis": (0.0, 0.0, 1.0), "Angle": op("MULTIPLY", at, turn)})
    stretch = xyz(1.0, 1.0, op("DIVIDE", op("SUBTRACT", op("MINIMUM", op("ADD", at, get["Tile"]), end), at),
                               get["Tile"]))
    laid = tree.new("GeometryNodeJoinGeometry")
    for number, kind in enumerate(kinds):
        placed = new("GeometryNodeInstanceOnPoints", {
            "Points": spots.outputs["Points"], "Selection": op("COMPARE", which, float(number), 0.5),
            "Instance": kind, "Rotation": twist.outputs["Rotation"], "Scale": stretch})
        links.new(placed.outputs["Instances"], laid.inputs["Geometry"])
    laid = new("GeometryNodeRealizeInstances", {"Geometry": laid.outputs["Geometry"]}).outputs["Geometry"]
    laid = new("GeometryNodeMergeByDistance", {"Geometry": laid, "Distance": TILE_WELD_M}).outputs["Geometry"]
    sample = new("GeometryNodeSampleCurve", {"Curves": line, 3: new(
        "ShaderNodeSeparateXYZ", {"Vector": position}).outputs["Z"]}, mode="LENGTH")
    split = new("ShaderNodeSeparateXYZ", {"Vector": position})
    across = new("ShaderNodeVectorMath", {0: sample.outputs["Tangent"], 1: sample.outputs["Normal"]},
                 operation="CROSS_PRODUCT").outputs["Vector"]
    bent = new("ShaderNodeVectorMath", {0: sample.outputs["Normal"], 3: split.outputs["X"]}, operation="SCALE")
    bent = new("ShaderNodeVectorMath", {0: bent.outputs["Vector"], 1: sample.outputs["Position"]}, operation="ADD")
    bent = new("ShaderNodeVectorMath", {0: across, 1: split.outputs["Y"], 2: bent.outputs["Vector"]},
               operation="MULTIPLY_ADD")
    strands = new("GeometryNodeSetPosition", {"Geometry": laid, "Position": bent.outputs["Vector"]})

    joined = tree.new("GeometryNodeJoinGeometry")
    for part in (solid, core, strands.outputs["Geometry"]):
        links.new(part, joined.inputs["Geometry"])
    links.new(joined.outputs["Geometry"], sink.inputs["Geometry"])
    return group
