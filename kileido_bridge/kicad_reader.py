"""The bridge's only KiCad dependency. Every board call here is read-only."""

from __future__ import annotations

import hashlib
import math
import os
import queue
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

from kipy import KiCad
from kipy import board as kipy_board
from kipy import board_types as kipy_board_types
from kipy.board_types import BoardItem, Field
from kipy.proto.board.board_pb2 import BoardStackupLayerType
from kipy.proto.board.board_types_pb2 import BoardLayer, DrillShape, PadStackShape, PadStackType
from kipy.proto.common import ApiStatusCode, commands
from kipy.proto.common.types import KIID
from kipy.proto.common.types.base_types_pb2 import ElectricalPinType
from kipy.util.board_layer import CANONICAL_LAYER_NAMES, is_copper_layer

from . import model
from .diff import Key, combine, fingerprint, item_bytes, item_digest
from .flex import LAYER_NAMES as FLEX_LAYER_NAMES
from .geometry import (arc_step, circle_ring, outline_crossings, outline_warning, polyline_strokes, sample_arc,
                       sample_bezier, stroke)

# Tracks and vias are polled every cycle (~13 ms); the rest only on the slow
# tier, after an edit, or when KiCad was busy since the last read.
FAST_SOURCES = {"tracks": "get_tracks", "vias": "get_vias"}
SLOW_SOURCES = {
    "pads": "get_pads", "footprints": "get_footprints", "zones": "get_zones",
    "shapes": "get_shapes", "stackup": "get_stackup", "enabled_layers": "get_enabled_layers",
    "texts": "get_text",
}
_DRILL_SHAPES = {DrillShape.DS_OBLONG: "oval", DrillShape.DS_CIRCLE: "round"}
# a schematic pin's electrical type -> the board file's pintype word
_PIN_TYPES = {getattr(ElectricalPinType, name): word for name, word in (
    ("EPT_INPUT", "input"), ("EPT_OUTPUT", "output"), ("EPT_BIDIRECTIONAL", "bidirectional"),
    ("EPT_TRISTATE", "tri_state"), ("EPT_PASSIVE", "passive"), ("EPT_FREE", "free"),
    ("EPT_UNSPECIFIED", "unspecified"), ("EPT_POWER_INPUT", "power_in"), ("EPT_POWER_OUTPUT", "power_out"),
    ("EPT_OPEN_COLLECTOR", "open_collector"), ("EPT_OPEN_EMITTER", "open_emitter"),
    ("EPT_NO_CONNECT", "no_connect")) if hasattr(ElectricalPinType, name)}


class KiCadBusy(Exception):
    """KiCad is running an interactive tool; the edit is not committed yet."""


def _is_busy(error: Exception) -> bool:
    return getattr(error, "code", None) == ApiStatusCode.AS_BUSY


@contextmanager
def _busy_aware() -> Iterator[None]:
    """Turn KiCad's AS_BUSY reply into KiCadBusy; every other error passes through."""
    try:
        yield
    except Exception as exc:
        if _is_busy(exc):
            raise KiCadBusy(str(exc)) from exc
        raise


class _UnknownItem(BoardItem):
    """A board item of a type kipy cannot unpack; it keeps the packed message and nothing draws it."""

    def __init__(self, proto):
        self._proto = proto

    @property
    def id(self) -> KIID:
        return KIID()


def _tolerate_unknown_items() -> None:
    """KiCad 10.0.7 sends a `ReferencePoint` item (a footprint's or the board's snap point)
    that kipy 0.8.0 has no type for, and kipy then raises for the whole read: every
    footprint read fails while one footprint holds a point (user report, 2026-10-20). An
    item of a type kipy does not know becomes an inert `_UnknownItem` instead. Only ids
    are ever sent back to KiCad, so the placeholder never reaches it."""
    known = kipy_board_types.unwrap

    def unwrap(message):
        try:
            return known(message)
        except NotImplementedError:  # kipy's "Missing type mapping for ..."
            return _UnknownItem(message)

    kipy_board_types.unwrap = unwrap  # footprint definitions unpack their items with this one
    kipy_board.unwrap = unwrap  # the board's item reads (get_footprints, get_selection, ...)


_tolerate_unknown_items()


def canonical_layer(layer) -> str:
    return CANONICAL_LAYER_NAMES.get(layer, BoardLayer.Name(layer).removeprefix("BL_"))


# A closed KiCad can keep running without a window and keep the API (seen 2026-09-25:
# a windowless kicad.exe with 3.2 GB held the pipe until it was ended).
if sys.platform == "win32":
    _LEFTOVER = ("If no other KiCad is open, look in Task Manager for a kicad.exe without a window "
                 "and end it, then reopen this KiCad.")
else:
    _LEFTOVER = ("If no other KiCad is open, check for a leftover KiCad process (pgrep -a kicad) "
                 "and end it, then reopen this KiCad.")


def explain_connection_error(exc: Exception) -> str:
    """What to tell the user when the open board cannot be reached.

    Windows lets only one KiCad at a time serve plugins: a second instance's API
    server never starts (KiCad issue #20880, open in 10.0), and a plugin launched
    from it reaches the first instance, which refuses its token (measured, 10.0.3).
    """
    if getattr(exc, "code", None) == ApiStatusCode.AS_TOKEN_MISMATCH:
        return ("This KiCad has no plugin connection: another KiCad instance holds it. On Windows only "
                "one KiCad at a time can serve plugins (KiCad issue #20880). Close the other KiCad, "
                "then close and reopen this one. " + _LEFTOVER)
    if isinstance(exc, ConnectionError) or "Connection refused" in str(exc):
        return ("KiCad's plugin connection is not reachable. Check that Preferences > Plugins > "
                "Enable KiCad API is on. Another KiCad may be holding it. " + _LEFTOVER)
    return f"{type(exc).__name__}: {exc}"


# For a bridge that had KiCad: the troubleshooting above is for a KiCad never reached.
KICAD_CLOSED = "KiCad was closed. Open in KiCad opens the board again; Open in Blender there makes it live here."


def connection_refused(exc: Exception) -> bool:
    """A new connection was refused: nothing serves KiCad's API socket."""
    return isinstance(exc, ConnectionRefusedError) or any(
        text in str(exc) for text in ("Failed to connect", "Connection refused"))


def kicad_closed() -> bool:
    """True when KiCad's API socket refuses a new connection: the KiCad this bridge reads was
    closed, or crashed. A request on the old connection only times out (3 s each, a few in a
    row, then a reconnect: KiCad's LED went red 20-25 s after it closed), where a new
    connection is refused at once (measured, KiCad 10.0.6 on Linux). A KiCad that is only
    stalled (its window hidden) still takes the connection: its API listener has threads of
    its own. Only dials; sends nothing."""
    client = KiCad(timeout_ms=1000)._client
    try:
        client._connect()
    except Exception as exc:
        return connection_refused(exc)
    client._conn.close()
    return False


_reached_kicad = False  # this bridge has been let in by the KiCad that launched it
_follow_new_kicad = False  # the user asked to follow the KiCad now on the socket


class NewKiCad(Exception):
    """Another KiCad instance now serves the socket this bridge was let into. It is only
    followed after `follow_new_kicad`, which the user asks for: it may be an unrelated KiCad."""


def follow_new_kicad() -> None:
    """The next connect takes the token of the KiCad that now serves the socket."""
    global _follow_new_kicad
    _follow_new_kicad = True


