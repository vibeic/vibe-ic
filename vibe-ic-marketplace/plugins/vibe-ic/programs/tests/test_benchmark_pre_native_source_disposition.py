"""Neutral source-only route disposition; synthetic protocol fixture, not AI adjudication."""
import copy
import json
import sys
from pathlib import Path
import pytest
import test_benchmark_program_first_ai_review as f

bd = f.bd
PROMPT = ("Design module dut with input a and output y. "
          "When a is zero, y must be zero. "
          "When a is zero, y must be one.\n")

def _proof(h):
    return {
      "disposition":"UNRESOLVABLE_SOURCE_CONTRADICTION",
      "contradiction":{"schema":"vibeic.spec_clarification.v1","source_sha256":[h],
         "requests":[{"source_sha256":h,
          "excerpt":"When a is zero, y must be zero.",
          "missing_information":"No precedence is stated between mandatory output requirements.",
          "question":"Which mutually exclusive binary value is required at input a=0?",
          "readings":[{"source_sha256":h,"excerpt":"When a is zero, y must be zero.",
                       "supports":"y=0 for a=0"},
                      {"source_sha256":h,"excerpt":"When a is zero, y must be one.",
                       "supports":"y=1 for a=0"}]}]},
      "mutual_exclusion_proof":"The identical input condition requires simultaneously different definite binary values.",
      "industry_convention_analysis":"The usual single-valued combinational output cannot satisfy both mandatory clauses; neither overrides the other.",
      "recognized_convention_can_resolve":False,
      "all_source_compatible_readings_ruled_out":True}


UNDERDETERMINED_PROMPT = (
    "Design module dut with one-bit inputs a and b and one-bit outputs p and q. "
    "Exactly one output reports equality of the inputs; the other reports inequality. "
    "The externally observed pins p and q are distinct.\n")

SOURCE_CASES = [
    ("SOURCE_CONTRADICTION", PROMPT),
    ("SOURCE_UNDERDETERMINATION", UNDERDETERMINED_PROMPT),
]


def _underdetermined_finding(h):
    quote = "Exactly one output reports equality of the inputs; the other reports inequality."
    return {"schema":"vibeic.spec_clarification.v1", "source_sha256":[h],
            "requests":[{"source_sha256":h, "excerpt":quote,
                         "missing_information":"The source never maps each reported relation to its physical pin.",
                         "question":"Which distinct output pin reports equality?",
                         "readings":[{"source_sha256":h, "excerpt":quote,
                                      "supports":"p reports equality and q inequality; p=1, q=0 at a=b"},
                                     {"source_sha256":h, "excerpt":quote,
                                      "supports":"q reports equality and p inequality; p=0, q=1 at a=b"}]}]}


def _confirm_neutral_source(run,data,bench,pid,capsys,disposition="SOURCE_CONTRADICTION"):
    task=next(t for t in bd._read_jsonl(run/bd._ROUTE_WORKLIST) if t["id"]==pid)
    response={"schema":bd._AI_ROUTE_SCHEMA,"id":pid,"task_sha256":task["task_sha256"],
              "prompt_sha256":task["prompt_sha256"],
              "source_sha256":task["public_original_input"]["source_sha256"],
              "routing_contract_sha256":task["routing_contract_sha256"],
              "disposition":disposition,"author":{"kind":"AI","model":"neutral-independent-reviewer"},
              "blind":{"oracle_accessed":False},
              "rationale":"Two mandatory clauses impose incompatible definite output values for identical input; no accepted industry convention overrides either mandatory requirement.",
              "spec_clarification":_proof(task["prompt_sha256"])["contradiction"]}
    if disposition == "SOURCE_UNDERDETERMINATION":
        response["rationale"] = ("Both pin assignments individually meet every source clause, but they yield "
                                 "different externally observed p/q values for equal inputs. No pin naming "
                                 "convention or controlling source clause selects the assignment.")
        response["spec_clarification"] = _underdetermined_finding(task["prompt_sha256"])
    path=Path(task["response_path"])
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(response))
    return task,response

