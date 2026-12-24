"""Conservative declared-default ternary width, independent neutral native controls."""
import pathlib
import shutil
import subprocess
import sys
import pytest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parent.parent))
from _specrtl_common import parse_rtl_ports, WIDTH_UNKNOWN

def design(defaults):
    return f"module neutral #({defaults})(output [W-1:0] out); assign out='0; endmodule"

@pytest.mark.parametrize("defaults,expected",[
    ("parameter A=3,parameter B=5,parameter W=(A>B)?A:B",5),
    ("parameter A=7,parameter B=2,parameter W=(A>B)?A:B",7),
    ("parameter A=4,parameter B=4,parameter W=(A>=B)?9:2",9),
    ("parameter W=(3<=2)?9:2",2),
    ("parameter A=3,parameter B=5,parameter W=A<B?A:B",3),
    ("parameter A=3,parameter B=5,parameter W=(A!=B)?A:B",3),
    ("parameter A=3,parameter B=5,parameter U=(A>B)?A:B,parameter W=(U>B)?U:9",9),
])
def test_resolves_actual_declared_default(defaults,expected,tmp_path):
    rtl=design(defaults)
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==expected
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus not available")
    a=tmp_path/"neutral.sv";a.write_text(rtl)
    t=tmp_path/"tb.sv";t.write_text(f"module tb;wire [{expected-1}:0] out;neutral dut(out);initial begin if($bits(dut.out)!={expected})$fatal(1);$finish;end endmodule")
    x=tmp_path/"sim.vvp"
    subprocess.run(["iverilog","-g2012","-s","tb","-o",str(x),str(a),str(t)],check=True)
    subprocess.run(["vvp",str(x)],check=True,timeout=10)

@pytest.mark.parametrize("defaults",[
    "parameter logic [1:0] A=7,parameter B=5,parameter W=(A>B)?A:B",
    "parameter A=3,parameter B=5,parameter logic [1:0] W=(A>B)?A:B",
    "parameter A=3,parameter B=5,parameter W=(A>B)?UNRESOLVED:B",
    "parameter A=3,parameter B=5,parameter W=(A>B)?A+1:B",
    "parameter A=3,parameter B=5,parameter W=(A>B)?32'h1:B",
    "parameter A=-3,parameter B=5,parameter W=(A>B)?A:B",
    "parameter A=3000000000,parameter B=5,parameter W=(A>B)?A:B",
    "parameter A=3,parameter B=5,parameter W=(A>B)?A:((B>1)?B:1)",
    "parameter A=3,parameter B=5,parameter W=A>B)?A:B",
])
def test_unsupported_or_sized_default_stays_unknown(defaults):
    assert parse_rtl_ports(design(defaults),"neutral")[1][0].width==WIDTH_UNKNOWN

def test_existing_nonconditional_arithmetic_unchanged():
    assert parse_rtl_ports(design("parameter A=3,parameter B=5,parameter W=A+B"),"neutral")[1][0].width==8

def test_checklist_does_not_misreport_unknown_width_as_literal_zero():
    import spec_coverage_check as sc
    resolved=design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B")
    unresolved=design("parameter A=3,parameter B=5,parameter W=(A>B)?UNKNOWN:B")
    def width(rtl):
        return next(x.requirement for x in sc.extract_checklist("```verilog\n"+rtl+"\n```") if x.kind=="port")
    assert width(resolved).endswith("width 5")
    assert "width unresolved" in width(unresolved) and "width 0" not in width(unresolved)

