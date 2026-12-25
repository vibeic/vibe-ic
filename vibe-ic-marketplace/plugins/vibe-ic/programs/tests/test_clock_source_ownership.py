"""Neutral structural source clock ownership, with native measured periods."""
import hashlib
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import spec_coverage_check as SC
from benchmark_dispatch import _program_review_obligation_contract, _program_review_coverage_result

RTL="""module neutral_pair(input reference_clk,input sampling_clk,output y);
assign y=reference_clk ^ sampling_clk;
endmodule
"""
TB="""`timescale 1ns/1ps
module tb;
reg a=0,b=0; wire y; realtime ta,tb_stamp;
neutral_pair dut(.reference_clk(a),.sampling_clk(b),.y(y));
always #12.5 a=~a;
always #20 b=~b;
initial begin
@(posedge a); ta=$realtime; @(posedge a);
if (($realtime-ta)!=25)$fatal(1,"reference");
@(posedge b); tb_stamp=$realtime; @(posedge b);
if (($realtime-tb_stamp)!=40)$fatal(1,"sampling");
$display("NATIVE_TEST_CONDITION_PASS");$finish;
end
endmodule
"""
DIRECT="The reference clock frequency is 40 MHz and sampling clock frequency is 25 MHz."
LABELS="- Reference Clock Frequency (`reference_clk`): 40 MHz\n- Sampling Clock Frequency (`sampling_clk`): 25 MHz"
CAPTION="Diagram caption: reference_clk = 40 MHz, sampling_clk = 25 MHz"
SECTION="Measurement setup:\n"+DIRECT+"\n"+LABELS+"\n"+CAPTION

def native(tmp_path, tb=TB):
    rtl=tmp_path/"design.sv";challenge=tmp_path/"challenge.sv";output=tmp_path/"proof.vvp"
    rtl.write_text(RTL);challenge.write_text(tb)
    proc=subprocess.run(["iverilog","-g2012","-s","tb","-o",str(output),str(rtl),str(challenge)],capture_output=True,text=True,timeout=20)
    (tmp_path/"compile.log").write_text(proc.stdout+proc.stderr)
    assert proc.returncode==0
    proc=subprocess.run(["vvp",str(output)],capture_output=True,text=True,timeout=20)
    (tmp_path/"simulation.log").write_text(proc.stdout+proc.stderr)
    assert proc.returncode==0 and "NATIVE_TEST_CONDITION_PASS" in proc.stdout
    return {"rtl_paths":[str(rtl)]}, [{"path":str(challenge),"sha256":hashlib.sha256(tb.encode()).hexdigest()}]

def clock_rows(source,tb=TB):
    return [x for x in SC.run({"user_prompt":source},RTL,tb,None,True)["items"]
            if x["kind"]=="clock_frequency"]

def test_exact_scoped_duplicate_label_and_caption_retains_all_source_spans(tmp_path):
    candidate,challenges=native(tmp_path)
    prompt=SECTION+"\n- Reference Clock Frequency (`reference_clk`): 40 MHz"
    rows=clock_rows(prompt)
    assert len(rows)==2 and all(x["covered"] for x in rows)
    by_rate={x["coverage_tokens"][0]:x for x in rows}
    assert [len(by_rate[n]["clock_evidence_occurrences"]) for n in ("40","25")]==[4,3]
    for rate,row in by_rate.items():
        assert row["clock_source_scope"]["heading"]=="Measurement setup:"
        for span in row["clock_evidence_occurrences"]:
            a,b=span["rate_span"]
            assert prompt[a:b]==rate+" MHz"
    contract=_program_review_obligation_contract(prompt,candidate)
    clock_contract=[x for x in contract["obligations"] if x["kind"]=="clock_frequency"]
    assert len(clock_contract)==2 and all(x["clock_evidence_occurrences"] for x in clock_contract)
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="PASS"

@pytest.mark.parametrize("source",[
    "Measurement setup:\n- Reference Clock Frequency (`sampling_clk`): 40 MHz",
    "Measurement setup:\n- Unknown Clock Frequency (`unknown_clk`): 40 MHz",
    "Measurement setup:\n- Sampling Clock Frequency (`sampling_clk`): 40 MHz",
    "Measurement setup:\n- Reference Clock Frequency (`reference_clk`): 40 MHz if enabled",
    "During startup:\n- Reference Clock Frequency (`reference_clk`): 40 MHz",
    LABELS,
    CAPTION,
])
def test_wrong_unknown_unscoped_conditional_labels_do_not_earn_coverage(tmp_path,source):
    candidate,challenges=native(tmp_path)
    rows=clock_rows(source)
    assert rows and all(not x["covered"] for x in rows)
    assert _program_review_coverage_result(source,candidate,challenges)["status"]=="FAIL"

