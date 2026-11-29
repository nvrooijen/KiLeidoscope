"""Headless Blender checks of each wire's own settings in the Wires column (wires.py:
KILEIDO_PG_wire): gauge, insulation, finish and colour, on the wire test board's J1
(SolderWire-0.5sqmm_1x02_P4.6mm_D0.9mm_OD2.1mm, pad 1 on BAT+, pad 2 on BAT-). Each setting
changes what it should and nothing else; a second snapshot keeps them. Only J1's wires are
checked by name: the fixture may hold other wire footprints.

blender --background --factory-startup --python tests/blender/run_wire_settings.py
"""

import json
import math
import sys
import tempfile
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))
import kileido  # noqa: E402
from kileido import apply, cut, kicad_cli, shading, solder, state, wire_libraries, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
UL1007_WALL, SILICONE_WALL = 0.38e-3, 0.6e-3


def frames(snapshot):
    return b"".join(snapshot_frames(snapshot_from_jsonable(snapshot)))


def awg(gauge):
    """A solid AWG conductor's diameter (m), from the standard's formula."""
    return 0.127e-3 * 92.0 ** ((36 - gauge) / 39)


def pieces():
    """Every wire's conductor and jacket by (reference, pad number, piece)."""
    found = {}
    for obj in state.board.collection.all_objects:
        if obj.get(wires.FOOTPRINT) is not None:
            found[(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE])] = obj
    return found


def j1_settings():
    """J1's wires' settings by pad number."""
    return {label.split(" · ")[0].split(" pad ")[1]: item for label, item in wires.listing()
            if label.startswith("J1 pad ")}


def across(obj):
    """A tube's outside diameter (m): its path stays in its frame's YZ plane, so its X size."""
    return obj.dimensions.x


def meshes_except(pad):
    """Each wire piece's mesh but J1 `pad`'s: a setting of that wire leaves them as they were."""
    return {key: obj.data for key, obj in pieces().items() if key[:2] != ("J1", pad)}


def kept(before, pad):
    after = meshes_except(pad)
    assert after.keys() == before.keys() and all(after[key] == before[key] for key in before), \
        [key for key in before if after.get(key) != before[key]]


def colour_of(material):
    """A material's flat colour (linear), as materials.paint sets it."""
    emission = next(node for node in material.node_tree.nodes if node.type == "EMISSION")
    return tuple(emission.inputs["Color"].default_value)[:3]


def sectioned(material):
    """Whether a cut would draw a section of it (no wire's: the cut leaves wires whole)."""
    return cut.SECTION_INSIDE in material.node_tree.nodes or cut.NODE in material.node_tree.nodes


def close(a, b, tol=1e-4):
    return all(math.isclose(x, y, abs_tol=tol) for x, y in zip(a, b))


def choose(item, more=True):
    """The Wires column's chosen wire (its line, as a click on it): `item`; More open."""
    assert bpy.ops.kileido.wire_select(footprint_id=item.footprint_id, pad_id=item.pad_id) == {"FINISHED"}
    bpy.context.scene.kileido_wire_more = more


