"""Initialized declarations share their packed width; spelling must not hide real witnesses."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spec_coverage_check as cov

RTL = """module storage(input clock_i, value_i, choose, output reg result_o);
always @(posedge clock_i) if(choose) result_o<=0;else result_o<=value_i;
endmodule"""
SPEC = "A storage element with active high synchronous reset, storing input data on each rising clock edge."
WITNESS = """module bench;
{decl}
wire value_o;
storage instance0(.clock_i(tick),.value_i(datum),.choose(control),.result_o(value_o));
initial begin
datum=1;control=0;#1;tick=1;#1;if(value_o!==1'b1)$fatal(1);
tick=0;#1;control=1;#1;if(value_o!==1'b1)$fatal(1);
#1;tick=1;#1;if(value_o!==1'b0)$fatal(1);
tick=0;#1;control=0;#1;if(value_o!==1'b0)$fatal(1);
#1;tick=1;#1;if(value_o!==1'b1)$fatal(1);
$finish;
end
endmodule"""
GROUPED = "reg tick=0,datum=1,control=0;"
SEPARATE = "reg tick=0;reg datum=1;reg control=0;"

def reset_covered(tb):
    return next(x["covered"] for x in cov.run({"user_prompt":SPEC},RTL,tb,None,True)["items"] if x["kind"]=="reset")

def test_grouped_literal_widths_match_separate():
    assert cov._rtl_declared_widths("reg [6:0] x=7'd3, y=7'd5, z;") == {"x":7,"y":7,"z":7}
    assert cov._rtl_declared_widths(GROUPED) == cov._rtl_declared_widths(SEPARATE)

def test_same_native_reset_witness_spelling():
    assert reset_covered(WITNESS.format(decl=SEPARATE))
    assert reset_covered(WITNESS.format(decl=GROUPED))

def test_missing_recovery_is_not_credited():
    assert not reset_covered(WITNESS.format(decl=GROUPED).replace("#1;tick=1;#1;if(value_o!==1'b1)$fatal(1);\n$finish;", "$finish;"))

def test_no_forged_width_from_comment_or_string_or_unknown_range():
    assert cov._rtl_declared_widths('/* reg a=1,b=2; */ $display("reg c=1,d=2;"); reg [N-1:0] e=1,f=2;') == {}
