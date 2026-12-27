"""Pure source recognition: a canonical free-running clock is not a waiver."""
import pytest
import spec_coverage_check as coverage

INIT_RTL = """module Parcel(input clk, input [2:0] d, output reg [2:0] q);
initial q=0; always @(posedge clk) q <= d; endmodule"""
RESET_RTL = """module Parcel(input clk, input wipe_n, input [2:0] d, output reg [2:0] q);
always @(posedge clk or negedge wipe_n) begin if(!wipe_n) q <= 0; else q <= d; end endmodule"""
INIT = """module tb; reg clk=0; reg [2:0] d; wire [2:0] q;
Parcel dut(.clk(clk),.d(d),.q(q)); always #5 clk=~clk;
initial begin d=3'd5; #1; if(q !== 3'd0) $fatal(1);
@(posedge clk); #1; if(q !== 3'd5) $fatal(1); $finish; end endmodule"""
RESET = """module tb; reg clk=0; reg wipe_n; reg [2:0] d; wire [2:0] q;
Parcel dut(.clk(clk),.wipe_n(wipe_n),.d(d),.q(q)); always #5 clk=~clk;
initial begin wipe_n=1; d=3'd5; @(posedge clk); #1; if(q !== 3'd5) $fatal(1);
#1; wipe_n=0; #1; if(q !== 3'd0) $fatal(1); #1; wipe_n=1; d=3'd6;
@(posedge clk); #1; if(q !== 3'd6) $fatal(1); $finish; end endmodule"""


def attributed(kind, rtl, tb):
    source = ("Initial state q=0 before first clock edge." if kind == "initial_state" else
              'Asynchronous active-low reset signal "wipe_n" clears q to zero.')
    item, = [item for item in coverage.extract_checklist(source) if item.kind == kind]
    coverage.attribute_coverage([item], tb, [], rtl_text=rtl)
    return item.covered


@pytest.mark.parametrize("tb", [INIT, INIT.replace("@(posedge clk); #1;", "#5;")])
def test_periodic_initial_bound_preclock(tb):
    assert attributed("initial_state", INIT_RTL, tb)


def test_periodic_async_reset_off_edge_and_recovery():
    assert attributed("reset", RESET_RTL, RESET)


@pytest.mark.parametrize("tb", [
    INIT.replace("if(q !== 3'd0) $fatal(1);", "if(d !== 3'd5) $fatal(1);"),
    INIT.replace("if(q !== 3'd0) $fatal(1);", "if(q !== 3'd0) $display(\"wrong\");"),
    INIT.replace("#1; if(q !== 3'd0)", "#5; if(q !== 3'd0)"),
    INIT.replace("reg clk=0", "reg clk=1"),
    INIT.replace("always #5 clk=~clk;", "always #5 clk=~clk; always #7 clk=~clk;"),
    INIT.replace("always #5 clk=~clk;", "always #5 clk=~clk; assign clk=d[0];"),
    INIT.replace("d=3'd5; #1", "d=3'd5; clk=0; #1"),
    INIT.replace("always #5 clk=~clk;", "always #5.5 clk=~clk;"),
    INIT.replace("@(posedge clk);", "@(posedge d[0]);"),
    INIT.replace("#1; if(q !== 3'd0)", "#0.1; if(q !== 3'd0)"),
    INIT.replace("d=3'd5; #1;", "d=3'd5; force q=0; #1;"),
])
def test_periodic_initial_unproven_or_racy_is_not_credited(tb):
    assert not attributed("initial_state", INIT_RTL, tb)


def test_periodic_initial_unobserved_output_is_not_credited():
    rtl = INIT_RTL.replace("output reg [2:0] q)", "output reg [2:0] q, output wire spare)").replace("endmodule", "assign spare=0; endmodule")
    tb = INIT.replace("wire [2:0] q;", "wire [2:0] q; wire spare;").replace(".q(q))", ".q(q),.spare(spare))")
    assert not attributed("initial_state", rtl, tb)


@pytest.mark.parametrize("tb", [
    RESET.replace("if(q !== 3'd0) $fatal(1);", ""),
    RESET.replace("if(q !== 3'd6) $fatal(1);", ""),
    RESET.replace("if(q !== 3'd0) $fatal(1);", "if(q !== 3'd0) $display(\"wrong\");"),
    RESET.replace("#1; wipe_n=0;", "#4; wipe_n=0;"),
    RESET.replace("always #5 clk=~clk;", "always #5 clk=~clk; always #7 clk=~clk;"),
    RESET.replace("@(posedge clk); #1; if(q !== 3'd5)", "@(posedge clk); wipe_n=0; #1; if(q !== 3'd5)"),
])
def test_periodic_reset_missing_or_racy_is_not_credited(tb):
    assert not attributed("reset", RESET_RTL, tb)


