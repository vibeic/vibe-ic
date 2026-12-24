"""HDL selectors are addressing, not numeric input/expected values."""
import pathlib,sys,subprocess,shutil
import pytest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import spec_worked_example_extract as E

def examples(text):
    return [x for x in E.extract(text) if x['source']=='worded_io']

@pytest.mark.parametrize("text",[
    "For this arrangement, in[12]'s neighbor is in[0].",
    "The input bus[7:4] is connected to output bus[3:0].",
    "For input word[ 9 ] the output is dst[ 2 ].",
    "For input bus[idx+2] the output is out[idx+1]."
])
def test_index_only_is_not_a_value_example(text):
    assert not examples(text)

def test_indexed_signal_with_actual_assigned_value():
    r=examples("For input bus[3] = 1, the output is 4.")
    assert len(r)==1
    assert r[0]['example_input']==['1']
    assert r[0]['example_output']==['4']

def test_target_index_and_concrete_output_value():
    r=examples("For input 7, the output word[2] is 1.")
    assert len(r)==1
    assert r[0]['example_input']==['7']
    assert r[0]['example_output']==['1']

def test_ordinary_numeric_example_unchanged():
    r=examples("For input 6, the output is 9.")
    assert r[0]['example_input']==['6']
    assert r[0]['example_output']==['9']

def test_source_text_kept():
    text="For input bus[3] = 1, the output is 4."
    assert examples(text)[0]['evidence']==text

@pytest.mark.skipif(not shutil.which('iverilog') or not shutil.which('vvp'),reason='native simulator absent')
def test_native_correct_and_wrong_indexed_value(tmp_path):
    r=examples("For input bus[3] = 1, the output is 4.")[0]
    assert r['example_input']==['1'] and r['example_output']==['4']
    rtl=tmp_path/'design.sv'; tb=tmp_path/'tb.sv'; exe=tmp_path/'sim.vvp'
    tb.write_text(f"module tb; reg [3:0] bus;wire [3:0] out; dut d(bus,out);initial begin bus=0;bus[3]={r['example_input'][0]};#1;if(out!==4'd{r['example_output'][0]}) $fatal(1);$finish;end endmodule")
    for expression,passes in [("{1'b0,bus[3],2'b0}",True),("bus",False)]:
        rtl.write_text(f"module dut(input [3:0] bus,output [3:0] out);assign out={expression};endmodule")
        subprocess.run(['iverilog','-g2012','-s','tb','-o',str(exe),str(rtl),str(tb)],check=True)
        assert (subprocess.run(['vvp',str(exe)],capture_output=True).returncode==0)==passes