@pytest.mark.parametrize("defaults,expected",[
    ("parameter A=3,parameter B=5,parameter W=(A>B)?A:B\n + 1",6),
    ("parameter A=3\n+9,parameter B=5,parameter W=(A>B)?7:2",7),
    ("parameter A=3 /* comment */\n+9,parameter B=5,parameter W=(B>2)?3:2,parameter Z=A+W",15),
    ("parameter A=3,parameter B=5,parameter W=(A>B)?A:B /*suffix*/\n +1",6),
    ("parameter A=3,parameter B=5,parameter W=(A>B)?A:B // continuation\n+1",6),
])
def test_unsupported_complete_rhs_is_unknown_despite_native_width(tmp_path,defaults,expected):
    # A native result shows what complete HDL means; the deliberately narrow
    # default parser must NOT return a value from a truncated first line.
    rtl=design(defaults)
    if "parameter Z=" in defaults:
        rtl=rtl.replace("[W-1:0]","[Z-1:0]")
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus not available")
    a=tmp_path/"neutral.sv";a.write_text(rtl)
    t=tmp_path/"tb.sv";t.write_text(f"module tb;wire [{expected-1}:0] out;neutral dut(out);initial begin if($bits(dut.out)!={expected})$fatal(1);$finish;end endmodule")
    x=tmp_path/"sim.vvp"
    subprocess.run(["iverilog","-g2012","-s","tb","-o",str(x),str(a),str(t)],check=True)
    subprocess.run(["vvp",str(x)],check=True,timeout=10)

def test_nested_localparam_cannot_pay_unparsed_grouped_header(tmp_path):
    rtl="""module neutral #(parameter D=1, A=3, parameter W=(A>5)?7:2)(output [W-1:0] out);
 assign out='0;
 generate if(D) begin : nested localparam A=9; end endgenerate
 endmodule"""
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus not available")
    a=tmp_path/"neutral.sv";a.write_text(rtl)
    t=tmp_path/"tb.sv";t.write_text("module tb;wire[1:0] out;neutral dut(out);initial begin if($bits(dut.out)!=2)$fatal(1);$finish;end endmodule")
    x=tmp_path/"sim.vvp"
    subprocess.run(["iverilog","-g2012","-s","tb","-o",str(x),str(a),str(t)],check=True)
    subprocess.run(["vvp",str(x)],check=True,timeout=10)

def test_complete_multiline_with_comments_can_be_proven():
    d="parameter A=3,\nparameter B=5,\nparameter W=(A>B) /*choose*/ ? A : B"
    assert parse_rtl_ports(design(d),"neutral")[1][0].width==5

@pytest.mark.parametrize("rtl",[
    "module neutral #(parameter A=3,parameter W=(A>2)?A:2)(output[W-1:0] out); localparam unrelated=7; endmodule",
    "module neutral #(parameter A=3,parameter W=(A>2)?A:2)(output[W-1:0] out); initial $display(\"parameter A=99\"); endmodule",
    "module neutral #(parameter A=3,parameter W=(A>2)?A:2)(output[W-1:0] out); `ifdef ALT localparam unrelated=7; `endif endmodule",
    "module neutral #(parameter A=3, B=5,parameter W=(A>B)?A:B)(output[W-1:0] out); endmodule",
])
def test_ambiguous_ownership_refuses_new_proof(rtl):
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN

def test_new_ternary_proof_cannot_enter_legacy_division_rounding(tmp_path):
    rtl=design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B").replace("[W-1:0]","[W/-2:0]")
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus not available")
    a=tmp_path/"neutral.sv";a.write_text(rtl)
    t=tmp_path/"tb.sv";t.write_text("module tb;wire[2:0] out;neutral dut(out);initial begin if($bits(dut.out)!=3)$fatal(1);$finish;end endmodule")
    x=tmp_path/"sim.vvp"
    subprocess.run(["iverilog","-g2012","-s","tb","-o",str(x),str(a),str(t)],check=True)
    subprocess.run(["vvp",str(x)],check=True,timeout=10)

@pytest.mark.parametrize("bound,expected",[
    ("W*B-1",25),("W*(B+2)-1",35),("W+B-1",10),("W-2",4)
])
def test_bounded_ternary_composed_packed_bound_native(tmp_path,bound,expected):
    rtl=design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B").replace("[W-1:0]",f"[{bound}:0]")
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==expected
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus not available")
    a=tmp_path/"neutral.sv";a.write_text(rtl)
    t=tmp_path/"tb.sv";t.write_text(f"module tb;wire[{expected-1}:0]out;neutral dut(out);initial begin if($bits(dut.out)!={expected})$fatal(1);$finish;end endmodule")
    x=tmp_path/"sim.vvp"
    subprocess.run(["iverilog","-g2012","-s","tb","-o",str(x),str(a),str(t)],check=True)
    subprocess.run(["vvp",str(x)],check=True,timeout=10)

