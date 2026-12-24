"""Do not confuse a proven authoring emission with complete native acceptance."""
import json
from pathlib import Path

import pytest

import benchmark_dispatch as bd
from flow_engine_evidence import bound_files, rtl_inputs


def _fixture(tmp_path):
    project = tmp_path / "project"
    (project / "input").mkdir(parents=True)
    (project / "input/phase1_prompt.md").write_text("Create a generic combinational buffer.")
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    source = rtl / "buffer.sv"
    source.write_text("module buffer(input wire a, output wire z); assign z=a; endmodule\n")
    owner = project / "reports/orchestrator/phase2_one_shot.json"
    owner.parent.mkdir(parents=True)
    owner.write_text(json.dumps({"steps":[{"name":"rtl_gen","status":"PASS",
                                          "extras":{"deterministic_generator":"generic_test_generator"}}]}))
    raw = project / "reports/author.log"
    raw.write_text("native owner emitted buffer")
    author = {"name":"rtl_authoring","status":"PASS","reports":[str(raw)],
              "gate_evidence":{"rtl":rtl_inputs(project),"reports":bound_files(project,[str(raw)])},
              "native_steps":[{"name":"rtl_output","status":"PASS","ran":True,
                               "source":{"author":{"kind":"PROGRAM","program":"generic_test_generator"},
                                         "record":str(owner)}}]}
    later = {"name":"functional_simulation_and_coverage","status":"NOT_MEASURED",
             "reports":[]}
    report = {"selected_names":[author["name"],later["name"]],"selected":2,
              "run":2,"steps":[author,later]}
    window=project/"reports/flow_engine.json"
    window.write_text(json.dumps(report))
    invocation={"started_ns":0,"project":str(project),
                "native_gate_evidence":bd._native_gate_evidence(project,0)}
    return project,source,owner,raw,window,report,invocation


def test_authoring_attested_without_admitting_unmeasured_later_gate(tmp_path):
    p,_,_,_,_,_,inv = _fixture(tmp_path)
    assert bd._current_program_produced_rtl(p,inv)
    # The complete-window acceptance validator still refuses the missing
    # simulation evidence. No official sample or accepted outcome is emitted.
    task={"project":str(p),"rtl_sha256":inv["native_gate_evidence"]["rtl_sha256"],
          "program_verification":{"runner_invocation":inv}}
    reason=bd._current_native_gate_reason(task,{"phases":{"phase3_verifying":{}}})
    assert reason and "NOT_MEASURED" in reason


@pytest.mark.parametrize("change",["rtl","owner","author_report","reused_author","mismatched_generator","wrong_owner","missing_row_binding"])
def test_native_authoring_refuses_drift_or_unproven_source(tmp_path,change):
    p,source,owner,raw,window,report,inv=_fixture(tmp_path)
    if change=="rtl":source.write_text(source.read_text()+"// modified\n")
    elif change=="owner":owner.write_text(owner.read_text()+" ")
    elif change=="author_report":raw.write_text("modified")
    else:
        row=report["steps"][0];step=row["native_steps"][0]
        if change=="reused_author":step["reused"]=True
        elif change=="mismatched_generator":step["source"]["author"]["program"]="wrong"
        elif change=="wrong_owner":step["source"]["record"]=str(p/"wrong.json")
        elif change=="missing_row_binding":row.pop("gate_evidence")
        window.write_text(json.dumps(report))
        inv["native_gate_evidence"]=bd._native_gate_evidence(p,0)
    assert not bd._current_program_produced_rtl(p,inv)
