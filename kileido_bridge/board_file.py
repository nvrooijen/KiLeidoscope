"""Read a saved .kicad_pcb without the PCB editor open, into the BoardSnapshot the live reader
(kicad_reader) makes over KiCad's IPC API. A board then renders from a terminal or a KiCad
jobset with no KiCad window.

KiCad's own Python (the one with pcbnew, hatch.find_python) runs pcbnew_extract.py, which
opens the board and writes its items as plain JSON; `read` builds the snapshot from that, the
outline stitched as kicad_reader stitches it (geometry.finish_outline) and the stackup taken
from the board file's text (KiCad 10's Python cannot read BOARD_STACKUP). What differs from a
live read: the dielectrics have their material, epsilon_r and loss tangent (KiCad's IPC API
leaves them out), a zone saved unfilled is filled, there is no assembly variant (KiCad keeps
the selected one in memory only) and no pad-to-die delays (the live phase analysis's).

pcbnew is deprecated in KiCad (the IPC API replaces it) but ships with KiCad 10; it is only
ever imported in that child process.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

from . import model
from .board_specs import _saved_board_text, _stackup_layers
from .flex import LAYER_NAMES as FLEX_LAYER_NAMES
from .geometry import circle_ring, finish_outline, outline_warning, sample_arc, sample_bezier
from .hatch import find_python

SCRIPT = Path(__file__).with_name("pcbnew_extract.py")
TIMEOUT_S = 900  # a large board's first read, zone fills and all
COPPER_NM = 35_000  # a default stackup's copper (KiCad's 1 oz)
MASK_NM = 10_000  # and its solder mask
_TYPES = {"copper": "copper", "core": "dielectric", "prepreg": "dielectric",
          "top silk screen": "silkscreen", "bottom silk screen": "silkscreen",
          "top solder mask": "soldermask", "bottom solder mask": "soldermask",
          "top solder paste": "solderpaste", "bottom solder paste": "solderpaste"}
_TYPE = re.compile(r'\(type\s+"([^"]*)"\)')
_THICKNESS = re.compile(r"\(thickness\s+([\d.]+)")
_MATERIAL = re.compile(r'\(material\s+"([^"]*)"\)')
_EPSILON = re.compile(r"\(epsilon_r\s+([-\d.eE+]+)")
_LOSS = re.compile(r"\(loss_tangent\s+([-\d.eE+]+)")


class BoardFileError(RuntimeError):
    """The board could not be read: no KiCad Python, or pcbnew failed on it."""


def read(board_path, kicad_cli: str = "", python: str = "") -> model.BoardSnapshot:
    """The saved board at `board_path`, read by KiCad's Python (`python`, else the one beside
    `kicad_cli` or KILEIDO_KICAD_PYTHON, hatch.python_candidates)."""
    board_path = Path(board_path).resolve()
    if not board_path.is_file():
        raise BoardFileError(f"No such board file: {board_path}")
    python = python or find_python(kicad_cli)
    if not python:
        raise BoardFileError("KiCad's Python (with pcbnew) was not found; set KILEIDO_KICAD_PYTHON to it")
    with tempfile.TemporaryDirectory(prefix="kileido_board_") as folder:
        output = Path(folder) / "board.json"
        try:
            # -I and a folder of its own: the script imports nothing from where it is started
            result = subprocess.run([python, "-I", str(SCRIPT), str(board_path), str(output),
                                     json.dumps(sorted(FLEX_LAYER_NAMES))],
                                    capture_output=True, timeout=TIMEOUT_S, cwd=folder,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as exc:  # no such Python, or it ran out of time
            raise BoardFileError(f"KiCad could not read {board_path.name}: {exc}") from exc
        if result.returncode != 0 or not output.is_file():
            raise BoardFileError(f"KiCad could not read {board_path.name}: "
                                 + result.stderr.decode("utf-8", "replace").strip()[-600:])
        data = json.loads(output.read_text(encoding="utf-8"))
    return snapshot(data, _saved_board_text(str(board_path)))


def _point(value) -> model.Point:
    return int(value[0]), int(value[1])


def _polygon(value) -> model.Polygon:
    return tuple(tuple(_point(point) for point in ring) for ring in value)


def _polygons(value) -> tuple[model.Polygon, ...]:
    return tuple(_polygon(polygon) for polygon in value)


def _corners(shape) -> model.Ring:
    (x0, y0), (x1, y1) = _point(shape["start"]), _point(shape["end"])
    left, right, top, bottom = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
    return (left, top), (right, top), (right, bottom), (left, bottom)


def _outline(shapes, warnings: list[str]) -> model.Outline:
    """As kicad_reader._outline: closed shapes are polygons, the rest parts to join."""
    polygons: list[model.Polygon] = []
    parts: list[tuple[model.Point, ...]] = []
    before = len(warnings)
    for shape in shapes:
        kind = shape["kind"]
        if kind == "poly":
            polygons.extend(_polygons(shape["polygons"]))
        elif kind == "rect":
            polygons.append((_corners(shape),))
        elif kind == "circle":
            if shape["radius"]:
                polygons.append((circle_ring(_point(shape["center"]), shape["radius"]),))
        elif kind == "bezier":
            parts.append(sample_bezier(_point(shape["start"]), _point(shape["c1"]), _point(shape["c2"]),
                                       _point(shape["end"])))
        elif kind == "arc":
            parts.append(sample_arc(_point(shape["start"]), _point(shape["mid"]), _point(shape["end"])))
        elif kind == "segment":
            parts.append((_point(shape["start"]), _point(shape["end"])))
        else:
            warnings.append(outline_warning(f"unsupported Edge.Cuts shape {shape.get('name', kind)}"))
    return finish_outline(polygons, parts, warnings, before)


def _drawing(shape) -> model.Drawing | None:
    """As kicad_reader._drawing: a flex-layer shape, closed or a line."""
    uid, layer, kind = shape["id"], shape["layer"], shape["kind"]
    if kind == "poly":
        rings = [_polygon(polygon)[0] for polygon in shape["polygons"] if polygon]
        return model.Drawing(uid, layer, "closed", rings[0]) if rings and len(rings[0]) >= 3 else None
    if kind == "rect":
        return model.Drawing(uid, layer, "closed", _corners(shape))
    if kind == "circle":
        return (model.Drawing(uid, layer, "closed", circle_ring(_point(shape["center"]), shape["radius"]))
                if shape["radius"] else None)
    if kind == "bezier":
        return model.Drawing(uid, layer, "line", sample_bezier(_point(shape["start"]), _point(shape["c1"]),
                                                               _point(shape["c2"]), _point(shape["end"])))
    if kind == "arc":
        return model.Drawing(uid, layer, "line", sample_arc(_point(shape["start"]), _point(shape["mid"]),
                                                            _point(shape["end"])))
    if kind == "segment":
        return model.Drawing(uid, layer, "line", (_point(shape["start"]), _point(shape["end"])))
    return None


def _default_stackup(enabled, copper: list[str], thickness_nm: int) -> model.Stackup:
    """KiCad's stackup for a board saved without one (as its IPC API sent it, measured on
    KiCad 10): silkscreen, paste and 10 um mask on each side that has them, 35 um copper,
    and FR4 sharing what is left of the board's thickness."""
    outer = {side: [(f"{side}.SilkS", "silkscreen", None), (f"{side}.Paste", "solderpaste", None),
                    (f"{side}.Mask", "soldermask", MASK_NM)] for side in ("F", "B")}
    front = [layer for layer in outer["F"] if layer[0] in enabled]
    back = [layer for layer in reversed(outer["B"]) if layer[0] in enabled]
    masks = sum(MASK_NM for name, _, _ in front + back if name.endswith(".Mask"))
    dielectric = max(0, thickness_nm - COPPER_NM * len(copper) - masks) // max(1, len(copper) - 1)
    layers: list[model.StackupLayer] = []
    for name, kind, thickness in front:
        layers.append(model.StackupLayer(name, kind, thickness, None, None, None))
    for index, name in enumerate(copper):
        if index:
            layers.append(model.StackupLayer(f"Dielectric {len(layers) + 1}", "dielectric", dielectric or None,
                                             "FR4", 4.5, 0.02))
        layers.append(model.StackupLayer(name, "copper", COPPER_NM, "copper", None, None))
    for name, kind, thickness in back:
        layers.append(model.StackupLayer(name, kind, thickness, None, None, None))
    return model.Stackup(tuple(layers))


