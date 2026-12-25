"""A re-earned required port omission can authorize repair, never acceptance."""
import copy
import json
from pathlib import Path
import subprocess

import pytest

import benchmark_dispatch as bd
import test_benchmark_program_first_ai_review as fixture
from test_issue2210_required_interface_omission import (
    PROMPT, CANDIDATE_MISSING, CANDIDATE_VALID, _challenge_source, _raw_proof,
)


def review_task(tmp_path, *, public_status="PRESENT", source_digest=None):
    run = tmp_path / "run"
    (run / "responses").mkdir(parents=True)
    project = fixture._project(tmp_path)
    (project / "input/phase1_prompt.md").write_text(PROMPT)
    (project / "phase2/stage1/rtl/dut.v").write_text(CANDIDATE_MISSING)
    if public_status != "NOT_MEASURED":
        context = {"docs/interface.md": PROMPT} if public_status == "PRESENT" else {}
        fixture.bio._stage_public_original("p1", PROMPT, context, project)
    collected = {"ok": True, "id": "p1", "completion": CANDIDATE_MISSING}
    task = bd._make_ai_review_task("p1", project, collected, fixture.ROUTING, 0, run, "PROGRAM")
    assert task["public_original_input"]["status"] == public_status
    review = fixture._valid_review(task)
    evidence = [{"excerpt": "inout wire io_line",
                 "supports": "The public input explicitly requires the named inout port."}]
    review["semantic_review"] = {
        "verdict": "FAIL", "findings": [{"issue": "required named port is omitted"}],
        "prompt_evidence": evidence,
        "rationale": "The public interface explicitly includes the named bidirectional port, "
                     "but this candidate omits the required port and cannot elaborate the test."}
    source = _challenge_source("io_line")
    review["verification_test"] = fixture._write_challenge(
        task, "current.sv", source, evidence,
        "The named public port must elaborate and allow both external logic levels.",
        "The source explicitly requires the bidirectional interface; connect that exact port "
        "and exercise both external drive values as prescribed by the input.")
    review["verification_test"]["interface_proof"] = _raw_proof(
        task, source, public_source_sha256=(source_digest if source_digest is not None else
                                          (task.get("public_original_input") or {}).get("source_sha256")))
    fixture._write_review(task, review)
    challenge, reasons = bd._challenge_from_review(task, review, PROMPT)
    assert reasons == [] and challenge is not None
    inherited = copy.deepcopy(challenge)
    path = Path(challenge["path"]).with_name("inherited.sv")
    path.write_text(source)
    inherited["path"] = str(path)
    task["verification_challenges"] = [inherited]
    task["verification_execution"] = {"backend": "host", "selection": "test fixture"}
    return run, task, review, challenge


def mocked_compiler(monkeypatch, task, *, fresh="omission", inherited="omission"):
    """No native invocation: exercise actual executor/attribution with neutral diagnostics."""
    original = bd.shutil.which
    monkeypatch.setattr(bd.shutil, "which", lambda name, *a, **k:
                        f"/mock/{name}" if name in {"iverilog", "vvp"} else original(name, *a, **k))
    calls = []

    def run(argv, **kwargs):
        if argv[-1] == "-V":
            return subprocess.CompletedProcess(argv, 0, "mock fixture", "")
        assert argv[0] == "/mock/iverilog", argv
        calls.append(argv)
        mode = fresh if len(calls) == 1 else inherited
        path = argv[-1]
        if mode == "timeout":
            raise subprocess.TimeoutExpired(argv, 30)
        if mode == "candidate":
            return subprocess.CompletedProcess(argv, 2, "", f"{argv[-2]}:1: syntax error\n")
        port = "other" if mode == "different_port" else "io_line"
        rc = (-9 if mode == "signal" else
              int(mode[3:]) if mode.startswith("rc_") else 2)
        return subprocess.CompletedProcess(argv, rc, "",
            f"{path}:9: error: port ``{port}'' is not a port of dut.\n1 error(s) during elaboration.\n")

    monkeypatch.setattr(bd._progress_run, "run", run)
    return calls


def test_matching_actual_executor_attribution_authorizes_only_repair(tmp_path, monkeypatch):
    run, task, _, challenge = review_task(tmp_path)
    calls = mocked_compiler(monkeypatch, task)
    verdict = bd._validate_ai_review(task)
    assert verdict["status"] == "REPAIR_REQUIRED", verdict
    assert verdict["reasons"] == []
    assert len(calls) == 2
    assert verdict["challenge_result"]["status"] == "CANDIDATE_BROKEN"
    inherited = verdict["inherited_challenge_results"][0]
    assert inherited["status"] == "CANDIDATE_BROKEN"
    assert inherited["interface_proof"] == challenge["interface_proof"]
    assert task["verification_challenges"][0]["sha256"] == challenge["sha256"]
    assert not Path(task["response_path"]).exists()


