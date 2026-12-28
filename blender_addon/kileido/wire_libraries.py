"""Wire libraries: looks made in Blender for wires (wires.py), given by other add-ons or kept
in My wires. Separate from part libraries (parts.py): a wire's look has no footprint, is
picked per wire, and never takes the place of a footprint's model.

A library is a .blend of materials, with an index: a text datablock "kls_wire_index" of JSON

    {"looks": [{"name": "PVC matte", "material": "PVC matte", "for": "jacket"},
               {"name": "Silver plated", "material": "Ag plated", "for": "conductor"}]}

naming each look, the material in the file that draws it ("material", optional: the look's
name), and what it is for ("for", optional: "jacket"): a wire's "jacket", or its
"conductor". A .blend without an index offers each of its materials as a jacket look of its
name. My wires is a folder: each .blend in it is such a library. Its index lists looks, end
items, cables, along items and housings (below); an item's "collection" is optional
everywhere: the item's name.

A library may also give end items (API_VERSION 2): a model on a wire's far end (a ferrule,
a crimp terminal, a plug), listed in the index under "ends":

    {"ends": [{"name": "Ferrule 0.5 mm2", "collection": "Ferrule_0p5",
               "strip": 8.0, "jacket": 0.5, "conductor": [0.6, 1.0]}]}

"collection": the collection in the file holding the item's objects, modelled with the
wire coming in along -Y and meeting the item at the collection's origin, the item lying
along +Y (Y: the wire's way on, X and Z round it). "strip" (mm, 0 without): how far the
bare conductor runs on into the item past the origin. "jacket" (mm, 0 without): where the
jacket stops, along the wire from the origin (below 0: short of it). "conductor" (mm,
optional): the conductor diameters the item takes, [smallest, largest]. The wire's Length
then runs to the item's origin. An object's role (kls_role) "case" or "cover" fades with
Transparent jackets (the Wires tab); the rest stays as it is.

And cables (API_VERSION 3): a cable model the board's wires connect into, listed under
"cables":

    {"cables": [{"name": "2-core 0.5 mm2 PVC", "collection": "Cable_2C_0p5", "cores": 2,
                 "conductor": 0.9, "outside": 2.1, "length": 150.0}]}

"collection": the model, its objects placed together, its +Y the cable's way on (away from
the board), its +Z up from the board (KiLeidoscope turns it about its +Y so each core's
attach point lies on its wire's side, no wires crossing: a cable whose cores lie side by
side may show upside down). In it, an Empty for each core with the custom property
ATTACH ("kls_wire_attach") its number (1, 2, ...): where that core's board wire comes in,
along the Empty's -Y. Since API_VERSION 6 the board wires are the cable's cores: each runs on
through the cable along its Path, one tube end to end, at its attach point's place across the
cable (a twisted pair's two round their middle at their "lay"), to just short of its far end:
put the attach points at the mouth, and give the model no cores of its own (a sheath, a
ribbon's web, print). Give a sheath the role (kls_role) "jacket": X-ray and Transparent
jackets then fade it as they fade the wires' jackets (a drain, of another role, stays while a
plugged housing's part is selected). KiLeidoscope sets on the placed objects, for a material
or Geometry Nodes to read:
- CORE ("kls_wire_core") objects: their core's wire's colour, the object attribute
  COLOUR_ATTRIBUTE (linear RGBA): the core's insulation takes the board wire's colour (API
  3's own cores, drawn by the model; kept for older models: since API 6 the board wires are
  the cores);
- a Geometry Nodes modifier input named "Length" (any object): the cable's length (m), so
  the model draws its own length;
- a Geometry Nodes modifier input named "Path" (an Object, API_VERSION 4; always set): the
  cable's way as a curve the user shapes, from the mouth (the model's origin) on, its start
  heading +Y; the model draws along it (read it in the object's own space: Object Info,
  Relative).
"cores" (optional, 2 without): how many wires it takes: a footprint's, in their pads' order
(core 1 the first), then those of footprints joining it (the Wires tab's Cable: Join J7's
cable); "conductor", "outside" (mm): the board wires' conductor and insulation, matching the
model's cores; "length" (mm, optional, 150 without): the cable's length to start with;
"colours" (optional): each core's colour, a name ("white", "orange", ...) or "#rrggbb", or
two striped ("white/orange": white with an orange stripe), which its board wire takes unless
the user or a KiCad field gives it one; "pairs" (optional): [{"cores": [1, 2], "lay": 15.0},
...], cores twisted in pairs (lay: mm a turn), whose board wires twist round each other on
their way into it; "looks" (optional, API_VERSION 11): each core's jacket look, the name of a
look in the same library's "looks" (or null: none), which its board wire takes unless its Look
is set in the Wires tab (a coax's clear dielectric, say).

And along items (API_VERSION 4): a model that sits along a wire's or cable's way (a ferrite
sleeve, a cable tie), listed under "along":

    {"along": [{"name": "Ferrite sleeve 13 mm", "collection": "Ferrite_sleeve_13",
                "fits": [4.5, 6.5]}]}

"collection": its objects, modelled with the wire or cable running along +Y through the
collection's origin, the item round it, its +Z up; KiLeidoscope places them where the way
reaches the distance set (Along at), turned with it: on a wire's own path (a twisted pair's,
on its first wire), or a cable's (on its first core), not on a cable core's way in. "fits"
(mm, optional): the outsides of the wire or cable it takes, informational: not checked. A
"case" or "cover" role fades with Transparent jackets.

And housings (API_VERSION 5): a board-end item, plugged onto a board connector (a crimp
housing on a pin header), the wires starting from its contacts instead of soldered into
pads, listed under "housings":

    {"housings": [{"name": "2.54 mm 3-way socket", "collection": "Housing_1x03",
                   "mates": ["PinHeader_1x03_P2.54mm_Vertical"], "conductor": 0.48,
                   "outside": 0.99, "jacket": 3.5, "strip": 2.5, "cable": "3-way bonded ribbon"}]}

"collection": modelled in the footprint's own frame, as a part's model: KiCad's footprint
origin at the collection's origin, X along KiCad's X, Y against KiCad's Y, Z up from the
board's face, the housing where it sits once plugged on. In it, an Empty for each contact
with ATTACH the pad's number as KiCad has it (1, 2 or "A1"): where that pad's wire leaves the
housing, straight up (along the footprint's +Z); a pad without one gets no wire. Its wires
take a cable's cores in their pads' order, a number in a pad's name counted as a number (1,
2, ..., 10; A1, A2, ..., A12, B1, ...). "mates": the footprints it
plugs onto, by name (as parts match: the library part of KiCad's id dropped). "conductor",
"outside" (mm): its wires'. "jacket" (mm, 0 without): the jacket's way on down into the
housing below the attach point; "strip" (mm): the bare conductor's on from there into the
contact. "cable" (optional): a cable of the same library the wires run into once plugged (the
user can change it). The Wires tab offers it on a clicked footprint it mates with (Plug in);
a "case" or "cover" role fades with Transparent jackets.

Since API_VERSION 7 a housing may aim its contacts and mark where its cable starts:
- "aimed": true (optional, in its entry): each wire leaves its contact along its attach
  Empty's +Y instead of straight up ("jacket" and "strip" then run the other way, back into
  the housing), on 1.5 mm that way, then bends (3 times its outside round) to run along the
  board where its Direction heads it; Direction starts as the way the Empty's +Y heads along
  the board. Without it, attach Empties are read as before: their turn not used.
- an Empty with MOUTH ("kls_wire_mouth", any value): its cable's mouth, the Empty's +Y the
  cable's way on, its +Z up; the housing is then aimed too. Plugged on with a cable (its own
  or one the user picks), the cable's model sits on the mouth as it is (not turned), its path
  starting there heading its +Y (a path dragged off it is put back on it), and each wire runs
  from its contact straight on into its core's place in the cable at the mouth (its attach
  point there), on through the cable as before: no rise, no bend, its Direction and Length
  not used. Without a cable: as an aimed housing's.

Since API_VERSION 8:
- X-ray opens a plugged housing with its part: while the part it is plugged onto is selected,
  its objects stay as they are, all but those whose role is "case" or "cover" (which fade
  with the rest), as a selected library part's insides do: its contacts, a paddle card, its
  solder; and its wires' conductors (their jackets fade), and its cable model's objects whose
  role is not "case", "cover" or "jacket" (a drain). Transparent jackets fades its case and
  cover as before.
- a cable entry may give each core its own size: "sizes" (optional) [[conductor, outside],
  ...] (mm), in core order: the board wire that is core n takes the n-th (a core past the list,
  "conductor" and "outside"), as a USB cable's power cores are thicker than its data pair's.
  Without it, every core takes "conductor" and "outside".
- since API_VERSION 12 a cable entry may give its cores' conductors' "finish" (optional):
  "bare" (bare copper) or "tinned"; its board wires take it, as they take its sizes (the Wires
  column shows it, not to be changed). Without it: each wire's own Finish (Tinned to start).

Since API_VERSION 9 a housing entry may give "untwist" (mm, optional, 0 without): plugged on
with a cable that twists its wires in pairs ("pairs"), each pair's two wires first run straight
on from their contacts this far, untwisted, side by side at their contacts' own spacing (the
flat row of wires through an RJ45 plug's clear body); only then do they come together and
twist, easing in from there, the twist's turn starting as they lie. Counted from the contacts,
along each wire's way out (a housing whose wires rise and bend first: those count too); it ends
short of where the pair's cores join the cable by at least the room they need to come together
there (4.4 times their outside, more when they move far) and half their lay to turn into their
places, cut back to that when longer. Wires not in a pair, and 0: as before. Also since
API_VERSION 9, a split pair dips: a pair whose two wires lie either side of other wires
(T568B's 3 and 6 round 4 and 5), with or without "untwist", first moves over or under those,
side by side as its two lie, in a smooth S (under when its cores lie lower in the cable than
theirs, else over), as deep as clears them as they go on; only then do its two come together.
Its run is cut back further where that S needs the room.

Since API_VERSION 10 a housing's attach Empty may give its own wire's end, for a contact whose
wire ends unlike the others' (a coax among plain wires, its shield soldered further back):
STRIP ("kls_wire_strip", mm) and JACKET ("kls_wire_jacket", mm), its "strip" and "jacket"
instead of the entry's; and on an aimed housing's, STEP ("kls_wire_step", [down, along] mm):
from where its jacket ends, its bare conductor steps `down` (along the Empty's -Z, its +Y's
square; negative: up) over `along` of its way, in a smooth S, then runs on to its tip at that
level ("strip" counts along its way, the step's included). Without them: the entry's, straight.

Another add-on reaches this module without knowing how KiLeidoscope was loaded:

    import sys
    wires = sys.modules.get("kileidoscope_wires")  # None: KiLeidoscope isn't running
    if wires is not None and wires.API_VERSION >= 6:  # (6: a cable's board wires are its cores)
        wires.add_library("My cables", "C:/.../my_cables.blend")

For other add-ons, public and kept stable: `add_library`, `has_library`, `remove_library`,
`refresh_all`, INDEX, COLOUR_ATTRIBUTE, UV_MAP, ATTACH, CORE, MOUTH, STRIP, JACKET, STEP and
API_VERSION, and the index's keys above (API_VERSION 1: looks; 2: ends; 3: cables; 4: a cable's
Path, along items; 5: housings; 6: a cable's cores are its board wires, run on through it; 7: a
housing's ATTACH as text, "aimed", MOUTH; 8: a plugged housing's insides kept by X-ray, a cable's
"sizes"; 9: a housing's "untwist", a split pair's dip; 10: a contact's STRIP, JACKET, STEP; 11: a
cable's "looks"; 12: a cable's "finish").
Versions add: what is here stays, and API_VERSION
counts what was added; but for 6, which changed what a cable model should hold: no cores of its
own (before, its CORE objects drew them; the board wires ended at its attach points).
"""