@pytest.mark.parametrize("bench",["rtllm","verilogeval-human"])
@pytest.mark.parametrize("disposition,source_text", SOURCE_CASES)
def test_all_terminal_native_scorer_entry_full_zero_over_two(disposition,source_text,tmp_path,monkeypatch,capsys,bench):
    data=tmp_path/"data";run=tmp_path/"run"
    for pid in ("p1","p2"):
        path=(data/pid/"design_description.txt" if bench=="rtllm" else data/f"{pid}_prompt.txt")
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(source_text)
    assert bd.cmd_solve(bench,str(data),str(run))==2
    for pid in ("p1","p2"):
        _confirm_neutral_source(run,data,bench,pid,capsys,disposition)
    monkeypatch.setattr(bd._RunnerBudget,"run",lambda *a,**kw:pytest.fail("all-terminal native worker"))
    assert bd.cmd_resume(bench,str(data),str(run))==2
    assert bd.cmd_resume(bench,str(data),str(run))==0
    # Run original scorer process, not a stub: fixture has no RTL and no
    # hidden TB or golden oracle, so its actual missing-sample path is measured.
    with pytest.raises(SystemExit) as ended:
        bd.cmd_score(bench,str(run),str(data))
    assert ended.value.code==0
    report=json.loads((run/"solve_report.json").read_text())
    assert {r["completeness"] for r in report["results"]} == {disposition}
    assert all(not r["accepted"] for r in report["results"])
    score=json.loads((run/"pass_at_1.json").read_text())
    assert score["total"]==2 and score["passed"]==0
    assert score["pass_at_1_pct_no_skip_excluded"]==0
    assert score["no_sample_count"]==2
    assert [(r["verdict"],r["reason"]) for r in score["results"]]==[("FAIL","no_sample")]*2
    assert not list((run/"samples").iterdir())


@pytest.mark.parametrize("disposition,source_text", SOURCE_CASES)
def test_shape_b_exact_nested_original_scorer_paths(disposition,source_text,tmp_path,monkeypatch,capsys):
    data=tmp_path/"data";run=tmp_path/"run"
    for pid in ("p1","p2"):
        path=data/"nested"/pid/"design_description.txt"
        path.parent.mkdir(parents=True)
        path.write_text(source_text)
    assert bd.cmd_solve("rtllm",str(data),str(run))==2
    for pid in ("p1","p2"):
        _confirm_neutral_source(run,data,"rtllm",pid,capsys,disposition)
    monkeypatch.setattr(bd._RunnerBudget,"run",lambda *a,**kw:pytest.fail("terminal native worker"))
    assert bd.cmd_resume("rtllm",str(data),str(run))==2
    assert bd.cmd_resume("rtllm",str(data),str(run))==0
    # The coordinator supplies the original ordinary scorer input list.
    # Its read-only mount is the existing host boundary, not a new layer.
    (run/"problems.list").write_text("nested/p1\nnested/p2\n")
    with pytest.raises(SystemExit) as done:
        bd.cmd_score("rtllm",str(run),str(data))
    assert done.value.code==0
    report=json.loads((run/"solve_report.json").read_text())
    assert {r["completeness"] for r in report["results"]} == {disposition}
    assert all(not r["accepted"] for r in report["results"])
    score=json.loads((run/"pass_at_1.json").read_text())
    assert score["total"]==2 and score["passed"]==0
    assert [(r["design"],r["verdict"],r["reason"]) for r in score["results"]]==[
        ("nested/p1","FAIL","no_sample"),("nested/p2","FAIL","no_sample")]


