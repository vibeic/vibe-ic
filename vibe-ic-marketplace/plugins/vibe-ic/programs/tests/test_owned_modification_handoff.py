"""Neutral source-only modification ownership and canonical fallback controls."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmark_dispatch as bd
import benchmark_io_adapter as bio
import modify_complete_synth as modify
from _runtime_pair_fixture import assume_matching_runtime_pair
from _ai_route_fixture import complete_ai_routes

SOURCE = "module meter(input wire a, output wire y); assign y=a; endmodule\n"
PROMPT = "Modify module meter to add a required output port sample with a width of 12 bits."


@pytest.mark.parametrize("prompt", [
    PROMPT, "Modify module meter. Add output port sample."
])
def test_strict_owned_delta_source(prompt):
    assert "meter.sample" in modify.unserved_owned_port_addition(prompt, {"meter.sv": SOURCE})


@pytest.mark.parametrize("prompt", [
    "Modify module meter to optionally add output port sample.",
    "Modify module meter to add output port sample if possible.",
    "Modify module meter to add output port sample. This requirement is withdrawn.",
    "Example: Modify module meter to add output port sample.",
    "Modify module foreign to add output port sample.",
    "Modify module meter to add input/output port sample.",
    "Modify module meter. Add output port sample. Add input port sample.",
    "Modify module meter to add output port y.",
    "Review module meter. Add output port sample.",
    "Modify module `meter to add output port sample.",
    "Modify module meter` to add output port sample.",
    "Modify module meter to add output port `sample.",
    "Modify module meter to add output port sample`.",
])
def test_negative_source_controls(prompt):
    assert modify.unserved_owned_port_addition(prompt, {"meter.sv": SOURCE}) is None


@pytest.mark.parametrize("sources", [
    {"a.sv":SOURCE, "b.sv":SOURCE},
    {"a.sv":SOURCE, "b.sv":"module another; endmodule"},
    {"a.sv":SOURCE, "alternate.sv":"module meter(output wire sample"},
    {"a.sv":SOURCE, "alternate.sv":""},
    {"a.sv":SOURCE + "\nmodule meter(output wire sample"},
    {"a.sv":"module meter(output wire sample"},
    {"a.sv":"package context; endpackage\n"+SOURCE},
    {"a.sv": SOURCE.replace("endmodule", 'endmodule "extraneous"')},
    {"a.sv": '"extraneous"\n'+SOURCE},
    {"a.sv": SOURCE+"\n(* dangling *)"},
    {"a.sv": '(* dangling *)\n'+SOURCE},
    {"a.sv": SOURCE+"\n/* unfinished"},
    {"a.sv": SOURCE+'/* first */ "extraneous" /* second */'},
    {"a.sv": '/* first */ "extraneous" /* second */'+SOURCE},
    {"a.sv":"`ifdef OTHER\n"+SOURCE+"`endif"},
    {"a.sv":"module meter(input wire a, output wire y,output wire sample); assign y=a; endmodule"},
])
def test_ambiguous_or_implemented_owner(sources):
    assert modify.unserved_owned_port_addition(PROMPT, sources) is None



@pytest.mark.parametrize("source", [
    "// actual leading comment\n"+SOURCE+"/* actual trailing comment */",
    "/* actual leading comment */\n"+SOURCE.replace("endmodule", "endmodule /* name */ : meter"),
])
def test_actual_outside_comments_remain_admitted(source):
    assert "meter.sample" in modify.unserved_owned_port_addition(PROMPT, {"meter.sv":source})

def _project(tmp_path):
    project=tmp_path/"project"
    (project/"input").mkdir(parents=True)
    (project/"input/phase1_prompt.md").write_text(PROMPT)
    public=bio._stage_public_original("neutral",PROMPT,{"meter.sv":SOURCE},project)
    rtl=project/"phase2/stage1/rtl";rtl.mkdir(parents=True)
    (rtl/"meter.sv").write_text(SOURCE)
    return project, {"id":"neutral","prompt_sha256":bd._sha256_text(PROMPT),"public_original_input":public}


def route(nature="functional_modification"):
    return {"nature":nature,"route_receipt":{"input_contract":"original"},
            "plugin_entry":{"name":"modify_loop","ai_backup":["rtl-repair"]}}


def test_collection_preserves_authority_and_other_routes(tmp_path, monkeypatch):
    project,task=_project(tmp_path)
    monkeypatch.setattr(bd,"_current_program_produced_rtl",lambda *a:False)
    got={"id":"neutral","ok":True}
    rejected=bd._apply_program_collection_ownership(got,project,task,route(),None)
    assert not rejected["ok"] and "meter.sample" in rejected["reason"]
    assert "runner_diagnostics" not in rejected
    assert bd._apply_program_collection_ownership(got,project,task,route("debug"),None)==got
    no_fallback=route();no_fallback["plugin_entry"]["ai_backup"]=[]
    assert bd._apply_program_collection_ownership(got,project,task,no_fallback,None)==got
    monkeypatch.setattr(bd,"_current_program_produced_rtl",lambda *a:True)
    assert bd._apply_program_collection_ownership(got,project,task,route(),None)==got


@pytest.mark.parametrize("prompt,source,extra,unserved", [
    (PROMPT, SOURCE, {}, True),
    ("Modify module meter to optionally add output port sample.", SOURCE, {}, False),
    ("Modify module meter to add output port y.", SOURCE, {}, False),
    ("Review the RTL of module meter for lint issues.", SOURCE, {}, False),
    (PROMPT, SOURCE, {"rtl/alternate.sv": "module meter(output wire sample"}, False),
    (PROMPT, SOURCE, {"rtl/alternate.sv": ""}, False),
    (PROMPT, SOURCE, {"rtl/context.vh": "unknown context"}, False),
    (PROMPT, SOURCE.replace("endmodule", 'endmodule "extraneous"'), {}, False),
])
def test_canonical_modification_uses_existing_backup(tmp_path, monkeypatch, prompt, source, extra, unserved):
    assume_matching_runtime_pair(monkeypatch)
    dataset=tmp_path/"input.jsonl"; run=tmp_path/"run"
    dataset.write_text(json.dumps({"id":"neutral","input":{"prompt":prompt,"context":{"rtl/meter.sv":source,**extra}}})+"\n")
    real_run=bd.subprocess.run
    def fake_runner(argv,**kwargs):
        if not any(Path(str(x)).name=="vibe_ic_one_shot_runner.py" for x in argv):
            return real_run(argv,**kwargs)
        project=Path(argv[2]);root=project/"phase2/stage1/rtl";root.mkdir(parents=True,exist_ok=True)
        (root/"meter.sv").write_text(source)
        report=project/"reports/orchestrator/phase2_one_shot.json";report.parent.mkdir(parents=True,exist_ok=True)
        report.write_text(json.dumps({"verdict":"PASS","steps":[{"name":"rtl_gen","status":"PASS","detail":"Using the existing RTL.","extras":{"program_first":True}}]}))
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(bd.subprocess,"run",fake_runner)
    assert bd.cmd_solve("cvdp-open",str(dataset),str(run))==2
    assert complete_ai_routes(bd,"cvdp-open",dataset,run)==2
    if unserved:
        row,=bd._read_jsonl(run/bd._BACKUP_WORKLIST)
        assert row["skill"]=="rtl-repair" and row["handoff_source"]=="route_declaration"
        assert "meter.sample" in row["runner_said"]
        assert row["initial_output_manifest"]
        assert row["input_authority"]=="original"
        assert row["review_required_after_regating"] is True
        assert not bd._read_jsonl(run/bd._REVIEW_WORKLIST)
    else:
        assert not bd._read_jsonl(run/bd._BACKUP_WORKLIST)
        row,=bd._read_jsonl(run/bd._REVIEW_WORKLIST)
        assert row["candidate_origin"]=="PROGRAM"


def test_changed_retained_source_cannot_become_author_handoff(tmp_path, monkeypatch):
    project,task=_project(tmp_path)
    monkeypatch.setattr(bd,"_current_program_produced_rtl",lambda *a:False)
    (project/"phase2/stage1/rtl/meter.sv").write_text(SOURCE+"// unowned changed bytes\n")
    got=bd._apply_program_collection_ownership({"id":"neutral","ok":True},project,task,route(),None)
    assert not got["ok"]
    assert got["runner_diagnostics"]["reason_class"]=="NOT_MEASURED"
    assert "not the supplied source" in got["reason"]


def test_changed_prompt_not_used_as_delta_authority(tmp_path, monkeypatch):
    project,task=_project(tmp_path)
    monkeypatch.setattr(bd,"_current_program_produced_rtl",lambda *a:False)
    (project/"input/phase1_prompt.md").write_text(PROMPT.replace("sample","different"))
    got={"id":"neutral","ok":True}
    # Existing route admission owns a changed prompt; the helper must not turn
    # the mutated text into an author permission.
    assert bd._apply_program_collection_ownership(got,project,task,route(),None)==got


def test_authority_and_delta_use_same_verified_source_bytes(tmp_path, monkeypatch):
    project,task=_project(tmp_path)
    monkeypatch.setattr(bd,"_current_program_produced_rtl",lambda *a:False)
    original=project/"input/public_original/files/meter.sv"
    read_bytes=Path.read_bytes
    reads=[]
    def tracked(path):
        if path==original:
            reads.append(path)
        return read_bytes(path)
    monkeypatch.setattr(Path,"read_bytes",tracked)
    got=bd._apply_program_collection_ownership({"id":"neutral","ok":True},project,task,route(),None)
    assert not got["ok"] and "meter.sample" in got["reason"]
    assert reads==[original]  # canonical verifier read; no second source read/hash


def test_canonical_verifier_does_not_publish_partial_authenticated_bytes(tmp_path):
    project=tmp_path/"two_source_project"
    public=bio._stage_public_original("neutral",PROMPT,{"a.sv":SOURCE,"z.sv":"module z; endmodule"},project)
    path=project/"input/public_original/files/z.sv"
    path.chmod(0o600);path.write_text("module different; endmodule")
    verified={}
    with pytest.raises(ValueError,match="source bytes differ"):
        bio.public_original_input(project,"neutral",bd._sha256_text(PROMPT),
                                  expected=public,verified_files=verified)
    assert verified=={}
