"""Headless Blender checks of wires added to clicked pads (wires.py: `note_click`, `offer`,
`add`, `remove`). On the wire test board (run_wires.py) besides KiCad's wire footprints: J6, a
DNP PinHeader_1x02_P2.54mm_Vertical (pad 1 on +12V, pad 2 on RTN); TP1, a through-hole test
point (TestPoint_THTPad_D2.0mm_Drill1.0mm, no model) on TEST; TP2, an SMD one on TEST2.

blender --background --factory-startup --python tests/blender/run_wire_hand.py
"""

import json
import math
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, kicad_cli, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
TP1_WIRE = (0.65e-3, 1.7e-3)  # a 1.0 mm drill: KiCad's 0.25 mm² wire (0.8 mm at most, 0.2 mm clear)


def frames(snapshot):
    return b"".join(snapshot_frames(snapshot_from_jsonable(snapshot)))


@contextmanager
def evaluated(obj):
    """The mesh the object draws: its modifiers' (the wire's whole sweep, wire_paths), not its
    own data's (only its lead's tube), in its footprint's frame."""
    shown = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    try:
        yield shown.to_mesh()
    finally:
        shown.to_mesh_clear()


def points_of(mesh):
    co = np.empty(len(mesh.vertices) * 3, np.float64)
    mesh.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


def coordinates(obj):
    """The drawn mesh's points (n, 3), in its footprint's frame."""
    with evaluated(obj) as mesh:
        return points_of(mesh)


def signed_volume(obj):
    with evaluated(obj) as mesh:
        mesh.calc_loop_triangles()
        corners = np.empty(len(mesh.loop_triangles) * 3, np.int64)
        mesh.loop_triangles.foreach_get("vertices", corners)
        tris = points_of(mesh)[corners.reshape(-1, 3)]
    return float(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6)


def closed(obj):
    counts = {}
    with evaluated(obj) as mesh:
        for polygon in mesh.polygons:
            for edge in polygon.edge_keys:
                counts[edge] = counts.get(edge, 0) + 1
    return bool(counts) and all(count == 2 for count in counts.values())


def pieces():
    """Each wire's conductor and jacket (its path curve aside: `wire_paths.find`)."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None and obj[wires.PIECE] not in (wire_paths.PATH, wire_paths.ROUTE):
            found[(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])] = obj
    return found


def frame_of(reference):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == reference)


def pad_id(reference, number="1"):
    return next(key for key, (pad, _) in frame_of(reference)["kls_pads"].items() if pad == number)


def ids(reference, number="1"):
    return frame_of(reference)["kls_id"], pad_id(reference, number)


def across(obj):
    """The mesh's first ring's width (m): a tube's diameter where it starts."""
    ring = coordinates(obj)[:wires.SIDES]
    return float(np.linalg.norm(ring - ring.mean(axis=0), axis=1).max() * 2)


def joints():
    return solder.last_build("THT")["joints"]


class FakeLayout:
    """Enough of bpy.types.UILayout to run the Wires column's draw headless: it logs labels,
    properties and operators (with what they are given)."""

    def __init__(self, log):
        self.log = log
        self.active = True

    def _child(self, **_):
        return FakeLayout(self.log)

    box = column = row = split = _child

    def label(self, text="", **_):
        self.log.append(("label", text))

    def prop(self, data, name, **_):
        self.log.append(("prop", name))

    def operator(self, idname, text="", **_):
        button = type("Button", (), {})()
        self.log.append(("operator", idname, text, button))
        return button


