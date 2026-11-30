"""The Studio column's cameras, and the setup file that keeps them with the board.

A setup is the scene's cameras, the Studio column's light and background settings, the
solder paste (Thickness (3D)) and the render size, engine and samples, in a small JSON file. Saved beside the board
(`kileidoscope-studio.json` in its KiCad project folder) it loads by itself when that board
opens, so a KiCad template made from the project brings its cameras along. Export and Import
write and read one anywhere.

A camera is kept where it was put, in the board's frame: the picked board's root space
(KiCad's X and Y around the outline's middle, z 0 at the bottom face, metres; poses.py). It
comes back at the same place over the board, wherever the board stands in the scene. Saved
with no board shown, it is kept in world space.

`command` is the terminal render: a KiCad board, read with no KiCad running (`load_board`),
or a saved .blend, every camera rendered to a PNG.
"""

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

import bpy
from mathutils import Matrix

from . import poses
from .state import SLOTS, boards, picked, using

FILE_NAME = "kileidoscope-studio.json"
FORMAT = 1  # the file's layout; a later one only adds keys, and a reader skips keys it doesn't know
LOADED_KEY = "kls_studio_loaded"  # on the scene: the setup files loaded with their board (JSON list)
NEW_NAME = "Camera"  # a camera added in the Studio column: "Camera 1", "Camera 2", ...
SETTINGS = ("kileido_light_power", "kileido_fill_color", "kileido_reflections", "kileido_background",
            "kileido_background_color", "kileido_background_top",
            "kileido_show_solder", "kileido_solder_reflowed", "kileido_stencil_mm")  # solder paste: Thickness (3D)
LENS = ("type", "lens_unit", "lens", "ortho_scale", "sensor_fit", "sensor_width", "sensor_height",
        "shift_x", "shift_y", "clip_start", "clip_end")  # in this order: the type before its numbers
DOF = ("use_dof", "focus_distance", "aperture_fstop")
_LENS_WORDS = {"type", "lens_unit", "sensor_fit"}  # the rest of LENS are numbers
MAX_CAMERAS = 64  # a setup's limits: what may be asked of a render (studio_setup._check)
MAX_SIDE_PX = 16384
MAX_SAMPLES = 16384
_UNSAFE = re.compile(r'[\\/:*?"<>|#\x00-\x1f]')  # not allowed in a Windows file name; # is Blender's frame number
_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$")  # Windows device names
MAX_NAME_BYTES = 255  # Blender 5's longest object name
MAX_STEM_BYTES = 100  # a PNG's name at most (a 255-byte name in a deep folder is too long a path on Windows)
problem = [""]  # why the setup beside a board did not load (the Studio column shows it), "" when it did
EXPORT_TIMEOUT_S = 900  # the terminal render waits this long for a board's models and overlays
DEFAULT_SAMPLES = 128  # Cycles samples for a board rendered without a studio setup (denoised)


# --- The cameras ---------------------------------------------------------------------------------

def cameras_of(scene):
    """The scene's cameras, by name."""
    return sorted((obj for obj in scene.objects if obj.type == "CAMERA"), key=lambda obj: obj.name)


def new_camera(scene):
    """A new camera in `scene`, "Camera N" with the first N free, made the scene camera."""
    number = 1
    while f"{NEW_NAME} {number}" in bpy.data.objects:
        number += 1
    name = f"{NEW_NAME} {number}"
    obj = bpy.data.objects.new(name, bpy.data.cameras.new(name))
    scene.collection.objects.link(obj)
    scene.camera = obj
    return obj


def remove_camera(scene, obj):
    """Delete camera `obj`; the scene camera becomes another of its cameras, or none."""
    data = obj.data
    bpy.data.objects.remove(obj)
    if data is not None and data.users == 0:
        bpy.data.cameras.remove(data)
    if scene.camera is None:
        scene.camera = next(iter(cameras_of(scene)), None)


# --- The board's frame ---------------------------------------------------------------------------

def _frame_slot():
    """The board a setup is kept over: the picked one, else the first shown; None without."""
    return next((slot for slot in (picked(), *SLOTS) if boards[slot].loaded), None)


def _board_to_world(slot):
    """Board `slot`'s root space -> world; None when it has no root (no board shown)."""
    if slot is None or not boards[slot].loaded:
        return None
    with using(slot):
        root = poses.root()
        return root.matrix_world.copy() if root is not None else None


# --- The setup -----------------------------------------------------------------------------------

