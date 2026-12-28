"""Bridge -> Blender frames: a small JSON header plus raw little-endian arrays.

Frame layout (all lengths big-endian uint32):

    [frame_length][header_length][header JSON, UTF-8][array bytes, in header order]

`frame_length` counts everything after itself. The header lists each array as
{"name", "dtype", "shape"}; the receiver reads them with numpy.frombuffer, which
costs ~0.02 ms for 52k points versus ~8 ms for the same data as JSON. The
decoder needs only the standard library and numpy, so the Blender add-on
vendors a copy of `FrameDecoder` and `decode_frame` (blender_addon/kileido/client.py).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import struct
from collections import defaultdict

import numpy as np

from . import model
from .diff import Key
from .geometry import sample_arc
from .via_rings import copper_order, ringed_masks

PROTOCOL = 1
MAX_FRAME_BYTES = 64 * 1024 * 1024
DTYPES = {"<i4", "|u1", "<f4"}  # "|" = single byte, no byte order
DEFAULT_THICKNESS_NM = 1_600_000  # board thickness when the stackup cannot give one
# Every frame type the bridge sends (here and in loop.py); the add-on's client.py lists the same ones.
# (Not the server's "welcome": the handshake, which the add-on's client.py takes itself.)
MESSAGE_TYPES = ("snapshot_begin", "board", "layer_data", "footprints", "stackup", "flex", "snapshot_end",
                 "appearance", "selection", "status", "export", "findings", "phase_list", "phase_pair")
_LENGTH = struct.Struct(">I")


def encode_frame(header: dict, arrays: dict[str, np.ndarray] | None = None) -> bytes:
    arrays = arrays or {}
    specs, blobs = [], []
    for name, array in arrays.items():
        array = np.ascontiguousarray(array)
        dtype = array.dtype.newbyteorder("<").str
        if dtype not in DTYPES:
            raise ValueError(f"unsupported array dtype {array.dtype} for {name}")
        specs.append({"name": name, "dtype": dtype, "shape": list(array.shape)})
        blobs.append(array.astype(dtype, copy=False).tobytes())
    head = json.dumps({**header, "protocol": PROTOCOL, "arrays": specs}, separators=(",", ":")).encode("utf-8")
    body = _LENGTH.pack(len(head)) + head + b"".join(blobs)
    if len(body) > MAX_FRAME_BYTES:
        raise ValueError(f"frame of {len(body)} bytes exceeds {MAX_FRAME_BYTES}")
    return _LENGTH.pack(len(body)) + body


def proof(token: str, side: str, nonce: str) -> str:
    """HMAC-SHA256 of "<side>:<nonce>" under the token: each end shows it knows the token
    without sending it, "viewer" in Blender's hello and "bridge" in the bridge's welcome."""
    return hmac.new(token.encode("utf-8"), f"{side}:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()


def _shape(shape) -> bool:
    return (isinstance(shape, list) and len(shape) <= 8 and
            all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in shape))


def decode_frame(body: bytes) -> tuple[dict, dict[str, np.ndarray]]:
    """Decode one frame body (without its leading frame_length). Anything malformed raises
    ValueError: before its hello, the peer may be any local process."""
    try:
        (head_length,) = _LENGTH.unpack_from(body, 0)
        header = json.loads(body[4:4 + head_length].decode("utf-8"))
    except (struct.error, RecursionError) as exc:
        raise ValueError(f"malformed frame header: {exc}") from None
    specs = header.pop("arrays", None) if isinstance(header, dict) else None
    if not isinstance(specs, list):
        raise ValueError("frame header is not an object with an array table")
    offset = 4 + head_length
    arrays = {}
    for spec in specs:
        if not isinstance(spec, dict) or not isinstance(spec.get("name"), str) or not _shape(spec.get("shape")):
            raise ValueError("malformed array table entry")
        if not isinstance(spec.get("dtype"), str) or spec["dtype"] not in DTYPES:
            raise ValueError(f"unsupported dtype {spec.get('dtype')}")
        dtype = np.dtype(spec["dtype"])
        count = math.prod(spec["shape"])  # exact: a numpy product could wrap past the size check
        size = count * dtype.itemsize
        if offset + size > len(body):
            raise ValueError("frame shorter than its array table")
        arrays[spec["name"]] = np.frombuffer(body, dtype, count, offset).reshape(spec["shape"])
        offset += size
    if offset != len(body):
        raise ValueError("trailing bytes after the last array")
    return header, arrays


class FrameDecoder:
    """Accumulates stream bytes; returns every complete frame. Handles split and merged reads."""

    def __init__(self, max_frame_bytes: int = MAX_FRAME_BYTES):
        self._buffer = bytearray()
        self.max_frame_bytes = max_frame_bytes

    def feed(self, data: bytes) -> list[tuple[dict, dict[str, np.ndarray]]]:
        self._buffer += data
        frames = []
        while len(self._buffer) >= 4:
            (length,) = _LENGTH.unpack_from(self._buffer, 0)
            if length > self.max_frame_bytes:
                raise ValueError(f"incoming frame of {length} bytes exceeds {self.max_frame_bytes}")
            if len(self._buffer) < 4 + length:
                break
            body = bytes(self._buffer[4:4 + length])
            del self._buffer[:4 + length]
            frames.append(decode_frame(body))
        return frames


# --- Message builders (bridge side) -----------------------------------------------------

def _rings(entries: list[tuple[int, bool, model.Ring]]) -> dict[str, np.ndarray]:
    """Flatten (item_index, is_hole, ring) into offset-indexed arrays."""
    starts = np.zeros(len(entries) + 1, dtype="<i4")
    starts[1:] = np.cumsum([len(ring) for _, _, ring in entries], dtype=np.int64)
    points = np.array([p for _, _, ring in entries for p in ring], dtype="<i4").reshape(-1, 2)
    return {"points": points, "ring_start": starts,
            "ring_item": np.array([i for i, _, _ in entries], dtype="<i4"),
            "ring_hole": np.array([h for _, h, _ in entries], dtype="|u1")}


def _polygon_entries(index: int, polygons) -> list[tuple[int, bool, model.Ring]]:
    return [(index, n > 0, ring) for polygon in polygons for n, ring in enumerate(polygon)]


def tracks_message(snapshot: model.BoardSnapshot, layer: str, revision: int) -> bytes:
    """Straight tracks and sampled arcs of one layer as independent segments."""
    ids, rows, items = [], [], []
    for track in snapshot.tracks:
        if track.layer == layer:
            items.append(len(ids))
            rows.append((*track.start, *track.end, track.width))
            ids.append(track.id)
    for arc in snapshot.arcs:
        if arc.layer == layer:
            points = sample_arc(arc.start, arc.mid, arc.end)
            for a, b in zip(points, points[1:]):
                items.append(len(ids))
                rows.append((*a, *b, arc.width))
            ids.append(arc.id)
    header = {"type": "layer_data", "layer": layer, "kind": "tracks", "revision": revision, "ids": ids}
    return encode_frame(header, {"seg": np.array(rows, dtype="<i4").reshape(-1, 5),
                                 "item": np.array(items, dtype="<i4")})


def _pad_drill(pad: model.Pad) -> tuple[tuple[int, int, int, int], float, int, int] | None:
    """A pad's hole as ((x, y, width, height), angle, oval, plated); None without one."""
    if not pad.drill or min(pad.drill) <= 0:
        return None
    oval = pad.drill_shape == "oval"
    # Plated when the pad has copper anywhere, unless KiCad calls it NPTH: an unplated hole
    # can still have a copper ring (a connector's shell slots).
    plated = not pad.npth and any(name not in model.PASTE_LAYERS for name in pad.polygons)
    return (*pad.pos, *pad.drill), pad.drill_angle_rad, int(oval), int(plated)


