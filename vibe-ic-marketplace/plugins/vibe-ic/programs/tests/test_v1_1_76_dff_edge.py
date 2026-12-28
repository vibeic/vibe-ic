#!/usr/bin/env python3
"""test_v1_1_76_dff_edge.py — pins dff_edge_synth.py, the deterministic SOLVER for
the D-flip-flop / edge-detect / edge-capture family.

POSITIVES: each firing VerilogEval-Human problem emits the expected RTL structure
(host-verified 0-mismatch in the PR's corpus sweep — these tests pin the EMITTED
LINES so a refactor can't silently change the synthesized logic).

NEGATIVES (§4.05 NO-LEAK): >=5 fixtures JUST outside the proven envelope that MUST
return None (a wrong sample is strictly worse than a SKIP).
"""
import os
import shutil
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROGRAMS = os.path.dirname(_HERE)
if _PROGRAMS not in sys.path:
    sys.path.insert(0, _PROGRAMS)

import dff_edge_synth as M  # noqa: E402
from _hostpaths import corpus_path  # noqa: E402

DS = str(corpus_path("_extbench/verilog-eval/dataset_spec-to-rtl"))


def _prompt(prob):
    p = os.path.join(DS, f"{prob}_prompt.txt")
    if not os.path.isfile(p):
        pytest.skip(f"dataset prompt {prob} not present on this host")
    with open(p, errors="replace") as f:
        return f.read()


# --------------------------------------------------------------------------- #
# POSITIVES — fire + key emitted lines (real VerilogEval prompts)
# --------------------------------------------------------------------------- #
def test_plain_dff8_fires_with_initial_zero():
    rtl = M.synth(_prompt("Prob034_dff8"))
    assert rtl is not None
    assert "input [7:0] d" in rtl
    assert "output reg [7:0] q" in rtl
    assert "initial" in rtl and "q = 8'b0" in rtl
    assert "always @(posedge clk)" in rtl
    assert "q <= d;" in rtl


def test_unstated_edge_plain_dff_defaults_posedge():
    original = (
        " - input clk\n - input d\n - output q\n"
        "The module should implement a D flip-flop.")
    assert M.synth(original) is None
    complete = original + " Triggered on the positive edge of clk. There is no reset."
    rtl = M.synth(complete)
    assert rtl is not None
    assert "always @(posedge clk)" in rtl
    assert "q <= d;" in rtl


def test_contradictory_edge_still_skips():
    # BOTH positive and negative edge named -> genuinely ambiguous -> MUST SKIP.
    rtl = M.synth(
        " - input clk\n - input d\n - output q\n"
        "A D flip-flop triggered on the positive edge and the negative edge of clk.")
    assert rtl is None, "contradictory edge must SKIP (§4.05 no-leak)"


def test_dff8_sync_reset_zero():
    rtl = M.synth(_prompt("Prob041_dff8r"))
    assert rtl is not None
    assert "always @(posedge clk)" in rtl
    assert "if (reset)" in rtl
    assert "q <= 8'b0;" in rtl
    assert "q <= d;" in rtl
    # synchronous => reset NOT in the sensitivity list
    assert "posedge reset" not in rtl


def test_dff8_sync_reset_to_hex_value_negedge():
    rtl = M.synth(_prompt("Prob046_dff8p"))
    assert rtl is not None
    assert "always @(negedge clk)" in rtl          # negative-edge triggered
    assert "if (reset)" in rtl
    assert "q <= 8'h34;" in rtl                     # reset VALUE = 0x34, not zero
    assert "q <= d;" in rtl


def test_dff8_async_reset_zero():
    rtl = M.synth(_prompt("Prob047_dff8ar"))
    assert rtl is not None
    # asynchronous => reset IS in the sensitivity list, active-high => posedge
    assert "always @(posedge clk, posedge areset)" in rtl
    assert "if (areset)" in rtl
    assert "q <= 8'b0;" in rtl