def test_unconditional_and_scoped_separate_and_conflicts_retained(tmp_path):
    candidate,challenges=native(tmp_path)
    prompt=DIRECT+"\n\n"+SECTION+"\n- Reference Clock Frequency (`reference_clk`): 25 MHz"
    rows=clock_rows(prompt)
    assert len(rows)==5
    assert sum(x["covered"] for x in rows)==4
    contract=_program_review_obligation_contract(prompt,candidate)
    clock_ids=[x["id"] for x in contract["obligations"] if x["kind"]=="clock_frequency"]
    assert len(clock_ids)==len(set(clock_ids))==5
    coverage=_program_review_coverage_result(prompt,candidate,challenges)
    assert coverage["status"]=="FAIL"

def test_two_separate_same_title_test_sections_never_merge(tmp_path):
    candidate,challenges=native(tmp_path)
    prompt="Measurement setup:\n"+LABELS+"\n\nMeasurement setup:\n"+LABELS
    rows=clock_rows(prompt)
    assert len(rows)==4 and all(x["covered"] for x in rows)
    contract=_program_review_obligation_contract(prompt,candidate)
    ids=[x["id"] for x in contract["obligations"] if x["kind"]=="clock_frequency"]
    assert len(ids)==len(set(ids))==4

def test_same_rate_different_owner_cannot_merge(tmp_path):
    candidate,challenges=native(tmp_path)
    prompt="Measurement setup:\n"+LABELS.replace("25 MHz","40 MHz")
    rows=clock_rows(prompt)
    assert len(rows)==2 and sum(x["covered"] for x in rows)==1
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="FAIL"


def test_unparsed_shared_section_preceding_row_keeps_later_label_unresolved(tmp_path):
    candidate,challenges=native(tmp_path)
    prompt="Measurement setup:\nDuring standby, the reference clock frequency is 40 MHz.\n- Sampling Clock Frequency (sampling_clk): 25 MHz"
    rows=clock_rows(prompt)
    assert len(rows)==2 and all(not x["covered"] for x in rows)
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="FAIL"


@pytest.mark.parametrize("prefix", [
    "During standby:\n",
    "During standby:\n\n",
    "## Standby mode\n",
    "During standby only.\n",
])
def test_enclosing_narrative_not_discarded_by_test_heading(tmp_path, prefix):
    candidate,challenges=native(tmp_path)
    prompt=prefix+"Measurement setup:\n"+LABELS
    rows=clock_rows(prompt)
    assert len(rows)==2 and all(not row["covered"] for row in rows)
    for row in rows:
        assert row["clock_source_scope"]["unresolved_enclosing_source"]["source_start"]==0
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="FAIL"


@pytest.mark.parametrize("row", [
    "During standby reference clock frequency is 40 MHz.",
    "Unknown reference clock frequency is 40 MHz.",
    "- Unknown Clock Frequency (unknown_clk): 40 MHz",
    "Diagram caption: unknown_clk = 40 MHz, reference_clk = 40 MHz",
])
def test_prior_rate_subject_must_bind_actual_port(tmp_path,row):
    candidate,challenges=native(tmp_path)
    prompt="Measurement setup:\n"+row+"\n- Sampling Clock Frequency (sampling_clk): 25 MHz"
    rows=clock_rows(prompt)
    assert rows and all(not x["covered"] for x in rows if x["coverage_tokens"][0]=="25")
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="FAIL"


def test_invalid_preceding_source_cannot_be_erased_by_duplicate_merge(tmp_path):
    candidate,challenges=native(tmp_path)
    prompt=("Measurement setup:\n"+LABELS
            +"\nUnknown reference clock frequency is 40 MHz."
            +"\n- Sampling Clock Frequency (`sampling_clk`): 25 MHz")
    rows=clock_rows(prompt)
    sampling=[x for x in rows if x["coverage_tokens"][0]=="25"]
    assert sampling and any(not x["covered"] for x in sampling)
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="FAIL"


def test_known_preceding_source_retains_native_binding(tmp_path):
    candidate,challenges=native(tmp_path)
    prompt="Measurement setup:\nThe reference clock frequency is 40 MHz.\n- Sampling Clock Frequency (sampling_clk): 25 MHz"
    rows=clock_rows(prompt)
    assert len(rows)==2 and all(x["covered"] for x in rows)
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="PASS"


@pytest.mark.parametrize("separator", ["During standby:\n", "During standby:\n\n", "\n"])
def test_intervening_unknown_context_does_not_revert_to_unconditional_clock(tmp_path,separator):
    candidate,challenges=native(tmp_path)
    prompt="Measurement setup:\n"+separator+DIRECT
    rows=clock_rows(prompt)
    assert len(rows)==2 and all(not row["covered"] for row in rows)
    assert _program_review_coverage_result(prompt,candidate,challenges)["status"]=="FAIL"
