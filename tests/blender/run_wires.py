"""Headless Blender checks of the wires (wires.py) on a real KiCad 10 board of KiCad's own
Connector_Wire footprints (made with pcbnew and read by the bridge; _dev/boards/wire_test
makes it again): J1 SolderWire-0.5sqmm_1x02_P4.6mm_D0.9mm_OD2.1mm, pad 1 on BAT+, pad 2 on
BAT-; J2 the single strain relief (..._Relief) on VIN; J3 the double one (..._Relief2x) on GND;
J4 SolderWirePad_1x01_SMD_2x4mm on VOUT and J5 SolderWirePad_1x01_SMD_1.5x3mm on 0V: SMD pads a
wire is soldered flat onto, by hand.

blender --background --factory-startup --python tests/blender/run_wires.py
"""

import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, components, cut, focus, models, pick, solder, state, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"


def frames(snapshot):
    return b"".join(snapshot_frames(snapshot_from_jsonable(snapshot)))


def signed_volume(obj):
    """The closed mesh's volume (m^3): positive when its faces turn outward."""
    mesh = obj.data
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    mesh.calc_loop_triangles()
    corners = np.empty(len(mesh.loop_triangles) * 3, np.int64)
    mesh.loop_triangles.foreach_get("vertices", corners)
    tris = co.reshape(-1, 3)[corners.reshape(-1, 3)]
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6)


def closed(obj):
    """Every edge of the mesh shared by exactly two faces."""
    counts = {}
    for polygon in obj.data.polygons:
        for edge in polygon.edge_keys:
            counts[edge] = counts.get(edge, 0) + 1
    return all(count == 2 for count in counts.values())


def pieces():
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None:
            found[(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])] = obj
    return found


def heights(obj):
    """The z of the mesh's lowest and highest point, in its footprint's frame (m; 0 at the part side's face)."""
    z = [vertex.co.z for vertex in obj.data.vertices]
    return min(z), max(z)


def length_along(obj):
    """How far the conductor's centre line runs above the board's face (m), from its rings."""
    co = np.empty(len(obj.data.vertices) * 3, np.float64)
    obj.data.vertices.foreach_get("co", co)
    centres = co.reshape(-1, wires.SIDES, 3).mean(axis=1)
    steps = np.linalg.norm(np.diff(centres, axis=0), axis=1)
    return float(steps.sum() - (centres[1, 2] - centres[0, 2]) + centres[1, 2])  # less the part below the face


class FakeLayout:
    """Enough of bpy.types.UILayout to run the Wires column's draw headless: it logs properties."""

    def __init__(self, log):
        self.log = log
        self.active = self.alert = True

    def _child(self, **_):
        return FakeLayout(self.log)

    box = column = row = split = _child

    def label(self, **_):
        pass

    def prop(self, data, name, **_):
        self.log.append(("prop", name))

    def operator(self, idname, **_):
        return type("Button", (), {})()


