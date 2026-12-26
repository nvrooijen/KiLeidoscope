"""Wires soldered into a footprint's plated holes.

KiCad's own wire footprints (Connector_Wire, "SolderWire-0.5sqmm_1x02_P4.6mm_D0.9mm_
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

A KiCad field ("KiLeidoscope Wire 1") sets a pad's wire (`parse_field`). Wire libraries
(wire_libraries) add looks, end items, cables, plugged housings and along items. A wire runs
on along a path to bend by hand (wire_paths; a twisted pair with an end item: tubes only).

A wire is two closed meshes, children of its footprint's frame (components.attach), so they
follow it: the conductor, with the contacts role, which the through-hole solder takes as the
pin in the hole (solder._parts reads wires by WIRE_FOOTPRINT), and the jacket. Neither is a
model part: board.model_objects_by_fp belongs to KiCad's models and library parts, and is
cleared, hidden and rewritten by their code. Wires have no cross-section: the cut plane leaves
them whole (cut.materials), so what makes a wire's look need not be a closed solid; a wire
lying wholly on the removed side is hidden (`follow_cut`), not left standing in front of the cut.
"""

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
CORE_STRAIGHT_M = 2e-3  # a cable core's way in ends this straight: it enters the cable on its axis
BOW_STEPS = 16  # a cable core's way in bowing over or under another core: its curve in this many Bezier pieces
CORE_SHORT_M = 0.2e-3  # a cable's core ends this short of the cable's far end (inside a sheath's rounded end)
END_SOURCE = "kls_wire_end_source"  # on a library item's placed object (an end item's, a cable model's, a
                                    # housing's, an along item's): the collection it was copied from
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
                  # the pair's axis, its faces between them reach a little past its round (no overlap)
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
DIP_STEPS = 24  # rings along a split pair's S over or under the wires between its two (`_dip_up`)
STEP_STEPS = 12  # rings along a contact's stepped bare conductor's S (`_stripped`, wire_libraries API 10)

# Standard wire colours (sRGB), and the order nets that are neither ground nor supply take them
COLOURS = {"red": (0.78, 0.06, 0.05), "black": (0.035, 0.035, 0.035), "white": (0.86, 0.86, 0.84),
           "blue": (0.05, 0.22, 0.72), "green": (0.05, 0.48, 0.16), "yellow": (0.93, 0.78, 0.05),
           "orange": (0.96, 0.42, 0.05), "brown": (0.36, 0.19, 0.08), "grey": (0.47, 0.47, 0.47),
           "violet": (0.46, 0.16, 0.62)}
SEQUENCE = ("white", "blue", "green", "yellow", "orange", "brown", "grey", "violet")
GROUNDS = ("GND", "0V", "VSS", "AGND", "DGND", "PGND", "GNDA", "GNDD")
SUPPLIES = ("VCC", "VDD", "VBAT", "VIN", "VBUS", "VSYS", "+")
TINNED = (0.80, 0.80, 0.77)  # tin over the copper
TINNED_KEY = "wire:tinned"
TIN_ROUGHNESS = 0.35
COPPER = (0.80, 0.48, 0.30)  # bare copper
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
    path = wire_paths.find(item.footprint_id, item.pad_id, wire_paths.ROUTE if cabled(item) else wire_paths.PATH)
    owns = path is not None and not path.get(wire_paths.PARKED)  # (a cable's core but its first: its way in, none)
    if not owns or not (item.along_key or wire_libraries.along_items()):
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
    return sorted(((owner, reference, name) for owner, (reference, name) in found.items()),
                  key=lambda row: _number_order(row[1]))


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
_cable_finishes = {}  # board key -> {(footprint id, pad id): "TINNED" or "BARE"}: the finish a wire's cable gives it


def length_fixed(item):
    """Why a wire's Length changes nothing now, or None: a cable's core but its first (the
    first core's Length places the cable), or the first once the cable's curve was dragged (the
    cable starts where its curve starts). The Wires column shows it, not to be changed."""
    return _length_fixed.get(_board_key(), {}).get((item.footprint_id, item.pad_id))


def cable_finish(item):
    """The Finish a wire's cable gives its conductor ("TINNED" or "BARE": wire_libraries API 12),
    or None. The Wires column shows it, not to be changed."""
    return _cable_finishes.get(_board_key(), {}).get((item.footprint_id, item.pad_id))


def cabled(item):
    """The wire is a core of a cable model, drawn so (its size the cable's, it runs into it)."""
    return (item.footprint_id, item.pad_id) in _cabled.get(_board_key(), set())


def steers(item):
    """Direction turns this wire: any but a cable's core after its first (those run the first
    core's way, `_cable_up`). The first core owns the cable's path (wire_paths.ROUTE)."""
    if not cabled(item):
        return True
    path = wire_paths.find(item.footprint_id, item.pad_id, wire_paths.ROUTE)
    return path is not None and not path.get(wire_paths.PARKED)


def _cable_colour(colour):
    """A cable entry's core colour as a wire's choice takes it (a COLOURS name, "#rrggbb", or
    two of them striped: "white/orange"), or None."""
    colour = str(colour).strip().lower().replace(" ", "")
    parts = colour.split("/")
    known = all(part in COLOURS or re.fullmatch(r"#[0-9a-f]{6}", part) for part in parts)
    return colour if known and len(parts) <= 2 else None


