"""Headless Blender check of the Studio column's cameras and their setup file: several
cameras kept where they were put, saved beside the board and loaded with it over a board that
moved, Export and Import, and the terminal render of every camera, from a saved .blend and
from a KiCad board file with no KiCad running (that one needs KiCad 10's Python and kicad-cli)."""

import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import bpy
from mathutils import Matrix

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "blender_addon"))
sys.path.insert(0, str(ROOT))

import kileido  # noqa: E402
from kileido import apply, kicad_cli, poses, state, studio, studio_setup  # noqa: E402
from kileido_bridge.model import snapshot_from_jsonable  # noqa: E402
from kileido_bridge.protocol import snapshot_frames  # noqa: E402


def close(a, b, tolerance=1e-5):
    return all(abs(x - y) <= tolerance for row_a, row_b in zip(a, b) for x, y in zip(row_a, row_b))


def names(scene):
    return [obj.name for obj in studio_setup.cameras_of(scene)]


def root_matrix():
    with state.using(1):
        return poses.root().matrix_world.copy()


def image_size(path):
    image = bpy.data.images.load(str(path))
    size = tuple(image.size)
    bpy.data.images.remove(image)
    return size


def main():
    assert bpy.app.background, "run with Blender --background"
    for obj in [obj for obj in bpy.data.objects if obj.type == "CAMERA"]:  # the factory scene's
        bpy.data.objects.remove(obj)
    kileido.register()
    assert studio_setup.load_with_boards in studio._listeners
    scene = bpy.context.scene
    snapshot = json.loads((ROOT / "tests" / "fixtures" / "synthetic_rf_geometry.kicad_dump.json")
                          .read_text(encoding="utf-8"))
    apply.load_frames(b"".join(snapshot_frames(snapshot_from_jsonable(snapshot))))
    assert state.boards[1].loaded and poses.root() is not None

    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        project = folder / "hat"
        project.mkdir()
        state.boards[1].board_path = str(project / "hat.kicad_pcb")  # where KiCad keeps it
        assert studio_setup.board_file() == project / studio_setup.FILE_NAME

        # Several cameras, added from the view and then put by hand.
        assert bpy.ops.kileido.camera_add() == {"FINISHED"}
        assert bpy.ops.kileido.camera_add() == {"FINISHED"}
        assert names(scene) == ["Camera 1", "Camera 2"] and scene.camera.name == "Camera 2"
        first, second = bpy.data.objects["Camera 1"], bpy.data.objects["Camera 2"]
        second.matrix_world = Matrix.Translation((0.01, -0.02, 0.08)) @ Matrix.Rotation(0.3, 4, "X")
        second.data.lens = 85.0
        second.data.dof.use_dof = True
        second.data.dof.focus_distance = 0.07
        first.data.type, first.data.ortho_scale = "ORTHO", 0.123
        first.hide_render = True
        kept = {obj.name: obj.matrix_world.copy() for obj in (first, second)}

        # The list picks the scene camera, and Frame camera places the picked one only.
        scene.kileido_camera_index = scene.objects.find("Camera 1")
        assert scene.camera == first and scene.kileido_camera_index == scene.objects.find("Camera 1")
        assert bpy.ops.kileido.frame_camera() == {"FINISHED"}
        assert scene.camera == first and "KLS Camera" not in bpy.data.objects
        assert close(second.matrix_world, kept["Camera 2"])  # the other camera stays where it was put
        kept["Camera 1"] = first.matrix_world.copy()
        ortho_scale = first.data.ortho_scale  # Frame camera fits an orthographic camera's scale
        scene.kileido_camera_index = scene.objects.find("Camera 2")
        assert scene.camera == second

        # The light, background and render size go with the cameras.
        scene.kileido_background = "GRADIENT"
        scene.kileido_background_top = (0.2, 0.3, 0.4)
        scene.kileido_light_power = 0.05
        scene.kileido_show_solder, scene.kileido_stencil_mm = True, 0.15  # solder paste, as the 3D view shows it
        scene.render.resolution_x, scene.render.resolution_y = 64, 48
        scene.render.resolution_percentage = 100
        scene.render.engine = "CYCLES"
        scene.cycles.samples = 2

        # Saved beside the board: in the board's frame, and not loaded over this scene again.
        assert bpy.ops.kileido.studio_save() == {"FINISHED"}
        saved = json.loads((project / studio_setup.FILE_NAME).read_text(encoding="utf-8"))
        assert saved["kileidoscope_studio"] == 1 and saved["frame"] == "board"
        assert saved["scene_camera"] == "Camera 2" and [c["name"] for c in saved["cameras"]] == names(scene)
        assert saved["render"]["resolution"] == [64, 48] and saved["studio"]["kileido_background"] == "GRADIENT"
        assert studio_setup.load_with_boards() == []
        at_save = root_matrix()

        # A board made from the template: the cameras gone, the settings back to their defaults,
        # the board standing elsewhere. The setup loads with it, over the board.
        for obj in (first, second):
            studio_setup.remove_camera(scene, obj)
        assert names(scene) == [] and scene.camera is None
        scene.kileido_background = "SOLID"
        scene.kileido_light_power = 0.1
        scene.kileido_show_solder, scene.kileido_stencil_mm = False, 0.12
        scene.render.resolution_x, scene.render.resolution_y = 1920, 1080
        del scene[studio_setup.LOADED_KEY]
        with state.using(1):
            poses.set_shown(offset=(0.03, -0.02, 0.0), angles=(0.0, 0.0, math.pi / 2))
        moved = root_matrix()
        assert not close(moved, at_save)
        assert studio_setup.load_with_boards() == [project / studio_setup.FILE_NAME]
        assert studio_setup.load_with_boards() == []  # once per file and scene
        assert names(scene) == ["Camera 1", "Camera 2"] and scene.camera.name == "Camera 2"
        first, second = bpy.data.objects["Camera 1"], bpy.data.objects["Camera 2"]
        for obj in (first, second):  # where they were over the board, which has moved
            assert close(obj.matrix_world, moved @ at_save.inverted() @ kept[obj.name]), obj.name
        assert second.data.lens == 85.0 and second.data.dof.use_dof
        assert abs(second.data.dof.focus_distance - 0.07) < 1e-6
        assert first.data.type == "ORTHO" and abs(first.data.ortho_scale - ortho_scale) < 1e-6
        assert first.hide_render and not second.hide_render
        assert scene.kileido_background == "GRADIENT" and abs(scene.kileido_light_power - 0.05) < 1e-6
        assert tuple(round(v, 4) for v in scene.kileido_background_top) == (0.2, 0.3, 0.4)
        assert (scene.render.resolution_x, scene.render.resolution_y) == (64, 48)
        assert scene.kileido_show_solder and abs(scene.kileido_stencil_mm - 0.15) < 1e-6

        # Export and Import: a camera with the same name moves back, the others stay.
        other = folder / "elsewhere.json"
        assert bpy.ops.kileido.studio_export(filepath=str(other)) == {"FINISHED"}
        back = second.matrix_world.copy()
        second.matrix_world = Matrix.Translation((0.5, 0.5, 0.5))
        assert bpy.ops.kileido.camera_add() == {"FINISHED"}  # "Camera 3", not in the file
        third = scene.camera.matrix_world.copy()
        assert bpy.ops.kileido.studio_import(filepath=str(other)) == {"FINISHED"}
        assert close(second.matrix_world, back) and close(bpy.data.objects["Camera 3"].matrix_world, third)
        assert scene.camera == second  # the file's scene camera
        broken = folder / "broken.json"
        camera = {"name": "x", "matrix": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]}

        def setup_text(**changes):
            return json.dumps({"kileidoscope_studio": 1, "cameras": [camera], **changes})
        for text in ("not json", "[]", '{"cameras": []}', '{"kileidoscope_studio": 1, "cameras": [{"name": "x"}]}',
                     # what a template from someone else may not ask for, or hold
                     setup_text(render={"resolution": [65536, 65536]}),
                     setup_text(render={"resolution": [8000, 8000], "percentage": 400}),
                     setup_text(render={"samples": 16_777_216}),
                     setup_text(cameras=[{**camera, "name": f"c{index}"} for index in range(65)]),
                     setup_text(cameras=[{**camera, "matrix": [["a", 0, 0, 0]] * 4}]),
                     setup_text(cameras=[{**camera, "dof": [1, 2]}]),
                     setup_text(cameras=[{**camera, "lens": "long"}]),
                     setup_text(studio={"kileido_light_power": {"a": 1}}),
                     setup_text(render=[1]),
                     setup_text(cameras=[{**camera, "lens": 50}]).replace("50", "NaN")):
            broken.write_text(text, encoding="utf-8")
            try:
                studio_setup.read(broken)
            except ValueError:
                continue
            raise AssertionError(f"read {text!r}")
        try:  # in the background an operator's error report is raised
            bpy.ops.kileido.studio_import(filepath=str(broken))
        except RuntimeError as exc:
            assert "cannot read broken.json" in str(exc)
        else:
            raise AssertionError("imported a broken file")
        broken.write_text(setup_text(cameras=[{**camera, "lens": int("9" * 400)}]), encoding="utf-8")
        try:  # an integer too large for a float: a ValueError like the rest, no traceback
            studio_setup.read(broken)
        except ValueError:
            pass
        else:
            raise AssertionError("read a 400-digit lens")
        broken.write_text(setup_text(), encoding="utf-8-sig")  # with a BOM (Windows PowerShell 5.1)
        assert [entry["name"] for entry in studio_setup.read(broken)["cameras"]] == ["x"]

        # Saving checks as loading does: a setup that would not load again is not written.
        kept_text = (project / studio_setup.FILE_NAME).read_text(encoding="utf-8")
        scene.cycles.samples = studio_setup.MAX_SAMPLES + 1
        try:
            bpy.ops.kileido.studio_save()
        except RuntimeError as exc:
            assert "samples" in str(exc), exc
        else:
            raise AssertionError("saved a setup that would not load")
        assert (project / studio_setup.FILE_NAME).read_text(encoding="utf-8") == kept_text
        scene.cycles.samples = 2
        # A name as long as Blender's own goes there and back.
        second.name = second.data.name = "Overview of the whole board from the front left, low, " * 2
        long_name = second.name
        assert len(long_name) > 63 and bpy.ops.kileido.studio_export(filepath=str(other)) == {"FINISHED"}
        assert long_name in [entry["name"] for entry in studio_setup.read(other)["cameras"]]
        second.name = second.data.name = "Camera 2"
        # A setup beside the board that does not load says why in the Studio column.
        (project / studio_setup.FILE_NAME).write_text(setup_text(render={"samples": 10**6}), encoding="utf-8")
        del scene[studio_setup.LOADED_KEY]
        assert studio_setup.load_with_boards() == []
        assert studio_setup.FILE_NAME in studio_setup.problem[0] and "samples" in studio_setup.problem[0]
        (project / studio_setup.FILE_NAME).write_text(kept_text, encoding="utf-8")
        del scene[studio_setup.LOADED_KEY]
        assert studio_setup.load_with_boards() and studio_setup.problem[0] == ""
        # Another board in the same folder owns the setup file: not loaded here, not overwritten.
        (project / "other.kicad_pcb").write_text("", encoding="utf-8")
        (project / studio_setup.FILE_NAME).write_text(json.dumps({**json.loads(kept_text), "board": "other.kicad_pcb"}),
                                                      encoding="utf-8")
        del scene[studio_setup.LOADED_KEY]
        assert studio_setup.load_with_boards() == [] and "other.kicad_pcb's" in studio_setup.problem[0]
        try:
            bpy.ops.kileido.studio_save()
        except RuntimeError as exc:
            assert "other.kicad_pcb's" in str(exc), exc
        else:
            raise AssertionError("overwrote another board's setup")
        # A board of another name that is not in the folder (a project made from a template
        # renames its board): the setup is this board's.
        (project / "other.kicad_pcb").unlink()
        del scene[studio_setup.LOADED_KEY]
        assert studio_setup.load_with_boards() and studio_setup.problem[0] == ""
        (project / studio_setup.FILE_NAME).write_text(kept_text, encoding="utf-8")
        # Every camera its own PNG, also where file names ignore case; no frame number, no device name.

        class Named:
            def __init__(self, name):
                self.name = name
        stems = list(studio_setup.file_stems([Named(name) for name in ("Top", "top", "A/B", "A:B", "Shot #1", "nul")])
                     .values())
        assert stems == ["Top", "top (2)", "A_B", "A_B (2)", "Shot _1", "nul_"], stems
        # A name as long as Blender allows makes a short enough file name, cut on a whole character.
        long_stems = list(studio_setup.file_stems([Named("ü" * 127), Named("ü" * 120)]).values())
        assert all(len(stem.encode("utf-8")) <= studio_setup.MAX_STEM_BYTES + 4 for stem in long_stems), long_stems
        assert long_stems[0] == "ü" * 50 and long_stems[1] == "ü" * 50 + " (2)", long_stems

        # Remove: the scene camera goes, another becomes it.
        assert bpy.ops.kileido.camera_remove() == {"FINISHED"}
        assert names(scene) == ["Camera 1", "Camera 3"] and scene.camera is not None

        # The terminal render, from a saved .blend: every camera not skipped in renders.
        blend = folder / "hat.blend"
        # Off before another file opens: solder's reload handler runs before the boards
        # forget theirs, and finds the board freed (an error of its own, not this feature's).
        scene.kileido_show_solder = False
        bpy.ops.wm.save_as_mainfile(filepath=str(blend))
        out = folder / "out"
        assert studio_setup.command(["--studio", str(folder / "missing.blend")]) == 2
        assert studio_setup.command(["--studio", str(blend), "--output", str(out)]) == 0
        assert sorted(path.name for path in out.iterdir()) == ["Camera 3.png"]  # Camera 1 is skipped
        assert image_size(out / "Camera 3.png") == (64, 48)
        # The same through start.py, as typed in a terminal; the default folder is beside the file.
        result = subprocess.run(
            [bpy.app.binary_path, "--background", "--factory-startup", "--python-exit-code", "1",
             "--python", str(ROOT / "blender_addon" / "start.py"), "--", "--studio", str(blend)],
            capture_output=True, text=True, timeout=300)
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
        assert (folder / "renders" / "Camera 3.png").is_file(), result.stdout[-3000:]
        assert f"KiLeidoscope {kileido.VERSION}" in result.stdout and "Consider sharing!" in result.stdout
        box = studio_setup.banner("1.0.2").splitlines()
        assert len({len(line) for line in box}) == 1 and any("KiLeidoscope 1.0.2" in line for line in box)
        bpy.ops.wm.read_homefile(use_empty=True)
        for obj in [obj for obj in bpy.data.objects]:
            bpy.data.objects.remove(obj)
        bpy.ops.wm.save_as_mainfile(filepath=str(folder / "empty.blend"))
        assert studio_setup.command(["--studio", str(folder / "empty.blend")]) == 1
        check_linux_lookup(folder)
        check_offers()
        check_not_from_here(folder)
        check_board_file(folder)
    print("run_studio_cameras: ok")