def connect_board(timeout_ms: int = 3000):
    """Connect to the PCB editor without changing its document or selection.

    KiCad hands a plugin its own instance's token, and a restarted KiCad refuses it for good.
    A bridge that got in before raises NewKiCad, and only takes the new instance's token
    once `follow_new_kicad` was called.
    """
    global _reached_kicad, _follow_new_kicad
    try:
        kicad = KiCad(timeout_ms=timeout_ms)
        board = kicad.get_board()
    except Exception as exc:
        if not (_reached_kicad and getattr(exc, "code", None) == ApiStatusCode.AS_TOKEN_MISMATCH):
            raise
        if not _follow_new_kicad:
            raise NewKiCad("KiCad was restarted, or another KiCad is now serving the plugin "
                           "connection. Press Resync to follow it; ignore this if it is an "
                           "unrelated KiCad.") from exc
        kicad = KiCad(timeout_ms=timeout_ms, kicad_token="")
        board = kicad.get_board()
        os.environ["KICAD_API_TOKEN"] = getattr(kicad._client, "_kicad_token", "")  # learned from its reply
    _reached_kicad = True
    _follow_new_kicad = False  # asked for, and connected: a later new KiCad is asked about again
    return board


def saved_board_path(board) -> str:
    """Resolve the official document specifier without opening or changing it."""
    document = getattr(board, "_doc", None)
    filename = getattr(document, "board_filename", "") or ""
    if not filename:
        return ""
    path = Path(filename)
    if not path.is_absolute():
        project = getattr(document, "project", None)
        project_path = Path(getattr(project, "path", "") or "")
        if not str(project_path) or str(project_path) == ".":
            return ""
        # KiCad gives the project as its folder or as its .kicad_pro file. Ask the disk which:
        # a folder may have a dot in its name ("ecc83v1.2"), so a suffix does not mean a file.
        path = (project_path if project_path.is_dir() else project_path.parent) / path
    return str(path.resolve()) if path.is_file() else ""


def board_text(board) -> str:
    """The open board, unsaved edits included, in KiCad's file format.

    `SaveDocumentToString` serializes the document in memory; it does not save,
    rename or mark the board (unlike `save`/`save_as`, which the bridge never calls).
    Measured at ~75 ms for the 2.6 MB reference board.
    """
    with _busy_aware():
        return board.get_as_string()


def selected_ids(board) -> frozenset[str]:
    """Ids of everything selected in KiCad (read only; ~0.16 ms), groups expanded.

    KiCad 10.0.3's API has no generator type: a selected tuning pattern (meander)
    arrives as a `Group` whose `items` are its member tracks (measured), and a
    type-filtered request drops it. So the selection is read unfiltered, and every
    group contributes its members; `selection` ignores ids it has no use for (text, ...).
    """
    with _busy_aware():
        items = board.get_selection()
    ids = set()
    for item in items:
        ids.add(item.id.value)
        proto = getattr(item, "proto", None)  # kipy's Group.items wrapper returns [] (measured)
        if proto is not None and hasattr(proto, "items"):
            ids.update(member.value for member in proto.items)
    return frozenset(ids)


def net_classes(board, names) -> dict[str, tuple[str, str]]:
    """Net name -> (its effective netclass, that netclass's tuning profile or ""), read
    only. KiCad resolves the netclass (patterns, schematic directives, composites);
    kipy 0.7 has no accessor for the tuning profile, so it is read from the proto."""
    wanted = set(names)
    with _busy_aware():
        nets = [net for net in board.get_nets() if net.name in wanted]
        classes = board.get_netclass_for_nets(nets) if nets else {}
    found = {}
    for name, netclass in classes.items():
        proto = getattr(netclass, "proto", None)
        settings = proto.board if proto is not None and proto.HasField("board") else None
        profile = settings.tuning_profile if settings is not None and settings.HasField("tuning_profile") else ""
        found[name] = (netclass.name, profile)
    return found


CENTER_ACTION = "common.Control.centerSelection"  # View > Pan to Center Selected Objects


def select_in_kicad(board, ids, extend: bool = False, center: bool = False) -> None:
    """The one KiCad-changing call (tests/test_boundaries.py allows only this one):
    replace (or extend) KiCad's selection with these item ids after a click in
    Blender, and with `center` pan the PCB editor to it, keeping its zoom. Selection
    and the view are editor state only; nothing on the board changes."""
    with _busy_aware():
        if not extend:
            board.clear_selection()
        if ids:
            board.add_to_selection([SimpleNamespace(id=KIID(value=item_id)) for item_id in ids])
            client = getattr(board, "_kicad", None)
            if center and client is not None:
                # RunAction runs any KiCad tool, editing ones too: only ever this one.
                request = commands.RunAction()
                request.action = CENTER_ACTION
                client.send(request, commands.RunActionResponse)


def kicad_tools(board) -> dict:
    """Where the running KiCad keeps kicad-cli, and its version (for its config folder)."""
    tools = {}
    client = getattr(board, "_kicad", None)
    if client is None:
        return tools
    try:
        request = commands.GetKiCadBinaryPath()
        request.binary_name = "kicad-cli"
        tools["kicad_cli"] = client.send(request, commands.PathResponse).path
    except Exception:
        pass  # optional: Blender then gets an empty "kicad_cli" path
    try:
        version = client.send(commands.GetVersion(), commands.GetVersionResponse).version
        tools["kicad_version"] = f"{version.major}.{version.minor}"
    except Exception:
        pass  # optional: board_specs keeps its default settings folder
    return tools


def active_variant(board) -> str:
    """The assembly variant selected in KiCad's PCB editor, "" for the default.

    KiCad keeps the selection in memory only (no file or API field holds it), but
    `${VARIANT}` expands to its name (KiCad 10; measured with kipy 0.7.1). KiCad 9
    has no such variable and returns the text unexpanded: the default variant.
    """
    expand = getattr(board, "expand_text_variables", None)
    if expand is None:
        return ""
    try:
        with _busy_aware():
            expanded = expand("${VARIANT}")
    except KiCadBusy:
        raise
    except Exception:  # a KiCad without the call: the default variant, not a lost link
        return ""
    return "" if expanded in ("${VARIANT}", None) else str(expanded).strip()


def _point(value) -> model.Point:
    return int(value.x), int(value.y)


def _append_arc(points: list[model.Point], start: model.Point, mid: model.Point, end: model.Point) -> None:
    sampled = sample_arc(start, mid, end)
    points.extend(sampled[1:] if points and points[-1] == sampled[0] else sampled)


def _closed_ring(points: list[model.Point]) -> model.Ring:
    if len(points) > 1 and points[-1] == points[0]:
        points.pop()
    return tuple(points)


