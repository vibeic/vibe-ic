"""ATPG percentages are observations until the design declares a target."""

import json

import pytest

import flow_engine as engine


ROWS = [
    ("early_transition_atpg", "early_fault_coverage", "early_atpg"),
    ("path_delay_atpg", "path_fault_coverage", "requires_path_atpg"),
    ("small_delay_defect_atpg", "sdd_graded_fault_coverage", "requires_sdd"),
    ("final_test_patterns_and_test_activity", "final_test_pattern_coverage", "requires_dft"),
]


@pytest.mark.parametrize("name,metric,feature", ROWS)
@pytest.mark.parametrize("target,expected", [(None, "PASS"), (80, "FAIL"), (50, "PASS")])
def test_coverage_is_judged_only_against_a_declared_target(tmp_path, name, metric, feature, target, expected):
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == name)
    if target is not None:
        docs = tmp_path / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
            "fields": {metric: {"min": target}}}))
    native = engine.ToolResult(True, 0, {metric: 60, "test_protocol_errors": 0}, native_steps=[{
        "name": "ATPG", "ran": True, "exit_code": 0, "status": "PASS"}])
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, {feature: True}, elapsed=0)
    assert result["status"] == expected
    assert result["native_metrics"][metric] == 60
    if target is None:
        observation = next(item for item in result["observations"] if item["metric"] == metric)
        assert observation["status"] == "OBSERVED"
        assert observation["values"][metric] == 60
        assert observation["limit"] is None
    else:
        check = next(item for item in result["metrics"] if item["metric"] == metric)
        assert check["limit"] == {"min": target}


@pytest.mark.parametrize("name,metric,feature", ROWS)
@pytest.mark.parametrize("native_status,code", [("NOT_MEASURED", 2), ("FAIL", 1)])
def test_no_declared_target_preserves_native_failure(tmp_path, name, metric, feature, native_status, code):
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == name)
    native = engine.ToolResult(True, code, {"test_protocol_errors": 0}, native_steps=[{
        "name": "ATPG", "ran": True, "exit_code": code, "status": native_status}])
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, {feature: True}, elapsed=0)
    assert result["status"] == native_status


def test_a_missing_declared_coverage_measurement_remains_unmeasured(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
        "fields": {"path_fault_coverage": {"min": 80}}}))
    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == "path_delay_atpg")
    native = engine.ToolResult(True, 0, {}, native_steps=[{
        "name": "ATPG", "ran": True, "exit_code": 0, "status": "PASS"}])
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, {"requires_path_atpg": True}, elapsed=0)
    assert result["status"] == "NOT_MEASURED"
