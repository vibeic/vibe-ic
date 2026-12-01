"""A spec row whose own note starts with "Applied condition" is a condition, never a graded measurement.

Convention: flow/rtl_conventions.json analog_spec_row_applied_condition. A row
that does not declare it keeps the decision by key name."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
import ams_analysis_select as select
import analog_a1_spec_emit as emit
from flow_native_analog import declared_spec_checks


@pytest.mark.parametrize("note,declared", [
    ("Applied condition: `v(a)-v(b)` (external)", True),
    ("applied condition v(a)-v(b)", True),
    ("APPLIED CONDITION", True),
    ("reference (high - low)", False),
    ("applied conditions are listed below", False),
    (None, False),
])
def test_only_the_rows_own_note_prefix_declares_a_condition(note, declared):
    assert select.declared_applied_condition({"name": "vref", "note": note}) is declared
    assert select.declared_applied_condition({"name": "vref", "role": "applied_condition"}) is True


def test_selector_requires_undeclared_rows_by_key_name_and_never_a_declared_condition():
    rows = [{"name": "vref", "min": 0.8, "max": 1.2, "unit": "V"},
            {"name": "iq", "max": 50, "unit": "uA"}]
    before = select.select({"block_type": "delta_sigma", "specs": rows})
    assert {row["key"] for row in before[1]} == {"vref", "iq"}
    rows[0]["note"] = "Applied condition: `v(vrefp)-v(vrefn)`"
    after = select.select({"block_type": "delta_sigma", "specs": rows})
    assert {row["key"] for row in after[1]} == {"iq"}


@pytest.mark.parametrize("note,role", [("Applied condition: `v(p)-v(n)`", "applied_condition"),
                                       ("reference (high - low)", None)])
def test_generator_carries_the_declared_role_into_spec_json(note, role):
    raw = {"name": "Vref", "min": 0.8, "max": 1.2, "unit": "V", "note": note}
    row = emit._spec_entry("vref", {"bound": "min", "value": 0.8, "unit": "V", "raw": raw}, {})
    assert row.get("role") == role
    assert ("note" in row) is (role is not None)
    assert row["min"] == 0.8


def _project(tmp_path, note):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    row = {"name": "Vref", "target": 1.0, "min": 0.8, "max": 1.2, "unit": "V"}
    if note:
        row["note"] = note
    (docs / "L5_ADI_SPEC.json").write_text(json.dumps({"analog_blocks": [
        {"name": "conv", "type": "delta_sigma", "spec": {"specs": [row, {"name": "Iq", "max": 50, "unit": "µA"}]}}]}))
    return tmp_path


@pytest.mark.parametrize("note,expected", [
    ("Applied condition: `v(vrefp)-v(vrefn)`", "OBSERVED"),  # range AND prefix: still a condition
    ("reference (VHI-VLO)", "PASS"),                          # undeclared: unchanged key-name grading
])
def test_grader_reports_a_declared_condition_and_keeps_undeclared_rows(tmp_path, note, expected):
    project = _project(tmp_path, note)
    metrics = {"conv": {"vref": 1.0, "iq": 2e-5, "native_executed": True}}
    rows = {row["name"]: row for row in declared_spec_checks(project, metrics=metrics)}
    assert rows["Vref"]["status"] == expected, rows["Vref"]
    assert rows["Iq"]["status"] == "PASS"
    if expected == "OBSERVED":
        assert "applied condition" in rows["Vref"]["reason"]