def _plain(value):
    """A Blender value as JSON: numbers, strings and lists of numbers."""
    if isinstance(value, (bool, int, float, str)) or value is None:
        return value
    return [float(item) for item in value]  # a colour or vector


def _samples(scene):
    engine = scene.render.engine
    if engine == "CYCLES":
        return scene.cycles.samples
    eevee = getattr(scene, "eevee", None)
    return getattr(eevee, "taa_render_samples", None) if "EEVEE" in engine else None


def setup(scene):
    """The scene's setup as a JSON-ready dict: its cameras placed in the board's frame."""
    from . import VERSION  # the package imports this module
    slot = _frame_slot()
    to_world = _board_to_world(slot)
    to_frame = to_world.inverted() if to_world is not None else Matrix.Identity(4)
    cameras = []
    for obj in cameras_of(scene):
        data = obj.data
        entry = {"name": obj.name,
                 "matrix": [[round(value, 9) for value in row] for row in to_frame @ obj.matrix_world],
                 "render": not obj.hide_render}
        entry.update({key: _plain(getattr(data, key)) for key in LENS})
        entry["dof"] = {key: _plain(getattr(data.dof, key)) for key in DOF}
        cameras.append(entry)
    render = scene.render
    return {
        "kileidoscope_studio": FORMAT,
        "saved_by": f"KiLeidoscope {VERSION}",
        "frame": "board" if to_world is not None else "world",
        "board": boards[slot].board_name if to_world is not None else "",
        "scene_camera": scene.camera.name if scene.camera is not None and scene.camera.type == "CAMERA" else "",
        "cameras": cameras,
        "studio": {name: _plain(getattr(scene, name)) for name in SETTINGS if hasattr(scene, name)},
        "render": {"resolution": [render.resolution_x, render.resolution_y],
                   "percentage": render.resolution_percentage,
                   "engine": render.engine, "samples": _samples(scene)},
    }


def write(path, scene):
    """Save the scene's setup to `path`, checked as a load checks it (`_check`): a setup
    that would not load again is not written (ValueError says why, e.g. more samples than
    a setup may ask). Returns the number of cameras saved."""
    data = setup(scene)
    _check(data)
    Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    problem[0] = ""
    return len(data["cameras"])


def _not_a_number(text):
    raise ValueError(f"{text} is not a number a setup may hold")