def _ring(polyline) -> model.Ring:
    """Consecutive duplicate points dropped, arcs sampled, closing point removed.

    Two loops with the same steps: the public proto avoids allocating two Python
    wrappers per fill vertex, and an inline loop beats a shared generator by ~10%
    on 50k-vertex fills (measured); test doubles only have the wrapper API.
    """
    points: list[model.Point] = []
    proto = getattr(polyline, "proto", None)
    if proto is not None:
        for node in proto.nodes:
            if node.HasField("point"):
                point = (node.point.x_nm, node.point.y_nm)
                if not points or points[-1] != point:
                    points.append(point)
            elif node.HasField("arc"):
                arc = node.arc
                _append_arc(points, (arc.start.x_nm, arc.start.y_nm), (arc.mid.x_nm, arc.mid.y_nm),
                            (arc.end.x_nm, arc.end.y_nm))
        return _closed_ring(points)
    for node in polyline.nodes:
        if node.has_point:
            point = _point(node.point)
            if not points or points[-1] != point:
                points.append(point)
        elif node.has_arc:
            arc = node.arc
            _append_arc(points, _point(arc.start), _point(arc.mid), _point(arc.end))
    return _closed_ring(points)


def _polygon(value) -> model.Polygon:
    return (_ring(value.outline), *(_ring(hole) for hole in value.holes))


# KiCad joins Edge.Cuts ends up to 10 um apart: KiCad 10.0.6's DRC accepts a 9.9 um gap and
# reports invalid_outline at 10.1 um (measured). Boards carry such gaps (CM5 MINIMA: 33 nm).
CHAIN_TOLERANCE_NM = 10_000


def _near(a: model.Point, b: model.Point) -> bool:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 <= CHAIN_TOLERANCE_NM ** 2


def _nearest_part(remaining: list[list[model.Point]], end: model.Point) -> tuple[int, bool] | None:
    """(index, reversed) of the stroke with an end nearest `end`, within the tolerance."""
    best = None
    for index, part in enumerate(remaining):
        for flipped, point in ((False, part[0]), (True, part[-1])):
            gap = (point[0] - end[0]) ** 2 + (point[1] - end[1]) ** 2
            if gap <= CHAIN_TOLERANCE_NM ** 2 and (best is None or gap < best[0]):
                best = (gap, index, flipped)
    return None if best is None else best[1:]


def _stitch_outline(parts: list[tuple[model.Point, ...]], warnings: list[str],
                    problems: list[model.Point]) -> list[model.Polygon]:
    """Join Edge.Cuts strokes whose ends meet within KiCad's chaining tolerance; never
    union or triangulate."""
    remaining = [list(part) for part in parts if len(part) >= 2]
    polygons: list[model.Polygon] = []
    while remaining:
        chain = remaining.pop()
        turned = False  # stuck at one end: grow from the other before calling it open
        while not (len(chain) >= 4 and _near(chain[-1], chain[0])):
            match = _nearest_part(remaining, chain[-1])
            if match is None and not turned:
                chain.reverse()
                turned = True
                continue
            if match is None:
                warnings.append(outline_warning("open Edge.Cuts chain left out", chain[-1]))
                problems += [chain[0], chain[-1]]  # both loose ends
                break
            index, flipped = match
            part = remaining.pop(index)
            chain.extend(list(reversed(part[:-1])) if flipped else part[1:])
        else:
            ring = tuple(chain[:-1])
            if len(ring) >= 3:
                polygons.append((ring,))
    return polygons


def _outline(shapes, warnings: list[str]) -> model.Outline:
    polygons: list[model.Polygon] = []
    parts: list[tuple[model.Point, ...]] = []
    problems: list[model.Point] = []
    before = len(warnings)
    for shape in shapes:
        if shape.layer != BoardLayer.BL_Edge_Cuts:
            continue
        if hasattr(shape, "polygons"):
            polygons.extend(_polygon(p) for p in shape.polygons)
        elif hasattr(shape, "top_left") and hasattr(shape, "bottom_right"):
            left, top = _point(shape.top_left)
            right, bottom = _point(shape.bottom_right)
            polygons.append((((left, top), (right, top), (right, bottom), (left, bottom)),))
        elif hasattr(shape, "radius_point") and hasattr(shape, "center"):
            cx, cy = _point(shape.center)
            px, py = _point(shape.radius_point)
            radius = math.hypot(px - cx, py - cy)
            if radius:
                polygons.append((circle_ring((cx, cy), radius),))
        elif hasattr(shape, "control1") and hasattr(shape, "control2"):
            parts.append(sample_bezier(_point(shape.start), _point(shape.control1),
                                       _point(shape.control2), _point(shape.end)))
        elif hasattr(shape, "mid"):
            parts.append(sample_arc(_point(shape.start), _point(shape.mid), _point(shape.end)))
        elif hasattr(shape, "start") and hasattr(shape, "end"):
            parts.append((_point(shape.start), _point(shape.end)))
        else:
            warnings.append(outline_warning(f"unsupported Edge.Cuts shape {type(shape).__name__}"))
    strokes = [ring + ring[:1] for polygon in polygons for ring in polygon] + [tuple(part) for part in parts]
    polygons.extend(_stitch_outline(parts, warnings, problems))
    if not polygons:
        warnings.append(outline_warning("no closed Edge.Cuts outline"))
    for warning, where in outline_crossings(polygons):
        warnings.append(warning)
        problems.append(where)
    if len(warnings) == before:
        return model.Outline(tuple(polygons))
    return model.Outline(tuple(polygons), tuple(strokes), tuple(problems))


def _copper_graphic(shape) -> model.CopperGraphic | None:
    """A board or footprint shape on a copper layer as filled polygons, or None."""
    attributes = getattr(shape, "attributes", None)
    width = max(0, int(attributes.stroke.width)) if attributes is not None else 0
    filled = bool(attributes.fill.filled) if attributes is not None else False
    polygons: tuple = ()
    if hasattr(shape, "polygons"):
        rings = [_polygon(p) for p in shape.polygons]
        polygons = tuple(rings) if filled else ()
        if width:
            polygons += tuple(part for polygon in rings for ring in polygon
                              for part in polyline_strokes(ring, width, closed=True))
    elif hasattr(shape, "top_left") and hasattr(shape, "bottom_right"):
        (left, top), (right, bottom) = _point(shape.top_left), _point(shape.bottom_right)
        corners = [(left, top), (right, top), (right, bottom), (left, bottom)]
        polygons = ((tuple(corners),),) if filled else ()
        if width:
            polygons += polyline_strokes(corners, width, closed=True)
    elif hasattr(shape, "radius_point") and hasattr(shape, "center"):
        center, edge = _point(shape.center), _point(shape.radius_point)
        radius = math.hypot(edge[0] - center[0], edge[1] - center[1])
        outer, inner = radius + width / 2, radius - width / 2
        if filled or inner <= 0:
            polygons = ((circle_ring(center, outer),),) if outer > 0 else ()
        elif width:
            polygons = ((circle_ring(center, outer), circle_ring(center, inner)),)  # a ring: outer, hole
    elif width and hasattr(shape, "control1") and hasattr(shape, "control2"):
        polygons = polyline_strokes(sample_bezier(_point(shape.start), _point(shape.control1),
                                                  _point(shape.control2), _point(shape.end)), width)
    elif width and hasattr(shape, "mid"):
        polygons = polyline_strokes(sample_arc(_point(shape.start), _point(shape.mid), _point(shape.end)), width)
    elif width and hasattr(shape, "start") and hasattr(shape, "end"):
        polygons = (stroke(_point(shape.start), _point(shape.end), width),)
    if not polygons:
        return None
    net = getattr(getattr(shape, "net", None), "name", "") or ""
    return model.CopperGraphic(shape.id.value, net, canonical_layer(shape.layer), polygons)


