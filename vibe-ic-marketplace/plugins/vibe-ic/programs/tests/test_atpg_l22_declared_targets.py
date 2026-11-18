"""Normal document coverage goals reach the ATPG row that measures their fault model."""

import json

import pytest

import flow_engine as engine
import l22_coverage_goal_emit as emitter
from _atpg_declared_fixture import atpg_features, stated_stuck_at, unsettled_stuck_at


MODELS = [
    ("Stuck-at", "final_test_pattern_replay", "production_test_coverage_lower", "requires_dft"),
    ("Transition", "early_transition_atpg", "early_fault_coverage", "early_atpg"),
    ("Path-delay", "path_delay_atpg", "path_fault_coverage", "requires_path_atpg"),
    ("Small-delay", "small_delay_defect_atpg", "sdd_graded_fault_coverage", "requires_sdd"),
]

def _metrics(metric, value):
    """The production test-set row publishes both coverage bounds and its replay check."""
    metrics = {metric: value, "test_protocol_errors": 0}
    if metric.startswith("production_test_coverage"):
        metrics.update(production_test_coverage_upper=value, final_pattern_good_machine_errors=0)
    return metrics


def _names(metric):
    return {metric, "production_test_coverage_upper"} if metric.startswith("production_test_coverage") else {metric}


def _check(result, metric):
    return next(item for item in result["metrics"] if item["metric"] in _names(metric))


def _observed(result, metric):
    return next(item["values"][metric] for item in result["observations"] if metric in item.get("values", {}))


def _emit(project, text):
    inputs = project / "input/docs"
    inputs.mkdir(parents=True)
    (inputs / "production_test.md").write_text(text)
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L22_VERIFICATION_PLAN.json").write_text(json.dumps({
        "doc_id": "L22", "fields": {"coverage_goals": []}}))
    reconstructed = emitter.reconstruct_canonical_goals(project)
    assert reconstructed["status"] == "OK"
    emitted = emitter.run(project)
    assert emitted["status"] == "OK"
    assert emitted["emitted_count"] <= len(reconstructed["goals"])
    return json.loads((docs / "L22_VERIFICATION_PLAN.json").read_text())["fields"]["coverage_goals"]


def _result(project, row_name, metric, feature, coverage=80, *, stuck_at=None):
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table["steps"] if row["name"] == row_name)
    metrics = _metrics(metric, coverage) if coverage is not None else {"test_protocol_errors": 0}
    native = engine.ToolResult(True, 0, metrics, native_steps=[{
        "name": "ATPG", "ran": True, "exit_code": 0, "status": "PASS"}])
    features = atpg_features(project, table, feature, stuck_at)
    return engine.finish_step(project, row, row["tool"], native, {}, features, elapsed=0)


def _production_floor(project, target):
    path = "input/docs/production_test.md"
    return stated_stuck_at(target, citation={
        "document": path, "line": 1, "text": (project / path).read_text().splitlines()[0]})


@pytest.mark.parametrize("model,row,metric,feature", MODELS)
@pytest.mark.parametrize("target,expected", [(99, "FAIL"), (70, "PASS")])
def test_input_target_reaches_its_native_fault_model(tmp_path, model, row, metric, feature, target, expected):
    goals = _emit(tmp_path, f"{model} fault coverage shall be at least {target}%.\n")
    assert goals[0]["name"] == "fault coverage"
    assert goals[0]["target_pct"] == target
    assert goals[0]["signoff_gate"] is True
    replay = row == "final_test_pattern_replay"
    result = _result(tmp_path, row, metric, feature,
                     stuck_at=_production_floor(tmp_path, target) if replay else None)
    assert result["status"] == expected
    check = _check(result, metric)
    assert check["limit"] == {"min": target}
    source = check["source"]["citations"][0]["document"] if replay else check["source"]["file"]
    assert source == "input/docs/production_test.md"


@pytest.mark.parametrize("model,row,metric,feature", MODELS[1:])
def test_stuck_at_target_does_not_grade_another_fault_model(tmp_path, model, row, metric, feature):
    _emit(tmp_path, "Stuck-at fault coverage shall be at least 99%.\n")
    result = _result(tmp_path, row, metric, feature)
    assert result["status"] == "PASS"
    assert not result["metrics"]


@pytest.mark.parametrize("model,row,metric,feature", MODELS)
def test_no_document_target_keeps_the_native_coverage_observation(tmp_path, model, row, metric, feature):
    assert _emit(tmp_path, "Production testing shall generate and replay fault patterns.\n") == []
    result = _result(tmp_path, row, metric, feature)
    assert result["status"] == "PASS"
    assert _observed(result, metric) == 80


