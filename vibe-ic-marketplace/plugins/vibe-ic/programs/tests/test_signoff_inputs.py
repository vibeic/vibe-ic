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
        "The core supply is minimum 1.62 V, typical 1.8 V and maximum 1.98 V.\n"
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
                 "latch_up_target", "iddq_requirement",
                 "test_time_budget", "lifetime_target", "package_type"):
        assert inputs[name]["status"] == "STATED", name
        assert inputs[name]["citations"][0]["document"] == "input/docs/spec.md"
    assert inputs["esd_targets"]["value"] == {"hbm_v": 2000.0, "cdm_v": 500.0}
    assert "stuck_at" in inputs["fault_coverage_targets"]["pending_models"]
    assert inputs["operating_temperature_range"]["citations"][0]["line"] == 4


def test_a_bare_dies_bond_map_is_a_stated_bond_declaration(tmp_path):
    def status(name, text):
        return signoff_inputs.resolve(_project(tmp_path / name, "# Chip\n\n" + text), "ic")["inputs"]["package_pin_bond_map"]

    stated = status("bare", "- Package: bare die.\n- Bond map: each listed signal and supply bonds at its own pad on the bare die.\n")
    assert stated["status"] == "STATED" and stated["citations"][0]["line"] == 4
    assert status("pins", "Each signal bonds to its own package pin.\n")["status"] == "STATED"
    # a heading, a mention, a negation, an open item, a question, or a die that is not said to be bare declares nothing
    for number, text in enumerate((
            "## Delivery and bond map\n",
            "The die has 15 bond pads.\n",
            "- Bond map: to be decided.\n",
            "- Bond map: see the assembly house.\n",
            "- Bond map: signals do not bond to pads.\n",
            "- Bond map: no signal bonds to a pad.\n",
            "- Bond map: it is not decided which signal bonds to which pad.\n",
            "- Bond map: TBD; each signal bonds to a pad chosen later.\n",
            "- Bond map: which signal bonds at which pad is to be decided by the assembly house.\n",
            "- Bond map: open question, the assembly house bonds to the pads it prefers.\n",
            "- Bond map: which signal bonds to which pad?\n",
            "- Package: QFN-16.\n- Bond map: each signal bonds at its own pad.\n",
            "- Package: chip-on-board.\n- Bond map: each signal bonds at its own pad; board fingers are to be decided.\n",
            "- Bond map: each signal bonds at its own pad.\n",
            "- Package: bare die.\n- Bond map: each signal bonds at its own pad.\n",
            "- Bond map: TBD; each signal bonds at its own pad on the bare die.\n",
            "- Bond map: each signal bonds at its own pad on the bare die, chosen later.\n",
            "- Bond map: not each signal bonds at its own pad on the bare die.\n",
            "- Bond map: each signal bonds at its own pad on the bare die?\n")):
        assert status(f"open{number}", text)["status"] == "QUESTION", text


def test_explicit_no_numeric_coverage_in_prose_still_asks(tmp_path):
    project = _project(tmp_path, (
        "# Test\n\nProduction test must generate patterns for stuck-at faults.\n"
        "Report the achieved fault coverage. No numeric coverage requirement\nis specified.\n"))
    item = signoff_inputs.resolve(project, "ic")["inputs"]["fault_coverage_targets"]
    assert item["status"] == "QUESTION"
    assert "stuck_at" in item["pending_models"] and not item["value"]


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
    project = _project(tmp_path, ("# Chip\n\nThis revision requires production test by full scan of all "
                                  "functional flip-flops.\n\nStuck-at fault coverage must be at least 98 %.\n"))
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L24_SIGNOFF.json").write_text(json.dumps({"fields": {"fault_coverage_targets": {"stuck_at": {"declaration": "STATED", "value": 98}}}}))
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
        if expected == "NOT_MEASURED":
            # The row says why it is not measured: the missing declaration and its question.
            assert "Missing declaration package_type" in result["detail"]