import json
import os
import re
import sys
from pathlib import Path

import bpy

from . import focus, nodes, settings, state

API_VERSION = 12  # 1: looks; 2: ends; 3: cables; 4: Path, along items; 5: housings; 6: cores run through;
#                  7: a housing's text pad numbers, aimed contacts, its cable's mouth; 8: a plugged
#                  housing's insides kept by X-ray, a cable's "sizes"; 9: a housing's "untwist", a
#                  split pair's dip; 10: a contact's own strip, jacket and step; 11: a cable
#                  core's own look; 12: a cable's conductors' finish
MODULE_ALIAS = "kileidoscope_wires"  # the name other add-ons look this module up by
INDEX = "kls_wire_index"  # a library .blend's index: a text datablock of JSON
COLOUR_ATTRIBUTE = "kls_wire_colour"  # on a wire's objects: its jacket colour (linear RGBA), for a look to read
UV_MAP = "kls_wire"  # on a jacket's mesh: U round it (0 to 1), V along it (m)
KINDS = ("jacket", "conductor")
MY_WIRES = "My wires"
MY_KEY = "my"
SEPARATOR = "|"  # a look's key: "<library key>|<look name>"
_FILE_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

_added = {}  # name -> {"name", "blend"}: the libraries add-ons gave, in order
_indexes = {}  # .blend path -> (modified, {"looks", "ends", "cables", "along", "housings": [entries]})
END = "kls_wire_end"  # on a library item's collection appended into this file (an end item's, a cable's, an
#                       along item's, a housing's): its key
KIND = "kls_wire_end_kind"  # on such a collection: its index list ("ends", "cables", "along", "housings")
LOOK_FOR = "kls_wire_look_for"  # on a look's material appended into this file: what it is for ("jacket", ...)
ATTACH = "kls_wire_attach"  # on a cable model's Empty: the core whose board wire joins it there (1, 2, ...);
#                              on a housing's: the pad whose wire leaves it there (its number as KiCad has it)
CORE = "kls_wire_core"  # on a cable model's object: the core whose wire's colour it takes (API 3's own cores;
#                         kept for older models: since API 6 the board wires are the cores)
MOUTH = "kls_wire_mouth"  # on a housing's Empty: where its cable starts (+Y the cable's way on, +Z up)
STRIP = "kls_wire_strip"  # on a housing's attach Empty (API 10): its wire's "strip" (mm), instead of the entry's
JACKET = "kls_wire_jacket"  # on a housing's attach Empty (API 10): its wire's "jacket" (mm), instead of the entry's
STEP = "kls_wire_step"  # on an aimed housing's attach Empty (API 10): [down, along] (mm), its bare conductor's step
FINISHES = ("tinned", "bare")  # a cable's cores' conductors its "finish" may give (API 12)
MM = 1e-3
_problems = {}  # library key -> what is wrong with it: listing()'s "problem"