@pytest.mark.parametrize("model,row,metric,feature", MODELS)
def test_a_generic_fault_target_keeps_its_model_unresolved(tmp_path, model, row, metric, feature):
    goals = _emit(tmp_path, "Fault coverage shall be at least 99%.\n")
    assert goals[0]["target_pct"] == 99
    question = unsettled_stuck_at("Declared fault-coverage target has an unresolved fault model.")
    result = _result(tmp_path, row, metric, feature, stuck_at=question)
    assert result["status"] == "NOT_MEASURED"
    assert any("unresolved fault model" in item.get("missing", "") for item in result["metrics"])


@pytest.mark.parametrize("qualifier", ["informational only", "advisory only; this is not a sign-off gate"])
def test_advisory_target_does_not_become_an_acceptance_limit(tmp_path, qualifier):
    goals = _emit(tmp_path, f"Stuck-at fault coverage shall be at least 99% ({qualifier}).\n")
    assert goals[0]["signoff_gate"] is False
    result = _result(tmp_path, *MODELS[0][1:])
    assert result["status"] == "PASS"
    assert all(item["metric"] in ("test_protocol_errors", "final_pattern_good_machine_errors") for item in result["metrics"])


def test_unsettled_signoff_role_is_not_downgraded_to_an_observation(tmp_path):
    goals = _emit(tmp_path, "| Metric | Acceptance criterion | Signoff gate |\n"
        "| --- | --- | --- |\n| Stuck-at fault coverage | 99% PASS | TBD |\n")
    assert any(goal["signoff_gate"] is None for goal in goals)
    question = unsettled_stuck_at("Declared fault-coverage target has an unsettled signoff role.")
    result = _result(tmp_path, *MODELS[0][1:], stuck_at=question)
    assert result["status"] == "NOT_MEASURED"
    assert any("unsettled signoff role" in item.get("missing", "") for item in result["metrics"])


def test_an_explicit_target_without_native_coverage_stays_unmeasured(tmp_path):
    _emit(tmp_path, "Stuck-at fault coverage shall be at least 99%.\n")
    result = _result(tmp_path, *MODELS[0][1:], coverage=None, stuck_at=_production_floor(tmp_path, 99))
    assert result["status"] == "NOT_MEASURED"


def test_a_functional_coverage_goal_is_not_a_fault_target(tmp_path):
    _emit(tmp_path, "Branch coverage shall be at least 99%.\n")
    result = _result(tmp_path, *MODELS[0][1:])
    assert result["status"] == "PASS"


@pytest.mark.parametrize("scope,expected", [
    ("Transition", "NOT_MEASURED"),
    ("State-transition", "PASS"),
    ("FSM transition", "PASS"),
    ("State machine transition", "PASS"),
])
def test_transition_coverage_keeps_an_unknown_scope_unresolved(tmp_path, scope, expected):
    goals = _emit(tmp_path, f"{scope} coverage shall be at least 99%.\n")
    assert goals[0]["target_pct"] == 99
    result = _result(tmp_path, *MODELS[1][1:])
    assert result["status"] == expected
    if expected == "NOT_MEASURED":
        assert any("unresolved fault model" in item.get("missing", "") for item in result["metrics"])


@pytest.mark.parametrize("text", [
    "Stuck-at fault coverage shall be at least 99%.\nTransition fault coverage shall be at least 99%.\n",
    "Stuck-at fault coverage shall be at least 99%; transition fault coverage shall be at least 99%.\n",
])
def test_equal_percentage_targets_keep_both_model_scopes_after_emission(tmp_path, text):
    stored = _emit(tmp_path, text)
    assert len(stored) == 1
    reconstructed = emitter.reconstruct_canonical_goals(tmp_path)["goals"]
    assert len(reconstructed) == 2
    assert all(goal["name"] == "fault coverage" and goal["target_pct"] == 99 for goal in reconstructed)
    for model, row, metric, feature in MODELS[:2]:
        floor = _production_floor(tmp_path, 99) if row == "final_test_pattern_replay" else None
        result = _result(tmp_path, row, metric, feature, stuck_at=floor)
        assert result["status"] == "FAIL"
        assert any(item["metric"] in _names(metric) and item["limit"] == {"min": 99} for item in result["metrics"])