def test_a_lone_nominal_supply_is_a_question_with_the_nominal_offered(tmp_path):
    project = _project(tmp_path, "# Chip\n\nPower domains: vccd1 (user area, 1.8 V digital supply).\n")
    item = signoff_inputs.resolve(project, "ic")["inputs"]["operating_supply_voltage_range"]
    assert item["status"] == "QUESTION"
    assert "1.8 V" in item["offered"][0]["text"]


def test_two_rails_with_nominal_values_are_not_a_range(tmp_path):
    project = _project(tmp_path, "# ADC\n\n| Supplies | IO 1.8 V supply · core 1.2 V supply |\n")
    assert signoff_inputs.resolve(project, "ic")["inputs"]["operating_supply_voltage_range"]["status"] == "QUESTION"


def test_an_io_rail_sentence_keeps_its_own_range_and_does_not_widen_the_core_range(tmp_path):
    from timing_corner_coverage import declared_range
    project = _project(tmp_path, (
        "# Chip\n\n"
        "- Operating supply voltage range: the standard-cell core supply runs at minimum 1.60 V, "
        "typical 1.80 V and maximum 1.95 V.\n"
        "- Core supply pins by name: the core supply pad net VCCD_PAD and the standard-cell supply rail "
        "VPWR it feeds run at minimum 1.60 V, typical 1.80 V and maximum 1.95 V.\n"
        "- IO supply pins by name: the chip's chosen IO supply, the pad-ring IO supply net VDDIO_PAD, "
        "runs at minimum 3.00 V, typical 3.30 V and maximum 3.60 V.\n"
        "  Basis: it lies inside the 1.71 V to 5.5 V supply range of the IO cells.\n"
        "- Operating junction temperature range: -40 °C to 100 °C.\n"))
    record = signoff_inputs.resolve(project, "ic")["inputs"]["operating_supply_voltage_range"]
    assert {item["value"] for item in record["value"]} == {1.6, 1.8, 1.95}
    assert declared_range(project)["voltage"] == (1.6, 1.95)
    maxima, _ = signoff_inputs.declared_supply_maxima(
        project, {"VDDIO_PAD": 3.3, "VCCD_PAD": 1.8, "/VPWR": 1.8})
    assert maxima == {"VDDIO_PAD": 3.6, "VCCD_PAD": 1.95, "/VPWR": 1.95}


def test_one_supply_for_core_and_io_stays_the_operating_range(tmp_path):
    project = _project(tmp_path, (
        "# Chip\n\n- Operating supply voltage range: the chip runs from one supply, VDD, for core and IO, "
        "at minimum 4.50 V, typical 5.00 V and maximum 5.50 V.\n"))
    record = signoff_inputs.resolve(project, "ic")["inputs"]["operating_supply_voltage_range"]
    assert {item["value"] for item in record["value"]} == {4.5, 5.0, 5.5}
    assert signoff_inputs.declared_supply_maxima(project, {"VDD": 5.0})[0] == {"VDD": 5.5}


def test_a_range_sentence_that_mentions_io_in_passing_stays_the_operating_range(tmp_path):
    from timing_corner_coverage import declared_range
    project = _project(tmp_path, (
        "# Chip\n\n"
        "Operating supply voltage range: VDD runs at minimum 1.50 V and maximum 2.00 V; the I/O pads share VDD.\n\n"
        "Typical supply voltage: VDD minimum 1.60 V, maximum 1.95 V for the logic.\n\n"
        "Operating junction temperature range: -40 °C to 100 °C.\n"))
    assert declared_range(project)["voltage"] == (1.5, 2.0)


def test_a_shared_supply_with_the_io_pads_is_still_stated(tmp_path):
    project = _project(tmp_path, (
        "# Chip\n\nVDD minimum 1.62 V, maximum 1.98 V, shared by the logic and the I/O pads.\n"))
    record = signoff_inputs.resolve(project, "ic")["inputs"]["operating_supply_voltage_range"]
    assert record["status"] == "STATED"
    assert {item["value"] for item in record["value"]} == {1.62, 1.98}


