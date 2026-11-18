import json

import pytest

import benchmark_dispatch as dispatch
import emit_attestation
import flow_phase_attribution as attribution
from flow_engine_evidence import rtl_inputs


def binding_inputs(root, origin, owner_status="PASS"):
    run = root / "run"
    project = run / "projects/neutral"
    prompt = project / "input/phase1_prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("NeutralWire forwards its four-bit input d to output q.\n")
    rtl = project / "phase2/stage1/rtl/NeutralWire.sv"
    rtl.parent.mkdir(parents=True)
    completion = "module NeutralWire(input [3:0] d, output [3:0] q); assign q = d; endmodule\n"
    rtl.write_text(completion)
    reports = project / "reports"
    reports.mkdir()
    started_ns = rtl.stat().st_mtime_ns
    row_binding = {"gate_evidence": {"rtl": rtl_inputs(project), "reports": {}}, "reports": []}
    (reports / "flow_engine.json").write_text(json.dumps({
        "route": {"entry_step": "2", "verify_through": "2"},
        "selected": 2, "run": 2,
        "selected_names": ["rtl_authoring", "rtl_validation_and_lint"], "steps": [
            {"name": "rtl_authoring", "status": owner_status, **row_binding},
            {"name": "rtl_validation_and_lint", "status": "PASS", **row_binding}]}))
    owner = reports / "orchestrator/phase2_one_shot.json"
    owner.parent.mkdir()
    legacy = [{"name": "rtl_validate", "status": "PASS"}]
    if origin == "PROGRAM":
        legacy.insert(0, {"name": "rtl_gen", "status": "PASS"})
    else:
        history = owner.parent / "rtl_authoring_history/000001.json"
        history.parent.mkdir()
        history.write_text(json.dumps({"steps": [
            {"name": "rtl_gen", "status": "PASS_WITH_WAIVERS"}]}))
    owner.write_text(json.dumps({"steps": legacy}))
    candidate = dispatch._archive_candidate("neutral", project,
        {"ok": True, "completion": completion}, run, origin)
    review = run / "ai_reviews/neutral/review.json"
    task = {"id": "neutral", "project": str(project),
        "prompt_path": str(prompt), "response_path": str(run / "responses/neutral.json"),
        "review_path": str(review), "candidate_snapshot": candidate,
        "candidate_origin": origin, "rtl_sha256": candidate["rtl_sha256"],
        "phase1_provenance": emit_attestation.input_provenance(project, "original"),
        "program_verification": {"actor": "vibe_ic_one_shot_runner", "runner_rc": 0,
            "rtl_gen": "PASS", "runner_invocation": {
                "project": str(project), "rc": 0, "error": None, "started_ns": started_ns,
                "native_gate_evidence": dispatch._native_gate_evidence(project, started_ns),
                "argv": ["python3", "vibe_ic_one_shot_runner.py", str(project),
                         "--rtl-input", "original"]}}}
    report, why = attribution.step_report(project)
    result = {"id": "neutral", "ok": True, "candidate_ready": True,
        "accepted": True, "candidate_origin": origin, "rc": 0, "exit": "2",
        "review_task": str(review),
        "phases": {"phase3_verifying": attribution.phase3_verifying(report, why)}}
    return run, project, task, result


@pytest.mark.parametrize("origin", ["PROGRAM", "AI_BACKUP", "AI_REPAIR"])
def test_export_uses_the_same_current_owner_as_collection(tmp_path, origin):
    run, _, task, result = binding_inputs(tmp_path, origin)
    assert not dispatch._shape_c_task_binding_reasons(task, run, result)


def test_native_owner_failure_still_blocks_export(tmp_path):
    run, _, task, result = binding_inputs(tmp_path, "AI_BACKUP", "FAIL")
    reasons = dispatch._shape_c_task_binding_reasons(task, run, result)
    assert "RTL-owning Program gate did not pass its allowed status" in reasons


def test_retained_authoring_history_cannot_replace_missing_current_result(tmp_path):
    run, project, task, result = binding_inputs(tmp_path, "AI_REPAIR")
    (project / "reports/flow_engine.json").unlink()
    reasons = dispatch._shape_c_task_binding_reasons(task, run, result)
    assert "RTL-owning Program gate did not pass its allowed status" in reasons