# --- For other add-ons --------------------------------------------------------------------

def add_library(name, blend):
    """Offer a library: a .blend of wire looks (or a folder of them), under `name`: its looks
    join every wire's Look lists. Adding a name again replaces it."""
    _added[str(name)] = {"name": str(name), "blend": str(blend)}
    refresh_all()


def has_library(name):
    """True while a library given with `add_library` under this name is offered."""
    return str(name) in _added


def remove_library(name):
    """Take back a library given with `add_library`: wires with one of its looks are drawn
    plain until it comes back."""
    if _added.pop(str(name), None) is not None:
        refresh_all()


def refresh_all():
    """Draw every board's wires again (a library came, went, or its file changed)."""
    from . import wires  # wires imports this module
    for _slot in state.each_loaded():
        wires.refresh()


def install():
    """At register: other add-ons find this module by MODULE_ALIAS, and those loaded already
    offer their libraries now (offers.ask: a render without a window runs no timers)."""
    from . import offers
    sys.modules[MODULE_ALIAS] = sys.modules[__name__]
    offers.ask(MODULE_ALIAS)


def uninstall():
    if sys.modules.get(MODULE_ALIAS) is sys.modules[__name__]:
        del sys.modules[MODULE_ALIAS]
    _added.clear()


# --- The libraries -------------------------------------------------------------------------