def drawn():
    log = []
    kileido._draw_wires(FakeLayout(log), bpy.context.scene)
    return log


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_hand_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    snapshot = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(frames(snapshot))
    before = {key: (obj.data, coordinates(obj)) for key, obj in pieces().items()}
    assert len(before) == 20 and joints() == 8, (sorted(before), joints())  # KiCad's wire footprints' only

    # Before a click, the column says how to add one; then each clicked pad, and why it can take none
    assert any(entry[0] == "label" and entry[1].startswith("Click an empty plated pad") for entry in drawn())
    for (reference, number), why in ((("TP2", "1"), "Only plated through-hole pads"),
                                     (("J1", "1"), "J1 is a KiCad wire footprint"),
                                     (("J6", "1"), None), (("TP1", "1"), None)):
        wires.note_click(pad_id(reference, number))
        label, footprint_id, clicked, found = wires.clicked()
        assert (footprint_id, clicked) == ids(reference, number) and label.startswith(f"{reference} pad {number} · ")
        assert (found is None) if why is None else found.startswith(why), (reference, found)
    # ... a fitted part's pad: its pin is in the hole (J6 fitted for a moment)
    j6 = frame_of("J6")
    j6["kls_dnp"] = 0
    assert "fitted" in wires.offer(j6, pad_id("J6"))
    j6["kls_dnp"] = 1
    # ... a click on anything but a pad forgets it
    wires.note_click(frame_of("TP1")["kls_id"])
    assert wires.clicked() is None
    wires.note_click(pad_id("TP1"))
    offered = [entry for entry in drawn() if entry[0] == "operator"
               and entry[1] not in ("kileido.wire_save_look", "kileido.wire_select")]  # (each wire's line)
    assert [(entry[1], entry[2]) for entry in offered] == [("kileido.wire_add", "Add a wire")], offered
    assert (offered[0][3].footprint_id, offered[0][3].pad_id) == ids("TP1")
    assert wires.add(*ids("TP2")) is None and wires.add(*ids("J1")) is None  # never one it does not offer

    # Added (the column's button): the largest of KiCad's wires its 1.0 mm drill takes, soldered
    # in; straight on along the footprint's way (the pad on its origin); its own joint
    assert bpy.ops.kileido.wire_add(footprint_id=ids("TP1")[0], pad_id=ids("TP1")[1]) == {"FINISHED"}
    found = pieces()
    assert {key for key in found if key not in before} == {("TP1", "1", "conductor"), ("TP1", "1", "jacket")}
    path = wire_paths.find(*ids("TP1"))  # and the path both are drawn along, on TP1
    assert path is not None and path.parent == frame_of("TP1")
    assert all(wire_paths.path_for(found[("TP1", "1", piece)]) == path for piece in ("conductor", "jacket"))
    assert all(found[key].data == before[key][0] and np.array_equal(coordinates(found[key]), before[key][1])
               for key in before)  # the other wires as they were
    assert math.isclose(across(found[("TP1", "1", "conductor")]), TP1_WIRE[0], rel_tol=0.02)
    jacket = coordinates(found[("TP1", "1", "jacket")])
    assert math.isclose(across(found[("TP1", "1", "jacket")]), TP1_WIRE[1], rel_tol=0.02)
    assert np.ptp(jacket[:, 0]) < TP1_WIRE[1] + 1e-6  # in the footprint's YZ plane: along its way
    assert joints() == 9, joints()
    tp1 = wires.setting(*ids("TP1"))
    assert tp1.added and tp1.direction == 0.0 and tp1.gauge == "FOOTPRINT"
    assert wires.offer(frame_of("TP1"), pad_id("TP1")) == "It has a wire (below)"
    assert ("TP1 pad 1 · TEST", tp1) in wires.listing()
    assert frame_of("TP1").get(wires.WIRED) != 1  # (a wire footprint's mark: its missing-model box goes)

    # J6's two pads: wires in line along its way (pad 2 heads away from the origin: the same way);
    # chosen to twist, in line they cannot (the column says why); turned 90 degrees, side by side, they do
    # (each wire's settings found again after an add: adding to the collection may move its items)
    assert wires.add(*ids("J6", "1")) and wires.add(*ids("J6", "2"))
    first, second = (lambda: wires.setting(*ids("J6", "1"))), (lambda: wires.setting(*ids("J6", "2")))
    assert first().direction == second().direction == 0.0 and joints() == 11, joints()
    first().twist_with = f"{ids('J6', '2')[0]}/{ids('J6', '2')[1]}"
    assert wires.last_pair(*ids("J6", "1")) is None and wires.twist_note(first())
    first().direction = math.radians(90.0)
    assert math.isclose(second().direction, first().direction)
    assert wires.last_pair(*ids("J6", "1")) is not None and wires.last_pair(*ids("J6", "2")) is not None
    assert joints() == 11

    # Removed (its X): its wire and settings go, its pair's other wire back to Automatic and single
    buttons = []
    for key in (ids("TP1"), ids("J6", "1"), ids("J6", "2")):  # each in its box, chosen
        assert bpy.ops.kileido.wire_select(footprint_id=key[0], pad_id=key[1]) == {"FINISHED"}
        buttons += [entry for entry in drawn() if entry[0] == "operator" and entry[1] == "kileido.wire_remove"]
    assert len(buttons) == 3 and {(entry[3].footprint_id, entry[3].pad_id) for entry in buttons} == \
        {ids("TP1"), ids("J6", "1"), ids("J6", "2")}
    assert bpy.ops.kileido.wire_remove(footprint_id=ids("J6", "2")[0], pad_id=ids("J6", "2")[1]) == {"FINISHED"}
    assert wires.setting(*ids("J6", "2")) is None and ("J6", "2", "conductor") not in pieces()
    gone = wire_paths.find(*ids("J6", "2"))  # its own path from before it twisted: parked (hidden, kept)
    assert gone is None or (gone.get(wire_paths.PARKED) and not gone.visible_get())
    assert first().twist_partner == "AUTO" and wires.last_pair(*ids("J6", "1")) is None and joints() == 10

    # Kept with the board: a second snapshot builds the added wires again, as they were
    kept = {key: (obj[wires.KEY], coordinates(obj)) for key, obj in pieces().items()}
    apply.load_frames(frames(snapshot))
    found = pieces()
    assert kept.keys() == found.keys() and all(
        kept[key][0] == found[key][wires.KEY] and np.array_equal(kept[key][1], coordinates(found[key])) for key in kept)
    assert joints() == 10
    assert all(closed(obj) and signed_volume(obj) > 0 for obj in found.values())
    print("KLS_WIRE_HAND_OK")
    kileido.unregister()


main()
