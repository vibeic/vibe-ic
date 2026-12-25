"""A native, neutral mixed-route cohort can review frozen candidates early."""
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmark_dispatch as bd
from test_ai_first_route_handoff import _answer, _write_answer, _write_raw_answer
from test_benchmark_program_first_ai_review import _write_review


@pytest.mark.skipif(not os.environ.get("VIBEIC_EDA_CONTAINER"), reason="requires native EDA container")
def test_pending_route_keeps_exact_native_review_and_checkpoint(tmp_path):
    dataset = tmp_path / "dataset"
    run = tmp_path / "run"
    dataset.mkdir()
    prompt = ("Implement a module named TopModule. All ports are one bit.\n"
              " - input clk\n - input d\n - output q\n"
              "Implement a single D flip-flop. The sequential logic triggers on the positive edge of the clock.")
    for name in ("first", "second"):
        (dataset / f"{name}_prompt.txt").write_text(prompt + "\n")
    bench = "verilogeval-human"
    assert bd.cmd_solve(bench, str(dataset), str(run)) == 2
    first, second = bd._read_jsonl(run / bd._ROUTE_WORKLIST)
    def route(row):
        answer = _answer(row, "spec_generation", "OVERRIDE")
        answer.update(semantic_decision={"nature":"spec_generation", "delivery_target":"rtl",
                                         "requested_evidence":"lint_validated"},
                      prompt_evidence=[{"excerpt":prompt, "supports":"This is spec_generation."}])
        _write_answer(row, answer)
    def independent_review(task):
        challenge = Path(task["challenge_path"])
        challenge.parent.mkdir(parents=True, exist_ok=True)
        evidence = {"excerpt":"The sequential logic triggers on the positive edge of the clock.",
                    "supports":"Sample each data value at a rising edge and retain q until the next rising edge."}
        source = """module vibeic_ai_challenge_tb;
reg clk=0, d=0; wire q;
TopModule candidate(.clk(clk),.d(d),.q(q));
initial begin
  #1; clk=1; #1; if(q!==0) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1,"zero was not sampled"); end
  d=1; #1; if(q!==0) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1,"changed before edge"); end
  clk=0; #1; if(q!==0) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1,"changed on falling edge"); end
  clk=1; #1; if(q!==1) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1,"one was not sampled"); end
  d=0; #1; if(q!==1) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1,"changed before edge"); end
  clk=0; #1; if(q!==1) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1,"changed on falling edge"); end
  $display("VIBEIC_AI_CHALLENGE=PASS"); $finish;
end
endmodule
"""
        challenge.write_text(source)
        return {"schema":bd._AI_REVIEW_SCHEMA,"id":task["id"],
                "prompt_sha256":task["prompt_sha256"], "rtl_sha256":task["rtl_sha256"],
                "source_sha256":task["public_original_input"]["source_sha256"],
                "reviewer":{"kind":"AI","model":"neutral-control-review"},
                "blind":{"oracle_accessed":False},
                "routing":{"verdict":"AGREE","ai_nature":"spec_generation"},
                "semantic_review":{"verdict":"PASS","findings":[],
                                   "rationale":"The candidate samples the input at each positive edge and holds the sampled data.",
                                   "prompt_evidence":[evidence]},
                "verification_test":{"schema":bd._CHALLENGE_SCHEMA,"path":str(challenge),
                    "sha256":bd._sha256_text(source),"top_module":"vibeic_ai_challenge_tb",
                    "prompt_evidence":[evidence],"expected_behavior":"A D flip-flop samples both input values on positive clock edges and holds between them.",
                    "rationale":"Both binary input values are sampled at a positive edge and the challenge independently checks stability before the next rising edge."}}
    route(first)
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    report = json.loads((run / "solve_report.json").read_text())
    row = report["results"][0]
    assert row["candidate_ready"] is True, row
    checkpoint, = (run / "solve_checkpoints").glob("*.json")
    saved = checkpoint.read_bytes()
    task, = bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    assert task == json.loads(json.loads(saved)["outcome"]["review_task_json"])
    assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == []
    # The independent reviewer works only in the exact issued paths outside
    # the checkpoint's project tree. No acceptance may occur yet.
    review = independent_review(task)
    _write_review(task, review)
    review_path, challenge = Path(task["review_path"]), Path(task["challenge_path"])
    review_bytes, challenge_bytes = review_path.read_bytes(), challenge.read_bytes()
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == [task]
    assert checkpoint.read_bytes() == saved
    assert review_path.read_bytes() == review_bytes and challenge.read_bytes() == challenge_bytes
    with pytest.raises(SystemExit, match="acceptance status"):
        bd._require_program_first_ai_acceptance(run)
    assert not (run / "samples").exists()
    assert not Path(task["response_path"]).exists()
    # Still no early verification/export; when the second legitimate route
    # arrives, the ordinary complete-routing branch issues the same task.
    route(second)
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    ready = bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    assert task in ready and len(ready) == 2
    assert checkpoint.read_bytes() == saved
    assert review_path.read_bytes() == review_bytes and challenge.read_bytes() == challenge_bytes
    second_task = next(t for t in ready if t != task)
    second_review = independent_review(second_task)
    _write_review(second_task, second_review)
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 0
    bd._require_program_first_ai_acceptance(run)
    assert json.loads((run / bd._ACCEPTANCE_REPORT).read_text())["accepted"] == 2


