"""Legal adjacent # tokens must not turn an instantiated child into a root."""
import shutil
import subprocess

import pytest

import design_one_shot_runner as runner

RTL = """module parent(input wire a,output wire y);
  leaf#(.W(1)) u_leaf(.a(a),.y(y));
endmodule
module leaf #(parameter W=1)(input wire [W-1:0]a,output wire [W-1:0]y);
  assign y=~a;
endmodule
"""


@pytest.mark.parametrize("instance", [
    "leaf#(.W(1)) u(a,y);", "leaf #(.W(1)) u(a,y);",
    "leaf#(.W(1))u(a,y);", "leaf#(.W(1)) u[1:0](a,y);",
    "leaf u(a,y);",
])
def test_legal_parameterized_instance_delimiters(instance):
    assert runner._v661_instantiation_re("leaf").search(instance)


@pytest.mark.parametrize("instance", ["leafish#(.W(1)) u(a,y);", "xleaf#(.W(1)) u(a,y);", "leafu(a,y);"])
def test_no_prefix_or_concatenated_identifier_match(instance):
    assert not runner._v661_instantiation_re("leaf").search(instance)


def test_graph_root_not_child_matching_filename(tmp_path):
    rtl = runner._pl.rtl_dir(tmp_path)
    rtl.mkdir(parents=True)
    path = rtl / "leaf.v"
    path.write_text(RTL)
    assert runner._v661_resolve_dut_module(tmp_path, "chip_top", None) == "parent"


def test_irreducibly_ambiguous_roots_still_refused(tmp_path):
    rtl = runner._pl.rtl_dir(tmp_path)
    rtl.mkdir(parents=True)
    (rtl/"leaf.v").write_text(RTL + "module separate(input a, output y);assign y=a;endmodule\n")
    assert runner._v661_resolve_dut_module(tmp_path, "chip_top", None) is None


@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"), reason="native tools required")
def test_native_parent_behavior_and_bad_mutant(tmp_path):
    rtl = runner._pl.rtl_dir(tmp_path);rtl.mkdir(parents=True)
    source=rtl/"leaf.v"
    tb=tmp_path/"tb.v"
    tb.write_text("module tb; reg a; wire y; parent dut(a,y);initial begin a=0;#1;if(y!==1)$fatal; a=1;#1;if(y!==0)$fatal;$finish;end endmodule\n")
    for text,valid in [(RTL,True),(RTL.replace("assign y=~a;","assign y=a;"),False)]:
        source.write_text(text)
        assert runner._v661_resolve_dut_module(tmp_path,"chip_top",None)=="parent"
        exe=tmp_path/"sim"
        subprocess.run(["iverilog","-g2012","-s","tb","-o",str(exe),str(source),str(tb)],check=True)
        result=subprocess.run(["vvp",str(exe)],capture_output=True)
        assert (result.returncode==0)==valid


def test_reused_ip_consumer_does_not_wrap_instantiated_child(tmp_path):
    vendor = tmp_path / "input/vendor_rtl/core"
    vendor.mkdir(parents=True)
    (vendor/"leaf.v").write_text(RTL)
    result = runner.step_reused_ip_consume(tmp_path, "chip_top")
    assert result.status == "PASS"
    assert result.extras["synth_top_resolved"] == "parent"
    assert result.extras["chip_top_emitted"] is None
    assert not (runner._pl.rtl_dir(tmp_path)/"chip_top.v").exists()