def main():
    assert bpy.app.background
    kileido.register()
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    snapshot = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(frames(snapshot))
    board = state.board
    frame = next(obj for obj in board.collection.all_objects
                 if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == "J1")
    # J1's BAT+ and BAT- pair and twist by default (run_wire_pairs.py): here they run straight
    next(item for label, item in wires.listing() if label.startswith("J1 pad 1")).twist_with = "NONE"
    for reference in ("J7", "J8"):  # (ETH_A+/- and ETH_B+/-: pairs too)
        next(item for label, item in wires.listing() if label.startswith(f"{reference} pad 1")).twist_with = "NONE"

    # One conductor and one jacket per wire pad (none in a strain-relief hole), hanging from
    # its footprint's frame, never model parts
    found = pieces()
    assert sorted(found) == [(reference, number, piece) for reference, number in
                             (("J1", "1"), ("J1", "2"), ("J2", "1"), ("J3", "1"), ("J4", "1"), ("J5", "1"),
                              ("J7", "1"), ("J7", "2"), ("J8", "1"), ("J8", "2"))
                             for piece in ("conductor", "jacket")], sorted(found)
    assert all(obj.parent.get("kls_footprint") == 1 and obj.get("kls_model_fp_id") is None for obj in found.values())
    assert all(found[("J1", number, piece)].parent == frame for number in "12" for piece in ("conductor", "jacket"))
    assert not board.model_objects_by_fp.get(frame["kls_id"])
    assert all(components.find(*components.key_of(obj)) == obj for obj in found.values())
    assert found[("J1", "1", "conductor")].name == "J1 · wire 1 conductor"
    # Sized from the footprint's name: conductor 0.9 mm, jacket 2.1 mm across
    for piece, across in (("conductor", 0.9e-3), ("jacket", 2.1e-3)):
        size = found[("J1", "1", piece)].dimensions
        assert math.isclose(min(size), across, rel_tol=0.02), (piece, tuple(size))
    # Closed and turned outward
    assert all(closed(obj) and signed_volume(obj) > 0 for obj in found.values())
    # Coloured from the nets: BAT+ and VIN red, BAT-, GND and 0V black, VOUT the sequence's first;
    # the conductor is the solder's metal
    for key, colour in ((("J1", "1"), "red"), (("J1", "2"), "black"), (("J2", "1"), "red"), (("J3", "1"), "black"),
                        (("J4", "1"), "white"), (("J5", "1"), "black")):
        assert found[(*key, "jacket")].data.materials[0] == board.materials[f"wire:jacket:{colour}"], key
    assert found[("J1", "1", "conductor")]["kls_role"] == solder.CONTACTS
    assert found[("J1", "1", "jacket")]["kls_role"] == wires.JACKET_ROLE
    # Strain relief, as KiCad's footprints draw it: over the board into the first hole (12.6 mm
    # on, two bend radii of 3 x 2.1 mm), out underneath (J2); under it into the second and out
    # on top (J3). The plain wire stays above the board
    thickness, bend = board.thickness_m, wires.BEND_TIMES_OD * 2.1e-3
    j1_low, j1_high = heights(found[("J1", "1", "jacket")])
    j2_low, j2_high = heights(found[("J2", "1", "jacket")])
    j3_low, j3_high = heights(found[("J3", "1", "jacket")])
    assert j1_low > 0 and j2_high > bend and j3_high > bend
    assert j2_low < -thickness - 0.9 * bend and j3_low < -thickness - 0.9 * bend
    ends = {reference: found[(reference, "1", "conductor")].data.vertices[-1].co.z for reference in ("J2", "J3")}
    assert ends["J2"] < -thickness and ends["J3"] > 0, ends  # J2 runs off underneath, J3 on top
    assert [wires.default_colour(net, 0) for net in ("GND", "/power/VBAT", "USB_D-", "SDA")] == \
        ["black", "red", "black", "white"]
    # Wires have no cross-section: the cut plane leaves them whole (their materials out of it, no
    # section stage), while it cuts the board and the solder round them
    scene.kileido_cut = True
    for key in ("wire:tinned", "wire:jacket:red", "wire:jacket:black"):
        assert board.materials[key] not in cut.materials(), key
        assert not {cut.NODE, cut.SECTION_INSIDE} & set(board.materials[key].node_tree.nodes.keys()), key
    assert cut.NODE in board.materials["solder_reflowed"].node_tree.nodes
    # ... and those lying wholly on its removed side are hidden (they would stand whole in front
    # of the cut). The plane through J1 pad 1's hole: that wire shows (its joint is in the cut);
    # flipped, the other side's go; off, every wire shows
    bpy.context.view_layer.update()
    tip = found[("J1", "1", "conductor")].matrix_world @ Vector(np.mean(
        [tuple(vertex.co) for vertex in found[("J1", "1", "conductor")].data.vertices[:wires.SIDES]], axis=0))
    cut.place("X")
    bpy.data.objects[cut.PLANE].location.x = tip.x
    hidden = {}
    for flip in (False, True):
        scene.kileido_cut_flip = flip
        bpy.context.view_layer.update()  # (the plane's matrix, as the cut reads it)
        cut.push()
        _, origin, normal = cut.plane_state()
        for key, obj in found.items():
            co = np.array([tuple(obj.matrix_world @ vertex.co) for vertex in obj.data.vertices])
            beyond = ((co - np.array(origin)) @ np.array(normal)).min() > 0
            twin = found[(*key[:2], "jacket" if key[2] == "conductor" else "conductor")]
            twin_co = np.array([tuple(twin.matrix_world @ vertex.co) for vertex in twin.data.vertices])
            away = beyond and ((twin_co - np.array(origin)) @ np.array(normal)).min() > 0
            assert obj.hide_get() == away and obj.hide_render == away, (flip, key)
        assert not found[("J1", "1", "conductor")].hide_get() and not found[("J1", "1", "jacket")].hide_get()
        hidden[flip] = {key[:2] for key, obj in found.items() if obj.hide_get()}
    assert ("J1", "2") in hidden[False] | hidden[True] and not hidden[False] & hidden[True], hidden
    scene.kileido_cut_flip = False
    scene.kileido_cut = False
    assert not any(obj.hide_get() or obj.hide_render for obj in found.values())
    # KiCad names a 3D model it does not ship: no missing-model box over the wires
    assert frame.get(wires.WIRED) == 1
    box = components.find(components.PLACEHOLDER, frame["kls_id"])
    assert box is None or box.hide_get()
    assert not models.placeholder_visible(frame, frame["kls_id"])
    # Each wire pad's hole holds a joint round the conductor; a strain-relief hole holds none
    assert solder.last_build("THT")["joints"] == 8, solder.last_build("THT")
    # In a cut, the joint's faces at and along the pin are see-through (the pin's own section shows)
    tht = next(obj for obj in board.collection.all_objects if obj.get("kls_reflowed_side") == "THT")
    in_pin = np.empty(len(tht.data.polygons), np.float32)
    tht.data.attributes[solder.IN_PIN].data.foreach_get("value", in_pin)
    assert 0 < in_pin.sum() < 0.2 * len(in_pin), (in_pin.sum(), len(in_pin))

    # Flat wires on KiCad's SMD wire pads: the wire from the pad's width (half of it at most, of
    # KiCad's own wires: 2 mm -> 0.9 mm in 2.1 mm, 1.5 mm -> 0.65 mm in 1.7 mm), its stripped end
    # lying on the pad, its jacket on the board, the wire leaving towards the footprint's +Y
    for reference, conductor, outside in (("J4", 0.9e-3, 2.1e-3), ("J5", 0.65e-3, 1.7e-3)):
        size = found[(reference, "1", "conductor")].dimensions
        assert math.isclose(min(size), conductor, rel_tol=0.02), (reference, tuple(size))
        assert math.isclose(min(found[(reference, "1", "jacket")].dimensions), outside, rel_tol=0.02), reference
        low, _ = heights(found[(reference, "1", "conductor")])
        assert 0 < low < 0.05e-3, (reference, low)  # on a film of solder on the pad
        low, _ = heights(found[(reference, "1", "jacket")])
        assert abs(low) < 0.05e-3, (reference, low)  # on the board
        assert found[(reference, "1", "conductor")].get(wires.FLAT) == 1
    # Each SMD wire pad holds a hand-soldered joint (no paste there) climbing the wire's sides
    assert solder.last_build("HAND")["joints"] == 2, solder.last_build("HAND")
    hand = next(obj for obj in board.collection.all_objects if obj.get("kls_reflowed_side") == "HAND")
    rise = max(vertex.co.z for vertex in hand.data.vertices) - min(vertex.co.z for vertex in hand.data.vertices)
    assert rise > 0.25e-3, rise

    # The Wires column lists each wire with its length: a new one its route and 20 mm, to 5 mm;
    # a length builds that wire again
    rows = wires.listing()
    assert [(label, item.length_mm) for label, item in rows] == [
        ("J1 pad 1 · BAT+", 30.0), ("J1 pad 2 · BAT-", 30.0), ("J2 pad 1 · VIN", 60.0), ("J3 pad 1 · GND", 85.0),
        ("J4 pad 1 · VOUT", 20.0), ("J5 pad 1 · 0V", 20.0), ("J7 pad 1 · ETH_A+", 25.0),
        ("J7 pad 2 · ETH_A-", 25.0), ("J8 pad 1 · ETH_B+", 25.0), ("J8 pad 2 · ETH_B-", 25.0)], \
        [(label, item.length_mm) for label, item in rows]
    for reference, row in (("J1", 0), ("J3", 3)):  # (a flat wire's length runs from its pad's end)
        assert math.isclose(length_along(found[(reference, "1", "conductor")]), rows[row][1].length_mm * 1e-3,
                            rel_tol=0.01), reference
    other = found[("J1", "2", "conductor")].data
    rows[0][1].length_mm = 55.0
    found = pieces()
    assert math.isclose(length_along(found[("J1", "1", "conductor")]), 55e-3, rel_tol=0.01)
    assert found[("J1", "2", "conductor")].data == other  # the other wire is kept as it was
    assert solder.last_build("THT")["joints"] == 8
    rows[0][1].length_mm = 2.0  # shorter than its rise and bend: they stay, a short straight ends it
    assert pieces()[("J1", "1", "conductor")].dimensions.y > 6e-3

    # Transparent jackets (the Wires tab's own switch): every jacket fades (its object see-through for
    # the steady stage, its back faces culled), the conductors stay; a wire is never cut by that stage
    # (FOCUS's WHOLE); off again. The Parts tab's Transparent cases leaves the wires alone
    found = pieces()
    for obj in found.values():
        material = obj.data.materials[0]
        assert material.get(focus.STEADY) and focus.STEADY_NODE in material.node_tree.nodes, material.name
        assert focus.NODE not in material.node_tree.nodes and tuple(obj[focus.FOCUS]) == (0.0, 0.0, 1.0), obj.name
    scene.kileido_see_through = True  # Transparent cases: library parts' only
    assert all(tuple(obj[focus.FOCUS]) == (0.0, 0.0, 1.0) for obj in found.values())
    scene.kileido_see_through = False
    scene.kileido_wires_see_through = True
    for key, obj in found.items():
        jacket = key[2] == "jacket"
        assert tuple(obj[focus.FOCUS]) == (0.0, float(jacket), 1.0), key
        assert obj.data.materials[0].use_backface_culling == jacket, key
    log = []
    kileido._draw_wires(FakeLayout(log), scene)
    assert ("prop", "kileido_wires_see_through") in log and ("prop", "kileido_see_through") not in log
    scene.kileido_wires_see_through = False
    assert all(tuple(obj[focus.FOCUS]) == (0.0, 0.0, 1.0) for obj in found.values())
    assert not any(obj.data.materials[0].use_backface_culling for obj in found.values())

    # A click on a wire stops there: its pad for KiCad, its conductor and jacket selected in Blender
    jacket, conductor = found[("J1", "1", "jacket")], found[("J1", "1", "conductor")]
    pad = jacket[wires.PAD]
    assert pick._item(jacket, jacket.matrix_world.translation) == (pad, True)
    assert pick._item(conductor, conductor.matrix_world.translation) == (pad, True)
    assert pick.select_part(bpy.context, pad, jacket) is None
    assert set(bpy.context.selected_objects) == {jacket, conductor}
    assert bpy.context.view_layer.objects.active == jacket
    assert pick.describe(pad) == "pad 1 of J1 (BAT+)"

    # A second snapshot keeps the wires and their settings (the sweep empties untouched meshes)
    apply.load_frames(frames(snapshot))
    found = pieces()
    assert len(found) == 20 and all(len(obj.data.vertices) for obj in found.values())
    assert math.isclose(wires.listing()[0][1].length_mm, 2.0)
    assert sum(1 for item in scene.kileido_wires) == 10  # one settings row per wire, not one per load

    # The footprint gone: its wires go with it
    without = dict(snapshot, footprints=[], pads=[])
    apply.load_frames(frames(without))
    assert not pieces()
    print("KLS_WIRES_OK")
    kileido.unregister()


main()