@pytest.mark.parametrize("damage", [
    "missing_fresh_proof", "missing_inherited_proof", "stale_candidate",
    "stale_challenge", "wrong_prompt", "wrong_source", "different_challenge",
    "unrelated_omission", "candidate_compile_error", "tool_timeout", "tool_signal",
    "different_proof", "semantic_pass", "reserved_124", "reserved_126", "reserved_127",
])
def test_unearned_or_nonmatching_omission_does_not_release_inherited_test(
        tmp_path, monkeypatch, damage):
    _, task, review, _ = review_task(tmp_path)
    inherited = task["verification_challenges"][0]
    raw = review["verification_test"]
    mode = "omission"
    if damage == "missing_fresh_proof":
        raw.pop("interface_proof")
    elif damage == "missing_inherited_proof":
        inherited.pop("interface_proof")
    elif damage == "stale_candidate":
        inherited["interface_proof"]["candidate_rtl_sha256"] = "0" * 64
    elif damage == "stale_challenge":
        inherited["interface_proof"]["challenge_sha256"] = "0" * 64
    elif damage == "wrong_prompt":
        inherited["interface_proof"]["prompt_sha256"] = "0" * 64
    elif damage == "wrong_source":
        inherited["interface_proof"]["public_source_sha256"] = "0" * 64
    elif damage == "different_challenge":
        path = Path(inherited["path"])
        source = path.read_text() + "\n// distinct immutable test\n"
        path.write_text(source)
        inherited["sha256"] = bd._sha256_text(source)
        inherited["interface_proof"]["challenge_sha256"] = inherited["sha256"]
    elif damage == "unrelated_omission":
        mode = "different_port"
    elif damage == "candidate_compile_error":
        mode = "candidate"
    elif damage == "tool_timeout":
        mode = "timeout"
    elif damage == "tool_signal":
        mode = "signal"
    elif damage.startswith("reserved_"):
        mode = "rc_" + damage.split("_")[1]
    elif damage == "different_proof":
        inherited["interface_proof"]["supports"] = "Different reason for the same named public port."
    elif damage == "semantic_pass":
        review["semantic_review"]["verdict"] = "PASS"
        review["semantic_review"]["findings"] = []
    fixture._write_review(task, review)
    calls = mocked_compiler(monkeypatch, task, inherited=mode)
    verdict = bd._validate_ai_review(task)
    assert verdict["status"] not in {"REPAIR_REQUIRED", "ACCEPTED"}, verdict
    assert not Path(task["response_path"]).exists()
    assert calls  # ordinary review consumed the executable fixture


@fixture._NEEDS_SIMULATOR
def test_native_matching_omission_emits_normal_repair_worklist(tmp_path):
    run, task, _, challenge = review_task(tmp_path)
    fixture._solve_report(run, task)
    verdict = bd._validate_ai_review(task)
    (tmp_path / "actual-review.json").write_text(json.dumps(verdict, indent=2))
    bench = json.loads((run / "solve_report.json").read_text())["bench"]
    rc = bd.cmd_resume(bench, "/unused", str(run))
    repairs = bd._read_jsonl(run / bd._REPAIR_WORKLIST)
    assert verdict["status"] == "REPAIR_REQUIRED", verdict
    assert verdict["challenge_result"]["status"] == "CANDIDATE_BROKEN"
    assert verdict["inherited_challenge_results"][0]["status"] == "CANDIDATE_BROKEN"
    assert rc == 2
    assert len(repairs) == 1 and repairs[0]["status"] == "AI_SEMANTIC_REPAIR_REQUIRED"
    assert repairs[0]["verified_challenge"]["sha256"] == challenge["sha256"]
    assert repairs[0]["challenge_result"]["status"] == "CANDIDATE_BROKEN"
    assert not Path(task["response_path"]).exists()


@fixture._NEEDS_SIMULATOR
@pytest.mark.parametrize("damage", ["different_challenge", "missing_inherited_proof",
                                    "stale_candidate", "unrelated_omission", "semantic_pass"])