def my_wires_folder():
    """The user's own wire looks: a folder of .blend files. Until one is chosen,
    "KiLeidoscope/My wires" in the user's Documents (their home folder without one), beside
    My parts."""
    chosen = settings.read().get("my_wires")
    if chosen:
        return Path(chosen)
    documents = Path.home() / "Documents"
    return (documents if documents.is_dir() else Path.home()) / "KiLeidoscope" / MY_WIRES


def set_my_wires_folder(folder):
    settings.put(my_wires=str(folder))
    refresh_all()


def listing():
    """The libraries, My wires first: [{"key", "name", "path", "kind": "my" | "addon",
    "problem"}]. Reads no library file."""
    rows = [{"key": MY_KEY, "name": MY_WIRES, "path": str(my_wires_folder()), "kind": "my"}]
    for name, offer in _added.items():
        rows.append({"key": f"addon:{name}", "name": name, "path": offer["blend"], "kind": "addon"})
    for row in rows:
        row["problem"] = _problems.get(row["key"], "")
    return rows


def _blends(path):
    """The .blend files a library's path holds: itself, or a folder's, by name."""
    path = Path(path)
    if path.is_dir():
        return sorted(str(file) for file in path.glob("*.blend") if file.is_file())
    return [str(path)] if path.is_file() else []


