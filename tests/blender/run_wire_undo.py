"""Headless Blender checks that Ctrl+Z and redo keep the boards (undo.py): each board takes
its data back by name after the step, nothing is built anew, and KiCad is asked for a board
again only when the step took back a change KiCad sent, or took the board away.

On the wire test board (run_wires.py), with a second copy of it in slot 2:
- a gauge change, undone and redone: the wire's settings and its built objects (their key) go
  back and forth together, both boards stay, no request to KiCad;
- a wire's path bent by hand, undone and redone: its end point and Length go back and forth;
- reflowed solder switched off, undone and redone: the solder builds again on the board kept;
- a wire built anew with no undo step after an undo (a KiCad edit's way), then an undo: Blender
  keeps going (Blender 5.1.0 crashed on a mesh swapped onto a wire) and the wire goes back;
- a KiCad change (a full snapshot) after an undo step, then an undo past it: the board stays,
  KiCad is asked for it once, and the board it sends applies;
- undone past the boards' first loads: each board starts over, asking KiCad for it once.

Timers do not run headless: `step` runs undo._remade and wire_paths._rewire as the GUI's
timers would.

blender --background --factory-startup --python tests/blender/run_wire_undo.py
"""

import json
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
from kileido import apply, cosmetics, kicad_cli, live, solder, state, undo, wire_libraries, wire_paths, wires  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402  (no kipy import)
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "wire_test.kicad_dump.json"
SECOND = "second-copy.kicad_pcb"  # the copy in slot 2: its own board path


def frames(path=""):
    return b"".join(snapshot_frames(snapshot_from_jsonable(json.loads(FIXTURE.read_text(encoding="utf-8"))),
                                    board_path=path))


def setting(reference, number="1"):
    return next(item for label, item in wires.listing() if label.startswith(f"{reference} pad {number} "))


def jacket(reference, number="1"):
    item = setting(reference, number)
    return next(obj for obj in state.board.collection.all_objects
                if obj.get(wires.FOOTPRINT) == item.footprint_id and obj.get(wires.PAD) == item.pad_id
                and obj.get(wires.PIECE) == "jacket")


def path_end(reference):
    item = setting(reference)
    path = wire_paths.find(item.footprint_id, item.pad_id)
    return np.array(path.data.splines[0].bezier_points[-1].co)


def step(operator):
    operator()
    undo._remade()  # (the GUI's timers after the step: what the step took away made again, then the
    wire_paths._rewire()  # wires' notes)


def alive():
    """Both boards loaded, their data live (no ReferenceError) and drawn into the panel."""
    for slot in (1, 2):
        with state.using(slot):
            assert state.board.collection is not None, slot
            assert state.board.collection.name and len(state.board.collection.all_objects) > 10, slot
            assert all(material.name for material in state.board.materials.values()), slot
            assert all(group.name for group in state.board.groups.values()), slot
            assert not state.board.drop_if_freed("check"), slot  # what the panel draw does after a step
            cosmetics.visible_layers()


