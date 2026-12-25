"""Current interface omission proof can derive an owned default packed width.

Pure source/attribution checks use neutral input only; native controls are
separately gated and must actually execute before a product landing.
"""
from pathlib import Path
import hashlib
import json
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmark_dispatch as bd

PROMPT = ("module prism #(parameter LANES=3, parameter WORD=5)"
          "(input logic clk, output logic [LANES*WORD-1:0] data); endmodule")
CANDIDATE = ("module prism #(parameter LANES=3, parameter WORD=5)"
             "(input logic clk); endmodule")
CHALLENGE = """module vibeic_ai_challenge_tb;
reg clk=0; wire [14:0] data;
prism dut(.clk(clk), .data(data));
initial begin #1; if(data!==15'd0) $fatal(1,"data");
$display("VIBEIC_AI_CHALLENGE=PASS"); $finish; end
endmodule"""
DIAGNOSTIC = "tb.sv:3: error: port ``data'' is not a port of dut.\n1 error(s) during elaboration.\n"

def fixture(tmp_path, prompt=PROMPT, source=CHALLENGE, candidate=CANDIDATE):
    rtl=tmp_path/"prism.sv"; rtl.write_text(candidate)
    ch=tmp_path/"tb.sv"; ch.write_text(source)
    public=tmp_path/"prompt.md"; public.write_text(prompt)
    task={"id":"neutral", "prompt_path":str(public),"prompt_sha256":bd._sha256_text(prompt),
          "rtl_paths":[str(rtl)],"rtl_sha256":bd._sha256_text(candidate),"public_original_input":None}
    challenge={"path":str(ch),"sha256":bd._sha256_text(source),"prompt_sha256":task["prompt_sha256"]}
    raw={"schema":bd._INTERFACE_PROOF_SCHEMA,"module":"prism","port":"data","direction":"output",
         "width":15,"excerpt":prompt,"supports":"This exact owned declaration requires the data output.",
         "prompt_sha256":task["prompt_sha256"],"candidate_rtl_sha256":task["rtl_sha256"],
         "challenge_sha256":challenge["sha256"]}
    return task,challenge,raw

def freeze(task, challenge, raw):
    return bd._interface_proof_from_review(raw, task, Path(task["prompt_path"]).read_text(),
                                          Path(challenge["path"]).read_text())

@pytest.mark.parametrize("prompt,excerpt,width", [
    (PROMPT,PROMPT,15),
    (PROMPT.replace("[LANES*WORD-1:0]","[0:LANES*WORD-1]"),
     PROMPT.replace("[LANES*WORD-1:0]","[0:LANES*WORD-1]"),15),
    (PROMPT.replace("[LANES*WORD-1:0]","[7:0]"),"output logic [7:0] data",8),
    (PROMPT.replace("[LANES*WORD-1:0]","[7:0]"),
     PROMPT.replace("[LANES*WORD-1:0]","[7:0]"),8),
    (PROMPT.removesuffix(" endmodule"),PROMPT.removesuffix(" endmodule"),15),
])
def test_owned_default_packed_width_freezes_and_reearns(tmp_path,prompt,excerpt,width):
    t,c,r=fixture(tmp_path,prompt=prompt);r.update(excerpt=excerpt,width=width)
    proof,reasons=freeze(t,c,r)
    assert reasons==[],reasons
    assert proof["prompt_path"]==t["prompt_path"]
    c["interface_proof"]=proof
    result=bd._interface_omission_reason(t,c,DIAGNOSTIC.replace("tb.sv", c["path"]))
    assert result and f"width {width}" in result,result

@pytest.mark.parametrize("change",[
    {"width":3},{"width":5},{"width":1},{"width":16},{"direction":"input"},
    {"port":"clk"},
    {"excerpt":"parameter LANES=3, parameter WORD=5)(input logic clk, output logic [LANES*WORD-1:0] data","width":3},
    {"candidate_rtl_sha256":"0"*64},{"challenge_sha256":"0"*64},{"prompt_sha256":"0"*64},
])
def test_wrong_or_cropped_claim_is_not_rescued_by_other_numbers(tmp_path,change):
    t,c,r=fixture(tmp_path);r.update(change)
    assert freeze(t,c,r)[0] is None

