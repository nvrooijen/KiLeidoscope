"""Headless Blender checks of wire libraries (wire_libraries.py): a library's jacket and
conductor looks offered in the Wires tab's Look lists, one jacket material serving every
colour (it reads the wire's colour), the jacket's UV map, X-ray but never the cut on a look,
a look kept as its library made it through the colour modes, a library's file saved again
read anew, a library gone and back, and a wire's jacket saved to My wires as a look.

blender --background --factory-startup --python tests/blender/run_wire_looks.py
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
from kileido import apply, cut, focus, kicad_cli, shading, state, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
LIBRARY = "Test cables"
PVC = f"addon:{LIBRARY}|PVC matte"
SILVER = f"addon:{LIBRARY}|Silver plated"


def make_library(path, roughness=0.6):
    """A wire library: "PVC matte" (its base colour the wire's, read from its object
    attribute; the UV map wired in) for jackets, "Silver plated" for conductors, and an
    index entry naming a material the file does not have."""
    pvc = bpy.data.materials.new("Test PVC")
    pvc.use_nodes = True
    tree = pvc.node_tree
    shader = next(node for node in tree.nodes if node.type == "BSDF_PRINCIPLED")
    shader.inputs["Roughness"].default_value = roughness
    colour = tree.nodes.new("ShaderNodeAttribute")
    colour.attribute_type, colour.attribute_name = "OBJECT", wire_libraries.COLOUR_ATTRIBUTE
    tree.links.new(colour.outputs["Color"], shader.inputs["Base Color"])
    uv = tree.nodes.new("ShaderNodeUVMap")
    uv.uv_map = wire_libraries.UV_MAP
    silver = bpy.data.materials.new("Test silver")
    silver.use_nodes = True
    next(node for node in silver.node_tree.nodes if node.type == "BSDF_PRINCIPLED").inputs["Metallic"].default_value = 1.0
    index = bpy.data.texts.new(wire_libraries.INDEX)
    # (the materials' names as made: a second library made here has "Test PVC.001", the first's taken)
    index.write(json.dumps({"looks": [{"name": "PVC matte", "material": pvc.name, "for": "jacket"},
                                      {"name": "Silver plated", "material": silver.name, "for": "conductor"},
                                      {"name": "Broken", "material": "Not in the file", "for": "jacket"}]}))
    bpy.data.libraries.write(str(path), {pvc, silver, index}, fake_user=True)
    bpy.data.texts.remove(index)
    bpy.data.materials.remove(pvc)
    bpy.data.materials.remove(silver)
    return path


def pieces():
    """Every wire's conductor and jacket by (reference, pad number, piece); not their paths."""
    return {(obj.parent["kls_reference"], obj.parent["kls_pads"][obj[wires.PAD]][0], obj[wires.PIECE]): obj
            for obj in state.board.collection.all_objects
            if obj.get(wires.FOOTPRINT) is not None and obj.get(wires.PIECE) not in (wire_paths.PATH, wire_paths.ROUTE)}


def evaluated(obj, read):
    """`read(mesh)` of a wire object as drawn: its evaluated mesh (wire_paths' Geometry Nodes
    sweep its lead's tube on along its path)."""
    drawn = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    mesh = drawn.to_mesh()
    try:
        return read(mesh)
    finally:
        drawn.to_mesh_clear()


def materials(obj):
    """The materials a wire object is drawn in (their evaluated copies' originals): a jacket's
    one; a tinned conductor's tin, then its bare copper past its stripped end."""
    return evaluated(obj, lambda mesh: [material.original for material in mesh.materials])


def material(obj):
    return materials(obj)[0]


def setting(reference, number="1"):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def base_colour_linked(material):
    shader = next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    socket = shader.inputs["Base Color"]
    return socket.is_linked and socket.links[0].from_node.type == "ATTRIBUTE"


def roughness(material):
    return next(node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED").inputs[
        "Roughness"].default_value


class FakeLayout:
    def __init__(self, log):
        self.log = log
        self.active = self.alert = True

    def _child(self, **_):
        return FakeLayout(self.log)

    box = column = row = split = _child

    def label(self, text="", icon="NONE", **_):
        self.log.append(("label", text))

    def prop(self, data, name, **_):
        assert name in data.bl_rna.properties, name
        self.log.append(("prop", name, data))

    def operator(self, idname, text="", **_):
        button = type("Button", (), {})()
        self.log.append(("operator", idname, button))
        return button