def _number(value, what, low=-1e9, high=1e9):
    """A finite number in [low, high] (not a bool), else ValueError naming `what`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not low <= value <= high:
        raise ValueError(f"{what} is not a number from {low:g} to {high:g}")
    return value


def _whole(value, what, low, high):
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{what} is not a whole number")
    return _number(value, what, low, high)


def _check(data):
    """Every value a setup gives is of the kind and size it may be, so a file that came with
    someone else's template can neither break a load halfway nor ask for a render that takes
    hours (a 16k by 16k image of 16k samples is the most it may ask). ValueError says what."""
    cameras = data.get("cameras", [])
    if not isinstance(cameras, list) or len(cameras) > MAX_CAMERAS:
        raise ValueError(f"its cameras are not a list of at most {MAX_CAMERAS}")
    for entry in cameras:
        if (not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]
                or len(entry["name"].encode("utf-8")) > MAX_NAME_BYTES):
            raise ValueError(f"a camera without a name (of at most {MAX_NAME_BYTES} bytes, as Blender's)")
        name = entry["name"]
        matrix = entry.get("matrix")
        if not isinstance(matrix, list) or len(matrix) != 4 or any(not isinstance(row, list) or len(row) != 4
                                                                   for row in matrix):
            raise ValueError(f"camera {name!r} has no 4x4 matrix")
        for row in matrix:
            for value in row:
                _number(value, f"camera {name!r}'s matrix", -1e4, 1e4)
        for key in LENS:
            if key in entry:
                if key in _LENS_WORDS:
                    if not isinstance(entry[key], str):
                        raise ValueError(f"camera {name!r}'s {key} is not a word")
                else:
                    _number(entry[key], f"camera {name!r}'s {key}", 0 if key not in ("shift_x", "shift_y") else -1e3)
        dof = entry.get("dof", {})
        if not isinstance(dof, dict):
            raise ValueError(f"camera {name!r}'s depth of field is not a table")
        for key, value in dof.items():
            if key == "use_dof":
                if not isinstance(value, bool):
                    raise ValueError(f"camera {name!r}'s use_dof is not true or false")
            elif key in DOF:
                _number(value, f"camera {name!r}'s {key}", 0)
        if not isinstance(entry.get("render", True), bool):
            raise ValueError(f"camera {name!r}'s render is not true or false")
    for key in ("frame", "scene_camera", "board"):
        if not isinstance(data.get(key, ""), str):
            raise ValueError(f"its {key} is not text")
    studio = data.get("studio", {})
    if not isinstance(studio, dict):
        raise ValueError("its studio settings are not a table")
    for key, value in studio.items():
        if isinstance(value, list):
            if len(value) not in (3, 4):
                raise ValueError(f"its {key} is not a colour")
            for part in value:
                _number(part, f"its {key}", 0, 1e3)
        elif not isinstance(value, (str, bool)):
            _number(value, f"its {key}", 0, 1e6)
    render = data.get("render", {})
    if not isinstance(render, dict):
        raise ValueError("its render settings are not a table")
    side = 0  # the image's longer side before the percentage; 0: the file gives no size
    if "resolution" in render:
        size = render["resolution"]
        if not isinstance(size, list) or len(size) != 2:
            raise ValueError("its resolution is not a width and a height")
        side = max(_whole(value, "its resolution", 16, MAX_SIDE_PX) for value in size)
    percentage = _whole(render.get("percentage", 100), "its resolution percentage", 1, 400)
    if side * percentage / 100 > MAX_SIDE_PX:
        raise ValueError(f"its image would be more than {MAX_SIDE_PX} pixels wide or high")
    if render.get("samples") is not None:
        _whole(render["samples"], "its samples", 1, MAX_SAMPLES)
    if not isinstance(render.get("engine", ""), str):
        raise ValueError("its render engine is not text")


def read(path):
    """A setup file, checked (`_check`): ValueError when it is not one, or holds a value
    it may not."""
    try:
        # utf-8-sig: a file saved with a BOM (Windows PowerShell 5.1, older Notepad) reads too
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"), parse_constant=_not_a_number)  # NaN, Infinity
        if not isinstance(data, dict) or not isinstance(data.get("kileidoscope_studio"), int):
            raise ValueError("not a KiLeidoscope studio setup")
        _check(data)
    except json.JSONDecodeError as exc:
        raise ValueError(f"not JSON ({exc})") from None
    except (OverflowError, RecursionError):  # a number too large for a float, nesting too deep
        raise ValueError("it holds a value no setup has") from None
    except UnicodeDecodeError:
        raise ValueError("it is not a text file") from None
    return data


def _set(owner, name, value):
    """Set one value the file gave; a value this Blender doesn't take is left as it is."""
    try:
        setattr(owner, name, value)
    except (AttributeError, TypeError, ValueError):
        pass


def apply(data, scene, slot=None):
    """Put a setup (from `read`) into `scene`: each camera by name, made when missing and
    otherwise moved and changed in place (cameras the setup doesn't name stay as they are),
    placed over board `slot` (default: the picked board); the light and background settings
    and the render size. Returns the cameras placed."""
    to_world = None
    if data.get("frame") == "board":
        to_world = _board_to_world(_frame_slot() if slot is None else slot)
    to_world = to_world if to_world is not None else Matrix.Identity(4)
    placed = []
    for entry in data.get("cameras", []):
        name = entry["name"]
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "CAMERA":
            obj = bpy.data.objects.new(name, bpy.data.cameras.new(name))
        if scene.objects.get(obj.name) is None:
            scene.collection.objects.link(obj)
        camera = obj.data
        for key in LENS:
            if key in entry:
                _set(camera, key, entry[key])
        for key, value in (entry.get("dof") or {}).items():
            if key in DOF:
                _set(camera.dof, key, value)
        obj.matrix_world = to_world @ Matrix(entry["matrix"])
        obj.hide_render = not entry.get("render", True)
        placed.append(obj)
    chosen = scene.objects.get(data.get("scene_camera") or "")
    if chosen is not None and chosen.type == "CAMERA":
        scene.camera = chosen
    elif placed and (scene.camera is None or scene.camera.type != "CAMERA"):
        scene.camera = placed[0]
    for name, value in (data.get("studio") or {}).items():
        if name in SETTINGS and hasattr(scene, name):
            _set(scene, name, value)
    _apply_render(scene, data.get("render") or {})
    problem[0] = ""
    return placed