def _with_footprint_shapes(raw_shapes, raw_footprints) -> list:
    """Board shapes plus every footprint's shapes (already placed on the board)."""
    return list(raw_shapes) + [item for footprint in raw_footprints
                               for item in getattr(footprint.definition, "shapes", ())]


def _copper_graphics(raw_shapes, raw_footprints) -> tuple[model.CopperGraphic, ...]:
    """Copper drawn as graphics: board shapes and footprint shapes on copper layers."""
    shapes = _with_footprint_shapes(raw_shapes, raw_footprints)
    graphics = (_copper_graphic(shape) for shape in shapes if canonical_layer(shape.layer).endswith(".Cu"))
    return tuple(graphic for graphic in graphics if graphic is not None)


def _drawing(shape, layer: str) -> model.Drawing | None:
    """A shape on a flex mode layer: closed (polygon, rectangle, circle) or a line."""
    uid = shape.id.value
    if hasattr(shape, "polygons"):
        rings = [_ring(polygon.outline) for polygon in shape.polygons]
        return model.Drawing(uid, layer, "closed", rings[0]) if rings and len(rings[0]) >= 3 else None
    if hasattr(shape, "top_left") and hasattr(shape, "bottom_right"):
        (left, top), (right, bottom) = _point(shape.top_left), _point(shape.bottom_right)
        return model.Drawing(uid, layer, "closed", ((left, top), (right, top), (right, bottom), (left, bottom)))
    if hasattr(shape, "radius_point") and hasattr(shape, "center"):
        center, edge = _point(shape.center), _point(shape.radius_point)
        radius = math.hypot(edge[0] - center[0], edge[1] - center[1])
        return model.Drawing(uid, layer, "closed", circle_ring(center, radius)) if radius else None
    if hasattr(shape, "control1") and hasattr(shape, "control2"):
        return model.Drawing(uid, layer, "line", sample_bezier(_point(shape.start), _point(shape.control1),
                                                               _point(shape.control2), _point(shape.end)))
    if hasattr(shape, "mid"):
        return model.Drawing(uid, layer, "line", sample_arc(_point(shape.start), _point(shape.mid),
                                                            _point(shape.end)))
    if hasattr(shape, "start") and hasattr(shape, "end"):
        return model.Drawing(uid, layer, "line", (_point(shape.start), _point(shape.end)))
    return None


