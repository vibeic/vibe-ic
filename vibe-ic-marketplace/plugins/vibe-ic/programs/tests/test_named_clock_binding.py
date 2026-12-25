"""Neutral multi-clock source obligation binding and native period proof."""
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import spec_coverage_check as SC

RTL = """module bridge(input src_clk,input dst_clk,output y);
assign y=src_clk ^ dst_clk;
endmodule
"""
PROMPT = ("The source clock frequency of 80 MHz and destination clock "
          "frequency of 200 MHz are required.")
TB = """`timescale 1ns/1ps
module tb;
reg a=0,b=0; wire y;
realtime ta,tb_stamp;
bridge dut(.src_clk(a),.dst_clk(b),.y(y));
always #6.25 a = ~a;
always #2.5 b = ~b;
initial begin
@(posedge a); ta=$realtime; @(posedge a);
if (($realtime-ta)!=12.5) $fatal(1,"source period");
@(posedge b); tb_stamp=$realtime; @(posedge b);
if (($realtime-tb_stamp)!=5) $fatal(1,"destination period");
$display("NATIVE_NAMED_CLOCK_PASS");
$finish;
end
endmodule
"""

def check(rate, prompt=PROMPT, rtl=RTL, tb=TB):
    item = SC.ChecklistItem(kind="clock_frequency",
                            requirement=f"clock frequency: {rate} MHz",
                            evidence=prompt, coverage_tokens=[str(rate),"MHz"])
    return SC._tb_proves_clock_frequency(item, tb, rtl)[0]


def native(tmp_path, rtl=RTL,tb=TB):
    d=tmp_path/"design.sv";t=tmp_path/"tb.sv";o=tmp_path/"sim.vvp"
    d.write_text(rtl);t.write_text(tb)
    result=subprocess.run(["iverilog","-g2012","-s","tb","-o",str(o),str(d),str(t)],capture_output=True,text=True,timeout=15)
    (tmp_path/"compile.log").write_text(result.stdout+result.stderr)
    assert result.returncode==0,result.stdout+result.stderr
    result=subprocess.run(["vvp",str(o)],capture_output=True,text=True,timeout=15)
    (tmp_path/"simulation.log").write_text(result.stdout+result.stderr)
    return result


def test_named_pair_both_rates_bound_to_their_own_ports(tmp_path):
    result=native(tmp_path)
    assert result.returncode==0 and "NATIVE_NAMED_CLOCK_PASS" in result.stdout
    assert check(80) and check(200)


def test_swapped_subjects_fail_despite_native_tb_passing(tmp_path):
    result=native(tmp_path)
    assert result.returncode==0
    prompt="The source clock frequency of 200 MHz and destination clock frequency of 80 MHz are required."
    assert not check(80,prompt) and not check(200,prompt)


def test_unknown_named_subject_does_not_fall_back_by_frequency(tmp_path):
    result=native(tmp_path)
    assert result.returncode==0
    assert not check(80,"The unknown clock frequency is 80 MHz.")
    assert not check(80,"The input unknown clock frequency is 80 MHz.")


def test_competing_alias_ports_are_ambiguous(tmp_path):
    rtl=RTL.replace("input dst_clk","input source_clock,input dst_clk")
    tb=TB.replace("wire y;","wire y;reg c=0;").replace(".dst_clk(b)",".source_clock(c),.dst_clk(b)").replace("always #2.5 b", "always #6.25 c=~c;\nalways #2.5 b")
    result=native(tmp_path,rtl,tb)
    assert result.returncode==0
    assert not check(80,rtl=rtl,tb=tb)
    assert check(200,rtl=rtl,tb=tb)


def test_bad_native_period_remains_uncovered(tmp_path):
    tb=TB.replace("!=12.5","!=13")
    result=native(tmp_path,tb=tb)
    assert result.returncode!=0
    assert not check(80,tb=tb)