def _apply_render(scene, render_data):
    render = scene.render
    size = render_data.get("resolution")
    if isinstance(size, list) and len(size) == 2:
        _set(render, "resolution_x", int(size[0]))
        _set(render, "resolution_y", int(size[1]))
    if "percentage" in render_data:
        _set(render, "resolution_percentage", int(render_data["percentage"]))
    if render_data.get("engine"):
        _set(render, "engine", render_data["engine"])  # an engine this Blender lacks: kept as it is
    samples = render_data.get("samples")
    if isinstance(samples, int) and samples > 0:
        if render.engine == "CYCLES":
            _set(scene.cycles, "samples", samples)
        elif "EEVEE" in render.engine and getattr(scene, "eevee", None) is not None:
            _set(scene.eevee, "taa_render_samples", samples)


# --- Kept beside the board -----------------------------------------------------------------------

def board_file(slot=None):
    """The setup file kept beside board `slot` (default: the picked board), in the folder of
    its KiCad board file: None when the board has no saved file there."""
    slot = _frame_slot() if slot is None else slot
    if slot is None or not boards[slot].board_path:
        return None
    folder = Path(boards[slot].board_path).parent
    return folder / FILE_NAME if folder.is_dir() else None


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def _loaded(scene):
    try:
        return set(json.loads(scene.get(LOADED_KEY, "[]")))
    except (TypeError, ValueError):
        return set()


def _note_loaded(scene, path):
    scene[LOADED_KEY] = json.dumps(sorted(_loaded(scene) | {_key(path)}))


def owner_elsewhere(path, data, board_name):
    """The other board a setup beside `board_name` was saved for, when that board is in the
    same folder, else "". One folder keeps one setup file: two boards there would share it.
    A setup saved for a board that is not there (a project made from a template renames its
    board) is this board's."""
    saved = data.get("board") or ""
    if not saved or not board_name or saved.casefold() == board_name.casefold():
        return ""
    return saved if (Path(path).parent / saved).is_file() else ""


def save_with_board(scene):
    """Save the setup beside the picked board. Returns (path, cameras saved); path None
    when the board has no saved file to keep it beside. ValueError, and nothing written,
    when the setup file there belongs to another board in the same folder."""
    path = board_file()
    if path is None:
        return None, 0
    slot = _frame_slot()
    if path.is_file():
        try:
            other = owner_elsewhere(path, read(path), boards[slot].board_name)
        except (OSError, ValueError):  # a setup that does not read is replaced
            other = ""
        if other:
            raise ValueError(f"the {FILE_NAME} in this folder is {other}'s, another board here; "
                             f"save this board's with Export instead")
    count = write(path, scene)
    _note_loaded(scene, path)  # this scene has it already: not loaded over it again
    return path, count


def load_with_boards(scene=None):
    """Board updates settled (the studio hook's listener): a board shown whose folder keeps a
    setup this scene hasn't loaded yet gets it, placed over that board. Once per file and
    scene, also through a saved .blend; a setup changed since comes back with Import.
    Returns the files loaded."""
    scene = scene or bpy.context.scene
    done = []
    for slot in SLOTS:
        if not boards[slot].loaded:
            continue
        path = board_file(slot)
        if path is None or not path.is_file() or _key(path) in _loaded(scene):
            continue
        _note_loaded(scene, path)  # first: a file that doesn't read is not tried after every edit
        try:
            data = read(path)
            other = owner_elsewhere(path, data, boards[slot].board_name)
            if other:
                raise ValueError(f"it is {other}'s, another board in this folder (Import loads it anyway)")
        except (OSError, ValueError) as exc:
            problem[0] = f"{path.name} beside {boards[slot].board_name or 'the board'}: {exc}"
            print(f"KiLeidoscope: studio setup {path} not loaded: {exc}", flush=True)
            continue
        placed = apply(data, scene, slot)
        print(f"KiLeidoscope: studio setup loaded from {path} ({len(placed)} cameras)", flush=True)
        done.append(path)
    return done


# --- Rendering every camera ----------------------------------------------------------------------

def file_stem(name):
    """A camera's name as a file name: no character a file name may not hold (nor #, which
    Blender would turn into the frame number), no Windows device name."""
    stem = _UNSAFE.sub("_", name).strip(" .")
    if len(stem.encode("utf-8")) > MAX_STEM_BYTES:  # a long name: cut on a whole character
        stem = stem.encode("utf-8")[:MAX_STEM_BYTES].decode("utf-8", "ignore").strip(" .")
    stem = stem or "camera"
    return f"{stem}_" if _RESERVED.match(stem) else stem