def _cable_up(jobs):
    """Footprints whose wires run into a cable model (Cable, on any of them: wire_libraries
    cables): each wire a core, in its pad's order, taking its core's size (the cable's, or
    its own from "sizes": wire_libraries API 8) and the cable's conductor finish where it
    gives one (API 12), its first
    core's Direction, and its core colour where the cable gives one (unless the wire's Colour
    or a KiCad field sets one). Other footprints' wires may join it (Cable: Join J7's cable):
    the next cores, footprint by footprint (by reference), each in its pads' order. The model
    is placed, in the first footprint's frame, where the first core's Length ends past its
    way up (along the wires' Direction, its +Z up from the board, turned about its +Y so each
    core's attach point lies on its wire's side: no wires crossing; a plugged housing's mouth,
    wire_libraries API 7: on it as it is, its wires' choices taking "mouth": straight on from
    their contacts; a twisted pair's two, API 9, "untwist" too: `_untwist_up`; a pair split round
    other cores, "dip": `_dip_up`), and each core's choice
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
    finishes_now = _cable_finishes.setdefault(_board_key(), {})
    finishes_now.clear()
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
                                   key=lambda footprint_id: _number_order(reference_of[footprint_id]))  # (W2 before W10)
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
        attach = {wire_libraries.core_number(obj[wire_libraries.ATTACH]): np.array(_world(obj))
                  for obj in collection.all_objects if obj.get(wire_libraries.ATTACH) is not None}
        attach.pop(None, None)  # (an ATTACH that is no core's number: passed over, logged as it was read)
        missing = [core for core in range(1, entry["cores"] + 1) if core not in attach]
        if missing:
            fail(f"Cable \u201c{name}\u201d: its model marks no attach point for core {missing[0]}: single wires")
            continue
        first = jobs[indices[0]][5]
        colours = list(entry.get("colours") or ())
        looks, library = list(entry.get("looks") or ()), key.partition(wire_libraries.SEPARATOR)[0]
        opening = _mouth_of(owner)  # a plugged housing's mouth (wire_libraries API 7): the cable starts there
        for core, (index, item) in enumerate(zip(indices, items)):  # before their ways up are worked out
            choice = jobs[index][5]
            choice.pop("end", None)  # (a cable's core ends in the cable: no end item, the End row hidden)
            size = entry.get("sizes", ())[core] if core < len(entry.get("sizes", ())) else (entry["conductor"],
                                                                                           entry["outside"])
            choice["diameter"], choice["outside"] = round(size[0], 9), round(size[1], 9)  # (API 8: its own size)
            if entry.get("finish"):  # (API 12: its conductors' finish, as its sizes)
                choice["finish"] = entry["finish"]
                finishes_now[(jobs[index][0]["kls_id"], jobs[index][1])] = entry["finish"].upper()
            if opening is not None and jobs[index][0]["kls_id"] == owner and len(jobs[index][4]) > 6:
                choice["mouth"] = 1  # (from its contact straight on into the cable: `_aimed_lead`)
            if core:  # the cable's cores run one way: its first core's Direction
                if "direction" in first:
                    choice["direction"] = first["direction"]
                else:
                    choice.pop("direction", None)
            colour = _cable_colour(colours[core]) if core < len(colours) else None
            field = field_of(item) if item is not None else None
            if colour and (item is None or item.colour == "NET") and "colour" not in (field[1] if field else {}):
                choice["colour"] = colour
            look = looks[core] if core < len(looks) else None  # (API 11: the cable's look for this core, its
            if look and (item is None or not item.look_key):  # library's; the Wires tab's Look comes first)
                found_look = wire_libraries.material(library + wire_libraries.SEPARATOR + look, "jacket")
                if found_look is not None:
                    choice["jacket_look"] = found_look.name
        origin = np.array(jobs[indices[0]][0].matrix_basis)
        into = [np.linalg.solve(origin, np.array(jobs[index][0].matrix_basis)) for index in indices]  # in the first's
        leads = [_lead(jobs[index][4], jobs[index][5]) for index in indices]
        ahead = leads[0]["heading"][:3, :3] @ np.array((0.0, -1.0, 0.0))  # the wires' way on (Direction)
        ends = np.array([(move @ np.append(lead["points"][-1], 1.0))[:3] for move, lead in zip(into, leads)])
        # its path shaped by hand: the mouth where the path starts, heading its way (else where the
        # first core's Length ends, on along the wires' way); a plugged housing's mouth: there, the
        # path's start kept on it
        route = wire_paths.find(jobs[indices[0]][0]["kls_id"], jobs[indices[0]][1], wire_paths.ROUTE)
        mouth = wire_paths.start_of(route) if route is not None and not route.get(wire_paths.PARKED) \
            and wire_paths.shaped(route) else None
        if opening is not None:
            if mouth is not None:  # (dragged off it: back onto it, heading its way)
                wire_paths.pin_start(route, opening[:3, 3], opening[:3, 1])
            mouth = (opening[:3, 3], opening[:3, 1])
        if mouth is not None:
            ahead = mouth[1]
        if opening is not None:  # on the housing's mouth as it is: its +Z up (not turned)
            across, up = opening[:3, 0], opening[:3, 2]
        else:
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
        if mouth is not None and opening is None and items[0] is not None:  # its first core's Length: to the mouth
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
        _untwist_up(jobs, indices, into, leads, ends, joints, pairs)  # (a housing's pairs: straight first)
        _dip_up(jobs, indices, into, leads, ends, joints, pairs, model)  # (a split pair: over or under first)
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
            if core in pairs:  # twisting with its pair's other core on the way in (`_core_up`)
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
            if opening is not None:
                length_fixed_now[(footprint_id, pad_id)] = "The cable starts at its housing's mouth"
            elif core:
                length_fixed_now[(footprint_id, pad_id)] = "The cable starts where its first wire's Length says"
            elif mouth is not None:
                length_fixed_now[(footprint_id, pad_id)] = ("The cable starts where its curve starts: Tab, then "
                                                            "drag the curve's first point")
            held = cores_of.get(footprint_id)
            cores_of[footprint_id] = (name, reference_of[owner], held[2] if held else core + 1, core + 1,
                                      footprint_id != owner)


def _pair_room(near, far, outside, turns):
    """The way a twisted pair's two need short of their attach points (m): to come together,
    from `near` to `far` off their middle (`_core_up`'s ease, whole: CONVERGE_TIMES as long as
    they move, CONVERGE_OD jacket centre distances at least, and at most 0.45 of the way), then
    half a lay (`turns` a metre) to turn into their places there: wire_libraries API 9's rule,
    for `_untwist_up` and `_dip_up`."""
    return max(CONVERGE_TIMES * abs(near - far), CONVERGE_OD * outside) / 0.45 + 0.5 / turns


def _untwist_up(jobs, indices, into, leads, ends, joints, pairs):
    """A plugged housing's twisted pairs untwisted from their contacts first (wire_libraries
    API 9: its entry's "untwist"), for `_cable_up` (its cable's cores' `jobs` indices, `into`
    the first footprint's frame, their `leads`, `ends` and `joints` there, `pairs`: core ->
    (its other, turns)). Both wires of such a pair take "untwist" in their choices: how far their
    ways up run on straight (`_untwisted`), the same for both, "untwist" from their contacts less
    their ways up, cut back to leave the two room short of their attach points to come together
    (`_core_up`'s ease, whole) and half a lay to turn into their places there (a faster turn
    would outrun its rings, a lay's TWIST_STEPS: jackets into each other between them); their
    `leads` and `ends` then run that far."""
    for core, (other, turns) in pairs.items():
        if other < core:
            continue
        pair, wanted = (core, other), []
        for each in pair:
            frame, shape = jobs[indices[each]][0], jobs[indices[each]][4]
            key = plugged(frame["kls_id"]) if shape[0] == "plug" else ""
            found = wire_libraries.housing(key) if key else None
            wanted.append(found[0].get("untwist", 0.0) if found is not None else 0.0)
        if min(wanted) <= 0.0:
            continue
        way = into[core][:3, :3] @ leads[core]["tangents"][-1]
        way = way / np.linalg.norm(way)
        first, last = 0.5 * (ends[core] + ends[other]), 0.5 * (joints[core][:3, 3] + joints[other][:3, 3])
        near = 0.5 * float(np.linalg.norm(ends[core] - ends[other]))
        far = 0.5 * float(np.linalg.norm(joints[core][:3, 3] - joints[other][:3, 3]))
        outside = max(jobs[indices[each]][5]["outside"] for each in pair)
        room = _pair_room(near, far, outside, turns)
        run = min(min(wanted) - max(leads[each]["length"] for each in pair), float((last - first) @ way) - room)
        if run <= 1e-9:
            continue
        for each in pair:
            choice = jobs[indices[each]][5]
            choice["untwist"] = round(run, 9)
            leads[each] = _lead(jobs[indices[each]][4], choice)
            ends[each] = (into[each] @ np.append(leads[each]["points"][-1], 1.0))[:3]


def _dip_up(jobs, indices, into, leads, ends, joints, pairs, model):
    """A cable's split pairs (`_cable_up`'s, after `_untwist_up`): a twisted pair whose two
    wires lie either side of other cores where their ways in start (T568B's 3 and 6 round 4
    and 5: across the model's X, within their jackets of the line between them) would come
    together through those. Its two first move as they lie, side by side, over or under them
    (along the model's Z: the way its attach points lie from theirs, over when level) in a
    smooth S, CONVERGE_TIMES as long as it is deep and CONVERGE_OD jacket centre distances at
    least: both wires' choices take "dip" (`_untwisted`), their `leads` and `ends` then run
    on that far. Only then do they come together and twist (`_core_up`), as deep as that
    needs, found by halving: from the S's end on, coming together and then twisting (as far
    as their pair's round), they stay their jackets clear of where the cores between them
    go (each on its own way in, a pair's two as far as they reach round its middle's). A
    pair split inside another's first. Its straight run ("untwist") is cut back where the S,
    the coming together (`_core_up`'s ease, whole) and half a lay to turn need the room."""
    side, ahead, rise = model[:3, 0], model[:3, 1], model[:3, 2]
    outsides = [jobs[index][5]["outside"] for index in indices]
    joint_at = [joint[:3, 3] for joint in joints]
    onward_at = [joint[:3, 1] / np.linalg.norm(joint[:3, 1]) for joint in joints]

    def flat(point):  # across and up the cable
        return np.array((float(point @ side), float(point @ rise)))

    def heading(core):  # the way its way in starts (`_core_up`'s), in the first footprint's frame
        way = into[core][:3, :3] @ (leads[core]["heading"][:3, :3] @ np.array((0.0, -1.0, 0.0)))
        return way / np.linalg.norm(way)

    split = []
    for one, (two, turns) in pairs.items():
        line = flat(ends[two]) - flat(ends[one])
        if two < one or float(line @ line) < 1e-18:
            continue
        between = []
        for each in range(len(indices)):
            t = float((flat(ends[each]) - flat(ends[one])) @ line) / float(line @ line)
            off = float(np.linalg.norm(flat(ends[each]) - flat(ends[one]) - t * line))
            if each not in (one, two) and 0.0 < t < 1.0 and off < 0.5 * (max(outsides[one], outsides[two])
                                                                          + outsides[each]):
                between.append(each)
        if between:
            split.append((len(between), one, two, turns, between))
    for _, one, two, turns, between in sorted(split):
        outside, far = max(outsides[one], outsides[two]), 0.5 * float(np.linalg.norm(joint_at[one] - joint_at[two]))
        last, onward = 0.5 * (joint_at[one] + joint_at[two]), onward_at[one]
        rounds, seen = [], set()  # what lies between: (along, (across, up) along its way, how far it reaches round)
        for each in between:
            other = pairs.get(each, (None,))[0]
            key = (each,) if other is None else (min(each, other), max(each, other))
            if key in seen:
                continue
            seen.add(key)
            if other is None:
                start, end, reach = ends[each], joint_at[each], 0.5 * outsides[each]
            else:
                start, end = 0.5 * (ends[each] + ends[other]), 0.5 * (joint_at[each] + joint_at[other])
                reach = 0.5 * max(float(np.linalg.norm(ends[each] - ends[other])),
                                  float(np.linalg.norm(joint_at[each] - joint_at[other]))) \
                    + 0.5 * max(outsides[each], outsides[other])
            points, _ = _joined(start, heading(each), end, onward_at[each], 96)
            order = np.argsort(points @ ahead)
            rounds.append(((points @ ahead)[order], np.column_stack((points @ side, points @ rise))[order], reach))
        theirs = np.mean([joint_at[each] for each in between], axis=0)
        sign = -1.0 if float((last - theirs) @ rise) < -1e-6 else 1.0  # (under when its place is lower)
        way = heading(one)
        up = rise - way * float(rise @ way)
        across = ends[two] - ends[one] - way * float((ends[two] - ends[one]) @ way)
        if np.linalg.norm(up) < 1e-9 or np.linalg.norm(across) < 1e-9:  # (heading up the cable, or one behind the other)
            continue
        up, across = up / np.linalg.norm(up), across / np.linalg.norm(across)
        depth = over = 0.0
        for attempt in range(3):  # (again where its straight run was cut back for the room)
            start, near = 0.5 * (ends[one] + ends[two]), 0.5 * float(np.linalg.norm(ends[one] - ends[two]))
            converge = max(CONVERGE_TIMES * abs(near - far), CONVERGE_OD * outside)

            def clear(deep):  # its way from the S's end on (as `_core_up`'s), clear of what lies between
                first = start + way * (max(CONVERGE_TIMES * deep, CONVERGE_OD * outside) if deep > 0.0 else 0.0) \
                    + up * (sign * deep)
                axis, _ = _joined(first, way, last, onward, 128)
                run = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(axis, axis=0), axis=1))))
                x = np.clip(run / min(0.45 * float(np.linalg.norm(last - first)), converge), 0.0, 1.0)
                radius = (near + (far - near) * x * x * (3.0 - 2.0 * x))[:, None]  # (Map Range's smooth step)
                coming = x < 1.0  # (coming together: each where it is; then twisting: as far as they reach)
                spots = ((axis[coming] - across * radius[coming], 0.5 * outside),
                         (axis[coming] + across * radius[coming], 0.5 * outside), (axis[~coming], far + 0.5 * outside))
                for along, places, reach in rounds:
                    for points, extra in spots:
                        there = np.column_stack((np.interp(points @ ahead, along, places[:, 0]),
                                                 np.interp(points @ ahead, along, places[:, 1])))
                        here = np.column_stack((points @ side, points @ rise))
                        if len(points) and float(np.linalg.norm(here - there, axis=1).min()) < \
                                (reach + extra) * (1.0 + PAIR_GAP):
                            return False
                return True

            if clear(0.0):  # (nothing in its way after all)
                depth = 0.0
                break
            low = 0.0
            depth = 2.0 * (max(reach for _, _, reach in rounds) + far + 0.5 * outside)
            if clear(depth):
                for _ in range(32):
                    if clear(0.5 * (low + depth)):
                        depth = 0.5 * (low + depth)
                    else:
                        low = 0.5 * (low + depth)
            over = max(CONVERGE_TIMES * depth, CONVERGE_OD * outside)
            short = over + _pair_room(near, far, outside, turns) - float((last - start) @ way)
            run = jobs[indices[one]][5].get("untwist", 0.0)
            if short <= 1e-9 or run <= 0.0 or attempt == 2:
                break
            for each in (one, two):
                choice = jobs[indices[each]][5]
                choice["untwist"] = round(max(run - short, 0.0), 9)
                leads[each] = _lead(jobs[indices[each]][4], choice)
                ends[each] = (into[each] @ np.append(leads[each]["points"][-1], 1.0))[:3]
        if depth <= 0.0:
            continue
        for each in (one, two):
            choice = jobs[indices[each]][5]
            by = np.linalg.solve(into[each][:3, :3], up * (sign * depth))  # (in its own footprint's frame)
            choice["dip"] = {"by": [round(float(value), 9) for value in by], "over": round(over, 9)}
            leads[each] = _lead(jobs[indices[each]][4], choice)
            ends[each] = (into[each] @ np.append(leads[each]["points"][-1], 1.0))[:3]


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