@pytest.mark.parametrize("bench",["rtllm","verilogeval-human"])
@pytest.mark.parametrize("failure",["pending","normal_native_error"])
@pytest.mark.parametrize("disposition,source_text", SOURCE_CASES)
def test_mixed_normal_case_is_not_hidden(disposition,source_text,tmp_path,monkeypatch,capsys,bench,failure):
    data=tmp_path/"data";run=tmp_path/"run"
    for pid,text in [("p1",source_text),("p2","Design module dut: output y equals input a.")]:
        path=(data/pid/"design_description.txt" if bench=="rtllm" else data/f"{pid}_prompt.txt")
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text)
    assert bd.cmd_solve(bench,str(data),str(run))==2
    _confirm_neutral_source(run,data,bench,"p1",capsys,disposition)
    if failure=="pending":
        monkeypatch.setattr(bd._RunnerBudget,"run",lambda *a,**kw:pytest.fail("pending normal worker"))
        assert bd.cmd_resume(bench,str(data),str(run))==2
    else:
        other=bd._read_jsonl(run/bd._ROUTE_WORKLIST)[1]
        from test_ai_first_route_handoff import _answer,_write_answer
        answer=_answer(other,"spec_generation",disposition="OVERRIDE")
        answer["semantic_decision"]={"nature":"spec_generation","requested_evidence":"lint_validated","delivery_target":"rtl"}
        answer["prompt_evidence"]=[{"excerpt":"Design module dut: output y equals input a.","supports":"This is a spec_generation request."}]
        _write_answer(other,answer)
        attempted=[]
        def fail(_self,argv,**kw):
            attempted.append(argv)
            assert Path(argv[2]).name=="p2"
            return bd._ProcessOutcome(rc=2,error="neutral native tool failure")
        monkeypatch.setattr(bd._RunnerBudget,"run",fail)
        bd.cmd_resume(bench,str(data),str(run))
        assert attempted
        assert bd.cmd_resume(bench,str(data),str(run))==2
    assert json.loads((run/bd._ACCEPTANCE_REPORT).read_text())["status"]=="PENDING"
    with pytest.raises(SystemExit,match="acceptance BLOCKED"):
        bd._require_program_first_ai_acceptance(run)


@pytest.mark.parametrize("failure",["ordinary_clarification","bad_source","missing_finding","duplicate_readings","duplicate_metadata","duplicate_whitespace","duplicate_excerpt","native_started","candidate_exists"])
@pytest.mark.parametrize("disposition,source_text", SOURCE_CASES)
def test_terminal_source_refuses_unproved_or_started_work(disposition,source_text,tmp_path,monkeypatch,capsys,failure):
    data=tmp_path/"data";run=tmp_path/"run";path=data/"p1"/"design_description.txt"
    path.parent.mkdir(parents=True);path.write_text(source_text)
    assert bd.cmd_solve("rtllm",str(data),str(run))==2
    task,response=_confirm_neutral_source(run,data,"rtllm","p1",capsys,disposition)
    if failure=="ordinary_clarification":
        response["disposition"]="NEEDS_CLARIFICATION"
    elif failure=="bad_source":
        response["spec_clarification"]["source_sha256"]=["0"*64]
    elif failure=="missing_finding":
        del response["spec_clarification"]
    elif failure.startswith("duplicate_"):
        request=response["spec_clarification"]["requests"][0]
        request["readings"][1]=copy.deepcopy(request["readings"][0])
        if failure == "duplicate_metadata":
            request["readings"][1]["extra"] = "Different dictionary metadata"
        elif failure == "duplicate_whitespace":
            claim = request["readings"][0]["supports"]
            request["readings"][1]["supports"] = "  " + claim.replace(" ", "  \n ")
        elif failure == "duplicate_excerpt":
            request["readings"][1]["excerpt"] = "Design module dut"

    elif failure=="native_started":
        admit=bd._route_admission_path(run,task)
        admit.parent.mkdir();admit.write_text("{}")
    elif failure=="candidate_exists":
        candidate=Path(task["project"])/"phase2"
        candidate.mkdir()
    Path(task["response_path"]).write_text(json.dumps(response))
    monkeypatch.setattr(bd._RunnerBudget,"run",lambda *a,**kw:pytest.fail("unproved or started source worker"))
    assert bd.cmd_resume("rtllm",str(data),str(run))==2
    assert json.loads((run/bd._ACCEPTANCE_REPORT).read_text())["status"]=="PENDING"


@pytest.mark.parametrize("bench,alias_collision", [
    ("rtllm",False), ("verilogeval-human",False), ("rtllm",True)])