def file_stems(cameras):
    """{camera: its file name}, each different even where file names ignore case (Windows,
    macOS): "Top" and "top", or "A/B" and "A:B", get "top (2)" and "A_B (2)"."""
    taken, stems = set(), {}
    for obj in cameras:
        stem = base = file_stem(obj.name)
        number = 2
        while stem.casefold() in taken:
            stem, number = f"{base} ({number})", number + 1
        taken.add(stem.casefold())
        stems[obj] = stem
    return stems


def chosen_cameras(scene, names=None):
    """The cameras to render: those `names` names (in that order, even one disabled in
    renders: asked for by name), else every camera not disabled in renders. Raises
    ValueError for a name no camera has."""
    cameras = cameras_of(scene)
    if not names:
        return [obj for obj in cameras if not obj.hide_render]
    by_name = {obj.name: obj for obj in cameras}
    folded = {obj.name.casefold(): obj for obj in cameras}
    missing = [name for name in names if name not in by_name and name.casefold() not in folded]
    if missing:
        raise ValueError(f"no camera named {', '.join(missing)}; the cameras are: "
                         + (", ".join(by_name) or "none"))
    return list(dict.fromkeys(by_name.get(name) or folded[name.casefold()] for name in names))


class RenderError(RuntimeError):
    """Some cameras could not be rendered (the others were)."""


def render_all(scene, folder, cameras=None, report=None):
    """Render `cameras` (default: every camera of `scene` not disabled in renders), one PNG
    each in `folder`, named after the camera, `report(path)` called for each one written;
    the scene camera and output settings are put back. A camera that fails does not stop
    the others: RenderError names those that failed once the rest are done. Returns the files."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    render = scene.render
    image = render.image_settings
    kept = (scene.camera, render.filepath, image.file_format, image.color_mode)
    written = []
    try:
        _set(image, "media_type", "IMAGE")  # Blender 5: a video output would refuse PNG
        image.file_format = "PNG"
        image.color_mode = "RGBA" if render.film_transparent else "RGB"
        cameras = chosen_cameras(scene) if cameras is None else cameras
        failed = []
        for obj, stem in file_stems(cameras).items():
            path = folder / f"{stem}.png"
            scene.camera = obj
            render.filepath = str(path)
            try:
                bpy.ops.render.render(write_still=True, scene=scene.name)
            except RuntimeError as exc:  # Blender's report, e.g. a PNG it cannot save
                failed.append(f"{obj.name} ({exc})")
                continue
            if not path.is_file():
                failed.append(f"{obj.name} (no PNG written)")
                continue
            written.append(path)
            if report is not None:
                report(path)
        if failed:
            raise RenderError(f"{len(failed)} of {len(cameras)} cameras not rendered: " + "; ".join(failed))
    finally:
        scene.camera, render.filepath = kept[0], kept[1]
        _set(image, "file_format", kept[2])
        _set(image, "color_mode", kept[3])
    return written


def banner(version):
    """The box the terminal render starts with."""
    lines = (f"KiLeidoscope {version}", "KiCad boards in Blender", "", "© 2026 Nick van Rooijen", "GPL-3.0", "",
             "Enjoying KiLeidoscope? Consider sharing!")
    width = max(len(line) for line in lines) + 4
    rows = ["", *(f"  {line}" for line in lines), ""]
    return "\n".join(["╭" + "─" * width + "╮", *("│" + row.ljust(width) + "│" for row in rows),
                      "╰" + "─" * width + "╯"])


def _print_banner():
    """Blender's Python writes UTF-8 to any console or log, so the box drawing always prints."""
    from . import VERSION  # the package imports this module
    print(banner(VERSION), flush=True)


def _say(text, error=False):
    print(f"KiLeidoscope: {text}", file=sys.stderr if error else sys.stdout, flush=True)


def _wait_for_exports(timeout=EXPORT_TIMEOUT_S):
    """Headless: wait until the board's 3D models and its silkscreen and mask overlays, which
    kicad-cli exports on worker threads, are in the scene. Blender's timers, which bring them
    in otherwise, do not run while a script does. Each export hands over one result.
    Returns what went wrong: an export that failed or did not finish in `timeout` (a board
    rendered without its parts or silkscreen is not the render asked for)."""
    from . import cosmetics, models
    watchers = [watcher for watcher in (models._board_watcher(), cosmetics._board_watcher())
                if watcher._stop is not None]  # one that watches nothing has nothing to bring
    waiting = [(watcher, watcher.status) for watcher in watchers]
    deadline = time.monotonic() + timeout
    while waiting and time.monotonic() < deadline:
        for watcher, _ in waiting:
            watcher.drain()
        waiting = [(watcher, before) for watcher, before in waiting if watcher.status == before]
        time.sleep(0.05)
    problems = [f"the {watcher.name} did not finish in {timeout:.0f} s" for watcher, _ in waiting]
    for watcher in watchers:
        if watcher.status:
            _say(watcher.status)
            if watcher.status.startswith((watcher.failed, watcher.import_failed)):
                problems.append(watcher.status)
    _settle()
    return problems


