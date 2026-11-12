"""Invented source conflicts use the existing author and native-review path."""
import copy
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_benchmark_program_first_ai_review as fixture
import test_declared_route_ai_backup_handoff as runner_fixture
from spec_review_lint import validate_spec_clarification

bd = fixture.bd
PROMPT = (
    "Design module dut(input wire a, output wire y).\n"
    "When a is low, y is low. When a is low, y is high.\n"
    "When a is high, y is high.\n")
RTL = "module dut(input wire a, output wire y); assign y = a; endmodule\n"


@pytest.fixture(autouse=True)
def runtime_pair(monkeypatch):
    fixture._rt_pair.assume_matching_runtime_pair(monkeypatch)
    monkeypatch.setenv("VIBEIC_CHALLENGE_BACKEND", "host")


def finding(text=PROMPT):
    digest = bd._sha256_text(text)
    return {"schema": "vibeic.spec_clarification.v1", "source_sha256": [digest],
            "requests": [{"source_sha256": digest,
                "excerpt": "When a is low, y is low. When a is low, y is high.",
                "missing_information": "The allowed input a=0 requires mutually exclusive y=0 and y=1.",
                "question": "Which of the two observable values should the IC expert author implement?",
                "readings": [
                    {"source_sha256": digest, "excerpt": "When a is low, y is low.",
                     "supports": "For allowed a=0, output y is 0."},
                    {"source_sha256": digest, "excerpt": "When a is low, y is high.",
                     "supports": "For the same allowed a=0, output y is 1."}]}]}


def case(tmp_path, *, inherited=False):
    run, task = fixture._task_with(tmp_path, PROMPT, RTL)
    review = fixture._valid_review(task)
    review.pop("verification_test", None)
    review["semantic_review"].update({"verdict": "NEEDS_CLARIFICATION",
        "findings": ["The two stated outputs conflict for the same allowed input."],
        "rationale": "The actual candidate depends on choosing one of two source-bound readings."})
    review["spec_clarification"] = finding()
    if inherited:
        challenge = fixture._write_direct_assignment_challenge(task)
        challenge["prompt_evidence"] = [{"excerpt": "When a is low, y is low.",
            "supports": "The low input is checked against the source's low output clause."}]
        challenge.update({"id": task["id"], "prompt_sha256": task["prompt_sha256"],
                          "reviewed_rtl_sha256": "frozen-earlier-candidate"})
        task["verification_challenges"] = [challenge]
    fixture._write_review(task, review)
    fixture._solve_report(run, task, active_route=True, exit_step="4", requested_evidence="behaviour")
    return run, task, review


@pytest.mark.parametrize("damage", ["missing", "single", "duplicate", "quote", "hash", "empty"])
def test_two_source_bound_readings_are_required(damage):
    declaration = finding()
    readings = declaration["requests"][0]["readings"]
    if damage == "missing":
        declaration["requests"][0].pop("readings")
    elif damage == "single":
        readings.pop()
    elif damage == "duplicate":
        readings[1] = copy.deepcopy(readings[0])
    elif damage == "quote":
        readings[1]["excerpt"] = "This clause is invented."
    elif damage == "hash":
        readings[1]["source_sha256"] = "0" * 64
    else:
        readings[1]["supports"] = ""
    assert validate_spec_clarification(declaration, {"source": PROMPT})["status"] == "INVALID"


def test_validated_finding_retains_both_readings():
    result = validate_spec_clarification(finding(), {"source": PROMPT})
    assert result["status"] == "SPEC_CLARIFICATION_REQUIRED"
    assert result["requests"] == finding()["requests"]


def test_review_handoff_preserves_program_and_tests_and_resumes_once(tmp_path):
    run, old, review = case(tmp_path, inherited=True)
    protected = {p: Path(p).read_bytes() for p in [old["prompt_path"], old["review_path"],
                 *old["rtl_paths"], old["verification_challenges"][0]["path"]]}
    report = Path(old["project"]) / "reports/orchestrator/phase2_one_shot.json"
    native_program = report.read_bytes()
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    backups = bd._read_jsonl(run / bd._BACKUP_WORKLIST)
    assert len(backups) == 1, "valid two-reading finding must issue actual AI_BACKUP"
    task = backups[0]
    assert task["handoff_source"] == "spec_clarification"
    assert task["spec_clarification"] == review["spec_clarification"]
    assert task["prior_review_task"] == old
    assert task["initial_output_manifest"] == []
    assert bd._rtl_files(Path(old["project"])) == []
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == []
    assert bd._read_jsonl(run / bd._REPAIR_WORKLIST) == []
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    assert result["candidate_origin"] == "AI_BACKUP_PENDING"
    assert result["awaiting_ai_backup"] is True
    assert result["awaiting_spec_clarification"] is result["ai_repair_required"] is False
    assert report.read_bytes() == native_program
    assert Path(task["prior_result_path"]).is_file()
    assert (Path(task["prior_result_path"]).parent / "prior_phase2_one_shot.json").read_bytes() == native_program
    assert {p: Path(p).read_bytes() for p in protected} == protected
    assert not Path(old["response_path"]).exists()
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == backups


