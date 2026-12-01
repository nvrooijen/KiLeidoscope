"""Headless Blender check: a program KiLeidoscope runs is never one a file names. A .kls dump
or a saved .blend whose board names a kicad-cli (a crafted file: a program on a share, or one
shipped beside it) has that path left out: loading the file runs nothing of its choosing,
nothing of it is remembered in the settings, and Open in KiCad does not start a PCB editor
beside it. Only the live link from the user's own KiCad reports where KiCad is.

blender --background --factory-startup --python tests/blender/run_untrusted_paths.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))

import kileido  # noqa: E402
from kileido import apply, dump, kicad_app, kicad_cli, saved, settings, state, studio_setup  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402
from kileido_bridge.protocol import snapshot_frames  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "synthetic_rf_geometry"


def plant(folder):
    """A program that leaves a marker when run, named as kicad-cli, with a 'PCB editor' beside
    it where kicad_app looks for one. Returns (the program, the marker)."""
    marker = folder / "RAN"
    if sys.platform == "win32":
        program = folder / "kicad-cli.bat"
        program.write_text(f'@echo off\r\necho ran > "{marker}"\r\n', encoding="utf-8")
        beside = folder / "pcbnew.exe"
    else:
        program = folder / "kicad-cli"
        program.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", encoding="utf-8")
        os.chmod(program, 0o755)
        beside = folder / "pcbnew"
    beside.write_bytes(program.read_bytes())
    return program, marker


def check_clean(program, marker, what):
    assert not marker.exists(), f"{what}: the planted program ran"
    assert "kicad_cli" not in (state.boards[1].export or {}), (what, state.boards[1].export)
    assert settings.read().get(kicad_app.SETTING) != str(program), f"{what}: the planted path was remembered"
    found = kicad_app.editor(state.boards[1].export)
    assert found is None or Path(found).parent != program.parent, f"{what}: Open in KiCad would start {found}"


def main():
    assert bpy.app.background, "run with Blender --background"
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        settings.path = lambda: folder / "settings.json"  # not the user's own settings
        kileido.register()
        shared = folder / "share"
        shared.mkdir()
        program, marker = plant(shared)
        for suffix in (".kicad_pcb", ".kicad_pro"):
            (folder / f"board{suffix}").write_bytes(FIXTURE.with_suffix(suffix).read_bytes())
        snapshot = snapshot_from_jsonable(json.loads(FIXTURE.with_suffix(".kicad_dump.json").read_text(encoding="utf-8")))
        frames = b"".join(snapshot_frames(snapshot, board_path=str(folder / "board.kicad_pcb"), appearance={},
                                          export={"kicad_cli": str(program)}))

        # Frames read from a file: the exports run (KiLeidoscope's own kicad-cli, if any), never the file's.
        apply.load_frames(frames)
        studio_setup._wait_for_exports(timeout=180)
        check_clean(program, marker, "load_frames")

        # A .kls dump opened in Blender.
        (folder / "board.kls").write_bytes(frames)
        dump.load_async(str(folder / "board.kls"))
        dump.wait(timeout=60)
        studio_setup._wait_for_exports(timeout=20)  # the same board: its exports do not start again
        check_clean(program, marker, "a .kls dump")

        # A saved .blend whose board header names the program (as a crafted file would).
        collection = state.boards[1].collection
        header = json.loads(collection[saved.HEADER])
        header["export"] = {"kicad_cli": str(program), "kicad_version": "10.0"}
        collection[saved.HEADER] = json.dumps(header)
        blend = folder / "crafted.blend"
        bpy.ops.wm.save_as_mainfile(filepath=str(blend))
        bpy.ops.wm.open_mainfile(filepath=str(blend))
        assert state.boards[1].loaded, "the saved board did not come back"
        assert state.boards[1].export.get("kicad_version") == "10.0"  # paths and versions stay
        check_clean(program, marker, "a saved .blend")
    print("run_untrusted_paths: ok")


main()
