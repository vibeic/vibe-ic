"""Declared transition coverage limits consume the native count ratio."""
import json

import pytest

import flow_atpg
import flow_engine as engine
import transition_fault_atpg_run as tdf


@pytest.mark.parametrize("detected,redundant,aborted,target,expected", [
    (1, 1, 2, 33.33332, "PASS"),
    (2, 1, 1, 66.66668, "FAIL"),
    (2, 1, 1, 66.66666, "PASS"),
    (1, 1, 2, 33.33334, "FAIL"),
    (1, 1, 0, 100, "PASS"),
    (0, 1, 0, 50, "NOT_MEASURED"),
])
def test_transition_counts_against_declared_target(
        tmp_path, detected, redundant, aborted, target, expected):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    document = docs / "L22_VERIFICATION_PLAN.json"
    document.write_text(json.dumps({"fields": {"coverage_goals": [{
        "name": "Transition fault coverage", "target_pct": target,
        "signoff_gate": True}]}}))
    coverage = tdf.coverage_math(detected, redundant, aborted)
    checks = flow_atpg.declared_transition_checks(tmp_path)
    assert len(checks) == 1
    assert checks[0]["limit"] == {"min": target}
    result = engine.measure(checks,
        {"early_fault_coverage": coverage["tdf_test_coverage_pct"]},
        {}, {"always": True}, tmp_path)
    assert result[0]["status"] == expected
    assert coverage["detected"] == detected
    assert coverage["redundant"] == redundant
    assert coverage["aborted"] == aborted
    assert coverage["testable_faults"] == detected + aborted
    if detected + aborted:
        assert coverage["tdf_test_coverage_pct"] == 100 * detected / (detected + aborted)
    else:
        assert coverage["tdf_test_coverage_pct"] is None


def test_transition_coverage_without_document_target_stays_measured(tmp_path):
    coverage = tdf.coverage_math(1, 1, 2)
    assert coverage["tdf_test_coverage_pct"] is not None
    assert flow_atpg.declared_transition_checks(tmp_path) == []