def test_periodic_exact_uppercase_clock_binding_is_valid():
    import re
    rtl = re.sub(r"\bclk\b", "CLK", INIT_RTL)
    tb = re.sub(r"\bclk\b", "CLK", INIT)
    assert attributed("initial_state", rtl, tb)


@pytest.mark.parametrize("tb", [
    INIT.replace("always #5 clk=~clk", "reg CLK=0; always #5 CLK=~CLK"),
    INIT.replace("always #5 clk=~clk", "reg CLK; always #5 CLK=~CLK"),
    INIT.replace("@(posedge clk)", "@(posedge CLK)"),
    INIT.replace(".clk(clk)", ".CLK(clk)"),
    INIT.replace("if(q !== 3'd0)", "if(Q !== 3'd0)"),
    INIT.replace("clk=~clk", "clk=~CLK"),
])
def test_periodic_case_distinct_signal_is_not_evidence(tb):
    assert not attributed("initial_state", INIT_RTL, tb)


def test_periodic_named_formal_and_actual_distinct_case_namespaces():
    import re
    tb = re.sub(r"\bclk\b", "CLK", INIT).replace(".CLK(CLK)", ".clk(CLK)")
    tb = re.sub(r"\bq\b", "Q", tb).replace(".Q(Q)", ".q(Q)")
    assert attributed("initial_state", INIT_RTL, tb)
    assert not attributed("initial_state", INIT_RTL, tb.replace("@(posedge CLK)", "@(posedge clk)"))
    assert not attributed("initial_state", INIT_RTL, tb.replace("if(Q !== 3'd0)", "if(q !== 3'd0)"))
    assert not attributed("initial_state", INIT_RTL, tb.replace(".clk(CLK)", ".CLK(CLK)"))


@pytest.mark.parametrize("rtl", [
    RESET_RTL.replace("always @", "reg [2:0] Q; always @").replace("q <=", "Q <="),
    RESET_RTL.replace("always @", "wire [2:0] D=0; always @").replace("q <= d", "q <= D"),
    RESET_RTL.replace("always @", "reg [2:0] Q; always @").replace("else q <= d", "else Q <= d"),
])
def test_periodic_reset_case_distinct_internal_rtl_not_bound(rtl):
    assert not attributed("reset", rtl, RESET)


def test_periodic_reset_exact_uppercase_formals_valid():
    import re
    rtl = re.sub(r"\bq\b", "Q", re.sub(r"\bd\b", "D", RESET_RTL))
    tb = re.sub(r"\bq\b", "Q", re.sub(r"\bd\b", "D", RESET))
    assert attributed("reset", rtl, tb)


SYNC_RTL = RESET_RTL.replace(" or negedge wipe_n", "")
SYNC_TB = RESET.replace("#1; wipe_n=0; #1; if(q !== 3'd0) $fatal(1);", "#1; wipe_n=0; #1; if(q !== 3'd5) $fatal(1); @(posedge clk); #1; if(q !== 3'd0) $fatal(1);")


@pytest.mark.parametrize("rtl,expected", [
    (SYNC_RTL, True),
    (SYNC_RTL.replace("always @", "reg [2:0] Q; always @").replace("q <=", "Q <="), False),
    (SYNC_RTL.replace("always @", "wire [2:0] D=0; always @").replace("q <= d", "q <= D"), False),
])
def test_periodic_synchronous_reset_exact_source_binding(rtl, expected):
    source = 'Synchronous active-low reset signal "wipe_n" clears q to zero.'
    item, = [item for item in coverage.extract_checklist(source) if item.kind == "reset"]
    coverage.attribute_coverage([item], SYNC_TB, [], rtl_text=rtl)
    assert item.covered is expected


@pytest.mark.parametrize("rtl,tb", [
    (INIT_RTL.replace("initial q=0;", "wire CLK=d[0]; always @(posedge CLK) q<=0;"), INIT.replace("d=3'd5; #1;", "d=3'd0; #1; d=3'd5; #1;")),
    (INIT_RTL.replace("initial q=0;", "reg CLK=0; initial begin #1 CLK=1; end always @(posedge CLK) q<=0;"), INIT.replace("#1; if(q !== 3'd0)", "#2; if(q !== 3'd0)")),
    (INIT_RTL.replace("initial q=0;", "wire CLK=d[0]; always @(posedge (CLK)) q<=0;"), INIT.replace("d=3'd5; #1;", "d=3'd0; #1; d=3'd5; #1;")),
])
def test_periodic_preclock_other_case_or_unresolved_source_edge_not_credited(rtl,tb):
    assert not attributed("initial_state", rtl, tb)
