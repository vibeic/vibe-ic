"""Debug comparison tables assert expected values, never observed failures."""
import sys
from pathlib import Path
import subprocess
import shutil
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import spec_worked_example_extract as E

def rows(text):
    return [x for x in E.extract(text) if x['source']=='table']

@pytest.mark.parametrize("actual",["Actual output","Observed result","Measured_out","Wrong output"])
def test_observed_result_not_golden(actual):
    text=f"| input | Expected output | {actual} |\n|---|---|---|\n| 3 | 6 | 7 |"
    result=rows(text)
    assert len(result)==1
    assert result[0]['example_input']==['3']
    assert result[0]['example_output']==['6']

def test_signal_names_and_two_expected_columns():
    t="| x_in | mode_in | expected(value_out) | actual(value_out) | expected(flag_out) | observed(flag_out) |\n|---|---|---|---|---|---|\n| 4'd3 | 1'b1 | 4'd6 | 4'd7 | 1'b0 | 1'b1 |"
    r=rows(t)
    assert len(r)==1
    assert r[0]['example_input']==["4'd3","1'b1"]
    assert r[0]['example_output']==["4'd6","1'b0"]

def test_observed_only_not_a_requirement():
    assert not rows("| input | observed output |\n|---|---|\n| 3 | 7 |")

def test_ordinary_examples_are_preserved():
    r=rows("| input | output |\n|---|---|\n| 3 | 6 |")
    assert r[0]['example_output']==['6']

def test_unqualified_other_output_preserved():
    r=rows("| input | Expected result | Actual result | output valid |\n|---|---|---|---|\n| 3 | 6 | 7 | 1 |")
    assert r[0]['example_output']==['6','1']

@pytest.mark.skipif(not shutil.which('iverilog') or not shutil.which('vvp'),reason='native simulator absent')
def test_native_expected_pass_observed_mutant_fails(tmp_path):
    r=rows("| input | expected output | observed output |\n|---|---|---|\n| 3 | 6 | 7 |")[0]
    assert r['example_output']==['6']
    tb=tmp_path/'tb.sv'; rtl=tmp_path/'design.sv'; out=tmp_path/'sim.vvp'
    tb.write_text(f"module tb; reg [3:0] x; wire [4:0] y; transform dut(x,y); initial begin x=4'd{r['example_input'][0]};#1;if(y!==5'd{r['example_output'][0]}) $fatal(1);$finish;end endmodule")
    for expression,passed in [('x*2',True),('x*2+1',False)]:
        rtl.write_text(f"module transform(input [3:0] x,output [4:0] y);assign y={expression};endmodule")
        subprocess.run(['iverilog','-g2012','-s','tb','-o',str(out),str(rtl),str(tb)],check=True)
        assert (subprocess.run(['vvp',str(out)],capture_output=True).returncode==0)==passed