def test_the_designs_own_signoff_corner_list_is_its_temperature_range(tmp_path):
    project = _project(tmp_path, "# ADC\n\n| Sign-off | multi-corner analog coverage (TT/SS/FF × −40/27/125 °C) |\n")
    item = signoff_inputs.resolve(project, "ic")["inputs"]["operating_temperature_range"]
    assert item["status"] == "STATED"
    assert {"lo": -40.0, "hi": 125.0}.items() <= item["value"][0].items()


def test_dft_intent_is_stated_from_an_explicit_denial_or_a_scan_requirement(tmp_path):
    denial = _project(tmp_path / "a", "# Chip\n\n- This revision has no scan chain and no DFT insertion is requested.\n")
    scan = _project(tmp_path / "b", "# Chip\n\nThis revision requires production test by full scan of all functional flip-flops.\n")
    silent = _project(tmp_path / "c", "# Chip\n\nA multiplier.\n")
    assert signoff_inputs.resolve(denial, "ic")["inputs"]["dft_intent"]["value"] == "no_dft"
    assert signoff_inputs.resolve(scan, "ic")["inputs"]["dft_intent"]["value"] == "scan_required"
    assert signoff_inputs.resolve(silent, "ic")["inputs"]["dft_intent"]["status"] == "QUESTION"


def test_an_answered_dft_intent_decides_dft_row_selection(tmp_path):
    import flow_engine as engine

    project = _project(tmp_path, "# Chip\n")
    l20 = project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
    l20.parent.mkdir(parents=True)
    l20.write_text(json.dumps({"fields": {"dft_intent_status": "UNDETERMINED"}}))
    table = engine.read_json(engine.TABLE)
    route = {"delivery_target": "shippable_gds"}
    assert engine.design_features(project, route, table)["requires_dft"] is True  # undetermined: forced, NOT_MEASURED
    for value, expected in (("no_dft", False), ("scan_required", True)):
        (project / "input/step_0_5ic_answers.json").write_text(json.dumps({
            "answers": {"signoff_inputs": {"dft_intent": value}},
            "answer_provenance": {"signoff_inputs.dft_intent": {"answered_by": "owner", "citation": value}}}))
        features = engine.design_features(project, route, table)
        assert features["requires_dft"] is expected and features["requires_scan"] is expected


def test_a_typed_l20_scan_declaration_states_dft_intent(tmp_path):
    project = _project(tmp_path, "# Chip\n")
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_TEST.json").write_text(json.dumps({"scan_required": True, "scan_chains": [{"clock": "clk"}]}))
    item = signoff_inputs.resolve(project, "ic")["inputs"]["dft_intent"]
    assert item["status"] == "STATED" and item["value"] == "scan_required"


def test_an_unstated_lifetime_is_reported_not_a_gate_on_the_em_rows(tmp_path):
    from flow_engine import measure

    project = _project(tmp_path, "# Adder\n")
    for row in ("candidate_electromigration", "final_electrical_analysis"):
        checks, observations = signoff_inputs.missing_declaration_checks(project, row, "ic")
        assert "signoff_input:lifetime_target" not in [check["metric"] for check in checks]
        life = next(item for item in observations if item["metric"] == "signoff_input:lifetime_target")
        assert life["declaration_status"] == "NOT_STATED" and "PDK" in life["reason"]
        assert all(item["status"] != "NOT_MEASURED" or "lifetime" not in item.get("missing", "")
                   for item in measure(checks, {}, {}, {"always": True}, project))
    # The resolver itself still records the silence as a question for the IC expert.
    assert signoff_inputs.resolve(project, "ic")["inputs"]["lifetime_target"]["status"] == "QUESTION"