def stackup(text: str, enabled, copper: list[str], thickness_nm: int) -> model.Stackup:
    """The board file's stackup, top first, named as the live reader names it: a board layer
    by KiCad's canonical name, a dielectric "Dielectric N" by its place in the stackup (one
    of several sublayers "Dielectric N / k"). A board saved without one gets KiCad's default."""
    layers = _stackup_layers(text)
    if not layers:
        return _default_stackup(set(enabled), copper, thickness_nm)
    result: list[model.StackupLayer] = []
    for index, (name, block) in enumerate(layers):
        kind = _TYPE.search(block)
        layer_type = _TYPES.get(kind.group(1).casefold(), "undefined") if kind else "undefined"
        shown = f"Dielectric {index + 1}" if layer_type == "dielectric" else name
        sublayers = block.split("(addsublayer")
        for part_index, part in enumerate(sublayers):
            thickness, material = _THICKNESS.search(part), _MATERIAL.search(part)
            epsilon, loss = _EPSILON.search(part), _LOSS.search(part)
            result.append(model.StackupLayer(
                shown if len(sublayers) == 1 else f"{shown} / {part_index + 1}", layer_type,
                round(float(thickness.group(1)) * 1e6) or None if thickness else None,
                material.group(1) if material else ("copper" if layer_type == "copper" else None),
                float(epsilon.group(1)) if epsilon else None, float(loss.group(1)) if loss else None))
    return model.Stackup(tuple(result))