def _settle():
    """Headless: let what follows the board settle (the reflowed solder, part libraries)."""
    from . import studio
    try:
        studio.wait_until_settled(timeout=60.0)
    except TimeoutError:
        pass


class BoardReadError(RuntimeError):
    """A saved board could not be read without KiCad."""


class ExportError(RuntimeError):
    """The board was read, but its models or overlays could not be exported (kicad-cli)."""


class SetupError(ValueError):
    """The studio setup beside the board could not be read: the file and why."""


def read_board_file(path):
    """The board frames of the saved board `path` (.kicad_pcb), with no KiCad running: the
    bridge reads it in a process of its own, run by KiCad's Python (`python -m kileido_bridge
    dump BOARD.kls --board path`, kileido_bridge.board_file), as a dump of it. Returns
    (frames, the read's warnings)."""
    from . import kicad_cli
    try:
        cli = kicad_cli.executable()
    except RuntimeError:
        cli = ""
    python = kicad_cli.kicad_python(cli)
    if not python:
        given = os.environ.get("KILEIDO_KICAD_PYTHON", "")
        if given:
            raise BoardReadError(f"KILEIDO_KICAD_PYTHON is {given!r}: not the full path of a Python with KiCad's "
                                 f"pcbnew and numpy")
        raise BoardReadError("no KiCad Python with pcbnew and numpy was found; set KILEIDO_KICAD_PYTHON to its "
                             "full path")
    root = Path(__file__).resolve().parents[2]  # the KiLeidoscope folder: the bridge is beside the add-on
    # The bridge's KiCad Python: the same one. UTF-8 both ways: a Windows Python writes its pipes
    # in the ANSI code page, and a board's name with an accent would hide why a read failed.
    environment = {**os.environ, "KILEIDO_KICAD_PYTHON": python, "PYTHONIOENCODING": "utf-8"}
    with tempfile.TemporaryDirectory(prefix="kileido_studio_") as folder:
        output = Path(folder) / "board.kls"
        try:
            result = subprocess.run([python, "-m", "kileido_bridge", "dump", str(output), "--board", str(path)],
                                    cwd=root, env=environment, capture_output=True, encoding="utf-8",
                                    errors="replace", timeout=1200,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as exc:
            raise BoardReadError(str(exc)) from exc
        if result.returncode != 0 or not output.is_file():
            raise BoardReadError((result.stderr or result.stdout).strip()[-600:])
        lines = (result.stdout or "").strip().splitlines()
        try:
            summary = json.loads(lines[-1]) if lines else {}
        except ValueError:  # the bridge printed something else last: no warnings to pass on
            summary = {}
        return output.read_bytes(), summary.get("warnings", []) if isinstance(summary, dict) else []


def load_board(path):
    """A new, empty scene showing the saved board `path` (.kicad_pcb), as Open in Blender
    would show it, without KiCad: read by the bridge (`read_board_file`), its models and
    overlays exported by kicad-cli. Then its studio setup, when one is kept beside it; else
    the KiLeidoscope camera framing it from the front right. Returns the read's warnings."""
    from . import apply as frames, camera, devices, lighting
    data, warnings = read_board_file(path)
    bpy.ops.wm.read_homefile(use_empty=True)  # not the user's startup scene (its cube, camera and light)
    scene = bpy.context.scene
    lighting.ensure_background()
    scene.kileido_color_mode = "REALISTIC"  # as Open in Blender starts (start.py)
    _set(scene.render, "engine", "CYCLES")
    scene.cycles.samples = DEFAULT_SAMPLES  # until a studio setup says otherwise
    if devices.use_gpu():
        scene.cycles.device = "GPU"
    frames.load_frames(data)
    problems = _wait_for_exports()
    if problems:
        raise ExportError("; ".join(problems))
    kept = board_file(1)
    setup_data = None
    if kept is not None and kept.is_file():
        try:
            setup_data = read(kept)
        except (OSError, ValueError) as exc:
            raise SetupError(f"{kept}: {exc}") from None
        other = owner_elsewhere(kept, setup_data, boards[1].board_name)
        if other:  # the folder's setup is another board's: this one renders as without one
            _say(f"{kept.name} here is {other}'s, another board in this folder: not used for this board")
            setup_data = None
    if setup_data is not None:
        placed = apply(setup_data, scene, 1)
        _note_loaded(scene, kept)
        _settle()  # its solder paste switched on builds the solder
        _say(f"studio setup {kept.name}: {len(placed)} camera{'s' if len(placed) != 1 else ''}")
    else:
        camera.frame(rotation=camera.DEFAULT_ROTATION)
        _say(f"no {FILE_NAME} of this board beside it: the KiLeidoscope camera frames it")
    return warnings


def _resolution(text):
    """--resolution: "1920x1080"."""
    width, separator, height = text.casefold().partition("x")
    if not separator or not width.isdigit() or not height.isdigit() or not (16 <= int(width) <= MAX_SIDE_PX
                                                                            and 16 <= int(height) <= MAX_SIDE_PX):
        raise argparse.ArgumentTypeError(f"{text!r}: give it as WIDTHxHEIGHT, for example 1920x1080")
    return int(width), int(height)


def _sample_count(text):
    if not text.isdigit() or not 1 <= int(text) <= MAX_SAMPLES:
        raise argparse.ArgumentTypeError(f"{text!r}: give a whole number of samples from 1 to {MAX_SAMPLES}")
    return int(text)


def _set_engine(scene, name):
    """--engine: Cycles, or this Blender's Eevee (named BLENDER_EEVEE_NEXT in Blender 4.2 to
    4.5). False when this Blender has neither."""
    for engine in ("CYCLES",) if name == "cycles" else ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        try:
            scene.render.engine = engine
            return True
        except TypeError:  # not an engine of this Blender
            continue
    return False


def _parser():
    parser = argparse.ArgumentParser(
        prog="blender --background --python start.py --",
        description="Render every camera of a KiCad board or a saved KiLeidoscope .blend. Options left out "
                    "come from the studio setup saved beside the board (or from the .blend).")
    parser.add_argument("--studio", type=Path, required=True, metavar="FILE",
                        help="the board (.kicad_pcb) or saved scene (.blend) to render")
    parser.add_argument("--output", type=Path, metavar="FOLDER",
                        help="where the PNGs go (default: a 'renders' folder beside the file)")
    parser.add_argument("--engine", choices=("eevee", "cycles"), help="the render engine")
    parser.add_argument("--samples", type=_sample_count, metavar="N", help="render samples (Cycles denoises them)")
    parser.add_argument("--resolution", type=_resolution, metavar="WIDTHxHEIGHT",
                        help="the image size in pixels, for example 1920x1080")
    parser.add_argument("--solder", choices=("on", "off"), help="solder paste on the pads (Thickness (3D))")
    parser.add_argument("--components", choices=("on", "off"), help="the parts' 3D models")
    parser.add_argument("--camera", action="append", metavar="NAME", dest="cameras",
                        help="render only this camera (give it again for more)")
    parser.add_argument("--transparent", action="store_true", help="no background: PNGs with transparency")
    parser.add_argument("--parts", metavar="LIBRARY",
                        help="take every part from this part library where it has one ('kicad': KiCad's models "
                             "throughout), for this render only")
    return parser


def part_library(name):
    """--parts: the key of the part library called `name` (any case), or parts.KICAD for
    "kicad". ValueError naming the libraries there are."""
    from . import parts
    if name.casefold() == parts.KICAD:
        return parts.KICAD
    rows = parts.listing()
    found = next((row["key"] for row in rows if name.casefold() in (row["name"].casefold(), row["key"].casefold())),
                 None)
    if found is None:
        raise ValueError(f"no part library named {name!r}; the libraries are: kicad, "
                         + ", ".join(repr(row["name"]) for row in rows))
    return found


def apply_options(scene, options):
    """The command line's render options over the setup's. False when --engine names an
    engine this Blender lacks; ValueError for a --parts library there is not."""
    if options.engine and not _set_engine(scene, options.engine):
        return False
    if options.parts:
        from . import parts
        parts.use_for_render(part_library(options.parts))  # placed now; the solder below follows the parts
    if options.samples:
        if scene.render.engine == "CYCLES":
            scene.cycles.samples = options.samples
        else:
            _set(scene.eevee, "taa_render_samples", options.samples)
    if options.resolution:
        scene.render.resolution_x, scene.render.resolution_y = options.resolution
        scene.render.resolution_percentage = 100
    if options.transparent:
        scene.kileido_background = "TRANSPARENT"
    if options.solder:
        scene.kileido_show_solder = options.solder == "on"
    if options.components:
        from . import layers
        for slot in SLOTS:  # each board has its own Components eye
            if boards[slot].loaded:
                with using(slot):
                    setattr(scene, layers.property_name("Components"), options.components == "on")
    if options.solder or options.components or options.parts:
        _settle()  # the solder built (or taken away, or fitted to other parts) before the render
    return True


def _describe(scene, cameras):
    render = scene.render
    engine = "Cycles" if render.engine == "CYCLES" else "Eevee" if "EEVEE" in render.engine else render.engine
    samples = _samples(scene)
    size = (render.resolution_x * render.resolution_percentage // 100,
            render.resolution_y * render.resolution_percentage // 100)
    return (f"rendering {len(cameras)} camera{'s' if len(cameras) != 1 else ''} with {engine}"
            + (f", {samples} samples" if samples else "") + f", {size[0]}x{size[1]}")


def command(args):
    """The terminal render, from blender_addon/start.py:

        blender --background --python start.py -- --studio BOARD.kicad_pcb [options]
        blender --background --python start.py -- --studio FILE.blend [options]

    A board file opens with no KiCad running (`load_board`), with the cameras of the studio
    setup saved beside it; a .blend as it was saved. The options (`_parser`) change the
    render over what the setup says. Every camera not disabled in renders (or those named
    with --camera) renders to FOLDER (default: `renders` beside the file), one PNG each.
    Returns the exit code, a jobset's only sign of failure: 0 rendered, 1 no camera to
    render (or an option this Blender cannot follow), 2 no such file or a wrong option, 3 the
    board or its studio setup could not be read, 4 the render failed (the models or overlays
    not exported, the PNGs not written, any other error)."""
    _print_banner()
    # The programs it starts are found on PATH only, never in the current folder (Windows
    # looks there first): kicad_cli.on_path, and the same for anything those programs start.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    try:
        options = _parser().parse_args(args)
    except SystemExit as exc:  # --help, or arguments it doesn't take: argparse said why
        return int(exc.code or 0)
    try:
        return _render(options)
    except Exception as exc:  # nothing may end in exit code 0 unless every PNG was written
        traceback.print_exc()
        _say(f"the render failed: {exc}", error=True)
        return 4


def _render(options):
    """`command` once its options are read: the exit code."""
    from . import devices
    source = options.studio.resolve()
    if source.suffix.casefold() == ".kicad_pro":  # a project: its board, as KiCad pairs them
        source = source.with_suffix(".kicad_pcb")
    if not source.is_file():
        _say(f"no such file: {source}", error=True)
        return 2
    if source.suffix.casefold() not in (".kicad_pcb", ".blend"):
        _say(f"{source.name} is not a KiCad board (.kicad_pcb), project (.kicad_pro) or Blender file (.blend)",
             error=True)
        return 2
    if options.parts:
        try:
            part_library(options.parts)  # before the board loads: a wrong name fails at once
        except ValueError as exc:
            _say(str(exc), error=True)
            return 2
    if source.suffix.casefold() == ".kicad_pcb":
        try:
            for warning in load_board(source):
                _say(warning)
        except ExportError as exc:
            _say(f"{source.name}: {exc}", error=True)
            return 4
        except SetupError as exc:
            _say(f"could not use the studio setup {exc}", error=True)
            return 3
        except Exception as exc:  # no KiCad Python, pcbnew failed on the board
            _say(f"could not read {source.name}: {exc}", error=True)
            return 3
    else:
        bpy.ops.wm.open_mainfile(filepath=str(source))
    scene = bpy.context.scene
    try:
        cameras = chosen_cameras(scene, options.cameras)
    except ValueError as exc:
        _say(str(exc), error=True)
        return 1
    if not cameras:
        _say(f"{source.name} has no camera to render", error=True)
        return 1
    try:
        if not apply_options(scene, options):
            _say(f"this Blender has no {options.engine} render engine", error=True)
            return 1
    except ValueError as exc:  # a --parts library there is not (checked before the load already)
        _say(str(exc), error=True)
        return 2
    if scene.render.engine == "CYCLES" and devices.use_gpu():
        scene.cycles.device = "GPU"
    _say(_describe(scene, cameras))
    folder = (options.output or source.parent / "renders").resolve()
    render_all(scene, folder, cameras, report=lambda path: _say(f"rendered {path}"))
    return 0