@pytest.mark.parametrize("prompt",[
    PROMPT.replace("parameter WORD=5","parameter WORD=5, parameter WORD=7"),
    PROMPT.replace("parameter WORD=5","parameter OTHER=5"),
    PROMPT.replace("parameter WORD=5","parameter int WORD=5"),
    PROMPT.replace("parameter WORD=5","parameter WORD=32'd5"),
    PROMPT.replace("parameter WORD=5","parameter WORD=2147483647"),
    PROMPT.replace("LANES*WORD-1","LANES/WORD"),
    PROMPT.replace("[LANES*WORD-1:0]","[LANES*WORD-1:0][1:0]"),
    PROMPT.replace("data);","data[1:0]);"),
    PROMPT+" module unrelated(output logic [14:0] data); endmodule",
    PROMPT.replace("module prism","module foreign"),
    "Do not implement the following example:\n"+PROMPT,
    "`ifdef OPTIONAL\n"+PROMPT+"\n`endif",
])
def test_unowned_unsupported_or_optional_range_is_refused(tmp_path,prompt):
    t,c,r=fixture(tmp_path,prompt=prompt)
    assert freeze(t,c,r)[0] is None

@pytest.mark.parametrize("source",[
    CHALLENGE.replace("prism dut(","prism #(.WORD(7)) dut("),
    CHALLENGE.replace("prism dut(","prism #(3,7) dut("),
    CHALLENGE.replace("prism dut(","prism dut(").replace("initial begin","defparam dut.WORD=7; initial begin"),
    CHALLENGE.replace("prism dut(","decoy dut("),
    CHALLENGE.replace("prism dut(","prism dut(").replace("endmodule","prism another(.clk(clk),.data(data)); endmodule"),
    CHALLENGE.replace(".data(data)",".not_data(data)"),
])
def test_only_direct_unique_default_named_instance_is_admitted(tmp_path,source):
    t,c,r=fixture(tmp_path,source=source)
    assert freeze(t,c,r)[0] is None

@pytest.mark.parametrize("damage",[
    "prompt","challenge","candidate","wrong_instance","wrong_port","mixed_diagnostic","wrong_hash","public_source"
])
def test_runtime_reearns_current_source_and_matching_diagnostic(tmp_path,damage):
    t,c,r=fixture(tmp_path)
    t["public_original_input"]={"status":"PRESENT","source_sha256":"a"*64};r["public_source_sha256"]="a"*64
    proof,reasons=freeze(t,c,r);assert reasons==[],reasons
    c["interface_proof"]=proof
    errors=DIAGNOSTIC.replace("tb.sv",c["path"])
    if damage=="prompt":Path(t["prompt_path"]).write_text(PROMPT.replace("WORD=5","WORD=7"))
    if damage=="challenge":Path(c["path"]).write_text(CHALLENGE+"\n// changed")
    if damage=="candidate":Path(t["rtl_paths"][0]).write_text(CANDIDATE+"\n// changed")
    if damage=="wrong_instance":errors=errors.replace("of dut","of decoy")
    if damage=="wrong_port":errors=errors.replace("data","other")
    if damage=="mixed_diagnostic":errors+="tb.sv:7: syntax error\n"
    if damage=="wrong_hash":c["sha256"]="0"*64
    if damage=="public_source":t["public_original_input"]["source_sha256"]="b"*64
    assert bd._interface_omission_reason(t,c,errors) is None

def test_legacy_explicit_width_prose_is_unchanged(tmp_path):
    prompt="Implement module prism with output port data of width 15 bits."
    t,c,r=fixture(tmp_path,prompt=prompt);r["excerpt"]="output port data of width 15 bits"
    proof,reasons=freeze(t,c,r)
    assert proof and reasons==[]
    assert "prompt_path" not in proof

def test_selected_scalar_in_otherwise_packed_module_retains_legacy_proof(tmp_path):
    prompt=PROMPT.replace("input logic clk,","input logic clk, output logic ready,")
    t,c,r=fixture(tmp_path,prompt=prompt,source=CHALLENGE.replace(".data(data)",".ready(data)"))
    r.update(port="ready",excerpt="output logic ready",width=1)
    proof,reasons=freeze(t,c,r)
    assert proof and reasons==[]

