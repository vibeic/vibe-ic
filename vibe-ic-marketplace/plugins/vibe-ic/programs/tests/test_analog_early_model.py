"""flow109 base_A6.early_model_correlation: declared early model -> graded; none declared -> NOT_MEASURED."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
import flow_engine


def _check():
    row = next(step for step in json.loads((PROGRAMS.parent / "flow/steps.json").read_text())["steps"]
               if step["name"] == "analog_pre_layout_nominal_performance")
    return [check for check in row["checks"] if check["metric"] == "early_model_correlation"]


def _declare(root, *, limit=None, reference_value=0.6, unit="V", reference_unit="V", reference="input/early.json"):
    (root / "requirements/base_A6").mkdir(parents=True)
    (root / "input").mkdir(exist_ok=True)
    (root / "input/early.json").write_text(json.dumps({"measurements": {"unit_alpha": {"vout": reference_value}},
                                                        "units": {"unit_alpha": {"vout": reference_unit}}}))
    (root / "requirements/base_A6/early_model_correlation.json").write_text(json.dumps({
        "reference": reference, "limits": {"unit_alpha": {"vout": limit or {"max": 0.01}}},
        "units": {"unit_alpha": {"vout": unit}}}))


def _grade(root, native):
    rows = flow_engine.measure(_check(), {"unit_alpha": native}, {}, {"has_analog": True}, root)
    return rows


def test_no_declared_early_model_is_not_measured_authority_absent(tmp_path):
    rows = _grade(tmp_path, {"vout": 0.6})
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert rows[0]["reason"] == "METRIC_AUTHORITY_ABSENT: requirements/base_A6/early_model_correlation.json"


@pytest.mark.parametrize("native,expected", [(0.605, "PASS"), (0.65, "FAIL")])
def test_declared_early_model_is_graded_against_the_declared_limit(tmp_path, native, expected):
    _declare(tmp_path)
    rows = _grade(tmp_path, {"vout": native})
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.unit_alpha.vout", expected)]
    assert rows[0]["value"] == pytest.approx(abs(native - 0.6))
    assert rows[0]["limit"] == {"max": 0.01}


@pytest.mark.parametrize("case", ["native_absent", "native_nonfinite", "reference_absent", "unit_mismatch",
                                  "limit_malformed", "declaration_damaged", "reference_outside"])
def test_declared_early_model_bad_inputs_are_not_measured(tmp_path, case):
    native = {"vout": 0.6}
    if case == "native_absent":
        native = {}
    if case == "native_nonfinite":
        native = {"vout": float("nan")}
    _declare(tmp_path, unit="V", reference_unit="mV" if case == "unit_mismatch" else "V",
             limit={"max": "0.01"} if case == "limit_malformed" else None,
             reference="../outside.json" if case == "reference_outside" else "input/early.json")
    if case == "reference_absent":
        (tmp_path / "input/early.json").unlink()
    if case == "declaration_damaged":
        path = tmp_path / "requirements/base_A6/early_model_correlation.json"
        path.write_text(path.read_text()[:20])
    rows = _grade(tmp_path, native)
    assert rows and all(row["status"] == "NOT_MEASURED" for row in rows), rows
