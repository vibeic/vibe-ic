"""SDD plugin estimates keep precision without becoming native coverage."""
import json

import pytest

import flow_atpg
import flow_engine as engine


def _measure(project, slacks, target, declared_model=True):
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_TEST.json").write_text(json.dumps({"fields": {
        "sdd_margin_ns": 1.0} if declared_model else {}}))
    goals = [] if target is None else [{"name": "Small delay fault coverage",
                "target_pct": target, "signoff_gate": True}]
    (docs / "L22_VERIFICATION_PLAN.json").write_text(json.dumps({"fields": {
        "coverage_goals": goals}}))
    source = project / "reports/phase2/dft/path_delay_coverage.json"
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps({"verdict": "PASS", "clock_period_ns": 10.0,
        "path_records": [{"idx": index, "loc_testable": True,
            "nr_verdict": "ABORT" if slack is None else "DET",
            "robust_verdict": "ABORT", "slack": slack,
            "startpoint": "launch", "endpoint": f"capture{index}",
            "arrival": None if slack is None else 10.0 - slack}
            for index, slack in enumerate(slacks)]}))
    directory = project / "sdd"
    directory.mkdir()
    result = flow_atpg.small_delay(project, directory,
                                  config={"CLOCK_PORT": "clk", "DESIGN_NAME": "unit"})
    checks = flow_atpg.declared_small_delay_checks(project)
    return result, engine.measure(checks, result["metrics"], {}, {"always": True}, project)


@pytest.mark.parametrize("slacks,target,expected_grade", [
    ([0.5, None, None], 33.33332, 100 / 3),
    ([0.5, 0.5, None], 66.66668, 200 / 3),
    ([3.0], 33.33332, (1 / 3) * 100),
    ([1.5], 66.66668, (2 / 3) * 100),
    ([0.5], 100, 100),
    ([0.5, None], 50, 50),
])
def test_declared_margin_keeps_estimate_and_target_unmeasured(tmp_path, slacks, target, expected_grade):
    result, measured = _measure(tmp_path, slacks, target)
    assert result["exit_code"] == 0
    assert "plugin estimate" in result["metrics"]["sdd_model_scope"]
    assert result["metrics"]["sdd_slack_weighted_coverage_pct"] == expected_grade
    assert "sdd_graded_fault_coverage" not in result["metrics"]
    assert len(measured) == 1
    assert measured[0]["limit"] == {"min": target}
    assert measured[0]["status"] == "NOT_MEASURED"
    assert engine.evaluate(engine.ToolResult(**result), measured) == "NOT_MEASURED"
    assert result["metrics"]["graded_faults"] == len(slacks)


def test_sdd_undeclared_model_is_still_diagnostic(tmp_path):
    result, measured = _measure(tmp_path, [0.5, None, None], 33.33332, False)
    assert result["metrics"]["sdd_slack_weighted_coverage_pct"] is not None
    assert "sdd_graded_fault_coverage" not in result["metrics"]
    assert measured[0]["status"] == "NOT_MEASURED"
    assert result["metrics"]["missing_document_targets"] == ["SDD defect margin"]


def test_sdd_no_target_keeps_measured_grade_without_inventing_a_limit(tmp_path):
    result, measured = _measure(tmp_path, [0.5, None, None], None)
    assert result["metrics"]["sdd_slack_weighted_coverage_pct"] is not None
    assert "sdd_graded_fault_coverage" not in result["metrics"]
    assert engine.evaluate(engine.ToolResult(**result), measured) == "NOT_MEASURED"
    assert measured == []
