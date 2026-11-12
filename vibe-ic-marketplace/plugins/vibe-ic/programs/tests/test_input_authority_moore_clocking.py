"""Public clock/reset contracts for complete Moore machines; moved unchanged."""
import shutil
import subprocess
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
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