def _bows(starts, ends, model, outsides, pairs):
    """How each cable core bows on its way in (`_joined`, from `starts` to `ends`: the first
    footprint's frame) to pass another core that swaps sides with it across the cable (the
    model's X), as a twisted pair's wires do: where the two pass, one over the other (along
    the model's Z), their jackets apart; not a twisted pair's two (`pairs`: core -> (its
    other, turns): they twist round each other). Per core: [(where along, 0 to 1; how far, m)]."""
    side, rise = model[:3, 0], model[:3, 2]
    bows = [[] for _ in starts]
    for one in range(len(starts)):
        for two in range(one + 1, len(starts)):
            if pairs.get(one, (None,))[0] == two:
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


def end_note(item):
    """Why a wire's end item is not drawn (its library gone), or that it does not take this
    wire's conductor, for the Wires column; else None (a cable's core: it takes none). Read
    while the column draws: nothing appended or written (wire_libraries.peek)."""
    if not item.end_key or cabled(item):
        return None
    name = item.end_key.partition(wire_libraries.SEPARATOR)[2]
    found = wire_libraries.peek(item.end_key, "ends")
    if found is None:
        return f"End \u201c{name}\u201d is not installed: the wire ends cut"
    if found is wire_libraries.UNKNOWN:  # (its library not read yet: the next update tells)
        return None
    fits = found["conductor"]
    diameter = _conductors.get(_board_key(), {}).get((item.footprint_id, item.pad_id))
    if fits is not None and diameter is not None and not fits[0] - 1e-9 <= diameter <= fits[1] + 1e-9:
        return (f"End \u201c{name}\u201d takes {fits[0] * 1e3:.2f} to {fits[1] * 1e3:.2f} mm conductors; "
                f"this wire's is {diameter * 1e3:.2f} mm")
    return None


