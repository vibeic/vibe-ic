"""LEF/GDS registration is identity in stored GDS coordinates."""
import json
import subprocess
import sys

import pytest

import analog_lef_gds_outline_check as analog
from test_analog_lef_gds_outline_check import PROG as ANALOG, _block_list, _lef, _gds, build_gds
from test_digital_hardmacro_check import PROG as DIGITAL, make_kit, build_gds as digital_gds
from test_issue595_a8_producer_emits_one_frame import E, _project, flat_gds, FakeStage


@pytest.mark.parametrize("digital", [False, True])
@pytest.mark.parametrize("limit,mismatch", [(None, True), (0.01, True), (0.03, True)])
def test_registration_identity_cannot_be_waived_by_a_micron_tolerance(tmp_path, digital, limit, mismatch):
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
    assert row["registration_offset_role"] == "geometric identity in GDS database units"
    assert row["registration_offset_dbu"] == pytest.approx([20, 0])
    assert row["registration_status"] == "FAIL"
    assert "lef_gds_registration_offset_um" not in row["missing_document_targets"]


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


def _without_gds_units(raw):
    records = []
    position = 0
    while position < len(raw):
        length = int.from_bytes(raw[position:position + 2], "big")
        if raw[position + 2] != 3:
            records.append(raw[position:position + length])
        position += length
    return b"".join(records)


@pytest.mark.parametrize("digital", [False, True])
@pytest.mark.parametrize("offset", [0.001, -0.001])
def test_one_native_unit_misregistration_fails(tmp_path, digital, offset):
    if digital:
        project = make_kit(tmp_path, gds=digital_gds(origin_um=(offset, 0)))
        program = DIGITAL
    else:
        project = tmp_path
        _block_list(project, ["amp"])
        _lef(project, "amp", 100, 100)
        _gds(project, "amp", build_gds(100, 100, origin_um=(offset, 0)))
        program = ANALOG
    output = project / "registration.json"
    subprocess.run([sys.executable, str(program), str(project), "--json", str(output)],
                   capture_output=True)
    report = json.loads(output.read_text())
    row = report["summary"]["packages"][0] if digital else report["blocks"][0]
    assert row["registration_status"] == "FAIL"
    assert row["registration_offset_dbu"] == pytest.approx([offset * 1000, 0])


@pytest.mark.parametrize("digital", [False, True])
@pytest.mark.parametrize("declaration", ["ORIGIN", "FOREIGN"])
def test_declared_frame_matches_in_native_units(tmp_path, digital, declaration):
    if digital:
        from test_digital_hardmacro_check import LEF_OK
        lef = LEF_OK.replace("ORIGIN 0 0 ;", "ORIGIN -0.02 0 ;" if declaration == "ORIGIN"
                             else "ORIGIN 0 0 ;\n  FOREIGN macro_a 0.02 0 ;")
        project = make_kit(tmp_path, lef=lef, gds=digital_gds(origin_um=(0.02, 0)))
        program = DIGITAL
    else:
        project = tmp_path
        _block_list(project, ["amp"])
        _lef(project, "amp", 100, 100,
             origin=(-0.02, 0) if declaration == "ORIGIN" else (0, 0),
             foreign=(0.02, 0) if declaration == "FOREIGN" else None)
        _gds(project, "amp", build_gds(100, 100, origin_um=(0.02, 0)))
        program = ANALOG
    output = project / "registration.json"
    subprocess.run([sys.executable, str(program), str(project), "--json", str(output)],
                   capture_output=True)
    report = json.loads(output.read_text())
    row = report["summary"]["packages"][0] if digital else report["blocks"][0]
    assert row["registration_status"] == "PASS"
    assert row["registration_offset_dbu"] == pytest.approx([0, 0])


@pytest.mark.parametrize("digital", [False, True])
def test_unreadable_units_are_not_measured(tmp_path, digital, monkeypatch):
    if digital:
        import digital_hardmacro_check as gate
        import _physical_current
        from test_digital_hardmacro_check import V_OK
        project = make_kit(tmp_path,
                           v=V_OK.replace("module macro_a (", "module macro_a (inout wire vpwr, inout wire vgnd,"),
                           gds=_without_gds_units(digital_gds()))
        monkeypatch.setattr(_physical_current, "check_kit", lambda project: None)
        result = gate.run_audit(project)
        row = result.summary["packages"][0]
        assert result.verdict == "NOT_MEASURED", [f.rule for f in result.findings]
        assert not any(f.rule == "GDS_NO_BBOX" for f in result.findings)
    else:
        _block_list(tmp_path, ["amp"])
        _lef(tmp_path, "amp", 100, 100)
        _gds(tmp_path, "amp", _without_gds_units(build_gds(100, 100)))
        rc, report = analog.build_report(tmp_path, None, None)
        row = report["blocks"][0]
        assert rc == 2
        assert report["verdict"] == "NOT_MEASURED"
    assert row["registration_status"] == "NOT_MEASURED"


@pytest.mark.parametrize("digital", [False, True])
def test_fractional_native_unit_frame_cannot_round_to_identity(tmp_path, digital):
    if digital:
        from test_digital_hardmacro_check import LEF_OK
        project = make_kit(tmp_path, lef=LEF_OK.replace("ORIGIN 0 0 ;", "ORIGIN 0 0 ;\n  FOREIGN macro_a 0.0005 0 ;"))
        program = DIGITAL
    else:
        project = tmp_path
        _block_list(project, ["amp"])
        _lef(project, "amp", 100, 100, foreign=(0.0005, 0))
        _gds(project, "amp", build_gds(100, 100))
        program = ANALOG
    output = project / "registration.json"
    subprocess.run([sys.executable, str(program), str(project), "--json", str(output)],
                   capture_output=True)
    report = json.loads(output.read_text())
    row = report["summary"]["packages"][0] if digital else report["blocks"][0]
    assert row["registration_status"] == "FAIL"
    assert row["registration_offset_dbu"] == pytest.approx([-0.5, 0])
