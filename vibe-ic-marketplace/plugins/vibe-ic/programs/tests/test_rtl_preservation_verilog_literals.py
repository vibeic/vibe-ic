"""Neutral source preservation regressions for legal Verilog apostrophes."""
from __future__ import annotations
import pathlib
import re
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from rtl_repair_contract import (_normalised_tokens, sha256_text,
                                 validate_preservation_declaration)

SOURCE = """module neutral_counter(input clk, input reset, input [7:0] sample,
    output reg [7:0] result);
always @(posedge clk) begin
    if(reset == 1'b1) result <= 'h0;
    else begin
        result <= result + sample;
    end
end
reg [7:0] ticks;
always @(posedge clk) begin
    if (reset) ticks <= 'h0;
    else begin
        ticks <= ticks + 1'b1;
    end
end
endmodule
"""
CANDIDATE = SOURCE.replace("output reg [7:0] result", "output reg [7:0] result, input wire active").replace("else begin", "else if(active) begin")
QUOTES = ["result <= 'h0;", "result <= result + sample;", "ticks <= 'h0;", "ticks <= ticks + 1'b1;"]

def _declaration(candidate):
    edit = ["output reg [7:0] result", "else begin"]
    return {"schema":"vibeic.rtl_preservation_declaration.v1","sources":[{
        "path":"neutral.v","source_sha256":sha256_text(SOURCE),
        "candidate_sha256":sha256_text(candidate),
        "authorized_edit_regions":[{"start":m.start(),"end":m.end()} for s in edit for m in re.finditer(re.escape(s), SOURCE)],
        "preserved_executable_fragments":[{"id":str(i),"quote":q} for i,q in enumerate(QUOTES)]}]}

def _validate(candidate):
    return validate_preservation_declaration({"neutral.v":SOURCE},
        {"neutral.v":candidate},_declaration(candidate))

def test_based_and_unbased_numeric_tokens_do_not_consume_statements():
    assert _normalised_tokens("q <= 'h0; if (a == 1'b1) q <= 'sd2;") == [
        "q","<","=","'h0",";","if","(","a","=","=","1'b1",")","q","<","=","'sd2",";"]
    assert _normalised_tokens("x='0; y='x; z=8 'h 05; w=4'b?101;") == [
        "x","=","'0",";","y","=","'x",";","z","=","8'h05",";","w","=","4'b?101",";"]

def test_strings_atomic_and_comments_not_confused():
    assert _normalised_tokens('$display("a // b /* c */"); // ignored\nx=1;') == [
        "$","display","(", '"a // b /* c */"',")",";","x","=","1",";"]
    assert _normalised_tokens("$display(\"a b\");") != _normalised_tokens("$display(\"a  b\");")

def test_cast_and_assignment_pattern_apostrophes_are_not_strings():
    assert _normalised_tokens("x = int'(a); y = '{default:'0};") == [
        "x","=","int","'","(","a",")",";","y","=","'","{","default",":","'0","}",";"]

def test_bounded_enable_addition_preserves_original_legal_literals_and_logic():
    report=_validate(CANDIDATE)
    assert report["verdict"]=="PASS",report
    assert [f["status"] for f in report["sources"][0]["fragments"]]==["PRESERVED"]*len(QUOTES)

def test_outside_region_datapath_mutation_still_fails():
    report=_validate(CANDIDATE.replace("result + sample","result - sample"))
    assert report["verdict"]=="FAIL"
    assert any(x["code"]=="UNAUTHORIZED_FRAGMENT_REMOVAL" for x in report["findings"])

def test_outside_region_literal_change_still_fails():
    report=_validate(CANDIDATE.replace("'h0","'h1"))
    assert report["verdict"]=="FAIL"
    assert any(x["code"]=="UNAUTHORIZED_FRAGMENT_REMOVAL" for x in report["findings"])

def test_new_duplicate_fragment_not_accepted_as_preservation():
    report=_validate(CANDIDATE.replace("result + sample;","result + sample; result <= result + sample;"))
    assert report["verdict"]=="FAIL"
