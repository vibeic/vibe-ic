"""Independent development specifications for state and update facts."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cellular_automaton_synth as ca
import comb_state_table_synth as table
import gshare_predictor_synth as predictor


def run(tmp_path, rtl, tb):
    assert shutil.which("iverilog") and shutil.which("vvp")
    src = tmp_path / "case.sv"
    src.write_text(rtl + tb)
    out = tmp_path / "simulation"
    c = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(out), str(src)], capture_output=True, text=True)
    assert c.returncode == 0, c.stderr
    v = subprocess.run(["vvp", str(out)], capture_output=True, text=True)
    assert v.returncode == 0 and "CHECKED" in v.stdout, v.stdout + v.stderr


def ca_spec(rule=22, width=5):
    return f"""One-dimensional cellular automaton, Wolfram Rule {rule}.
Each cell uses itself and its two immediate neighbors, left=q[i+1], right=q[i-1].
Off-array boundaries are zero. Advance one time step every clock cycle.
On the rising edge of clk, load high copies data, otherwise advance.
- input clk
- input load
- input data ({width} bits)
- output q ({width} bits)
"""


@pytest.mark.parametrize("rule,width", [(22, 5), (105, 6), (184, 7)])
def test_ca_rule_geometry_and_orientation_execute(tmp_path, rule, width):
    rtl = ca.synth(ca_spec(rule, width), "cells")
    assert rtl
    expected = []
    for state in range(1 << width):
        next_state = 0
        for bit in range(width):
            left = (state >> (bit+1)) & 1 if bit+1 < width else 0
            center = (state >> bit) & 1
            right = (state >> (bit-1)) & 1 if bit else 0
            next_state |= ((rule >> (4*left+2*center+right)) & 1) << bit
        expected.append(next_state)
    values = "\n".join(f"want[{i}]={v};" for i, v in enumerate(expected))
    run(tmp_path, rtl, f"""
module tb; reg clk=0,load=0; reg [{width-1}:0] data;
wire [{width-1}:0] q; reg [{width-1}:0] want[0:{(1<<width)-1}]; integer s;
cells u(clk,load,data,q);
initial begin {values}
for(s=0;s<{1<<width};s=s+1) begin data=s; load=1; #1; clk=1; #1;
if(q!==s) $fatal(1,"load"); clk=0; load=0; #1; clk=1; #1;
if(q!==want[s]) $fatal(1,"rule/orientation"); clk=0; end
$display("CHECKED"); $finish; end endmodule
""")


@pytest.mark.parametrize("old,new", [
    ("On the rising edge of clk, ", ""),
    ("load high copies data", "load selects data"),
    ("left=q[i+1], right=q[i-1]", "left and right adjacent cells"),
    ("Wolfram ", ""),
    ("Rule 22", "Rule 22 and Rule 777"),
])
def test_ca_does_not_supply_missing_or_conflicting_facts(old, new):
    assert ca.synth(ca_spec().replace(old, new)) is None


def test_ca_load_action_is_not_inferred_from_an_ignored_data_clause():
    text = ca_spec(105, 6).replace(
        "load high copies data, otherwise advance",
        "load is active-low: when load is low, data is copied to q; "
        "when load is high, data is ignored and the rule advances")
    assert ca.synth(text) is None


def table_spec():
    return """Combinational state transition and Moore output table.
- input state (2 bits)
- input decision
- output successor (2 bits)
- output active
REST | REST, MOVE | 0
MOVE | HALT, SYNC | 1
HALT | MOVE, REST | 0
SYNC | SYNC, HALT | 1
REST=2'b00, MOVE=2'b10, HALT=2'b01, SYNC=2'b11
"""


def test_complete_state_codes_and_table_execute(tmp_path):
    rtl = table.synth(table_spec(), "machine")
    assert rtl
    run(tmp_path, rtl, """
module tb; reg decision; reg [1:0] state; wire [1:0] successor; wire active;
reg [1:0] expected[0:7]; integer s,d;
machine u(decision,state,successor,active);
initial begin
expected[0]=0;expected[1]=2;expected[2]=2;expected[3]=0;
expected[4]=1;expected[5]=3;expected[6]=3;expected[7]=1;
for(s=0;s<4;s=s+1) for(d=0;d<2;d=d+1) begin state=s;decision=d;#1;
if(successor!==expected[2*s+d] || active!==((s>>1)&1)) $fatal(1,"table");end
$display("CHECKED");$finish;end endmodule
""")


def test_unlisted_state_codes_do_not_become_zero_outputs(tmp_path):
    # Unlisted codes are outside the supplied legal state domain, not an RTL requirement.
    text = table_spec().replace("(2 bits)", "(3 bits)")
    rtl = table.synth(text, "machine")
    assert rtl
    run(tmp_path, rtl, """
