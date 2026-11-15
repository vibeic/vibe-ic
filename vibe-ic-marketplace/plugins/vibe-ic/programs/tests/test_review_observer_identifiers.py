from pathlib import Path
import json,subprocess
import arith_oracle_tb_gen as arith

def test_zero_input_arrival_legal_input_observers_started(tmp_path):
    docs=tmp_path/'phase1/generated_docs';docs.mkdir(parents=True)
    (docs/'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'fields':{'clocks':[{'name':'clk','period_ns':24}]}}))
    folder=tmp_path/'input/constraints';folder.mkdir(parents=True)
    text='set_units -time ns\ncreate_clock -name core -period 24 [get_ports clk]\nset_input_delay 0 -clock core [get_ports {observers_started[0] observers_started[1] observers_started[2] b rst}]\nset_output_delay 23 -max -clock core [get_ports p]\n'
    (folder/'interface.sdc').write_text(text)
    spec={'top':'unit','width':3,'parallel':'observers_started','serial_in':'b','serial_out':'p','clk':'clk','rst':'rst','reset_active_low':False,'operator':'*','signed':False,
        'ports':[{'name':n,'dir':'output' if n=='p' else 'input','numeric_width':3 if n=='observers_started' else 1} for n in ['clk','rst','observers_started','b','p']]}
    observation,reason=arith.arithmetic_observation(tmp_path,spec)
    result={'sdc':text,'observation':observation,'reason':reason}
    plan={'spec':spec,'framing':{'settled_latency':0,'transaction_rearm':'clocked_reset','rearm_reset_cycles':2,'bit_order':'LSB'},'pairs':[[1,7],[3,5],[6,2]],'scenario':'random_transactions','observation':observation}
    try:bench=arith.emit_arithmetic_scenario_module('bench',plan)
    except Exception as ex:result['emission_error']={'type':type(ex).__name__,'detail':str(ex)};bench=None
    if bench is not None:
        tb=tmp_path/'bench.v';tb.write_text(bench)
        rtl=tmp_path/'unit.v';rtl.write_text('''`timescale 1ns/1ps
module unit(input clk,rst,input [2:0] observers_started,input b,output reg p=0);
reg [3:0] acc=0,sum;
always @(posedge clk or posedge rst) begin
 if(rst)begin acc<=0;p<=0;end
 else begin sum=acc+(b?observers_started:0);p<=sum[0];acc<=sum>>1;end
end
endmodule
''')
        compiled=subprocess.run(['iverilog','-g2012','-s','bench','-o',str(tmp_path/'sim'),str(tb),str(rtl)],capture_output=True,text=True)
        (tmp_path/'compile.log').write_text(compiled.stdout+compiled.stderr);result['compile']=compiled.returncode
        if compiled.returncode==0:
            run=subprocess.run(['vvp',str(tmp_path/'sim')],capture_output=True,text=True);result['native_exit']=run.returncode;(tmp_path/'run.log').write_text(run.stdout+run.stderr)
    (tmp_path/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    assert bench is not None,result
    assert result['compile']==0,result
    assert result['native_exit']==0,result

def test_zero_input_arrival_legal_input_observers_launched(tmp_path):
    docs=tmp_path/'phase1/generated_docs';docs.mkdir(parents=True)
    (docs/'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'fields':{'clocks':[{'name':'clk','period_ns':24}]}}))
    folder=tmp_path/'input/constraints';folder.mkdir(parents=True)
    text='set_units -time ns\ncreate_clock -name core -period 24 [get_ports clk]\nset_input_delay 0 -clock core [get_ports {observers_launched[0] observers_launched[1] observers_launched[2] b rst}]\nset_output_delay 23 -max -clock core [get_ports p]\n'
    (folder/'interface.sdc').write_text(text)
    spec={'top':'unit','width':3,'parallel':'observers_launched','serial_in':'b','serial_out':'p','clk':'clk','rst':'rst','reset_active_low':False,'operator':'*','signed':False,
        'ports':[{'name':n,'dir':'output' if n=='p' else 'input','numeric_width':3 if n=='observers_launched' else 1} for n in ['clk','rst','observers_launched','b','p']]}
    observation,reason=arith.arithmetic_observation(tmp_path,spec)
    result={'sdc':text,'observation':observation,'reason':reason}
    plan={'spec':spec,'framing':{'settled_latency':0,'transaction_rearm':'clocked_reset','rearm_reset_cycles':2,'bit_order':'LSB'},'pairs':[[1,7],[3,5],[6,2]],'scenario':'random_transactions','observation':observation}
    try:bench=arith.emit_arithmetic_scenario_module('bench',plan)
    except Exception as ex:result['emission_error']={'type':type(ex).__name__,'detail':str(ex)};bench=None
    if bench is not None:
        tb=tmp_path/'bench.v';tb.write_text(bench)
        rtl=tmp_path/'unit.v';rtl.write_text('''`timescale 1ns/1ps
module unit(input clk,rst,input [2:0] observers_launched,input b,output reg p=0);
reg [3:0] acc=0,sum;
always @(posedge clk or posedge rst) begin
 if(rst)begin acc<=0;p<=0;end
 else begin sum=acc+(b?observers_launched:0);p<=sum[0];acc<=sum>>1;end
end
endmodule
''')
        compiled=subprocess.run(['iverilog','-g2012','-s','bench','-o',str(tmp_path/'sim'),str(tb),str(rtl)],capture_output=True,text=True)
        (tmp_path/'compile.log').write_text(compiled.stdout+compiled.stderr);result['compile']=compiled.returncode
        if compiled.returncode==0:
            run=subprocess.run(['vvp',str(tmp_path/'sim')],capture_output=True,text=True);result['native_exit']=run.returncode;(tmp_path/'run.log').write_text(run.stdout+run.stderr)
    (tmp_path/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    assert bench is not None,result
    assert result['compile']==0,result
    assert result['native_exit']==0,result
