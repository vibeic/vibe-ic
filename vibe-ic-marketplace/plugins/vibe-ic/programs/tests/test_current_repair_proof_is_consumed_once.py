import ast
import copy
import json
from pathlib import Path
from unittest.mock import Mock

import benchmark_dispatch as dispatch
import benchmark_io_adapter as adapter


def execute_changed_rtl_branch(root, *, invalid_record=False, proof_status="REPAIR_REQUIRED"):
    project = root / "project"
    prompt = project / "input/phase1_prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("Implement neutral combinational logic with a bitwise output.\n")
    original = adapter._stage_public_original("neutral", prompt.read_text(), {}, project)
    review = root / "review.json"
    review.write_text("{}\n")
    task = {"id": "neutral", "project": str(project), "review_path": str(review),
        "prompt_path": str(prompt), "prompt_sha256": dispatch._sha256_text(prompt.read_text()),
        "rtl_sha256": "1" * 64, "public_original_input": original,
        "program_routing": {"nature": "spec_generation"},
        "program_verification": {"runner_invocation": {"argv": ["--rtl-input", "original"]}}}
    challenge = {"sha256": "3" * 64}
    verdict = {"status": proof_status, "verified_challenge": challenge,
               "challenge_result": {"status": "FAIL"}}
    record = {"schema": dispatch._AI_REPAIR_RECORD_SCHEMA, "id": task["id"],
        "prompt_sha256": task["prompt_sha256"], "parent_rtl_sha256": task["rtl_sha256"],
        "repaired_rtl_sha256": "2" * 64, "challenge_sha256": challenge["sha256"],
        "author": {"kind": "AI", "model": "neutral-unit-fixture"}, "oracle_accessed": False,
        "rationale": "The neutral author completed the requested changed-output repair."}
    if invalid_record:
        record["repaired_rtl_sha256"] = "4" * 64
    record_path = dispatch._repair_record_path(root, task)
    record_path.parent.mkdir(parents=True)
    record_path.write_text(json.dumps(record))
    before_task = copy.deepcopy(task)
    before_files = {str(p.relative_to(root)): p.read_bytes()
                    for p in root.rglob("*") if p.is_file()}

    # Execute the actual repair-admission branch in isolation, stopping before
    # its later input-archiving/runner operations. Only native review is mocked.
    source = Path(dispatch.__file__)
    tree = ast.parse(source.read_text())
    owner = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name == "_cmd_resume_locked")
    authorization = next(n for n in ast.walk(owner) if isinstance(n, ast.FunctionDef)
                         and n.name == "repair_authorized")
    branch = next(n for n in ast.walk(owner) if isinstance(n, ast.If)
        and isinstance(n.test, ast.Compare) and isinstance(n.test.left, ast.Name)
        and n.test.left.id == "working_hash" and isinstance(n.test.ops[0], ast.NotEq))
    module = ast.Module(body=[authorization, branch], type_ignores=[])
    validate = Mock(return_value=verdict)
    namespace = {**vars(dispatch), "_validate_ai_review": validate,
        "task": task, "run_p": root, "working_hash": "2" * 64,
        "native_repair": False, "repair_state": False,
        "repair_verdict": None, "repair_provenance": None,
        "repair_challenge": None, "repair_output_sha256": None}
    exec(compile(ast.fix_missing_locations(module), str(source), "exec"), namespace)
    assert task == before_task
    assert before_files == {str(p.relative_to(root)): p.read_bytes()
                            for p in root.rglob("*") if p.is_file()}
    return namespace, validate, verdict


def test_fresh_proof_reaches_repair_consumer_once(tmp_path):
    state, validate, verdict = execute_changed_rtl_branch(tmp_path)
    assert state["repair_state"] is True
    assert state["repair_verdict"] is verdict
    assert state["repair_challenge"] is verdict["verified_challenge"]
    assert state["repair_provenance"]["repaired_rtl_sha256"] == "2" * 64
    assert state["repair_output_sha256"] == "2" * 64
    validate.assert_called_once_with(state["task"], allow_repaired_output=True,
                                    repaired_output_sha256="2" * 64)


def test_invalid_record_still_rejects_repair(tmp_path):
    state, validate, _ = execute_changed_rtl_branch(tmp_path, invalid_record=True)
    assert state["repair_state"] is False
    assert state["repair_verdict"] is None
    assert state["provenance_reasons"] == ["AI repair record repaired_rtl_sha256 is stale or wrong"]
    assert validate.call_count == 1


def test_failed_proof_still_cannot_authorize_repair(tmp_path):
    state, validate, _ = execute_changed_rtl_branch(tmp_path, proof_status="NOT_MEASURED")
    assert state["repair_state"] is False
    assert state["repair_verdict"] is None
    assert state["repair_provenance"] is None
    assert validate.call_count == 1
