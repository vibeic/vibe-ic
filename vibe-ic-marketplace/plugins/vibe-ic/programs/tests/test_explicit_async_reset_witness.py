"""Source-bound asynchronous clear witnesses, independent of naming convention."""
import sys
import subprocess
import shutil
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spec_coverage_check as SC

PROMPT = 'A positive edge triggered register has an asynchronous reset "wipe". Input ports are clk, sample, wipe; output is result.'
RTL = """module storage(input clk,input sample,input wipe,output reg result);
always @(posedge clk or posedge wipe) if(wipe) result<=0; else result<=sample;
endmodule"""
TB = """module tb;
reg clk,sample,command; wire observed;
storage dut(.clk(clk),.sample(sample),.wipe(command),.result(observed));
initial begin
clk=0;sample=1;command=0;#1;clk=1;#1;
if(observed!==1'b1)$fatal(1);
clk=0;#1;command=1;#1;
if(observed!==1'b0)$fatal(1);
command=0;#1;clk=1;#1;
if(observed!==1'b1)$fatal(1);
$finish;
end
endmodule"""

def reset_item(prompt=PROMPT, rtl=RTL, tb=TB):
    r=SC.run({"user_prompt":prompt},rtl,tb,None,True)
    return next(x for x in r['items'] if x['kind']=='reset')

@pytest.mark.parametrize("binding",["named","positional"])
def test_explicit_alias_real_async_witness(binding):
    tb=TB if binding=='named' else TB.replace('.clk(clk),.sample(sample),.wipe(command),.result(observed)','clk,sample,command,observed')
    assert reset_item(tb=tb)['covered']

def test_wrong_alias_rejected():
    assert not reset_item(prompt=PROMPT.replace('"wipe"','"other"'))['covered']

def test_no_between_edge_check_rejected():
    assert not reset_item(tb=TB.replace("if(observed!==1'b0)$fatal(1);",""))['covered']

def test_synchronous_mutant_rejected():
    assert not reset_item(rtl=RTL.replace(" or posedge wipe",""))['covered']

def test_no_recovery_rejected():
    assert not reset_item(tb=TB.replace("command=0;#1;clk=1;#1;\nif(observed!==1'b1)$fatal(1);",""))['covered']

def test_active_low_alias():
    rtl=RTL.replace("posedge wipe","negedge wipe").replace("if(wipe)","if(!wipe)")
    tb=TB.replace("command=0;#1;clk=1","command=1;#1;clk=1").replace("command=1;#1;\nif(observed!==1'b0)","command=0;#1;\nif(observed!==1'b0)")
    assert reset_item(prompt=PROMPT.replace("asynchronous","active-low asynchronous"),rtl=rtl,tb=tb)['covered']

@pytest.mark.skipif(not shutil.which("iverilog") or not shutil.which("vvp"), reason="native simulator absent")
def test_native_good_and_mutant(tmp_path):
    src=tmp_path/'design.sv'; test=tmp_path/'tb.sv'; out=tmp_path/'native.vvp'
    test.write_text(TB)
    for rtl,passed in [(RTL,True),(RTL.replace(" or posedge wipe",""),False)]:
        src.write_text(rtl)
        subprocess.run(['iverilog','-g2012','-s','tb','-o',str(out),str(src),str(test)],check=True)
        r=subprocess.run(['vvp',str(out)],capture_output=True,text=True)
        assert (r.returncode==0)==passed, r.stdout+r.stderr


def test_decoy_local_not_bound_to_reset():
    bad=TB.replace(".wipe(command)",".wipe(other)").replace("reg clk,sample,command;","reg clk,sample,command,other;")
    assert not reset_item(tb=bad)['covered']

def test_wrong_polarity_rejected():
    assert not reset_item(prompt=PROMPT.replace("asynchronous","active-low asynchronous"))['covered']