def _read_index(blend):
    """A library .blend's {"looks": [{"name", "material", "for"}], "ends": [{"name",
    "collection", "strip" (m), "jacket" (m), "conductor": (smallest, largest) (m) or None}],
    "cables", "along", "housings": [their entries, `_cable_entry`'s, `_along_entry`'s,
    `_housing_entry`'s]}, read once per saved version of it. Without an index, each of its
    materials is a jacket look of its name, and it has nothing else."""
    modified = os.stat(blend).st_mtime_ns
    cached = _indexes.get(blend)
    if cached is not None and cached[0] == modified:
        return cached[1]
    found = None
    with bpy.data.libraries.load(blend, link=False) as (source, target):
        materials, collections = list(source.materials), list(source.collections)
        if INDEX in source.texts:
            target.texts = [INDEX]
    for text in target.texts:
        if text is None:
            continue
        try:
            found = json.loads(text.as_string())
        except ValueError as error:
            state.log(f"wire library {blend}: its {INDEX} is not JSON ({error}); its materials offered as jackets")
        bpy.data.texts.remove(text)
    if isinstance(found, dict):
        looks = []
        for entry in found.get("looks", ()) if isinstance(found.get("looks"), list) else ():
            if not isinstance(entry, dict):
                continue
            name, kind = entry.get("name"), entry.get("for", "jacket")
            material = entry.get("material", name)
            if isinstance(name, str) and name and isinstance(material, str) and material in materials and kind in KINDS:
                looks.append({"name": name, "material": material, "for": kind})
            else:
                state.log(f"wire library {blend}: look {entry!r} passed over (no such material, or not for "
                          f"{' or '.join(KINDS)})")
    else:
        looks = [{"name": material, "material": material, "for": "jacket"} for material in materials]
    ends = []
    for entry in found.get("ends", ()) if isinstance(found, dict) and isinstance(found.get("ends"), list) else ():
        end = _end_entry(entry, collections)
        if end is None:
            state.log(f"wire library {blend}: end {entry!r} passed over (no such collection, or a value not a number)")
        else:
            ends.append(end)
    cables = []
    for entry in found.get("cables", ()) if isinstance(found, dict) and isinstance(found.get("cables"), list) else ():
        cable = _cable_entry(entry, collections)
        if cable is None:
            state.log(f"wire library {blend}: cable {entry!r} passed over (no such collection, or a size not a "
                      f"number)")
        else:
            cables.append(cable)
    along = []
    for entry in found.get("along", ()) if isinstance(found, dict) and isinstance(found.get("along"), list) else ():
        item = _along_entry(entry, collections)
        if item is None:
            state.log(f"wire library {blend}: along item {entry!r} passed over (no such collection, or a size not "
                      f"a number)")
        else:
            along.append(item)
    housings = []
    for entry in found.get("housings", ()) if isinstance(found, dict) and isinstance(found.get("housings"), list) \
            else ():
        item = _housing_entry(entry, collections)
        if item is None:
            state.log(f"wire library {blend}: housing {entry!r} passed over (no such collection, no footprint it "
                      f"mates with, or a size not a number)")
        else:
            housings.append(item)
    _indexes[blend] = (modified, {"looks": looks, "ends": ends, "cables": cables, "along": along,
                                  "housings": housings})
    return _indexes[blend][1]


def _cable_entry(entry, collections):
    """An index's cable entry as KiLeidoscope keeps it (lengths in metres), or None."""
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
        return None
    collection = entry.get("collection", entry["name"])
    try:
        cores = int(entry.get("cores", 2))
        conductor, outside = float(entry["conductor"]) * MM, float(entry["outside"]) * MM
        length = float(entry.get("length", 150.0)) * MM
    except (TypeError, ValueError, KeyError):
        return None
    if not isinstance(collection, str) or collection not in collections or cores < 1 or not 0 < conductor < outside \
            or length <= 0:
        return None
    colours = entry.get("colours")
    colours = [str(colour) for colour in colours] if isinstance(colours, list) else []
    pairs = []
    for pair in entry.get("pairs", ()) if isinstance(entry.get("pairs"), list) else ():
        try:
            one, two = (int(core) for core in pair["cores"])
            lay = float(pair["lay"]) * MM
        except (TypeError, ValueError, KeyError):
            continue
        if 1 <= one <= cores and 1 <= two <= cores and one != two and lay > 0:
            pairs.append(((one, two), 1.0 / lay))
    sizes = [(conductor, outside)] * cores  # each core's (API_VERSION 8: "sizes"; past the list, the cable's)
    given = entry.get("sizes")
    if given is not None:
        if not isinstance(given, list):
            return None
        for core, size in enumerate(given[:cores]):
            try:
                one, two = float(size[0]) * MM, float(size[1]) * MM
            except (TypeError, ValueError, KeyError, IndexError):
                return None
            if not 0 < one < two:
                return None
            sizes[core] = (one, two)
    looks = entry.get("looks")  # (API_VERSION 11: each core's jacket look, a look of this library, or none)
    looks = [str(look) if isinstance(look, str) and look else None for look in looks] if isinstance(looks, list) else []
    finish = str(entry.get("finish", "")).strip().lower()  # (API_VERSION 12: its cores' conductors, or none)
    return {"name": entry["name"], "collection": collection, "cores": cores, "conductor": conductor,
            "outside": outside, "length": length, "colours": colours, "pairs": pairs, "sizes": sizes,
            "looks": looks, "finish": finish if finish in FINISHES else None}


def _housing_entry(entry, collections):
    """An index's housing entry as KiLeidoscope keeps it (lengths in metres), or None."""
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
        return None
    collection = entry.get("collection", entry["name"])
    mates = entry.get("mates")
    mates = [str(name).rpartition(":")[2] for name in mates if str(name)] if isinstance(mates, list) else []
    if not isinstance(collection, str) or collection not in collections or not mates:
        return None
    try:
        conductor, outside = float(entry["conductor"]) * MM, float(entry["outside"]) * MM
        strip = max(float(entry.get("strip", 0.0)) * MM, 0.0)
        jacket = max(float(entry.get("jacket", 0.0)) * MM, 0.0)
        untwist = max(float(entry.get("untwist", 0.0)) * MM, 0.0)  # (API_VERSION 9)
    except (TypeError, ValueError, KeyError):
        return None
    if not 0 < conductor < outside:
        return None
    cable = entry.get("cable")
    return {"name": entry["name"], "collection": collection, "mates": mates, "conductor": conductor,
            "outside": outside, "strip": strip, "jacket": jacket,
            "cable": cable if isinstance(cable, str) and cable else None, "aimed": entry.get("aimed") is True,
            "untwist": untwist}