def test_dff1_async_reset_bare_name():
    rtl = M.synth(_prompt("Prob049_m2014_q4b"))
    assert rtl is not None
    assert "always @(posedge clk, posedge ar)" in rtl
    assert "if (ar)" in rtl
    assert "q <= 1'b0;" in rtl
    assert "q <= d;" in rtl


def test_xor_self_feedback_dff():
    rtl = M.synth(_prompt("Prob053_m2014_q4d"))
    assert rtl is not None
    assert "always @(posedge clk)" in rtl
    assert "out <= in ^ out;" in rtl
    assert "initial" in rtl and "out = 1'b0" in rtl


def test_byte_enable_register():
    rtl = M.synth(_prompt("Prob073_dff16e"))
    assert rtl is not None
    # active-low synchronous reset
    assert "if (!resetn)" in rtl
    assert "q <= 16'b0;" in rtl
    # byte-enable slices
    assert "if (byteena[0])" in rtl
    assert "q[7:0] <= d[7:0];" in rtl
    assert "if (byteena[1])" in rtl
    assert "q[15:8] <= d[15:8];" in rtl


def test_positive_edge_detect():
    prompt = _prompt("Prob054_edgedetect")
    # The comparison names the data edge only. Sampling needs its own edge.
    assert M.synth(prompt) is None
    rtl = M.synth(prompt + "\nSample on the positive edge of clk.")
    assert rtl is not None
    assert "reg [7:0] d_last;" in rtl
    assert "d_last <= in;" in rtl
    assert "pedge <= in & ~d_last;" in rtl          # 0->1 transition formula
    assert "reset" not in rtl                        # pure detect => NO reset


def test_any_edge_detect():
    rtl = M.synth(_prompt("Prob045_edgedetect2"))
    assert rtl is not None
    assert "d_last <= in;" in rtl
    assert "anyedge <= in ^ d_last;" in rtl          # any-edge XOR formula


def test_edge_capture_set_and_hold():
    rtl = M.synth(_prompt("Prob066_edgecapture"))
    assert rtl is not None
    assert "reg [31:0] d_last;" in rtl
    assert "if (reset)" in rtl                       # synchronous reset
    assert "out <= 32'b0;" in rtl
    # set-and-hold (1->0 capture): out keeps its value until reset
    assert "out <= out | (~in & d_last);" in rtl