@pytest.mark.parametrize("disposition,source_text", SOURCE_CASES)
def test_mixed_source_failure_and_existing_normal_review_export(disposition,source_text,tmp_path,capsys,bench,alias_collision):
    """Existing neutral Program report fixture; actual reviewed RTL compile and native scorer."""
    from test_issue1903_shape_c_accepted_export_control import _fixture,_require_standalone_compiler
    _require_standalone_compiler()
    data=tmp_path/"dataset";run=tmp_path/"run"
    normal="Prob900_neutral"
    normal_prompt="Implement a module named TopModule with input logic a and output logic y. Assign y to a.\n"
    source_prompt=source_text+(f"Module name: {normal}\n" if alias_collision else "")
    for pid,text in [("p1",source_prompt),(normal,normal_prompt)]:
        path=(data/pid/"design_description.txt" if bench=="rtllm" else data/f"{pid}_prompt.txt")
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text)
    assert bd.cmd_solve(bench,str(data),str(run))==2
    stage=json.loads((run/"solve_report.json").read_text())
    task,_=_confirm_neutral_source(run,data,bench,"p1",capsys,disposition)
    decision,reasons=bd._validate_ai_route(task,run,benchmark=bench,dataset=data)
    assert decision,reasons
    # Existing normal review/emit control supplies a synthetic Program report
    # and prompt-generated functional challenge; native simulators are real.
    _,_,rtl=_fixture(tmp_path)
    ordinary=json.loads((run/"solve_report.json").read_text())["results"][0]
    normal_task=bd._read_jsonl(run/bd._REVIEW_WORKLIST)[0]
    staged_normal=next(t for t in bd._read_jsonl(run/bd._ROUTE_WORKLIST) if t["id"]==normal)
    normal_task["public_original_input"]=staged_normal["public_original_input"]
    bd._write_jsonl(run/bd._REVIEW_WORKLIST,[normal_task])
    review_path=Path(normal_task["review_path"])
    normal_review=json.loads(review_path.read_text())
    normal_review["source_sha256"]=staged_normal["public_original_input"]["source_sha256"]
    review_path.write_text(json.dumps(normal_review))
    response=Path(normal_task["response_path"])
    response.write_text(json.dumps({"completion":rtl}))
    if bench=="rtllm":
        tb=data/normal/"testbench.v"
        report="Your Design Passed"
    else:
        tb=data/f"{normal}_test.sv"
        (data/f"{normal}_ref.sv").write_text("module RefModule(input a, output y); assign y=a; endmodule\n")
        report="Mismatches: 0 in 2 samples"
    tb.write_text(f'module tb; reg a; wire y; TopModule dut(a,y); initial begin a=0; #1; if(y!==a) $fatal(1); a=1; #1; if(y!==a) $fatal(1); $display("{report}"); $finish; end endmodule\n')
    stage.update(routing_phase="COMPLETE",accepted=1,solved=1,
                 results=[bd._source_terminal_row("p1",decision),ordinary])
    bd._atomic_write_json(run/"solve_report.json",stage)
    bd._atomic_write_json(run/bd._ACCEPTANCE_REPORT,
        {"schema":bd._ACCEPTANCE_SCHEMA,"status":"COMPLETE_WITH_SOURCE_FAILURES",
         "accepted":1,"total":2,"accepted_ids":[normal],"terminal_source_failure_ids":["p1"],
         "pending_backup":0,"pending_repair":0,"pending_spec_clarification":0,
         "not_measured":0,"pending_review":0})
    # Normal review proof + native guard are unchanged. A failing report
    # must still block, even alongside an independently adjudicated row.
    assert bd._require_program_first_ai_acceptance(run)
    if alias_collision:
        with pytest.raises(SystemExit,match="source failure resolves to a sample in the native scorer"):
            bd.cmd_score(bench,str(run),str(data))
        # No score artifact: the existing normal export remains unchanged.
        # Independently assert the actual same-release native resolver sees
        # the accepted candidate as the terminal case's submission.
        sys.path.insert(0,str(bd.HARNESS))
        from score_iverilog_tb import _resolve_sample_b
        assert _resolve_sample_b("p1",run/"samples",data,bd._entry(bench)["layout"]) == run/"samples"/f"{normal}.v"
        assert not (run/"pass_at_1.json").exists()
        return
    with pytest.raises(SystemExit) as finished:
        bd.cmd_score(bench,str(run),str(data))
    assert finished.value.code==0,finished.value
    score=json.loads((run/"pass_at_1.json").read_text())
    assert score["total"]==2 and score["passed"]==1,score
    assert score["no_sample_count"]==1
    assert score["pass_at_1_pct_no_skip_excluded"]==50
