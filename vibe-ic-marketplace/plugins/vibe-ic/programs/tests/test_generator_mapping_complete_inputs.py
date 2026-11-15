import subprocess

import ff_truth_table_synth as ff
import fsm_prose_synth as fsm


def simulate(tmp_path, rtl, bench):
    assert rtl is not None
    design, check, binary = (tmp_path / n for n in ('design.sv', 'check.sv', 'check.vvp'))
    design.write_text(rtl)
    check.write_text(bench)
    build = subprocess.run(['iverilog', '-g2012', '-s', 'check', '-o', str(binary), str(design), str(check)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(['vvp', str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def test_clock_event_and_case_insensitive_table_labels(tmp_path):
    prompt = '''A flip-flop: Qold is the value before the positive clock edge.
SET | CLEAR | Q
0 | 0 | Qold
0 | 1 | 0
1 | 0 | 1
1 | 1 | ~Qold
module unit(input clk, input set, input clear, output q); endmodule'''
    simulate(tmp_path, ff.synth(prompt, 'unit'), '''module check;
reg clk=0,set=0,clear=1; wire q; unit dut(clk,set,clear,q);
task tick; begin #1;clk=1;#1;clk=0;end endtask
initial begin tick;if(q!==0)$fatal(1,"clear");set=1;clear=0;tick;
if(q!==1)$fatal(1,"set");clear=1;tick;if(q!==0)$fatal(1,"toggle");
set=0;clear=0;tick;if(q!==0)$fatal(1,"hold");$finish;end endmodule''')


RANGE = '''One-hot state[0] through state[2] correspond to states R4 through R6, respectively.
R6 | R4, R5 | 0
R4 | R5, R6 | 0
R5 | R6, R4 | 1
module unit(input bitin, input [2:0] state, output [2:0] next_state, output hit);endmodule'''


def test_numeric_state_range_uses_labels_not_table_order(tmp_path):
    simulate(tmp_path, fsm.synth(RANGE, 'unit'), '''module check;
reg bitin=0;reg[2:0]state=1;wire[2:0]next_state;wire hit;
unit dut(bitin,state,next_state,hit);
initial begin #1;if(next_state!==2||hit!==0)$fatal(1,"R4");
state=2;bitin=1;#1;if(next_state!==1||hit!==1)$fatal(1,"R5");
state=4;bitin=0;#1;if(next_state!==1||hit!==0)$fatal(1,"R6");$finish;end endmodule''')


def test_conflicting_range_and_explicit_encoding_declines():
    prompt = RANGE + "\nR4=3'b100, R5=3'b010, R6=3'b001."
    assert fsm.synth(prompt, 'unit') is None