def _along_entry(entry, collections):
    """An index's along entry as KiLeidoscope keeps it (lengths in metres), or None."""
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
        return None
    collection = entry.get("collection", entry["name"])
    if not isinstance(collection, str) or collection not in collections:
        return None
    try:
        fits = entry.get("fits")
        fits = None if fits is None else (float(fits[0]) * MM, float(fits[1]) * MM)
    except (TypeError, ValueError, IndexError, KeyError):  # (KeyError: a dict given)
        return None
    return {"name": entry["name"], "collection": collection, "fits": fits}


def _end_entry(entry, collections):
    """An index's end entry as KiLeidoscope keeps it (lengths in metres), or None."""
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    collection = entry.get("collection", name)
    if not (isinstance(name, str) and name and isinstance(collection, str) and collection in collections):
        return None
    try:
        strip, jacket = float(entry.get("strip", 0.0)) * MM, float(entry.get("jacket", 0.0)) * MM
        fits = entry.get("conductor")
        fits = None if fits is None else (float(fits[0]) * MM, float(fits[1]) * MM)
    except (TypeError, ValueError, IndexError, KeyError):  # (KeyError: a dict given)
        return None
    return {"name": name, "collection": collection, "strip": max(strip, 0.0), "jacket": jacket, "conductor": fits}


def looks(kind):
    """Every library's looks for a wire's `kind` ("jacket" or "conductor"), My wires first:
    [(key, name, library name)]. A library that cannot be read is passed over (its problem
    in listing()'s "problem")."""
    found = []
    for row in listing():
        try:
            for blend in _blends(row["path"]):
                for look in _read_index(blend)["looks"]:
                    if look["for"] == kind:
                        found.append((SEPARATOR.join((row["key"], look["name"])), look["name"], row["name"]))
            _problems.pop(row["key"], None)
        except (OSError, RuntimeError) as error:
            _problems[row["key"]] = f"Cannot be read: {error}"
    return found


def _find(key, kind="looks", look_for=None):
    """A look's, an end item's, a cable's, an along item's or a housing's (.blend, its index
    entry) by its key (`kind`: its index list), or None (its library, or it, gone). A look
    `look_for` "jacket" or "conductor": only one for that (a jacket and a conductor look may
    share a name)."""
    library, _, name = str(key).partition(SEPARATOR)
    row = next((row for row in listing() if row["key"] == library), None)
    if row is None or not name:
        return None
    try:
        for blend in _blends(row["path"]):
            for entry in _read_index(blend)[kind]:
                if entry["name"] == name and (look_for is None or entry.get("for") == look_for):
                    return blend, entry
    except (OSError, RuntimeError):
        return None
    return None


UNKNOWN = object()  # `peek`: its library's index not read yet


def peek(key, kind="looks", look_for=None):
    """`_find`'s index entry from the indexes read already: no file read, nothing appended,
    no ID property written, so a panel's draw may ask. Its entry; None when its library or it
    is gone; UNKNOWN while its library's index was not read yet (the wires' next update reads
    it)."""
    library, _, name = str(key).partition(SEPARATOR)
    row = next((row for row in listing() if row["key"] == library), None)
    if row is None or not name:
        return None
    known = True
    try:
        for blend in _blends(row["path"]):
            cached = _indexes.get(blend)
            if cached is None:
                known = False
                continue
            for entry in cached[1][kind]:
                if entry["name"] == name and (look_for is None or entry.get("for") == look_for):
                    return entry
    except OSError:
        return UNKNOWN
    return None if known else UNKNOWN


def cables():
    """Every library's cables, My wires first: [(key, name, library name, its entry)]."""
    found = []
    for row in listing():
        try:
            for blend in _blends(row["path"]):
                for entry in _read_index(blend)["cables"]:
                    found.append((SEPARATOR.join((row["key"], entry["name"])), entry["name"], row["name"], entry))
            _problems.pop(row["key"], None)
        except (OSError, RuntimeError) as error:
            _problems[row["key"]] = f"Cannot be read: {error}"
    return found


def cable(key):
    """A cable by its key: (its entry, its model's collection appended into this file, as an
    end item's is); None when its library or it is gone."""
    found = _find(key, "cables")
    if found is None:
        return None
    blend, entry = found
    held = _append_collection(blend, entry["collection"], key, "cables")
    return (entry, held) if held is not None else None