@pytest.mark.parametrize("advisory_first", [False, True])
def test_equal_percentage_targets_preserve_each_models_signoff_role(tmp_path, advisory_first):
    first = "Stuck-at fault coverage shall be at least 99%"
    second = "Transition fault coverage shall be at least 99%"
    if advisory_first:
        first += " (advisory only)"
    else:
        second += " (advisory only)"
    assert len(_emit(tmp_path, first + ".\n" + second + ".\n")) == 1
    floor = None if advisory_first else _production_floor(tmp_path, 99)
    stuck = _result(tmp_path, *MODELS[0][1:], stuck_at=floor)
    transition = _result(tmp_path, *MODELS[1][1:])
    assert stuck["status"] == ("PASS" if advisory_first else "FAIL")
    assert transition["status"] == ("FAIL" if advisory_first else "PASS")


def test_manual_l22_goals_remain_available_with_reconstructed_source_goals(tmp_path):
    _emit(tmp_path, "Stuck-at fault coverage shall be at least 99%.\n")
    path = tmp_path / "phase1/generated_docs/L22_VERIFICATION_PLAN.json"
    doc = json.loads(path.read_text())
    doc["fields"]["coverage_goals"].append({"name": "Transition fault coverage", "target_pct": 99,
        "signoff_gate": True, "source": "owner declaration", "evidence": "Transition fault coverage target is 99%."})
    path.write_text(json.dumps(doc))
    for model, row, metric, feature in MODELS[:2]:
        floor = _production_floor(tmp_path, 99) if row == "final_test_pattern_replay" else None
        assert _result(tmp_path, row, metric, feature, stuck_at=floor)["status"] == "FAIL"


def test_explicit_advisory_table_role_is_not_overridden_by_its_prose_clone(tmp_path):
    goals = _emit(tmp_path, "| Metric | Acceptance criterion | Signoff gate |\n"
        "| --- | --- | --- |\n| Stuck-at fault coverage | 99% PASS | no |\n")
    assert any(goal["signoff_gate"] is False for goal in goals)
    assert _result(tmp_path, *MODELS[0][1:])["status"] == "PASS"


@pytest.mark.parametrize("text,expected", [
    ("Stuck-at fault coverage shall be at least 99% and transition fault coverage shall be at least 95%.\n",
     "NOT_MEASURED"),
    ("Line coverage shall be at least 99% and branch coverage shall be at least 95%.\n", "PASS"),
])
def test_unbound_document_targets_are_not_confused_with_absent_targets(tmp_path, text, expected):
    assert _emit(tmp_path, text) == []
    reconstructed = emitter.reconstruct_canonical_goals(tmp_path)
    assert not reconstructed["goals"]
    assert reconstructed["skipped"]
    assert "multiple percentages" in reconstructed["skipped"][0]["reason"]
    for model, row, metric, feature in MODELS[:2]:
        question = (unsettled_stuck_at("Declared fault-coverage target could not be bound.")
                    if expected == "NOT_MEASURED" else None)
        result = _result(tmp_path, row, metric, feature, stuck_at=question)
        assert result["status"] == expected
        if expected == "NOT_MEASURED":
            assert any("could not be bound" in item.get("missing", "") for item in result["metrics"])
            assert all(item["limit"] is None for item in result["metrics"] if item["metric"] == metric)
    for model, row, metric, feature in MODELS[2:]:
        assert _result(tmp_path, row, metric, feature)["status"] == "PASS"


@pytest.mark.parametrize("text", [
    "Advisory only: Stuck-at fault coverage shall be at least 99% and transition fault coverage shall be at least 95%.\n",
    "Stuck-at fault coverage shall be at least 99% and transition fault coverage shall be at least 95% (informational only).\n",
])
def test_unbound_advisory_targets_do_not_become_mandatory(tmp_path, text):
    assert _emit(tmp_path, text) == []
    assert emitter.reconstruct_canonical_goals(tmp_path)["skipped"]
    for model, row, metric, feature in MODELS:
        result = _result(tmp_path, row, metric, feature)
        assert result["status"] == "PASS"
        assert not any(item["metric"] in _names(metric) for item in result["metrics"])
        assert _observed(result, metric) == 80


def test_unbound_prose_clone_preserves_the_explicit_advisory_table_role(tmp_path):
    goals = _emit(tmp_path, "| Metric | Acceptance criterion | Signoff gate | Notes |\n"
        "| --- | --- | --- | --- |\n| Stuck-at fault coverage | 99% PASS | no | Diagnostic 95% |\n")
    assert any(goal["signoff_gate"] is False for goal in goals)
    assert emitter.reconstruct_canonical_goals(tmp_path)["skipped"]
    result = _result(tmp_path, *MODELS[0][1:])
    assert result["status"] == "PASS"
    assert not any(item["metric"] in _names(MODELS[0][2]) for item in result["metrics"])