def fill_message(snapshot: model.BoardSnapshot, layer: str, kind: str, revision: int) -> bytes:
    """Pads, stencil apertures (`paste`), zones or copper graphics of one layer as rings;
    `ring_hole` marks inner rings."""
    ids, entries = [], []
    if kind == "graphics":  # one item per polygon: a graphic's strokes overlap at their joints
        for graphic in snapshot.graphics:
            if graphic.layer == layer:
                for polygon in graphic.polygons:
                    entries += _polygon_entries(len(ids), (polygon,))
                    ids.append(graphic.id)
        header = {"type": "layer_data", "layer": layer, "kind": kind, "revision": revision, "ids": ids}
        return encode_frame(header, _rings(entries))
    drills = []  # (item index, *_pad_drill(pad)) for pads with a hole
    drill_pads = []  # per drill: its pad's footprint id and pad number ("" for a mounting hole)
    for item in snapshot.zones if kind == "zones" else snapshot.pads:
        if kind == "zones":
            polygons = item.polygons if item.layer == layer else ()
            if not polygons:
                continue
        else:
            polygons = item.polygons.get(layer, ())
            if not polygons and not (kind == "pads" and layer in item.layers):
                continue  # bare holes have no rings but are kept on their pad layers
            drill = _pad_drill(item) if kind == "pads" else None
            if drill is not None:
                drills.append((len(ids), *drill))
                drill_pads.append([item.footprint_id, item.number])
        entries += _polygon_entries(len(ids), polygons)
        ids.append(item.id)
    header = {"type": "layer_data", "layer": layer, "kind": kind, "revision": revision, "ids": ids}
    if kind == "pads":
        header["drill_pads"] = drill_pads  # the reflowed solder's through-hole joints (solder.py)
    arrays = _rings(entries)
    if kind == "pads":
        drill_items, rows, angles, ovals, plated = zip(*drills) if drills else ((),) * 5
        arrays.update({"drill": np.array(rows, dtype="<i4").reshape(-1, 4),
                       "drill_item": np.array(drill_items, dtype="<i4"),
                       "drill_angle": np.array(angles, dtype="<f4"),
                       "drill_oval": np.array(ovals, dtype="|u1"),
                       "drill_plated": np.array(plated, dtype="|u1")})
    return encode_frame(header, arrays)