def main():
    assert bpy.app.background
    folder = Path(tempfile.mkdtemp(prefix="kls_wire_undo_"))
    kicad_cli.cache_root = lambda: folder / "cache" / "exports"  # never the user's settings or My wires
    kileido.register()
    wire_libraries.set_my_wires_folder(folder / "my-wires")
    asked = []  # (slot) of each live.request_resync (no KiCad here)
    live.request_resync = lambda adopt=False: asked.append(state.board.slot)
    try:
        scene = bpy.context.scene
        scene.kileido_show_solder = True
        scene.kileido_solder_reflowed = True
        bpy.ops.ed.undo_push(message="empty")
        apply.load_frames(frames())
        bpy.ops.ed.undo_push(message="board 1")
        with state.using(2):
            apply.load_frames(frames(SECOND))
        assert state.boards[2].collection.name != state.boards[1].collection.name
        bpy.ops.ed.undo_push(message="board 2")
        alive()

        # A gauge change: undone and redone, the settings and the built objects go together
        before = jacket("J2")[wires.KEY]
        setting("J2").gauge = "AWG22"
        after = jacket("J2")[wires.KEY]
        assert after != before
        bpy.ops.ed.undo_push(message="gauge")
        step(bpy.ops.ed.undo)
        alive()
        assert setting("J2").gauge != "AWG22" and jacket("J2")[wires.KEY] == before
        assert asked == [], asked
        step(bpy.ops.ed.redo)
        alive()
        assert setting("J2").gauge == "AWG22" and jacket("J2")[wires.KEY] == after
        assert asked == [], asked

        # A path bent by hand: its end point and Length go back, then come again
        straight, length = path_end("J4"), setting("J4").length_mm
        item = setting("J4")
        path = wire_paths.find(item.footprint_id, item.pad_id)
        point = path.data.splines[0].bezier_points[-1]
        move = Vector((-12e-3, 4e-3, 6e-3))
        point.co, point.handle_left, point.handle_right = point.co + move, point.handle_left + move, point.handle_right + move
        path.data.update_tag()
        wire_paths._sync()
        bent, bent_length = path_end("J4"), setting("J4").length_mm
        assert np.linalg.norm(bent - straight) > 5e-3 and abs(bent_length - length) > 1.0, (bent_length, length)
        bpy.ops.ed.undo_push(message="bend")
        step(bpy.ops.ed.undo)
        alive()
        assert np.allclose(path_end("J4"), straight, atol=1e-7) and abs(setting("J4").length_mm - length) < 1e-6
        step(bpy.ops.ed.redo)
        alive()
        assert np.allclose(path_end("J4"), bent, atol=1e-7) and abs(setting("J4").length_mm - bent_length) < 1e-6
        assert asked == [], asked

        # Reflowed solder switched off, undone and redone: it builds again on the board kept (the
        # scene is read afresh after each step: the step frees the old one's Python struct)
        joints = solder.last_build("THT")["joints"]
        bpy.context.scene.kileido_solder_reflowed = False
        bpy.ops.ed.undo_push(message="solder off")
        step(bpy.ops.ed.undo)
        alive()
        assert bpy.context.scene.kileido_solder_reflowed
        solder.refresh()
        assert solder.last_build("THT")["joints"] == joints
        step(bpy.ops.ed.redo)
        alive()
        assert not bpy.context.scene.kileido_solder_reflowed
        solder.refresh()
        assert asked == [], asked

        # A wire built anew with no undo step after an undo (as a KiCad edit does, from a timer), then
        # an undo: Blender keeps going (a new mesh swapped onto a wire then crashed Blender 5.1.0: wires
        # are built again in place), and the wire goes back with the step
        original = jacket("J2")[wires.KEY]
        bpy.ops.ed.undo_push(message="mark")
        setting("J1").colour = "WHITE"
        bpy.ops.ed.undo_push(message="white")
        step(bpy.ops.ed.undo)
        setting("J2").gauge = "AWG20"  # (no push)
        assert jacket("J2")[wires.KEY] != original
        step(bpy.ops.ed.undo)
        alive()
        assert setting("J2").gauge == "AWG22" and jacket("J2")[wires.KEY] == original
        assert asked == [], asked

        # KiCad sends the board (a change) after an undo step; then an undo past it: the board
        # stays, KiCad is asked for it once (slot 1 only), and what it sends applies
        bpy.ops.ed.undo_push(message="before KiCad's change")
        stamp = state.boards[1].frame_stamp
        apply.load_frames(frames())
        assert state.boards[1].frame_stamp > stamp and state.boards[1].collection[undo.STAMP] == state.boards[1].frame_stamp
        setting("J3").colour = "BLUE"
        bpy.ops.ed.undo_push(message="colour")
        step(bpy.ops.ed.undo)
        alive()
        assert asked == [1], asked
        apply.load_frames(frames())  # KiCad answers
        alive()
        asked.clear()

        # Undone past the boards' first loads: each starts over, asking KiCad once (slot 2's load came
        # later, so it goes first; on the way back, the step before KiCad's answer asks slot 1 too)
        for _ in range(40):
            if state.boards[1].collection is None:
                break
            step(bpy.ops.ed.undo)
        assert state.boards[1].collection is None and state.boards[2].collection is None
        assert asked[-2:] == [2, 1] and set(asked) == {1, 2}, asked
        print("KLS_WIRE_UNDO_OK")
    finally:
        kileido.unregister()


main()
