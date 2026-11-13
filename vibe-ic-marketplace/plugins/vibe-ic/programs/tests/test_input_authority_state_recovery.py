import subprocess

import shift_counter_synth as counter


def record(top, text, ports):
    from port_parser import parse_ports
    inputs, outputs = parse_ports(f"module {top}({ports}); endmodule")
    prompt = f"Design the Verilog module `{top}`.\n" + text
    for section, declarations in [("Inputs", inputs), ("Outputs", outputs)]:
        prompt += f"\n### {section}:\n" + "".join(f"- `{name}` ({width}-bits): signal.\n" for name, width in declarations)
    return {"input":{"prompt":prompt,"context":{}}}


ROTATE = """A clocked bitwise rotation. Update on the rising clk edge.
An active-high synchronous reset resets outputs to 0.
direction=0: Left rotate.
direction=1: Right rotate.
data_out is the rotated data_in, using shift_count modulo the data width.
"""
ROTATE_PORTS = "input clk, input reset, input [2:0] data_in, input [1:0] shift_count, input direction, output [2:0] data_out"

SATURATE = """A saturating counter with minimum value 0 and maximum value 7; it does not wrap.
Update on the rising clk edge. An active-high synchronous reset sets count to 0.
up_down: When 1 increment, when 0 decrement.
"""
SATURATE_PORTS = "input clk, input reset, input up_down, output [2:0] count"


def simulate(tmp_path, rtl, body):
    assert rtl is not None
    source, binary = tmp_path/'case.sv', tmp_path/'case.vvp'
    source.write_text(rtl+'\nmodule probe;\n'+body+'\nendmodule\n')
    compile_result=subprocess.run(['iverilog','-g2012','-s','probe','-o',str(binary),str(source)],capture_output=True,text=True)
    assert compile_result.returncode==0, compile_result.stderr
    run=subprocess.run(['vvp',str(binary)],capture_output=True,text=True)
    assert run.returncode==0, run.stdout+run.stderr
    assert 'SOURCE_STATE=PASS' in run.stdout


def test_source_complete_clocked_rotate_remains_native(tmp_path):
    rtl=counter.solve(record('TurnUnit', ROTATE, ROTATE_PORTS))
    simulate(tmp_path,rtl,"""reg clk=0,reset=1,direction=0;
reg [2:0] data_in=5; reg [1:0] shift_count=1; wire [2:0] data_out;
TurnUnit dut(.*);
initial begin
#1;clk=1;#1;if(data_out!==0)$fatal;
clk=0;reset=0;#1;clk=1;#1;if(data_out!==3)$fatal;
clk=0;direction=1;#1;clk=1;#1;if(data_out!==6)$fatal;
$display("SOURCE_STATE=PASS");$finish;end""")


def test_source_complete_up_down_clamps_natively(tmp_path):
    rtl=counter.solve(record('BoundUnit',SATURATE,SATURATE_PORTS))
    simulate(tmp_path,rtl,"""reg clk=0,reset=1,up_down=1;wire[2:0]count;integer i;
BoundUnit dut(.*);
initial begin
#1;clk=1;#1;if(count!==0)$fatal;clk=0;reset=0;
for(i=0;i<10;i=i+1)begin #1;clk=1;#1;clk=0;end
if(count!==7)$fatal;up_down=0;
for(i=0;i<10;i=i+1)begin #1;clk=1;#1;clk=0;end
if(count!==0)$fatal;$display("SOURCE_STATE=PASS");$finish;end""")


def test_missing_or_conflicting_controls_still_decline():
    assert counter.solve(record('TurnUnit',ROTATE.replace('synchronous',''),ROTATE_PORTS)) is None
    assert counter.solve(record('BoundUnit',SATURATE.replace('Update on the rising clk edge.',''),SATURATE_PORTS)) is None
    conflict=SATURATE+'\nup_down: When 0 increment, when 1 decrement.\n'
    assert counter.solve(record('BoundUnit',conflict,SATURATE_PORTS)) is None