@pytest.mark.parametrize("width", [1, 5])
def test_dual_edge_flip_flop_passes_lint_and_samples_both_edges(tmp_path, width):
    tools = {name: shutil.which(name) for name in ("verilator", "iverilog", "vvp")}
    if not all(tools.values()):
        pytest.skip("Verilator and Icarus are required for the generated RTL check")
    prompt = (
        f"module EdgeSampler(input clock, input [{width - 1}:0] d, "
        f"output reg [{width - 1}:0] sampled); endmodule\n"
        "Implement a dual-edge triggered flip-flop. Sample d on both edges of "
        "the clock and hold the sampled value between edges. There is no reset."
    )
    rtl = M.synth(prompt, top="EdgeSampler")
    assert rtl is not None
    import deterministic_emit_chain as chain
    kind, public_rtl, rejected = chain.try_emit_ex(prompt, top="EdgeSampler")
    assert kind and public_rtl == rtl, rejected
    design = tmp_path / "EdgeSampler.sv"
    design.write_text(rtl)
    lint = subprocess.run(
        [tools["verilator"], "--lint-only", "--top-module", "EdgeSampler", str(design)],
        capture_output=True, text=True, check=False,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr
    challenge = tmp_path / "challenge.sv"
    challenge.write_text(f"""
module challenge;
  reg clock = 0;
  reg [{width - 1}:0] d = 0;
  wire [{width - 1}:0] sampled;
  reg [{width - 1}:0] expected;
  integer value;
  EdgeSampler dut(clock, d, sampled);
  initial begin
    for (value = 0; value < {1 << width}; value = value + 1) begin
      d = value;
      #2; clock = 1; expected = d;
      #1; if (sampled !== expected) $fatal(1, "rising-edge sample");
      d = ~d;
      #1; if (sampled !== expected) $fatal(1, "hold during high clock");
      #2; clock = 0; expected = d;
      #1; if (sampled !== expected) $fatal(1, "falling-edge sample");
      d = ~d;
      #1; if (sampled !== expected) $fatal(1, "hold during low clock");
    end
    $display("EDGE_SAMPLING_PASS");
    $finish;
  end
endmodule
""")
    executable = tmp_path / "simulation"
    compiled = subprocess.run(
        [tools["iverilog"], "-g2012", "-s", "challenge", "-o", str(executable),
         str(design), str(challenge)], capture_output=True, text=True, check=False,
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    simulated = subprocess.run([tools["vvp"], str(executable)],
                               capture_output=True, text=True, check=False)
    assert simulated.returncode == 0, simulated.stdout + simulated.stderr
    assert "EDGE_SAMPLING_PASS" in simulated.stdout


# --------------------------------------------------------------------------- #
# §4.05 NEGATIVES — MUST return None (no-leak boundary)
# --------------------------------------------------------------------------- #
NEG_FIXTURES = {
    # 2. contradictory edge (both posedge & negedge prose, NOT the dual-edge form)
    "contradictory_edge": """
 - input clk
 - input d
 - output q
A D flip-flop triggered on the positive edge and the negative edge of clk.""",

    # 3. edge CAPTURE without a reset port (capture needs set-and-hold-to-reset)
    "capture_without_reset": """
 - input clk
 - input in (8 bits)
 - output out (8 bits)
Capture when the input changes from 1 to 0.
Triggered on the positive edge of the clock.""",

    # 4. transition direction not stated -> ambiguous (pos/neg/any all undecided)
    "ambiguous_transition": """
 - input clk
 - input in (8 bits)
 - output out (8 bits)
Detect when the input transitions.
Triggered on the positive edge of the clock.""",

    # 5. reset value mentioned but NON-numeric -> not pinned -> SKIP
    "reset_value_unpinned": """
 - input clk
 - input reset
 - input d (8 bits)
 - output q (8 bits)
8 D flip-flops with active high synchronous reset to some configured value.
All DFFs triggered by the positive edge of clk.""",

    # 6. a counter, not a register (out-of-scope keyword)
    "counter_out_of_scope": """
 - input clk
 - input reset
 - output q (4 bits)
A 4-bit counter that increments every clock. Positive edge triggered.""",

    # 7. multi-control load/enable shift stage (Prob061-shape) -> not a plain DFF
    "load_enable_shift_stage": """
 - input clk
 - input w
 - input R
 - input E
 - input L
 - output Q
One stage of a shift register. L loads R, E enables shift of w.
Positive edge triggered.""",

    # 8. two un-disambiguated data inputs feeding one FF -> ambiguous
    "two_data_inputs": """
 - input clk
 - input a
 - input b
 - output q
A flip-flop. Positive edge triggered.""",

    # 9. data width != output width -> structurally inconsistent
    "width_mismatch": """
 - input clk
 - input d (4 bits)
 - output q (8 bits)
8 D flip-flops, positive edge triggered.""",

    # 10. stated DFF count != output width -> inconsistent
    "count_width_mismatch": """
 - input clk
 - input d (8 bits)
 - output q (8 bits)
The module should include 4 D flip-flops, positive edge triggered.""",
}


@pytest.mark.parametrize("name", sorted(NEG_FIXTURES))
def test_no_leak_negative_must_skip(name):
    assert M.synth(NEG_FIXTURES[name]) is None, f"{name} LEAKED a sample (must SKIP)"


def test_at_least_five_negatives():
    assert len(NEG_FIXTURES) >= 5


# --------------------------------------------------------------------------- #
# structural guards
# --------------------------------------------------------------------------- #
def test_empty_and_garbage_skip():
    assert M.synth("") is None
    assert M.synth("   \n  ") is None
    assert M.synth("hello world, this is not a chip spec") is None


def test_skip_returns_none_not_exception():
    # FSM / kmap / lfsr prompts must SKIP cleanly (handled by another solver)
    assert M.synth("""
 - input clk
 - input in
 - output out
A Moore finite state machine. Positive edge triggered.""") is None
