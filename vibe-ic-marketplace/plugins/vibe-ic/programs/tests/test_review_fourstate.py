import json,subprocess
from sdf_gate_sim import bind_bench_output_samples as _bind
from gls_native_range_test_support import bind_with_ranges, yosys_ranges

def test_declared_high_impedance_output_is_preserved(tmp_path):
    sdc="create_clock -name core -period 24 [get_ports clk]\nset_output_delay 4 -clock core [get_ports {result[0]}]\nset_output_delay 6 -clock core [get_ports {result[1]}]\n"
    model="module chip(input clk,output [1:0] result);assign result=2'bzz;endmodule\n"
    tb="""`timescale 1ns/1ps
module bench;
reg clk=0;wire [1:0] result;reg [1:0] observed;
chip dut(.clk(clk),.result(result));always #12 clk=~clk;
initial begin @(posedge clk); #23 observed=result;
 if(observed !== 2'bzz) $fatal(1,"declared high impedance changed: %b",observed);
 $display("ORACLE_TB_DONE pass=1/1");$finish;end
endmodule
"""
    bound,info=bind_with_ranges(_bind, tb,'dut',{'clocks_s':{'clk':24e-9},'unit_s':1e-9},sdc,producer_text=model,port_ranges=lambda: yosys_ranges(tmp_path, model, 'chip'))
    source=tmp_path/'design.v';source.write_text(bound+model)
    (tmp_path/'original-bench.v').write_text(tb);(tmp_path/'interface.sdc').write_text(sdc)
    build=subprocess.run(['iverilog','-g2012','-s','bench','-o',str(tmp_path/'sim'),str(source)],capture_output=True,text=True)
    (tmp_path/'compile.log').write_text(build.stdout+build.stderr)
    assert build.returncode==0,build.stderr
    run=subprocess.run(['vvp',str(tmp_path/'sim')],capture_output=True,text=True)
    (tmp_path/'native.log').write_text(run.stdout+run.stderr)
    (tmp_path/'observation.json').write_text(json.dumps({'observation':info,'compile':build.returncode,'native_exit':run.returncode},indent=2)+'\n')
    assert run.returncode==0,run.stdout+run.stderr