def check_offers():
    """Add-ons loaded before KiLeidoscope offer their libraries when its hooks start, as a
    render without a window runs none of their timers: each module naming the hook with an
    offer(). One that fails does not stop the others; one naming another hook is not asked."""
    import types
    from kileido import offers, parts as part_libraries
    asked = []

    def module(name, hook, offer):
        made = types.ModuleType(name)
        made.HOOK, made.offer = hook, offer
        sys.modules[name] = made
        return made
    module("test_offer_good", part_libraries.MODULE_ALIAS,
           lambda: (asked.append("good"), part_libraries.add_library("Offered at start", str(ROOT / "nothing.blend"))))
    module("test_offer_bad", part_libraries.MODULE_ALIAS, lambda: 1 / 0)
    module("test_offer_other", "someone_else", lambda: asked.append("other"))
    try:
        assert offers.ask(part_libraries.MODULE_ALIAS) == ["test_offer_good"] and asked == ["good"]
        assert part_libraries.has_library("Offered at start")
        part_libraries.uninstall()
        part_libraries.install()  # KiLeidoscope's start: the same asking
        assert asked == ["good", "good"] and part_libraries.has_library("Offered at start")
    finally:
        for name in ("test_offer_good", "test_offer_bad", "test_offer_other"):
            del sys.modules[name]
        part_libraries.remove_library("Offered at start")


