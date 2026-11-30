"""Headless Blender checks of wire library housings (wire_libraries.py "housings", wires.py
`plug`): a library's 3-way housing plugged onto J9 (PinHeader_1x03, fitted). A click on J9
offers the housings that mate with it, none on J6 (1x02); plugged on, each of J9's pads gets a
wire from its contact: its conductor down in the contact, its jacket down in the housing
too, up out of its back, then across the pins' row; the housing placed on J9 as modelled,
with the first pad's wire; each wire its own colour, a cable's core with it; no solder for these wires (the header's own joints stay); a click on the housing picks
J9's pad 1. A housing naming its cable: the wires run into it. Unplugged: wires and housing go.

blender --background --factory-startup --python tests/blender/run_wire_housing.py
"""

import json
import math
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import (apply, kicad_cli, models, pick, shading, solder, state, wire_libraries,  # noqa: E402
                     wire_paths, wires)
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test housings"
PLAIN, CABLED = f"addon:{LIBRARY}|3-way test", f"addon:{LIBRARY}|3-way with ribbon"
RIBBON = f"addon:{LIBRARY}|3-way ribbon test"
PITCH, SEAT, HEIGHT, STRIP, SUNK = 2.54e-3, 2.5e-3, 14e-3, 2.5e-3, 3.5e-3  # the test housing (m)
OUTSIDE, RIBBON_PITCH = 1.24e-3, 1.3e-3


def box(name, low, high):
    """A closed box from corner `low` to `high` (m)."""
    (x0, y0, z0), (x1, y1, z1) = low, high
    vertices = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    return bpy.data.objects.new(name, mesh)


def attach(name, location, number):
    empty = bpy.data.objects.new(name, None)
    empty.location = location
    empty[wire_libraries.ATTACH] = number
    return empty


def make_library(path):
    """Two 3-way housings modelled in PinHeader_1x03's frame (pad 1 at the origin, the others
    along -Y), one naming a 3-core flat cable; one 2-way housing for another footprint."""
    made = []
    for name, count in (("Housing_1x03_test", 3), ("Housing_1x02_test", 2)):
        collection = bpy.data.collections.new(name)
        body = box(f"{name} body", (-1.25e-3, -(count - 0.5) * PITCH, SEAT), (1.25e-3, 0.5 * PITCH, SEAT + HEIGHT))
        body["kls_role"] = "case"
        collection.objects.link(body)
        for number in range(1, count + 1):
            collection.objects.link(attach(f"{name} {number}", (0.0, -(number - 1) * PITCH, SEAT + HEIGHT), number))
        made.append(collection)
    cable = bpy.data.collections.new("Ribbon_3_test")
    for core in (1, 2, 3):
        stub = box(f"ribbon core {core}", ((core - 2) * RIBBON_PITCH - 0.6e-3, 0.0, -0.6e-3),
                   ((core - 2) * RIBBON_PITCH + 0.6e-3, 20e-3, 0.6e-3))
        stub[wire_libraries.CORE] = core
        cable.objects.link(stub)
        cable.objects.link(attach(f"ribbon attach {core}", ((core - 2) * RIBBON_PITCH, 1e-3, 0.0), core))
    made.append(cable)
    index = bpy.data.texts.new(wire_libraries.INDEX)
    wire = {"conductor": 0.48, "outside": OUTSIDE * 1e3, "strip": STRIP * 1e3, "jacket": SUNK * 1e3}
    index.write(json.dumps({
        "housings": [
            {"name": "3-way test", "collection": made[0].name, "mates": ["PinHeader_1x03_P2.54mm_Vertical"],
             **wire},
            {"name": "3-way with ribbon", "collection": made[0].name, "cable": "3-way ribbon test",
             "mates": ["Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical"], **wire},
            {"name": "2-way test", "collection": made[1].name, "mates": ["Some_Other_Footprint"], **wire},
            {"name": "Mates nothing", "collection": made[1].name, "mates": [], **wire}],  # passed over
        "cables": [{"name": "3-way ribbon test", "collection": cable.name, "cores": 3, "conductor": 0.48,
                    "outside": OUTSIDE * 1e3, "length": 100.0}]}))
    bpy.data.libraries.write(str(path), {*made, index}, fake_user=True)
    bpy.data.texts.remove(index)
    for collection in made:
        for obj in tuple(collection.objects):
            data = obj.data
            bpy.data.objects.remove(obj)
            if data is not None:
                bpy.data.meshes.remove(data)
        bpy.data.collections.remove(collection)
    return path


