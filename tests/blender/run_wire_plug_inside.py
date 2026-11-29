"""Headless Blender checks of wire_libraries API 8: a plugged housing's insides kept by X-ray,
and a cable's per-core "sizes".

A library's right-angle housing for J9 (PinHeader_1x03) with a mouth and its own cable: a case
(role "case"), a clear cover ("cover"), contacts ("contacts") and a paddle card (no role). With
X-ray on and J9 selected, the card and contacts stay (KEEP), the wires' conductors and the cable
model's drain (no role); the case and cover fade with the rest, the wires' jackets and the
cable's sheath too; another part selected, or X-ray off, nothing stays;
Transparent jackets fades the case and cover as before, whatever X-ray does; a refresh while J9
is selected keeps them kept. The cable gives cores 1 and 2 their own sizes and core 3 none
(the cable's "conductor" and "outside"): each board wire is drawn that size. A cable whose
"sizes" are not sizes is passed over.

blender --background --factory-startup --python tests/blender/run_wire_plug_inside.py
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
from kileido import apply, focus, highlight, kicad_cli, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test insides"
HOUSING = f"addon:{LIBRARY}|Right-angle with insides"
CABLE = f"addon:{LIBRARY}|3-core sized"
PITCH, OUT_X, HEIGHT, MOUTH_X = 2.54e-3, 1.5e-3, 4e-3, 12e-3  # the housing (m, J9's frame)
CONDUCTOR, OUTSIDE = 0.48e-3, 1.24e-3  # the cable's (and the housing's) wires
SIZES = ((0.30e-3, 0.70e-3), (0.60e-3, 1.10e-3))  # cores 1 and 2 their own; core 3 the cable's
CORE_AT = (-1.3e-3, 0.0, 1.3e-3)  # the cable's cores across it at its mouth (its own X), core 1 first
TURNED = (0.0, 0.0, -0.5 * math.pi)  # an Empty turned so: its +Y along J9's +X, its +Z up
ROLES = {"body": "case", "lens": "cover", "pins": "contacts", "card": None}  # the housing's objects


def box(name, low, high):
    """A closed box from corner `low` to `high` (m)."""
    (x0, y0, z0), (x1, y1, z1) = low, high
    vertices = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
    faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    return bpy.data.objects.new(name, mesh)


def empty(name, location, rotation=(0.0, 0.0, 0.0), **properties):
    obj = bpy.data.objects.new(name, None)
    obj.location, obj.rotation_euler = location, rotation
    for key, value in properties.items():
        obj[key] = value
    return obj


def make_library(path):
    """The housing (its four objects, an aimed attach Empty per contact, a mouth) and two cables:
    one with "sizes" for cores 1 and 2, one whose "sizes" are not sizes."""
    collection = bpy.data.collections.new("Housing_insides_test")
    places = {"body": ((-1.2e-3, -2.5 * PITCH, 1e-3), (MOUTH_X, 0.5 * PITCH, 6e-3)),
              "lens": ((-1.2e-3, -2.5 * PITCH, 6.1e-3), (MOUTH_X, 0.5 * PITCH, 6.5e-3)),
              "pins": ((0.0, -2.2 * PITCH, 3e-3), (1.0e-3, 0.2 * PITCH, 3.5e-3)),
              "card": ((1.0e-3, -2.2 * PITCH, 2.4e-3), (6.0e-3, 0.2 * PITCH, 3.0e-3))}
    for name, role in ROLES.items():
        obj = box(f"insides test {name}", *places[name])
        if role:
            obj["kls_role"] = role
        collection.objects.link(obj)
    for number in ("1", "2", "3"):
        collection.objects.link(empty(f"insides test {number}", (OUT_X, -(int(number) - 1) * PITCH, HEIGHT), TURNED,
                                      **{wire_libraries.ATTACH: number}))
    collection.objects.link(empty("insides test mouth", (MOUTH_X, -PITCH, HEIGHT), TURNED, **{wire_libraries.MOUTH: 1}))
    cable = bpy.data.collections.new("Cable_sized_test")
    sheath = box("sized test sheath", (-2.2e-3, 0.0, -1.2e-3), (2.2e-3, 20e-3, 1.2e-3))
    sheath["kls_role"] = "case"
    cable.objects.link(sheath)
    cable.objects.link(box("sized test drain", (1.6e-3, 0.0, -0.2e-3), (2.0e-3, 20e-3, 0.2e-3)))  # (no role)
    for core, x in enumerate(CORE_AT, start=1):
        cable.objects.link(empty(f"sized test attach {core}", (x, 0.0, 0.0), **{wire_libraries.ATTACH: core}))
    index = bpy.data.texts.new(wire_libraries.INDEX)
    cores = {"collection": cable.name, "cores": 3, "conductor": CONDUCTOR * 1e3, "outside": OUTSIDE * 1e3,
             "length": 40.0}
    index.write(json.dumps({
        "housings": [{"name": "Right-angle with insides", "collection": collection.name, "cable": "3-core sized",
                      "conductor": CONDUCTOR * 1e3, "outside": OUTSIDE * 1e3, "strip": 1.0, "jacket": 1.5,
                      "mates": ["PinHeader_1x03_P2.54mm_Vertical"]}],
        "cables": [{"name": "3-core sized", **cores, "sizes": [[a * 1e3, b * 1e3] for a, b in SIZES]},
                   {"name": "3-core sizes wrong", **cores, "sizes": [[1.0, 0.5]]}]}))
    bpy.data.libraries.write(str(path), {collection, cable, index}, fake_user=True)
    bpy.data.texts.remove(index)
    for held in (collection, cable):
        for obj in tuple(held.objects):
            data = obj.data
            bpy.data.objects.remove(obj)
            if data is not None:
                bpy.data.meshes.remove(data)
        bpy.data.collections.remove(held)
    return path


def frame_of(reference):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == reference)


def pieces(footprint_id):
    """J9's wires' objects: {(pad number, piece): [objects]}."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) == footprint_id and obj[wires.PIECE] not in (wire_paths.PATH, wire_paths.ROUTE):
            found.setdefault((obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE]), []).append(obj)
    return found


