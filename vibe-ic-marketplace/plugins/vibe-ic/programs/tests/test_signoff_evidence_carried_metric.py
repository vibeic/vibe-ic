"""The final-PV reader credits a count only to the step that measured it.

LibreLane carries earlier steps' metrics forward in State, so a count that a
step's state_in already held is that step's measurement only when its own
native report in its folder says the same (librelane_pv_signoff.produced_metrics).
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import librelane_signoff_evidence as evidence  # noqa: E402

KEY = "magic__drc_error__count"


def _put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value))
    return path


def _drc_step(tmp_path, before, after, report=None):
    layout = _put(tmp_path / "final.gds", "GDS bytes")
    folder = tmp_path / "phase3/librelane/37-a-final-drc/01-magic-drc"
    _put(folder / "config.json", {"meta": {"step": "Magic.DRC"}})
    _put(folder / "state_in.json", {"gds": str(layout), "metrics": before})
    _put(folder / "state_out.json", {"gds": str(layout), "metrics": after})
    if report is not None:
        _put(folder / "reports/drc.magic.rpt", f"top\n----\n[INFO] COUNT: {report}\n")
    return evidence.count_row(tmp_path, folder, "Magic.DRC", KEY, layout, tmp_path / "cfg")


def test_a_count_this_step_wrote_is_read(tmp_path):
    assert _drc_step(tmp_path, {}, {KEY: 0})["value"] == 0


def test_a_carried_count_without_an_own_report_is_not_measured(tmp_path):
    row = _drc_step(tmp_path, {KEY: 0}, {KEY: 0})
    assert row["value"] == evidence.NM
    assert "carried in" in row["reason"]


@pytest.mark.parametrize("report,value", [(0, 0), (12, evidence.NM)])
def test_an_unchanged_count_needs_the_steps_own_report_to_agree(tmp_path, report, value):
    assert _drc_step(tmp_path, {KEY: 0}, {KEY: 0}, report=report)["value"] == value
