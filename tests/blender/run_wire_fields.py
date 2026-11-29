"""Headless Blender checks of KiCad's "KiLeidoscope Wire <pad>" footprint fields (wires.py:
`parse_field`): a field sets that pad's wire and wins over the Wires column; on a footprint
that is no wire footprint it adds the wire too, where the pad can take one; a field that gives
no wire says why. On the wire test board (run_wires.py, run_wire_hand.py).

blender --background --factory-startup --python tests/blender/run_wire_fields.py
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
from kileido import apply, kicad_cli, solder, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"


def frames(data):
    return b"".join(snapshot_frames(snapshot_from_jsonable(data)))


def with_fields(data, fields):
    """The dump's data with these footprints' fields (reference -> [[name, value]])."""
    data = json.loads(json.dumps(data))
    for footprint in data["footprints"]:
        footprint["fields"] = fields.get(footprint["reference"], [])
    return data


def evaluated(obj):
    """A wire object as drawn: its evaluated mesh's points and materials (wire_paths' Geometry
    Nodes sweep its lead's tube on along its path; their materials evaluated copies)."""
    drawn = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = drawn.to_mesh()
    try:
        co = np.empty(len(mesh.vertices) * 3, np.float64)
        mesh.vertices.foreach_get("co", co)
        materials = [material.original if material is not None else None for material in mesh.materials]
    finally:
        drawn.to_mesh_clear()
    return co.reshape(-1, 3), materials


def coordinates(obj):
    return evaluated(obj)[0]


def material(obj):
    """The material a wire object is drawn in (a jacket's one)."""
    return evaluated(obj)[1][0]


def pieces():
    """Every wire's conductor and jacket by (reference, pad number, piece); not their paths."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None and obj.get(wires.PIECE) not in (wire_paths.PATH, wire_paths.ROUTE):
            found[(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])] = obj
    return found


def frame_of(reference):
    return next(obj for obj in state.board.collection.all_objects
                if obj.get("kls_footprint") == 1 and obj.get("kls_reference") == reference)


def ids(reference, number="1"):
    frame = frame_of(reference)
    return frame["kls_id"], next(key for key, (pad, _) in frame["kls_pads"].items() if pad == number)


def across(obj):
    ring = coordinates(obj)[:wires.SIDES]
    return float(np.linalg.norm(ring - ring.mean(axis=0), axis=1).max() * 2)


def through_length(conductor):
    """From the board's face along the conductor's centre line to its end: its Length, and the
    STUB_M (0.1 mm) it runs on past its jacket's end (within the tolerances used)."""
    centres = coordinates(conductor).reshape(-1, wires.SIDES, 3).mean(axis=1)
    return float(np.linalg.norm(np.diff(centres, axis=0), axis=1).sum() - (centres[1, 2] - centres[0, 2]) + centres[1, 2])


class FakeLayout:
    def __init__(self, log):
        self.log = log
        self.active = self.alert = True

    def _child(self, **_):
        return FakeLayout(self.log)

    box = column = row = split = _child

    def label(self, text="", icon="NONE", **_):
        self.log.append(("label", text, icon))

    def prop(self, data, name, **_):
        self.log.append(("prop", name, data))

    def operator(self, idname, text="", **_):
        button = type("Button", (), {})()
        self.log.append(("operator", idname, button))
        return button


