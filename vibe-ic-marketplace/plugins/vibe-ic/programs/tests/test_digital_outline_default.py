"""Digital outline percentages need a supplied bound to decide acceptance."""
import json
import subprocess
import sys

import pytest

from test_digital_hardmacro_check import PROG, make_kit, build_gds


@pytest.mark.parametrize("limit,mismatch", [(None, False), (2, True), (10, False)])
def test_default_does_not_invent_digital_outline_limit(tmp_path, limit, mismatch):
    project = make_kit(tmp_path, gds=build_gds(width_um=105))
    output = tmp_path / "result.json"
    command = [sys.executable, str(PROG), str(project), "--json", str(output)]
    if limit is not None:
        command += ["--tol-pct", str(limit)]
    subprocess.run(command, capture_output=True, text=True)
    report = json.loads(output.read_text())
    row = report["summary"]["packages"][0]
    assert ("OUTLINE_MISMATCH" in {f["rule"] for f in report["findings"]}) == mismatch
    assert report["summary"]["tol_pct"] == limit
    assert row["extent_delta_pct"]["w"] > 0
    assert row["extent_delta_pct"]["h"] == 0
    if limit is None:
        assert row["outline_delta_role"] == "observation"
        assert row["missing_document_targets"] == ["lef_gds_outline_delta_pct", "lef_gds_registration_offset_um"]


def test_missing_native_view_still_fails_without_outline_limit(tmp_path):
    project = make_kit(tmp_path)
    next(project.rglob("*.lef")).unlink()
    output = tmp_path / "result.json"
    run = subprocess.run([sys.executable, str(PROG), str(project), "--json", str(output)],
                         capture_output=True, text=True)
    report = json.loads(output.read_text())
    assert run.returncode == 1
    assert "VIEW_MISSING" in {f["rule"] for f in report["findings"]}