def drawn(item):
    assert bpy.ops.kileido.wire_select(footprint_id=item.footprint_id, pad_id=item.pad_id) == {"FINISHED"}
    bpy.context.scene.kileido_wire_more = True  # (the looks: under More)
    log = []
    kileido._draw_wires(FakeLayout(log), bpy.context.scene)
    return [entry[1] for entry in log if entry[0] == "prop" and entry[2] == item], log


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_looks_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    assert sys.modules.get(wire_libraries.MODULE_ALIAS) is wire_libraries and wire_libraries.API_VERSION >= 1
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    scene = bpy.context.scene
    scene.kileido_show_solder = True
    scene.kileido_solder_reflowed = True
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(
        json.loads(FIXTURE.read_text(encoding="utf-8"))))))
    plain = {key: materials(obj) for key, obj in pieces().items()}

    # No library: Plain only, no Conductor look row
    one, two = setting("J1", "1"), setting("J1", "2")
    assert [entry[1] for entry in wires._look_entries("jacket")] == ["Plain"] and one.look == "PLAIN"
    rows, _ = drawn(one)
    assert "look" in rows and "conductor_look" not in rows, rows

    # An add-on's library: its looks listed by kind (an entry without its material passed over)
    library = make_library(folder / "test_cables.blend")
    wire_libraries.add_library(LIBRARY, str(library))
    assert wire_libraries.has_library(LIBRARY)
    assert wire_libraries.looks("jacket") == [(PVC, "PVC matte", LIBRARY)], wire_libraries.looks("jacket")
    assert wire_libraries.looks("conductor") == [(SILVER, "Silver plated", LIBRARY)]
    assert [entry[1] for entry in wires._look_entries("jacket")] == ["Plain", f"PVC matte · {LIBRARY}"]
    rows, log = drawn(one)
    assert rows.index("end") < rows.index("look") == rows.index("conductor_look") - 1, rows  # (under More)
    assert any(entry[0] == "operator" and entry[1] == "kileido.wire_save_look" for entry in log)

    # PVC on both of J1's wires: one material for red and black, each wire's colour on its objects,
    # X-ray's stage in it, never the cut's
    one.look, two.look = PVC, PVC
    found = pieces()
    look = material(found[("J1", "1", "jacket")])
    assert look.get("kls_wire_look") == PVC and look == material(found[("J1", "2", "jacket")])
    assert base_colour_linked(look) and focus.STEADY_NODE in look.node_tree.nodes  # X-ray, Transparent jackets
    for number, colour in (("1", "red"), ("2", "black")):
        tint = found[("J1", number, "jacket")][wire_libraries.COLOUR_ATTRIBUTE]
        assert np.allclose(tuple(tint), (*shading.srgb_to_linear(wires.COLOURS[colour]), 1.0)), (number, tuple(tint))
    assert all(materials(found[key]) == plain[key] for key in found if key[0] != "J1" or key[2] != "jacket")
    scene.kileido_cut = True
    assert look not in cut.materials() and cut.NODE not in look.node_tree.nodes
    scene.kileido_cut = False
    # ... the colour modes leave it as its library made it
    apply.set_color_mode("REALISTIC")
    apply.set_color_mode("FAB")
    assert base_colour_linked(look) and math.isclose(roughness(look), 0.6, rel_tol=1e-6)

    # The jacket's UV map: U round it (0 to 1), V along it in metres from where it starts. Its
    # wall's: the quads (a solid jacket's ends are n-gon caps, each on one V, with no U round)
    def uv_and_points(mesh):
        uv = np.empty(len(mesh.loops) * 2, np.float32)
        mesh.uv_layers[wire_libraries.UV_MAP].data.foreach_get("uv", uv)
        starts, totals = (np.empty(len(mesh.polygons), np.int64) for _ in range(2))
        mesh.polygons.foreach_get("loop_start", starts)
        mesh.polygons.foreach_get("loop_total", totals)
        co = np.empty(len(mesh.vertices) * 3, np.float64)
        mesh.vertices.foreach_get("co", co)
        return uv.reshape(-1, 2)[(starts[totals == 4][:, None] + np.arange(4)).ravel()], co

    uv, co = evaluated(found[("J1", "1", "jacket")], uv_and_points)
    line = co.reshape(-1, wires.SIDES, 3).mean(axis=1)  # its rings (a solid jacket: no inner wall)
    length = float(np.linalg.norm(np.diff(line, axis=0), axis=1).sum())
    assert uv[:, 0].min() == 0.0 and uv[:, 0].max() == 1.0 and uv[:, 1].min() == 0.0, (uv[:, 0].max(), uv[:, 1].min())
    assert math.isclose(float(uv[:, 1].max()), length, rel_tol=1e-4), (float(uv[:, 1].max()), length)

    # A conductor look: the conductor drawn in it
    one.conductor_look = SILVER
    conductor = pieces()[("J1", "1", "conductor")]
    silver = material(conductor)
    assert silver.get("kls_wire_look") == SILVER

    # The library's file saved again: read anew, the wires drawn in the new material
    stale = look.name
    make_library(library, roughness=0.2)
    wire_libraries.refresh_all()
    fresh = material(pieces()[("J1", "1", "jacket")])
    assert fresh.name != stale and math.isclose(roughness(fresh), 0.2, rel_tol=1e-6), roughness(fresh)
    assert stale not in bpy.data.materials  # the old read, no wire's any more, gone
    assert all(material.name in bpy.data.materials for material in state.board.materials.values())

    # The library gone: J1's wires drawn plain, their looks kept and said missing; back, its looks again
    wire_libraries.remove_library(LIBRARY)
    found = pieces()
    assert material(found[("J1", "1", "jacket")]) == state.board.materials["wire:jacket:red"]
    assert not any(material.get("kls_wire_look") for material in bpy.data.materials)  # unused: gone
    assert setting("J1", "1").look_key == PVC and wires.look_note(setting("J1", "1")).endswith("drawn plain")
    wire_libraries.add_library(LIBRARY, str(library))
    assert material(pieces()[("J1", "1", "jacket")]).get("kls_wire_look") == PVC
    assert wires.look_note(setting("J1", "1")) is None

    # J2's jacket material saved to My wires (the column's button, any material): a look every wire
    # can take, listed first, and J2 takes it now
    j2 = pieces()[("J2", "1", "jacket")]
    assert bpy.ops.kileido.wire_save_look("EXEC_DEFAULT", footprint_id=j2[wires.FOOTPRINT], pad_id=j2[wires.PAD],
                                          material=material(j2).name, name="My red") == {"FINISHED"}
    assert (folder / "my-wires" / "My red.blend").is_file()
    assert wire_libraries.looks("jacket")[0] == ("my|My red", "My red", wire_libraries.MY_WIRES)
    assert setting("J2").look_key == "my|My red"
    assert material(pieces()[("J2", "1", "jacket")]).get("kls_wire_look") == "my|My red"
    # ... a material of the user's own, saved for conductors: J4's conductor takes it
    brass = bpy.data.materials.new("Brass of my own")
    brass.use_nodes = True
    j4 = pieces()[("J4", "1", "conductor")]
    assert bpy.ops.kileido.wire_save_look("EXEC_DEFAULT", footprint_id=j4[wires.FOOTPRINT], pad_id=j4[wires.PAD],
                                          material=brass.name, name="Brass", kind="conductor") == {"FINISHED"}
    assert ("my|Brass", "Brass", wire_libraries.MY_WIRES) in wire_libraries.looks("conductor")
    assert setting("J4").conductor_look_key == "my|Brass" and setting("J4").look_key == ""
    assert material(pieces()[("J4", "1", "conductor")]).get("kls_wire_look") == "my|Brass"
    assert bpy.ops.kileido.wire_save_look("EXEC_DEFAULT", footprint_id=j4[wires.FOOTPRINT], pad_id=j4[wires.PAD],
                                          material="No such material", name="X") == {"CANCELLED"}
    setting("J3").look = "my|My red"
    mine = material(pieces()[("J3", "1", "jacket")])
    assert mine.get("kls_wire_look") == "my|My red" and focus.STEADY_NODE in mine.node_tree.nodes
    assert focus.NODE not in mine.node_tree.nodes  # its stage once, not saved twice
    print("KLS_WIRE_LOOKS_OK")
    kileido.unregister()


main()