def look_note(item):
    """Why a wire's look is not drawn (its library gone), for the Wires column; else None.
    Read while the column draws: nothing appended or written (wire_libraries.peek)."""
    for kind, attribute in LOOK_KEYS.items():
        key = getattr(item, attribute)
        if key and wire_libraries.peek(key, "looks", kind) is None:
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
# Conductor: solid only (stranded is parked: the user, 2026-11-27, the strands need rethinking); its
# number as before, so a saved file's value stays
CONDUCTOR_ITEMS = (("SOLID", "Solid", "One solid conductor of the gauge's size", 1),)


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
FINISH_ITEMS = (("TINNED", "Tinned", "Tin over the copper"),
                ("BARE", "Bare copper", "The copper bare"))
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
        description="The conductor's size: the footprint's own wire, or an AWG gauge",
        update=_length_changed)
    insulation: bpy.props.EnumProperty(
        name="Insulation", items=INSULATION_ITEMS, default="UL1007",
        description="The jacket round an AWG gauge's conductor (the footprint's own wire keeps its jacket)",
        update=_length_changed)
    finish: bpy.props.EnumProperty(
        name="Finish", items=FINISH_ITEMS, default="TINNED", description="The conductor's surface",
        update=_length_changed)
    conductor: bpy.props.EnumProperty(
        name="Conductor", items=CONDUCTOR_ITEMS, default="SOLID", description="One solid conductor",
        update=_length_changed)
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
                "bare": ("finish", "BARE"), "tinned": ("finish", "TINNED"),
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
    solid; bare or tinned; a length ("50 mm", "5 cm"); a direction ("90°", "-45 deg")."""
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
    words it does not take), or None. None on a plugged housing's wire: its part is fitted, so
    the field gives no wire (`refresh` lists it) and sets nothing on the housing's."""
    if item.housing_key:
        return None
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


def _pad_number(value):
    """A housing's attach Empty's ATTACH as the pad's number KiCad has: text as it is ("A1"), a
    number as one ("1")."""
    return value if isinstance(value, str) else str(int(value))


def _contacts(collection):
    """A housing's contacts: {its pad's number (text: "1", "A1"): where its wire leaves it, in
    the footprint's frame (numpy (3,))}."""
    return {_pad_number(obj[wire_libraries.ATTACH]): np.array(_world(obj))[:3, 3] for obj in collection.all_objects
            if obj.get(wire_libraries.ATTACH) is not None}


def _contact_ends(collection):
    """A housing's contacts' own wire ends (wire_libraries API 10): {its pad's number: {"strip",
    "jacket" (m: those its attach Empty gives), "step": (down, along (m), its Empty's +Z in the
    footprint's frame (numpy (3,), unit))}}, a contact giving none left out."""
    found = {}
    for obj in collection.all_objects:
        if obj.get(wire_libraries.ATTACH) is None:
            continue
        own = {}
        for name, key in ((wire_libraries.STRIP, "strip"), (wire_libraries.JACKET, "jacket")):
            value = obj.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0.0:
                own[key] = float(value) * wire_libraries.MM
        try:
            down, along = (float(value) for value in obj.get(wire_libraries.STEP))
        except (TypeError, ValueError):
            down = along = 0.0
        if abs(down) > 1e-9 and along > 1e-9:
            up = np.array(_world(obj))[:3, 2]
            own["step"] = (down * wire_libraries.MM, along * wire_libraries.MM,
                           up / max(float(np.linalg.norm(up)), 1e-12))
        if own:
            found[_pad_number(obj[wire_libraries.ATTACH])] = own
    return found


def _aims(collection):
    """An aimed housing's contacts (wire_libraries API 7): {its pad's number: the way its wire
    leaves it, its attach Empty's +Y in the footprint's frame (numpy (3,), unit)}."""
    found = {}
    for obj in collection.all_objects:
        if obj.get(wire_libraries.ATTACH) is not None:
            way = np.array(_world(obj))[:3, 1]
            found[_pad_number(obj[wire_libraries.ATTACH])] = way / max(float(np.linalg.norm(way)), 1e-12)
    return found