def test_pending_route_issues_only_immutable_reviews(tmp_path, monkeypatch):
    """Exercise the actual coordinator/checkpoint map; worker outputs are fixtures."""
    from _runtime_pair_fixture import assume_matching_runtime_pair
    assume_matching_runtime_pair(monkeypatch)
    dataset, run = tmp_path / "dataset", tmp_path / "run"
    dataset.mkdir()
    from test_ai_first_route_handoff import PROMPT
    for name in ("a_review", "b_reference", "c_backup", "d_pending"):
        (dataset / f"{name}_prompt.txt").write_text(PROMPT)
    bench = "verilogeval-human"
    assert bd.cmd_solve(bench, str(dataset), str(run)) == 2
    first, ref, backup, pending = bd._read_jsonl(run / bd._ROUTE_WORKLIST)
    original = bd._checkpointed_solve_map
    calls = []
    def neutral_map(rows, worker, jobs, **kwargs):
        def neutral_worker(row):
            idx, problem = row
            pid = problem["id"]
            calls.append(pid)
            task = {"id": pid, "review_path": str(run / "ai_reviews" / pid / "r.json"),
                    "challenge_path": str(run / "ai_verification_challenges" / pid / "c.sv")}
            if pid == ref["id"]:
                task["reference_model_handoff"] = {"artifact_path": "inside_project"}
            result = {"id":pid,"accepted":False,"ok":True,"awaiting_ai":True}
            return bd._SolveWorkerOutcome(idx, pid, json.dumps(result),
                json.dumps(task) if pid in (first["id"], ref["id"]) else None,
                json.dumps({"id":pid,"write_rtl_to":"inside_project"}) if pid == backup["id"] else None,
                "neutral worker fixture")
        return original(rows, neutral_worker, jobs, **kwargs)
    monkeypatch.setattr(bd, "_checkpointed_solve_map", neutral_map)
    for row in (first, ref, backup):
        _write_answer(row, _answer(row, row["program_proposal"]["entry_nature"]))
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    task, = bd._read_jsonl(run / bd._REVIEW_WORKLIST)
    assert task["id"] == first["id"]
    assert bd._read_jsonl(run / bd._BACKUP_WORKLIST) == []
    saved = {p:p.read_bytes() for p in (run/"solve_checkpoints").glob("*.json")}
    assert len(saved)==3
    review_path = Path(task["review_path"])
    review_path.parent.mkdir(parents=True)
    review_path.write_text("existing independent review fixture")
    _write_raw_answer(pending, "{malformed")
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == [task]
    assert {p:p.read_bytes() for p in saved} == saved
    assert len(calls)==3
    assert review_path.read_text()=="existing independent review fixture"
    with pytest.raises(SystemExit, match="acceptance status"):
        bd._require_program_first_ai_acceptance(run)
    assert not (run/"samples").exists()
    # A changed admitted route cannot consume a stale early review.
    changed = _answer(first, first["program_proposal"]["entry_nature"])
    changed["rationale"] += " A changed decision is not the admitted checkpoint."
    _write_answer(first, changed)
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    assert len(calls)==3 and {p:p.read_bytes() for p in saved} == saved
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == []
    assert review_path.read_text()=="existing independent review fixture"
    with pytest.raises(SystemExit, match="acceptance status"):
        bd._require_program_first_ai_acceptance(run)
    # Restore exact route, then ordinary completion publishes all exact work.
    _write_answer(first, _answer(first, first["program_proposal"]["entry_nature"]))
    _write_answer(pending, _answer(pending, pending["program_proposal"]["entry_nature"]))
    assert bd.cmd_resume(bench, str(dataset), str(run)) == 2
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST)[0] == task
    assert len(bd._read_jsonl(run / bd._REVIEW_WORKLIST))==2
    assert len(bd._read_jsonl(run / bd._BACKUP_WORKLIST))==1
    assert {p:p.read_bytes() for p in saved} == saved


@pytest.mark.parametrize("operation", ["review_correction", "program_regate", "program_retry"])
def test_pending_route_refuses_mutating_mode_before_touching_early_review(tmp_path, capsys, operation):
    """A valid existing correction cannot erase a checkpointed review lineage."""
    from test_ai_review_correction import _clarification_case
    run, task, request, _, _ = _clarification_case(tmp_path, supplemental=True)
    solve_path = run / "solve_report.json"
    solve = json.loads(solve_path.read_text())
    solve["routing_phase"] = "PENDING"
    bd._atomic_write_json(solve_path, solve)
    # Lock metadata is diagnostic; seed the same public resume owner so that
    # every run-root byte and directory can be compared without excluding it.
    with bd._run_root_coordinator_lock(run, "resume"):
        pass
    def tree():
        return {p.relative_to(run).as_posix(): p.read_bytes() if p.is_file() else None
                for p in run.rglob("*")}
    original = tree()
    kwargs = {operation: str(request)}
    assert bd.cmd_resume("rtllm", "/unused", str(run), **kwargs) == 2
    outcome = capsys.readouterr()
    token = bd._CORRECTION_REFUSED if operation == "review_correction" else bd._REGATE_REFUSED
    assert f"{token}: routing remains PENDING" in outcome.err
    assert "APPLIED" not in outcome.out
    assert tree() == original
    assert not (run / "review_corrections").exists()
    assert not (run / "program_regates").exists()
    assert bd._read_jsonl(run / bd._REVIEW_WORKLIST) == [task]
    if operation == "review_correction":
        # Exactly the same valid request becomes available through the
        # unchanged ordinary correction once routing owns the full worklist.
        solve["routing_phase"] = "COMPLETE"
        bd._atomic_write_json(solve_path, solve)
        assert bd.cmd_resume("rtllm", "/unused", str(run), **kwargs) == 2
        current, = bd._read_jsonl(run / bd._REVIEW_WORKLIST)
        assert current["review_path"] != task["review_path"]
        assert current["candidate_snapshot"] == task["candidate_snapshot"]
        assert Path(current["review_correction"]["archive_path"]).is_dir()
        assert not Path(current["response_path"]).exists()
