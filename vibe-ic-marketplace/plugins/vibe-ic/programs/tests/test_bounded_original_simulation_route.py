import json
from pathlib import Path

import benchmark_dispatch as dispatch
import benchmark_io_adapter as adapter


SOURCE = """module RouteLogic(input [3:0] d, input en, output logic [3:0] q);
always @* begin
    if (en) q = ~d;
    else q = d;
end
endmodule
"""


def admitted_request(directory, evidence="behaviour"):
    run = directory / "run"
    project = run / "projects" / "logic"
    (project / "input").mkdir(parents=True)
    request = ("Check the provided RTL against q = en ? ~d : d. Only RTL and its "
               "functional simulation are required.\n" if evidence == "behaviour" else
               "Prove the provided RTL has q = en ? ~d : d for all inputs. Only RTL "
               "and a formal proof are required.\n")
    prompt = request + SOURCE
    (project / "input/phase1_prompt.md").write_text(prompt)
    source = adapter._stage_public_original("logic", prompt, {}, project)
    task = dispatch._make_ai_route_task("logic", project,
        {"public_original_input": source, "prompt_chars": len(prompt)},
        {"nature": "debug", "entry_nature": "debug", "source": "provided_rtl",
         "needs_ai_parse": False}, run, "agentic", "neutral", directory / "input")
    dispatch._publish_route_input_anchor(run, dispatch._route_input_anchor(
        "neutral", "agentic", directory / "input", [task]))
    response = {"schema": "vibeic.task_route_review.v1", "id": task["id"],
        "task_sha256": task["task_sha256"], "prompt_sha256": task["prompt_sha256"],
        "source_sha256": source["source_sha256"],
        "routing_contract_sha256": task["routing_contract_sha256"],
        "author": {"kind": "AI", "model": "source-contract-test"},
        "blind": {"oracle_accessed": False}, "disposition": "CONFIRM",
        "ai_nature": "debug", "rationale": "The supplied RTL is inspected through the requested functional evidence.",
        "prompt_evidence": [{"excerpt": request.strip(),
            "supports": "The debug request specifies the source behavior and delivery boundary."}],
        "semantic_decision": {"nature": "debug", "requested_evidence": evidence,
            "delivery_target": "rtl", "semantic_payload_sha256": task["semantic_payload_sha256"]}}
    path = Path(task["response_path"]); path.parent.mkdir(parents=True)
    path.write_text(json.dumps(response))
    decision, reasons = dispatch._validate_ai_route(task, run)
    assert not reasons, reasons
    receipt = decision["route_receipt"]
    dispatch._publish_current_receipt(project, "route_decision", receipt,
        digest_field="receipt_sha256", run_id="source-contract-test")
    dispatch._seal_route_admission(run, task, decision)
    result = {"route_receipt": receipt, "entry": receipt["entry_step"],
        "exit": receipt["verify_through"], "delivery_route": decision["delivery_route"]}
    state = dispatch._validated_route_reentry_state(bench="neutral", dataset=None,
        fmt=None, run_p=run, pid="logic", result=result, route_worklist=[task],
        allow_d1_only=False, supplied_rtl=True)
    return project, receipt, state


def test_bounded_simulation_reenters_native_tools_without_documents(tmp_path):
    _, receipt, state = admitted_request(tmp_path)
    assert state["status"] == "ACTIVE", state
    assert receipt["input_contract"] == "original"
    assert "D1" not in receipt["verify_closed_steps"]
    assert state["effective_entry"] == "2"
    assert state["exit_step"] == "4"


def test_deeper_proof_keeps_structured_document_requirement(tmp_path):
    _, receipt, state = admitted_request(tmp_path, "proof")
    assert receipt["input_contract"] == "structured"
    assert "D1" in receipt["verify_closed_steps"]
    assert state["status"] == "REFUSED"
    assert state["reason"] == "Phase-1 native result: NOT_MEASURED"
