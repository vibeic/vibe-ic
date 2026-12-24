"""AI repair of a task whose input holds no RTL, on every route."""
import sys
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)]
import benchmark_dispatch as bd  # noqa: E402
import benchmark_io_adapter as bio  # noqa: E402
import test_benchmark_program_first_ai_review as fx  # noqa: E402
from rtl_repair_contract import SCHEMA_HEADER_COMPLETION  # noqa: E402

PROSE = ("Design a module named dut with input a and output y. "
         "Output y must always equal input a.\n")
HEADER = PROSE + "```verilog\nmodule dut(input wire a, output wire y);\n```\n"
BODY = PROSE + ("```verilog\nmodule dut(input wire a, output wire y);\n"
                "assign y = ~a;\nendmodule\n```\n")
GOOD = "module dut(input wire a, output wire y); assign y = a; endmodule\n"
BAD = GOOD.replace("= a", "= ~a")


WORKING_ON_RTL = ["debug", "functional_modification", "optimization"]


def _task(tmp_path, route, prompt=PROSE, supplied=None, nature="spec_generation"):
    run = tmp_path / "run"
    (run / "responses").mkdir(parents=True)
    project = fx._project(tmp_path)
    (project / "input/phase1_prompt.md").write_text(prompt)
    (project / "phase2/stage1/rtl/dut.v").write_text(BAD)
    bio._stage_public_original("p1", prompt, supplied or {}, project)
    task = bd._make_ai_review_task(
        "p1", project, bio.collect("rtllm", "p1", project), {**fx.ROUTING, "nature": nature}, 0, run, "PROGRAM")
    task["program_verification"]["runner_invocation"] = {
        "argv": ["python", "runner", str(project), "--rtl-input", route]}
    return run, task


def _repair(run, task, contract=False):
    (Path(task["project"]) / "phase2/stage1/rtl/dut.v").write_text(GOOD)
    challenge = {"sha256": "c" * 64}
    record = fx._write_ai_repair_record(run, task, challenge)
    if not contract:
        record.pop("repair_contract", None)
        bd._atomic_write_json(bd._repair_record_path(run, task), record)
    return bd._validate_repair_record(
        bd._repair_record_path(run, task), task, record["repaired_rtl_sha256"], challenge)


@pytest.mark.parametrize("route", ["original", "structured"])
def test_prompt_only_task_accepts_a_repair_without_a_source_contract(tmp_path, route):
    run, task = _task(tmp_path, route)
    assert bd._repair_contract_requirements(task, {}) == {}
    accepted, reasons = _repair(run, task)
    assert reasons == [] and accepted


@pytest.mark.parametrize("route", ["original", "structured"])
@pytest.mark.parametrize("prompt,supplied", [
    (PROSE, {"dut.v": BAD}), (BODY, {"dut.v": BAD}), (HEADER, None)],
    ids=["file", "file-and-prompt-body", "prompt-header"])
def test_supplied_rtl_still_needs_its_contract(tmp_path, route, prompt, supplied):
    run, task = _task(tmp_path, route, prompt, supplied)
    assert "repair_contract" in bd._repair_contract_requirements(task, {})
    accepted, reasons = _repair(run, task)
    assert accepted is None
    assert any("lacks repair_contract" in reason for reason in reasons), reasons


@pytest.mark.parametrize("route", ["original", "structured"])
@pytest.mark.parametrize("nature", ["spec_generation", "completion", *WORKING_ON_RTL])
@pytest.mark.parametrize("prompt", [BODY, BODY.replace("endmodule\n", "")], ids=["module", "unfinished-module"])
def test_rtl_quoted_in_the_prompt_needs_a_rationale_and_no_contract(tmp_path, route, nature, prompt):
    run, task = _task(tmp_path, route, prompt, nature=nature)
    requirements = bd._repair_contract_requirements(task, {})
    assert set(requirements) == {"rationale"}
    assert "RTL that the prompt quotes" in requirements["rationale"]
    accepted, reasons = _repair(run, task)
    assert reasons == [] and accepted
    path = bd._repair_record_path(run, task)
    record = bd._strict_json_loads(path.read_text())
    record["rationale"] = "Fixed."
    bd._atomic_write_json(path, record)
    accepted, reasons = bd._validate_repair_record(
        path, task, record["repaired_rtl_sha256"], {"sha256": "c" * 64})
    assert accepted is None
    assert reasons == ["AI repair record rationale must explain the repair"]


@pytest.mark.parametrize("route", ["original", "structured"])
@pytest.mark.parametrize("nature", WORKING_ON_RTL)
@pytest.mark.parametrize("prompt,supplied", [(PROSE, None), (HEADER, None), (BODY, {"dut.v": BAD})],
                         ids=["no-module", "header-only", "file"])
def test_work_on_rtl_that_the_prompt_does_not_quote_keeps_its_contract(
        tmp_path, route, nature, prompt, supplied):
    run, task = _task(tmp_path, route, prompt, supplied, nature)
    assert "repair_contract" in bd._repair_contract_requirements(task, {})
    accepted, reasons = _repair(run, task)
    assert accepted is None
    assert any("lacks repair_contract" in reason for reason in reasons), reasons


@pytest.mark.parametrize("route", ["original", "structured"])
def test_prompt_header_is_offered_its_own_contract(tmp_path, route):
    _, task = _task(tmp_path, route, HEADER)
    contract = bd._repair_contract_requirements(task, {})["repair_contract"]
    assert contract["schema"] == SCHEMA_HEADER_COMPLETION


@pytest.mark.parametrize("damage", ["manifest", "prompt", "invocation"])
def test_unproven_source_absence_keeps_the_contract(tmp_path, damage):
    _, task = _task(tmp_path, "structured")
    project = Path(task["project"])
    if damage == "manifest":
        (project / "input/public_original/manifest.json").write_text("{invalid")
    elif damage == "prompt":
        (project / "input/phase1_prompt.md").write_text("Another request.\n")
    else:
        task["program_verification"]["runner_invocation"]["argv"][-1] = "unknown"
    assert bd._requires_source_repair_contract(task) is True


def test_structural_proof_does_not_replace_a_failing_test_on_a_structured_route(tmp_path):
    _, task = _task(tmp_path, "structured")
    assert bd._allows_prompt_structural_binding(task) is False
    proof = bd._run_review_structural_proof(
        task, task["candidate_snapshot"], {"schema": bd.SCHEMA_PROMPT_STRUCTURAL}, PROSE)
    assert proof["findings"][0]["code"] == "STRUCTURAL_BINDING_CONFLICT"


@pytest.mark.parametrize("proof", ["absent", "passes-on-old-rtl"])
def test_repair_without_a_failing_test_is_refused(tmp_path, monkeypatch, proof):
    run, task = _task(tmp_path, "structured")
    task["program_verification"].pop("runner_invocation")
    fx._solve_report(run, task)
    review = fx._proven_fail_review(task)
    fx._cite_whole_prompt(task, review)
    if proof == "absent":
        review.pop("verification_test")
    fx._write_review(task, review)
    monkeypatch.setattr(bd, "_run_verification_challenge", lambda candidate, challenge: {
        "status": "PASS", "candidate_rtl_sha256": candidate["rtl_sha256"],
        "challenge_sha256": challenge["sha256"]})
    monkeypatch.setattr(bd._RunnerBudget, "run",
                        lambda *a, **k: pytest.fail("an unproven repair entered the runner"))
    _repair(run, task)
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    repair, = bd._read_jsonl(run / bd._REPAIR_WORKLIST)
    assert repair["status"] == "UNPROVEN_AI_EDIT_REJECTED"
