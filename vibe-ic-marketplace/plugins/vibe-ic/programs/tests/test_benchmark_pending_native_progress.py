"""Opt-in real native-runner control of independent route scheduling."""
import json
import os
from pathlib import Path
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import benchmark_dispatch as bd


@pytest.mark.skipif(not os.environ.get("VIBEIC_TEST_PARTIAL_ROUTE_NATIVE"),
                    reason="requires own approved pinned-image container and serial native resources")
def test_pending_routes_do_not_repeat_completed_native_work(tmp_path):
    assert os.environ.get("VIBEIC_EDA_CONTAINER")
    dataset, run = tmp_path / "dataset", tmp_path / "run"
    dataset.mkdir()
    for name, op in (("and_unit", "&"), ("or_unit", "|")):
        folder = dataset / name
        folder.mkdir()
        (folder / "design_description.txt").write_text(
            f"Deliver complete Verilog RTL for the following module. "
            f"Preserve the exact supplied logic and interface.\n"
            f"module {name}(input a, input b, output y);\n"
            f"assign y = a {op} b;\nendmodule\n")
    def resume():
        return bd.cmd_resume("rtllm", str(dataset), str(run),
                             jobs=1, heavy_jobs=1, worker_threads=2)
    def answer(task):
        response = {"schema": bd._AI_ROUTE_SCHEMA, "id": task["id"],
            "task_sha256": task["task_sha256"], "prompt_sha256": task["prompt_sha256"],
            "source_sha256": task["public_original_input"]["source_sha256"],
            "routing_contract_sha256": task["routing_contract_sha256"],
            "author": {"kind":"AI","model":"neutral integration fixture"},
            "blind": {"oracle_accessed":False}, "disposition":"CONFIRM",
            "ai_nature":task["program_proposal"]["entry_nature"],
            "rationale":"The neutral source requests delivery of its complete stated module.",
            "prompt_evidence":[{"excerpt":"Deliver complete Verilog RTL for the following module.",
                                "supports":"Complete source-bound RTL is requested."}],
            "semantic_decision":{"nature":task["program_proposal"]["entry_nature"],
                "requested_evidence":"lint_validated","delivery_target":"rtl",
                "semantic_payload_sha256":task["semantic_payload_sha256"]}}
        path=Path(task["response_path"]); path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(response))
    assert bd.cmd_solve("rtllm",str(dataset),str(run),jobs=1,
                        heavy_jobs=1,worker_threads=2)==2
    first, second=bd._read_jsonl(run/bd._ROUTE_WORKLIST)
    answer(first)
    assert resume()==2
    report=json.loads((run/"solve_report.json").read_text())
    assert report["total"]==2 and report["routing_phase"]=="PENDING"
    assert report["committed_ids"]==[first["id"]]
    assert report["results"][1]["worker_status"]=="ROUTE_PENDING"
    invocation=report["results"][0]["runner_invocation"]
    native_report=Path(first["project"])/"reports/flow_engine.json"
    # Require real execution, not mocked fixture receipts. Do not demand a
    # successful design if Program First legitimately requests an AI backup.
    assert invocation and invocation["status"]=="COMPLETED", report
    assert native_report.is_file(), report
    native_before=native_report.read_bytes()
    invocation_before=Path(invocation["record_path"]).read_bytes()
    assert not (Path(second["project"])/"reports/flow_engine.json").exists()
    assert resume()==2
    assert native_report.read_bytes()==native_before
    checkpoint,=(run/"solve_checkpoints").glob("*.json")
    checkpoint_before=checkpoint.read_bytes()
    answer(second)
    resume()
    report=json.loads((run/"solve_report.json").read_text())
    assert report["total"]==2 and report["routing_phase"]=="COMPLETE"
    assert report["results"][0]["runner_invocation"]["invocation_id"]==invocation["invocation_id"]
    assert checkpoint.read_bytes()==checkpoint_before
    assert native_report.read_bytes()==native_before
    assert Path(invocation["record_path"]).read_bytes()==invocation_before
    assert (Path(second["project"])/"reports/flow_engine.json").is_file()
    assert report["results"][1]["runner_invocation"]["status"]=="COMPLETED"
    assert not (run/"samples").exists()
