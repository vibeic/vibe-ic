"""Neutral source disposition exercises the real solve/route coordinator."""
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

def _fixture(tmp_path, monkeypatch, capsys, *, two=True):
    run, data = tmp_path / "run", tmp_path / "data"
    for pid, prompt in [("p1",PROMPT), ("p2","Design module dut: output y equals input a.\n")][:2 if two else 1]:
        root = data / pid
        root.mkdir(parents=True)
        (root / "design_description.txt").write_text(prompt)
    # Do not launch a real EDA worker. Actual initial public --solve stages
    # inputs and route tasks; later test isolates normal-worker failure.
    assert bd.cmd_solve("rtllm", str(data), str(run)) == 2
    task = bd._read_jsonl(run / bd._ROUTE_WORKLIST)[0]
    actor = {"kind":"AI","model":"neutral-model","session":"first-observed-agent"}
    response = {"schema":bd._AI_ROUTE_SCHEMA,"id":task["id"],
                "task_sha256":task["task_sha256"],"prompt_sha256":task["prompt_sha256"],
                "source_sha256":task["public_original_input"]["source_sha256"],
                "routing_contract_sha256":task["routing_contract_sha256"],
                "disposition":"NEEDS_CLARIFICATION","author":actor,
                "blind":{"oracle_accessed":False},
                "rationale":"Explicit conflicting constraints require an independent source-only review.",
                "source_contradiction":_proof(task["prompt_sha256"])}
    path = Path(task["response_path"])
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(response))
    capsys.readouterr()
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_issue="p1") == 0
    issue = json.loads(capsys.readouterr().out.splitlines()[-1])["independent_source_review"]
    second = {"kind":"AI","model":"neutral-model","session":"second-observed-agent"}
    report = {**_proof(task["prompt_sha256"]),
              "reviewer":second, "issue_sha256":issue["issue_sha256"],
              "source_sha256":issue["source_sha256"],"prompt_sha256":issue["prompt_sha256"],
              "blind":{"oracle_accessed":False}}
    confirmation = {"schema":"vibeic.benchmark.host_source_adjudication.v1","id":"p1",
        "issue_sha256":issue["issue_sha256"], "first_observed_actor":actor,
        "second_observed_actor":second,"observing_coordinator":"neutral-coordinator",
        "distinct_agents_observed":True,"independent_report":report}
    observation = bd._route_anchor_dir(run) / "host_source_observations" / "observation.json"
    observation.parent.mkdir()
    observation.write_text(json.dumps(confirmation))
    return run,data,task,observation,confirmation

def test_pre_native_confirmation_terminal_not_accepted_and_native_worker_never_runs(tmp_path,monkeypatch,capsys):
    run,data,task,observation,confirmation = _fixture(tmp_path,monkeypatch,capsys,two=False)
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation)) == 0
    monkeypatch.setattr(bd._RunnerBudget, "run", lambda *a,**kw:pytest.fail("terminal source launched native runner"))
    assert bd.cmd_resume("rtllm",str(data),str(run)) == 2
    assert bd.cmd_resume("rtllm",str(data),str(run)) == 0
    acceptance = json.loads((run / bd._ACCEPTANCE_REPORT).read_text())
    assert acceptance["status"] == "COMPLETE_WITH_SOURCE_FAILURES"
    assert acceptance["accepted"] == 0 and acceptance["total"] == 1
    assert acceptance["terminal_source_failure_ids"] == ["p1"]
    assert not (run / "responses/p1.json").exists()
    assert not (run / "projects/p1/phase2").exists()

@pytest.mark.parametrize("mutation",["self_review","wrong_source","convention","different_quote",
                                    "worker_observation","native_checkpoint","native_admission",
                                    "prior_native_failure","route_response_changed"])