def test_native_unmatched_or_unearned_omission_stays_rejected(tmp_path, damage):
    _, task, review, _ = review_task(tmp_path)
    inherited = task["verification_challenges"][0]
    if damage == "different_challenge":
        path = Path(inherited["path"])
        source = path.read_text() + "\n// distinct immutable test\n"
        path.write_text(source)
        inherited["sha256"] = bd._sha256_text(source)
        inherited["interface_proof"]["challenge_sha256"] = inherited["sha256"]
    elif damage == "missing_inherited_proof":
        inherited.pop("interface_proof")
    elif damage == "stale_candidate":
        inherited["interface_proof"]["candidate_rtl_sha256"] = "0" * 64
    elif damage == "unrelated_omission":
        source = _challenge_source("invented_line")
        Path(inherited["path"]).write_text(source)
        inherited["sha256"] = bd._sha256_text(source)
        inherited["interface_proof"]["challenge_sha256"] = inherited["sha256"]
    else:
        review["semantic_review"]["verdict"] = "PASS"
        review["semantic_review"]["findings"] = []
    fixture._write_review(task, review)
    verdict = bd._validate_ai_review(task)
    (tmp_path / "actual-review.json").write_text(json.dumps(verdict, indent=2))
    assert verdict["status"] == "REJECTED", verdict
    assert not Path(task["response_path"]).exists()


@fixture._NEEDS_SIMULATOR
def test_native_corrected_candidate_must_run_inherited_test(tmp_path, monkeypatch):
    _, parent, _, challenge = review_task(tmp_path / "parent")
    run, child = fixture._task_with(tmp_path / "child", PROMPT, CANDIDATE_VALID)
    inherited = copy.deepcopy(parent["verification_challenges"][0])
    # The parent proof's candidate identity remains immutable; passing is
    # earned by actually compiling/running the corrected source.
    child["verification_challenges"] = [inherited]
    child["verification_execution"] = {"backend": "host", "selection": "test fixture"}
    review = fixture._valid_review(child)
    evidence = challenge["prompt_evidence"]
    review["verification_test"] = fixture._write_challenge(
        child, "current.sv", _challenge_source("io_line"), evidence,
        challenge["expected_behavior"], challenge["rationale"])
    fixture._write_review(child, review)
    # Existing integration fixture issues real coordinator route admission
    # and declares the synthetic D1 producer precondition explicitly.
    fixture._routed_solve_report(monkeypatch, run, child)
    verdict = bd._validate_ai_review(child)
    (tmp_path / "actual-review.json").write_text(json.dumps(verdict, indent=2))
    assert verdict["challenge_result"]["status"] == "PASS", verdict
    assert verdict["inherited_challenge_results"][0]["status"] == "PASS"
    assert verdict["status"] == "ACCEPTED", verdict
    assert inherited["interface_proof"]["candidate_rtl_sha256"] != child["rtl_sha256"]
    bench = json.loads((run / "solve_report.json").read_text())["bench"]
    assert bd.cmd_resume(bench, "/unused", str(run)) == 0
    assert Path(child["response_path"]).is_file()


@pytest.mark.parametrize("public_status", ["NOT_PROVIDED", "NOT_MEASURED"])
def test_same_forged_absent_context_digest_does_not_authorize_repair(
        tmp_path, monkeypatch, public_status):
    _, task, _, _ = review_task(tmp_path, public_status=public_status, source_digest="e" * 64)
    calls = mocked_compiler(monkeypatch, task)
    verdict = bd._validate_ai_review(task)
    assert len(calls) == 2
    assert verdict["challenge_result"]["status"] == "CANDIDATE_BROKEN"
    assert verdict["inherited_challenge_results"][0]["status"] == "CANDIDATE_BROKEN"
    assert verdict["status"] == "REJECTED", verdict
    assert not Path(task["response_path"]).exists()


@fixture._NEEDS_SIMULATOR
@pytest.mark.parametrize("public_status", ["NOT_PROVIDED", "NOT_MEASURED"])
def test_native_same_forged_absent_context_digest_stays_rejected(tmp_path, public_status):
    _, task, _, _ = review_task(tmp_path, public_status=public_status, source_digest="e" * 64)
    verdict = bd._validate_ai_review(task)
    (tmp_path / "actual-review.json").write_text(json.dumps(verdict, indent=2))
    assert verdict["challenge_result"]["status"] == "CANDIDATE_BROKEN"
    assert verdict["inherited_challenge_results"][0]["status"] == "CANDIDATE_BROKEN"
    assert verdict["status"] == "REJECTED", verdict
    assert not Path(task["response_path"]).exists()