def check_not_from_here(folder):
    """A program is never taken from the current folder (Windows looks there first): a
    project folder could hold a kicad-cli of its own. Nor from an empty file (a Store alias)."""
    name = "kicad-cli.exe" if sys.platform == "win32" else "kicad-cli"
    here, elsewhere = folder / "project_here", folder / "on_path"
    for place in (here, elsewhere):
        place.mkdir()
    (here / name).write_text("planted", encoding="utf-8")
    (elsewhere / name).write_text("", encoding="utf-8")  # empty: a Store alias, never run
    if sys.platform != "win32":
        os.chmod(here / name, 0o755)
        os.chmod(elsewhere / name, 0o755)
    old_dir, old_path = os.getcwd(), os.environ.get("PATH", "")
    try:
        os.chdir(here)
        os.environ["PATH"] = os.pathsep.join([".", "", str(here), str(elsewhere)])
        assert kicad_cli.on_path("kicad-cli") == "", kicad_cli.on_path("kicad-cli")
        (elsewhere / name).write_text("real", encoding="utf-8")
        assert kicad_cli.on_path("kicad-cli") == str(elsewhere / name)
    finally:
        os.chdir(old_dir)
        os.environ["PATH"] = old_path


def check_linux_lookup(folder):
    """On Linux KiCad's cache folder is "kicad": the plugin's Python is found there."""
    python = folder / "cache" / "kicad" / "10.0" / "python-environments" / kicad_cli.PLUGIN_ID / "bin" / "python3"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    platform, cache = sys.platform, os.environ.get("XDG_CACHE_HOME")
    sys.platform, os.environ["XDG_CACHE_HOME"] = "linux", str(folder / "cache")
    try:
        assert [path.name for path in kicad_cli._plugin_pythons()] == ["python3"]
    finally:
        sys.platform = platform
        if cache is None:
            del os.environ["XDG_CACHE_HOME"]
        else:
            os.environ["XDG_CACHE_HOME"] = cache