def along_items():
    """Every library's along items, My wires first: [(key, name, library name, its entry)]."""
    found = []
    for row in listing():
        try:
            for blend in _blends(row["path"]):
                for entry in _read_index(blend)["along"]:
                    found.append((SEPARATOR.join((row["key"], entry["name"])), entry["name"], row["name"], entry))
            _problems.pop(row["key"], None)
        except (OSError, RuntimeError) as error:
            _problems[row["key"]] = f"Cannot be read: {error}"
    return found


def along_item(key):
    """An along item by its key: (its entry, its collection appended into this file, as an
    end item's is); None when its library or it is gone."""
    found = _find(key, "along")
    if found is None:
        return None
    blend, entry = found
    held = _append_collection(blend, entry["collection"], key, "along")
    return (entry, held) if held is not None else None


def housings(footprint=None):
    """Every library's housings, My wires first: [(key, name, library name, its entry)]; with
    `footprint` (a footprint's name, or KiCad's id for it), those that plug onto it."""
    footprint = None if footprint is None else str(footprint).rpartition(":")[2]
    found = []
    for row in listing():
        try:
            for blend in _blends(row["path"]):
                for entry in _read_index(blend)["housings"]:
                    if footprint is None or footprint in entry["mates"]:
                        found.append((SEPARATOR.join((row["key"], entry["name"])), entry["name"], row["name"], entry))
            _problems.pop(row["key"], None)
        except (OSError, RuntimeError) as error:
            _problems[row["key"]] = f"Cannot be read: {error}"
    return found


def housing(key):
    """A housing by its key: (its entry, its collection appended into this file, as an end
    item's is); None when its library or it is gone."""
    found = _find(key, "housings")
    if found is None:
        return None
    blend, entry = found
    held = _append_collection(blend, entry["collection"], key, "housings")
    return (entry, held) if held is not None else None


def ends():
    """Every library's end items, My wires first: [(key, name, library name, its entry)]."""
    found = []
    for row in listing():
        try:
            for blend in _blends(row["path"]):
                for entry in _read_index(blend)["ends"]:
                    found.append((SEPARATOR.join((row["key"], entry["name"])), entry["name"], row["name"], entry))
            _problems.pop(row["key"], None)
        except (OSError, RuntimeError) as error:
            _problems[row["key"]] = f"Cannot be read: {error}"
    return found


def end(key):
    """An end item by its key: (its entry, its collection appended into this file once: kept
    with a fake user, out of the scene, read again when its library's file was saved again,
    its materials on KiLeidoscope's steady stage); None when its library or it is gone."""
    found = _find(key, "ends")
    if found is None:
        return None
    blend, entry = found
    held = _append_collection(blend, entry["collection"], key, "ends")
    return (entry, held) if held is not None else None


