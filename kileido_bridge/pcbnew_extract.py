"""Run by KiCad's own Python (the one with pcbnew), not imported: board_file.read starts it.

    python pcbnew_extract.py BOARD.kicad_pcb OUT.json '["flex", "bend", "stiffener"]'

pcbnew opens the saved board, with no KiCad window, and this writes what the live reader
(kicad_reader) reads over KiCad's IPC API, as plain JSON: tracks, arcs and vias, footprints
and their pads (pcbnew's own pad shapes per layer), zone fills, copper drawn as graphics
(pcbnew's polygons), and the Edge.Cuts shapes and flex-layer drawings as shapes, which
board_file turns into an outline and drawings as kicad_reader does. Standard library and
pcbnew only (a KiCad Python may lack numpy); coordinates in KiCad nanometres, y down.
Layer names are KiCad's canonical ones ("F.SilkS"), as the IPC API's.
"""

import json
import sys
import time
from pathlib import Path

import pcbnew

_DRILL_SHAPES = {pcbnew.PAD_DRILL_SHAPE_CIRCLE: "round", pcbnew.PAD_DRILL_SHAPE_OBLONG: "oval"}
# A footprint's fields KiCad's IPC API sends apart, not among the fields kicad_reader lists.
_OWN_FIELDS = ("Reference", "Value", "Datasheet", "Description")


def _xy(value):
    return [int(value.x), int(value.y)]


def _ring(chain):
    """A SHAPE_LINE_CHAIN's points, consecutive duplicates and the closing point dropped."""
    points = []
    for index in range(chain.PointCount()):
        point = chain.CPoint(index)
        point = [int(point.x), int(point.y)]
        if not points or points[-1] != point:
            points.append(point)
    if len(points) > 1 and points[-1] == points[0]:
        points.pop()
    return points


def _polygons(shapes):
    """A SHAPE_POLY_SET as polygons: each its outline, then its holes."""
    return [[_ring(shapes.Outline(index)), *(_ring(shapes.Hole(index, hole)) for hole in range(shapes.HoleCount(index)))]
            for index in range(shapes.OutlineCount())]


def _shape(shape):
    """An Edge.Cuts or flex-layer shape as board_file reads it."""
    kind = shape.GetShape()
    if kind == pcbnew.SHAPE_T_POLY:
        return {"kind": "poly", "polygons": _polygons(shape.GetPolyShape())}
    if kind in (pcbnew.SHAPE_T_RECTANGLE, getattr(pcbnew, "SHAPE_T_RECT", -1)):
        return {"kind": "rect", "start": _xy(shape.GetStart()), "end": _xy(shape.GetEnd())}
    if kind == pcbnew.SHAPE_T_CIRCLE:
        return {"kind": "circle", "center": _xy(shape.GetCenter()), "radius": int(shape.GetRadius())}
    if kind == pcbnew.SHAPE_T_ARC:
        return {"kind": "arc", "start": _xy(shape.GetStart()), "mid": _xy(shape.GetArcMid()),
                "end": _xy(shape.GetEnd())}
    if kind == pcbnew.SHAPE_T_BEZIER:
        return {"kind": "bezier", "start": _xy(shape.GetStart()), "c1": _xy(shape.GetBezierC1()),
                "c2": _xy(shape.GetBezierC2()), "end": _xy(shape.GetEnd())}
    if kind == pcbnew.SHAPE_T_SEGMENT:
        return {"kind": "segment", "start": _xy(shape.GetStart()), "end": _xy(shape.GetEnd())}
    return {"kind": "other", "name": shape.SHAPE_T_asString()}


def _filled(shape, layer, max_error):
    """pcbnew's own polygons of a pad or a copper shape on `layer`."""
    found = pcbnew.SHAPE_POLY_SET()
    shape.TransformShapeToPolygon(found, layer, 0, max_error, pcbnew.ERROR_INSIDE)
    return [polygon for polygon in _polygons(found) if len(polygon[0]) >= 3]


def _mode(value, yes, no):
    """A via protection mode as model.PROTECTION numbers it: 1 yes, 0 no, -1 from the board's rules."""
    return 1 if value == yes else 0 if value == no else -1