def check_board_file(folder):
    """The terminal render of a board file with no KiCad running: the cameras of the setup
    kept beside it, in the board's frame; without a setup, the KiLeidoscope camera."""
    try:
        cli = kicad_cli.executable()
    except RuntimeError:
        cli = ""
    # The check for KiCad's Python runs nothing from the folder the render starts in: a
    # numpy.py there (a project from someone else's template) is not imported.
    planted = folder / "planted"
    planted.mkdir()
    (planted / "numpy.py").write_text(f"open({str(planted / 'RAN')!r}, 'w').close()\n", encoding="utf-8")
    old_dir = os.getcwd()
    os.chdir(planted)
    try:
        python = kicad_cli.kicad_python(cli)
    finally:
        os.chdir(old_dir)
    assert not (planted / "RAN").exists(), "the Python check ran a numpy.py from the current folder"
    if not python:
        # CI installs KiCad 10 and numpy (.github/workflows/test.yml): there this must not be skipped.
        assert not os.environ.get("CI"), "no KiCad Python with pcbnew and numpy in CI"
        print("run_studio_cameras: no KiCad Python with pcbnew and numpy, the board file render is not checked")
        return
    project = folder / "wires"
    project.mkdir()
    for suffix in (".kicad_pcb", ".kicad_pro"):
        (project / f"wire_test{suffix}").write_bytes((ROOT / "tests" / "fixtures" / f"wire_test{suffix}").read_bytes())
    looking_down = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0.12], [0, 0, 0, 1]]  # 12 cm over the board's middle
    (project / studio_setup.FILE_NAME).write_text(json.dumps({
        "kileidoscope_studio": 1, "frame": "board", "scene_camera": "Top",
        "cameras": [{"name": "Top", "matrix": looking_down, "render": True, "type": "PERSP", "lens": 50.0}],
        "studio": {"kileido_background": "SOLID", "kileido_background_color": [0.0, 0.0, 0.0],
                   "kileido_show_solder": True},  # built headless before the render
        "render": {"resolution": [96, 64], "percentage": 100, "engine": "CYCLES", "samples": 2}}), encoding="utf-8")
    result = subprocess.run(
        [bpy.app.binary_path, "--background", "--factory-startup", "--python-exit-code", "1",
         "--python", str(ROOT / "blender_addon" / "start.py"), "--", "--studio", str(project / "wire_test.kicad_pcb")],
        capture_output=True, text=True, timeout=600)
    log = result.stdout[-4000:] + result.stderr[-3000:]
    assert result.returncode == 0, log
    assert "studio setup kileidoscope-studio.json: 1 camera" in result.stdout, log
    render = project / "renders" / "Top.png"
    assert render.is_file(), log
    image = bpy.data.images.load(str(render))
    pixels = list(image.pixels)
    assert tuple(image.size) == (96, 64)
    # Seen from above, the board fills most of the frame; the corner is the black background.
    assert max(pixels[0:3]) < 0.05, pixels[0:3]
    board = sum(1 for index in range(0, len(pixels), 4) if max(pixels[index:index + 3]) > 0.1)
    assert board > 0.5 * 96 * 64, board
    bpy.data.images.remove(image)
    # Options over the setup's: one camera (its name in any case), the size, samples, no background.
    # A camera added to the setup that renders by default is left out with --camera.
    setup = json.loads((project / studio_setup.FILE_NAME).read_text(encoding="utf-8"))
    setup["cameras"].append({**setup["cameras"][0], "name": "Side"})
    (project / studio_setup.FILE_NAME).write_text(json.dumps(setup), encoding="utf-8")
    result = subprocess.run(
        [bpy.app.binary_path, "--background", "--factory-startup", "--python-exit-code", "1",
         "--python", str(ROOT / "blender_addon" / "start.py"), "--", "--studio", str(project / "wire_test.kicad_pcb"),
         "--camera", "top", "--resolution", "80x40", "--samples", "3", "--transparent", "--solder", "off",
         "--components", "off", "--output", str(project / "options")],
        capture_output=True, text=True, timeout=600)
    log = result.stdout[-4000:] + result.stderr[-3000:]
    assert result.returncode == 0, log
    assert "rendering 1 camera with Cycles, 3 samples, 80x40" in result.stdout, log
    assert sorted(path.name for path in (project / "options").iterdir()) == ["Top.png"], log
    image = bpy.data.images.load(str(project / "options" / "Top.png"))
    assert tuple(image.size) == (80, 40) and image.pixels[3] == 0.0  # the corner: transparent
    bpy.data.images.remove(image)
    # A render that fails says so in its exit code, without Blender's --python-exit-code: a
    # jobset's only sign. Here the output folder cannot be made (a file is in its way).
    (project / "blocked").write_text("", encoding="utf-8")
    result = subprocess.run(
        [bpy.app.binary_path, "--background", "--factory-startup", "--python",
         str(ROOT / "blender_addon" / "start.py"), "--", "--studio", str(project / "wire_test.kicad_pcb"),
         "--output", str(project / "blocked" / "renders")],
        capture_output=True, text=True, timeout=600)
    assert result.returncode == 4 and "the render failed" in result.stderr, result.stderr[-2000:]
    # One camera that cannot be saved (a folder has its PNG's name) does not stop the other.
    (project / "half" / "Side.png").mkdir(parents=True)
    result = subprocess.run(
        [bpy.app.binary_path, "--background", "--factory-startup", "--python",
         str(ROOT / "blender_addon" / "start.py"), "--", "--studio", str(project / "wire_test.kicad_pcb"),
         "--samples", "1", "--output", str(project / "half")],
        capture_output=True, text=True, timeout=600)
    assert result.returncode == 4 and "1 of 2 cameras not rendered: Side" in result.stderr, result.stderr[-2000:]
    assert (project / "half" / "Top.png").is_file()
    board = str(project / "wire_test.kicad_pcb")

    def terminal(*arguments):
        return subprocess.run([bpy.app.binary_path, "--background", "--factory-startup", "--python",
                               str(ROOT / "blender_addon" / "start.py"), "--", *arguments],
                              capture_output=True, text=True, timeout=600)
    # Each exit code as the guide gives it.
    for arguments, code, message in (
            (["--studio", board, "--camera", "Nope"], 1, "no camera named Nope"),
            (["--studio", board, "--parts", "Nope"], 2, "no part library named 'Nope'"),  # before the board loads
            (["--studio", board, "--resolution", "big"], 2, "WIDTHxHEIGHT"),
            (["--studio", board, "--engine", "unreal"], 2, "invalid choice"),
            (["--studio", str(project / studio_setup.FILE_NAME)], 2, "is not a KiCad board")):
        result = terminal(*arguments)
        assert result.returncode == code and message in result.stdout + result.stderr, (arguments, result.returncode,
                                                                                       result.stderr[-2000:])
    # A project file renders its board, and --studio=FILE is taken as --studio FILE.
    result = terminal(f"--studio={project / 'wire_test.kicad_pro'}", "--camera", "Top", "--samples", "1",
                      "--output", str(project / "from_project"))
    assert result.returncode == 0 and (project / "from_project" / "Top.png").is_file(), result.stderr[-2000:]
    # A setup that does not load stops the render and names the file.
    kept_setup = (project / studio_setup.FILE_NAME).read_text(encoding="utf-8")
    (project / studio_setup.FILE_NAME).write_text(json.dumps({**json.loads(kept_setup), "render": {"samples": 10**6}}),
                                                  encoding="utf-8")
    result = terminal("--studio", board)
    assert result.returncode == 3 and studio_setup.FILE_NAME in result.stderr, result.stderr[-2000:]
    (project / studio_setup.FILE_NAME).write_text(kept_setup, encoding="utf-8")
    # Without a setup beside it: the KiLeidoscope camera frames the board.
    (project / studio_setup.FILE_NAME).unlink()
    studio_setup.load_board(project / "wire_test.kicad_pcb")
    scene = bpy.context.scene
    assert scene.camera is not None and scene.camera.name == "KLS Camera"
    assert state.boards[1].loaded  # its path resolved (macOS: /var is /private/var)
    assert Path(state.boards[1].board_path) == (project / "wire_test.kicad_pcb").resolve()
    assert [obj.name for obj in studio_setup.cameras_of(scene)] == ["KLS Camera"]  # not the startup file's
    # The options on their own: Eevee and its samples, solder paste, the components hidden and back.
    # The parts' models, or the boxes standing in for them where KiCad's 3D library is not
    # installed (a Linux KiCad without its models): the Components row has both.
    from kileido import layers
    # Some boxes are left out of renders already (a footprint without any model): those that
    # render are the ones --components switches.
    parts = [obj for obj in scene.objects
             if layers.row_of(obj) in ("Components", "Placeholders") and not obj.hide_render]
    assert parts
    options = studio_setup._parser().parse_args(
        ["--studio", "board", "--engine", "eevee", "--samples", "5", "--solder", "on", "--components", "off"])
    assert studio_setup.apply_options(scene, options)
    assert "EEVEE" in scene.render.engine and scene.eevee.taa_render_samples == 5
    assert scene.kileido_show_solder and all(obj.hide_render for obj in parts)
    on = studio_setup._parser().parse_args(["--studio", "board", "--components", "on", "--engine", "cycles"])
    assert studio_setup.apply_options(scene, on) and scene.render.engine == "CYCLES"
    assert not any(obj.hide_render for obj in parts)
    # --parts: one library for every part, this render only; the saved choices stay as they are.
    from kileido import parts as part_libraries, settings
    saved = json.dumps(settings.read(), sort_keys=True)
    for name, key in (("kicad", part_libraries.KICAD), ("my PARTS", part_libraries.MY_KEY)):
        choice = studio_setup._parser().parse_args(["--studio", "board", "--parts", name])
        assert studio_setup.apply_options(scene, choice)
        assert part_libraries.default() == key and part_libraries.choices() == {}
    try:
        studio_setup.part_library("Nope")
    except ValueError as exc:
        assert "no part library named 'Nope'" in str(exc) and "kicad" in str(exc)
    else:
        raise AssertionError("an unknown part library was taken")
    part_libraries.use_for_render(None)
    assert json.dumps(settings.read(), sort_keys=True) == saved  # nothing saved


main()