def _mouth(collection):
    """A housing's cable's mouth (wire_libraries MOUTH, API 7): its Empty's place in the
    footprint's frame (numpy 4x4: +Y the cable's way on, +Z up, X across, unit and square), or
    None without one."""
    obj = next((obj for obj in collection.all_objects if obj.get(wire_libraries.MOUTH) is not None), None)
    if obj is None:
        return None
    place = np.array(_world(obj))
    ahead = place[:3, 1] / max(float(np.linalg.norm(place[:3, 1])), 1e-12)
    up = place[:3, 2] - ahead * float(place[:3, 2] @ ahead)
    if np.linalg.norm(up) < 1e-9:  # (its +Z along its +Y: the footprint's up, or its -Y)
        up = np.array((0.0, 0.0, 1.0)) if abs(ahead[2]) < 0.99 else np.array((0.0, -1.0, 0.0))
        up = up - ahead * float(up @ ahead)
    up /= np.linalg.norm(up)
    place[:3, 0], place[:3, 1], place[:3, 2] = np.cross(ahead, up), ahead, up
    return place


def _mouth_of(footprint_id):
    """The mouth of the housing plugged onto footprint `footprint_id` (`_mouth`), or None."""
    key = plugged(footprint_id)
    found = wire_libraries.housing(key) if key else None
    return _mouth(found[1]) if found is not None else None


def _level_heading(way, otherwise):
    """The Direction (radians, counter-clockwise from the frame's -Y) a way (numpy (3,)) heads
    along the board; `otherwise` when it heads straight up or down."""
    if math.hypot(way[0], way[1]) < 1e-6 * max(float(np.linalg.norm(way)), 1e-12):
        return otherwise
    return math.atan2(float(way[0]), -float(way[1]))