def _protection(via):
    return [_mode(via.GetFrontTentingMode(), pcbnew.TENTING_MODE_TENTED, pcbnew.TENTING_MODE_NOT_TENTED),
            _mode(via.GetBackTentingMode(), pcbnew.TENTING_MODE_TENTED, pcbnew.TENTING_MODE_NOT_TENTED),
            _mode(via.GetFrontCoveringMode(), pcbnew.COVERING_MODE_COVERED, pcbnew.COVERING_MODE_NOT_COVERED),
            _mode(via.GetBackCoveringMode(), pcbnew.COVERING_MODE_COVERED, pcbnew.COVERING_MODE_NOT_COVERED),
            _mode(via.GetFrontPluggingMode(), pcbnew.PLUGGING_MODE_PLUGGED, pcbnew.PLUGGING_MODE_NOT_PLUGGED),
            _mode(via.GetBackPluggingMode(), pcbnew.PLUGGING_MODE_PLUGGED, pcbnew.PLUGGING_MODE_NOT_PLUGGED),
            _mode(via.GetCappingMode(), pcbnew.CAPPING_MODE_CAPPED, pcbnew.CAPPING_MODE_NOT_CAPPED),
            _mode(via.GetFillingMode(), pcbnew.FILLING_MODE_FILLED, pcbnew.FILLING_MODE_NOT_FILLED)]


def _rings(via):
    """Which layers keep an annular ring, as model.RINGS_* number it (KiCad's IPC
    UnconnectedLayerRemoval: 1 every layer, 2 connected only, 3 those and the ends, 4 the ends)."""
    mode = via.Padstack().UnconnectedLayerMode()
    names = {"KEEP_ALL": 1, "REMOVE_ALL": 2, "REMOVE_EXCEPT_START_AND_END": 3, "START_END_ONLY": 4}
    for name, number in names.items():
        if mode == getattr(pcbnew.PADSTACK, f"UNCONNECTED_LAYER_MODE_{name}", None):
            return number
    return 1


def _lib_id(footprint):
    identifier = footprint.GetFPID()
    library, name = str(identifier.GetLibNickname()), str(identifier.GetLibItemName())
    return f"{library}:{name}" if library else name


def _empty(zone):
    """No fill on any of the zone's copper layers. ZONE.IsFilled says yes for a zone saved
    without a fill (measured, KiCad 10.0.7), so the fills themselves are counted."""
    return all(pcbnew.SHAPE_POLY_SET(zone.GetFilledPolysList(layer)).OutlineCount() == 0
               for layer in zone.GetLayerSet().Seq() if pcbnew.IsCopperLayer(layer))


def _fill_unfilled(board, warnings):
    """Zones saved without a fill (never filled) get one; the rest keep the fill they were
    saved with, as KiCad's plots show them."""
    unfilled = [zone for zone in board.Zones() if not zone.GetIsRuleArea() and _empty(zone)]
    if not unfilled:
        return
    try:
        pcbnew.ZONE_FILLER(board).Fill(unfilled)
        warnings.append(f"{len(unfilled)} zone(s) had no fill in the saved board; filled them for this read")
    except Exception as exc:  # the zones stay empty, as the file has them
        warnings.append(f"{len(unfilled)} zone(s) have no fill in the saved board and could not be filled: {exc}")


