"""Signoff inputs: stated, convention, answered or asked; absent ones are NOT_MEASURED."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import signoff_inputs  # noqa: E402


def _project(tmp_path, text, answers=None):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(text)
    if answers is not None:
        (tmp_path / "input/step_0_5ic_answers.json").write_text(json.dumps(answers))
    return tmp_path


def test_silent_documents_ask_or_apply_listed_conventions(tmp_path):
    project = _project(tmp_path, "# Adder\n\nA two-input adder.\n")
    record = signoff_inputs.resolve(project, "ic")
    inputs = record["inputs"]
    assert inputs["esd_targets"]["status"] == "CONVENTION"
    assert inputs["esd_targets"]["source"]
    assert inputs["latch_up_target"]["status"] == "CONVENTION"
    for name in ("operating_supply_voltage_range", "operating_temperature_range", "package_type",
                 "fault_coverage_targets", "iddq_requirement", "test_time_budget",
                 "lifetime_target", "power_budget"):
        assert inputs[name]["status"] == "QUESTION", name
        assert inputs[name]["question"]
    assert {item["input"] for item in record["questions"]} >= {"package_type", "power_budget"}


def test_stated_values_are_cited_and_win_over_conventions(tmp_path):
    project = _project(tmp_path, (
        "# Chip\n\n"
        "The core operates from a 1.8 V supply.\n"
        "Operating temperature range -40 to 85 °C.\n"
        "Every pin withstands HBM 2 kV and CDM 500 V.\n"
        "Latch-up per JESD78 at 100 mA.\n"
        "Stuck-at fault coverage must be at least 98 %.\n"
        "IDDQ testing is not required.\n"
        "Tester time per die is at most 200 ms.\n"
        "The product lifetime is 10 years.\n"
        "The chip is delivered in a QFN-32 package.\n"))
    inputs = signoff_inputs.resolve(project, "ic")["inputs"]
    for name in ("operating_supply_voltage_range", "operating_temperature_range", "esd_targets",
                 "latch_up_target", "fault_coverage_targets", "iddq_requirement",
                 "test_time_budget", "lifetime_target", "package_type"):
        assert inputs[name]["status"] == "STATED", name
        assert inputs[name]["citations"][0]["document"] == "input/docs/spec.md"
    assert inputs["esd_targets"]["value"] == {"hbm_v": 2000.0, "cdm_v": 500.0}
    assert inputs["fault_coverage_targets"]["value"] == {"stuck_at": 98.0}
    assert inputs["operating_temperature_range"]["citations"][0]["line"] == 4


def test_explicit_no_numeric_coverage_is_used_as_stated(tmp_path):
    project = _project(tmp_path, (
        "# Test\n\nProduction test must generate patterns for stuck-at faults.\n"
        "Report the achieved fault coverage. No numeric coverage requirement\nis specified.\n"))
    item = signoff_inputs.resolve(project, "ic")["inputs"]["fault_coverage_targets"]
    assert item["status"] == "STATED"
    assert item["value"]["stuck_at"] == "none_stated"


def test_owner_answer_wins_and_needs_a_quoted_reply(tmp_path):
    answers = {"answers": {"signoff_inputs": {"package_type": "QFN-48", "power_budget": "5 mW"}},
               "answer_provenance": {"signoff_inputs.package_type": {"answered_by": "owner",
                                                                     "citation": "QFN-48, please"}}}
    project = _project(tmp_path, "# Chip\n", answers)
    inputs = signoff_inputs.resolve(project, "ic")["inputs"]
    assert inputs["package_type"]["status"] == "ANSWERED"
    assert inputs["power_budget"]["status"] == "QUESTION"  # no recorded reply, not an answer


def test_ip_route_skips_chip_level_inputs(tmp_path):
    inputs = signoff_inputs.resolve(_project(tmp_path, "# Block\n"), "ip")["inputs"]
    for name in ("package_type", "esd_targets", "latch_up_target", "test_time_budget"):
        assert inputs[name]["status"] == "NOT_APPLICABLE"
    assert inputs["operating_temperature_range"]["status"] == "QUESTION"


def test_consumer_row_reports_not_measured_naming_the_declaration(tmp_path):
    from flow_engine import measure

    project = _project(tmp_path, "# Adder\n")
    checks, observations = signoff_inputs.missing_declaration_checks(
        project, "final_perc_esd_and_latch_up", "ic")
    assert checks == [] and {item["declaration_status"] for item in observations} == {"CONVENTION"}
    checks, _ = signoff_inputs.missing_declaration_checks(project, "candidate_power_analysis", "ic")
    assert [check["metric"] for check in checks] == ["signoff_input:power_budget"]
    measured = measure(checks, {}, {}, {"always": True}, project)
    assert measured[0]["status"] == "NOT_MEASURED"
    assert "power_budget" in measured[0]["missing"]
    assert signoff_inputs.missing_declaration_checks(project, "candidate_power_analysis", None) == ([], [])
    assert signoff_inputs.missing_declaration_checks(project, "synthesis", "ic") == ([], [])


def test_coverage_row_needs_its_own_fault_model(tmp_path):
    project = _project(tmp_path, "# Chip\n\nStuck-at fault coverage must be at least 98 %.\n")
    stuck, _ = signoff_inputs.missing_declaration_checks(
        project, "final_test_patterns_and_test_activity", "ic")
    transition, _ = signoff_inputs.missing_declaration_checks(project, "early_transition_atpg", "ic")
    assert [check["metric"] for check in stuck] == ["signoff_input:iddq_requirement"]
    assert [check["metric"] for check in transition] == ["signoff_input:fault_coverage_targets"]


def test_provider_packaging_declaration_states_the_package(tmp_path):
    project = _project(tmp_path, "# Chip\n")
    target = project / "input/submission_template/provider_target.json"
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps({"provider": "any", "technical_target": {"packaging": "bare_die"}}))
    item = signoff_inputs.resolve(project, "ic")["inputs"]["package_type"]
    assert item["status"] == "STATED" and item["value"] == "bare_die"


def test_explicit_no_budget_is_a_declaration(tmp_path):
    project = _project(tmp_path, (
        "# Chip\n\nTest-time budget: no budget; the test time is reported.\n"
        "Power budget: no power budget; total power is reported.\n"))
    inputs = signoff_inputs.resolve(project, "ic")["inputs"]
    assert inputs["test_time_budget"]["status"] == "STATED"
    assert inputs["power_budget"]["status"] == "STATED"
    assert inputs["power_budget"]["value"] == "no_budget_stated"


def test_a_decimal_point_does_not_end_a_sentence(tmp_path):
    project = _project(tmp_path, "# Chip\n\n- Lifetime: electromigration lifetime T0.1 of at least 100,000 hours at 85 °C.\n")
    item = signoff_inputs.resolve(project, "ic")["inputs"]["lifetime_target"]
    assert item["status"] == "STATED" and "T0.1" in item["citations"][0]["text"]


def test_reused_producer_failure_is_not_masked_by_a_missing_declaration(tmp_path):
    import flow_engine as engine

    _project(tmp_path, "# Chip\n")
    row = next(r for r in engine.read_json(engine.TABLE)["steps"]
               if r["name"] == "package_load_and_test_interface_feasibility")
    (tmp_path / "steps" / row["name"]).mkdir(parents=True)
    for previous, expected in (("FAIL", "FAIL"), ("PASS", "NOT_MEASURED")):
        result = engine.finish_step(tmp_path, row, {"kind": "native_report", "from": "x"},
                                    engine.ToolResult(True, 0), {},
                                    engine.design_features(tmp_path, {"delivery_target": "shippable_gds"},
                                                           engine.read_json(engine.TABLE)),
                                    elapsed=0, previous={"status": previous})
        assert result["status"] == expected