def plug(footprint_id, key):
    """Plug housing `key` onto footprint `footprint_id`: each pad it has a contact for gets a
    wire from there (its settings marked with the housing), heading across the contacts' row
    (the way a flat cable bends), into the housing's own cable when it names one, its Length
    PLUG_FAN_MM past its bend; then the wires again. False when it cannot. An aimed housing's
    (wire_libraries API 7): heading on the way its contact's points along the board; into its
    cable through its mouth: the cable's way out, Length from its contact to the mouth."""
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
    opening = _mouth(collection)  # (wire_libraries API 7: contacts aimed, a mouth its cable starts at)
    aims = _aims(collection) if entry.get("aimed") or opening is not None else {}
    for pad_id in pads:
        item = setting(footprint_id, pad_id, create=True)
        item.housing_key, item.cable_key, item.added = key, cable, False
        way, length_mm = across, round(_plug_length(outside) * 1e3 + PLUG_FAN_MM, 1)
        aim = aims.get(pads[pad_id])
        if opening is not None and cable:  # into its cable at the mouth: the cable's way out, Length to the mouth
            way = _level_heading(opening[:3, 1], across)
            length_mm = round(float(np.linalg.norm(opening[:3, 3] - contacts[pads[pad_id]])) * 1e3, 1)
        elif aim is not None:  # out along its contact's way, on the way that heads along the board
            way = _level_heading(aim, across)
            onward = np.array((math.sin(way), -math.cos(way), 0.0))
            turn = math.acos(min(max(float(aim @ onward), -1.0), 1.0))
            length_mm = round(_plug_length(outside, turn) * 1e3 + PLUG_FAN_MM, 1)
        if not item.get(AIMED):
            item["direction"], item[AIMED] = round(way, 6), 1  # (IDProperties: no update)
        item["length_mm"] = length_mm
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
        # aimed (or with a mouth: wire_libraries API 7): each wire out along its contact's way, its shape says
        aims = _aims(collection) if entry.get("aimed") or _mouth(collection) is not None else {}
        own_ends = _contact_ends(collection)  # (a contact's own strip, jacket, step: wire_libraries API 10)
        for pad_id in sorted(pads, key=lambda pad: _number_order(pads[pad][0])):
            number, net = pads[pad_id]
            at = contacts.get(str(number))
            if at is None:
                continue
            own = own_ends.get(str(number), {})
            aim = aims.get(str(number), ())
            step = own.get("step") if len(aim) else None  # (a step: an aimed contact's only)
            shape = ("plug", *(round(float(value), 9) for value in at), round(own.get("strip", entry["strip"]), 9),
                     round(own.get("jacket", entry["jacket"]), 9), *(round(float(value), 9) for value in aim),
                     *((round(step[0], 9), round(step[1], 9), *(round(float(value), 9) for value in step[2]))
                       if step is not None else ()))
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
    (awg_diameter) and the jacket round it (its insulation's wall, WALLS_M). A KiCad field's settings (`fixed`:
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
            diameter = awg_diameter(int(item.gauge[3:]))
            outside = diameter + 2.0 * WALLS_M[item.insulation]
        if item.colour == "CUSTOM":
            colour = _hex(item.custom_colour)
        elif item.colour != "NET":
            colour = item.colour.lower()
        finish = item.finish.lower()
    direction = round(item.direction, 6) if item is not None else 0.0
    looks = {}  # a look's material, by its name in this file (read again: a new name, the wire built again)
    for kind, attribute in LOOK_KEYS.items():
        found = wire_libraries.material(getattr(item, attribute), kind) if item is not None \
            and getattr(item, attribute) else None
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
            **({"direction": direction} if direction else {})}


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
    """Pads in their numbers' order: 1, 2, ..., 10, then the others by name, the numbers in a
    name read as numbers (A1, A2, ..., A12, B1, ...: a cable's core n is the n-th wire)."""
    number = str(number)
    if number.isdigit():
        return 0, int(number), (), ""
    parts = re.split(r"(\d+)", number)  # (text, digits, text, ...: each place one kind, so they compare)
    return 1, 0, tuple(int(part) if index % 2 else part for index, part in enumerate(parts)), number


def _wire(frame, pad_id, number, inputs, keyed):
    """One pad's wire, from `inputs`: (VERSION, its shape, its choice). The shape: ("through",
    its pad in the frame, the board's thickness, strain-relief holes), ("flat", its pad's
    middle across, far and near end along the frame's Y) or ("plug", its housing contact's
    attach point, how far its conductor runs on past its jacket, its jacket down in the
    housing, an aimed contact's way). The choice (`_choices`): a dict of
    named settings, "diameter", "outside", "colour" (a COLOURS name or a custom colour's
    key), "length", "finish" ("tinned" or "bare"), and whatever a feature adds. Built again
    only when they changed or its meshes were emptied (a snapshot clears what it did not
    touch). True when built. `keyed`: what to tell a change by (`inputs`, a bent wire's Length
    and a pair's end left out: `_keyed`)."""
    key = hashlib.sha1(json.dumps(keyed, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    footprint_id = frame["kls_id"]
    cable = inputs[2].get("cable") or {}
    names = (CONDUCTOR, JACKET)
    pieces = [components.find(components.WIRE, footprint_id, pad_id, piece) for piece in names]
    reference = frame.get("kls_reference", "")
    ends = _end_objects(footprint_id, pad_id)
    models = _placed_objects(footprint_id, pad_id, MODEL)
    housings = _placed_objects(footprint_id, pad_id, HOUSING)

    def expected(held, name):  # a library item's placed objects as wanted: one a shaped object of its collection
        collection = bpy.data.collections.get(name) if held else None
        return sum(source.type in SHAPED_TYPES for source in collection.all_objects) if collection is not None else 0

    ending, housing = inputs[2].get("end"), inputs[2].get("housing")
    if (all(obj is not None and obj.get(KEY) == key and len(obj.data.vertices) for obj in pieces)
            and all(obj.get(KEY) == key for obj in (*ends, *models, *housings))
            and len(ends) == expected(ending, (ending or {}).get("collection"))
            and len(models) == expected("model" in cable, cable.get("collection"))
            and len(housings) == expected(housing, (housing or {}).get("collection"))):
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
        mesh = _mesh_for(obj, name)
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
        elif obj.data != mesh:  # (its mesh was shared: a new one; the solder sees the change by KEY)
            old = obj.data
            obj.data = mesh
            if old is not None and old.users == 0:
                bpy.data.meshes.remove(old)
        obj[KEY] = key
        obj[wire_libraries.COLOUR_ATTRIBUTE] = tint
        obj[FLAT] = int(shape[0] == "flat")  # its pad takes a hand-soldered joint (solder._build_hand)
        obj[PLUG] = int(shape[0] == "plug")  # from a housing's contact: no joint (solder._parts)
        obj["kls_side"] = frame.get("kls_side", "top")
        obj["kls_role"] = solder.CONTACTS if piece == CONDUCTOR else JACKET_ROLE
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
    """Bend by hand (wire_paths): a cable's path (ROUTE, on its first core's wire) and its
    cores' ways in (`_core_up`); each other wire and twisted pair (but a twisted pair with an
    end item: its tubes, `_wire`) takes "bend" in its choice: its path's owner (the wire; a
    pair's first), where the path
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
        if "cable" in choice or (other is not None and ("end" in choice or "end" in jobs[other][5])):
            continue  # (a cable's core: above; a twisted pair with an end item: its tubes, `_wire`)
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


def _bowed(controls, bows, lift):
    """`controls` (wire_paths.curved: its first piece the curve, then on straight into the
    cable) with that curve raised along `lift` (unit) by `bows` ([(where along it, 0 to 1;
    how far, m)], in order): level at each bow, easing between them and to nothing at either
    end (a half cosine: the curve stays smooth, its bends gentle), as BOW_STEPS Bezier pieces
    and a point at each bow, each point's handles along the raised curve's own rate (a third
    of its piece). Its start and the straight on into the cable as they were."""
    (p0, before, h0, first_kind, _), (p3, h3, after, _, last_kind) = controls[0], controls[1]
    p0, h0, h3, p3 = (np.asarray(value, dtype=float) for value in (p0, h0, h3, p3))
    knots = [(0.0, 0.0)]
    for at, far in bows:
        at = min(max(float(at), 1e-3), 1.0 - 1e-3)
        if at - knots[-1][0] < 1e-6:  # (two at one place: the farther)
            knots[-1] = (knots[-1][0], far if abs(far) > abs(knots[-1][1]) else knots[-1][1])
        else:
            knots.append((at, float(far)))
    knots.append((1.0, 0.0))
    ats = np.array([at for at, _ in knots])

    def raised(u):  # (the lift and its rate along the curve's parameter)
        k = min(int(np.searchsorted(ats, u, side="right")) - 1, len(knots) - 2)
        (u0, v0), (u1, v1) = knots[k], knots[k + 1]
        t = (u - u0) / (u1 - u0)
        return (v0 + (v1 - v0) * 0.5 * (1.0 - math.cos(math.pi * t)),
                (v1 - v0) * 0.5 * math.pi * math.sin(math.pi * t) / (u1 - u0))

    grid = [u for u in np.linspace(0.0, 1.0, BOW_STEPS + 1).tolist()  # (none right by a bow: a piece
            if u in (0.0, 1.0) or np.abs(ats[1:-1] - u).min(initial=1.0) > 0.3 / BOW_STEPS]  # that short turns
    us = sorted(set(grid) | set(ats[1:-1].tolist()))  # Blender's aligned handles round)
    points = []
    for index, u in enumerate(us):
        v, rate = raised(u)
        at = (1 - u) ** 3 * p0 + 3 * (1 - u) ** 2 * u * h0 + 3 * (1 - u) * u ** 2 * h3 + u ** 3 * p3 + v * lift
        way = 3 * (1 - u) ** 2 * (h0 - p0) + 6 * (1 - u) * u * (h3 - h0) + 3 * u ** 2 * (p3 - h3) + rate * lift
        left = before if index == 0 else at - way * (u - us[index - 1]) / 3.0
        right = after if index == len(us) - 1 else at + way * (us[index + 1] - u) / 3.0
        points.append((at, left, right, first_kind if index == 0 else "ALIGNED",
                       last_kind if index == len(us) - 1 else "ALIGNED"))
    return points + list(controls[2:])


def _core_up(frame, pad_id, number, shape, choice, wanted):
    """A cable's core's way in (Bend by hand: its "bend", its path): from its way up into its
    attach point (`_cable_up`'s "cable": "to", "toward"), a curve made as `_joined`'s, raised
    or lowered where it bows over or under another core (`_bows`, `_bowed`); a twisted pair's two round one path,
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
        controls = wire_paths.curved(start, ahead, to, toward, (), CORE_STRAIGHT_M)
        if cable.get("over"):  # (the bows: raised or lowered where it passes another core)
            controls = _bowed(controls, sorted(cable["over"]), np.array(cable["up"]))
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
    twist_on = cable["place"][4]  # on through the cable along its path, at its place in it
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
        mesh = _mesh_for(obj, name)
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
        elif obj.data != mesh:  # (its mesh was shared: a new one; the solder sees the change by KEY)
            old = obj.data
            obj.data = mesh
            if old is not None and old.users == 0:
                bpy.data.meshes.remove(old)
        obj[KEY] = key
        obj[wire_libraries.COLOUR_ATTRIBUTE] = tint
        obj[FLAT] = int(kind == "flat")  # its pad takes a hand-soldered joint (solder._build_hand)
        obj[PLUG] = int(kind == "plug")  # from a housing's contact: no joint (solder._parts)
        obj["kls_side"] = frame.get("kls_side", "top")
        obj["kls_role"] = solder.CONTACTS if piece == CONDUCTOR else JACKET_ROLE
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
    "Path" the cable's path (wire_paths.ROUTE, bent by hand), "Length" its length."""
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
    wire = components.find(components.WIRE, footprint_id, pad_id, CONDUCTOR)
    key = wire.get(KEY, "") if wire is not None else ""  # the wire's: `_wire` keeps its end item with it
    for index, obj in enumerate(placed):
        wire_paths.hook_along(obj, path, bend["anchor"], (0.0, 0.0, 1.0), 1e3)  # (past its end: at its end)
        obj[KEY] = key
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
    elif bend is not None and bend["owner"] == [footprint_id, pad_id] and not cable:  # (a core's way in: none)
        path, anchor = wire_paths.find(footprint_id, pad_id), bend["anchor"]
    found = wire_libraries.along_item(item.along_key) if item is not None and item.along_key and path else None
    placed = _placed_objects(footprint_id, pad_id, ALONG)
    if found is None:
        for obj in placed:
            bpy.data.objects.remove(obj)
        return
    entry, collection = found
    if any(obj.get(KEY) != item.along_key or obj.get(END_SOURCE) != collection.name for obj in placed) or not placed:
        # (another item, or its library's file saved again: its collection read anew, `_append_collection`)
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
    """A wire's placed objects of a library's (an end item's: END, a cable model's: MODEL, a
    housing's: HOUSING, an along item's: ALONG), in order."""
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
        core = wire_libraries.core_number(obj.get(wire_libraries.CORE))  # (None: none, or not a number, logged)
        if core is not None and 1 <= core <= len(cable["tints"]):
            obj[wire_libraries.COLOUR_ATTRIBUTE] = cable["tints"][core - 1]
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


SHAPED_TYPES = ("MESH", "CURVE", "SURFACE", "META", "FONT")  # what of a library item's collection is placed
# (an end item's, a cable model's, a housing's, an along item's)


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


def _mesh_for(obj, name):
    """The mesh a wire piece is built into: its object's own, emptied, or a new one (no object
    yet, or its mesh shared). Built in place: an object given a new mesh outside an undo step
    (a KiCad edit, a setting), then an undo, crashes Blender 5.1.0."""
    mesh = obj.data if obj is not None and isinstance(obj.data, bpy.types.Mesh) else None
    if mesh is None or mesh.users != 1:
        return bpy.data.meshes.new(name)
    mesh.clear_geometry()
    mesh.materials.clear()
    for layer in list(mesh.uv_layers):
        mesh.uv_layers.remove(layer)
    for attribute in [attribute.name for attribute in mesh.attributes
                      if attribute.name in (wire_paths.AXIS, wire_paths.AXIS_START)]:
        mesh.attributes.remove(mesh.attributes[attribute])
    if mesh.name != name:
        mesh.name = name
    return mesh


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


def _untwisted(lead, choice):
    """A plugged housing's wire's way up (`lead`, `_lead`'s) run on straight `choice`'s
    "untwist" (m) the way it heads at its end: a twisted pair's two side by side from their
    contacts before they come together (`_cable_up`, wire_libraries API 9). Then a split
    pair's wire (`choice`'s "dip": `_dip_up`) moves "by" (its frame, m) over "over" (m on)
    in a smooth S, heading the same way again at its end. Without them, as is."""
    run, dip = choice.get("untwist", 0.0), choice.get("dip")
    if run <= 0.0 and dip is None:
        return lead
    way = lead["tangents"][-1] / np.linalg.norm(lead["tangents"][-1])
    if run > 0.0:
        lead = {**lead, "points": np.vstack((lead["points"], lead["points"][-1] + way * run)),
                "tangents": np.vstack((lead["tangents"], way)), "length": lead["length"] + run}
    if dip is None:
        return lead
    u = np.arange(1, DIP_STEPS + 1) / DIP_STEPS
    step, slope, _ = _smooth(u)
    by, over = np.array(dip["by"], dtype=float), dip["over"]
    points = lead["points"][-1] + np.outer(u * over, way) + np.outer(step, by)
    tangents = way * over + np.outer(slope, by)
    tangents /= np.linalg.norm(tangents, axis=1)[:, None]
    along = float(np.linalg.norm(np.diff(np.vstack((lead["points"][-1:], points)), axis=0), axis=1).sum())
    return {**lead, "points": np.vstack((lead["points"], points)), "tangents": np.vstack((lead["tangents"], tangents)),
            "length": lead["length"] + along}


def _lead(shape, choice):
    """A wire's way up to its straight, in its footprint's frame (metres; z from the part
    side's face, away from the board), as Direction turns it (`choice`'s "direction").

    A through wire: its route (`_route`) from the pad, heading for KiCad's +Y (the frame's
    -Y); turned, a plain one turns about its hole's axis. A plugged housing's: its way up out
    of the housing (`_plug_route`), turned about its contact's axis; an aimed housing's, out
    along its contact's way (`_aimed_lead`). A flat wire: its stripped end lying
    along the pad on a film of solder, from FLAT_TIP of the pad's length short of its far end
    (along the frame's Y) to its near end, then up the ramp (`_ramp`) to lie on the board.
    A strain relief's way is fixed by its holes, a flat wire's by its pad: turned, each runs
    on in a level bend of BEND_TIMES_OD its outside.

    {"points", "tangents" (unit), "strip": the index where the jacket starts, "length": how
    long it is as Length counts it (a through wire from the board's face, a flat wire from
    its pad's near end, a housing's from where it leaves the housing), "heading": the 4x4 matrix (numpy) taking the frame its straight runs
    along -Y in (where it runs at Direction 0) into the footprint's}. A housing's twisted pair's
    wire runs on straight past its end, a split pair's then over or under (`_untwisted`)."""
    if shape[0] == "plug" and len(shape) > 6:  # (its contact's way given: wire_libraries API 7)
        return _untwisted(_aimed_lead(shape, choice), choice)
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
        return _untwisted({"points": points, "tangents": tangents, "strip": strip, "length": length,
                           "heading": heading}, choice)
    radius = BEND_TIMES_OD * outside  # on the level: round a centre beside the way it heads (-Y)
    count = max(1, math.ceil(BEND_STEPS * abs(angle) / (0.5 * math.pi)))
    centre = points[-1, :2] + (math.copysign(radius, angle), 0.0)
    bend = [_moved(_turn(angle * step / count, centre), points[-1:], np.array(((0.0, -1.0, 0.0),)))
            for step in range(1, count + 1)]
    points = np.vstack((points, *(moved for moved, _ in bend)))
    tangents = np.vstack((tangents, *(onward for _, onward in bend)))
    return _untwisted({"points": points, "tangents": tangents, "strip": strip, "length": length + radius * abs(angle),
                       "heading": _turn(angle, points[-1])}, choice)


def _centre_line(shape, choice):
    """A wire's centre line in its footprint's frame: its way up to its straight (`_lead`),
    then straight on (where Direction heads it) or a twisted pair's way (`choice`'s "pair":
    `_pair_tail`), `choice`'s "length" in all as Length counts it (a wire shorter than its
    way keeps it and ends in a MIN_RUN_M straight). (points, unit tangents (a pair's: not
    unit), the index where the jacket starts)."""
    lead = _lead(shape, choice)
    heading, remaining = lead["heading"], choice["length"] - lead["length"]
    end = np.linalg.solve(heading, np.append(lead["points"][-1], 1.0))[:3]  # in the straight's own frame
    if choice.get("pair") is None:
        tail, onward = (end - (0.0, max(remaining, MIN_RUN_M), 0.0))[None], np.array(((0.0, -1.0, 0.0),))
    else:
        tail, onward = _pair_tail(choice["pair"], end, remaining)
    tail, onward = _moved(heading, tail, onward)
    return np.vstack((lead["points"], tail)), np.vstack((lead["tangents"], onward)), lead["strip"]


def _joined(start, ahead, end, onward, count):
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


def _plug_route(top, into, outside, sunk):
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


def _plug_length(outside, turn=0.5 * math.pi):
    """How long a plugged housing's wire's way up (`_plug_route`) is, from where it leaves the
    housing (m); an aimed housing's (`_aimed_lead`), its bend `turn` (radians) round."""
    return RISE_M + turn * BEND_TIMES_OD * outside


def _rotation(axis, angle):
    """A turn by `angle` (radians, right-handed) about unit `axis`: a 3x3 matrix (numpy)."""
    x, y, z = (float(value) for value in axis)
    cross = np.array(((0.0, -z, y), (z, 0.0, -x), (-y, x, 0.0)))
    return (math.cos(angle) * np.identity(3) + math.sin(angle) * cross
            + (1.0 - math.cos(angle)) * np.outer(axis, axis))


def _stripped(at, ahead, into, sunk, step):
    """An aimed contact's stripped end (`_aimed_lead`): from its conductor's tip `into` past where
    its jacket starts, `sunk` back from its attach point `at` against `ahead`, to there. Straight;
    or with `step` (down, along (m), its attach Empty's +Z; wire_libraries API 10) a smooth S
    from where its jacket starts, `down` against that +Z (squared to `ahead`) over `along` of its
    way, then on at that level to its tip. (points, unit tangents heading `ahead`), tip first."""
    start, into = at - ahead * sunk, max(into, 1e-4)
    if not step:
        return np.array((start - ahead * into, start)), np.tile(ahead, (2, 1))
    down, along, *up = step
    up = np.array(up, dtype=float)
    up -= ahead * float(up @ ahead)
    up /= max(float(np.linalg.norm(up)), 1e-12)
    along = min(along, into)
    s = np.linspace(1.0, 0.0, STEP_STEPS + 1)[:, None]  # (1 where the S ends, tip side; 0 where the jacket starts)
    points = start - ahead * (along * s) - up * (down * (3 * s ** 2 - 2 * s ** 3))
    tangents = ahead * along + up * (down * (6 * s - 6 * s ** 2))
    if into > along + 1e-9:  # on at that level to its tip
        points = np.vstack((start - ahead * into - up * down, points))
        tangents = np.vstack((ahead, tangents))
    return points, tangents / np.linalg.norm(tangents, axis=1)[:, None]


def _aimed_lead(shape, choice):
    """`_lead` for an aimed housing's wire (wire_libraries API 7; `shape`: "plug", its attach
    point, how far its conductor runs on past its jacket, its jacket down in the housing, its
    attach Empty's +Y, then its conductor's step if it has one (API 10: down, along, the Empty's
    +Z)): from its conductor's tip in the housing (`_stripped`), out along that way. Into its
    cable through the housing's mouth (`choice`'s "mouth"), no more: `_cable_up` takes it on
    into its core's place there (no rise, no bend, Direction not used; Length 0 here). Else
    RISE_M on that way, then a bend of BEND_TIMES_OD x its outside to run level where
    Direction heads it (none when it already does)."""
    _, px, py, pz, into, sunk, *rest = shape
    at, ahead = np.array((px, py, pz)), np.array(rest[:3], dtype=float)
    ahead /= np.linalg.norm(ahead)
    if choice.get("mouth"):  # (its heading: -Y its way on, +Z as near the footprint's up as it can be)
        sunk = max(sunk, 1e-4)  # (the jacket two points at least)
        stripped, onward = _stripped(at, ahead, into, sunk, rest[3:])
        points = np.vstack((stripped, at))
        up = np.array((0.0, 0.0, 1.0)) if abs(ahead[2]) < 0.99 else np.array((0.0, 1.0, 0.0))
        up -= ahead * float(up @ ahead)
        up /= np.linalg.norm(up)
        heading = np.identity(4)
        heading[:3, 0], heading[:3, 1], heading[:3, 2], heading[:3, 3] = np.cross(-ahead, up), -ahead, up, at
        return {"points": points, "tangents": np.vstack((onward, ahead)), "strip": len(stripped) - 1,
                "length": 0.0, "heading": heading}
    stripped, onward = _stripped(at, ahead, into, sunk, rest[3:])
    points = [*stripped, *((at,) if sunk > 1e-9 else ()), at + ahead * RISE_M]
    tangents = [*onward, *([ahead] * (len(points) - len(stripped)))]
    strip = len(stripped) - 1
    angle, radius = choice.get("direction", 0.0), BEND_TIMES_OD * choice["outside"]
    onward = np.array((math.sin(angle), -math.cos(angle), 0.0))
    turn = math.acos(min(max(float(ahead @ onward), -1.0), 1.0))
    if turn > 1e-6:  # round a centre beside its way, towards where Direction heads
        axis = np.cross(ahead, onward)
        if np.linalg.norm(axis) < 1e-9:  # (heading straight back: a level turn)
            axis = np.array((0.0, 0.0, 1.0))
        axis /= np.linalg.norm(axis)
        rise = points[-1]
        centre = rise + radius * np.cross(axis, ahead)
        count = max(1, math.ceil(BEND_STEPS * turn / (0.5 * math.pi)))
        for step in range(1, count + 1):
            rotation = _rotation(axis, turn * step / count)
            points.append(centre + rotation @ (rise - centre))
            tangents.append(rotation @ ahead)
    points = np.array(points)
    return {"points": points, "tangents": np.array(tangents), "strip": strip,
            "length": _plug_length(choice["outside"], turn), "heading": _turn(angle, points[-1])}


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
    tube's inside radius (a jacket round its conductor: its ends are rings, the conductor
    showing inside)."""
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
        for obj in wire:  # (cut away but shown again since: a path, which every update shows, wire_paths.ensure_shape)
            if bool(obj.get(CUT_AWAY)) != removed or (removed and not obj.hide_render):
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
    metal."""
    jacket = key.startswith("wire:jacket:")
    materials.set_surface(material, board.color_mode == "REALISTIC", 0.0 if jacket else 1.0,
                          JACKET_ROUGHNESS if jacket else COPPER_ROUGHNESS if key == BARE_KEY else TIN_ROUGHNESS)


def _material(key, name, colour):
    """A wire material of this board (board.materials, so X-ray takes it; the cut plane
    leaves it out: cut.materials), on the steady stage (focus.make_steady), made once and
    painted for the colour mode now."""
    material = board.materials.get(key)
    if material is None:
        material = materials.make(name, colour)
        board.materials[key] = material
    focus.make_steady(material)  # X-ray, and Transparent jackets for a jacket; never the cut (focus.WHOLE)
    materials.paint(material, colour)
    _surface(key, material)
    return material


LOOK_PREFIX = "wire:look:"  # board.materials: a look's material (X-ray takes it, the cut leaves it out)


def _drop_unused_ends():
    """Library items' collections (wire_libraries.END: an end item's, a cable's, an along
    item's, a housing's) no placed object on any board comes from any more go, with what of
    theirs nothing else uses: an item changed, its library gone, its file read anew."""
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
