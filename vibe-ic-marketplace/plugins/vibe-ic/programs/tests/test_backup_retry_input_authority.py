"""A failed Program worker retains its row's input authority on AI handoff."""
import json
from pathlib import Path

import benchmark_dispatch as bd
import benchmark_io_adapter as bio
import test_benchmark_program_first_ai_review as fx
import _runtime_pair_fixture as runtime


def test_retry_to_backup_uses_its_route_input_contract(tmp_path, monkeypatch):
    runtime.assume_matching_runtime_pair(monkeypatch)
    run, sibling = fx._canonical_task(tmp_path)
    project = fx._project(tmp_path, problem_id="p2")
    bio._stage_public_original(
        "p2", (project / "input/phase1_prompt.md").read_text(),
        {"dut.v": (project / "phase2/stage1/rtl/dut.v").read_text()}, project)
    got = bio.collect("rtllm", "p2", project)
    task = bd._make_ai_review_task(
        "p2", project, got, fx.ROUTING, 0, run, "PROGRAM",
        program_phases=fx._FUNCTIONAL_PASS)
    route = bd._make_ai_route_task(
        "p2", project, {"public_original_input": task["public_original_input"]},
        fx.ROUTING, run, "rtllm", benchmark="rtllm", dataset_path=Path("/unused"))
    fx._solve_report(run, sibling, extra_routes=[route])
    receipt = fx._issue_pending_route_fixture(run, route)
    solve_path = run / "solve_report.json"
    solve = json.loads(solve_path.read_text())
    solve["results"].append({
        "id": "p2", "ok": False, "candidate_ready": False, "accepted": False,
        "entry": receipt["entry_step"], "evidence": receipt["requested_evidence"],
        "exit": receipt["verify_through"], "delivery_route": "ip",
        "route_receipt": receipt,
        "routing_verdict": {**fx.ROUTING, "route_receipt": receipt},
        "rc": None, "worker_status": "ERROR", "worker_retryable": True,
        "worker_error": "neutral worker failure",
    })
    solve["total"] = 2
    solve_path.write_text(json.dumps(solve))
    fx._write_review(sibling, fx._valid_review(sibling))
    monkeypatch.setattr(bd._RunnerBudget, "run", lambda *a, **k:
                        bd._ProcessOutcome(rc=1, error=None))
    monkeypatch.setattr(bd, "_runner_diagnostics", lambda *a, **k: None)
    monkeypatch.setattr(bd, "_collect_runner_result", lambda *a, **k:
                        {"ok": False, "reason": "neutral producer WAIVE"})
    original_waive = bd._rtl_gen_waive
    monkeypatch.setattr(bd, "_rtl_gen_waive", lambda path:
                        {"fallback_skill": "spec-to-rtl", "detail": "neutral WAIVE"}
                        if Path(path) == project else original_waive(path))
    handoffs = []
    monkeypatch.setattr(bd, "_make_ai_backup_task", lambda *a, **k:
                        handoffs.append(k) or {"id": a[0]})

    assert bd.cmd_resume("rtllm", "/unused", str(run)) == 2
    assert len(handoffs) == 1
    assert handoffs[0]["input_authority"] == receipt["input_contract"] == "original"