def test_pre_native_source_does_not_close_unproven_or_native_failures(tmp_path,monkeypatch,capsys,mutation):
    run,data,task,observation,confirmation = _fixture(tmp_path,monkeypatch,capsys)
    if mutation == "self_review":
        confirmation["independent_report"]["reviewer"] = confirmation["first_observed_actor"]
        confirmation["second_observed_actor"] = confirmation["first_observed_actor"]
    elif mutation == "wrong_source":
        confirmation["independent_report"]["source_sha256"] = "0"*64
    elif mutation == "convention":
        confirmation["independent_report"]["recognized_convention_can_resolve"] = True
    elif mutation == "different_quote":
        confirmation["independent_report"]["contradiction"]["requests"][0]["readings"][0]["excerpt"] = "Design module dut"
    elif mutation == "worker_observation":
        observation = run / "worker_observation.json"
    elif mutation == "native_checkpoint":
        (run / "solve_checkpoints").mkdir()
    elif mutation == "native_admission":
        admit = bd._route_admission_path(run, task)
        admit.parent.mkdir(exist_ok=True)
        admit.write_text("{}")
    elif mutation == "prior_native_failure":
        path = run / "projects/p1/reports/flow_engine.json"
        path.parent.mkdir()
        path.write_text('{"steps":[{"status":"FAIL"}]}')
    elif mutation == "route_response_changed":
        path = Path(task["response_path"])
        first = json.loads(path.read_text())
        first["author"]["session"] = "different"
        path.write_text(json.dumps(first))
    observation.write_text(json.dumps(confirmation))
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation)) == 2
    assert not list((bd._route_anchor_dir(run)/"source_adjudications").glob("*.terminal.json"))
    assert json.loads((run / bd._ACCEPTANCE_REPORT).read_text())["status"] == "PENDING"

def test_unchanged_scorer_no_sample_failure_not_removed_from_denominator(tmp_path):
    sys.path.insert(0,str(bd.HARNESS))
    from score_iverilog_tb import _score_shape_b_impl,_score_shape_c_impl,attempt_census
    empty = tmp_path/"samples"
    empty.mkdir()
    for result,ident in [
        (_score_shape_b_impl.__wrapped__("p1",empty,tmp_path,{"tb_filename":"test.sv"},{}),"design"),
        (_score_shape_c_impl.__wrapped__("p1",empty,tmp_path,{"tb_suffix":"_test.sv"},{}),"problem")]:
        assert result["verdict"] == "FAIL" and result["reason"] == "no_sample"
        rows=[result,{ident:"p2","verdict":"PASS"}]
        census=attempt_census(rows,ident)
        assert census["total"]==2 and census["never_attempted"]==1 and census["identity_holds"]
        for status in ("PASS","SKIP"):
            result["verdict"]=status
            assert attempt_census(rows,ident)["accounting_violations"]

def test_other_native_worker_failure_remains_pending(tmp_path,monkeypatch,capsys):
    run,data,task,observation,_ = _fixture(tmp_path,monkeypatch,capsys)
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation)) == 0
    other = bd._read_jsonl(run / bd._ROUTE_WORKLIST)[1]
    from test_ai_first_route_handoff import _answer,_write_answer
    answer = _answer(other,"spec_generation",disposition="OVERRIDE")
    answer["semantic_decision"]={"nature":"spec_generation","requested_evidence":"lint_validated","delivery_target":"rtl"}
    answer["prompt_evidence"]=[{"excerpt":"Design module dut: output y equals input a.",
                                "supports":"This is a spec_generation request."}]
    _write_answer(other,answer)
    attempted = []
    def failed(_self,argv,**kw):
        attempted.append(argv)
        assert Path(argv[2]).name == "p2"
        return bd._ProcessOutcome(rc=2,error="neutral native tool failure")
    monkeypatch.setattr(bd._RunnerBudget,"run",failed)
    bd.cmd_resume("rtllm",str(data),str(run))
    assert attempted
    solve=json.loads((run/"solve_report.json").read_text())
    assert solve["results"][0]["worker_status"]=="TERMINAL_SOURCE_FAIL"
    assert solve["results"][1]["worker_status"]=="ERROR"
    assert bd.cmd_resume("rtllm",str(data),str(run)) == 2
    acceptance=json.loads((run / bd._ACCEPTANCE_REPORT).read_text())
    assert acceptance["status"]=="PENDING" and acceptance["accepted"]==0
    with pytest.raises(SystemExit,match="acceptance BLOCKED"):
        bd._require_program_first_ai_acceptance(run)
    assert not (run/"pass_at_1.json").exists()