module tb; reg decision; reg [2:0] state; wire [2:0] successor; wire active;
reg [2:0] expected[0:7]; integer s,d;
machine u(decision,state,successor,active);
initial begin
expected[0]=0;expected[1]=2;expected[2]=2;expected[3]=0;
expected[4]=1;expected[5]=3;expected[6]=3;expected[7]=1;
for(s=0;s<4;s=s+1) for(d=0;d<2;d=d+1) begin state=s;decision=d;#1;
if(successor!==expected[2*s+d] || active!==((s>>1)&1)) $fatal(1,"table");end
$display("CHECKED");$finish;end endmodule
""")


def test_named_transition_input_is_not_discarded():
    text = table_spec().split("REST | REST")[0] + """REST (0) --phantom=0--> REST
REST (0) --phantom=1--> MOVE
MOVE (1) --phantom=0--> MOVE
MOVE (1) --phantom=1--> REST
HALT (0) --phantom=0--> MOVE
HALT (0) --phantom=1--> HALT
SYNC (1) --phantom=0--> SYNC
SYNC (1) --phantom=1--> REST
REST=2'b00, MOVE=2'b10, HALT=2'b01, SYNC=2'b11
"""
    assert table.synth(text) is None


def predictor_spec(h=2, k=2):
    return f"""Gshare branch predictor with {h}-bit global history.
{1<<h}-entry PHT table of {k}-bit saturating counters.
predict_index = history XOR predict_pc[{h-1}:0].
train_index = train_history XOR train_pc[{h-1}:0].
predict_taken = PHT[predict_index][{k-1}].
predict_valid=0: outputs are unspecified.
predict_valid=1: history = (history << 1) | predict_taken.
train_valid=1 and train_mispredicted=1: history = (train_history << 1) | train_taken.
train_taken=1 increments; train_taken=0 decrements. Training takes precedence.
The history register is then updated at the next positive clock edge.
If the branch being trained is mispredicted, recover the branch history register according to the recovery equation.
Prediction sees the PHT state before training. Training only modifies the PHT at the next positive clock edge.
PHT counters reset to {k}'b{'0'*(k-1)}1. History register resets to {h}'b{'0'*(h-1)}1.
Synchronous active-high reset.
- input clk
- input reset
- input predict_valid
- input predict_pc ({h+1} bits)
- output predict_taken
- output predict_history ({h} bits)
- input train_valid
- input train_taken
- input train_mispredicted
- input train_history ({h} bits)
- input train_pc ({h+1} bits)
"""


@pytest.mark.parametrize("h,k", [(1, 2), (2, 3)])
def test_gshare_updates_saturation_and_collision_execute(tmp_path, h, k):
    rtl = predictor.synth(predictor_spec(h, k), "predictor")
    assert rtl
    run(tmp_path, rtl, f"""
module tb; reg clk=0,reset=1,pv=1,tv=0,tt=0,mis=0;
reg [{h}:0] ppc=0,tpc=0;reg [{h-1}:0] th=0;
wire pt;wire [{h-1}:0] ph;
integer counters[0:{(1<<h)-1}],hist,nh,expected,i,j,ix;
predictor u(clk,reset,pv,ppc,pt,ph,tv,tt,mis,th,tpc);
initial begin for(j=0;j<{1<<h};j=j+1)counters[j]=1;hist=1;
#1;clk=1;#1;clk=0;reset=0;
for(i=0;i<40;i=i+1) begin
pv=(i%5)!=4;tv=1;tt=i<20;mis=(i%7)==3;th=0;tpc=0;ppc=hist;
expected=(counters[0]>>{k-1})&1;#1;
if(pv && (pt!==expected || ph!==hist))$fatal(1,"pretrain view");
nh=hist;if(pv)nh=((hist<<1)|expected)&{(1<<h)-1};
if(tt && counters[0]<{(1<<k)-1})counters[0]=counters[0]+1;
if(!tt && counters[0]>0)counters[0]=counters[0]-1;
if(mis)nh=tt;hist=nh;
clk=1;#1;clk=0;ppc=hist;pv=1;#1;
if(pt!==((counters[0]>>{k-1})&1) || ph!==hist)$fatal(1,"update/recovery");
end
$display("CHECKED");$finish;end endmodule
""")


@pytest.mark.parametrize("old,new", [
    ("PHT counters reset to 2'b01.", ""),
    ("History register resets to 2'b01.", ""),
    ("predict_taken = PHT[predict_index][1].", "Prediction comes from the PHT table."),
    ("predict_index = history XOR predict_pc[1:0].", "Index uses history and pc XOR."),
    ("predict_valid=0: outputs are unspecified.", ""),
    ("predict_valid=1: history = (history << 1) | predict_taken.", "History is updated on prediction."),
    ("train_valid=1 and train_mispredicted=1: history = (train_history << 1) | train_taken.", "If the branch being trained is mispredicted, recover the branch history register."),
])
def test_gshare_requires_explicit_policy_facts(old, new):
    assert predictor.synth(predictor_spec().replace(old, new)) is None


def test_gshare_conflicting_seeds_decline():
    assert predictor.synth(predictor_spec()+"PHT counters reset to 2'b00.\n") is None


@pytest.mark.parametrize("module", [ca, table, predictor])
def test_public_cli_help_remains_usable(module):
    path = Path(module.__file__)
    result = subprocess.run([sys.executable, str(path.parent/"vibeic_temp.py"), "exec", "--",
                             sys.executable, str(path), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "usage:" in result.stdout, result.stderr
