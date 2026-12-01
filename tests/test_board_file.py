"""board_file: a saved board read with no KiCad running, against the live reads of the same
boards (tests/fixtures/*.kicad_dump.json, made over KiCad's IPC API by `python -m
kileido_bridge dump`). The synthetic board's dump is older than its board file (tracks
were added since), so only its pads, zone and outline are compared."""

import json
import os
import shutil
from pathlib import Path

import pytest

from kileido_bridge import board_file, hatch, model

FIXTURES = Path(__file__).resolve().parent / "fixtures"
_CLI = [shutil.which("kicad-cli") or "", r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "KiCad", "10.0", "bin", "kicad-cli.exe")]
KICAD_CLI = next((path for path in _CLI if path and Path(path).is_file()), "")
PYTHON = hatch.find_python(KICAD_CLI)  # KiCad 10's: the fixtures are KiCad 10 boards
needs_kicad = pytest.mark.skipif(not PYTHON, reason="no KiCad Python with pcbnew")


def live(name):
    return model.snapshot_from_jsonable(json.loads((FIXTURES / f"{name}.kicad_dump.json").read_text(encoding="utf-8")))


def area(polygons):
    """The outlines' area, mm²."""
    return sum(abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]))) / 2
               for polygon in polygons for ring in polygon[:1]) / 1e12


def same_pads(filed, seen):
    pads = {pad.id: pad for pad in seen.pads}
    assert {pad.id for pad in filed.pads} == set(pads)
    for pad in filed.pads:
        other = pads[pad.id]
        assert (pad.footprint_id, pad.number, pad.net, pad.pos, pad.drill) == \
               (other.footprint_id, other.number, other.net, other.pos, other.drill)
        assert set(pad.polygons) == set(other.polygons), pad.number
        for layer, polygons in pad.polygons.items():
            assert area(polygons) == pytest.approx(area(other.polygons[layer]), rel=1e-3)


@needs_kicad
def test_the_wire_board_reads_as_kicad_sent_it():
    seen, filed = live("wire_test"), board_file.read(FIXTURES / "wire_test.kicad_pcb", python=PYTHON)
    assert filed.layer_display_names == seen.layer_display_names
    footprints = {footprint.id: footprint for footprint in seen.footprints}
    assert {footprint.id for footprint in filed.footprints} == set(footprints)
    for footprint in filed.footprints:
        other = footprints[footprint.id]
        for name in ("reference", "pos", "side", "model_paths", "model_visible", "dnp", "value", "lib_id",
                     "fields", "pins"):
            assert getattr(footprint, name) == getattr(other, name), (footprint.reference, name)
        assert footprint.rotation_rad == pytest.approx(other.rotation_rad)
    same_pads(filed, seen)
    pads = {pad.id: pad for pad in seen.pads}
    assert all(pad.drill_shape == pads[pad.id].drill_shape for pad in filed.pads)
    assert all(pad.drill_angle_rad == pytest.approx(pads[pad.id].drill_angle_rad) for pad in filed.pads)
    zones = {(zone.id, zone.layer): zone for zone in seen.zones}
    assert {(zone.id, zone.layer) for zone in filed.zones} == set(zones)
    for zone in filed.zones:
        assert area(zone.polygons) == pytest.approx(area(zones[(zone.id, zone.layer)].polygons), rel=1e-4)
    assert area(filed.outline.polygons) == pytest.approx(area(seen.outline.polygons))
    assert [(layer.name, layer.type, layer.thickness_nm) for layer in filed.stackup.layers] == \
           [(layer.name, layer.type, layer.thickness_nm) for layer in seen.stackup.layers]
    assert filed.warnings == ()


@needs_kicad
def test_a_zone_saved_without_its_fill_is_filled():
    """The synthetic board was saved before its zone was filled (its live dump was made
    after pressing B): read from the file, it is filled as KiCad filled it."""
    seen, filed = live("synthetic_rf_geometry"), board_file.read(FIXTURES / "synthetic_rf_geometry.kicad_pcb",
                                                                  python=PYTHON)
    (zone,), (other,) = filed.zones, seen.zones
    assert (zone.id, zone.layer, zone.net) == (other.id, other.layer, other.net)
    assert area(zone.polygons) == pytest.approx(area(other.polygons), rel=1e-4)
    assert any("no fill" in warning for warning in filed.warnings)
    same_pads(filed, seen)
    assert area(filed.outline.polygons) == pytest.approx(area(seen.outline.polygons))


def test_the_stackup_comes_from_the_board_text():
    """Named as KiCad's IPC API names them, with the dielectric values that API leaves out."""
    text = (FIXTURES / "synthetic_rf_geometry.kicad_pcb").read_text(encoding="utf-8")
    copper = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    layers = board_file.stackup(text, set(copper), copper, 1_600_000).layers
    assert [(layer.name, layer.type, layer.thickness_nm) for layer in layers] == \
           [(layer.name, layer.type, layer.thickness_nm) for layer in live("synthetic_rf_geometry").stackup.layers]
    dielectric = layers[1]
    assert (dielectric.material, dielectric.epsilon_r, dielectric.loss_tangent) == ("synthetic", 4.0, 0.01)


def test_a_board_saved_without_a_stackup_gets_kicads_default():
    """As KiCad 10 sent it for the wire board, which has no stackup in its file."""
    seen = live("wire_test")
    assert "(stackup" not in (FIXTURES / "wire_test.kicad_pcb").read_text(encoding="utf-8")
    layers = board_file.stackup("", set(seen.layer_display_names), ["F.Cu", "B.Cu"], 1_600_000).layers
    assert [(layer.name, layer.type, layer.thickness_nm) for layer in layers] == \
           [(layer.name, layer.type, layer.thickness_nm) for layer in seen.stackup.layers]


def test_a_missing_board_or_kicad_python_says_so(tmp_path):
    with pytest.raises(board_file.BoardFileError, match="No such board file"):
        board_file.read(tmp_path / "gone.kicad_pcb", python="python")
    board = tmp_path / "board.kicad_pcb"
    board.write_text("(kicad_pcb)", encoding="utf-8")
    with pytest.raises(board_file.BoardFileError, match="could not read"):
        board_file.read(board, python=str(tmp_path / "no-python"))