def test_sealed_terminal_never_authorizes_unreviewed_other_row(tmp_path,monkeypatch,capsys):
    run,data,task,observation,_ = _fixture(tmp_path,monkeypatch,capsys)
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation)) == 0
    records=bd._source_adjudication_records(run,"rtllm",data)
    solve=json.loads((run/"solve_report.json").read_text())
    solve["routing_phase"]="COMPLETE"
    solve["results"]=[bd._source_terminal_row("p1",records["p1"]),
                      {"id":"p2","accepted":True,"candidate_ready":True}]
    bd._atomic_write_json(run/"solve_report.json",solve)
    bd._atomic_write_json(run/bd._ACCEPTANCE_REPORT,
        {"schema":bd._ACCEPTANCE_SCHEMA,"status":"COMPLETE_WITH_SOURCE_FAILURES",
         "accepted":1,"total":2,"accepted_ids":["p2"],"terminal_source_failure_ids":["p1"]})
    with pytest.raises(SystemExit,match="review worklist ids"):
        bd._require_program_first_ai_acceptance(run)
    solve["results"].pop()
    solve["total"]=1
    bd._atomic_write_json(run/"solve_report.json",solve)
    with pytest.raises(SystemExit,match="original dataset result population changed"):
        bd._require_program_first_ai_acceptance(run)


def test_terminal_source_sample_or_tampered_seal_refuses(tmp_path,monkeypatch,capsys):
    run,data,task,observation,_ = _fixture(tmp_path,monkeypatch,capsys,two=False)
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation)) == 0
    seal,=list((bd._route_anchor_dir(run)/"source_adjudications").glob("*.terminal.json"))
    original=seal.read_bytes()
    changed=json.loads(original)
    changed["host"]["independent_report"]["reviewer"]["session"]="changed"
    seal.write_text(json.dumps(changed))
    with pytest.raises(ValueError,match="adjudication seal differs"):
        bd._source_adjudication_records(run,"rtllm",data)
    seal.write_bytes(original)
    samples=run/"samples"
    samples.mkdir()
    (samples/"p1.v").write_text("module dut; endmodule")
    with pytest.raises(ValueError,match="source sample or alias exists"):
        bd._source_adjudication_records(run,"rtllm",data)

def _confirm_neutral_source(run,data,bench,pid,capsys):
    task=next(t for t in bd._read_jsonl(run/bd._ROUTE_WORKLIST) if t["id"]==pid)
    first={"kind":"AI","model":"neutral-source-model","session":f"{pid}-route-agent"}
    response={"schema":bd._AI_ROUTE_SCHEMA,"id":pid,"task_sha256":task["task_sha256"],
              "prompt_sha256":task["prompt_sha256"],
              "source_sha256":task["public_original_input"]["source_sha256"],
              "routing_contract_sha256":task["routing_contract_sha256"],
              "disposition":"NEEDS_CLARIFICATION","author":first,
              "blind":{"oracle_accessed":False},
              "rationale":"Two mandatory source conditions demand opposite output values.",
              "source_contradiction":_proof(task["prompt_sha256"])}
    path=Path(task["response_path"])
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(response))
    capsys.readouterr()
    assert bd.cmd_resume(bench,str(data),str(run),source_review_issue=pid)==0
    issue=json.loads(capsys.readouterr().out.splitlines()[-1])["independent_source_review"]
    second={"kind":"AI","model":"neutral-source-model","session":f"{pid}-independent-agent"}
    report={**_proof(task["prompt_sha256"]),"reviewer":second,
            "issue_sha256":issue["issue_sha256"],"source_sha256":issue["source_sha256"],
            "prompt_sha256":issue["prompt_sha256"],"blind":{"oracle_accessed":False}}
    host={"schema":"vibeic.benchmark.host_source_adjudication.v1","id":pid,
          "issue_sha256":issue["issue_sha256"],"first_observed_actor":first,
          "second_observed_actor":second,"observing_coordinator":"neutral-coordinator",
          "distinct_agents_observed":True,"independent_report":report}
    observation=bd._route_anchor_dir(run)/"host_source_observations"/f"{pid}.json"
    observation.parent.mkdir(exist_ok=True)
    observation.write_text(json.dumps(host))
    assert bd.cmd_resume(bench,str(data),str(run),source_review_confirm=str(observation))==0

