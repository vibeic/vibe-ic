"""No original outline tolerance is supplied by the implicit2% default."""
import json
import subprocess
import sys

import pytest

from test_analog_lef_gds_outline_check import PROG, _block_list, _lef, _gds, build_gds


@pytest.mark.parametrize("limit,expected", [(None, "PASS"), (2, "FAIL"), (10, "PASS")])
def test_only_supplied_outline_tolerance_decides(tmp_path, limit, expected):
    _block_list(tmp_path, ["amp"])
    _lef(tmp_path, "amp", 100, 100)
    _gds(tmp_path, "amp", build_gds(105, 100))
    output = tmp_path / "result.json"
    command = [sys.executable, str(PROG), str(tmp_path), "--json", str(output)]
    if limit is not None:
        command += ["--tol-pct", str(limit)]
    run = subprocess.run(command, capture_output=True, text=True)
    report = json.loads(output.read_text())
    assert report["verdict"] == expected
    assert run.returncode == (1 if expected == "FAIL" else 0)
    row = report["blocks"][0]
    assert row["width_delta_pct"] == round(5 / 105 * 100, 3)
    assert row["height_delta_pct"] == 0
    assert row["tol_pct"] == limit
    if limit is None:
        assert row["outline_delta_role"] == "observation"
        assert row["missing_document_targets"] == ["lef_gds_outline_delta_pct", "lef_gds_registration_offset_um"]


def test_missing_native_geometry_still_fails_without_outline_limit(tmp_path):
    _block_list(tmp_path, ["amp"])
    _lef(tmp_path, "amp", 100, 100)
    output = tmp_path / "result.json"
    run = subprocess.run([sys.executable, str(PROG), str(tmp_path), "--json", str(output)],
                         capture_output=True, text=True)
    report = json.loads(output.read_text())
    assert run.returncode == 1 and report["verdict"] == "FAIL"
    assert report["blocks"][0]["findings"][0]["rule"] == "A8_GDS_MISSING_FOR_LEF"
