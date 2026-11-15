"""Native controls from complete arithmetic and streamed-operation inputs."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import canonical_primitive_synth as canonical
import accumulate_synth as accumulate
import counter_advanced_synth as counter
from test_input_authority_primitives import simulate

@pytest.mark.parametrize("aw,bw,top", [(5,3,"RatioComb"),(9,4,"LensDivide")])
def test_combinational_division_uses_supplied_roles_and_widths(tmp_path, aw, bw, top):
    text=f"""Module name: {top}
Implement an unsigned combinational divider.
Input ports:
numerator_i: {aw}-bit dividend.
denominator_i: {bw}-bit divisor.
Output ports:
quotient_o: {aw}-bit quotient.
remainder_o: {bw}-bit remainder.
"""
    shape=canonical.detect_shape(text)
    assert shape == "combinational_long_divider"
    rtl=canonical.emit_rtl(shape,text)
    tb=f"""reg [{aw-1}:0] a; reg [{bw-1}:0] b;
wire [{aw-1}:0] q;wire [{bw-1}:0] r;integer x,y;
{top} u(a,b,q,r);
initial begin for(x=0;x<{1<<aw};x=x+1) for(y=1;y<{1<<bw};y=y+1) begin
 a=x;b=y;#1;if(q!==x/y || r!==x%y)$fatal(1,"division roles");end
$display("CHECKED");$finish;end"""
    simulate(tmp_path,rtl,tb)

@pytest.mark.parametrize("edge,active", [("rising",1),("falling",0)])
@pytest.mark.parametrize("family", ["mac","max"])
def test_complete_stream_control_uses_the_supplied_edge(tmp_path, edge, active, family):
    import test_accumulate_synth as inputs
    prompt = (inputs._MAC_PROMPT if family=="mac" else inputs._MAX_PROMPT)
    prompt += f"\nAll processing occurs on the {edge} clock edge.\n"
    if family == "max":
        prompt += "The input data_in and the stored maximum are unsigned.\n"
    rtl = accumulate.solve(inputs._rec("stream_control",prompt))
    assert rtl
    if family=="mac":
        body=f"""reg clk={1-active},rst_n=0,valid=0;reg[7:0]a=0,b=0;wire[31:0]acc;
integer i,expected=0;stream_control u(clk,rst_n,valid,a,b,acc);
task tick;begin clk={1-active};#1;clk={active};#1;end endtask
initial begin tick;if(acc!==0)$fatal(1,"reset");rst_n=1;valid=1;
for(i=0;i<12;i=i+1)begin a=i+3;b=17-i;expected=expected+a*b;tick;
if(acc!==expected)$fatal(1,"MAC update");end
valid=0;tick;if(acc!==expected)$fatal(1,"enable hold");
$display("CHECKED");$finish;end"""
    else:
        body=f"""reg clk={1-active},rst=1,en=0;reg[7:0]data_in=0;wire[7:0]max_out;
integer i,expected=0;stream_control u(clk,rst,en,data_in,max_out);
task tick;begin clk={1-active};#1;clk={active};#1;end endtask
initial begin tick;if(max_out!==0)$fatal(1,"reset");rst=0;en=1;
for(i=0;i<12;i=i+1)begin data_in=(i*37)%256;if(data_in>expected)expected=data_in;tick;
if(max_out!==expected)$fatal(1,"maximum update");end
en=0;data_in=255;tick;if(max_out!==expected)$fatal(1,"enable hold");
$display("CHECKED");$finish;end"""
    simulate(tmp_path,rtl,body)

@pytest.mark.parametrize("edge,active", [("posedge",1),("negedge",0)])
def test_complete_timer_and_saturating_counter_use_supplied_clock(tmp_path, edge, active):
    from test_input_authority_primitives import saturation_spec
    rtl=counter.synth(saturation_spec("high")+f"\nState updates at {edge} clk.\n","circuit_unit")
    assert rtl
    simulate(tmp_path,rtl,f"""reg clk={1-active},reset=1,enable=0,up=1;wire[2:0]q;integer i;
circuit_unit u(clk,reset,enable,up,q);
task tick;begin clk={1-active};#1;clk={active};#1;end endtask
initial begin tick;if(q!==2)$fatal(1,"reset");reset=0;enable=1;
for(i=0;i<10;i=i+1)tick;if(q!==6)$fatal(1,"upper clamp");
up=0;for(i=0;i<10;i=i+1)tick;if(q!==1)$fatal(1,"lower clamp");
$display("CHECKED");$finish;end""")
    prompt=f"""Timer counts down and stops at zero until loaded again.
load=1 loads data; load=0 decrements by 1. Terminal count tc is high at zero.
All state changes at {edge} clk.
module TimerBlock(input clk,input load,input [4:0] data,output tc);
"""
    rtl=counter.synth(prompt,"TimerBlock")
    assert rtl
    target=tmp_path/'timer';target.mkdir()
    simulate(target,rtl,f"""reg clk={1-active},load=1;reg[4:0]data=7;wire tc;integer i;
TimerBlock u(clk,load,data,tc);
task tick;begin clk={1-active};#1;clk={active};#1;end endtask
initial begin tick;if(tc!==0)$fatal(1,"load");load=0;
for(i=0;i<7;i=i+1)tick;if(tc!==1)$fatal(1,"terminal");
tick;if(tc!==1)$fatal(1,"zero hold");$display("CHECKED");$finish;end""")