@pytest.mark.skipif(not (shutil.which("iverilog") and shutil.which("vvp")),reason="native lane required")
def test_native_missing_port_and_fixed_child_same_immutable_challenge(tmp_path):
    t,c,r=fixture(tmp_path)
    # Real consumer expects candidate snapshot envelope.
    rtl=Path(t["rtl_paths"][0])
    t.update(schema="vibeic.benchmark.candidate_snapshot.v1",
             completion_path=str(tmp_path/"completion.txt"),response_payload_path=str(tmp_path/"payload.json"),
             manifest_path=str(tmp_path/"manifest.json"))
    def write_snapshot(text):
        rtl.write_text(text);t["rtl_sha256"]=bd._sha256_text(text)
        Path(t["completion_path"]).write_text(text);Path(t["response_payload_path"]).write_text(json.dumps({"completion":text}))
        Path(t["manifest_path"]).write_text(json.dumps(t))
    write_snapshot(CANDIDATE)
    proof,reasons=freeze(t,c,r);assert reasons==[],reasons;c["interface_proof"]=proof
    assert bd._run_verification_challenge(t,c)["status"]=="CANDIDATE_BROKEN"
    write_snapshot(PROMPT.replace("endmodule","assign data='0; endmodule"))
    assert bd._run_verification_challenge(t,c)["status"]=="PASS"

def test_legacy_explicit_width_with_range_in_prose_is_unchanged(tmp_path):
    prompt="Implement prism, output wire [14:0] data has width 15 bits."
    t,c,r=fixture(tmp_path,prompt=prompt)
    r["excerpt"]="output wire [14:0] data has width 15 bits"
    proof,reasons=freeze(t,c,r)
    assert proof and reasons==[] and "prompt_path" not in proof

def test_generate_scoped_instance_does_not_earn_direct_interface_proof(tmp_path):
    source=CHALLENGE.replace("prism dut(.clk(clk), .data(data));",
                             "generate if(0) begin: dead prism dut(.clk(clk), .data(data)); end endgenerate")
    t,c,r=fixture(tmp_path,source=source)
    assert freeze(t,c,r)[0] is None

def test_wrong_diagnostic_summary_cannot_attribute(tmp_path):
    t,c,r=fixture(tmp_path)
    proof,reasons=freeze(t,c,r);assert not reasons
    c["interface_proof"]=proof
    assert bd._interface_omission_reason(t,c,DIAGNOSTIC.replace("tb.sv",c["path"]).replace("1 error(s)","2 error(s)")) is None

@pytest.mark.parametrize("directive",[
    "`ifdef NEVER_DEFINED", "`ifndef SELECTED", "`define PRISM prism",
    "`include \"other.svh\"", "`line 1 \"forged.sv\" 0", "`default_nettype none",
])
def test_non_timescale_preprocessing_never_earns_packed_proof(tmp_path,directive):
    t,c,r=fixture(tmp_path,source=directive+"\n"+CHALLENGE)
    assert freeze(t,c,r)[0] is None

def test_inactive_required_instance_and_active_foreign_same_name_cannot_attribute(tmp_path):
    source=CHALLENGE.replace("prism dut(.clk(clk), .data(data));",
        "`ifdef NEVER_DEFINED\nwire inactive_marker;\nprism dut(.clk(clk), .data(data));\n`else\n"
        "wire active_marker;\nforeign dut(.clk(clk), .data(data));\n`endif")
    candidate=CANDIDATE+" module foreign(input logic clk); endmodule"
    t,c,r=fixture(tmp_path,source=source,candidate=candidate)
    frozen = freeze(t,c,r)[0]
    # A fabricated frozen proof cannot turn the active foreign instance's
    # missing-port diagnostic shape into an attributed prism defect.
    c["interface_proof"]={**r,"prompt_path":t["prompt_path"]}
    errors=DIAGNOSTIC.replace("tb.sv:3",c["path"]+":8")
    attributed = bd._interface_omission_reason(t,c,errors)
    assert frozen is None and attributed is None, (frozen, attributed)