def extract(board_path, flex_names):
    started = time.perf_counter()
    board = pcbnew.LoadBoard(str(board_path))
    settings = board.GetDesignSettings()
    max_error = int(settings.m_MaxError) or 5_000
    name = pcbnew.LSET.Name
    enabled = list(board.GetEnabledLayers().Seq())
    copper = list(board.GetEnabledLayers().CuStack())  # top to bottom
    pad_layers = copper + [layer for layer in enabled if layer in (pcbnew.F_Paste, pcbnew.B_Paste)]
    display = {name(layer): board.GetLayerName(layer) for layer in enabled}
    flex_layers = {layer for layer in enabled if display[name(layer)].casefold() in flex_names}
    warnings = []
    _fill_unfilled(board, warnings)
    data = {"board_name": Path(board_path).name, "layer_display_names": display,
            "copper_layers": [name(layer) for layer in copper],
            "board_thickness_nm": int(settings.GetBoardThickness()),
            "tracks": [], "arcs": [], "vias": [], "pads": [], "footprints": [], "zones": [], "graphics": [],
            "edge_shapes": [], "flex_shapes": [], "flex_texts": [], "warnings": warnings}

    for item in board.GetTracks():
        kind = item.GetClass()
        item = item.Cast()
        common = {"id": item.m_Uuid.AsString()}
        if kind == "PCB_VIA":
            data["vias"].append({**common, "net": item.GetNetname(), "pos": _xy(item.GetPosition()),
                                 "diameter": int(item.GetWidth(item.TopLayer())), "drill": int(item.GetDrillValue()),
                                 "layer_top": name(item.TopLayer()), "layer_bottom": name(item.BottomLayer()),
                                 "protection": _protection(item), "rings": _rings(item)})
            continue
        common.update(layer=name(item.GetLayer()), net=item.GetNetname(), start=_xy(item.GetStart()))
        if kind == "PCB_ARC":
            data["arcs"].append({**common, "mid": _xy(item.GetMid()), "end": _xy(item.GetEnd()),
                                 "width": int(item.GetWidth())})
        else:
            data["tracks"].append({**common, "end": _xy(item.GetEnd()), "width": int(item.GetWidth())})

    shapes = [(item, True) for item in board.GetDrawings()]
    for footprint in board.Footprints():
        footprint_id = footprint.m_Uuid.AsString()
        pads = list(footprint.Pads())
        pins = {}
        for pad in pads:
            number = str(pad.GetNumber())
            pin_name, pin_type = str(pad.GetPinFunction()), str(pad.GetPinType())
            if number and (pin_name or pin_type) and number not in pins:  # pads sharing a number share its pin
                pins[number] = [number, pin_name, pin_type]
            size = pad.GetDrillSize()
            drill = [int(size.x), int(size.y)] if (size.x, size.y) != (0, 0) else None
            polygons = {}
            for layer in pad_layers:
                if pad.FlashLayer(layer):
                    found = _filled(pad, layer, max_error)
                    if found:
                        polygons[name(layer)] = found
            data["pads"].append({
                "id": pad.m_Uuid.AsString(), "footprint_id": footprint_id, "number": number,
                "net": pad.GetNetname(), "pos": _xy(pad.GetPosition()), "drill": drill, "polygons": polygons,
                "drill_shape": _DRILL_SHAPES.get(pad.GetDrillShape()),  # an SMD pad's too, as KiCad's IPC API sends it
                "drill_angle_rad": pad.GetOrientation().AsRadians(), "pin_name": pin_name, "pin_type": pin_type,
                # The pad-to-die delay only matters to the live bridge's phase analysis: left out here.
                "die_delay_ps": 0.0,
                "npth": pad.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH})  # unplated, also with a copper ring
        box = footprint.GetBoundingBox(False)  # without texts, as the IPC API's bounding box
        models = list(footprint.Models())
        data["footprints"].append({
            "id": footprint_id, "reference": footprint.GetReference(), "pos": _xy(footprint.GetPosition()),
            "rotation_rad": footprint.GetOrientation().AsRadians(),
            "side": "bottom" if footprint.GetLayer() == pcbnew.B_Cu else "top",
            "model_paths": [model.m_Filename for model in models],
            "bbox_nm": [int(box.GetX()), int(box.GetY()), int(box.GetWidth()), int(box.GetHeight())],
            "model_visible": [bool(model.m_Show) for model in models], "dnp": bool(footprint.IsDNP()),
            "value": footprint.GetValue(), "lib_id": _lib_id(footprint),
            "fields": [[str(field.GetName()), str(field.GetText())] for field in footprint.GetFields()
                       if str(field.GetName()) and str(field.GetName()) not in _OWN_FIELDS],
            "pins": sorted(pins.values())})
        shapes += [(item, False) for item in footprint.GraphicalItems()]

    for zone in board.Zones():
        if zone.GetIsRuleArea():
            continue
        for layer in zone.GetLayerSet().Seq():
            if pcbnew.IsCopperLayer(layer):
                fill = pcbnew.SHAPE_POLY_SET(zone.GetFilledPolysList(layer))  # fractured, as KiCad keeps it
                data["zones"].append({"id": zone.m_Uuid.AsString(), "net": zone.GetNetname(), "layer": name(layer),
                                      "polygons": _polygons(fill)})

    for item, on_board in shapes:
        kind = item.GetClass()
        item = item.Cast()
        layer = item.GetLayer()
        if kind in ("PCB_TEXT", "PCB_TEXTBOX"):
            if on_board and layer in flex_layers:  # flex mode reads texts on its layers
                if kind == "PCB_TEXTBOX":
                    start, end = _xy(item.GetStart()), _xy(item.GetEnd())
                    where = [(start[0] + end[0]) // 2, (start[1] + end[1]) // 2]
                else:
                    where = _xy(item.GetPosition())
                data["flex_texts"].append({"id": item.m_Uuid.AsString(), "layer": name(layer), "pos": where,
                                           "text": item.GetText()})
            continue
        if kind != "PCB_SHAPE":
            continue
        uid = item.m_Uuid.AsString()
        if pcbnew.IsCopperLayer(layer):
            found = _filled(item, layer, max_error)
            if found:
                data["graphics"].append({"id": uid, "net": item.GetNetname(), "layer": name(layer), "polygons": found})
        elif layer == pcbnew.Edge_Cuts:
            data["edge_shapes"].append(_shape(item))
        elif on_board and layer in flex_layers:
            data["flex_shapes"].append({"id": uid, "layer": name(layer), **_shape(item)})

    data["read_ms"] = (time.perf_counter() - started) * 1000
    return data


if __name__ == "__main__":
    board_file, output, names = sys.argv[1:4]
    result = extract(board_file, {value.casefold() for value in json.loads(names)})
    Path(output).write_text(json.dumps(result), encoding="utf-8")
