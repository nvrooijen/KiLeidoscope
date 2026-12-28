"""Headless Blender checks of wire_libraries API 7 housings (wires.py `plug`): text pad numbers,
aimed contacts and a cable's mouth. J9 (PinHeader_1x03) with its pads renumbered "A2", "A10",
"B1" here (the fixture file stays as it is); a library's right-angle housing whose attach
Empties point along J9's +X, its cable's mouth further on that way. Plugged on with its cable:
each wire leaves its contact along its Empty's +Y, no rise, no bend, Direction not used, and
runs straight on into its core's place at the mouth, the cores taken in the natural order of
the pads' numbers (A2, A10, B1, not A10, A2, B1); the cable starts at the mouth, its path too,
and a path dragged off it is put back on it (Bend by hand). The same housing without its cable,
and one aimed without a mouth: each wire out along its Empty's +Y, on RISE_M, then where its
Direction heads. In both, B1's Empty gives its own end (API 10): its strip and jacket, and a
step: its bare conductor from its jacket's start down a smooth S, then on at that level.

blender --background --factory-startup --python tests/blender/run_wire_plug_mouth.py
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
from kileido import apply, focus, kicad_cli, nodes, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test mouths"
MOUTHED, AIMED = f"addon:{LIBRARY}|Right-angle with cable", f"addon:{LIBRARY}|Right-angle aimed"
CABLE = f"addon:{LIBRARY}|3-core mouth test"
RENUMBERED = {"1": "A2", "2": "A10", "3": "B1"}  # J9's pads, as text: A10 sorts before A2 by name
PITCH, OUT_X, HEIGHT, MOUTH_X = 2.54e-3, 1.5e-3, 4e-3, 12e-3  # the housing (m, J9's frame)
STRIP, SUNK, OUTSIDE = 1.0e-3, 1.5e-3, 1.24e-3
CORE_AT = (-1.3e-3, 0.0, 1.3e-3)  # the cable's cores across it at its mouth (its own X), core 1 first
CABLE_LENGTH = 40e-3
WAY = np.array((1.0, 0.0, 0.0))  # the Empties' +Y in J9's frame
UP = np.array((0.0, 0.0, 1.0))  # their +Z
TURNED = (0.0, 0.0, -0.5 * math.pi)  # an Empty turned so: its +Y along J9's +X, its +Z up
OWN_PAD = "B1"  # its Empty's own end (API 10): strip, jacket (m), its step down over along (m)
OWN_STRIP, OWN_SUNK, OWN_DOWN, OWN_ALONG = 1.4e-3, 0.6e-3, 0.3e-3, 0.5e-3
OWN = {wire_libraries.STRIP: OWN_STRIP * 1e3, wire_libraries.JACKET: OWN_SUNK * 1e3,
       wire_libraries.STEP: [OWN_DOWN * 1e3, OWN_ALONG * 1e3]}


def ends_of(number):
    """Pad `number`'s wire's strip, jacket and step down (m)."""
    return (OWN_STRIP, OWN_SUNK, OWN_DOWN) if number == OWN_PAD else (STRIP, SUNK, 0.0)


def check_step(line, at):
    """B1's conductor's rings (`rings`, tip first): level at its tip, down OWN_DOWN, from OWN_ALONG
    past its jacket's start on; rising only, never past its jacket's height, along its way."""
    along = (at - line) @ WAY  # (how far back from its attach point)
    level = HEIGHT - OWN_DOWN
    low = along >= OWN_SUNK + OWN_ALONG - 1e-9
    tol = 1e-8  # (the mesh's attributes are single precision)
    assert low.sum() >= 2 and np.abs(line[low, 2] - level).max() < tol, line[:, 2]
    assert np.all(np.diff(line[:, 2]) >= -tol) and line[:, 2].max() <= HEIGHT + tol, line[:, 2]
    assert np.all(np.diff(along) <= tol), along  # (tip first, on toward its attach point)
    middle = np.argmin(np.abs(along - (OWN_SUNK + 0.5 * OWN_ALONG)))
    assert math.isclose(line[middle, 2], HEIGHT - 0.5 * OWN_DOWN, abs_tol=0.05 * OWN_DOWN), line[middle]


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


def contact(number):
    """Where pad `number`'s wire leaves the housing (J9's frame, m)."""
    return np.array((OUT_X, -(int(number) - 1) * PITCH, HEIGHT))


def mouth():
    return np.array((MOUTH_X, -PITCH, HEIGHT))


def make_library(path):
    """Two right-angle housings for PinHeader_1x03 (one with a mouth, its cable named; one only
    aimed), their contacts' Empties numbered by KiCad's text, and a 3-core cable (no cores of its
    own: a sheath and an attach Empty for each core at its mouth)."""
    made = []
    for name, mouthed in (("Housing_mouth_test", True), ("Housing_aimed_test", False)):
        collection = bpy.data.collections.new(name)
        body = box(f"{name} body", (-1.2e-3, -2.5 * PITCH, 1e-3), (MOUTH_X, 0.5 * PITCH, 6e-3))
        body["kls_role"] = "case"
        collection.objects.link(body)
        for pad, number in RENUMBERED.items():
            collection.objects.link(empty(f"{name} {number}", contact(pad), TURNED,
                                          **{wire_libraries.ATTACH: number, **(OWN if number == OWN_PAD else {})}))
        if mouthed:
            collection.objects.link(empty(f"{name} mouth", mouth(), TURNED, **{wire_libraries.MOUTH: 1}))
        made.append(collection)
    cable = bpy.data.collections.new("Cable_mouth_test")
    sheath = box("mouth test sheath", (-2.2e-3, 0.0, -1.2e-3), (2.2e-3, 20e-3, 1.2e-3))
    sheath["kls_role"] = "case"
    group = bpy.data.node_groups.new("Test sheath material", "GeometryNodeTree")  # its material a modifier's
    group.is_modifier = True
    for name, kind, way in (("Geometry", "Geometry", "INPUT"), ("Material", "Material", "INPUT"),
                            ("Geometry", "Geometry", "OUTPUT")):
        group.interface.new_socket(name=name, in_out=way, socket_type=f"NodeSocket{kind}")
    source, sink = group.nodes.new("NodeGroupInput"), group.nodes.new("NodeGroupOutput")
    painted = group.nodes.new("GeometryNodeSetMaterial")
    group.links.new(source.outputs["Geometry"], painted.inputs["Geometry"])
    group.links.new(source.outputs["Material"], painted.inputs["Material"])
    group.links.new(painted.outputs["Geometry"], sink.inputs["Geometry"])
    modifier = sheath.modifiers.new("Sheath", "NODES")
    modifier.node_group = group
    material = bpy.data.materials.new("Mouth test sheath PVC")
    material.use_nodes = True
    identifier = next(item.identifier for item in group.interface.items_tree
                      if item.item_type == "SOCKET" and item.name == "Material")
    nodes.set_modifier_value(modifier, identifier, material)
    cable.objects.link(sheath)
    for core, x in enumerate(CORE_AT, start=1):
        cable.objects.link(empty(f"mouth test attach {core}", (x, 0.0, 0.0), **{wire_libraries.ATTACH: core}))
    made.append(cable)
    index = bpy.data.texts.new(wire_libraries.INDEX)
    wire = {"conductor": 0.48, "outside": OUTSIDE * 1e3, "strip": STRIP * 1e3, "jacket": SUNK * 1e3,
            "mates": ["PinHeader_1x03_P2.54mm_Vertical"]}
    index.write(json.dumps({
        "housings": [{"name": "Right-angle with cable", "collection": made[0].name, "cable": "3-core mouth test",
                      **wire},
                     {"name": "Right-angle aimed", "collection": made[1].name, "aimed": True, **wire}],
        "cables": [{"name": "3-core mouth test", "collection": cable.name, "cores": 3, "conductor": 0.48,
                    "outside": OUTSIDE * 1e3, "length": CABLE_LENGTH * 1e3}]}))
    bpy.data.libraries.write(str(path), {*made, index}, fake_user=True)
    bpy.data.texts.remove(index)
    for collection in made:
        for obj in tuple(collection.objects):
            data = obj.data
            bpy.data.objects.remove(obj)
            if data is not None:
                bpy.data.meshes.remove(data)
        bpy.data.collections.remove(collection)
    bpy.data.node_groups.remove(group)
    bpy.data.materials.remove(material)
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
    count = len(obj.data.attributes[wire_paths.AXIS_START].data)
    starts = np.empty(count, bool)
    obj.data.attributes[wire_paths.AXIS_START].data.foreach_get("value", starts)
    middles = np.empty(count * 3, np.float64)
    obj.data.attributes[wire_paths.AXIS].data.foreach_get("vector", middles)
    return middles.reshape(-1, 3)[starts]


def centres(obj):
    """What a wire draws (its sweep along its path): its rings' middles, in its footprint's frame."""
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    evaluated.to_mesh_clear()
    return co.reshape(-1, wires.SIDES, 3).mean(axis=1)


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_plug_mouth_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    j9_id = next(footprint["id"] for footprint in data["footprints"] if footprint["reference"] == "J9")
    for pad in data["pads"]:
        if pad["footprint_id"] == j9_id:
            pad["number"] = RENUMBERED[pad["number"]]
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(data))))
    joints = solder.last_build("THT")["joints"]
    j9 = frame_of("J9")
    pad_of = {number: pad_id for pad_id, (number, _net) in j9["kls_pads"].items()}
    assert sorted(pad_of) == ["A10", "A2", "B1"], pad_of

    # Pads in their numbers' order: a number in a name read as a number; plain numbers as before
    assert sorted(["B1", "A10", "A2", "A12", "A1", "B10", "B2"], key=wires._number_order) == [
        "A1", "A2", "A10", "A12", "B1", "B2", "B10"]
    assert sorted(["10", "2", "B1", "1", "A2"], key=wires._number_order) == ["1", "2", "10", "A2", "B1"]

    library = make_library(folder / "mouths.blend")
    wire_libraries.add_library(LIBRARY, str(library))
    assert wire_libraries.API_VERSION >= 7
    housings = {key: entry for key, _, _, entry in wire_libraries.housings(j9["kls_library_id"])}
    assert list(housings) == [MOUTHED, AIMED] and housings[AIMED]["aimed"] and not housings[MOUTHED]["aimed"]

    # Plugged on with its cable: a wire from each contact (their numbers text), the cable's cores
    assert wires.plug(j9["kls_id"], MOUTHED)
    items = {number: wires.setting(j9["kls_id"], pad_of[number]) for number in RENUMBERED.values()}
    assert all(item.cable_key == CABLE and wires.cabled(item) for item in items.values())
    for pad, number in RENUMBERED.items():  # plug's defaults: the cable's way out, Length to the mouth
        assert math.isclose(items[number].direction, 0.5 * math.pi, abs_tol=1e-6), items[number].direction
        assert math.isclose(items[number].length_mm, round(np.linalg.norm(mouth() - contact(pad)) * 1e3, 1),
                            abs_tol=1e-4), (number, items[number].length_mm)
        assert wires.length_fixed(items[number]) == "The cable starts at its housing's mouth"
    found = pieces()
    first = "A2"  # the first in the pads' order: its wire places the housing and the cable
    assert ("J9", first, wires.HOUSING) in found and ("J9", first, wires.MODEL) in found, sorted(found)
    assert ("J9", "A10", wires.MODEL) not in found
    # the cable starts at the mouth: its model there, +Y the mouth's (J9's +X), +Z up, not turned
    sheath = found[("J9", first, wires.MODEL)][0]
    place = np.array(sheath.matrix_basis)
    # its sheath's material (a Geometry Nodes input) on the steady stage: Transparent jackets fades it
    modifier = sheath.modifiers["Sheath"]
    socket = next(item for item in modifier.node_group.interface.items_tree
                  if item.item_type == "SOCKET" and item.name == "Material")
    assert nodes.modifier_value(modifier, socket.identifier).get(focus.STEADY), "the sheath's material does not fade"
    assert np.allclose(place[:3, 3], mouth(), atol=1e-7), place[:3, 3]
    assert np.allclose(place[:3, 1], WAY, atol=1e-6) and np.allclose(place[:3, 2], (0.0, 0.0, 1.0), atol=1e-6)
    route = wire_paths.find(j9["kls_id"], pad_of[first], wire_paths.ROUTE)
    start, heading = wire_paths.start_of(route)
    assert np.allclose(start, mouth(), atol=1e-6) and np.allclose(heading, WAY, atol=1e-6), (start, heading)
    across = place[:3, 0]  # the cable's own X in J9's frame
    drawn = {}
    for pad, number in RENUMBERED.items():
        conductor, jacket = found[("J9", number, "conductor")][0], found[("J9", number, "jacket")][0]
        assert conductor.get(wires.PLUG) == 1 and jacket.get(wires.PLUG) == 1
        at = contact(pad)
        # out of the housing along its Empty's +Y: its conductor's tip SUNK + STRIP back, its jacket SUNK
        # back, and nothing past where it leaves (no rise, no bend); B1's its own, its tip stepped down
        line, coat = rings(conductor), rings(jacket)
        strip, sunk, down = ends_of(number)
        assert np.allclose(line[0], at - WAY * (sunk + strip) - UP * down, atol=1e-7), (number, line[0])
        assert np.allclose(coat[0], at - WAY * sunk, atol=1e-7), (number, coat[0])
        if number == OWN_PAD:
            check_step(line, at)
        else:
            assert len(line) == 3, (number, len(line))  # (straight: its tip, its jacket's start, its attach point)
        assert np.allclose(line[-1], at, atol=1e-7) and np.allclose(coat[-1], at, atol=1e-7), (number, line[-1])
        path = wire_paths.find(j9["kls_id"], pad_of[number])
        start, heading = wire_paths.start_of(path)
        assert np.allclose(start, at, atol=1e-6) and np.allclose(heading, WAY, atol=1e-6), (number, start, heading)
        # drawn: level all the way (no rise), from its contact through its core's place at the mouth
        # (core n: the n-th pad in the natural order) and on through the cable to just short of its end
        core = list(RENUMBERED.values()).index(number)
        line = centres(jacket)
        drawn[number] = line
        assert np.abs(line[:, 2] - HEIGHT).max() < 1e-6, (number, line[:, 2].min(), line[:, 2].max())
        joint = mouth() + across * CORE_AT[core]
        assert np.linalg.norm(line - joint, axis=1).min() < 1e-6, (number, core + 1, joint)
        far = joint + WAY * (CABLE_LENGTH - wires.CORE_SHORT_M)
        assert np.allclose(line[-1], far, atol=1e-6), (number, line[-1], far)
        out = line[1] - line[0]
        assert float(out @ WAY) / np.linalg.norm(out) > 0.999, (number, out)
    assert solder.last_build("THT")["joints"] == joints  # (plugged: no joints)

    # Direction not used for them: turned (the first's: the cable's cores take it), each is drawn as before
    items[first].direction = 0.3
    for number, line in drawn.items():
        assert np.allclose(centres(found[("J9", number, "jacket")][0]), line, atol=1e-9), number

    # Bend by hand: the cable's path dragged off the mouth (all of it moved, its end further), the
    # wires again: its start back on the mouth heading its way, the rest of its shape kept
    route = wire_paths.find(j9["kls_id"], pad_of[first], wire_paths.ROUTE)
    points = route.data.splines[0].bezier_points
    for point in points:
        point.handle_left_type = point.handle_right_type = "FREE"
        for name in ("co", "handle_left", "handle_right"):
            setattr(point, name, getattr(point, name) + type(point.co)((0.0, 3e-3, 2e-3)))
    points[-1].co.y += 5e-3
    points[-1].handle_left.y += 5e-3
    points[-1].handle_right.y += 5e-3
    end = np.array(points[-1].co)
    wires.refresh()
    route = wire_paths.find(j9["kls_id"], pad_of[first], wire_paths.ROUTE)
    assert wire_paths.shaped(route)
    start, heading = wire_paths.start_of(route)
    assert np.allclose(start, mouth(), atol=1e-6) and np.allclose(heading, WAY, atol=1e-6), (start, heading)
    assert np.allclose(np.array(route.data.splines[0].bezier_points[-1].co), end, atol=1e-7)
    sheath = pieces()[("J9", first, wires.MODEL)][0]
    assert np.allclose(np.array(sheath.matrix_basis)[:3, 3], mouth(), atol=1e-7)
    for pad, number in RENUMBERED.items():  # each wire still from its contact into its core's place at the mouth
        line = centres(pieces()[("J9", number, "jacket")][0])
        core = list(RENUMBERED.values()).index(number)
        # (within 20 um: the path bending from the mouth on, wire_paths' group reads the cable's frame there
        # from its first resampled step, a chord a little off the curve's own heading)
        gaps = np.linalg.norm(line - (mouth() + across * CORE_AT[core]), axis=1)
        assert gaps.min() < 2e-5, (number, gaps.min())
        assert np.abs(line[:np.argmin(np.linalg.norm(line - mouth(), axis=1)), 2] - HEIGHT).max() < 1e-6, number

    # Its cable taken off (None): single wires, aimed: out along +Y, on RISE_M, then where Direction heads
    items[first].cable = "NO_CABLE"
    assert not any(wires.cabled(item) for item in items.values())
    assert ("J9", first, wires.MODEL) not in pieces()
    line = rings(pieces()[("J9", first, "conductor")][0])
    assert np.allclose(line[0], contact("1") - WAY * (SUNK + STRIP), atol=1e-7)
    assert np.allclose(line[3], contact("1") + WAY * wires.RISE_M, atol=1e-7), line[:4]
    wires.unplug(j9["kls_id"])
    assert not any(key[0] == "J9" for key in pieces())

    # Aimed without a mouth: out along +Y, RISE_M on, then straight on where Direction heads (its
    # default: the Empty's way); turned to J9's -Y, a level bend of BEND_TIMES_OD its outside
    assert wires.plug(j9["kls_id"], AIMED)
    items = {number: wires.setting(j9["kls_id"], pad_of[number]) for number in RENUMBERED.values()}
    found = pieces()
    for pad, number in RENUMBERED.items():
        item = items[number]
        assert item.cable_key == "" and math.isclose(item.direction, 0.5 * math.pi, abs_tol=1e-6)
        assert math.isclose(item.length_mm, round((wires.RISE_M + wires.PLUG_FAN_MM * 1e-3) * 1e3, 1),
                            abs_tol=1e-4), item.length_mm
        line = rings(found[("J9", number, "conductor")][0])
        at = contact(pad)
        strip, sunk, down = ends_of(number)
        assert np.allclose(line[0], at - WAY * (sunk + strip) - UP * down, atol=1e-7), (number, line[0])
        assert np.allclose(line[-1], at + WAY * wires.RISE_M, atol=1e-7), (number, line[-1])
        if number == OWN_PAD:
            check_step(line[line @ WAY <= at[0] + 1e-9], at)  # (up to its attach point)
            coat = rings(found[("J9", number, "jacket")][0])
            assert np.allclose(coat[0], at - WAY * sunk, atol=1e-7), coat[0]
        drawn = centres(found[("J9", number, "jacket")][0])
        assert np.abs(drawn[:, 2] - HEIGHT).max() < 1e-6 and drawn[:, 0].max() > at[0] + wires.RISE_M + 4e-3
    items["A2"].direction = 0.0  # J9's -Y: a level bend from +X round to -Y
    line = rings(pieces()[("J9", "A2", "conductor")][0])
    radius = wires.BEND_TIMES_OD * OUTSIDE
    bend = contact("1") + WAY * wires.RISE_M + np.array((radius, -radius, 0.0))
    assert np.allclose(line[-1], bend, atol=1e-7), (line[-1], bend)
    assert np.abs(line[:, 2] - HEIGHT).max() < 1e-9
    wires.unplug(j9["kls_id"])
    print("KLS_WIRE_PLUG_MOUTH_OK")
    kileido.unregister()


main()
