import json,subprocess
import pytest
from sdf_gate_sim import bind_bench_output_samples as _bind
from gls_native_range_test_support import bind_with_ranges, yosys_ranges

@pytest.mark.parametrize('simulator', ['icarus'])
@pytest.mark.parametrize('escaped', [False, True])
@pytest.mark.parametrize('dut_range,bench_range,lo', [('1:0','1:0',0),('1:0','0:1',0),('5:4','1:0',4),('5:4','0:1',4),('0:1','1:0',0),('0:1','0:1',0)])
def test_timely_output_preserves_native_packed_connection(tmp_path,dut_range,bench_range,lo,escaped,simulator):
    instance = r'\dut.with.dot ' if escaped else 'dut'
    sdc=f"create_clock -name core -period 24 [get_ports clk]\nset_output_delay 4 -clock core [get_ports {{result[{lo}]}}]\nset_output_delay 6 -clock core [get_ports {{result[{lo+1}]}}]\n"
    model=f"`timescale 1ns/1ps\nmodule chip(input clk,output reg [{dut_range}] result=0);\nalways @(posedge clk) begin result[{lo}]<=#19 1'b1;result[{lo+1}]<=#17 1'b1;end\nendmodule\n"
    if simulator == 'verilator':
        model=f"""`timescale 1ns/1ps
module chip(input clk,output [{dut_range}] result);
reg low_bit=0,high_bit=0;
assign result[{lo}]=low_bit; assign result[{lo+1}]=high_bit;
always @(posedge clk) begin low_bit<=#19 1'b1;high_bit<=#17 1'b1;end
always @(posedge result[{lo}]) if($realtime != 31) $fatal(1,"low bit arrival differs from 19ns");
always @(posedge result[{lo+1}]) if($realtime != 29) $fatal(1,"high bit arrival differs from 17ns");
endmodule
"""
    tb=f"""`timescale 1ns/1ps
module bench;
reg clk=0;wire [{bench_range}] sample_bus;reg [1:0] observed;
helper h();
chip {instance}(.clk(clk),.result(sample_bus));
always #12 clk=~clk;
initial begin @(posedge clk); #23 observed=sample_bus;
 if(observed !== 2'b11) $fatal(1,"legal connection sampled incorrectly %b",observed);
 $display("ORACLE_TB_DONE pass=1/1");$finish;
end
initial begin #100;$fatal(1,"bounded test timeout");end
endmodule
"""
    bound,info=bind_with_ranges(_bind, tb,instance.strip().lstrip('\\'),{'clocks_s':{'clk':24e-9},'unit_s':1e-9},sdc,producer_text=model,port_ranges=lambda: yosys_ranges(tmp_path, model, 'chip'))
    (tmp_path/'original-bench.v').write_text(tb);(tmp_path/'interface.sdc').write_text(sdc)
    helper=tmp_path/'helper.sv';helper.write_text('module helper; endmodule\n')
    bench=tmp_path/'bound.sv';bench.write_text(bound)
    lowered=subprocess.run(['sv2v','--exclude=SeverityTask',str(helper),str(bench)],capture_output=True,text=True)
    (tmp_path/'sv2v.log').write_text(lowered.stdout+lowered.stderr)
    assert lowered.returncode == 0, lowered.stderr
    source=tmp_path/'design.v';source.write_text('`timescale 1ns/1ps\n'+lowered.stdout+model)
    if simulator == 'icarus':
        command = ['iverilog','-g2012','-s','bench','-o',str(tmp_path/'sim'),str(source)]
        execute = ['vvp',str(tmp_path/'sim')]
    else:
        command = ['verilator','--binary','--timing','-Wno-fatal','--top-module','bench',
                   '--Mdir',str(tmp_path/'build'),str(source)]
        execute = [str(tmp_path/'build/Vbench')]
    build=subprocess.run(command,capture_output=True,text=True)
    (tmp_path/'compile.log').write_text(build.stdout+build.stderr)
    result={'dut_range':dut_range,'bench_range':bench_range,'observation':info,'compile':build.returncode,'native_exit':None}
    if build.returncode==0:
        run=subprocess.run(execute,capture_output=True,text=True)
        result['native_exit']=run.returncode;(tmp_path/'native.log').write_text(run.stdout+run.stderr)
    (tmp_path/'observation.json').write_text(json.dumps(result,indent=2)+'\n')
    assert build.returncode==0,result
    assert result['native_exit']==0,result