class FakeLayout:
    """Enough of bpy.types.UILayout to run the Wires column's draw headless: it logs each
    label and property with whether its row is active, and checks the property exists."""

    def __init__(self, log, active=True):
        self.log, self.active = log, active

    def _child(self, **_):
        return FakeLayout(self.log, self.active)

    box = column = row = split = _child

    def label(self, text="", **_):
        self.log.append(("label", text, self.active))

    def prop(self, data, name, **_):
        assert name in data.bl_rna.properties, name
        self.log.append(("prop", name, self.active, data))

    def operator(self, idname, **_):  # (each wire's line, its Save look to My wires)
        return type("Button", (), {})()


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_settings_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    snapshot = json.loads(FIXTURE.read_text(encoding="utf-8"))
    apply.load_frames(frames(snapshot))
    board = state.board
    materials = board.materials
    joints = solder.last_build("THT")["joints"]
    one, two = j1_settings()["1"], j1_settings()["2"]
    one.twist_with = "NONE"  # J1's pair twists by default (run_wire_pairs.py): here each wire runs on its own
    # Every conductor solid: the gauge's own sizes
    one.conductor = two.conductor = "SOLID"

    # The defaults: the footprint's wire (0.9 mm conductor, 2.1 mm jacket), tinned, coloured from its net
    assert (one.gauge, one.insulation, one.finish, one.colour) == ("FOOTPRINT", "UL1007", "TINNED", "NET")
    found = pieces()
    assert math.isclose(across(found[("J1", "1", "conductor")]), 0.9e-3, rel_tol=0.02)
    assert math.isclose(across(found[("J1", "1", "jacket")]), 2.1e-3, rel_tol=0.02)
    assert found[("J1", "1", "conductor")].data.materials[0] == materials["wire:tinned"]
    assert found[("J1", "1", "jacket")].data.materials[0] == materials["wire:jacket:red"]
    assert found[("J1", "2", "jacket")].data.materials[0] == materials["wire:jacket:black"]
    # The Gauge list: Footprint, then 30 to 10 AWG, each with its area
    labels = [item.name for item in one.bl_rna.properties["gauge"].enum_items]
    assert labels[0] == "Footprint" and len(labels) == 12 and labels[5] == "22 AWG · 0.33 mm²", labels
    assert [item.name for item in one.bl_rna.properties["colour"].enum_items] == \
        ["From net", *(name.capitalize() for name in wires.COLOURS), "Custom"]

    # Insulation is an AWG gauge's: with the footprint's wire it builds nothing again
    before = {piece: found[("J1", "1", piece)].data for piece in ("conductor", "jacket")}
    one.insulation = "SILICONE"
    assert all(pieces()[("J1", "1", piece)].data == before[piece] for piece in before)
    one.insulation = "UL1007"

    # Gauge: the conductor's diameter from the AWG formula, the jacket a UL 1007 wall round it
    others = meshes_except("1")
    one.gauge = "AWG22"
    found = pieces()
    assert math.isclose(across(found[("J1", "1", "conductor")]), awg(22), rel_tol=0.02), \
        across(found[("J1", "1", "conductor")])
    assert math.isclose(across(found[("J1", "1", "jacket")]), awg(22) + 2 * UL1007_WALL, rel_tol=0.02)
    assert found[("J1", "1", "conductor")].data.materials[0] == materials["wire:tinned"]
    assert found[("J1", "1", "jacket")].data.materials[0] == materials["wire:jacket:red"]
    kept(others, "1")
    # Insulation: silicone's thicker wall, the conductor as it was
    one.insulation = "SILICONE"
    found = pieces()
    assert math.isclose(across(found[("J1", "1", "conductor")]), awg(22), rel_tol=0.02)
    assert math.isclose(across(found[("J1", "1", "jacket")]), awg(22) + 2 * SILICONE_WALL, rel_tol=0.02), \
        across(found[("J1", "1", "jacket")])
    kept(others, "1")

    # Finish: a bare copper conductor, its own material; neither has a section
    one.finish = "BARE"
    found = pieces()
    bare = found[("J1", "1", "conductor")].data.materials[0]
    assert bare == materials["wire:bare"] and bare != materials["wire:tinned"]
    assert close(colour_of(bare), shading.srgb_to_linear(wires.COPPER))
    assert close(colour_of(materials["wire:tinned"]), shading.srgb_to_linear(wires.TINNED))
    assert not sectioned(bare) and not sectioned(materials["wire:tinned"])
    assert found[("J1", "1", "jacket")].data.materials[0] == materials["wire:jacket:red"]
    assert math.isclose(across(found[("J1", "1", "conductor")]), awg(22), rel_tol=0.02)
    kept(others, "1")

    # Colour: a standard one, then a custom one (a picker change while it is not Custom builds nothing)
    one.colour = "BLUE"
    found = pieces()
    assert found[("J1", "1", "jacket")].data.materials[0] == materials["wire:jacket:blue"]
    assert found[("J1", "1", "conductor")].data.materials[0] == bare
    kept(others, "1")
    before = found[("J1", "1", "jacket")].data
    one.custom_colour = (1.0, 0.5, 0.0)
    assert pieces()[("J1", "1", "jacket")].data == before
    one.colour = "CUSTOM"
    jacket = pieces()[("J1", "1", "jacket")].data.materials[0]
    assert jacket == materials["wire:jacket:#ff8000"], [key for key in materials if key.startswith("wire:")]
    orange = shading.srgb_to_linear((1.0, 128 / 255, 0.0))
    assert close(colour_of(jacket), orange) and not sectioned(jacket)
    kept(others, "1")
    # A colour dragged in the picker: a custom material no wire uses goes when the next is made
    name = jacket.name
    one.custom_colour = (0.0, 0.5, 1.0)
    one.custom_colour = (0.96, 0.42, 0.05)
    assert "wire:jacket:#ff8000" not in materials and name not in bpy.data.materials
    assert pieces()[("J1", "1", "jacket")].data.materials[0] == materials["wire:jacket:#f56b0d"]
    # The colour modes repaint custom and bare materials too: lit metal and plastic in Realistic
    apply.set_color_mode("REALISTIC")
    principled = {key: next(node for node in materials[key].node_tree.nodes if node.type == "BSDF_PRINCIPLED")
                  for key in ("wire:bare", "wire:jacket:#f56b0d")}
    assert principled["wire:bare"].inputs["Metallic"].default_value == 1.0
    assert principled["wire:jacket:#f56b0d"].inputs["Metallic"].default_value == 0.0
    apply.set_color_mode("FAB")

    # The Wires column: every wire on a line of its own; the chosen one's settings in a box, its
    # label first: the main ones, then (More) insulation (an AWG gauge's only: not while the
    # footprint gives the wire, pad 2), finish and look; a picker beside a custom colour (pad 1)
    choose(one)
    log = []
    kileido._draw_wires(FakeLayout(log), scene)
    drawn = [(entry[1], entry[2]) for entry in log if entry[0] == "prop" and entry[3] == one]
    # (Look: run_wire_looks.py; Direction: run_wire_direction.py; Twist with, and Twists per cm, a
    # pair's, greyed while it does not twist: run_wire_pairs.py)
    # (no Conductor row: every conductor is solid, stranded conductors are parked in _dev/parked)
    assert drawn == [("gauge", True), ("colour", True), ("custom_colour", True), ("cable", True), ("direction", True),
                     ("twist_with", True), ("twists_per_cm", False), ("length_mm", True), ("end", True),
                     ("insulation", True), ("finish", True), ("look", True)], drawn
    assert ("label", "J1 pad 1 · BAT+", True) in log
    assert not any(entry[0] == "prop" and entry[3] == two for entry in log)  # (one wire's box at a time)
    choose(two)
    log = []
    kileido._draw_wires(FakeLayout(log), scene)
    drawn = [(entry[1], entry[2]) for entry in log if entry[0] == "prop" and entry[3] == two]
    assert drawn == [("gauge", True), ("colour", True), ("cable", True), ("direction", True), ("twist_with", True),
                     ("twists_per_cm", False), ("length_mm", True), ("end", True), ("finish", True),
                     ("look", True)], drawn
    choose(two, more=False)  # More closed: the main rows only
    log = []
    kileido._draw_wires(FakeLayout(log), scene)
    assert [entry[1] for entry in log if entry[0] == "prop" and entry[3] == two][-1] == "end"

    # The other wire's own settings leave this one as it is
    others = meshes_except("2")
    two.gauge, two.colour = "AWG16", "BLUE"
    found = pieces()
    assert math.isclose(across(found[("J1", "2", "conductor")]), awg(16), rel_tol=0.02)
    assert math.isclose(across(found[("J1", "2", "jacket")]), awg(16) + 2 * UL1007_WALL, rel_tol=0.02)
    assert found[("J1", "2", "jacket")].data.materials[0] == materials["wire:jacket:blue"]
    kept(others, "2")
    assert solder.last_build("THT")["joints"] == joints, solder.last_build("THT")
    # ... too thick for J1's 1.15 mm hole (a solid 16 AWG conductor is 1.29 mm): the column says so, its
    # Gauge in red; 22 AWG (0.64 mm) fits
    assert wires.fit_note(two) == "Too thick for its hole: a 1.29 mm conductor in a 1.15 mm drill", wires.fit_note(two)
    assert wires.fit_note(one) is None
    choose(two)
    log = []
    kileido._draw_wires(FakeLayout(log), scene)
    assert any(entry[0] == "label" and entry[1].startswith("Too thick for its hole") for entry in log), \
        [entry for entry in log if entry[0] == "label"]

    # A second snapshot keeps each wire's settings and what they built
    rows = len(scene.kileido_wires)
    apply.load_frames(frames(snapshot))
    one, two = j1_settings()["1"], j1_settings()["2"]
    assert (one.gauge, one.insulation, one.finish, one.colour) == ("AWG22", "SILICONE", "BARE", "CUSTOM")
    assert close(one.custom_colour, (0.96, 0.42, 0.05)) and (two.gauge, two.colour) == ("AWG16", "BLUE")
    assert len(scene.kileido_wires) == rows
    found = pieces()
    assert all(len(found[("J1", pad, piece)].data.vertices) for pad in "12" for piece in ("conductor", "jacket"))
    assert math.isclose(across(found[("J1", "1", "jacket")]), awg(22) + 2 * SILICONE_WALL, rel_tol=0.02)
    assert math.isclose(across(found[("J1", "2", "conductor")]), awg(16), rel_tol=0.02)
    assert found[("J1", "1", "conductor")].data.materials[0] == materials["wire:bare"]
    assert found[("J1", "1", "jacket")].data.materials[0] == materials["wire:jacket:#f56b0d"]
    assert found[("J1", "2", "jacket")].data.materials[0] == materials["wire:jacket:blue"]
    print("KLS_WIRE_SETTINGS_OK")
    kileido.unregister()


main()
