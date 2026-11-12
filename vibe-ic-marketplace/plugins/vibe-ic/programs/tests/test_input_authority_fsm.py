"""New input-derived development specifications, with native behavioral checks."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import onehot_fsm_synth as onehot
import full_moore_fsm_synth as moore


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


def onehot_spec(encoding="(4'b1000,4'b0010)"):
    return f"""Combinational one-hot next-state equations. (WAIT,RUN) = {encoding}
- input state (4 bits)
- input d
- output WAIT_next
- output RUN_next
- output go
WAIT (go=0) --d=0--> WAIT
WAIT (go=0) --d=1--> RUN
RUN (go=1) --d=0--> RUN
RUN (go=1) --d=1--> WAIT
"""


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
    ("--d=0-->", "--not always-->"),
])
def test_incomplete_or_unparsed_state_facts_decline(old, new):
    assert onehot.synth(onehot_spec().replace(old, new)) is None


def test_overlapping_transitions_do_not_gain_implicit_priority():
    assert onehot.synth(onehot_spec() + "WAIT (go=0) --always--> WAIT\n") is None


def moore_spec(clock="On the falling edge of the clock.", encoding=""):
    return f"""Complete Moore machine. {clock} {encoding}
Synchronous active-high reset resets the machine to state REST.
- input clock
- input reset
- input request
- output active
REST | REST, WORK | 0
WORK | WORK, REST | 1
"""


def test_full_moore_missing_clock_edge_declines():
    assert moore.synth(moore_spec("")) is None


def test_full_moore_does_not_overwrite_explicit_encoding():
    assert moore.synth(moore_spec(encoding="Use one-hot encoding for states.")) is None


@pytest.mark.parametrize("word,level", [("falling", 0), ("rising", 1)])
def test_full_moore_state_updates_use_the_stated_clock_edge(tmp_path, word, level):
    rtl = moore.synth(moore_spec(f"On the {word} edge of the clock."), "machine")
    assert rtl
    run(tmp_path, rtl, f"""
module tb; reg clock={1-level}, reset=1, request=0; wire active;
machine u(clock,reset,request,active);
initial begin #1; clock={level}; #1; clock={1-level}; reset=0;
request=1; #1; if(active!==0) $fatal(1,"wrong edge");
clock={level}; #1; if(active!==1) $fatal(1,"stated edge ignored");
clock={1-level}; #1; if(active!==1) $fatal(1,"updated on opposite edge");
$display("CHECKED"); $finish; end endmodule
""")


@pytest.mark.parametrize("module", [onehot, moore])
def test_public_cli_help_remains_usable(module):
    path = Path(module.__file__)
    result = subprocess.run([sys.executable, str(path.parent/"vibeic_temp.py"), "exec", "--",
                             sys.executable, str(path), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "usage:" in result.stdout, result.stderr