def test_missing_fatal_or_unqualified_multiple_inputs_stay_uncovered():
    assert not check(80,tb=TB.replace('$fatal(1,"source period")','$display("source period")'))
    assert not check(80,"The clock frequency is 80 MHz.")


@pytest.mark.parametrize("prompt,rate", [
    ("The input unknown clock: 80 MHz.",80),
    ("The input unknown clock shall run at 80 MHz.",80),
    ("The input source clock and destination clock both run at 80 MHz.",80),
    ("The input source clock and destination clock are 200 MHz.",200),
    ("The input source clock and destination clocks shall run at 80 MHz.",80),
    ("The input source clock frequency is 80 MHz and 200 MHz.",200),
])
def test_named_or_competing_scope_cannot_fall_back_to_another_port(tmp_path,prompt,rate):
    assert native(tmp_path).returncode==0
    assert not check(rate,prompt)
    report=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    found=[it for it in report["items"] if it["kind"]=="clock_frequency"
           and it["coverage_tokens"][0]==str(rate)]
    assert len(found)==1 and not found[0]["covered"] and report["blocked"]


def test_two_named_targets_survive_distinct_rate_delimiters():
    report=SC.run({"user_prompt":PROMPT},RTL,TB,None,True)
    found=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(found)==2 and all(it["covered"] for it in found)
    assert not report["blocked"]


@pytest.mark.parametrize("join", [". The ", " and "])
def test_same_rate_two_named_clocks_do_not_merge_or_erase_failure(tmp_path,join):
    from benchmark_dispatch import _program_review_obligation_contract,_program_review_coverage_result
    import hashlib
    prompt=f"The source clock frequency of 80 MHz{join}destination clock frequency of 80 MHz."
    rtl=tmp_path/"design.sv";rtl.write_text(RTL)
    challenge=tmp_path/"challenge.sv";challenge.write_text(TB)
    candidate={"rtl_paths":[str(rtl)]}
    report=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==2 and sum(it["covered"] for it in rows)==1 and report["blocked"]
    assert native(tmp_path).returncode==0
    contract=_program_review_obligation_contract(prompt,candidate)
    ids=[x["id"] for x in contract["obligations"] if x["kind"]=="clock_frequency"]
    assert len(ids)==2 and len(set(ids))==2
    coverage=_program_review_coverage_result(prompt,candidate,[{"path":str(challenge),"sha256":hashlib.sha256(TB.encode()).hexdigest()}])
    assert coverage["status"] == "FAIL"
    gaps=[it["id"] for it in coverage["blocking_gap_items"] if it["kind"]=="clock_frequency"]
    assert len(gaps)==1 and gaps[0] in ids
    assert set(coverage["covered_by_challenge"]) & set(ids) == set(ids)-set(gaps)