def housing_objects(footprint_id):
    """The plugged housing's placed objects: {its name in the library ("body", ...): object}."""
    names = {role: name for name, role in ROLES.items()}
    return {names[obj.get("kls_role")]: obj for (_number, piece), objects in pieces(footprint_id).items()
            if piece == wires.HOUSING for obj in objects}


def kept(obj):
    return tuple(obj[focus.FOCUS])


def thickness(obj):
    """A wire's drawn tube's diameter (m): twice its rings' median radius round their middles."""
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    evaluated.to_mesh_clear()
    rings = co.reshape(-1, wires.SIDES, 3)
    return 2.0 * float(np.median(np.linalg.norm(rings - rings.mean(axis=1, keepdims=True), axis=2)))


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_plug_inside_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(data))))
    j9 = frame_of("J9")
    other = next(obj for obj in state.board.collection.all_objects
                 if obj.get("kls_footprint") == 1 and obj.get("kls_reference") not in (None, "J9"))
    pad_of = {number: pad_id for pad_id, (number, _net) in j9["kls_pads"].items()}
    assert sorted(pad_of) == ["1", "2", "3"], pad_of

    wire_libraries.add_library(LIBRARY, str(make_library(folder / "insides.blend")))
    assert wire_libraries.API_VERSION >= 8

    # "sizes": core n its own; past the list the cable's; sizes that are not sizes: the cable passed over
    listed = {key: entry for key, _, _, entry in wire_libraries.cables()}
    assert list(listed) == [CABLE], list(listed)
    sizes = listed[CABLE]["sizes"]
    assert len(sizes) == 3 and np.allclose(sizes, (*SIZES, (CONDUCTOR, OUTSIDE)), atol=1e-12), sizes

    assert wires.plug(j9["kls_id"], HOUSING)
    items = {number: wires.setting(j9["kls_id"], pad_of[number]) for number in ("1", "2", "3")}
    assert all(item.cable_key == CABLE and wires.cabled(item) for item in items.values())
    found = pieces(j9["kls_id"])
    for core, number in enumerate(("1", "2", "3")):  # pad n is core n: drawn its core's size
        conductor, outside = (*SIZES, (CONDUCTOR, OUTSIDE))[core]
        drawn = thickness(found[(number, "conductor")][0]), thickness(found[(number, "jacket")][0])
        print("KLS_SIZE", number, [round(value * 1e3, 4) for value in drawn])
        assert math.isclose(drawn[0], conductor, rel_tol=0.01), (number, drawn[0], conductor)
        assert math.isclose(drawn[1], outside, rel_tol=0.01), (number, drawn[1], outside)

    # X-ray with J9 selected: its housing's insides stay (KEEP), its wires' conductors and its cable's
    # drain (no role); its case and cover fade, the wires' jackets and the cable's sheath too
    placed = housing_objects(j9["kls_id"])
    assert sorted(placed) == sorted(ROLES), sorted(placed)
    model = found[("1", wires.MODEL)]
    drain = next(obj for obj in model if obj.get("kls_role") is None)
    conductors = [objects[0] for key, objects in found.items() if key[1] == "conductor"] + [drain]
    others = [obj for key, objects in found.items() if key[1] not in (wires.HOUSING, "conductor") for obj in objects
              if obj is not drain]
    assert len(conductors) == 4 and any(obj.get("kls_role") == "case" for obj in others)
    assert all(kept(obj) == (0.0, 0.0, 1.0) for obj in [*placed.values(), *conductors, *others])
    scene.kileido_focus = True
    highlight.apply_selection({"selected": [], "pair": [], "pads": [], "footprints": [j9["kls_id"]]})
    assert focus._active
    for name, obj in placed.items():
        print("KLS_XRAY", name, obj.get("kls_role"), kept(obj))
    assert kept(placed["card"]) == (1.0, 0.0, 1.0) and kept(placed["pins"]) == (1.0, 0.0, 1.0)
    assert kept(placed["body"]) == (0.0, 0.0, 1.0) and kept(placed["lens"]) == (0.0, 0.0, 1.0)
    assert all(kept(obj) == (1.0, 0.0, 1.0) for obj in conductors)
    assert all(kept(obj) == (0.0, 0.0, 1.0) for obj in others)  # (its wires' jackets, its cable's sheath: as before)
    # placed again while J9 is selected (a wire changed): still kept
    items["1"].cable_length_mm = 30.0
    placed = housing_objects(j9["kls_id"])
    assert kept(placed["card"]) == (1.0, 0.0, 1.0) and kept(placed["body"]) == (0.0, 0.0, 1.0)
    assert all(kept(objects[0]) == (1.0, 0.0, 1.0) for key, objects in pieces(j9["kls_id"]).items()
               if key[1] == "conductor")
    # Transparent jackets on as well: the case and cover see-through (as before), the insides kept
    scene.kileido_wires_see_through = True
    assert kept(placed["card"]) == (1.0, 0.0, 1.0) and kept(placed["pins"]) == (1.0, 0.0, 1.0)
    assert kept(placed["body"]) == (0.0, 1.0, 1.0) and kept(placed["lens"]) == (0.0, 1.0, 1.0)
    scene.kileido_wires_see_through = False

    # Another part selected: nothing of J9's housing or wires stays
    highlight.apply_selection({"selected": [], "pair": [], "pads": [], "footprints": [other["kls_id"]]})
    assert all(kept(obj) == (0.0, 0.0, 1.0) for obj in placed.values())
    assert all(kept(objects[0]) == (0.0, 0.0, 1.0) for key, objects in pieces(j9["kls_id"]).items()
               if key[1] == "conductor")
    # J9 again, then X-ray off: nothing stays
    highlight.apply_selection({"selected": [], "pair": [], "pads": [], "footprints": [j9["kls_id"]]})
    assert kept(placed["card"]) == (1.0, 0.0, 1.0)
    scene.kileido_focus = False
    assert not focus._active and all(kept(obj) == (0.0, 0.0, 1.0) for obj in placed.values())
    # Transparent jackets alone (no X-ray): exactly as before, the case and cover see-through
    scene.kileido_wires_see_through = True
    assert kept(placed["body"]) == (0.0, 1.0, 1.0) and kept(placed["lens"]) == (0.0, 1.0, 1.0)
    assert kept(placed["card"]) == (0.0, 0.0, 1.0) and kept(placed["pins"]) == (0.0, 0.0, 1.0)
    scene.kileido_wires_see_through = False
    highlight.apply_selection({"selected": [], "pair": [], "pads": [], "footprints": []})
    wires.unplug(j9["kls_id"])
    assert not pieces(j9["kls_id"])
    print("KLS_WIRE_PLUG_INSIDE_OK")
    kileido.unregister()


main()
