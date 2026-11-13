"""New input-derived development specifications, with native behavioral checks."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import onehot_fsm_synth as onehot


def run(tmp_path, rtl, tb):
    assert shutil.which("iverilog") and shutil.which("vvp")
    src = tmp_path / "case.sv"
    src.write_text(rtl + tb)
    binary = tmp_path / "simulation"
    build = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(binary), str(src)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    sim = subprocess.run(["vvp", str(binary)], capture_output=True, text=True)
    assert sim.returncode == 0 and "CHECKED" in sim.stdout, sim.stdout + sim.stderr


def onehot_spec(encoding="(4'b1000,4'b0010)", alias="WAIT_next", target="WAIT", bind=True):
    bindings = f"{alias} = (next_state == {target})\nRUN_next = (next_state == RUN)\n" if bind else ""
    return f"""Combinational one-hot next-state equations. (WAIT,RUN) = {encoding}
- input state (4 bits)
- input d
- output {alias}
- output RUN_next
- output go
WAIT (go=0) --d=0--> WAIT
WAIT (go=0) --d=1--> RUN
RUN (go=1) --d=0--> RUN
RUN (go=1) --d=1--> WAIT
{bindings}"""


@pytest.mark.parametrize("encoding,wcode,rcode", [
    ("(4'b1000,4'b0010)", 8, 2),
    ("(4'h2,4'h8)", 2, 8),
])
def test_actual_encoding_values_drive_the_boolean_function(tmp_path, encoding, wcode, rcode):
    rtl = onehot.synth(onehot_spec(encoding), "machine")
    assert rtl
    run(tmp_path, rtl, f"""
module tb; reg [3:0] state; reg d; wire wn,rn,go; integer s,x;
machine u(state,d,wn,rn,go);
initial begin for(s=0;s<2;s=s+1) for(x=0;x<2;x=x+1) begin
state=s ? {rcode} : {wcode}; d=x; #1;
if(wn!==((!s&&!x)||(s&&x)) || rn!==((!s&&x)||(s&&!x)) || go!==s)
$fatal(1,"encoding function"); end
$display("CHECKED"); $finish; end endmodule
""")


@pytest.mark.parametrize("encoding", [
    "(4'b1000,4'b0011)", "(4'b1000,4'b1000)", "(4'b1000,4'b0000)",
    "(4'b1000,4'b0020)", "(4'b1000,4'b0010 + 1)", "",
])
def test_encoding_is_not_inferred_from_tuple_position(encoding):
    assert onehot.synth(onehot_spec(encoding)) is None


@pytest.mark.parametrize("old,new", [
    ("WAIT (go=0) --d=0--> WAIT\n", ""),
    ("WAIT (go=0) --d=1--> RUN", "WAIT (go=1) --d=1--> RUN"),
    ("WAIT (go=0)", "WAIT ()"),
    ("--d=0-->", "--phantom=0-->"),
    ("--d=0-->", "--go=0-->"),
    ("- input d\n", "- input d (2 bits)\n"),
    ("--d=0-->", "--not always-->"),
])
def test_incomplete_or_unparsed_state_facts_decline(old, new):
    assert onehot.synth(onehot_spec().replace(old, new)) is None


def test_overlapping_transitions_do_not_gain_implicit_priority():
    assert onehot.synth(onehot_spec() + "WAIT (go=0) --always--> WAIT\n") is None


@pytest.mark.parametrize("module", [onehot])
def test_public_cli_help_remains_usable(module):
    path = Path(module.__file__)
    result = subprocess.run([sys.executable, str(path.parent/"vibeic_temp.py"), "exec", "--",
                             sys.executable, str(path), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "usage:" in result.stdout, result.stderr


@pytest.mark.parametrize("alias", ["WAIT_next", "chosen"])
def test_explicit_binding_controls_external_next_signal(tmp_path, alias):
    rtl = onehot.synth(onehot_spec(alias=alias, target="RUN"), "machine")
    assert rtl
    run(tmp_path, rtl, """
module tb; reg [3:0] state; reg d; wire selected,rn,go; integer s,x;
machine u(state,d,selected,rn,go);
initial begin for(s=0;s<2;s=s+1) for(x=0;x<2;x=x+1) begin
state=s ? 2 : 8; d=x; #1;
if(selected!==((!s&&x)||(s&&!x)) || rn!==selected || go!==s)
$fatal(1,"explicit external binding"); end
$display("CHECKED"); $finish; end endmodule
""")


def test_missing_external_binding_is_not_inferred_from_a_suffix():
    assert onehot.synth(onehot_spec(bind=False)) is None


def test_unknown_state_in_external_binding_declines():
    assert onehot.synth(onehot_spec(target="ABSENT")) is None


def test_complete_table_can_ignore_a_declared_input(tmp_path):
    prompt = onehot_spec().replace("- input d\n", "- input d\n- input spare\n")
    prompt += "\nThe spare input does not affect outputs or next-state equations.\n"
    rtl = onehot.synth(prompt, "machine")
    assert rtl
    run(tmp_path, rtl, """
module tb; reg [3:0] state; reg d,spare; wire wn,rn,go; integer s,x,u;
machine dut(.state(state),.d(d),.spare(spare),.WAIT_next(wn),.RUN_next(rn),.go(go));
initial begin
for(s=0;s<2;s=s+1) for(x=0;x<2;x=x+1) for(u=0;u<2;u=u+1) begin
state=s ? 2 : 8; d=x; spare=u; #1;
if(wn!==((!s&&!x)||(s&&x)) || rn!==((!s&&x)||(s&&!x)) || go!==s)
$fatal(1,"explicit ignored input changed the defined function");
end
$display("CHECKED"); $finish; end endmodule
""")


def test_original_incomplete_state_table_remains_an_explicit_handoff():
    prompt = """
Implement a module named TopModule.
 - input  d
 - input  ack
 - input  state (3 bits)
 - output A_next
 - output B_next
 - output go

Implement the Moore state machine using a one-hot encoding.

state   (output)   --input--> next state
  A     ()         --d=0--> A
  A     ()         --d=1--> B
  B     (go=1)     --ack=0--> B
  B     (go=1)     --ack=1--> A

one-hot encoding: (A, B, C) = (3'b001, 3'b010, 3'b100)
"""
    assert onehot.synth(prompt, "TopModule") is None
