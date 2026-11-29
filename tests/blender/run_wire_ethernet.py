"""Headless Blender checks of a cable joined from two footprints (wires.py Cable: Join J7's
cable), a cable's core colours (striped ones too) and twisted pairs: J7 and J8 (two-wire footprints, ETH_A+/- and ETH_B+/-)
twist as two pairs; a library's 4-core cable on J7 alone has too few wires; J8 joining J7's
cable makes its wires cores 3 and 4. The cores take the cable's colours and J7's
Direction, each runs into its own attach point (in its own footprint's frame), no two
through each other; one Cable length for all four. J8 leaving: two twisted pairs again.

blender --background --factory-startup --python tests/blender/run_wire_ethernet.py
"""

import json
import math
import sys
import tempfile
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, kicad_cli, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test network cables"
CABLE = f"addon:{LIBRARY}|2-pair test"
OUTSIDE = 0.95e-3
ACROSS = (-1.48e-3, -0.52e-3, 0.52e-3, 1.48e-3)  # the attach points across the mouth


def tube(name, radius, start, end, sides=16):
    angles = 2 * math.pi * np.arange(sides) / sides
    vertices = [(radius * math.cos(a), y, radius * math.sin(a)) for y in (start, end) for a in angles]
    faces = [(i, (i + 1) % sides, sides + (i + 1) % sides, sides + i) for i in range(sides)]
    faces += [tuple(range(sides - 1, -1, -1)), tuple(sides + i for i in range(sides))]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    return bpy.data.objects.new(name, mesh)


def make_library(path):
    model = bpy.data.collections.new("Cable_2P_test")
    sheath = tube("Test network sheath", 2.3e-3, 0.0, 10e-3)
    sheath["kls_role"] = "case"
    model.objects.link(sheath)
    for core, x in enumerate(ACROSS, start=1):
        inside = tube(f"core {core}", 0.475e-3, 1e-3, 9e-3)  # (its core inside: its colour, a wire's or the cable's)
        inside.location = (x, 0.0, 0.0)
        inside[wire_libraries.CORE] = core
        model.objects.link(inside)
        attach = bpy.data.objects.new(f"attach {core}", None)
        attach.location = (x, 0.0, 0.0)  # (at the mouth: its wire runs on through the cable from there)
        attach[wire_libraries.ATTACH] = core
        model.objects.link(attach)
    index = bpy.data.texts.new(wire_libraries.INDEX)
    index.write(json.dumps({"cables": [{"name": "2-pair test", "collection": "Cable_2P_test", "cores": 4,
                                        "conductor": 0.51, "outside": 0.95, "length": 100.0,
                                        "colours": ["white/orange", "orange", "White / Green", "green", "blue"],
                                        "pairs": [{"cores": [1, 2], "lay": 15.0}, {"cores": [3, 4], "lay": 18.0}]}],
                             "ends": [{"name": "Test end", "collection": "Cable_2P_test"}]}))  # (for a core: none)
    bpy.data.libraries.write(str(path), {model, index}, fake_user=True)
    bpy.data.texts.remove(index)
    return path


def pieces():
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None:
            key = (obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])
            found.setdefault(key, []).append(obj)
    return found