def _drawings(raw_shapes, raw_texts, display: dict[str, str]) -> tuple[model.Drawing, ...]:
    """Shapes and texts on the layers named for flex mode (`flex.LAYER_NAMES`)."""
    wanted = {layer for layer, name in display.items() if name.casefold() in FLEX_LAYER_NAMES}
    if not wanted:
        return ()
    drawings = [_drawing(shape, layer) for shape in raw_shapes if (layer := canonical_layer(shape.layer)) in wanted]
    for text in raw_texts:
        layer = canonical_layer(text.layer)
        if layer not in wanted:
            continue
        if hasattr(text, "top_left"):  # a text box: its centre
            (left, top), (right, bottom) = _point(text.top_left), _point(text.bottom_right)
            where = ((left + right) // 2, (top + bottom) // 2)
        else:
            where = _point(text.position)
        drawings.append(model.Drawing(text.id.value, layer, "text", (where,), text.value))
    return tuple(drawing for drawing in drawings if drawing is not None)


def _optional_float(wrapper, field: str) -> float | None:
    value = float(getattr(wrapper, field))
    proto = getattr(wrapper, "proto", None)
    if proto is not None:
        try:
            if not proto.HasField(field):
                return None
            return value
        except ValueError:  # proto3 scalar without presence information
            pass
    return value if value != 0 else None


def stackup_digest(stackup) -> bytes:
    """The stackup's fingerprint without its layers' colours, which nothing here uses:
    KiCad 10.0.6 sends a dielectric layer's colour uninitialised (measured: values like
    1.27e-311 that differ between reads), so a fingerprint with them changed on every
    read and the bridge sent the whole board again about once a second."""
    proto = getattr(stackup, "proto", None)
    if proto is None:  # a stand-in stackup (tests)
        return fingerprint([stackup])
    stable = type(proto)()
    stable.CopyFrom(proto)
    for layer in stable.layers:
        layer.ClearField("color")
    return hashlib.blake2b(stable.SerializeToString(deterministic=True), digest_size=16).digest()


def _stackup(source, layer_name, warnings: list[str]) -> model.Stackup:
    if not source.layers:
        warnings.append("Board stackup is missing; physical properties are unavailable")
        return model.Stackup(())
    result: list[model.StackupLayer] = []
    for index, layer in enumerate(source.layers):
        layer_type = BoardStackupLayerType.Name(layer.type).removeprefix("BSLT_").lower()
        name = (layer_name(layer.layer) if layer.layer != BoardLayer.BL_UNDEFINED
                else (layer.user_name or f"Dielectric {index + 1}"))
        # kicad-python 0.8 represents an absent dielectric block as None;
        # 0.7 exposed an empty wrapper. Neither supplies dielectric values.
        dielectric = layer.dielectric
        sublayers = dielectric.layers if dielectric is not None else ()
        if sublayers:
            for subindex, sublayer in enumerate(sublayers):
                result.append(model.StackupLayer(
                    name if len(sublayers) == 1 else f"{name} / {subindex + 1}",
                    layer_type,
                    int(sublayer.thickness) or None,
                    sublayer.material_name or None,
                    _optional_float(sublayer, "epsilon_r"),
                    _optional_float(sublayer, "loss_tangent"),
                ))
        else:
            result.append(model.StackupLayer(
                name, layer_type, int(layer.thickness) or None,
                layer.material_name or None, None, None,
            ))
    dielectrics = [layer for layer in result if layer.type == "dielectric"]
    if dielectrics and all(layer.epsilon_r is None for layer in dielectrics):
        # Measured on KiCad 10.0.3: IPC returns an empty dielectric block even
        # when the saved board defines material, epsilon_r and loss tangent.
        warnings.append("Stackup has no dielectric properties from KiCad IPC; "
                        "epsilon_r and loss tangent are unavailable")
    return model.Stackup(tuple(result))


def _convert_track(item) -> model.Track | model.Arc:
    common = (item.id.value, canonical_layer(item.layer), item.net.name, _point(item.start))
    if hasattr(item, "mid"):
        return model.Arc(*common, _point(item.mid), _point(item.end), int(item.width))
    return model.Track(*common, _point(item.end), int(item.width))


def _mode(value) -> int:
    """KiCad's via protection modes all number 1 = yes, 2 = no, 0 or 3 = from the design
    rules (measured on KiCad 10.0.3: a via without its own setting reports 0), as 1, 0, -1."""
    return {1: 1, 2: 0}.get(int(value), -1)


def _via_protection(padstack) -> tuple[int, ...]:
    """Per `model.PROTECTION`. kicad-python 0.7 wraps only the solder mask mode."""
    proto = getattr(padstack, "_proto", None)
    if proto is None:  # a stand-in padstack (tests)
        return model.FROM_RULES
    front, back, drill = proto.front_outer_layers, proto.back_outer_layers, proto.drill
    return tuple(_mode(value) for value in (
        front.solder_mask_mode, back.solder_mask_mode, front.covering_mode, back.covering_mode,
        front.plugging_mode, back.plugging_mode, drill.capped, drill.filled))


def _via_rings(padstack) -> int:
    """KiCad's unconnected layer removal (`UnconnectedLayerRemoval` numbers `model.RINGS_*`
    the same); 0, unknown, or a stand-in padstack (tests) is KiCad's default, every layer."""
    value = getattr(getattr(padstack, "_proto", None), "unconnected_layer_removal", model.RINGS_ALL)
    return value if model.RINGS_ALL <= value <= model.RINGS_ENDS else model.RINGS_ALL


def _convert_via(item) -> model.Via:
    return model.Via(
        item.id.value, item.net.name, _point(item.position), int(item.diameter),
        int(item.drill_diameter), canonical_layer(item.padstack.drill.start_layer),
        canonical_layer(item.padstack.drill.end_layer), _via_protection(item.padstack),
        _via_rings(item.padstack),
    )


def _convert_footprint(item) -> tuple[model.Footprint, tuple[str, ...]]:
    """The footprint record plus the ids of its pads."""
    definition = item.definition
    # What part libraries match and read (the add-on's parts.py): the footprint's own
    # fields beside reference and value (an LED's "Color"), and each pad number's pin.
    fields = tuple((child.name, child.text.value) for child in getattr(definition, "items", ())
                   if isinstance(child, Field) and child.name)
    pins = {}
    for child in definition.pads:
        name, kind = _symbol_pin(child)
        number = str(getattr(child, "number", ""))
        if number and (name or kind) and number not in pins:  # pads sharing a number share its pin
            pins[number] = (number, name, kind)
    pins = sorted(pins.values())
    return model.Footprint(
        item.id.value, item.reference_field.text.value, _point(item.position),
        float(item.orientation.to_radians()),
        "bottom" if item.layer == BoardLayer.BL_B_Cu else "top",
        tuple(model_item.filename for model_item in definition.models),
        model_visible=tuple(bool(model_item.visible) for model_item in definition.models),
        dnp=bool(item.attributes.do_not_populate),
        value=item.value_field.text.value, lib_id=_lib_id(definition.id), fields=fields, pins=tuple(pins),
    ), tuple(child.id.value for child in definition.pads)


def _lib_id(identifier) -> str:
    """The board file's `Library:Footprint`; just the name when the library is unset."""
    return f"{identifier.library}:{identifier.name}" if identifier.library else identifier.name


def _convert_pad(item, shapes: dict[str, dict[str, tuple[model.Polygon, ...]]]) -> model.Pad:
    """The pad record; its footprint id is filled in by the caller."""
    diameter = _point(item.padstack.drill.diameter)
    return model.Pad(item.id.value, "", item.number, item.net.name, _point(item.position),
                     diameter if diameter != (0, 0) else None, dict(shapes.get(item.id.value, {})),
                     _DRILL_SHAPES.get(item.padstack.drill.shape), float(item.padstack.angle.to_radians()),
                     *_symbol_pin(item), _die_delay(item))


def _symbol_pin(item) -> tuple[str, str]:
    """(name, type) of the schematic pin a pad carries, as the board file's pinfunction and
    pintype spell them; ("", "") without one (a KiCad that does not send it, a bare pad).
    kipy has no accessor for it: this reads the pad's private `_proto`, and gives ("", "")
    when a kipy release drops it or its `symbol_pin` (the digest and `mentions` then lack
    pin names)."""
    proto = getattr(item, "_proto", None)
    if proto is None or not hasattr(proto, "symbol_pin") or not proto.HasField("symbol_pin"):
        return "", ""
    pin = proto.symbol_pin
    kind = _PIN_TYPES.get(pin.type, "")
    if pin.no_connect:
        kind = f"{kind}+no_connect" if kind else "no_connect"
    return pin.name, kind


def _die_delay(item) -> float:
    """KiCad's pad-to-die delay in ps (a pad property since KiCad 10, sent as attoseconds);
    0 without one. kipy 0.7 has no accessor for it: read from the pad's private `_proto`,
    0 when a release lacks it (the pair's delays then miss what KiCad adds for the die)."""
    proto = getattr(item, "_proto", None)
    if proto is None or not hasattr(proto, "pad_to_die_delay") or not proto.HasField("pad_to_die_delay"):
        return 0.0
    return proto.pad_to_die_delay.value_as / 1e6  # attoseconds -> ps


def _convert_zone(item) -> tuple[model.ZoneFill, ...]:
    if item.is_rule_area():
        return ()
    return tuple(
        model.ZoneFill(item.id.value, item.net.name, canonical_layer(layer),
                       tuple(_polygon(polygon) for polygon in polygons))
        for layer, polygons in item.filled_polygons.items() if is_copper_layer(layer)
    )


def _pad_polygons(board, call, raw_pads, layers) -> tuple[dict[str, dict[str, tuple[model.Polygon, ...]]], set[str]]:
    """Copper and paste shapes of the given pads, per canonical layer (two RPCs per layer),
    and the ids of pads whose shape KiCad only had in an outdated form.

    After an undo, KiCad 10.0 answers id lookups of the undone footprint's pads with a
    copy that is no longer on the board (measured: the pre-undo position, until the
    board is reopened). Every pad-shape call goes by id, so such a pad's shape is
    the copy's. A copy that differs only in placement (moved, rotated, flipped) is
    mapped onto the pad as the board has it. Any other difference (measured: an SMD pad
    turned through-hole, still answered for as the SMD pad on B.Cu only) gets the shape
    built from the pad's own, fresh padstack (`_standard_pad_polygons`) when it is a
    standard one, and is reported otherwise.
    """
    polygons_by_pad: dict[str, dict[str, tuple[model.Polygon, ...]]] = defaultdict(dict)
    if not raw_pads or not layers:
        return polygons_by_pad, set()
    answered = {item.id.value: item for item in call("get_items_by_id", board.get_items_by_id,
                                                     [pad.id for pad in raw_pads])}
    flip = _flipped_layers(layers)
    placements, outdated = {}, set()
    for pad in raw_pads:
        copy = answered.get(pad.id.value, pad)
        if _same_item(copy, pad):
            continue
        mirrored = copy.padstack.drill.start_layer != pad.padstack.drill.start_layer  # a flip swaps them
        placements[pad.id.value] = (mirrored, _placement_map(copy, pad, mirrored))
        if _shape_bytes(copy, mirrored) != _shape_bytes(pad, mirrored):
            built = _standard_pad_polygons(pad, layers)
            if built is None:
                outdated.add(pad.id.value)
            else:
                polygons_by_pad[pad.id.value] = built
    asking = [pad for pad in raw_pads if pad.id.value not in polygons_by_pad]  # the rest: KiCad's own shapes
    if not asking:
        return polygons_by_pad, outdated
    asked = list(dict.fromkeys([*layers, *(flip.get(layer, layer) for layer in layers)]))
    presence = call("check_padstack_presence_on_layers",
                    board.check_padstack_presence_on_layers, asking, asked)
    wanted: dict[object, list] = defaultdict(list)  # layer KiCad is asked for -> [(pad, board layer)]
    for pad in asking:
        mirrored = placements.get(pad.id.value, (False, None))[0]
        for layer in layers:
            query = flip.get(layer, layer) if mirrored else layer
            if presence.get(pad, {}).get(query, False):
                wanted[query].append((pad, layer))
    for query, entries in wanted.items():
        candidates = [pad for pad, _ in entries]
        shapes = call("get_pad_shapes_as_polygons", board.get_pad_shapes_as_polygons, candidates, query)
        if len(shapes) != len(candidates):
            # kipy's list overload omits absent polygons rather than returning None slots.
            shapes = [call("get_pad_shapes_as_polygons", board.get_pad_shapes_as_polygons, pad, query)
                      for pad in candidates]
        for (pad, layer), shape in zip(entries, shapes):
            if shape is not None:
                polygon = _polygon(shape)
                if pad.id.value in placements:
                    polygon = _place_polygon(polygon, *placements[pad.id.value])
                polygons_by_pad[pad.id.value][canonical_layer(layer)] = (polygon,)
    return polygons_by_pad, outdated


_PASTE_SIDE = {BoardLayer.BL_F_Paste: BoardLayer.BL_F_Cu, BoardLayer.BL_B_Paste: BoardLayer.BL_B_Cu}


def _standard_pad_polygons(pad, layers) -> dict[str, tuple[model.Polygon, ...]] | None:
    """A pad's copper (and paste) shapes on `layers`, built from its padstack as
    `get_pads` returns it (fresh, unlike the id-based shape calls); None when a shape is
    not a plain circle, rectangle, rounded rectangle or oval. Paste takes the copper
    shape of its side (KiCad's paste margin, usually 0, is left out)."""
    stack = pad.proto.pad_stack
    on = set(stack.layers)
    entries = {entry.layer: entry for entry in stack.copper_layers}
    built = {}
    for layer in layers:
        if layer not in on:
            continue
        copper = _PASTE_SIDE.get(layer, layer)
        entry = entries.get(copper)
        if entry is None and stack.copper_layers:
            if stack.type == PadStackType.PST_NORMAL:
                entry = stack.copper_layers[0]
            elif stack.type == PadStackType.PST_FRONT_INNER_BACK and copper not in (BoardLayer.BL_F_Cu,
                                                                                    BoardLayer.BL_B_Cu):
                entry = next((e for e in stack.copper_layers if e.layer not in (BoardLayer.BL_F_Cu,
                                                                                BoardLayer.BL_B_Cu)), None)
        ring = _pad_ring(pad, entry) if entry is not None else None
        if ring is None:
            return None
        built[canonical_layer(layer)] = ((ring,),)
    return built


def _pad_ring(pad, entry, tolerance_nm: int = 5_000) -> model.Ring | None:
    """One padstack layer's outline in board coordinates: its rounded rectangle (a
    circle and an oval are rounded all the way), offset, then turned by the pad's angle
    as KiCad's RotatePoint does (y points down)."""
    width, height = entry.size.x_nm, entry.size.y_nm
    if width <= 0 or height <= 0:
        return None
    shape = entry.shape
    if shape == PadStackShape.PSS_CIRCLE:
        height = width
        radius = width / 2
    elif shape == PadStackShape.PSS_OVAL:
        radius = min(width, height) / 2
    elif shape == PadStackShape.PSS_ROUNDRECT:
        radius = min(width, height) * min(max(entry.corner_rounding_ratio, 0.0), 0.5)
    elif shape == PadStackShape.PSS_RECTANGLE:
        radius = 0.0
    else:
        return None
    hx, hy = width / 2 - radius, height / 2 - radius
    steps = max(1, math.ceil((math.pi / 2) / arc_step(radius, tolerance_nm))) if radius > 0 else 0
    local = []
    for cx, cy, start in ((hx, hy, 0.0), (-hx, hy, 0.5), (-hx, -hy, 1.0), (hx, -hy, 1.5)):
        for k in range(steps + 1):
            angle = math.pi * (start + 0.5 * k / steps) if steps else 0.0
            local.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    angle = pad.padstack.angle.to_radians()
    c, s = math.cos(angle), math.sin(angle)
    (px, py), (ox, oy) = _point(pad.position), (entry.offset.x_nm, entry.offset.y_nm)
    ring = []
    for x, y in local:
        x, y = x + ox, y + oy
        point = (round(px + x * c + y * s), round(py - x * s + y * c))
        if not ring or point != ring[-1]:
            ring.append(point)
    return tuple(ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring)


def _same_item(a, b) -> bool:
    return a is b or item_bytes(a) == item_bytes(b)


def _flipped_layers(layers) -> dict:
    """Each pad layer and the layer a flip puts it on: copper mirrors through the stack."""
    copper = sorted(layer for layer in layers if is_copper_layer(layer))  # F.Cu, In1.Cu, ..., B.Cu
    flip = {layer: copper[-1 - index] for index, layer in enumerate(copper)}
    flip.update({BoardLayer.BL_F_Paste: BoardLayer.BL_B_Paste, BoardLayer.BL_B_Paste: BoardLayer.BL_F_Paste})
    return flip


def _shape_bytes(pad, mirrored: bool) -> bytes:
    """What decides a pad's shape apart from its placement. A flip also mirrors the
    pad's own geometry (offsets, chamfered corners, custom shapes) and swaps its
    layers, so for a flipped pair those are left out too."""
    stack = type(pad.proto.pad_stack)()
    stack.CopyFrom(pad.proto.pad_stack)
    stack.ClearField("angle")
    if mirrored:
        for name in ("layers", "front_outer_layers", "back_outer_layers"):
            stack.ClearField(name)
        for drill in (stack.drill, stack.secondary_drill, stack.tertiary_drill):
            drill.ClearField("start_layer")
            drill.ClearField("end_layer")
        for layer in stack.copper_layers:
            for name in ("layer", "offset", "trapezoid_delta", "chamfered_corners", "custom_shapes"):
                layer.ClearField(name)
    return bytes([pad.proto.type]) + stack.SerializeToString(deterministic=True)


def _placement_map(copy, pad, mirrored: bool):
    """Board-to-board map from the copy's placement to the pad's: into the copy's own
    frame, mirrored across its x axis for a flip, out through the pad's frame.
    Rotations follow KiCad's RotatePoint (y points down)."""
    (cx, cy), (px, py) = _point(copy.position), _point(pad.position)
    copy_angle, pad_angle = copy.padstack.angle.to_radians(), pad.padstack.angle.to_radians()
    c0, s0 = math.cos(copy_angle), math.sin(copy_angle)
    c1, s1 = math.cos(pad_angle), math.sin(pad_angle)
    sign = -1 if mirrored else 1

    def place(point: model.Point) -> model.Point:
        dx, dy = point[0] - cx, point[1] - cy
        local_x, local_y = dx * c0 - dy * s0, sign * (dx * s0 + dy * c0)
        return (round(px + local_x * c1 + local_y * s1), round(py - local_x * s1 + local_y * c1))
    return place


def _place_polygon(polygon: model.Polygon, mirrored: bool, place) -> model.Polygon:
    """A mirror reverses each ring's winding; reversing the points keeps it."""
    rings = (tuple(place(point) for point in ring) for ring in polygon)
    return tuple(ring[::-1] if mirrored else ring for ring in rings)


def _track_groups(raw_tracks, digests) -> dict[Key, list[bytes]]:
    groups: dict[Key, list[bytes]] = defaultdict(list)
    for item, digest in zip(raw_tracks, digests):
        groups[(canonical_layer(item.layer), "arcs" if hasattr(item, "mid") else "tracks")].append(digest)
    return groups


def _timed_call(board, method: str) -> tuple[object, Exception | None, float]:
    """(result, error, ms) of one board getter; the error is re-raised by the polling thread."""
    before = time.perf_counter_ns()
    try:
        return getattr(board, method)(), None, (time.perf_counter_ns() - before) / 1e6
    except Exception as exc:
        return None, exc, (time.perf_counter_ns() - before) / 1e6


class _ConnectionPool:
    """One KiCad connection per worker thread; a connection never serves two requests at once.

    KiCad answers mostly one request at a time, but Python decodes one reply while KiCad
    works on the next: 4 calls took 29 ms in parallel versus 41 ms sequentially (measured).
    """

    def __init__(self, boards):
        self._boards: queue.Queue = queue.Queue()
        for board in boards:
            self._boards.put(board)
        self._local = threading.local()
        self._executor = ThreadPoolExecutor(len(boards), thread_name_prefix="kicad-ipc",
                                            initializer=self._claim)

    def _claim(self):
        self._local.board = self._boards.get_nowait()

    def _run(self, method: str) -> tuple[object, Exception | None, float]:
        return _timed_call(self._local.board, method)

    def read(self, methods: dict[str, str]) -> dict[str, tuple[object, Exception | None, float]]:
        futures = {source: self._executor.submit(self._run, method) for source, method in methods.items()}
        return {source: future.result() for source, future in futures.items()}

    def close(self) -> None:
        self._executor.shutdown(wait=True)


@dataclass(frozen=True)
class PollResult:
    snapshot: model.BoardSnapshot
    dirty: frozenset[Key]  # (layer, kind) groups whose content changed since the last poll
    full_read: bool
    outdated_pads: int = 0  # pads drawn from an outdated KiCad copy (see _pad_polygons)


class BoardReader:
    """Incremental reader: fingerprint raw IPC items, convert only new or changed items.

    `pool_boards` are extra connections to the same board for parallel reads (see
    `connect_reader`). One reader per open board; create a new one after a board switch.
    """

    def __init__(self, board, slow_interval_s: float = 1.0, clock=time.monotonic, pool_boards=()):
        self.board = board
        self.slow_interval_s = slow_interval_s
        self._clock = clock
        self._pool = _ConnectionPool(pool_boards) if pool_boards else None
        self._last_slow: float | None = None
        self._busy_since_read = True
        self._hashes: dict[object, bytes] = {}
        self._pad_layers: list = []
        self._outdated_pads: set[bytes] = set()  # digests of pads KiCad had only an outdated shape for
        self._cache: dict[str, dict[bytes, object]] = {}  # source -> item digest -> converted record
        self._parts: dict[str, object] = {
            "tracks": (), "arcs": (), "vias": (), "footprints": (), "pads": (), "zones": (),
            "outline": model.Outline(()), "stackup": model.Stackup(()), "display": {}, "graphics": (),
            "footprint_by_pad": {}, "drawings": (),
        }
        self._warnings: dict[str, list[str]] = {}
        self._timings: dict[str, float] = {}  # of the poll in progress, in ms

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()

    # --- Timed KiCad calls --------------------------------------------------------------

    def _timed(self, name: str, function, *args):
        before = time.perf_counter_ns()
        result = function(*args)
        self._timings[name] = self._timings.get(name, 0.0) + (time.perf_counter_ns() - before) / 1e6
        return result

    def _call(self, name: str, function, *args):
        try:
            return self._timed(name, function, *args)
        except Exception as exc:
            self._raise(exc)

    def _digests(self, items) -> list[bytes]:
        return self._timed("hash", lambda: [item_digest(item) for item in items])

    def _read(self, methods: dict[str, str]) -> dict[str, object]:
        if self._pool is None:
            replies = {source: _timed_call(self.board, method) for source, method in methods.items()}
        else:
            replies = self._pool.read(methods)
        raw = {}
        for source, (result, error, ms) in replies.items():
            self._timings[methods[source]] = self._timings.get(methods[source], 0.0) + ms
            if error is not None:
                self._raise(error)
            raw[source] = result
        return raw

    def _raise(self, error: Exception):
        if _is_busy(error):
            self._busy_since_read = True
            raise KiCadBusy(str(error)) from error
        raise error

    # --- Change detection ---------------------------------------------------------------

    def _slow_due(self) -> bool:
        return (self._busy_since_read or self._last_slow is None
                or self._clock() - self._last_slow >= self.slow_interval_s)

    def _slow_hashes(self, raw: dict[str, object], digests: dict[str, list[bytes]]) -> dict[object, bytes]:
        """Hashes of the slow-tier sources; also stores their item digests in `digests`."""
        hashes: dict[object, bytes] = {}
        for source in ("pads", "footprints", "zones"):
            digests[source] = self._digests(raw[source])
            hashes[source] = combine(digests[source])
        hashes["shapes"] = self._timed("hash", fingerprint, raw["shapes"])
        hashes["texts"] = self._timed("hash", fingerprint, raw["texts"])
        hashes["stackup"] = self._timed("hash", stackup_digest, raw["stackup"])
        hashes["enabled_layers"] = self._timed("hash", fingerprint, raw["enabled_layers"])
        return hashes

    def _convert_cached(self, source, items, digests, convert):
        """Reuse records for unchanged digests. Returns (all, added, removed) records."""
        old = self._cache.get(source, {})
        new = {digest: old[digest] if digest in old else convert(item) for item, digest in zip(items, digests)}
        self._cache[source] = new
        return ([new[d] for d in digests], [new[d] for d in new.keys() - old.keys()],
                [old[d] for d in old.keys() - new.keys()])

    def poll(self, full: bool = False) -> PollResult:
        """Raises KiCadBusy while an interactive KiCad tool runs; retry on the next poll."""
        started = time.perf_counter_ns()
        self._timings = timings = {}
        slow = full or self._slow_due()
        variant = self._call("expand_text_variables", active_variant, self.board)  # cheap; every poll
        raw = self._read(FAST_SOURCES if not slow else {**FAST_SOURCES, **SLOW_SOURCES})
        digests = {source: self._digests(raw[source]) for source in ("tracks", "vias")}
        hashes: dict[object, bytes] = {key: combine(group)
                                       for key, group in _track_groups(raw["tracks"], digests["tracks"]).items()}
        hashes["vias"] = combine(digests["vias"])
        fast_keys = set(hashes) | {k for k in self._hashes if k not in SLOW_SOURCES}
        if not slow and any(hashes.get(k) != self._hashes.get(k) for k in fast_keys):
            slow = True  # an edit just landed; footprints or pads may have changed with it
            raw.update(self._read(SLOW_SOURCES))
        if slow:
            hashes.update(self._slow_hashes(raw, digests))
            self._last_slow = self._clock()
            self._busy_since_read = False
        else:
            hashes.update({k: v for k, v in self._hashes.items() if k in SLOW_SOURCES})

        changed = {k for k in hashes.keys() | self._hashes.keys() if hashes.get(k) != self._hashes.get(k)}
        dirty = self._convert_changed(raw, digests, changed)
        self._hashes = hashes
        timings["total"] = (time.perf_counter_ns() - started) / 1e6
        parts, warnings = self._parts, self._warnings
        snapshot = model.BoardSnapshot(
            self.board.name, dict(parts["display"]), parts["tracks"], parts["arcs"], parts["vias"],
            parts["pads"], parts["footprints"], parts["zones"], parts["outline"], parts["stackup"],
            tuple(w for group in warnings.values() for w in group), timings,
            graphics=parts["graphics"], drawings=parts["drawings"], variant=variant,
        )
        return PollResult(snapshot, frozenset(dirty), slow, len(self._outdated_pads))

    # --- Conversion of changed sources (order matters: pads need footprints and layers) --

    def _convert_changed(self, raw: dict[str, object], digests: dict[str, list[bytes]],
                         changed: set) -> set[Key]:
        """Update `_parts` for every changed source; returns the dirty display groups."""
        dirty: set[Key] = {k for k in changed if isinstance(k, tuple)}
        if dirty:  # only track/arc groups so far
            self._convert_tracks(raw["tracks"], digests["tracks"])
        if "vias" in changed:
            records, _, _ = self._timed("convert", self._convert_cached, "vias", raw["vias"],
                                        digests["vias"], _convert_via)
            self._parts["vias"] = tuple(records)
            dirty.add(("", "vias"))
        if "footprints" in changed:
            self._convert_footprints(raw["footprints"], digests["footprints"])
            dirty.add(("", "footprints"))
        if "enabled_layers" in changed:
            dirty |= self._set_pad_layers(raw["enabled_layers"])
        if changed & {"stackup", "enabled_layers"}:
            self._convert_stackup(raw["stackup"], raw["enabled_layers"])
            dirty.add(("", "stackup"))
        if changed & {"pads", "footprints", "enabled_layers"}:
            dirty |= self._convert_pads(raw["pads"], digests["pads"])
        if "zones" in changed:
            records, added, removed = self._timed("convert", self._convert_cached, "zones", raw["zones"],
                                                  digests["zones"], _convert_zone)
            self._parts["zones"] = tuple(fill for fills in records for fill in fills)
            dirty |= {(fill.layer, "zones") for fills in added + removed for fill in fills}
        if changed & {"shapes", "footprints"}:
            # KiCad's outline includes Edge.Cuts drawn inside footprints (multi-board alignment)
            warnings: list[str] = []
            outline = self._timed("convert", _outline, _with_footprint_shapes(raw["shapes"], raw["footprints"]),
                                  warnings)
            self._warnings["outline"] = warnings
            if outline != self._parts["outline"]:
                self._parts["outline"] = outline
                dirty.add(("", "outline"))
            old = set(self._parts["graphics"])
            self._parts["graphics"] = self._timed("convert", _copper_graphics, raw["shapes"], raw["footprints"])
            dirty |= {(graphic.layer, "graphics") for graphic in old ^ set(self._parts["graphics"])}
        if changed & {"shapes", "texts", "stackup", "enabled_layers"}:  # layer names come with the stackup
            drawings = self._timed("convert", _drawings, raw["shapes"], raw["texts"], self._parts["display"])
            if drawings != self._parts["drawings"]:
                self._parts["drawings"] = drawings
                dirty.add(("", "drawings"))
        return dirty

    def _convert_tracks(self, raw_tracks, digests: list[bytes]) -> None:
        records, _, _ = self._timed("convert", self._convert_cached, "tracks", raw_tracks,
                                    digests, _convert_track)
        self._parts["tracks"] = tuple(r for r in records if isinstance(r, model.Track))
        self._parts["arcs"] = tuple(r for r in records if isinstance(r, model.Arc))

    def _convert_footprints(self, raw_footprints, digests: list[bytes]) -> None:
        records, _, _ = self._timed("convert", self._convert_cached, "footprints", raw_footprints,
                                    digests, _convert_footprint)
        get_box = self.board.get_item_bounding_box
        boxes = self._call("get_item_bounding_box", get_box, raw_footprints) if raw_footprints else []
        if len(boxes) != len(records):
            boxes = [self._call("get_item_bounding_box", get_box, item) for item in raw_footprints]
        self._parts["footprints"] = tuple(
            replace(record, bbox_nm=(int(box.pos.x), int(box.pos.y),
                                     int(box.size.x), int(box.size.y))) if box is not None else record
            for (record, _), box in zip(records, boxes)
        )
        self._parts["footprint_by_pad"] = {pad: record.id for record, pads in records for pad in pads}

    def _set_pad_layers(self, enabled_layers) -> set[Key]:
        """Layers whose pad shapes are read; every existing pad group is redrawn."""
        dirty = {group for record in self._parts["pads"] for group in record.groups}
        self._pad_layers = [layer for layer in enabled_layers if is_copper_layer(layer)]
        # Stencil apertures: KiCad's pad shape on the paste layer (~2 ms per layer, measured).
        self._pad_layers += [layer for layer in enabled_layers
                             if layer in (BoardLayer.BL_F_Paste, BoardLayer.BL_B_Paste)]
        self._cache.pop("pads", None)  # pad shapes depend on which copper layers exist
        return dirty

    def _convert_stackup(self, raw_stackup, enabled_layers) -> None:
        get_name = self.board.get_layer_name
        self._parts["display"] = {canonical_layer(layer): self._call("get_layer_name", get_name, layer)
                                  for layer in enabled_layers}
        self._warnings["stackup"] = []
        self._parts["stackup"] = self._timed("convert", _stackup, raw_stackup, canonical_layer,
                                             self._warnings["stackup"])

    def _convert_pads(self, raw_pads, digests: list[bytes]) -> set[Key]:
        """The pads; the layers whose pads changed, and the footprint list when a pad's
        footprint, number or net changed (each footprint's message lists its pads)."""
        listed = _pad_list(self._parts["pads"])
        footprint_by_pad = self._parts["footprint_by_pad"]
        cached = self._cache.get("pads", {})
        fresh = [pad for pad, digest in zip(raw_pads, digests) if digest not in cached]
        shapes, outdated = _pad_polygons(self.board, self._call, fresh, self._pad_layers)  # RPCs for new pads only
        records, added, removed = self._timed("convert", self._convert_cached, "pads", raw_pads, digests,
                                              lambda item: _convert_pad(item, shapes))
        self._outdated_pads = {digest for pad, digest in zip(raw_pads, digests)
                               if (digest in self._outdated_pads if digest in cached else pad.id.value in outdated)}
        owner = [footprint_by_pad.get(record.id, "") for record in records]
        self._parts["pads"] = tuple(record if record.footprint_id == fp else replace(record, footprint_id=fp)
                                    for record, fp in zip(records, owner))
        self._warnings["pads"] = [f"Pad {record.id} has no matching footprint in the snapshot"
                                  for record, fp in zip(records, owner) if not fp]
        dirty = {group for record in added + removed for group in record.groups}
        if _pad_list(self._parts["pads"]) != listed:  # a renamed net changes no footprint
            dirty.add(("", "footprints"))
        return dirty


def _pad_list(pads) -> tuple[tuple[str, str, str, str], ...]:
    """What the footprint list says of each pad (protocol.footprints_message)."""
    return tuple((pad.id, pad.footprint_id, pad.number, pad.net) for pad in pads)


def connect_reader(connections: int = 4, timeout_ms: int = 3000, **options) -> BoardReader:
    """A reader with `connections` parallel IPC connections (1 = sequential)."""
    boards = [connect_board(timeout_ms) for _ in range(max(1, connections))]
    return BoardReader(boards[0], pool_boards=boards if connections > 1 else (), **options)


def read_snapshot(board) -> model.BoardSnapshot:
    """One complete read (used by the dump command and tests)."""
    return BoardReader(board).poll(full=True).snapshot