def core_number(value):
    """A cable model's ATTACH or CORE as its core's number (1, 2, ...), or None when it is no
    whole number (text such as "A1", a list)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else None


def _node_materials(group, seen=None):
    """The materials a Geometry Nodes group sets itself: its nodes' material inputs (a Set
    Material node's), its Material nodes', and those of the groups nested in it."""
    seen = set() if seen is None else seen
    if group is None or group.as_pointer() in seen:
        return []
    seen.add(group.as_pointer())
    found = []
    for node in group.nodes:
        if node.type == "GROUP":
            found += _node_materials(node.node_tree, seen)
        held = getattr(node, "material", None)  # (a Material node)
        if isinstance(held, bpy.types.Material):
            found.append(held)
        found += [socket.default_value for socket in node.inputs
                  if socket.type == "MATERIAL" and socket.default_value is not None]
    return found


def _append_collection(blend, name, key, kind):
    """Collection `name` of library `blend`, appended into this file once as `kind`'s item
    `key` (`kind`: its index list, "ends", "cables", "along" or "housings"; END its key, KIND
    its list: a housing and a cable of one name are two; kept with a fake user, out of the
    scene; read again when the file was saved again or the entry names another collection),
    its materials (its objects', their Geometry Nodes' inputs' and what their groups set) on
    KiLeidoscope's steady stage; None when it cannot be read. A cable model's ATTACH or CORE
    that is no core's number is logged here (the wires pass it over)."""
    modified = str(os.stat(blend).st_mtime_ns)
    for held in bpy.data.collections:
        if held.get(END) == key and held.get(KIND) == kind:
            if (held.get("kls_wire_end_blend") == blend and held.get("kls_wire_end_modified") == modified
                    and held.get("kls_wire_end_collection") == name):
                return held
            held[END] = ""  # a file saved again: read anew (this one goes when nothing uses it)
    try:
        with bpy.data.libraries.load(blend, link=False) as (source, target):
            target.collections = [name] if name in source.collections else []
    except (OSError, RuntimeError) as error:
        state.log(f"wire library {blend}: {error}")
        return None
    made = next((held for held in target.collections if held is not None), None)
    if made is None:
        return None
    if made.asset_data is not None:
        made.asset_clear()  # not an asset of this file: its library has it
    made.use_fake_user = True
    made[END], made["kls_wire_end_blend"], made["kls_wire_end_modified"] = key, blend, modified
    made[KIND], made["kls_wire_end_collection"] = kind, name
    for obj in made.all_objects:
        for slot in obj.material_slots:
            focus.make_steady(slot.material)  # X-ray's fade and Transparent jackets; never the cut
        for modifier in obj.modifiers:  # (a Geometry Nodes object's materials: its Material inputs, a sheath's,
            group = modifier.node_group if modifier.type == "NODES" else None  # and those set inside its group)
            for item in group.interface.items_tree if group is not None else ():
                if item.item_type == "SOCKET" and item.in_out == "INPUT" and item.socket_type == "NodeSocketMaterial":
                    focus.make_steady(nodes.modifier_value(modifier, item.identifier))
            for found in _node_materials(group):
                focus.make_steady(found)
        for name_of, number in ((ATTACH, obj.get(ATTACH)), (CORE, obj.get(CORE))) if kind == "cables" else ():
            if number is not None and core_number(number) is None:
                state.log(f"wire library {blend}: cable model {name}: {obj.name}'s {name_of} {number!r} passed over "
                          f"(not a core's number)")
    return made


def material(key, kind=None):
    """A look's material (`kind`: a "jacket" or a "conductor" look; None: either), appended
    into this file once (kept with a fake user; read again when its library's file was saved
    again), with KiLeidoscope's X-ray stage; None when its library or look is gone."""
    found = _find(key, "looks", kind)
    return None if found is None else _append_material(found[0], found[1]["material"], key, found[1]["for"])


def _append_material(blend, name, key, kind):
    """Material `name` of library `blend`, appended into this file once as `kind`'s look
    `key` (LOOK_FOR its kind: a jacket and a conductor look of one name are two; kept with a
    fake user; read again when the file was saved again), on KiLeidoscope's steady stage;
    None when it cannot be read."""
    modified = str(os.stat(blend).st_mtime_ns)
    for held in bpy.data.materials:
        if held.get("kls_wire_look") == key and held.get(LOOK_FOR) == kind:
            if held.get("kls_wire_look_blend") == blend and held.get("kls_wire_look_modified") == modified:
                return held
            held["kls_wire_look"] = ""  # a file saved again: read anew (this one goes when nothing uses it)
    try:
        with bpy.data.libraries.load(blend, link=False) as (source, target):
            target.materials = [name] if name in source.materials else []
    except (OSError, RuntimeError) as error:
        state.log(f"wire library {blend}: {error}")
        return None
    made = next((held for held in target.materials if held is not None), None)
    if made is None:
        return None
    if made.asset_data is not None:
        made.asset_clear()  # not an asset of this file: its library has it
    made.use_fake_user = True
    made["kls_wire_look"], made["kls_wire_look_blend"], made["kls_wire_look_modified"] = key, blend, modified
    made[LOOK_FOR] = kind
    focus.make_steady(made)  # X-ray's fade and Transparent jackets; never the cut (wires have no cross-section)
    return made


def file_stem(name):
    """A look's name as a file's: the characters a file name cannot hold become "_"."""
    return _FILE_UNSAFE.sub("_", name).strip(" .") or "_"


def save_look(source, name, kind="jacket"):
    """Write material `source`, as it is now, to My wires as look `name` for a wire's `kind`
    ("jacket" or "conductor"): "<name>.blend" holding a copy of it without KiLeidoscope's own
    stages, and its index. Saving again replaces that file. Returns the file; OSError when
    it cannot be written. Its key: MY_KEY|name."""
    from . import parts  # its plain copy: KiLeidoscope's stages taken off
    folder = my_wires_folder()
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{file_stem(name)}.blend"
    copy = parts._plain(source)
    copy.name = name
    for key in ("kls_wire_look", "kls_wire_look_blend", "kls_wire_look_modified", LOOK_FOR):
        copy.pop(key, None)
    index = bpy.data.texts.new(INDEX)
    index.write(json.dumps({"looks": [{"name": name, "material": copy.name, "for": kind}]}))
    try:
        bpy.data.libraries.write(str(file), {copy, index}, fake_user=True)
    finally:
        bpy.data.texts.remove(index)
        bpy.data.materials.remove(copy)
    state.log(f"wire look saved to My wires: {file}")
    return file
