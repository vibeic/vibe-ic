import json,subprocess
import pytest
from sdf_gate_sim import bind_bench_output_samples as _bind
from gls_native_range_test_support import bind_with_ranges, yosys_ranges

@pytest.mark.parametrize('second_delay',[4,6])
@pytest.mark.parametrize('late_bit',[None,0,1])
@pytest.mark.parametrize('capture',['vector','scalar','wide_unsigned','wide_signed'])
def test_each_timely_vector_bit_keeps_its_declared_budget(tmp_path,second_delay,late_bit,capture):
    sdc=f"""set_units -time ns
create_clock -name core -period 24 [get_ports clk]
set_output_delay 4 -clock core [get_ports {{result[0]}}]
set_output_delay {second_delay} -clock core [get_ports {{result[1]}}]
set_clock_uncertainty 0 core
"""
    tb="""`timescale 1ns/1ps
module bench;
reg clk=0;wire [1:0] result;reg [1:0] observed;
chip dut(.clk(clk),.result(result));
always #12 clk=~clk;
initial begin @(posedge clk); #23 observed=result;
 if($realtime != 32) $fatal(1,"capture did not finish at the last constrained bit deadline");
 if(observed !== 2'b11) $fatal(1,"timely vector was sampled too early: %b",observed);
 $display("ORACLE_TB_DONE pass=1/1");$finish;
end
endmodule
"""
    if capture == 'scalar':
        tb=tb.replace('reg [1:0] observed','reg observed').replace("observed !== 2'b11", "observed !== 1'b1")
    elif capture.startswith('wide_'):
        tb=tb.replace('reg [1:0] observed','reg [31:0] observed')
        tb=tb.replace("observed !== 2'b11", "observed !== 32'hffffffff" if capture == 'wide_signed' else "observed !== 32'h00000003")
        if capture == 'wide_signed':
            tb=tb.replace('wire [1:0] result','wire signed [1:0] result')
    model="""`timescale 1ns/1ps
module chip(input clk,output reg [1:0] result=0);
always @(posedge clk) begin result[0]<=#19 1'b1;result[1]<=#17 1'b1;end
endmodule
"""
    if capture == 'wide_signed':
        model=model.replace('output reg [1:0] result','output reg signed [1:0] result')
    if late_bit == 0:
        model=model.replace('#19', '#21')
    elif late_bit == 1:
        model=model.replace('#17', '#'+str(25-second_delay))
    bound,observation=bind_with_ranges(_bind, tb,'dut',{'clocks_s':{'clk':24e-9},'unit_s':1e-9},sdc,port_ranges=lambda: yosys_ranges(tmp_path, model, 'chip'))
    file=tmp_path/'design.v';file.write_text(bound+'\n'+model)
    compile=subprocess.run(['iverilog','-g2012','-s','bench','-o',str(tmp_path/'sim'),str(file)],capture_output=True,text=True)
    (tmp_path/'compile.log').write_text(compile.stdout+compile.stderr)
    result={'sdc':sdc,'observation':observation,'compile':compile.returncode,
            'arrival_ns':[21 if late_bit == 0 else 19,25-second_delay if late_bit == 1 else 17],
            'deadline_ns':[20,24-second_delay]}
    if compile.returncode==0:
        run=subprocess.run(['vvp',str(tmp_path/'sim')],capture_output=True,text=True);result['exit_code']=run.returncode;(tmp_path/'run.log').write_text(run.stdout+run.stderr)
    (tmp_path/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    assert compile.returncode==0,result
    assert (result['exit_code']==0) == (late_bit is None or capture == 'scalar' and late_bit == 1),result


@pytest.mark.parametrize('width,constrained',[(2,[0]),(3,[0,1])])
@pytest.mark.parametrize('late',[False,True])
def test_unconstrained_vector_bits_keep_the_next_edge_fallback(tmp_path,width,constrained,late):
    sdc='create_clock -name core -period 24 [get_ports clk]\n'+''.join(
        f'set_output_delay 4 -clock core [get_ports {{result[{bit}]}}]\n' for bit in constrained)
    tb=f'''`timescale 1ns/1ps
module bench;
reg clk=0;wire [{width-1}:0] result;reg [{width-1}:0] observed;
chip dut(.clk(clk),.result(result));always #12 clk=~clk;
initial begin @(posedge clk); #23 observed=result;
 if(observed !== {width}'b{'1'*width}) $fatal(1,"incorrect bit capture %b",observed);
 $finish;end
endmodule
'''
    model=f'`timescale 1ns/1ps\nmodule chip(input clk,output reg [{width-1}:0] result=0);\n'
    model+='always @(posedge clk) begin '+''.join(
        f"result[{bit}]<=#{19 if bit in constrained else 24.5 if late else 22} 1'b1;" for bit in range(width))+'end\nendmodule\n'
    bound,info=bind_with_ranges(_bind, tb,'dut',{'clocks_s':{'clk':24e-9},'unit_s':1e-9},sdc,port_ranges=lambda: yosys_ranges(tmp_path, model, 'chip'))
    source=tmp_path/'design.v';source.write_text(bound+model)
    compiled=subprocess.run(['iverilog','-g2012','-s','bench','-o',str(tmp_path/'sim'),str(source)],capture_output=True,text=True)
    assert compiled.returncode==0,compiled.stderr
    run=subprocess.run(['vvp',str(tmp_path/'sim')],capture_output=True,text=True)
    (tmp_path/'run.log').write_text(run.stdout+run.stderr)
    assert (run.returncode==0) == (not late),run.stdout+run.stderr
