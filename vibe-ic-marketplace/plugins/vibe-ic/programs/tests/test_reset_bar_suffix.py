"""Generic active-low bar suffix recognition for declared reset inputs."""
from pathlib import Path
import sys
import shutil
import subprocess
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import spec_coverage_check as sc

PROMPT="The register has an asynchronous active-low reset and captures D on a rising clock edge."
RTL="""module storage(input clk,input d,input resetb,output reg q);
always @(posedge clk or negedge resetb) if(!resetb) q<=0; else q<=d;
endmodule"""
TB="""module tb;
reg clk=0,d=1,resetb=1;wire q;
storage dut(.clk(clk),.d(d),.resetb(resetb),.q(q));
always #5 clk=~clk;
initial begin
@(posedge clk);#1;if(q!==1'b1)$fatal(1);
#1;resetb=0;#1;if(q!==1'b0)$fatal(1);
@(negedge clk);resetb=1;@(posedge clk);#1;if(q!==1'b1)$fatal(1);
$finish;
end
endmodule"""
# Native Icarus witness is real; coverage path remains unchanged otherwise.
@pytest.mark.parametrize("name",["rstb","resetb","i_rstb","core_reset_b","rst_b"])
def test_declared_bar_reset_port(name):
    assert sc._rtl_reset_ports(RTL.replace("resetb",name),TB.replace("resetb",name))==[name]

@pytest.mark.parametrize("name",["rstbuffer","resetbus","rstbypass","preset_buffer","burstb"])
def test_no_prefix_false_match(name):
    assert not sc._is_reset_port_name(name)

def test_actual_bar_reset_coverage():
    r=sc.run({"user_prompt":PROMPT},RTL,TB,None,True)
    assert next(x for x in r["items"] if x["kind"]=="reset")["covered"]

def test_unrelated_b_suffix_output_not_new_reset_input():
    bad=RTL.replace("input resetb","input control").replace("output reg q","output reg q,output resetb").replace("negedge resetb","negedge control").replace("if(!resetb)","if(!control)")
    assert "resetb" not in sc._rtl_reset_ports(bad,None)

@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"),reason="native simulator absent")
def test_real_async_witness_rejects_synchronous_mutant(tmp_path):
    design=tmp_path/"design.sv";tb=tmp_path/"tb.sv";out=tmp_path/"test.vvp"
    tb.write_text(TB)
    for text,pass_expected in [(RTL,True),(RTL.replace("or negedge resetb",""),False)]:
        design.write_text(text)
        subprocess.run(["iverilog","-g2012","-s","tb","-o",str(out),str(design),str(tb)],check=True)
        r=subprocess.run(["vvp",str(out)],capture_output=True,text=True)
        assert (r.returncode==0)==pass_expected,r.stdout+r.stderr