def setting(reference, number="1"):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def centres(obj):
    """A drawn wire's (its modifiers' sweep along its path) rings' middles, in world space."""
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = evaluated.to_mesh()
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    evaluated.to_mesh_clear()
    line = co.reshape(-1, wires.SIDES, 3).mean(axis=1)
    matrix = np.array(obj.matrix_world)
    return line @ matrix[:3, :3].T + matrix[:3, 3]


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_ethernet_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(
        json.loads(FIXTURE.read_text(encoding="utf-8"))))))
    joints = solder.last_build("THT")["joints"]

    # J7 and J8: a twisted pair each (ETH_A+/-, ETH_B+/-)
    for reference in ("J7", "J8"):
        item = setting(reference)
        assert wires.last_pair(item.footprint_id, item.pad_id) is not None, reference
    wire_libraries.add_library(LIBRARY, str(make_library(folder / "network.blend")))

    # The 4-core cable on J7 alone: drawn, J7's wires its cores 1 and 2, cores 3 and 4 without
    # wires (in the cable's colours)
    setting("J7").cable = CABLE
    assert wires.cabled(setting("J7")) and wires.cabled(setting("J7", "2")), wires.cable_note(setting("J7"))
    spare = next(obj for obj in pieces()[("J7", "1", wires.MODEL)] if obj.get(wire_libraries.CORE) == 4)
    green = (*wires.shading.srgb_to_linear(wires._jacket_srgb("green")), 1.0)
    assert np.allclose(spare[wire_libraries.COLOUR_ATTRIBUTE], green, atol=1e-5)
    # J8's Cable list offers J7's cable to join; joined, the four wires its cores
    j7_id = setting("J7").footprint_id
    entries = wires._cable_entries(setting("J8"))
    assert (wires.JOIN + j7_id, "Join J7's cable") in [entry[:2] for entry in entries], entries
    assert not any(entry[0].startswith(wires.JOIN) for entry in wires._cable_entries(setting("J7")))
    setting("J8").cable = wires.JOIN + j7_id
    order = [("J7", "1"), ("J7", "2"), ("J8", "1"), ("J8", "2")]
    assert all(wires.cabled(setting(*core)) for core in order)
    assert wires.cable_note(setting("J7")).startswith("A core of cable “2-pair test”")
    assert wires.cable_note(setting("J8")) == "Cores 3 to 4 of J7's cable “2-pair test”: they run into it"
    found = pieces()
    # the cable's colours, T568B's (a striped one's in any case and spacing; a fifth, for no core, unused)
    for core, colour in zip(order, ("white/orange", "orange", "white/green", "green")):
        jacket = found[(*core, "jacket")][0]
        assert jacket.data.materials[0] == state.board.materials[f"wire:jacket:{colour}"], (core, colour)
    striped = state.board.materials["wire:jacket:white/orange"].node_tree.nodes[wires.STRIPE]
    stripe = next(socket for socket in striped.inputs if socket.identifier == "B_Color").default_value
    assert np.allclose(stripe[:3], wires.shading.srgb_to_linear(wires.COLOURS["orange"]), atol=1e-5)
    assert wires.STRIPE not in state.board.materials["wire:jacket:orange"].node_tree.nodes
    # no pair twists any more (they are the cable's cores)
    for reference in ("J7", "J8"):
        item = setting(reference)
        assert wires.last_pair(item.footprint_id, item.pad_id) is None, reference
    # each core through its own attach point at the mouth (world space), then on through the
    # cable to just short of its far end, twisting round its pair's middle there
    bpy.context.view_layer.update()
    sheath = next(obj for obj in found[("J7", "1", wires.MODEL)] if obj.type == "MESH"
                  and obj.get(wire_libraries.CORE) is None)
    place = np.array(sheath.matrix_world)
    ahead = place[:3, 1] / np.linalg.norm(place[:3, 1])
    length = setting("J7").cable_length_mm * 1e-3 if setting("J7").cable_length_mm > 0 else 0.1  # (its own: 100 mm)
    lines = []
    for index, (core, x) in enumerate(zip(order, ACROSS)):
        line = centres(found[(*core, "jacket")][0])
        attach = place @ np.array((x, 0.0, 0.0, 1.0))
        assert np.linalg.norm(line - attach[:3], axis=1).min() < 1e-6, (core, attach[:3])
        assert math.isclose(float((line[-1] - place[:3, 3]) @ ahead), length - wires.CORE_SHORT_M, rel_tol=1e-3), core
        middle = place @ np.array((0.5 * (ACROSS[index - index % 2] + ACROSS[index - index % 2 + 1]), 0.0, 0.0, 1.0))
        inside = line[(line - place[:3, 3]) @ ahead > 1e-3]  # (in the cable: round its pair's middle)
        off = (inside - middle[:3]) - np.outer((inside - middle[:3]) @ ahead, ahead)
        assert np.allclose(np.linalg.norm(off, axis=1), 0.48e-3, atol=2e-5), (core, np.linalg.norm(off, axis=1).max())
        lines.append(line)
    # J8's wires head J7's way (its first core's Direction): the same way off the board
    heads = [line[-1] - line[0] for line in lines]
    assert all(float(np.dot(head, heads[0])) > 0 for head in heads)
    # each pair twists on its way in: its two cores wind round each other (their sides across
    # the cable swap and swap back)
    across = place[:3, 0] / np.linalg.norm(place[:3, 0])
    for first, second in ((0, 1), (2, 3)):
        sides = np.sign((lines[first] - lines[second]) @ across)
        assert np.count_nonzero(np.diff(sides[sides != 0])) >= 1, (order[first], sides)
    # no two through each other on their way in
    for first in range(4):
        for second in range(first + 1, 4):
            apart = np.linalg.norm(lines[first][:, None, :] - lines[second][None, :, :], axis=2).min()
            assert apart > 0.98 * OUTSIDE, (order[first], order[second], apart)
    # one Cable length for all four
    setting("J8", "2").cable_length_mm = 80.0
    assert all(setting(*core).cable_length_mm == 80.0 for core in order)
    assert solder.last_build("THT")["joints"] == joints
    # Direction only on the first core: the others run its way (no row for them)
    assert [wires.steers(setting(*core)) for core in order] == [True, False, False, False]
    # the cable's path bent by hand to a new length: Cable length on all four, J8's too
    route = wire_paths.find(setting("J7").footprint_id, setting("J7").pad_id, wire_paths.ROUTE)
    assert route is not None
    point = route.data.splines[0].bezier_points[-1]
    move = Vector((-15e-3, 0.0, 10e-3))
    point.co, point.handle_left, point.handle_right = point.co + move, point.handle_left + move, point.handle_right + move
    route.data.update_tag()
    wire_paths._sync()
    bent = wire_paths.length_of(route) * 1e3
    assert abs(bent - 80.0) > 1.0, bent
    assert all(math.isclose(setting(*core).cable_length_mm, bent, rel_tol=1e-5) for core in order), \
        [setting(*core).cable_length_mm for core in order]
    # an End on a core (a twisted pair's second): none drawn, no note, and the next update keeps it all
    setting("J7", "2").end = f"addon:{LIBRARY}|Test end"
    assert ("J7", "2", wires.END) not in pieces() and wires.end_note(setting("J7", "2")) is None
    calls, invalidate = [], solder.invalidate
    solder.invalidate = lambda *args, **kwargs: calls.append(1)
    try:
        wire_libraries.refresh_all()
    finally:
        solder.invalidate = invalidate
    assert not calls and ("J7", "2", wires.END) not in pieces()

    # J8 leaving: J7's cable on with its two, J8 a twisted pair again
    setting("J8").cable = "NO_CABLE"
    assert wires.cabled(setting("J7")) and not wires.cabled(setting("J8"))
    assert wires.last_pair(setting("J8").footprint_id, setting("J8").pad_id) is not None
    # J7 off the cable: J8's join says it has none
    setting("J8").cable = wires.JOIN + j7_id
    setting("J7").cable = "NO_CABLE"
    assert wires.cable_note(setting("J8")).startswith("Joins J7's cable, which it does not have")
    print("KLS_WIRE_ETHERNET_OK")
    kileido.unregister()


main()