@pytest.mark.parametrize("bench",["rtllm","verilogeval-human"])
@pytest.mark.parametrize("bad_population",[False,True],ids=["full","truncated-scorer-population"])
def test_all_terminal_native_scorer_entry_full_zero_over_two(tmp_path,monkeypatch,capsys,bench,bad_population):
    data=tmp_path/"data";run=tmp_path/"run"
    for pid in ("p1","p2"):
        path=(data/pid/"design_description.txt" if bench=="rtllm" else data/f"{pid}_prompt.txt")
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(PROMPT)
    assert bd.cmd_solve(bench,str(data),str(run))==2
    for pid in ("p1","p2"):
        _confirm_neutral_source(run,data,bench,pid,capsys)
    monkeypatch.setattr(bd._RunnerBudget,"run",lambda *a,**kw:pytest.fail("all-terminal native worker"))
    assert bd.cmd_resume(bench,str(data),str(run))==2
    assert bd.cmd_resume(bench,str(data),str(run))==0
    if bad_population:
        (run/"problems.list").write_text("p1\n")
        with pytest.raises(SystemExit,match="scorer population differs"):
            bd.cmd_score(bench,str(run),str(data))
        assert not (run/"pass_at_1.json").exists()
        return
    # Run original scorer process, not a stub: fixture has no RTL and no
    # hidden TB or golden oracle, so its actual missing-sample path is measured.
    with pytest.raises(SystemExit) as ended:
        bd.cmd_score(bench,str(run),str(data))
    assert ended.value.code==0
    score=json.loads((run/"pass_at_1.json").read_text())
    assert score["total"]==2 and score["passed"]==0
    assert score["pass_at_1_pct_no_skip_excluded"]==0
    assert score["no_sample_count"]==2
    assert [(r["verdict"],r["reason"]) for r in score["results"]]==[("FAIL","no_sample")]*2
    assert not list((run/"samples").iterdir())


def test_source_adjudication_requires_whole_run_pre_native_barrier(tmp_path,monkeypatch,capsys):
    run,data,task,observation,_=_fixture(tmp_path,monkeypatch,capsys)
    other=bd._read_jsonl(run/bd._ROUTE_WORKLIST)[1]
    path=bd._route_admission_path(run,other)
    path.parent.mkdir(exist_ok=True)
    path.write_text("{}")
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation))==2
    assert not list((bd._route_anchor_dir(run)/"source_adjudications").glob("*.terminal.json"))

@pytest.mark.parametrize("replacement",[
    None, "nonexistent_other_directory/p1", "./nested/p1",
    "nested/../nested/p1", "absolute", "symlink", "duplicate",
    " nested/p1", "nested//p1",
],ids=["exact-nested","same-basename","dot","traversal","absolute","linked-alias",
       "duplicate","whitespace","double-slash"])
def test_shape_b_exact_nested_original_scorer_paths(tmp_path,monkeypatch,capsys,replacement):
    data=tmp_path/"data";run=tmp_path/"run"
    for pid in ("p1","p2"):
        path=data/"nested"/pid/"design_description.txt"
        path.parent.mkdir(parents=True)
        path.write_text(PROMPT)
    assert bd.cmd_solve("rtllm",str(data),str(run))==2
    assert bd._read_route_input_anchor(run)["original_scorer_paths"] == {
        "p1":"nested/p1","p2":"nested/p2"}
    for pid in ("p1","p2"):
        _confirm_neutral_source(run,data,"rtllm",pid,capsys)
    monkeypatch.setattr(bd._RunnerBudget,"run",lambda *a,**kw:pytest.fail("terminal native worker"))
    assert bd.cmd_resume("rtllm",str(data),str(run))==2
    assert bd.cmd_resume("rtllm",str(data),str(run))==0
    if replacement=="absolute":
        replacement=str(data/"nested"/"p1")
    elif replacement=="symlink":
        (data/"linked").symlink_to(data/"nested",target_is_directory=True)
        replacement="linked/p1"
    elif replacement=="duplicate":
        replacement="nested/p2"
    listing=run/"problems.list"
    listing.write_text(f"{replacement if replacement is not None else 'nested/p1'}\nnested/p2\n")
    if replacement is not None:
        with pytest.raises(SystemExit,match="scorer population differs"):
            bd.cmd_score("rtllm",str(run),str(data))
        assert not (run/"pass_at_1.json").exists()
        return
    with pytest.raises(SystemExit) as done:
        bd.cmd_score("rtllm",str(run),str(data))
    assert done.value.code==0
    score=json.loads((run/"pass_at_1.json").read_text())
    assert score["total"]==2 and score["passed"]==0
    assert [(r["design"],r["verdict"],r["reason"]) for r in score["results"]]==[
        ("nested/p1","FAIL","no_sample"),("nested/p2","FAIL","no_sample")]