def complete(item, *, selection=True):
    project = Path(item["project"])
    rtl = project / "phase2/stage1/rtl/dut.v"
    rtl.parent.mkdir(parents=True, exist_ok=True)
    rtl.write_text(RTL)
    record = {"schema": "vibeic.benchmark.ai_backup_record.v1", "id": item["id"],
        "task_sha256": item["task_sha256"], "prompt_sha256": item["prompt_sha256"],
        "source_sha256": item["public_original_input"].get("source_sha256"),
        "output_manifest": bd._backup_output_manifest(project), "rtl_sha256": bd._sha256_text(RTL),
        "author": {"kind": "AI", "model": "neutral-control-author"}, "oracle_accessed": False,
        "rationale": "I choose reading zero and freshly write the direct assignment implementing it.",
        "disposition": "CHANGED", "prompt_evidence": [{"excerpt": "When a is low, y is low.",
            "supports": "I implement reading zero for the allowed low input and preserve the high input rule."}]}
    if selection:
        record["selected_readings"] = [0]
    path = Path(item["completion_record_path"])
    path.write_text(json.dumps(record))
    return path, record


@fixture._NEEDS_SIMULATOR
def test_actual_author_same_bytes_needs_native_regates_and_fresh_review(tmp_path, monkeypatch):
    run, original, _ = case(tmp_path, inherited=True)
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    backups = bd._read_jsonl(run / bd._BACKUP_WORKLIST)
    assert len(backups) == 1, "source ambiguity must use the existing backup consumer"
    item = backups[0]
    calls = []
    real_run = bd.subprocess.run

    def regate(argv, **kwargs):
        if not any(Path(str(arg)).name == "vibe_ic_one_shot_runner.py" for arg in argv):
            return real_run(argv, **kwargs)
        calls.append(list(argv))
        project = Path(argv[2])
        import design_one_shot_runner as runner
        native = runner.step_rtl_lint_tool(project, top_name="dut")
        assert native.status == "PASS", native
        runner_fixture._write_rtl_gen_report(project, "PASS",
            context=runner_fixture._runner_invocation_context(kwargs))
        report = project / "reports/orchestrator/phase2_one_shot.json"
        document = json.loads(report.read_text())
        document["steps"].append({"name": native.name, "status": native.status,
                                  "detail": native.detail, "extras": native.extras})
        report.write_text(json.dumps(document))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bd.subprocess, "run", regate)
    path, record = complete(item, selection=False)
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    assert calls == [], "unselected reading cannot authorize native reentry"
    record["selected_readings"] = [0]
    path.write_text(json.dumps(record))
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    assert len(calls) == 1
    task, = bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    assert task["candidate_origin"] == "AI_BACKUP"
    assert task["program_candidate_snapshot"] == original["program_candidate_snapshot"]
    assert task["verification_challenges"] == original["verification_challenges"]
    assert task["rtl_sha256"] == original["rtl_sha256"], "byte inequality is not authorship proof"
    assert task["backup_provenance"]["spec_clarification"] == finding()
    for reordered in (False, True):
        repeated = fixture._valid_review(task)
        repeated.pop("verification_test", None)
        repeated["semantic_review"]["verdict"] = "NEEDS_CLARIFICATION"
        repeated["spec_clarification"] = finding()
        if reordered:
            request = repeated["spec_clarification"]["requests"][0]
            request["readings"].reverse()
            request["question"] = "Choose one observable result at this same allowed input point."
            request["missing_information"] = "The two quoted clauses disagree at the identical low input."
        fixture._write_review(task, repeated)
        assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
        assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == []
        assert bd._validate_ai_review(task)["status"] == "REJECTED"
    review = fixture._valid_review(task)
    proof = review["verification_test"]
    proof["prompt_evidence"] = record["prompt_evidence"]
    review["semantic_review"]["rationale"] = (
        "The actual AI author selected reading zero; the RTL matches that allowed choice.")
    fixture._write_review(task, review)
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 0, bd._validate_ai_review(task)
    assert Path(task["response_path"]).exists()
    acceptance = json.loads((run / bd._ACCEPTANCE_REPORT).read_text())
    assert acceptance["accepted"] == 1
    assert acceptance["review_outcomes"][0]["challenge_result"]["status"] == "PASS"
    native = json.loads((Path(task["project"]) / "reports/phase2/lint/native_lint.json").read_text())
    assert native["status"] == "PASS"
    assert all(row["ran"] for row in native["tools"])
    assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == []


@pytest.mark.parametrize("damage", [None, "single", "false_quote"])
def test_authoring_report_prevents_silent_deterministic_choice(tmp_path, monkeypatch, damage):
    import design_one_shot_runner as runner
    import deterministic_emit_chain as chain
    project = tmp_path / "design"
    (project / "input").mkdir(parents=True)
    (project / "input/phase1_prompt.md").write_text(PROMPT)
    reports = project / "reports"
    reports.mkdir()
    declaration = finding()
    if damage == "single":
        declaration["requests"][0]["readings"].pop()
    elif damage == "false_quote":
        declaration["requests"][0]["readings"][1]["excerpt"] = "Invented text."
    (reports / "spec_clarification_review.json").write_text(json.dumps(declaration))
    monkeypatch.setattr(chain, "try_emit_ex", lambda *args: ("neutral", RTL, []))
    result = runner.step_rtl_gen(project, "unlisted_neutral_class")
    assert result.status == ("FAIL" if damage else "PASS_WITH_WAIVERS")
    assert bd._rtl_files(project) == []
    if damage is None:
        assert result.extras["fallback_skill"] == "spec-to-rtl"
        assert result.extras["spec_clarification"] == finding()