def snapshot(data: dict, text: str = "") -> model.BoardSnapshot:
    """The BoardSnapshot of pcbnew_extract's JSON (`text`: the board file, for its stackup)."""
    warnings = list(data["warnings"])
    outline = _outline(data["edge_shapes"], warnings)
    drawings = [_drawing(shape) for shape in data["flex_shapes"]]
    drawings += [model.Drawing(text_item["id"], text_item["layer"], "text", (_point(text_item["pos"]),),
                               text_item["text"]) for text_item in data["flex_texts"]]
    display = dict(data["layer_display_names"])
    return model.BoardSnapshot(
        data["board_name"], display,
        tuple(model.Track(t["id"], t["layer"], t["net"], _point(t["start"]), _point(t["end"]), t["width"])
              for t in data["tracks"]),
        tuple(model.Arc(a["id"], a["layer"], a["net"], _point(a["start"]), _point(a["mid"]), _point(a["end"]),
                        a["width"]) for a in data["arcs"]),
        tuple(model.Via(v["id"], v["net"], _point(v["pos"]), v["diameter"], v["drill"], v["layer_top"],
                        v["layer_bottom"], tuple(v["protection"]), v["rings"]) for v in data["vias"]),
        tuple(model.Pad(p["id"], p["footprint_id"], p["number"], p["net"], _point(p["pos"]),
                        _point(p["drill"]) if p["drill"] is not None else None,
                        {layer: _polygons(polygons) for layer, polygons in p["polygons"].items()},
                        p["drill_shape"], float(p["drill_angle_rad"]), p["pin_name"], p["pin_type"],
                        float(p["die_delay_ps"]), bool(p.get("npth", False))) for p in data["pads"]),
        tuple(model.Footprint(f["id"], f["reference"], _point(f["pos"]), float(f["rotation_rad"]), f["side"],
                              tuple(f["model_paths"]), tuple(int(v) for v in f["bbox_nm"]),
                              tuple(f["model_visible"]), f["dnp"], f["value"], f["lib_id"],
                              tuple(tuple(field) for field in f["fields"]), tuple(tuple(pin) for pin in f["pins"]))
              for f in data["footprints"]),
        tuple(model.ZoneFill(z["id"], z["net"], z["layer"], _polygons(z["polygons"])) for z in data["zones"]),
        outline,
        stackup(text, display, data["copper_layers"], data["board_thickness_nm"]),  # display's keys: the layers on
        tuple(warnings), {"total": float(data.get("read_ms", 0.0))},
        graphics=tuple(model.CopperGraphic(g["id"], g["net"], g["layer"], _polygons(g["polygons"]))
                       for g in data["graphics"]),
        drawings=tuple(drawing for drawing in drawings if drawing is not None),
    )
