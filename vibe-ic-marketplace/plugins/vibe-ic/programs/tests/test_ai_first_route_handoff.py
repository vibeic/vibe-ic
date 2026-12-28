"""AI route choice must precede the ordinary design runner for every input."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import benchmark_dispatch as bd  # noqa: E402
import benchmark_io_adapter as bio  # noqa: E402
import route_decision as rd  # noqa: E402
import task_nature_route as tnr  # noqa: E402
import _path_layout as path_layout  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _runtime_pair_fixture as runtime_pair  # noqa: E402
from _hostpaths import require_repo  # noqa: E402


@pytest.fixture(autouse=True)
def _matching_pair(monkeypatch):
    runtime_pair.assume_matching_runtime_pair(monkeypatch)


PROMPT = ("Design a pulse stretcher named top_module. Its input pulse_in "
          "must be reflected at pulse_out for two clock cycles.")


def _dataset(tmp_path: Path) -> Path:
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    (dataset / "generic_pulse_prompt.txt").write_text(PROMPT)
    return dataset


def _task(run: Path) -> dict:
    rows = bd._read_jsonl(run / bd._ROUTE_WORKLIST)
    assert len(rows) == 1
    return rows[0]


def _answer(task: dict, nature: str, disposition: str = "CONFIRM") -> dict:
    return {
        "schema": bd._AI_ROUTE_SCHEMA,
        "id": task["id"],
        "task_sha256": task["task_sha256"],
        "prompt_sha256": task["prompt_sha256"],
        "source_sha256": task["public_original_input"].get("source_sha256"),
        "routing_contract_sha256": task["routing_contract_sha256"],
        "disposition": disposition,
        "ai_nature": nature,
        "author": {"kind": "AI", "model": "general-review-model"},
        "blind": {"oracle_accessed": False},
        "rationale": "The supplied words describe the requested design task.",
        "prompt_evidence": [{
            "excerpt": "Design a pulse stretcher named top_module",
            "supports": "The user requests a new pulse-stretcher module.",
        }],
    }


def _write_answer(task: dict, answer: dict) -> None:
    path = Path(task["response_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(answer))


def _write_raw_answer(task: dict, raw: str) -> None:
    path = Path(task["response_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw)


def _route_response_run(tmp_path, monkeypatch, *, prompt: str = PROMPT):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    (dataset / "generic_pulse_prompt.txt").write_text(prompt)
    calls = []
    _record_canonical_frontdoor(monkeypatch, calls)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    return dataset, run, calls, _task(run)


def _typed_d1_runner(calls):
    """Fixture runner that emits the same bound artifacts as canonical D1."""
    def run(argv, *args, **kwargs):
        calls.append(argv)
        if argv[argv.index("--exit-step") + 1] != "D1":
            return SimpleNamespace(returncode=1, stdout="", stderr="")
        # A real runner needs several milliseconds to start. File times advance
        # once per kernel tick (at most 10 ms), so an instant in-process write
        # can be stamped before the invocation's start time.
        time.sleep(0.02)
        project = Path(argv[2])
        generated_docs = project / "phase1" / "generated_docs"
        generated_docs.mkdir(parents=True, exist_ok=True)
        (generated_docs / "L1.json").write_text(json.dumps({
            "schema": "fixture.phase1.ldoc.v1",
        }, sort_keys=True))
        from phase1_one_shot_runner import D1_STEP_NAME
        report = {
            "project": str(project.resolve()), "phase": 1, "mode": "docs",
            "delegated_to": "phase1_doc_one_shot_runner", "delegated_rc": 0,
            "duration_s": 0.01, "expert_review": "PENDING", "verdict": "PASS",
            "steps": [{"name": D1_STEP_NAME, "status": "PASS", "exit_code": 0}],
        }
        report_path = path_layout.report_path(project, "phase1_one_shot.json")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, sort_keys=True))
        return SimpleNamespace(returncode=1, stdout="", stderr="")
    return run


def test_typed_d1_runner_report_is_never_stamped_before_its_start(tmp_path):
    runner = _typed_d1_runner([])
    argv = ["python", "runner", str(tmp_path), "--exit-step", "D1"]
    report = path_layout.report_path(tmp_path, "phase1_one_shot.json")
    early = []
    for _ in range(50):
        started_ns = time.time_ns()
        runner(argv)
        written = report.stat()
        early.append(min(written.st_mtime_ns, written.st_ctime_ns) < started_ns)
    assert not any(early)


def _record_canonical_frontdoor(monkeypatch, calls):
    frontdoors = []
    original = bd._ensure_phase1_frontdoor

    def wrapped(*args, **kwargs):
        frontdoors.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(bd, "_ensure_phase1_frontdoor", wrapped)
    monkeypatch.setattr(bd.subprocess, "run", _typed_d1_runner(calls))
    return frontdoors


def test_no_ai_route_means_no_design_runner(tmp_path, monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    calls = []
    monkeypatch.setattr(bd._RunnerBudget, "run",
                        lambda *_args: calls.append(1) or bd._ProcessOutcome(rc=1))

    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []  # pre-fix control fails by value: a runner was called.
    task = _task(run)
    assert task["program_proposal"]["needs_ai_parse"] is True
    assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == []
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == []
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    assert json.loads((run / "solve_report.json").read_text())["routing_phase"] == "PENDING"


@pytest.mark.parametrize("tamper", ["prompt_hash", "kind", "oracle", "nature"])
def test_invalid_ai_route_still_launches_no_runner(tmp_path, monkeypatch, tamper):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    calls = []
    monkeypatch.setattr(bd._RunnerBudget, "run", lambda *_args: calls.append(1))
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    task = _task(run)
    answer = _answer(task, task["program_proposal"]["entry_nature"])
    if tamper == "prompt_hash":
        answer["prompt_sha256"] = "0" * 64
    elif tamper == "kind":
        answer["author"]["kind"] = "PROGRAM"
    elif tamper == "oracle":
        answer["blind"]["oracle_accessed"] = True
    else:
        answer["ai_nature"] = "not_a_product_route"
    _write_answer(task, answer)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    assert json.loads((run / "solve_report.json").read_text())["routing_phase"] == "PENDING"


@pytest.mark.parametrize("prompt", [
    pytest.param(PROMPT, id="program-default"),
    pytest.param("Please use ultra mode.", id="user-explicit-ultra"),
])
def test_duplicate_top_level_disposition_is_rejected_by_public_frontdoors(
        tmp_path, monkeypatch, prompt):
    dataset, run, calls, task = _route_response_run(
        tmp_path, monkeypatch, prompt=prompt)
    raw = json.dumps(_answer(task, "spec_generation"), separators=(",", ":"))
    raw = raw.replace(
        '"disposition":"CONFIRM"',
        '"disposition":"NEEDS_CLARIFICATION","disposition":"CONFIRM"',
        1)
    _write_raw_answer(task, raw)
    decision, reasons = bd._validate_ai_route(task, run)
    assert decision is None
    assert any("duplicate JSON key: 'disposition'" in reason
               for reason in reasons)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    assert json.loads((run / "solve_report.json").read_text())[
        "routing_phase"] == "PENDING"


@pytest.mark.parametrize(
    ("field", "needle", "replacement"),
    [
        pytest.param(
            "metadata",
            '"model":"general-review-model"',
            '"model":"general-review-model","model":"forged-model"',
            id="nested-metadata",
        ),
        pytest.param(
            "evidence",
            '"excerpt":"Design a pulse stretcher named top_module"',
            '"excerpt":"Design a pulse stretcher named top_module",'
            '"excerpt":"forged excerpt"',
            id="nested-evidence",
        ),
    ],
)
def test_duplicate_nested_route_evidence_is_rejected_before_decision(
        tmp_path, monkeypatch, field, needle, replacement):
    dataset, run, calls, task = _route_response_run(tmp_path, monkeypatch)
    raw = json.dumps(_answer(task, "spec_generation"), separators=(",", ":"))
    assert needle in raw
    _write_raw_answer(task, raw.replace(needle, replacement, 1))
    decision, reasons = bd._validate_ai_route(task, run)
    assert decision is None
    key = "model" if field == "metadata" else "excerpt"
    assert any(f"duplicate JSON key: '{key}'" in reason
               for reason in reasons)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    assert json.loads((run / "solve_report.json").read_text())[
        "routing_phase"] == "PENDING"


@pytest.mark.parametrize("prompt,expected_authority", [
    pytest.param(PROMPT, "PROGRAM_DEFAULT", id="default-control"),
    pytest.param("Please use ultra mode.",
                 "USER_EXPLICIT_ULTRA", id="ultra-control"),
])
def test_unique_byte_equivalent_route_control_reaches_public_frontdoor(
        tmp_path, monkeypatch, prompt, expected_authority):
    dataset, run, calls, task = _route_response_run(
        tmp_path, monkeypatch, prompt=prompt)
    answer = _answer(task, "spec_generation")
    if expected_authority == "USER_EXPLICIT_ULTRA":
        answer["prompt_evidence"] = [{
            "excerpt": prompt,
            "supports": "The user explicitly selects Ultra execution mode.",
        }]
    raw = json.dumps(answer, separators=(",", ":"))
    _write_raw_answer(task, raw)
    assert json.loads(raw) == answer
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 1
    assert calls[0][calls[0].index("--entry-step") + 1] == "1"
    assert calls[0][calls[0].index("--exit-step") + 1] == "2"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    assert result["routing_verdict"]["route_receipt"]["mode_intent"][
        "authority"] == expected_authority


def test_confirmed_ai_route_enters_only_its_derived_product_path(tmp_path,
                                                                   monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    calls = []
    _record_canonical_frontdoor(monkeypatch, calls)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    task = _task(run)
    _write_answer(task, _answer(task, "spec_generation"))
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    # Bounded original-source RTL uses its native 1->2 window, not D1.
    assert len(calls) == 1
    assert calls[0][calls[0].index("--entry-step") + 1] == "1"
    assert calls[0][calls[0].index("--exit-step") + 1] == "2"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    assert result["routing_verdict"]["source"] == "ai_confirmed"
    assert result["route_receipt"]["input_contract"] == "original"
    assert result["route_receipt"]["verify_closed_steps"] == ["1", "2"]
    assert result["phase1_frontdoor"]["status"] == "NOT_IN_SCOPE"
    # The stub emits no native report, so cannot authorize an AI backup.
    assert not bd._read_jsonl(run / bd._BACKUP_WORKLIST)
    assert result["accepted"] is False


def test_changed_staged_prompt_invalidates_ai_route(tmp_path, monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    calls = []
    monkeypatch.setattr(bd._RunnerBudget, "run", lambda *_args: calls.append(1))
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    task = _task(run)
    _write_answer(task, _answer(task, "spec_generation"))
    Path(task["prompt_path"]).write_text(PROMPT + " changed")
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []


def test_ai_override_selects_derived_midflow_entry(tmp_path, monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    (dataset / "generic_pulse_prompt.txt").write_text(
        "Fix the incorrect output inversion in this supplied module: "
        "module top_module(input wire a, output wire y); "
        "assign y = ~a; endmodule")
    original = tnr.classify_task_nature
    monkeypatch.setattr(tnr, "classify_task_nature", lambda *_a: {
        **original(PROMPT, False, "spec_generation"),
        "source": "synthetic_misroute_control"})
    calls = []
    frontdoors = _record_canonical_frontdoor(monkeypatch, calls)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    task = _task(run)
    answer = _answer(task, "debug", "OVERRIDE")
    answer["rationale"] = (
        "The visible prompt supplies a complete module and asks to fix its "
        "incorrect inversion. Debugging that supplied RTL is the correct "
        "existing-design route, not generation from an absent design. " * 2)
    # The OVERRIDE is grounded in THIS prompt (the generic helper's excerpt
    # is from PROMPT, which this dataset replaced); length alone never was.
    answer["prompt_evidence"] = [{
        "excerpt": "Fix the incorrect output inversion in this supplied module",
        "supports": "Repairing the supplied module is the debug route.",
    }]
    _write_answer(task, answer)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert frontdoors == []
    assert len(calls) == 1
    assert calls[0][calls[0].index("--entry-step") + 1] == "4"
    assert calls[0][calls[0].index("--exit-step") + 1] == "4"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    assert result["routing_verdict"]["source"] == "ai_override"
    assert result["routing_verdict"]["nature"] == "debug"
    assert result["route_receipt"]["input_contract"] == "original"
    assert result["phase1_frontdoor"]["status"] == "NOT_IN_SCOPE"


def test_route_table_drift_refuses_before_runner(tmp_path, monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    calls = []
    monkeypatch.setattr(bd._RunnerBudget, "run", lambda *_a: calls.append(1))
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    task = _task(run)
    _write_answer(task, _answer(task, "spec_generation"))
    monkeypatch.setitem(tnr.NATURE_ENTRY["spec_generation"],
                        "entry_step", "2")
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []


def test_route_confirmation_does_not_unlock_score(tmp_path, monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    monkeypatch.setattr(bd.subprocess, "run",
                        lambda *_a, **_k: SimpleNamespace(returncode=1))
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    task = _task(run)
    _write_answer(task, _answer(task, "spec_generation"))
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    with pytest.raises(SystemExit, match="acceptance status"):
        bd._require_program_first_ai_acceptance(run)


def test_batch_runs_valid_routes_then_resumes_without_restaging(
        tmp_path, monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    (dataset / "generic_second_prompt.txt").write_text(
        "Design a second generic output buffer with one input and one output.")
    calls = []

    def fake_runner(argv, *args, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(bd.subprocess, "run", fake_runner)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    tasks = bd._read_jsonl(run / bd._ROUTE_WORKLIST)
    assert len(tasks) == 2
    staged = {task["id"]: Path(task["prompt_path"]).read_bytes()
              for task in tasks}
    _write_answer(tasks[0], _answer(tasks[0], "spec_generation"))
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 1
    assert Path(calls[0][2]).name == tasks[0]["id"]
    assert json.loads((run / "solve_report.json").read_text())["routing_phase"] == "PENDING"
    second = _answer(tasks[1], "spec_generation")
    second["prompt_evidence"] = []
    second["rationale"] = "This input requests a new buffer implementation. " * 4
    _write_answer(tasks[1], second)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 2
    assert {task["id"]: Path(task["prompt_path"]).read_bytes()
            for task in tasks} == staged
    report = json.loads((run / "solve_report.json").read_text())
    assert report["routing_phase"] == "COMPLETE"
    assert report["route_confirmed"] == 2


def test_checked_in_prompt_reaches_runner_only_after_ai_route(tmp_path,
                                                                monkeypatch):
    # This is a real checked-in benchmark input, not prose authored alongside
    # the route implementation. It exercises the consumer's staged prompt.
    prompt = require_repo(
        "vibe-ic-marketplace", "plugins", "vibe-ic", "programs", "tests",
        "fixtures", "real_benchmark",
        "directional_bump_fall_moore_prompt.md").read_text()
    assert "module TopModule" in prompt
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    (dataset / "real_fsm_prompt.txt").write_text(prompt)
    run = tmp_path / "run"
    calls = []
    monkeypatch.setattr(
        bd.subprocess, "run",
        lambda argv, **_kwargs: calls.append(argv) or SimpleNamespace(returncode=1))

    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    task = _task(run)
    assert task["prompt_sha256"] == bd._sha256_text(prompt)
    response = _answer(task, "spec_generation")
    response["prompt_evidence"] = [{
        "excerpt": "Create a Moore state machine for a creature that walks and falls.",
        "supports": "The input requests a new Moore FSM from prose.",
    }]
    _write_answer(task, response)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 1
    report = json.loads((run / "solve_report.json").read_text())
    assert report["routing_phase"] == "COMPLETE"
    assert report["results"][0]["routing_verdict"]["source"] == "ai_confirmed"


_FIX_PROMPT = ("Fix the incorrect output inversion in this supplied module: "
               "module top_module(input wire a, output wire y); "
               "assign y = ~a; endmodule")
_LONG_GENERIC = ("The route was selected after careful consideration of the "
                 "visible input and the general product flow table. " * 4)


def _override_run(tmp_path, monkeypatch, prompt: str):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    (dataset / "generic_pulse_prompt.txt").write_text(prompt)
    calls = []
    _record_canonical_frontdoor(monkeypatch, calls)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    return dataset, run, calls, _task(run)


@pytest.mark.parametrize("evidence", [
    pytest.param([], id="no_evidence"),
    pytest.param([{"excerpt": "Fix the supplied module's broken output",
                   "supports": "The user asks to debug an existing module."}],
                 id="excerpt_not_in_prompt"),
    pytest.param([{"excerpt": "pulse_in",
                   "supports": " "}], id="blank_claim"),
])
def test_override_without_verified_evidence_stays_pending(
        tmp_path, monkeypatch, evidence):
    # Review wave 52 (both lenses, MAJOR): a 160-character generic rationale
    # was accepted in place of any checked prompt excerpt, and a generation
    # prompt was routed to debug (entry 4).  Length is not grounding.
    dataset, run, calls, task = _override_run(tmp_path, monkeypatch, PROMPT)
    answer = _answer(task, "debug", "OVERRIDE")
    answer["prompt_evidence"] = evidence
    answer["rationale"] = _LONG_GENERIC
    assert len(answer["rationale"]) >= 160
    _write_answer(task, answer)
    decision, reasons = bd._validate_ai_route(task, run)
    assert decision is None
    assert any("OVERRIDE requires verified prompt evidence" in r
               for r in reasons), reasons
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    assert json.loads((run / "solve_report.json").read_text())[
        "routing_phase"] == "PENDING"


def test_override_evidence_must_be_cited_for_the_selected_nature(
        tmp_path, monkeypatch):
    # A real excerpt whose claim argues for some other route does not ground
    # the nature the response selects.
    dataset, run, calls, task = _override_run(tmp_path, monkeypatch, PROMPT)
    answer = _answer(task, "debug", "OVERRIDE")
    answer["prompt_evidence"] = [{
        "excerpt": "Design a pulse stretcher named top_module",
        "supports": "The user requests a brand-new module from prose.",
    }]
    answer["rationale"] = _LONG_GENERIC
    _write_answer(task, answer)
    decision, reasons = bd._validate_ai_route(task, run)
    assert decision is None
    assert any("no verified evidence claim names the selected ai_nature 'debug'" in r
               for r in reasons), reasons
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []


def test_grounded_override_with_short_rationale_is_accepted(tmp_path,
                                                             monkeypatch):
    # Sibling arm: evidence, not length, is what grounds an OVERRIDE.
    original = tnr.classify_task_nature
    monkeypatch.setattr(tnr, "classify_task_nature", lambda *_a: {
        **original(PROMPT, False, "spec_generation"),
        "source": "synthetic_misroute_control"})
    dataset, run, calls, task = _override_run(tmp_path, monkeypatch,
                                              _FIX_PROMPT)
    answer = _answer(task, "debug", "OVERRIDE")
    answer["rationale"] = "Supplied RTL must be repaired."
    answer["prompt_evidence"] = [{
        "excerpt": "Fix the incorrect output inversion in this supplied module",
        "supports": "Repairing supplied RTL is the debug route.",
    }]
    _write_answer(task, answer)
    decision, reasons = bd._validate_ai_route(task, run)
    assert reasons == [] and decision["source"] == "ai_override"
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 1
    assert calls[0][calls[0].index("--entry-step") + 1] == "4"
    assert calls[0][calls[0].index("--exit-step") + 1] == "4"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    assert result["route_receipt"]["input_contract"] == "original"
    assert not result["accepted"]


def test_untyped_legacy_frontdoor_cannot_activate_d1(tmp_path, monkeypatch):
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    prompt = ("Complete a DIE and produce a shippable GDS with a tape-out "
              "precheck for this pulse stretcher.")
    (dataset / "generic_pulse_prompt.txt").write_text(prompt)
    calls = []
    def untyped_runner(argv, *args, **kwargs):
        calls.append(argv)
        project = Path(argv[2])
        report_path = path_layout.report_path(project, "phase1_one_shot.json")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps({"verdict": "PASS"}))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(bd.subprocess, "run", untyped_runner)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    task = _task(run)
    answer = _answer(task, "spec_generation")
    answer["prompt_evidence"] = [{
        "excerpt": "Complete a DIE and produce a shippable GDS with a tape-out precheck",
        "supports": "The request requires structured D1 and physical delivery.",
    }]
    _write_answer(task, answer)
    decision, reasons = bd._validate_ai_route(task, run)
    assert reasons == []
    assert decision["route_receipt"]["input_contract"] == "structured"
    assert "D1" in decision["route_receipt"]["verify_closed_steps"]
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 1
    assert calls[0][calls[0].index("--exit-step") + 1] == "D1"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    assert "no current Phase-1 native result" in result["worker_error"]
    assert not result["accepted"]


def _rewrite_issued_route_task(run: Path, task: dict) -> dict:
    """Co-mutate the mutable worklist and the self-hashed sibling for a probe."""
    body = dict(task)
    body.pop("task_sha256", None)
    body["task_sha256"] = bd._sha256_text(json.dumps(body, sort_keys=True))
    (run / bd._ROUTE_WORKLIST).write_text(json.dumps(body) + "\n")
    (run / "ai_route_tasks" / f"{body['task_sha256']}.json").write_text(
        json.dumps(body, sort_keys=True))
    return body


def test_prompt_delivery_floor_inherits_shippable_gds_and_ic_route(
        tmp_path, monkeypatch):
    prompt = ("Complete a DIE and produce a shippable GDS with a tape-out "
              "precheck for this pulse stretcher.")
    dataset, run, calls, task = _route_response_run(
        tmp_path, monkeypatch, prompt=prompt)
    answer = _answer(task, "spec_generation")
    answer["prompt_evidence"] = [{
        "excerpt": "Complete a DIE and produce a shippable GDS with a tape-out precheck",
        "supports": "The user requests a DIE shippable GDS delivery.",
    }]
    _write_answer(task, answer)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 2
    assert "--route" in calls[0] and calls[0][calls[0].index("--route") + 1] == "ic"
    assert calls[1][calls[1].index("--route") + 1] == "ic"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    receipt = result["route_receipt"]
    assert receipt["delivery_target"] == "shippable_gds"
    assert receipt["input_contract"] == "structured"
    assert receipt["answer_step"] == "37"
    assert receipt["verify_through"] == "38"
    assert "37.5ic" in receipt["verify_closed_steps"]
    assert calls[1][calls[1].index("--exit-step") + 1] == receipt["verify_through"]


@pytest.mark.parametrize("target", ["rtl", "ip_hardmacro"])
def test_prompt_delivery_conflict_refuses_downgrade_or_route_flip(
        tmp_path, monkeypatch, target):
    prompt = ("Complete a DIE and produce a shippable GDS with a tape-out "
              "precheck for this pulse stretcher.")
    dataset, run, calls, task = _route_response_run(
        tmp_path, monkeypatch, prompt=prompt)
    answer = _answer(task, "spec_generation")
    answer["semantic_decision"] = {
        "nature": "spec_generation",
        "delivery_target": target,
        "semantic_payload_sha256": task["semantic_payload_sha256"],
    }
    answer["prompt_evidence"] = [{
        "excerpt": "Complete a DIE and produce a shippable GDS with a tape-out precheck",
        "supports": "The user requests a DIE shippable GDS delivery.",
    }]
    _write_answer(task, answer)
    decision, reasons = bd._validate_ai_route(task, run)
    assert decision is None
    assert any("delivery" in reason.lower() or "route" in reason.lower()
               for reason in reasons), reasons
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []


def test_prompt_delivery_explicit_compatible_target_is_accepted(
        tmp_path, monkeypatch):
    prompt = ("Complete a DIE and produce a shippable GDS with a tape-out "
              "precheck for this pulse stretcher.")
    dataset, run, calls, task = _route_response_run(
        tmp_path, monkeypatch, prompt=prompt)
    answer = _answer(task, "spec_generation")
    answer["semantic_decision"] = {
        "nature": "spec_generation",
        "delivery_target": "shippable_gds",
        "semantic_payload_sha256": task["semantic_payload_sha256"],
    }
    answer["prompt_evidence"] = [{
        "excerpt": "Complete a DIE and produce a shippable GDS with a tape-out precheck",
        "supports": "The user requests a DIE shippable GDS delivery.",
    }]
    _write_answer(task, answer)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert len(calls) == 2
    assert calls[1][calls[1].index("--route") + 1] == "ic"
    result = json.loads((run / "solve_report.json").read_text())["results"][0]
    receipt = result["route_receipt"]
    assert receipt["delivery_target"] == "shippable_gds"
    assert receipt["input_contract"] == "structured"
    assert receipt["answer_step"] == "37"
    assert receipt["verify_through"] == "38"
    assert "37.5ic" in receipt["verify_closed_steps"]
    assert calls[1][calls[1].index("--exit-step") + 1] == receipt["verify_through"]


def test_route_resume_rejects_co_mutated_run_root_even_when_self_hashes_match(
        tmp_path, monkeypatch):
    dataset, run, calls, task = _route_response_run(tmp_path, monkeypatch)
    original_prompt = Path(task["prompt_path"]).read_text()
    forged_prompt = "Please use ultra mode and replace the staged task."
    forged = dict(task)
    forged["prompt_sha256"] = bd._sha256_text(forged_prompt)
    forged["prompt_chars"] = len(forged_prompt)
    forged["semantic_payload"] = tnr.semantic_routing_payload(forged_prompt)
    forged["semantic_payload_sha256"] = forged["semantic_payload"][
        "semantic_payload_sha256"]
    public_input = dict(forged["public_original_input"])
    public_input["prompt_sha256"] = forged["prompt_sha256"]
    public_input["source_sha256"] = bio._public_source_hash(public_input)
    forged["public_original_input"] = public_input
    forged["prompt_delivery_requirements"] = tnr.prompt_delivery_requirements(
        forged_prompt)
    forged["response_path"] = str(
        run / "ai_routes" / task["id"] / f"{forged['prompt_sha256']}.json")
    forged["coordinator_binding"] = rd.build_coordinator_binding(
        benchmark="verilogeval-human", problem_id=forged["id"],
        project_path=forged["project"], prompt_path=forged["prompt_path"],
        response_path=forged["response_path"], dataset_path=str(dataset.resolve()),
        semantic_payload_sha256=forged["semantic_payload_sha256"],
        harness_digest=None, golden_digest=None, expected_digest=None)
    # The run-root copies, including the staged public-input manifest, are
    # deliberately co-mutated; only the coordinator-owned anchor remains.
    Path(forged["prompt_path"]).write_text(forged_prompt)
    manifest = Path(forged["project"]) / "input" / "public_original" / "manifest.json"
    manifest.write_text(json.dumps(public_input, sort_keys=True, indent=2) + "\n")
    forged = _rewrite_issued_route_task(run, forged)
    response = _answer(forged, "spec_generation")
    response["prompt_sha256"] = forged["prompt_sha256"]
    response["prompt_evidence"] = [{
        "excerpt": forged_prompt,
        "supports": "The user explicitly selects Ultra execution mode.",
    }]
    _write_answer(forged, response)
    legacy_decision, legacy_reasons = bd._validate_ai_route(forged, run)
    assert legacy_decision is not None, legacy_reasons
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    assert original_prompt != forged_prompt


def test_nonfinite_author_model_is_rejected_before_route_decision(
        tmp_path, monkeypatch):
    dataset, run, calls, task = _route_response_run(tmp_path, monkeypatch)
    raw = json.dumps(_answer(task, "spec_generation"), separators=(",", ":"))
    raw = raw.replace('"model":"general-review-model"', '"model":NaN')
    _write_raw_answer(task, raw)
    decision, reasons = bd._validate_ai_route(task, run)
    assert decision is None
    assert any("non-finite" in reason.lower() for reason in reasons), reasons
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []


@pytest.mark.parametrize("bench", ["verilogeval-human", "rtllm", "cvdp-open"])
def test_unsigned_rtl_arriving_at_runner_launch_is_not_admitted(tmp_path, monkeypatch, bench):
    prompt = ("Design a combinational inverter named TopModule. Input a and output y "
              "are one bit. Assign y = ~a.")
    if bench == "cvdp-open":
        dataset = tmp_path / "dataset.jsonl"
        dataset.write_text(json.dumps({"id": "neutral", "input": {"prompt": prompt,
                                                                  "context": {}}}) + "\n")
    else:
        dataset = tmp_path / "dataset"
        source = dataset / ("neutral/design_description.txt" if bench == "rtllm"
                            else "neutral_prompt.txt")
        source.parent.mkdir(parents=True)
        source.write_text(prompt + "\n")
    run = tmp_path / "run"
    assert bd.cmd_solve(bench, str(dataset), str(run)) == 2
    task = _task(run)
    answer = _answer(task, "spec_generation", "OVERRIDE")
    answer.update(semantic_decision={"nature": "spec_generation", "delivery_target": "rtl",
                                     "requested_evidence": "lint_validated"},
                  prompt_evidence=[{"excerpt": prompt,
                                    "supports": "The design request is spec_generation."}])
    _write_answer(task, answer)
    output = Path(task["project"]) / "phase2/stage1/rtl/TopModule.v"
    native = bd.subprocess.run
    observed = []

    def launch(argv, **kwargs):
        if len(argv) > 2 and str(argv[1]).endswith("vibe_ic_one_shot_runner.py"):
            assert not output.exists()
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text("module TopModule(input wire a, output wire y); "
                              "assign y = ~a; endmodule\n")
            result = native(argv, **kwargs)
            observed.append(result.returncode)
            return result
        return native(argv, **kwargs)

    monkeypatch.setattr(bd.subprocess, "run", launch)
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    assert observed == [0]
    result, = json.loads((run / "solve_report.json").read_text())["results"]
    assert not result["candidate_ready"] and not result["accepted"]
    assert not bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    assert result["runner_diagnostics"]["reason"].startswith("PROGRAM gates NOT_MEASURED:")


@pytest.mark.parametrize("shape,code", [
    ("directory", "RETAINED_RTL_NOT_REGULAR"),
    ("dangling", "RETAINED_RTL_NOT_REGULAR"),
    ("unreadable", "PROJECT_SNAPSHOT_OPEN_REFUSED"),
])
def test_resume_reports_native_retained_rtl_refusal(tmp_path, capsys, monkeypatch, shape, code):
    """Exercise the real Router through refusal, remediation and accepted export."""
    from test_benchmark_program_first_ai_review import _write_review
    from test_runner_report_generation import _export_human_sample, _human_review
    prompt = ("Design a combinational inverter named TopModule. Input a and output y "
              "are one bit. Assign y = ~a.")
    bench = "verilogeval-human"
    dataset, run = _dataset(tmp_path), tmp_path / "run"
    (dataset / "generic_pulse_prompt.txt").write_text(prompt + "\n")
    assert bd.cmd_solve(bench, str(dataset), str(run)) == 2
    task = _task(run)
    answer = _answer(task, "spec_generation", "OVERRIDE")
    answer.update(semantic_decision={"nature": "spec_generation", "delivery_target": "rtl",
                                     "requested_evidence": "lint_validated"},
                  prompt_evidence=[{"excerpt": prompt,
                                    "supports": "The design request is spec_generation."}])
    _write_answer(task, answer)
    project = Path(task["project"])
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True, exist_ok=True)
    source = b"module TopModule(input a, output y); assign y = ~a; endmodule\n"
    (rtl / "TopModule.v").write_bytes(source)
    bad = rtl / "bad.v"
    if shape == "directory":
        bad.mkdir()
    elif shape == "dangling":
        bad.symlink_to("absent.v")
    else:
        bad = rtl / "nested"
        bad.mkdir()
        (bad / "keep.txt").write_bytes(b"unchanged\n")
        bad.chmod(0)
    try:
        if shape == "unreadable":
            try:
                list(bad.iterdir())
            except PermissionError:
                pass
            else:
                pytest.skip("runner user can enumerate a mode-000 directory")
        assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
        result, = json.loads((run / "solve_report.json").read_text())["results"]
        # A returning worker that publishes no new window must not authorize
        # backup using the previous invocation's retained-RTL result.
        launch = bd.subprocess.run

        def no_publication(argv, **kwargs):
            if len(argv) > 2 and Path(argv[1]).name == "vibe_ic_one_shot_runner.py":
                return SimpleNamespace(returncode=2, stdout="", stderr="")
            return launch(argv, **kwargs)

        with monkeypatch.context() as context:
            context.setattr(bd.subprocess, "run", no_publication)
            assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
        stale, = json.loads((run / "solve_report.json").read_text())["results"]
        assert not bd._read_jsonl(run / bd._BACKUP_WORKLIST)

        # A real remeasurement while still obstructed must also refuse.
        assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
        still_blocked, = json.loads((run / "solve_report.json").read_text())["results"]
        assert not bd._read_jsonl(run / bd._BACKUP_WORKLIST)
        assert (rtl / "TopModule.v").read_bytes() == source
        assert set(rtl.iterdir()) == {rtl / "TopModule.v", bad}
        if shape == "directory":
            assert bad.is_dir() and not list(bad.iterdir())
        elif shape == "dangling":
            assert bad.readlink() == Path("absent.v") and not bad.exists()
        else:
            assert bad.stat().st_mode & 0o777 == 0
    finally:
        if shape == "unreadable":
            bad.chmod(0o700)
    if shape == "unreadable":
        assert (bad / "keep.txt").read_bytes() == b"unchanged\n"

    report = json.loads((project / "reports/flow_engine.json").read_text())
    native, = [n for row in report["steps"] for n in row["native_steps"] if n.get("refusal")]
    assert native["status"] == "NOT_MEASURED" and native["refusal"] == code
    checkpoint, = (run / "solve_checkpoints").glob("*.json")
    worker = json.loads(json.loads(checkpoint.read_text())["outcome"]["result_json"])
    for row in (worker, result, still_blocked):
        diagnostic = row["runner_diagnostics"]
        assert diagnostic["status"] == "NOT_MEASURED"
        assert (diagnostic["refusal"], diagnostic["reason"]) == (code, native["detail"])
        assert not row.get("worker_error")
        assert not any(row[k] for k in ("ok", "candidate_ready", "accepted", "awaiting_ai"))
    assert native["detail"] in capsys.readouterr().out
    assert not bd._read_jsonl(run / bd._BACKUP_WORKLIST)
    assert not bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    with pytest.raises(SystemExit, match="Program First [+] AI Review acceptance BLOCKED"):
        bd.cmd_score(bench, str(run), str(dataset))
    assert not (run / "samples").exists()

    if shape == "directory":
        bad.rmdir()
    elif shape == "dangling":
        bad.unlink()
    # For the unreadable tree only the user chmod above was needed.
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    resumed, = json.loads((run / "solve_report.json").read_text())["results"]
    backup = bd._read_jsonl(run / bd._BACKUP_WORKLIST)
    assert len(backup) == 1, (resumed.get("retained_handoff_recovery"),
                              resumed.get("runner_diagnostics"))
    assert stale["worker_retryable"] is True and not stale["candidate_ready"]
    assert "refusal" not in stale["runner_diagnostics"]
    assert (resumed["runner_invocation"]["invocation_id"]
            != still_blocked["runner_invocation"]["invocation_id"])
    assert resumed["awaiting_ai_backup"] and not resumed["candidate_ready"]
    assert not bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    assert (rtl / "TopModule.v").read_bytes() == source

    authored = source.replace(b"~a", b"(a ^ 1'b1)")
    (rtl / "TopModule.v").write_bytes(authored)
    item, = backup
    Path(item["completion_record_path"]).write_text(json.dumps({
        "schema": "vibeic.benchmark.ai_backup_record.v1",
        "id": item["id"], "task_sha256": item["task_sha256"],
        "prompt_sha256": item["prompt_sha256"],
        "source_sha256": item["public_original_input"]["source_sha256"],
        "output_manifest": bd._backup_output_manifest(project),
        "rtl_sha256": bd._sha256_text(bd._candidate_text(bd._rtl_files(project))),
        "author": {"kind": "AI", "model": "backup-control"}, "oracle_accessed": False,
        "disposition": "CHANGED",
        "rationale": "Implement the prompt's inverter by XOR with one after restoring the workspace.",
    }))
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    review_task, = bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    assert review_task["candidate_origin"] == "AI_BACKUP"
    review = _human_review(review_task)
    challenge = Path(review["verification_test"]["path"])
    text = (challenge.read_text().replace("y !== 1'b0", "y !== 1'bX")
            .replace("y !== 1'b1", "y !== 1'b0").replace("y !== 1'bX", "y !== 1'b1"))
    challenge.write_text(text)
    review["verification_test"].update(
        sha256=bd._sha256_text(text),
        prompt_evidence=[{"excerpt": "Assign y = ~a", "supports": "Check both inverter outputs."}],
        expected_behavior="The output inverts the input.",
        rationale=("The independent challenge evaluates both binary input values and compares "
                   "their outputs with the inversion specified in the visible design prompt."))
    _write_review(review_task, review)
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 0, (run / bd._ACCEPTANCE_REPORT).read_text()
    final, = json.loads((run / "solve_report.json").read_text())["results"]
    assert final["candidate_ready"] is final["accepted"] is True
    _export_human_sample(run, review_task)
    if shape == "unreadable":
        assert (bad / "keep.txt").read_bytes() == b"unchanged\n"


def test_independent_valid_route_progresses_while_other_route_pending(tmp_path, monkeypatch):
    dataset, run = tmp_path / "dataset", tmp_path / "run"
    dataset.mkdir()
    for name in ("first", "second"):
        (dataset / f"{name}_prompt.txt").write_text(PROMPT)
    calls = []
    # Coordinator scheduling control. Native execution is separately exercised
    # with the public runner, without substituting its process or tool reports.
    def run_worker(self, argv, **kwargs):
        calls.append(Path(argv[2]).name)
        return bd._ProcessOutcome(rc=1, error="neutral worker stopped")
    monkeypatch.setattr(bd._RunnerBudget, "run", run_worker)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    first, second = bd._read_jsonl(run / bd._ROUTE_WORKLIST)
    _write_answer(first, _answer(first, first["program_proposal"]["entry_nature"]))
    for pending in ("missing", "malformed", "unsupported"):
        if pending == "malformed":
            _write_raw_answer(second, "{bad JSON")
        elif pending == "unsupported":
            response = _answer(second, second["program_proposal"]["entry_nature"])
            response["semantic_decision"] = {"nature":"spec_generation",
                "requested_evidence":"unsupported_scope", "delivery_target":"rtl"}
            _write_answer(second, response)
        assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
        assert calls == [first["id"]]
        report = json.loads((run / "solve_report.json").read_text())
        assert report["total"] == 2 and report["routing_phase"] == "PENDING"
        assert report["committed_ids"] == [first["id"]]
        assert report["results"][1]["worker_status"] == "ROUTE_PENDING"
        assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == []
        assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == []
        with pytest.raises(SystemExit, match="acceptance status"):
            bd._require_program_first_ai_acceptance(run)
        assert not (run / "samples").exists()
    checkpoint, = (run / "solve_checkpoints").glob("*.json")
    before = checkpoint.read_bytes()
    _write_answer(second, _answer(second, second["program_proposal"]["entry_nature"]))
    bd.cmd_resume("verilogeval-human", str(dataset), str(run))
    assert calls == [first["id"], second["id"]]
    assert checkpoint.read_bytes() == before
    report = json.loads((run / "solve_report.json").read_text())
    assert report["total"] == 2 and report["routing_phase"] == "COMPLETE"
    assert [row["id"] for row in report["results"]] == [first["id"], second["id"]]


def test_changed_committed_route_is_not_reused_or_run(tmp_path, monkeypatch, capsys):
    dataset, run = tmp_path / "dataset", tmp_path / "run"
    dataset.mkdir()
    for name in ("first", "second"):
        (dataset / f"{name}_prompt.txt").write_text(PROMPT)
    calls = []
    def run_worker(self, argv, **kwargs):
        calls.append(Path(argv[2]).name)
        return bd._ProcessOutcome(rc=1, error="neutral worker stopped")
    monkeypatch.setattr(bd._RunnerBudget, "run", run_worker)
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    first, second = bd._read_jsonl(run / bd._ROUTE_WORKLIST)
    response = _answer(first, first["program_proposal"]["entry_nature"])
    _write_answer(first, response)
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    Path(first["response_path"]).unlink()
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert "SOLVE_CHECKPOINT_MISMATCH" in capsys.readouterr().err
    assert calls == [first["id"]]
    response["rationale"] += " Changed after native execution."
    _write_answer(first, response)
    _write_answer(second, _answer(second, second["program_proposal"]["entry_nature"]))
    assert bd.cmd_resume("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == [first["id"]]
    assert json.loads((run / "solve_report.json").read_text())["routing_phase"] == "PENDING"


def test_route_without_model_still_needs_blind_ai(tmp_path, monkeypatch):
    _, run, _, task = _route_response_run(tmp_path, monkeypatch)
    answer = _answer(task, "spec_generation")
    del answer["author"]["model"]
    _write_answer(task, answer)
    decision, reasons = bd._validate_ai_route(task, run)
    assert not reasons
    assert decision["author_model"] == "not disclosed"


def test_confirmation_accepts_short_text_but_not_blank(tmp_path, monkeypatch):
    _, run, _, task = _route_response_run(tmp_path, monkeypatch)
    answer = _answer(task, task["program_proposal"]["entry_nature"])
    answer.pop("prompt_evidence")
    for text in ("\u65b0\u5efa\u6a21\u7d44", "\u3000", 7):
        answer["rationale"] = text
        _write_answer(task, answer)
        decision, reasons = bd._validate_ai_route(task, run)
        if isinstance(text, str) and text.strip():
            assert decision and not reasons
        else:
            assert decision is None and reasons
