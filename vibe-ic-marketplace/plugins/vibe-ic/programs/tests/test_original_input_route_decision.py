"""Finite source-authority controls for the existing typed route receipt."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import route_decision as rd  # noqa: E402
import step_required_inputs_check as sri  # noqa: E402
import task_nature_route as tnr  # noqa: E402


PROMPT = "Implement a combinational module whose output is the XOR of its two inputs.\n"


def _receipt(*, nature="spec_generation", evidence="lint_validated", target="rtl",
             prompt=PROMPT, context=None):
    return tnr.route_decision_receipt(
        prompt, nature=nature, requested_evidence=evidence,
        delivery_target=target, context=context)


def _rehash(receipt):
    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    receipt["receipt_sha256"] = rd.sha256_json(body)
    return receipt


def test_canonical_dag_projects_the_shared_yaml_input_resolver(monkeypatch):
    calls = []
    resolve = sri.input_contract

    def recording_resolver(row, kind="structured"):
        calls.append((str(row["id"]), kind))
        return resolve(row, kind)

    monkeypatch.setattr(sri, "input_contract", recording_resolver)
    structured = rd.canonical_dag()
    original = rd.canonical_dag(input_contract="original")
    assert ("1", "original") in calls and ("2", "original") in calls
    assert structured == rd.canonical_dag(input_contract="structured")
    assert "D1" in structured["blocks_on"]["1"]
    assert "D1" in structured["blocks_on"]["2"]
    assert original["blocks_on"]["1"] == []
    assert original["blocks_on"]["2"] == ["1"]
    assert original["required_inputs_from"]["1"] == []
    assert original["required_inputs_from"]["2"] == ["1"]
    assert original["sha256"] != structured["sha256"]


@pytest.mark.parametrize(("evidence", "terminal", "closed"), [
    ("existence", "1", ["1"]),
    ("lint_validated", "2", ["1", "2"]),
])
def test_original_spec_generation_preserves_semantics_and_exact_input(evidence, terminal, closed):
    receipt = _receipt(evidence=evidence)
    payload = tnr.semantic_routing_payload(
        PROMPT, requested_evidence=evidence, delivery_target="rtl")
    assert payload["prompt"] == PROMPT
    assert receipt["task_nature"] == "spec_generation"
    assert receipt["delivery_target"] == "rtl"
    assert receipt["source_sha256"] == rd.sha256_text(PROMPT)
    assert receipt["semantic_payload_sha256"] == payload["semantic_payload_sha256"]
    assert receipt["input_contract"] == "original"
    assert receipt["entry_step"] == "1"
    assert receipt["answer_step"] == "1"
    assert receipt["verify_through"] == terminal
    assert receipt["verify_closed_steps"] == closed
    assert receipt["minimum_steps"] == ["1", terminal, "1"]
    assert receipt["dag_sha256"] == rd.canonical_dag(input_contract="original")["sha256"]
    assert rd.validate_route_receipt(receipt) == []


@pytest.mark.parametrize("target", ["gds", "shippable_gds", "ip_hardmacro", "foundry_handoff"])
def test_physical_delivery_keeps_structured_d1_and_delivery_family(target):
    receipt = _receipt(target=target)
    assert receipt["input_contract"] == "structured"
    assert receipt["entry_step"] == "D1"
    assert "D1" in receipt["verify_closed_steps"]
    assert receipt["delivery_target"] == target
    assert receipt["answer_step"] == tnr.DELIVERY_TARGETS[target]["answer_step"]
    assert receipt["dag_sha256"] == rd.canonical_dag()["sha256"]
    assert rd.validate_route_receipt(receipt) == []


@pytest.mark.parametrize("evidence", ["proof", "area", "timing", "power"])
def test_deeper_rtl_proof_retains_its_structured_input_requirements(evidence):
    receipt = _receipt(evidence=evidence)
    assert receipt["input_contract"] == "structured"
    assert receipt["entry_step"] == "D1"
    assert "D1" in receipt["verify_closed_steps"]
    assert rd.validate_route_receipt(receipt) == []


@pytest.mark.parametrize(("nature", "entry"), [
    ("completion", "1"), ("functional_modification", "1"), ("optimization", "2"),
])
def test_bounded_original_consumers_preserve_their_task_nature(nature, entry):
    receipt = _receipt(nature=nature)
    assert receipt["task_nature"] == nature
    assert receipt["input_contract"] == "original"
    assert receipt["entry_step"] == entry
    assert receipt["verify_through"] == "2"
    assert receipt["verify_closed_steps"] == ["1", "2"]
    assert rd.validate_route_receipt(receipt) == []


def test_debug_still_owns_its_simulation_entry_and_original_inputs():
    receipt = _receipt(nature="debug")
    assert receipt["task_nature"] == "debug"
    assert receipt["input_contract"] == "original"
    assert receipt["entry_step"] == "4"
    assert "D1" not in receipt["verify_closed_steps"]
    assert rd.validate_route_receipt(receipt) == []


@pytest.mark.parametrize("nature", ["completion", "functional_modification", "optimization", "debug"])
@pytest.mark.parametrize("evidence", ["proof", "area"])
def test_transforms_with_deeper_consumers_retain_structured_authority(nature, evidence):
    receipt = _receipt(nature=nature, evidence=evidence)
    assert receipt["task_nature"] == nature
    assert receipt["input_contract"] == "structured"
    assert receipt["entry_step"] == tnr.NATURE_ENTRY[nature]["entry_step"]
    assert "D1" in receipt["verify_closed_steps"]
    assert rd.validate_route_receipt(receipt) == []


@pytest.mark.parametrize("nature", ["spec_generation", "completion", "functional_modification", "optimization", "debug"])
def test_bounded_behaviour_simulation_keeps_original_source_contract(nature):
    receipt = _receipt(nature=nature, evidence="behaviour")
    assert receipt["task_nature"] == nature
    assert receipt["input_contract"] == "original"
    assert receipt["verify_through"] == "4"
    assert receipt["verify_closed_steps"] == ["1", "2", "4"]
    assert "D1" not in receipt["verify_closed_steps"]
    assert rd.validate_route_receipt(receipt) == []


@pytest.mark.parametrize("field,value", [
    ("input_contract", "structured"), ("entry_step", "D1"),
    ("verify_closed_steps", ["D1", "1", "2"]),
    ("dag_sha256", "0" * 64), ("derivation_rules_version", "1"),
])
def test_rehashed_original_receipt_mutation_cannot_change_trusted_derivation(field, value):
    receipt = _receipt()
    receipt[field] = value
    assert rd.validate_route_receipt(_rehash(receipt))


def test_rehashed_physical_receipt_cannot_claim_original_or_drop_d1():
    receipt = _receipt(target="ip_hardmacro")
    receipt.update(input_contract="original", entry_step="1",
                   dag_sha256=rd.canonical_dag(input_contract="original")["sha256"])
    receipt["verify_closed_steps"].remove("D1")
    errors = rd.validate_route_receipt(_rehash(receipt))
    assert "ROUTE_RECEIPT_INPUT_CONTRACT_NOT_SEMANTIC_BOUND" in errors
    assert "ROUTE_RECEIPT_ENTRY_NOT_TABLE_BOUND" in errors
    assert "ROUTE_RECEIPT_CLOSURE_NOT_DEPENDENCY_CLOSED" in errors
    assert "ROUTE_RECEIPT_DAG_MISMATCH" in errors


def test_semantic_context_cannot_supply_executable_steps_or_source_contract():
    receipt = _receipt(context={"design_context": {
        "entry_step": "D1", "verify_through": "37", "input_contract": "structured"}})
    assert receipt["entry_step"] == "1"
    assert receipt["verify_through"] == "2"
    assert receipt["input_contract"] == "original"
    assert rd.validate_route_receipt(receipt) == []


def test_prompt_byte_change_changes_both_existing_source_bindings():
    original = _receipt()
    changed = _receipt(prompt=PROMPT.replace("XOR", "AND"))
    for field in ("source_sha256", "semantic_payload_sha256", "receipt_sha256"):
        assert changed[field] != original[field]
    assert rd.validate_route_receipt(changed) == []
    assert _receipt() == original


def test_derivation_revision_changes_contract_digest_without_changing_edges(monkeypatch):
    before = rd.canonical_dag()
    monkeypatch.setattr(rd, "ROUTE_DERIVATION_RULES_VERSION", "future-rules")
    after = rd.canonical_dag()
    assert before["blocks_on"] == after["blocks_on"]
    assert before["sha256"] != after["sha256"]


def test_old_receipt_is_not_silently_reinterpreted_after_rules_change():
    receipt = copy.deepcopy(_receipt(target="gds"))
    del receipt["input_contract"]
    del receipt["derivation_rules_version"]
    errors = rd.validate_route_receipt(_rehash(receipt))
    assert "ROUTE_RECEIPT_DERIVATION_RULES_MISMATCH" in errors
    assert "ROUTE_RECEIPT_INPUT_CONTRACT_NOT_SEMANTIC_BOUND" in errors


def test_explicit_structured_dag_argument_is_reprojected_by_semantics():
    receipt = rd.make_route_receipt(
        nature="spec_generation", requested_evidence="lint_validated",
        delivery_target="rtl", semantic_payload_sha256="a" * 64,
        source_sha256="b" * 64, nature_table=tnr.NATURE_ENTRY,
        evidence_table=tnr.EVIDENCE_EXIT, delivery_table=tnr.DELIVERY_TARGETS,
        dag=rd.canonical_dag())
    assert receipt["input_contract"] == "original"
    assert rd.validate_route_receipt(receipt, dag=rd.canonical_dag()) == []


def test_unknown_input_contract_is_rejected():
    with pytest.raises(ValueError, match="unknown route input contract"):
        rd.canonical_dag(input_contract="unverified")


@pytest.mark.parametrize("nature,evidence", [
    (nature, evidence) for nature in tnr.NATURE_ENTRY
    for evidence in ("existence", "lint_validated", "behaviour", "proof")
    if (nature, evidence) != ("debug", "proof")
])
def test_explicit_rtl_delivery_reaches_initial_and_resume_runner(tmp_path, nature, evidence):
    import benchmark_dispatch as dispatch
    receipt = _receipt(nature=nature, evidence=evidence)
    target = dispatch._rtl_delivery_target(receipt)
    assert target == "rtl"
    runner = Path(__file__).resolve().parents[1] / "vibe_ic_one_shot_runner.py"
    for supplied in (False, True):
        argv = dispatch._resume_solver_argv(
            runner, tmp_path, supplied, receipt["entry_step"],
            receipt["verify_through"], input_contract=receipt["input_contract"],
            delivery_target=target)
        assert argv.count("--delivery-target") == 1
        assert argv[argv.index("--delivery-target") + 1] == "rtl"
        assert argv[argv.index("--exit-step") + 1] == receipt["verify_through"]


@pytest.mark.parametrize("target,evidence", [
    ("gds", "lint_validated"), ("ip_hardmacro", "lint_validated"),
    ("shippable_gds", "lint_validated"), ("foundry_handoff", "lint_validated"),
    ("rtl", "area"), ("rtl", "timing"), ("rtl", "power"),
])
def test_physical_evidence_never_acquires_rtl_scope(target, evidence):
    import benchmark_dispatch as dispatch
    assert dispatch._rtl_delivery_target(_receipt(target=target, evidence=evidence)) is None


@pytest.mark.parametrize("field,value", [
    ("verify_through", "2"), ("verify_through", "5"),
    ("verify_through", "9"), ("verify_through", "unrecognised"),
    ("requested_evidence", "area"), ("requested_evidence", "unrecognised"),
    ("entry_step", "1"), ("verify_closed_steps", ["1", "2"]),
])
def test_rehashed_receipt_cannot_invent_an_rtl_proof_window(field, value):
    import benchmark_dispatch as dispatch
    receipt = _receipt(nature="debug")
    assert receipt[field] != value  # a negative control must actually mutate the receipt
    receipt[field] = value
    assert rd.validate_route_receipt(_rehash(receipt))
    assert dispatch._rtl_delivery_target(receipt) is None


def test_unbound_receipt_cannot_forward_rtl_delivery():
    import benchmark_dispatch as dispatch
    receipt = _receipt(nature="debug")
    receipt["source_sha256"] = "changed"
    assert dispatch._rtl_delivery_target(receipt) is None
    assert dispatch._rtl_delivery_target(None) is None


def test_debug_formal_join_outside_rtl_owners_keeps_normal_admission():
    import benchmark_dispatch as dispatch
    receipt = _receipt(nature="debug", evidence="proof")
    assert receipt["verify_through"] == "6"
    assert rd.validate_route_receipt(receipt) == []
    assert dispatch._rtl_delivery_target(receipt) is None


def test_debug_lint_frontdoor_produces_bound_docs_from_unchanged_source(tmp_path):
    import benchmark_dispatch as dispatch
    (tmp_path / "input/rtl").mkdir(parents=True)
    prompt = tmp_path / "input/phase1_prompt.md"
    prompt.write_text(PROMPT)
    rtl = tmp_path / "input/rtl/unit.v"
    rtl.write_text("module Unit(input a, input b, output y); assign y=a^b; endmodule\n")
    before = {path: path.read_bytes() for path in (prompt, rtl)}
    result = dispatch._ensure_phase1_frontdoor(
        Path(dispatch.__file__).with_name("vibe_ic_one_shot_runner.py"), tmp_path,
        dispatch._RunnerBudget(1, 1, 1), route_receipt=_receipt(nature="debug"))
    assert result["status"] == "GENERATED", result
    assert result["provenance"]["ran"] is True
    assert {path: path.read_bytes() for path in before} == before
    assert not (tmp_path / "reports/phase1/submission_template_fetch.json").exists()


def test_unscoped_runner_keeps_existing_delivery_admission(tmp_path):
    import benchmark_dispatch as dispatch
    runner = Path(__file__).resolve().parents[1] / "vibe_ic_one_shot_runner.py"
    assert "--delivery-target" not in dispatch._solver_argv(runner, tmp_path, "D1", "D1")