def vias_message(snapshot: model.BoardSnapshot, revision: int) -> bytes:
    layers = sorted({v.layer_top for v in snapshot.vias} | {v.layer_bottom for v in snapshot.vias})
    index = {name: i for i, name in enumerate(layers)}
    copper = copper_order(snapshot)
    header = {"type": "layer_data", "layer": "", "kind": "vias", "revision": revision,
              "ids": [v.id for v in snapshot.vias], "layers": layers, "copper": copper}
    return encode_frame(header, {
        "via": np.array([(*v.pos, v.diameter, v.drill) for v in snapshot.vias], dtype="<i4").reshape(-1, 4),
        "span": np.array([(index[v.layer_top], index[v.layer_bottom]) for v in snapshot.vias],
                         dtype="<i4").reshape(-1, 2),
        "protect": _protect(snapshot.vias),
        # Bit i: a ring on header["copper"][i] (up to 32 layers, so read the bits unsigned).
        "ringed": ringed_masks(snapshot, copper).astype(np.uint32).view(np.int32)})


def _protect(vias) -> np.ndarray:
    """(n, 8) per model.PROTECTION: 1 yes, 0 no, 2 the board's rules (the appearance's via_rules)."""
    found = np.array([v.protection for v in vias], dtype=np.int8).reshape(-1, len(model.PROTECTION))
    return np.where(found < 0, 2, found).astype("|u1")


def outline_message(snapshot: model.BoardSnapshot, revision: int) -> bytes:
    """The board outline's rings; while it is malformed also every Edge.Cuts line as
    segments (`stroke`: x1, y1, x2, y2) and the problem locations (`problem`: x, y)."""
    outline = snapshot.outline
    header = {"type": "layer_data", "layer": "", "kind": "outline", "revision": revision, "ids": []}
    arrays = _rings(_polygon_entries(0, outline.polygons))
    arrays["stroke"] = np.array([(*a, *b) for line in outline.strokes for a, b in zip(line, line[1:])],
                                dtype="<i4").reshape(-1, 4)
    arrays["problem"] = np.array(outline.problems, dtype="<i4").reshape(-1, 2)
    return encode_frame(header, arrays)