def drawn():
    log = []
    kileido._draw_wires(FakeLayout(log), bpy.context.scene)
    return log


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_fields_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True

    # The field's words, in any order
    parse = wires.parse_field
    assert parse("22 AWG red silicone 50 mm") == (
        {"gauge": "AWG22", "colour": "RED", "insulation": "SILICONE", "length_mm": 50.0}, [])
    fixed, unknown = parse("awg18, #ff8000, Solid, BARE, 90°")
    assert unknown == [] and fixed["gauge"] == "AWG18" and fixed["colour"] == "CUSTOM" and \
        fixed["conductor"] == "SOLID" and fixed["finish"] == "BARE" and math.isclose(fixed["direction"], math.pi / 2, abs_tol=1e-6)
    assert np.allclose(fixed["custom_colour"], (1.0, 128 / 255, 0.0))
    assert parse("0.5 mm² 5 cm UL 1007") == ({"gauge": "AWG20", "length_mm": 50.0, "insulation": "UL1007"}, [])
    assert parse("0,25mm2 -45 deg pvc")[0] == {"gauge": "AWG24", "direction": round(math.radians(-45.0), 6),
                                                "insulation": "UL1007"}
    assert parse("21 AWG purple 40 mm") == ({"length_mm": 40.0}, ["21 awg", "purple"])
    assert parse("50 mm2")[1] == ["50 mm2"]  # far past 10 AWG

    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(frames(data))
    plain = {key: (obj[wires.KEY], coordinates(obj)) for key, obj in pieces().items()}
    assert len(plain) == 20 and not wires.field_notes()

    # A field on a KiCad wire footprint's pad: J1 pad 1 18 AWG, blue, 60 mm. Its own settings
    # stay as they were (the field wins, it does not write them); the column shows the field's
    data = with_fields(data, {"J1": [["KiLeidoscope Wire 1", "18 AWG blue 60 mm"]]})
    apply.load_frames(frames(data))
    found = pieces()
    one = wires.setting(*ids("J1"))
    assert (one.gauge, one.colour, one.length_mm) == ("FOOTPRINT", "NET", 30.0), (one.gauge, one.colour, one.length_mm)
    assert math.isclose(across(found[("J1", "1", "conductor")]), wires.awg_diameter(18), rel_tol=0.02)
    assert material(found[("J1", "1", "jacket")]) == state.board.materials["wire:jacket:blue"]
    assert math.isclose(through_length(found[("J1", "1", "conductor")]), 60e-3, rel_tol=0.005), \
        through_length(found[("J1", "1", "conductor")])
    assert all(np.array_equal(coordinates(found[key]), plain[key][1]) for key in plain if key[0] != "J1"), \
        "the other footprints' wires as they were"
    one.gauge, one.colour = "AWG30", "GREEN"  # set in Blender: the field still wins
    assert math.isclose(across(pieces()[("J1", "1", "conductor")]), wires.awg_diameter(18), rel_tol=0.02)
    assert bpy.ops.kileido.wire_select(footprint_id=one.footprint_id, pad_id=one.pad_id) == {"FINISHED"}
    log = drawn()
    assert ("label", "18 AWG · 0.82 mm²", "LOCKED") in log and ("label", "Blue", "LOCKED") in log, log
    assert any(entry[0] == "label" and entry[1].startswith("Set by KiCad's field") for entry in log)
    assert not any(entry[0] == "prop" and entry[1] == "gauge" and entry[2] == wires.setting(*ids("J1")) for entry in log)

    # Fields on other footprints add the wire where the pad can take one: TP1 (no model) and J6's
    # pad 2 (DNP); not TP2's SMD pad, nor a pad J6 does not have; not understood words are named
    data = with_fields(data, {"J1": [["KiLeidoscope Wire 1", "18 AWG blue 60 mm"]],
                              "TP1": [["KiLeidoscope Wire 1", "red"]],
                              "J6": [["KiLeidoscope Wire 2", "silicone 22 AWG 45° 40 mm sparkly"],
                                     ["KiLeidoscope Wire 9", "red"]],
                              "TP2": [["KiLeidoscope Wire 1", "black"]]})
    apply.load_frames(frames(data))
    found = pieces()
    assert {key[:2] for key in found} - {key[:2] for key in plain} == {("TP1", "1"), ("J6", "2")}, sorted(found)
    assert material(found[("TP1", "1", "jacket")]) == state.board.materials["wire:jacket:red"]
    assert math.isclose(through_length(found[("J6", "2", "conductor")]), 40e-3, rel_tol=0.005)
    assert solder.last_build("THT")["joints"] == 10, solder.last_build("THT")
    assert sorted(wires.field_notes()) == [
        ("J6: “KiLeidoscope Wire 9”", "No pad of that number"),
        ("TP2: “KiLeidoscope Wire 1”", "Only plated through-hole pads take a wire so far")], wires.field_notes()
    assert wires.offer(frame_of("TP1"), ids("TP1")[1]).endswith("gives its wire (below)")
    assert wires.offer(frame_of("TP2"), ids("TP2")[1]).endswith("Only plated through-hole pads take a wire so far")
    assert wires.add(*ids("TP1")) is None  # a field's pad: not added by hand as well
    j6 = wires.setting(*ids("J6", "2"))
    assert bpy.ops.kileido.wire_select(footprint_id=j6.footprint_id, pad_id=j6.pad_id) == {"FINISHED"}
    log = drawn()
    notes = [entry[1] for entry in log if entry[0] == "label"]
    understood = notes.index("“KiLeidoscope Wire 2”: not understood:")  # (wrapped: the words next)
    assert notes[understood + 1] == "sparkly", notes[understood:understood + 2]
    assert not any(entry[0] == "operator" and entry[1] == "kileido.wire_remove" for entry in log)  # KiCad's to take off
    assert any(entry[0] == "label" and entry[1] == "TP2: “KiLeidoscope Wire 1”" for entry in log)
    # ... Direction 45° from the field: J6 pad 2's straight heads (sin, -cos) of it
    centres = coordinates(found[("J6", "2", "conductor")]).reshape(-1, wires.SIDES, 3).mean(axis=1)
    step = centres[-1] - centres[-2]  # (its stub past the jacket, on the way its path ends)
    assert np.allclose(step[:2] / np.linalg.norm(step[:2]), (math.sin(math.pi / 4), -math.cos(math.pi / 4)),
                       atol=1e-4)  # (float32 over its short stub)

    # A field gone: its wire goes; J1's pad 1 back to its own settings (now 30 AWG, green)
    data = with_fields(data, {})
    apply.load_frames(frames(data))
    found = pieces()
    assert {key[:2] for key in found} == {key[:2] for key in plain} and not wires.field_notes()
    assert math.isclose(across(found[("J1", "1", "conductor")]), wires.awg_diameter(30), rel_tol=0.02)
    assert material(found[("J1", "1", "jacket")]) == state.board.materials["wire:jacket:green"]
    print("KLS_WIRE_FIELDS_OK")
    kileido.unregister()


main()
