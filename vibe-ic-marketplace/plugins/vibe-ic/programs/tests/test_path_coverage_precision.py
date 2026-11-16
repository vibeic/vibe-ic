"""Declared path-delay coverage limits consume the unrounded path ratio."""
import json

import pytest

import flow_atpg
import flow_engine as engine
import path_delay_fault_atpg_run as pdf


def _coverage(sensitised, redundant, aborted):
    records = ([{"loc_testable": True, "covered": True, "robust": False,
                 "status": "non_robust", "arrival": 4.0}] * sensitised
               + [{"loc_testable": True, "covered": False, "robust": False,
                   "status": "false_or_held"}] * redundant
               + [{"loc_testable": True, "covered": False, "robust": False,
                   "status": "aborted"}] * aborted
               + [{"loc_testable": False, "covered": False, "robust": False,
                   "status": "unmappable"}])
    return pdf.pdf_coverage_math(records, period_ns=10.0, timing_fraction=0.3)


@pytest.mark.parametrize("sensitised,redundant,aborted,target,expected", [
    (1, 1, 2, 33.33332, "PASS"),
    (2, 1, 1, 66.66668, "FAIL"),
    (2, 1, 1, 66.66666, "PASS"),
    (1, 1, 2, 33.33334, "FAIL"),
    (1, 1, 0, 100, "PASS"),
    (0, 1, 0, 50, "NOT_MEASURED"),
])
def test_path_records_against_declared_target(
        tmp_path, sensitised, redundant, aborted, target, expected):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L22_VERIFICATION_PLAN.json").write_text(json.dumps({"fields": {
        "coverage_goals": [{"name": "Path delay fault coverage",
                            "target_pct": target, "signoff_gate": True}]}}))
    coverage = _coverage(sensitised, redundant, aborted)
    checks = flow_atpg.declared_path_delay_checks(tmp_path)
    assert len(checks) == 1
    assert checks[0]["limit"] == {"min": target}
    result = engine.measure(checks,
        {"path_fault_coverage": coverage["pdf_sensitised_coverage_pct"]},
        {}, {"always": True}, tmp_path)
    assert result[0]["status"] == expected
    assert coverage["sensitised_paths"] == sensitised
    assert coverage["false_or_held_paths"] == redundant
    assert coverage["aborted_paths"] == aborted
    assert coverage["testable_paths"] == sensitised + aborted
    assert coverage["graded_paths"] == sensitised + redundant + aborted
    if sensitised + aborted:
        assert coverage["pdf_sensitised_coverage_pct"] == 100 * sensitised / (sensitised + aborted)
    else:
        assert coverage["pdf_sensitised_coverage_pct"] is None


def test_path_coverage_without_document_target_stays_measured(tmp_path):
    coverage = _coverage(1, 1, 2)
    assert coverage["pdf_sensitised_coverage_pct"] is not None
    assert flow_atpg.declared_path_delay_checks(tmp_path) == []