def footprints_message(snapshot: model.BoardSnapshot, revision: int) -> bytes:
    """Every footprint with its placement, models and identity, and all its pads, SMD and
    drilled alike: [pad id, number, net] each, in the board's order (`pads`)."""
    pads = defaultdict(list)
    for pad in snapshot.pads:
        if pad.footprint_id:
            pads[pad.footprint_id].append([pad.id, pad.number, pad.net])
    return encode_frame({"type": "footprints", "revision": revision, "footprints": [
        {"id": f.id, "ref": f.reference, "x": f.pos[0], "y": f.pos[1], "rot": f.rotation_rad,
         "side": f.side, "bbox_nm": f.bbox_nm, "model_paths": f.model_paths,
         "model_visible": f.model_visible, "dnp": f.dnp, "lib_id": f.lib_id, "value": f.value,
         "fields": f.fields, "pins": f.pins, "pads": pads.get(f.id, [])}
        for f in snapshot.footprints]})


def selection_message(selected, pair, footprints, pads, revision: int) -> bytes:
    """What to highlight: the selected nets' tracks/arcs/vias, their differential-pair
    partner's, and selected footprints with their pads."""
    return encode_frame({"type": "selection", "revision": revision,
                         "selected": list(selected), "pair": list(pair),
                         "footprints": list(footprints), "pads": list(pads)})


def stackup_message(snapshot: model.BoardSnapshot, revision: int) -> bytes:
    return encode_frame({"type": "stackup", "revision": revision, "warnings": list(snapshot.warnings),
                         "display_names": snapshot.layer_display_names,
                         "layers": [model.to_jsonable(layer) for layer in snapshot.stackup.layers]})


COPPER_KINDS = ("tracks", "arcs", "zones", "pads", "graphics")


def messages_for(snapshot: model.BoardSnapshot, dirty: frozenset[Key], revision: int) -> list[bytes]:
    """One frame per dirty display group; arcs and tracks share a layer's track object."""
    frames = []
    for layer in sorted({layer for layer, kind in dirty if kind in ("tracks", "arcs")}):
        frames.append(tracks_message(snapshot, layer, revision))
    for layer, kind in sorted(k for k in dirty if k[1] in ("pads", "paste", "zones", "graphics")):
        frames.append(fill_message(snapshot, layer, kind, revision))
    if any(kind in COPPER_KINDS for _, kind in dirty) and any(v.rings != model.RINGS_ALL for v in snapshot.vias):
        dirty = dirty | {("", "vias")}  # a via's rings follow the copper it connects to
    builders = {"vias": vias_message, "outline": outline_message,
                "footprints": footprints_message, "stackup": stackup_message}
    for kind, build in builders.items():
        if ("", kind) in dirty:
            frames.append(build(snapshot, revision))
    return frames


# --- Complete snapshots (bridge start-up, resync and dump files) -------------------------

def copper_layers(snapshot: model.BoardSnapshot) -> set[str]:
    names = {t.layer for t in snapshot.tracks} | {a.layer for a in snapshot.arcs} | {z.layer for z in snapshot.zones}
    names |= {layer for pad in snapshot.pads for layer in pad.layers}
    names |= {v.layer_top for v in snapshot.vias} | {v.layer_bottom for v in snapshot.vias}
    names |= {g.layer for g in snapshot.graphics}
    names |= {entry.name for entry in snapshot.stackup.layers if entry.type == "copper"}
    return names