def frame_of(reference):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == reference)


def pieces():
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None and obj[wires.PIECE] not in (wire_paths.PATH, wire_paths.ROUTE):
            key = (obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])
            found.setdefault(key, []).append(obj)
    return found


def rings(obj):
    """A wire's own mesh's (its lead's) rings' middles, in its footprint's frame."""
    co = np.empty(len(obj.data.vertices) * 3, np.float64)
    obj.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    count = len(obj.data.attributes[wire_paths.AXIS_START].data) if wire_paths.AXIS_START in obj.data.attributes \
        else len(co)
    starts = np.empty(count, bool)
    obj.data.attributes[wire_paths.AXIS_START].data.foreach_get("value", starts)
    middles = np.empty(count * 3, np.float64)
    obj.data.attributes[wire_paths.AXIS].data.foreach_get("vector", middles)
    return middles.reshape(-1, 3)[starts]


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_housing_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(
        json.loads(FIXTURE.read_text(encoding="utf-8"))))))
    joints = solder.last_build("THT")["joints"]
    j9, j6 = frame_of("J9"), frame_of("J6")
    assert not any(key[0] == "J9" for key in pieces()), "a fitted header has no wires of its own"
    library = make_library(folder / "housings.blend")
    wire_libraries.add_library(LIBRARY, str(library))
    assert wire_libraries.API_VERSION >= 5

    # The housings that mate with J9 (by footprint name, KiCad's library part dropped); none for J6
    mating = [key for key, *_ in wire_libraries.housings(j9["kls_library_id"])]
    assert mating == [PLAIN, CABLED], mating
    assert [name for _, name, _, _ in wire_libraries.housings()] == ["3-way test", "3-way with ribbon", "2-way test"]
    wires.note_click(j9["kls_id"])  # a click on J9's model: the part
    offer = wires.plug_offer()
    assert offer is not None and offer[:2] == ("J9", j9["kls_id"]) and offer[3] == "", offer
    assert [key for key, _, _ in offer[2]] == [PLAIN, CABLED]
    wires.note_click(j6["kls_id"])
    assert wires.plug_offer() is None

    # Plugged on: a wire from each contact, J9's pads in order
    assert wires.plug(j9["kls_id"], PLAIN)
    found = pieces()
    for number in "123":
        assert (("J9", number, "conductor") in found and ("J9", number, "jacket") in found), number
    assert sorted(label.split(" · ")[0] for label, _ in wires.listing() if label.startswith("J9 "))[:3] == [
        "J9 pad 1", "J9 pad 2", "J9 pad 3"]
    for number in "123":
        conductor, jacket = found[("J9", number, "conductor")][0], found[("J9", number, "jacket")][0]
        assert conductor.get(wires.PLUG) == 1 and jacket.get(wires.PLUG) == 1
        line, coat = rings(conductor), rings(jacket)
        y = -(int(number) - 1) * PITCH
        # into the housing: its jacket SUNK down from the back, its conductor's tip STRIP on in the contact
        assert np.allclose(line[0], (0.0, y, SEAT + HEIGHT - SUNK - STRIP), atol=1e-7), (number, line[0])
        assert np.allclose(coat[0], (0.0, y, SEAT + HEIGHT - SUNK), atol=1e-7), (number, coat[0])
        # then up, and across the pins' row (along the frame's +X: how a flat cable bends)
        drawn = wires.setting(j9["kls_id"], conductor[wires.PAD])
        assert math.isclose(drawn.direction, 0.5 * math.pi, abs_tol=1e-6)
        assert line[-1][0] > line[0][0] + 1e-3 and abs(line[-1][1] - y) < 1e-7, (number, line[-1])
        assert line[:, 2].min() >= SEAT + HEIGHT - SUNK - STRIP - 1e-7  # never down into the board
    # the housing, with pad 1's wire, as modelled in J9's frame; part of the wire (never cut)
    housing = found[("J9", "1", wires.HOUSING)]
    assert len(housing) == 1 and ("J9", "2", wires.HOUSING) not in found
    assert housing[0].parent == j9 and np.allclose(np.array(housing[0].matrix_basis), np.identity(4), atol=1e-9)
    assert housing[0].get("kls_role") == "case"
    def tinted(name):
        return (*shading.srgb_to_linear(wires._jacket_srgb(name)), 1.0)
    second = next(pad for pad, (number, _) in j9["kls_pads"].items() if number == "2")
    # no solder for the plugged wires: the header's own joints only; its model still shown
    assert solder.last_build("THT")["joints"] == joints, (solder.last_build("THT"), joints)
    assert all(models.model_is_visible(j9, state.board.collection.all_objects[name])
               for name in state.board.model_objects_by_fp.get(j9["kls_id"], ()))
    # a click on the housing picks J9's pad 1 (KiCad selects it; Blender, its wire)
    first_pad = next(pad for pad, (number, _) in j9["kls_pads"].items() if number == "1")
    assert pick._item(housing[0], housing[0].matrix_world.translation) == (first_pad, True)
    wires.note_click(j9["kls_id"])
    assert wires.plug_offer()[3] == PLAIN

    # Unplugged: its wires and the housing go, the header's joints stay
    wires.unplug(j9["kls_id"])
    assert not any(key[0] == "J9" for key in pieces())
    assert not any(item.footprint_id == j9["kls_id"] for item in scene.kileido_wires)
    assert solder.last_build("THT")["joints"] == joints

    # A housing naming its cable: plugged on, its wires run into the library's cable
    assert wires.plug(j9["kls_id"], CABLED)
    items = [wires.setting(j9["kls_id"], pad) for pad in j9["kls_pads"]]
    assert all(item.cable_key == RIBBON and wires.cabled(item) for item in items), [item.cable_key for item in items]
    found = pieces()
    assert ("J9", "1", wires.MODEL) in found and ("J9", "1", wires.HOUSING) in found
    # each wire its own Colour: the cable's core takes it too
    wires.setting(j9["kls_id"], second).colour = "BLUE"
    core = next(obj for obj in pieces()[("J9", "1", wires.MODEL)] if obj.get(wire_libraries.CORE) == 2)
    assert np.allclose(core[wire_libraries.COLOUR_ATTRIBUTE], tinted("blue"), atol=1e-5)
    assert solder.last_build("THT")["joints"] == joints
    # a KiLeidoscope Wire field on the fitted header: no wire of its own, nothing set (or shown
    # locked) on the housing's
    fields = dict(j9.get("kls_fields", {}))
    j9["kls_fields"] = {**fields, "KiLeidoscope Wire 1": "22 AWG red"}
    assert all(wires.field_of(item) is None for item in items)
    j9["kls_fields"] = fields
    wires.unplug(j9["kls_id"])
    assert not any(key[0] == "J9" for key in pieces())

    # The library gone: the housing held, no wires, said so
    assert wires.plug(j9["kls_id"], PLAIN)
    wire_libraries.remove_library(LIBRARY)
    wires.refresh()
    assert not any(key[0] == "J9" for key in pieces())
    wires.note_click(j9["kls_id"])
    offer = wires.plug_offer()
    assert offer is not None and offer[2] == [] and offer[3] == PLAIN, offer
    print("KLS_WIRE_HOUSING_OK")
    kileido.unregister()


main()