@pytest.mark.parametrize("replacement",["alternate/p1","./p1","p1/../p1"," p1"])
def test_shape_c_exact_identifier_no_path_alias(tmp_path,monkeypatch,capsys,replacement):
    data=tmp_path/"data";run=tmp_path/"run"
    data.mkdir()
    for pid in ("p1","p2"):
        (data/f"{pid}_prompt.txt").write_text(PROMPT)
    assert bd.cmd_solve("verilogeval-human",str(data),str(run))==2
    for pid in ("p1","p2"):
        _confirm_neutral_source(run,data,"verilogeval-human",pid,capsys)
    assert bd.cmd_resume("verilogeval-human",str(data),str(run))==2
    assert bd.cmd_resume("verilogeval-human",str(data),str(run))==0
    (run/"problems.list").write_text(f"{replacement}\np2\n")
    with pytest.raises(SystemExit,match="scorer population differs"):
        bd.cmd_score("verilogeval-human",str(run),str(data))
    assert not (run/"pass_at_1.json").exists()


def test_mixed_source_and_normal_population_alias_cannot_substitute_normal_design(tmp_path,monkeypatch,capsys):
    # Mixed population: only p1 has genuine source adjudication. The normal
    # p2 native acceptance gate remains mandatory in scoring, independently
    # of this exact scorer-input path preflight.
    run,data,task,observation,_=_fixture(tmp_path,monkeypatch,capsys)
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation))==0
    assert set(bd._source_adjudication_records(run,"rtllm",data))=={"p1"}
    assert bd._check_source_scorer_population("rtllm",run,data,{"p1","p2"})=={"p1":"p1","p2":"p2"}
    (run/"problems.list").write_text("p1\nother_unissued_directory/p2\n")
    with pytest.raises(SystemExit,match="scorer population differs"):
        bd._check_source_scorer_population("rtllm",run,data,{"p1","p2"})


def test_moving_original_design_with_identical_source_still_blocks(tmp_path,monkeypatch,capsys):
    run,data,task,observation,_=_fixture(tmp_path,monkeypatch,capsys)
    assert bd.cmd_resume("rtllm",str(data),str(run),source_review_confirm=str(observation))==0
    other=data/"relocated";other.mkdir()
    (data/"p1").rename(other/"p1")
    with pytest.raises(ValueError,match="originally issued scorer paths"):
        bd._source_adjudication_records(run,"rtllm",data)


def test_symlinked_original_prompt_refuses_source_path_authority(tmp_path):
    data=tmp_path/"data";data.mkdir()
    external=tmp_path/"external.txt";external.write_text(PROMPT)
    root=data/"p1";root.mkdir()
    (root/"design_description.txt").symlink_to(external)
    with pytest.raises(ValueError,match="linked original scorer input"):
        bd._source_scorer_paths("rtllm",data)


@pytest.mark.parametrize("bench,ident", [("rtllm","design"),("verilogeval-human","problem")])
def test_postflight_rejects_same_basename_changed_native_row(tmp_path,monkeypatch,capsys,bench,ident):
    data=tmp_path/"data";run=tmp_path/"run"
    for pid in ("p1","p2"):
        path=(data/"nested"/pid/"design_description.txt" if bench=="rtllm" else data/f"{pid}_prompt.txt")
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(PROMPT)
    assert bd.cmd_solve(bench,str(data),str(run))==2
    for pid in ("p1","p2"):
        _confirm_neutral_source(run,data,bench,pid,capsys)
    assert bd.cmd_resume(bench,str(data),str(run))==2
    assert bd.cmd_resume(bench,str(data),str(run))==0
    real_call=bd.subprocess.call
    changed=[]
    def changed_result(argv,*args,**kwargs):
        rc=real_call(argv,*args,**kwargs)
        if len(argv)>1 and str(argv[1]).endswith("score_iverilog_tb.py"):
            # Deliberately corrupt only the synthetic result envelope AFTER
            # actual unchanged scorer execution, never score or candidate data.
            path=run/"pass_at_1.json"
            score=json.loads(path.read_text())
            assert score["total"]==2 and score["passed"]==0
            score["results"][0][ident]="wrong_unissued_directory/p1"
            path.write_text(json.dumps(score))
            changed.append(True)
        return rc
    monkeypatch.setattr(bd.subprocess,"call",changed_result)
    with pytest.raises(SystemExit,match="terminal rows/full denominator differ"):
        bd.cmd_score(bench,str(run),str(data))
    assert changed