@pytest.mark.parametrize("bound",["W-10","W*2147483647","W<<1","W/2","W%2","W**2","W+0x12","$clog2(W)","W+UNKNOWN","W+2147483647-2147483647"])
def test_unsupported_ternary_dependent_bounds_remain_symbolic(bound):
    rtl=design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B").replace("[W-1:0]",f"[{bound}:0]")
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN

@pytest.mark.parametrize("rtl,expected",[
    (design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B").replace("endmodule","defparam A=7; endmodule"),7),
    ("`ifdef UNDEFINED_NEUTRAL\n"+design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B")+
     "\n`else\n"+design("parameter A=7,parameter B=5,parameter W=(A>B)?A:B")+"\n`endif",7),
])
def test_full_source_elaboration_authority_refuses_locally_apparent_default(tmp_path,rtl,expected):
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN
    import spec_coverage_check as sc
    items=sc.extract_checklist("```verilog\n"+rtl+"\n```")
    ports=[x for x in items if x.kind=="port" and "'out'" in x.requirement]
    assert ports and all("width unresolved" in x.requirement for x in ports)
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus not available")
    a=tmp_path/"neutral.sv";a.write_text(rtl)
    t=tmp_path/"tb.sv";t.write_text(f"module tb;wire [{expected-1}:0] out;neutral dut(out);initial begin if($bits(dut.out)!={expected})$fatal(1);$finish;end endmodule")
    x=tmp_path/"sim.vvp"
    subprocess.run(["iverilog","-g2012","-s","tb","-o",str(x),str(a),str(t)],check=True)
    subprocess.run(["vvp",str(x)],check=True,timeout=10)

def test_header_only_snippet_not_authoritative_for_new_ternary():
    from _specrtl_common import parse_verilog_ports
    header="#(parameter A=3,parameter B=5,parameter W=(A>B)?A:B)(output[W-1:0] out)"
    assert parse_verilog_ports(header)[0].width==WIDTH_UNKNOWN

def test_extra_source_module_refuses_new_proof_even_without_portlist():
    rtl=design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B")+"\nmodule helper; endmodule"
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN

@pytest.mark.parametrize("comment_style",["line","block","early_end"])
def test_full_source_and_selected_module_span_must_agree(comment_style,tmp_path):
    fake=design("parameter A=3,parameter B=5,parameter W=(A>B)?A:B")
    actual=design("parameter A=7,parameter B=5,parameter W=(A>B)?A:B")
    if comment_style=="line":
        rtl="// "+fake+"\n"+actual
    elif comment_style=="block":
        rtl="/* "+fake+" */\n"+actual
    else:
        rtl=actual.replace("assign out='0;","// endmodule\n assign out='0;")
    assert parse_rtl_ports(rtl,"neutral")[1][0].width==WIDTH_UNKNOWN
    import spec_coverage_check as sc
    # The spec parser strips comments before selecting; its aligned real
    # module may prove 7, but can never prove the commented decoy width 5.
    ports=[x for x in sc.extract_checklist("```verilog\n"+rtl+"\n```") if x.kind=="port"]
    assert ports and all("width 5" not in x.requirement for x in ports)
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("native Icarus not available")
    a=tmp_path/"neutral.sv";a.write_text(rtl)
    t=tmp_path/"tb.sv";t.write_text("module tb;wire[6:0]out;neutral dut(out);initial begin if($bits(dut.out)!=7)$fatal(1);$finish;end endmodule")
    x=tmp_path/"sim.vvp"
    subprocess.run(["iverilog","-g2012","-s","tb","-o",str(x),str(a),str(t)],check=True)
    subprocess.run(["vvp",str(x)],check=True,timeout=10)

def test_huge_decimal_atoms_cannot_crash_or_claim_ternary_default():
    huge="9"*5000
    for defaults in (f"parameter A={huge},parameter B=5,parameter W=(A>B)?A:B",
                     f"parameter A=3,parameter B=5,parameter W=(A>B)?{huge}:B",
                     f"parameter A=3,parameter B=5,parameter W=({huge}>B)?A:B"):
        assert parse_rtl_ports(design(defaults),"neutral")[1][0].width==WIDTH_UNKNOWN
