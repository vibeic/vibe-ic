"""A row's selected tool profile is judged against the row's checks.

MEASURED (main v1.48.76, finish_step): row 64 Routed-candidate physical checks
on an analog-only die or analog hard macro, and row 84 Stream-out on an analog
hard macro, selected their analog profile, dropped every check marked
``"when": "otherwise"`` and PASSed on native exit codes with DRC/LVS/XOR
violations in the metrics. Retained ADC IP runs recorded row 64 PASS with no
check compared. A profile now keeps the row's checks whenever it would
otherwise be left with none; a metric it does not produce is NOT_MEASURED.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import flow_engine as engine

TABLE = engine.read_json(engine.TABLE)
KINDS = {
    "digital chip": dict(ic=True, has_digital=True),
    "digital hard IP": dict(hard_ip=True, has_digital=True),
    "mixed chip": dict(ic=True, has_digital=True, has_analog=True),
    "mixed hard IP": dict(hard_ip=True, has_digital=True, has_analog=True),
    "analog-only chip": dict(ic=True, has_digital=False, has_analog=True, requires_perc=True),
    "analog hard macro": dict(hard_ip=True, has_digital=False, has_analog=True),
    "assembly only": dict(assembly_only=True, has_digital=True, child_has_digital=True),
}


def _features(base):
    names = set()
    expressions = [row["when"] for row in TABLE["steps"]] + list(TABLE["predicates"].values())
    for row in TABLE["steps"]:
        expressions += [check["when"] for check in row.get("checks", [])
                        if check.get("when") not in (None, "otherwise")]
        if row["tool"].get("kind") == "profiles":
            expressions += [profile["when"] for profile in row["tool"]["profiles"]
                            if profile["when"] != "otherwise"]
    for expression in expressions:
        names.update(node.id for node in ast.walk(ast.parse(expression, mode="eval"))
                     if isinstance(node, ast.Name))
    features = dict.fromkeys(names, False)
    features.update(always=True, **base)
    for _ in range(len(TABLE["predicates"]) + 1):
        for key, expression in TABLE["predicates"].items():
            features[key] = engine.predicate(expression, features)
        for source, implied in TABLE.get("implications", {}).items():
            if features.get(source):
                features.update(dict.fromkeys(implied, True))
    return features


def _applies(check, features):
    return check.get("when") == "otherwise" or engine.predicate(check.get("when", "always"), features)


CASES = [(number, row, kind) for number, row in enumerate(TABLE["steps"], 1)
         if row["tool"].get("kind") == "profiles" and row.get("checks") for kind in KINDS]


@pytest.mark.parametrize("number,row,kind", CASES,
                         ids=[f"{number}-{row['name']}-{kind}" for number, row, kind in CASES])
def test_no_profile_of_a_row_with_checks_is_left_with_none(number, row, kind):
    features = _features(KINDS[kind])
    if not engine.predicate(row["when"], features):
        return
    tool = engine.choose_tool(row["tool"], features)
    kept = [check for check in engine.profile_checks(row, tool, features) if _applies(check, features)]
    # The table may gate every check off for a design with the check's own
    # `when`; that is an explicit statement. A profile choice alone never is.
    declared = [check for check in row["checks"] if _applies(check, features)]
    assert kept or not declared, (number, row["name"], kind, tool.get("selected_profile"))


def _finish(tmp_path, number, kind, metrics):
    row = TABLE["steps"][number - 1]
    features = _features(KINDS[kind])
    tool = engine.choose_tool(row["tool"], features)
    native = engine.ToolResult(ran=True, exit_code=0, metrics=dict(metrics), reports=[], detail="",
                               native_steps=[{"name": "native", "ran": True, "exit_code": 0, "status": "PASS"}])
    (tmp_path / "steps" / row["name"]).mkdir(parents=True)
    result = engine.finish_step(tmp_path, row, tool, native, {}, features, elapsed=0.0)
    return tool, result


@pytest.mark.parametrize("kind", ["analog-only chip", "analog hard macro"])
def test_analog_route_check_violation_fails_and_missing_metric_is_not_measured(tmp_path, kind):
    tool, result = _finish(tmp_path / "bad", 64, kind,
                           {"route__drc_errors": 4, "design__critical_disconnected_pin__count": 0})
    assert tool["selected_profile"] == "analog_physical and not digital_physical"
    assert result["status"] == "FAIL"
    assert {item["metric"]: item["status"] for item in result["metrics"]} == {
        "route__drc_errors": "FAIL", "design__critical_disconnected_pin__count": "PASS"}
    _, result = _finish(tmp_path / "missing", 64, kind, {"klayout__drc_error__count": 0})
    assert result["status"] == "NOT_MEASURED"
    _, result = _finish(tmp_path / "clean", 64, kind,
                        {"route__drc_errors": 0, "design__critical_disconnected_pin__count": 0})
    assert result["status"] == "PASS"


def test_analog_hard_macro_stream_out_keeps_its_xor_check(tmp_path):
    _, result = _finish(tmp_path / "bad", 84, "analog hard macro", {"design__xor_difference__count": 9})
    assert result["status"] == "FAIL"
    _, result = _finish(tmp_path / "missing", 84, "analog hard macro", {})
    assert result["status"] == "NOT_MEASURED"


def test_digital_profiles_keep_mains_checks():
    for number in (56, 64, 84, 94):
        row = TABLE["steps"][number - 1]
        for kind in ("digital chip", "digital hard IP", "mixed chip"):
            features = _features(KINDS[kind])
            tool = engine.choose_tool(row["tool"], features)
            main = [check for check in row["checks"] if check.get("when") != "otherwise"
                    or tool.get("selected_profile", "otherwise") == "otherwise"]
            assert engine.profile_checks(row, tool, features) == main