def test_same_instance_name_on_another_module_is_refused_even_without_macros(tmp_path):
    source=CHALLENGE.replace("prism dut(.clk(clk), .data(data));",
        "prism dut(.clk(clk), .data(data)); foreign dut(.clk(clk), .data(data));")
    t,c,r=fixture(tmp_path,source=source,candidate=CANDIDATE+" module foreign(input logic clk); endmodule")
    assert freeze(t,c,r)[0] is None

def test_candidate_preprocessing_cannot_change_challenge_scope(tmp_path):
    candidate="`define ACTIVE_FOREIGN\n"+CANDIDATE
    t,c,r=fixture(tmp_path,candidate=candidate)
    assert freeze(t,c,r)[0] is None

def test_valid_timescale_and_comments_preserve_exact_line_mapping(tmp_path):
    source="`timescale 1ns/1ps\n// comment mentions `ifdef and `line\n"+CHALLENGE
    t,c,r=fixture(tmp_path,source=source)
    proof,reasons=freeze(t,c,r);assert not reasons
    c["interface_proof"]=proof
    error=DIAGNOSTIC.replace("tb.sv:3",c["path"]+":5")
    assert bd._interface_omission_reason(t,c,error)
    assert bd._interface_omission_reason(t,c,error.replace(":5:",":3:")) is None
    assert bd._interface_omission_reason(t,c,error.replace(c["path"],"other/tb.sv")) is None
    native_path="/native/mapped/challenge.sv"
    mapped_error=error.replace(c["path"],native_path)
    assert bd._interface_omission_reason(t,c,mapped_error,diagnostic_path=native_path)

def test_diagnostic_must_cite_exact_instance_line_not_elsewhere_in_same_file(tmp_path):
    source=CHALLENGE.replace("prism dut(.clk(clk), .data(data));",
                             "prism dut(\n.clk(clk),\n.data(data)\n);")
    t,c,r=fixture(tmp_path,source=source)
    proof,reasons=freeze(t,c,r);assert not reasons
    c["interface_proof"]=proof
    # Native implementations may cite the instance start, connection or closing
    # line. Its inclusive source span is fixed; nearby unrelated syntax is not.
    for line in (3,4,5,6):
        assert bd._interface_omission_reason(t,c,DIAGNOSTIC.replace("tb.sv:3",f"{c['path']}:{line}"))
    assert bd._interface_omission_reason(t,c,DIAGNOSTIC.replace("tb.sv:3",c["path"]+":7")) is None


@pytest.mark.parametrize("mode,accepted", [
    ("identical", True),
    ("mixed_line", False),
    ("mixed_path", False),
    ("mixed_instance", False),
    ("mixed_port", False),
    ("mixed_other_error", False),
    ("summary_low", False),
    ("summary_high", False),
    ("summary_missing", False),
    ("summary_duplicate", False),
])
def test_native_diagnostic_multiplicity_requires_identical_owned_site_and_count(tmp_path, mode, accepted):
    # Pinned Icarus emits two identical diagnostics for one omitted named port.
    # The full owning consumer must attribute only this repeated exact site.
    source=CHALLENGE.replace("prism dut(.clk(clk), .data(data));",
                             "prism dut(\n.clk(clk),\n.data(data)\n);")
    t,c,r=fixture(tmp_path,source=source)
    proof,reasons=freeze(t,c,r);assert not reasons
    c["interface_proof"]=proof
    path="/work/probes/symbolic_multiline/challenge.sv"
    first=f"{path}:5: error: port ``data'' is not a port of dut."
    second=first
    summary="2 error(s) during elaboration."
    if mode=="mixed_line":second=first.replace(":5:",":4:")
    if mode=="mixed_path":second=first.replace(path,"/other/challenge.sv")
    if mode=="mixed_instance":second=first.replace("of dut","of foreign")
    if mode=="mixed_port":second=first.replace("data","other")
    if mode=="mixed_other_error":second=f"{path}:5: syntax error"
    if mode=="summary_low":summary=summary.replace("2 error","1 error")
    if mode=="summary_high":summary=summary.replace("2 error","3 error")
    if mode=="summary_missing":summary=""
    if mode=="summary_duplicate":summary+="\n"+summary
    errors="\n".join((first,second,summary))
    assert bool(bd._interface_omission_reason(t,c,errors,diagnostic_path=path)) == accepted