@pytest.mark.parametrize("path_kind", ["direct", "external_alias", "linked_report", "linked_reports_dir"])
def test_authoring_report_allows_project_alias_but_refuses_internal_links(tmp_path, monkeypatch, path_kind):
    import design_one_shot_runner as runner
    import deterministic_emit_chain as chain
    project = tmp_path / "owned/design"
    (project / "input").mkdir(parents=True)
    source = project / "input/phase1_prompt.md"
    source.write_text(PROMPT)
    report = project / "reports/spec_clarification_review.json"
    report.parent.mkdir()
    report.write_text(json.dumps(finding()))
    protected = {source: source.read_bytes()}
    if path_kind == "linked_report":
        target = tmp_path / "original-finding.json"
        report.rename(target)
        report.symlink_to(target)
        protected[target] = target.read_bytes()
    elif path_kind == "linked_reports_dir":
        target = tmp_path / "original-reports"
        report.parent.rename(target)
        report.parent.symlink_to(target, target_is_directory=True)
        protected[target / report.name] = (target / report.name).read_bytes()
    entry = project
    if path_kind != "direct":
        alias = tmp_path / "access"
        alias.symlink_to(project.parent, target_is_directory=True)
        entry = alias / project.name
    monkeypatch.setattr(chain, "try_emit_ex", lambda *args: pytest.fail("a declared finding must precede emission"))
    result = runner.step_rtl_gen(entry, "unlisted_neutral_class")
    assert result.status == ("FAIL" if path_kind.startswith("linked_") else "PASS_WITH_WAIVERS"), result.detail
    assert bd._rtl_files(project) == []
    assert {path: path.read_bytes() for path in protected} == protected
    if not path_kind.startswith("linked_"):
        assert result.extras["fallback_skill"] == "spec-to-rtl"
        assert result.extras["spec_clarification"] == finding()


@pytest.mark.parametrize("boundary", ["issue", "retire", "worklist"])
def test_interrupted_handoff_recovers_the_same_existing_task(tmp_path, monkeypatch, boundary):
    run, old, _ = case(tmp_path)
    originals = {name: getattr(bd, name) for name in ("_write_immutable_json", "_write_jsonl")}
    real_move = bd.shutil.move
    fired = []

    def write_immutable(path, value):
        if boundary == "issue" and path.parent == run / "ai_backup_tasks" and not fired:
            fired.append(boundary)
            raise OSError("Injected failure before immutable task publication")
        return originals["_write_immutable_json"](path, value)

    def move(source, target):
        result = real_move(source, target)
        if boundary == "retire" and not fired:
            fired.append(boundary)
            raise OSError("Injected interruption after workcopy retirement")
        return result

    def write_worklist(path, value):
        if boundary == "worklist" and path == run / bd._BACKUP_WORKLIST and not fired:
            fired.append(boundary)
            raise OSError("Injected interruption before worklist publication")
        return originals["_write_jsonl"](path, value)

    monkeypatch.setattr(bd, "_write_immutable_json", write_immutable)
    monkeypatch.setattr(bd.shutil, "move", move)
    monkeypatch.setattr(bd, "_write_jsonl", write_worklist)
    try:
        bd.cmd_resume("rtllm", "/unused", str(run))
    except OSError:
        pass
    assert fired == [boundary]
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    tasks = bd._read_jsonl(run / bd._BACKUP_WORKLIST)
    assert len(tasks) == 1, "an interrupted retirement must recover into the existing backup path"
    issued = list((run / "ai_backup_tasks").glob("*.json"))
    assert len(issued) == 1
    assert tasks[0]["prior_review_task"] == old
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == []
    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == tasks


@pytest.mark.parametrize("ancestor", ["phase2", "stage1", "input_alias"])
def test_retirement_refuses_linked_ancestors_without_moving_user_data(tmp_path, ancestor):
    run, task, _ = case(tmp_path)
    project = Path(task["project"])
    path = project / "phase2" if ancestor == "phase2" else project / "phase2/stage1"
    external = (project / "input/original-owned-data" if ancestor == "input_alias"
                else tmp_path / "user-owned-data")
    shutil.move(str(path), str(external))
    path.symlink_to(external, target_is_directory=True)
    protected = {str(file): file.read_bytes() for file in external.rglob("*") if file.is_file()}
    try:
        bd.cmd_resume("rtllm", "/unused", str(run))
    except ValueError:
        pass
    assert {str(file): file.read_bytes() for file in external.rglob("*") if file.is_file()} == protected
    assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == []
    assert path.is_symlink()
