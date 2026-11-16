"""Registration bounds are supplied; alignment uses stored GDS coordinates."""
import json
import subprocess
import sys

import pytest

import analog_lef_gds_outline_check as analog
from test_analog_lef_gds_outline_check import PROG as ANALOG, _block_list, _lef, _gds, build_gds
from test_digital_hardmacro_check import PROG as DIGITAL, make_kit, build_gds as digital_gds
from test_issue595_a8_producer_emits_one_frame import E, _project, flat_gds, FakeStage


@pytest.mark.parametrize("digital", [False, True])
@pytest.mark.parametrize("limit,mismatch", [(None, False), (0.01, True), (0.03, False)])
def test_no_implicit_registration_bound(tmp_path, digital, limit, mismatch):
    if digital:
        project = make_kit(tmp_path, gds=digital_gds(origin_um=(0.02, 0)))
        program = DIGITAL
    else:
        project = tmp_path
        _block_list(project, ["amp"])
        _lef(project, "amp", 100, 100)
        _gds(project, "amp", build_gds(100, 100, origin_um=(0.02, 0)))
        program = ANALOG
    output = tmp_path / "result.json"
    command = [sys.executable, str(program), str(project), "--json", str(output)]
    if limit is not None:
        command += ["--tol-um", str(limit)]
    subprocess.run(command, capture_output=True, text=True)
    report = json.loads(output.read_text())
    if digital:
        row = report["summary"]["packages"][0]
        findings = report["findings"]
    else:
        row = report["blocks"][0]
        findings = row.get("findings", [])
    assert any(f["rule"].endswith("REGISTRATION_MISMATCH") for f in findings) == mismatch
    if limit is None:
        assert row["registration_offset_role"] == "observation"
        assert "lef_gds_registration_offset_um" in row["missing_document_targets"]


def test_sub_old_tolerance_native_grid_offset_is_actually_aligned(tmp_path):
    gds = _project(tmp_path, gds=flat_gds(ll=(-5, 0)))
    result = E.align_to_lef_frame(tmp_path, "blk", gds, FakeStage(), "/pdk", "unit")
    assert result["status"] == "ALIGNED"
    assert result["moved_dbu"] == [5, 0]
    assert analog.parse_gds_bbox_extent(gds.read_bytes())[:2] == (0, 0)


def test_matching_native_coordinates_do_not_move(tmp_path):
    raw = flat_gds(ll=(0, 0))
    gds = _project(tmp_path, gds=raw)
    result = E.align_to_lef_frame(tmp_path, "blk", gds, FakeStage(), "/pdk", "unit")
    assert result["status"] == "ALREADY_ALIGNED"
    assert gds.read_bytes() == raw


@pytest.mark.parametrize("offset,grid", [(-3, "MANUFACTURINGGRID 0.005 ;"), (-5, "")])
def test_small_offset_without_a_grid_preserving_move_is_not_aligned(tmp_path, offset, grid):
    raw = flat_gds(ll=(offset, 0))
    gds = _project(tmp_path, gds=raw)
    result = E.align_to_lef_frame(tmp_path, "blk", gds, FakeStage(grid_text=grid), "/pdk", "unit")
    assert result["status"] == "NOT_ALIGNED"
    assert gds.read_bytes() == raw


def test_one_native_unit_translation_error_does_not_commit_the_stream(tmp_path, monkeypatch):
    raw = flat_gds(ll=(-20, 0))
    gds = _project(tmp_path, gds=raw)
    translate = E.translate_structure
    monkeypatch.setattr(E, "translate_structure", lambda data, name, dx, dy:
                        translate(data, name, dx - 1, dy))
    result = E.align_to_lef_frame(tmp_path, "blk", gds, FakeStage(), "/pdk", "unit")
    assert result["rule"] == "A8GDS_FRAME_MOVE_DID_NOT_LAND"
    assert gds.read_bytes() == raw


def test_unrepresentable_lef_frame_is_not_rounded_into_alignment(tmp_path):
    raw = flat_gds(ll=(0, 0))
    gds = _project(tmp_path, gds=raw, foreign=(0.0005, 0))
    result = E.align_to_lef_frame(tmp_path, "blk", gds, FakeStage(), "/pdk", "unit")
    assert result["status"] == "NOT_ALIGNED"
    assert gds.read_bytes() == raw
