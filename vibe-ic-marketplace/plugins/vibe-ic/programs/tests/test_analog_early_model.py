"""flow109 base_A6.early_model_correlation: the original comparison (full population, native unit)
without the approval/hash layer; no declaration -> NOT_MEASURED METRIC_AUTHORITY_ABSENT."""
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


def _native(**points):
    """unit_alpha native block: name -> (value, native unit)."""
    return {"unit_alpha": {"attributed_measurements": [
        {"name": name, "native_value": value, "native_unit": unit, "status": "PASS"}
        for name, (value, unit) in points.items()]}}


def _declare(root, points=("vout",), *, limit=None, reference_value=0.6, unit="V", reference_unit="V",
             reference="input/early.json"):
    (root / "requirements/base_A6").mkdir(parents=True)
    (root / "input").mkdir(exist_ok=True)
    (root / "input/early.json").write_text(json.dumps({
        "measurements": {"unit_alpha": {name: reference_value for name in points}},
        "units": {"unit_alpha": {name: reference_unit for name in points}}}))
    (root / "requirements/base_A6/early_model_correlation.json").write_text(json.dumps({
        "reference": reference, "limits": {"unit_alpha": {name: limit or {"max": 0.01} for name in points}},
        "units": {"unit_alpha": {name: unit for name in points}}}))


def _grade(root, native):
    return flow_engine.measure(_check(), native, {}, {"has_analog": True}, root)


def test_no_declared_early_model_is_not_measured_authority_absent(tmp_path):
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert rows[0]["missing"] == "METRIC_AUTHORITY_ABSENT: requirements/base_A6/early_model_correlation.json"
    assert rows[0]["source"] == _check()[0]["source"]


@pytest.mark.parametrize("native,expected", [(0.605, "PASS"), (0.65, "FAIL")])
def test_full_declaration_is_graded_against_the_declared_limit(tmp_path, native, expected):
    _declare(tmp_path)
    rows = _grade(tmp_path, _native(vout=(native, "V")))
    assert [(row["metric"], row["status"]) for row in rows] == [("early_model_correlation.unit_alpha.vout", expected)]
    assert rows[0]["value"] == pytest.approx(abs(native - 0.6))
    assert rows[0]["source"] == _check()[0]["source"]


def test_partial_declaration_is_one_not_measured_row_naming_uncovered_points(tmp_path):
    _declare(tmp_path, ("vout",))
    native = _native(vout=(0.6, "V"), iq=(3e-5, "A"))
    native["unit_beta"] = {"attributed_measurements": [{"name": "gain", "native_value": 2.0, "native_unit": "1"}]}
    rows = _grade(tmp_path, native)
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert "unit_alpha.iq" in rows[0]["missing"] and "unit_beta.gain" in rows[0]["missing"]
    assert rows[0]["uncovered"] == ["unit_alpha.iq", "unit_beta.gain"]


def test_declared_point_without_native_value_is_not_measured(tmp_path):
    _declare(tmp_path, ("vout", "iq"))
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert "unit_alpha.iq" in rows[0]["missing"]


def test_native_unit_mismatch_fails(tmp_path):
    _declare(tmp_path, unit="mV", reference_unit="mV")
    rows = _grade(tmp_path, _native(vout=(0.6, "V")))
    assert [row["status"] for row in rows] == ["FAIL"]
    assert "native unit" in rows[0]["reason"]


@pytest.mark.parametrize("case", ["native_nonfinite", "native_unit_absent", "reference_absent", "unit_mismatch",
                                  "limit_malformed", "declaration_damaged", "reference_outside"])
def test_declared_early_model_bad_inputs_are_not_measured(tmp_path, case):
    native = _native(vout=(float("nan") if case == "native_nonfinite" else 0.6,
                           None if case == "native_unit_absent" else "V"))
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
    assert all(row.get("missing") for row in rows)