def layer_heights_nm(snapshot: model.BoardSnapshot) -> tuple[dict[str, int], int, list[str]]:
    """Copper heights: B.Cu = 0, other layers at the top of their copper, walking the top-first stackup upward.

    Missing or incomplete stackups give evenly spaced layers over 1.6 mm plus a warning, never invented materials.
    """
    names = copper_layers(snapshot)
    stack = snapshot.stackup.layers
    order = [entry.name for entry in stack]
    if "F.Cu" in order and "B.Cu" in order:
        span = stack[order.index("F.Cu"):order.index("B.Cu") + 1]
        if all(entry.thickness_nm is not None for entry in span):
            heights, z = {}, 0
            for entry in reversed(span):
                z += entry.thickness_nm
                if entry.type == "copper":
                    heights[entry.name] = 0 if entry.name == "B.Cu" else z
            if names <= heights.keys():
                return heights, z, []
    inner = sorted(n for n in names if n not in ("F.Cu", "B.Cu"))
    bottom_up = ["B.Cu", *reversed(inner), "F.Cu"]
    gaps = max(1, len(bottom_up) - 1)
    heights = {name: i * DEFAULT_THICKNESS_NM // gaps for i, name in enumerate(bottom_up)}  # F.Cu exactly on top
    return heights, DEFAULT_THICKNESS_NM, ["Stackup height unavailable; showing evenly spaced layers over 1.6 mm"]


def kicad_layer_z(snapshot: model.BoardSnapshot) -> dict[str, int]:
    """Copper heights as KiCad measures a via (BOARD_STACKUP::GetLayerDistance): F.Cu and
    B.Cu at their outer faces, an inner layer halfway through its copper, so the distance
    between two layers is KiCad's via height. Without a full stackup, layer_heights_nm's."""
    heights, _, warnings = layer_heights_nm(snapshot)
    if warnings:
        return heights
    copper = {entry.name: entry.thickness_nm or 0 for entry in snapshot.stackup.layers if entry.type == "copper"}
    return {name: z if name in ("F.Cu", "B.Cu") else z - copper.get(name, 0) // 2 for name, z in heights.items()}


def board_origin_nm(snapshot: model.BoardSnapshot) -> tuple[int, int]:
    """Centre of the Edge.Cuts bounding box; the live bridge fixes it at its first snapshot."""
    points = [p for polygon in snapshot.outline.polygons for ring in polygon for p in ring]
    if not points:
        return 0, 0
    xs, ys = zip(*points)
    return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2


def board_message(snapshot: model.BoardSnapshot, revision: int, origin_nm: tuple[int, int] | None = None,
                  board_path: str = "", appearance: dict | None = None, export: dict | None = None) -> bytes:
    """`export`: where Blender's kicad-cli workers read the board (the bridge's live
    copy with unsaved edits), the project folder for ${KIPRJMOD}, kicad-cli, and
    KiCad's settings folder (for the path variables kicad-cli substitutes)."""
    heights, thickness, warnings = layer_heights_nm(snapshot)
    return encode_frame({
        "type": "board", "revision": revision, "board_name": snapshot.board_name,
        "origin_nm": list(origin_nm or board_origin_nm(snapshot)),
        "layers": [{"name": name, "z_m": heights.get(name, 0) * 1e-9, "copper": True} for name in sorted(heights)],
        "board_thickness_m": thickness * 1e-9, "warnings": [*snapshot.warnings, *warnings],
        "board_path": board_path, "appearance": appearance or {}, "export": export or {},
        # Copper, mask and other non-dielectric thicknesses from KiCad's stackup (for 3D copper).
        "layer_thickness_m": {entry.name: entry.thickness_nm * 1e-9 for entry in snapshot.stackup.layers
                              if entry.type != "dielectric" and entry.thickness_nm},
    })


def export_message(export: dict, revision: int) -> bytes:
    """The export settings alone: the selected assembly variant changed, nothing else."""
    return encode_frame({"type": "export", "revision": revision, "export": export})


def all_keys(snapshot: model.BoardSnapshot) -> frozenset[Key]:
    keys = {(t.layer, "tracks") for t in snapshot.tracks} | {(a.layer, "arcs") for a in snapshot.arcs}
    keys |= {group for pad in snapshot.pads for group in pad.groups}
    keys |= {(z.layer, "zones") for z in snapshot.zones}
    keys |= {(g.layer, "graphics") for g in snapshot.graphics}
    keys |= {("", "vias"), ("", "outline"), ("", "footprints"), ("", "stackup")}
    return frozenset(keys)


def flex_message(report: dict | None, revision: int) -> bytes:
    """Flex mode's panel content (`flex_checks.report`); None: the board has no flex."""
    return encode_frame({"type": "flex", "revision": revision, "flex": report})


def findings_message(payload: dict, revision: int) -> bytes:
    """Findings for the Findings column (`findings_watch.FindingsWatch`), header only:
    {"type": "findings", "revision", "findings": {"status": "ok" | "none" | "unsaved",
    "folder": "<project>/.kileidoscope" or "", "drc": {"state": "idle" | "running" |
    "failed", "error", "run"}, "prompt": {"state": "idle" | "making" | "ready" | "failed",
    "run", "text", "error"}, "catalogue": [{"id", "group", "title", "v1"}], "groups":
    [{"id", "title"}], "sources": {"drc": ..., "file": ...}}}. Each source is
    `findings.resolve_file`'s payload, or `findings.status_payload`'s without a file.
    Never part of a snapshot: sent after it, so a findings resolve never delays the board."""
    return encode_frame({"type": "findings", "revision": revision, "findings": payload})


def snapshot_frames(snapshot: model.BoardSnapshot, revision: int = 1,
                    origin_nm: tuple[int, int] | None = None, board_path: str = "",
                    appearance: dict | None = None, export: dict | None = None,
                    flex: dict | None = None) -> list[bytes]:
    """Everything Blender needs to show a board from scratch, in apply order."""
    return [encode_frame({"type": "snapshot_begin", "revision": revision}),
            board_message(snapshot, revision, origin_nm, board_path, appearance, export),
            *messages_for(snapshot, all_keys(snapshot), revision),
            flex_message(flex, revision),
            encode_frame({"type": "snapshot_end", "revision": revision})]


# --- Dynamic phase of differential pairs (kileido_bridge/phase.py) ------------------------
# Not part of a snapshot: the bridge sends them after it, and when a pair's copper changes.
# Blender asks for other settings with a `phase_settings` frame (client.request_phase_settings).

def phase_list_message(keys, settings: dict, warnings, pending: int, revision: int) -> bytes:
    """The pairs that exist now (Blender drops any other), the settings they were
    computed with, and how many are still waiting for their turn."""
    return encode_frame({"type": "phase_list", "revision": revision, "keys": list(keys),
                         "settings": settings, "warnings": list(warnings), "pending": pending})


def phase_pair_message(info: dict, traces: dict, revision: int, centreline: dict | None = None) -> bytes:
    """One pair: its terminals, delays and markers in the header; per side ("p", "n")
    its path in walking order (`<side>_xyz`: x, y, z in nm), the delay from the start
    (`<side>_t`, ps), how far that side is ahead of its partner (`<side>_lead`, ps;
    negative: lagging) and the track width (`<side>_width`, nm) at each point. `centreline`:
    Δt along the pair for the chart export, `along` (nm along the centreline) and `dt` (ps)."""
    arrays = {}
    for side, (xyz, delay, lead, width) in traces.items():
        arrays[f"{side}_xyz"] = np.rint(xyz).astype("<i4").reshape(-1, 3)
        arrays[f"{side}_t"] = np.asarray(delay, dtype="<f4")
        arrays[f"{side}_lead"] = np.asarray(lead, dtype="<f4")
        arrays[f"{side}_width"] = np.rint(width).astype("<i4")
    for name, values in (centreline or {}).items():
        arrays[name] = np.rint(values).astype("<i4") if name == "along" else np.asarray(values, dtype="<f4")
    return encode_frame({"type": "phase_pair", "revision": revision, **info}, arrays)