def test_same_rate_both_native_measured_positive(tmp_path):
    tb=TB.replace("always #2.5 b","always #6.25 b").replace("!=5)","!=12.5)")
    assert native(tmp_path,tb=tb).returncode==0
    prompt="The source clock frequency is 80 MHz and destination clock frequency is 80 MHz."
    report=SC.run({"user_prompt":prompt},RTL,tb,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==2 and all(it["covered"] for it in rows) and not report["blocked"]


@pytest.mark.parametrize("prompt",[
    "Both input clocks shall run at 80 MHz.",
    "All input clocks must operate at 80 MHz.",
    "The input clocks are 80 MHz.",
    "Use 80 MHz input clocks.",
])
def test_plural_clock_group_requires_each_actual_clock(tmp_path,prompt):
    assert native(tmp_path).returncode==0
    report=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==1 and not rows[0]["covered"] and report["blocked"]
    both=TB.replace("always #2.5 b","always #6.25 b").replace("!=5)","!=12.5)")
    assert native(tmp_path,tb=both).returncode==0
    report=SC.run({"user_prompt":prompt},RTL,both,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==1 and rows[0]["covered"] and not report["blocked"]


@pytest.mark.parametrize("prompt,result",[
    ("An 80 MHz unknown clock is required.",False),
    ("Use an 80 MHz destination clock.",False),
    ("An 80 MHz input destination clock is required.",False),
    ("Use an 80 MHz source clock.",True),
    ("An 80 MHz input src_clk is required.",True),
    ("Use 80 MHz for the source clock.",True),
])
def test_rate_before_clock_subject_never_credits_another_port(tmp_path,prompt,result):
    assert native(tmp_path).returncode==0
    report=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==1 and rows[0]["covered"]==result
    assert report["blocked"]== (not result)


def test_plural_group_with_unbound_third_port_cannot_pass(tmp_path):
    rtl=RTL.replace("input dst_clk","input third_clk,input dst_clk")
    # Native elaboration leaves the third input unconnected; first two valid
    # clock proofs still cannot satisfy the declared whole group.
    both=TB.replace("always #2.5 b","always #6.25 b").replace("!=5)","!=12.5)")
    assert native(tmp_path,rtl=rtl,tb=both).returncode==0
    assert not check(80,"All input clocks must operate at 80 MHz.",rtl,both)
    assert not check(80,"Both input clocks must operate at 80 MHz.",rtl,both)


@pytest.mark.parametrize("prompt",[
    "Three input clocks shall run at 80 MHz.",
    "At least three input clocks must run at 80 MHz.",
    "Neither input clocks shall run at 80 MHz.",
    "None of the input clocks shall run at 80 MHz.",
    "Exactly two input clocks must run at 80 MHz.",
    "One of the input clocks must run at 80 MHz.",
    "All input clocks shall run at 80 MHz except one.",
    "Zillion input clocks shall run at 80 MHz.",
    "The input clocks shall not run at 80 MHz.",
])
def test_unsupported_cardinality_negation_not_credited_even_if_all_native_clocks_match(tmp_path,prompt):
    both=TB.replace("always #2.5 b","always #6.25 b").replace("!=5)","!=12.5)")
    assert native(tmp_path,tb=both).returncode==0
    report=SC.run({"user_prompt":prompt},RTL,both,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==1 and not rows[0]["covered"] and report["blocked"]


@pytest.mark.parametrize("prompt",[
    "Each input clock shall run at 80 MHz.",
    "Each of the input clocks shall run at 80 MHz.",
    "Both input clocks shall run at 80 MHz.",
    "All of the input clocks shall run at 80 MHz.",
    "Input clocks shall run at 80 MHz.",
])
def test_supported_group_quantifiers_need_all_proofs(tmp_path,prompt):
    both=TB.replace("always #2.5 b","always #6.25 b").replace("!=5)","!=12.5)")
    assert native(tmp_path,tb=both).returncode==0
    assert check(80,prompt,tb=both)
    assert not check(80,prompt)


@pytest.mark.parametrize("join", [". The ", " and "])
def test_unnamed_input_output_same_rate_obligations_are_directional(tmp_path,join):
    from benchmark_dispatch import _program_review_obligation_contract,_program_review_coverage_result
    import hashlib
    rtl="""module rate_link(input in_clk,output reg out_clk);
initial out_clk=0;
always @(posedge in_clk) out_clk<=~out_clk;
endmodule
"""
    tb="""`timescale 1ns/1ps
module tb;
reg a=0; wire b; realtime ta,ts;
rate_link dut(.in_clk(a),.out_clk(b));
always #6.25 a=~a;
initial begin
@(posedge a); ta=$realtime; @(posedge a);
if(($realtime-ta)!=12.5)$fatal(1,"input period");
@(posedge b); ts=$realtime; @(posedge b);
if(($realtime-ts)!=25)$fatal(1,"output period");
$finish;
end
endmodule
"""
    prompt=f"The input clock frequency is 80 MHz{join}output clock frequency is 80 MHz."
    result=native(tmp_path,rtl,tb)
    assert result.returncode==0
    report=SC.run({"user_prompt":prompt},rtl,tb,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==2 and sum(it["covered"] for it in rows)==1 and report["blocked"]
    rtl_path=tmp_path/"design.sv"; tb_path=tmp_path/"tb.sv"
    candidate={"rtl_paths":[str(rtl_path)]}
    ids=[x["id"] for x in _program_review_obligation_contract(prompt,candidate)["obligations"] if x["kind"]=="clock_frequency"]
    assert len(ids)==2 and len(set(ids))==2
    coverage=_program_review_coverage_result(prompt,candidate,[{"path":str(tb_path),"sha256":hashlib.sha256(tb.encode()).hexdigest()}])
    gaps=[item for item in coverage["blocking_gap_items"] if item["kind"]=="clock_frequency"]
    assert coverage["status"]=="FAIL" and len(gaps)==1
    assert gaps[0]["id"] in ids
    assert set(coverage["covered_by_challenge"]) & set(ids) == set(ids)-{gaps[0]["id"]}
    positive_rtl="module rate_link(input in_clk,output out_clk);assign out_clk=in_clk;endmodule"
    positive_tb=tb.replace("!=25)","!=12.5)")
    assert native(tmp_path,positive_rtl,positive_tb).returncode==0
    positive=SC.run({"user_prompt":prompt},positive_rtl,positive_tb,None,True)
    rows=[it for it in positive["items"] if it["kind"]=="clock_frequency"]
    # The existing worked-example extractor may also read the same-clause
    # wording as an example. This test checks only clock obligation identity;
    # it does not waive that unrelated pre-existing obligation.
    assert len(rows)==2 and all(it["covered"] for it in rows)


@pytest.mark.parametrize("prompt",[
    "The source clock shall not run at 80 MHz.",
    "The source clock must never operate at 80 MHz.",
    "The source clock shall operate below 80 MHz.",
    "The source clock operates at 80 MHz only when enable is asserted.",
    "The source clock must operate at 80 MHz if enabled.",
    "If enable is asserted, the source clock shall run at 80 MHz.",
    "The source clock shall run at 80 MHz to 200 MHz.",
    "The source clock operates at 80 MHz or 200 MHz.",
    "The source clock shall run at approximately 80 MHz.",
    "The source clock shall run at >= 80 MHz.",
    "Use an 80 MHz source clock only when enabled.",
    "An 80 MHz source clock is not required.",
])
def test_named_non_equality_or_conditional_source_never_credits_exact_native_rate(tmp_path,prompt):
    assert native(tmp_path).returncode==0
    report=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert rows and all(not it["covered"] for it in rows) and report["blocked"]


@pytest.mark.parametrize("prompt",[
    "The source clock must run at 80 MHz.",
    "The source clock frequency is 80 MHz.",
    "The source clock: 80 MHz.",
    "Use an 80 MHz source clock.",
    "An 80 MHz source clock is required.",
])
def test_named_positive_exact_relations_still_cover_native_rate(tmp_path,prompt):
    assert native(tmp_path).returncode==0
    assert check(80,prompt)


@pytest.mark.parametrize("prompt,expected",[
    ("The source clock must run at 80 MHz and destination clock shall not run at 200 MHz.",
     {"80":True,"200":False}),
    ("The source clock must not run at 80 MHz and destination clock shall run at 200 MHz.",
     {"80":False,"200":True}),
    ("When enabled, the source clock must run at 80 MHz and destination clock shall run at 200 MHz.",
     {"80":False,"200":False}),
])
def test_multi_rate_occurrence_scope_preserves_separate_positive_and_negative_targets(tmp_path,prompt,expected):
    assert native(tmp_path).returncode==0
    report=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows={it["coverage_tokens"][0]:it["covered"] for it in report["items"] if it["kind"]=="clock_frequency"}
    assert rows==expected and report["blocked"]


def test_group_conditional_not_credited_even_when_all_clocks_match(tmp_path):
    both=TB.replace("always #2.5 b","always #6.25 b").replace("!=5)","!=12.5)")
    assert native(tmp_path,tb=both).returncode==0
    assert not check(80,"Both input clocks must run at 80 MHz only when enabled.",tb=both)


@pytest.mark.parametrize("prompt",[
    "The backup source clock frequency is 80 MHz.",
    "The auxiliary source clock is 80 MHz.",
    "Use an 80 MHz auxiliary source clock.",
    "The source clock frequency is 80 MHz in low-power mode.",
    "The source clock frequency is 80 MHz during startup.",
    "The source clock frequency is 80 MHz until reset.",
    "An 80 MHz source clock is required during startup.",
    "Use 80 MHz for the source clock in low-power mode.",
    "The source clock frequency is 80 MHz, then stop at reset.",
    "Both input clocks must run at 80 MHz during startup.",
])
def test_whole_clause_named_or_group_scope_does_not_drop_modifiers(tmp_path,prompt):
    both=TB.replace("always #2.5 b","always #6.25 b").replace("!=5)","!=12.5)")
    assert native(tmp_path,tb=both).returncode==0
    report=SC.run({"user_prompt":prompt},RTL,both,None,True)
    rows=[it for it in report["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==1 and not rows[0]["covered"] and report["blocked"]


def test_full_named_subject_binds_entire_identifier(tmp_path):
    rtl=RTL.replace("src_clk","backup_src_clk")
    tb=TB.replace("src_clk","backup_src_clk")
    assert native(tmp_path,rtl,tb).returncode==0
    assert check(80,"The backup source clock frequency is 80 MHz.",rtl,tb)
    assert not check(80,"The source clock frequency is 80 MHz.",rtl,tb)
    assert not check(80,"The auxiliary backup source clock frequency is 80 MHz.",rtl,tb)


def test_reversed_rate_first_exact_dual_clause_native(tmp_path):
    assert native(tmp_path).returncode==0
    prompt="Use an 80 MHz source clock and provide a 200 MHz destination clock."
    r=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows=[it for it in r["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==2 and all(it["covered"] for it in rows) and not r["blocked"]


@pytest.mark.parametrize("prompt",[
    "The backup-clock frequency is 80 MHz.",
    "Use an 80 MHz backup-clock.",
    "Use an 80 MHz destination-clock.",
    "The destination-clock frequency is 80 MHz.",
    "The backup/clock frequency is 80 MHz.",
    "The backup.clock frequency is 80 MHz.",
    "The clock/backup frequency is 80 MHz.",
])
def test_hyphen_or_punctuation_subject_never_falls_back_to_unrelated_clock(tmp_path,prompt):
    assert native(tmp_path).returncode==0
    r=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows=[it for it in r["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==1 and not rows[0]["covered"] and r["blocked"]


def test_hyphenated_full_key_binds_only_exact_declared_port(tmp_path):
    rtl=RTL.replace("src_clk","backup_clk")
    tb=TB.replace("src_clk","backup_clk")
    assert native(tmp_path,rtl,tb).returncode==0
    assert check(80,"The backup-clock frequency is 80 MHz.",rtl,tb)
    assert check(80,"Use an 80 MHz backup-clock.",rtl,tb)
    assert not check(80,"The auxiliary-backup-clock frequency is 80 MHz.",rtl,tb)


@pytest.mark.parametrize("prompt",[
    "During startup source clock runs at 80 MHz and destination clock runs at 200 MHz.",
    "During initialization source clock runs at 80 MHz and destination clock runs at 200 MHz.",
    "The unknown source clock runs at 80 MHz and destination clock runs at 200 MHz.",
])
def test_linked_target_cannot_discard_unresolved_leading_subject(tmp_path,prompt):
    assert native(tmp_path).returncode==0
    r=SC.run({"user_prompt":prompt},RTL,TB,None,True)
    rows=[it for it in r["items"] if it["kind"]=="clock_frequency"]
    assert len(rows)==2 and all(not it["covered"] for it in rows) and r["blocked"]
