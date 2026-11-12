import subprocess

import counter_popcount_synth as counter
import dff_edge_synth as registers
import dff_primitive_synth as primitive
import lfsr_synth as lfsr
import mealy_sequence_synth as mealy
import pytest


def spec(body, ports):
    return body + "\nmodule unit(" + ports + ");\nendmodule\n"


def run_native(tmp_path, rtl, body):
    assert rtl is not None
    source = tmp_path / "unit.sv"
    source.write_text(rtl + "\nmodule check;\n" + body + "\nendmodule\n")
    executable = tmp_path / "run.vvp"
    compiled = subprocess.run(["iverilog", "-g2012", "-s", "check", "-o", str(executable), str(source)], capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stderr
    result = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_popcount_retains_width_driven_function(tmp_path):
    text = spec("Return the population count of the input vector.", "input [6:0] data, output [3:0] result")
    run_native(tmp_path, counter.synth(text, "unit"), """
reg [6:0] data; wire [3:0] result; integer n, bitno, expected;
unit dut(data, result);
initial begin
  for(n=0;n<128;n=n+1) begin
    data=n; expected=0;
    for(bitno=0;bitno<7;bitno=bitno+1) expected=expected+((n>>bitno)&1);
    #1; if(result !== expected) $fatal(1, "population count");
  end
  $finish;
end
""")


def test_counter_retains_stated_range_reset_and_edge(tmp_path):
    text = spec("A counter counts from 3 through 13. On the positive edge of clk it increments. The synchronous active-high reset resets to 3. After 13, wrap to 3.", "input clk, input reset, output [3:0] q")
    run_native(tmp_path, counter.synth(text, "unit"), """
reg clk=0, reset=1; wire [3:0] q; integer step, expected=3;
unit dut(clk,reset,q);
initial begin
  #1; clk=1; #1; if(q!==3) $fatal(1,"reset"); clk=0; reset=0;
  for(step=0;step<25;step=step+1) begin
    expected=expected==13 ? 3 : expected+1;
    #1; clk=1; #1; if(q!==expected) $fatal(1,"range/wrap"); clk=0;
  end
  $finish;
end
""")


def test_register_samples_declared_negative_edge_without_initial(tmp_path):
    text = spec("A D flip-flop samples d on the negative edge of clk, without a reset.", "input clk, input [4:0] d, output [4:0] q")
    rtl = registers.synth(text, "unit")
    assert rtl and "initial" not in rtl
    run_native(tmp_path, rtl, """
reg clk=1; reg [4:0] d=17; wire [4:0] q;
unit dut(clk,d,q);
initial begin
  #1; clk=0; #1; if(q!==17) $fatal(1,"falling edge");
  d=6; clk=1; #1; if(q!==17) $fatal(1,"must hold at rising edge");
  clk=0; #1; if(q!==6) $fatal(1,"next falling edge"); $finish;
end
""")


def test_primitive_uses_same_declared_edge(tmp_path):
    text = spec("A single D flip-flop samples d on the negative edge of clk.", "input clk, input d, output q")
    rtl = primitive.synth(text, "unit")
    run_native(tmp_path, rtl, """
reg clk=1, d=1; wire q; unit dut(clk,d,q);
initial begin #1; clk=0; #1; if(q!==1) $fatal(1,"declared edge"); $finish; end
""")


def test_galois_retains_explicit_taps_and_seed(tmp_path):
    text = spec("A 7-bit Galois LFSR shifts right. Taps at bit positions 7 and 5. The synchronous active-high reset sets output to 7'h2. Update on the positive edge of clk.", "input clk, input reset, output [6:0] q")
    run_native(tmp_path, lfsr.synth(text, "unit"), """
reg clk=0, reset=1; wire [6:0] q; integer step; reg [6:0] expected=2;
unit dut(clk,reset,q);
initial begin
  #1; clk=1; #1; if(q!==2) $fatal(1,"seed"); clk=0; reset=0;
  for(step=0;step<20;step=step+1) begin
    expected=(expected>>1) ^ (expected[0] ? 7'b1010000 : 0);
    #1; clk=1; #1; if(q!==expected) $fatal(1,"tap recurrence"); clk=0;
  end
  $finish;
end
""")


def test_mealy_retains_complete_transition_table(tmp_path):
    text = spec("""A Mealy machine updates on the positive edge of clk.
Resets into state A. The reset is synchronous active-high.
A=3'b001, B=3'b010, C=3'b100.
A --0 (0)--> A
A --1 (0)--> B
B --0 (1)--> C
B --1 (0)--> B
C --0 (0)--> A
C --1 (1)--> B
""", "input clk, input reset, input bitin, output hit")
    run_native(tmp_path, mealy.synth(text, "unit"), """
reg clk=0, reset=1, bitin=0; wire hit; unit dut(clk,reset,bitin,hit);
initial begin
  #1; clk=1; #1; clk=0; reset=0; bitin=1; #1;
  if(hit!==0) $fatal(1,"A1"); clk=1; #1; clk=0; bitin=0; #1;
  if(hit!==1) $fatal(1,"B0"); clk=1; #1; clk=0; bitin=1; #1;
  if(hit!==1) $fatal(1,"C1"); $finish;
end
""")


@pytest.mark.parametrize("module,text", [
    (counter, spec("A counter counts from 3 through 13. The synchronous active-high reset resets to 3.", "input clk, input reset, output [3:0] q")),
    (counter, spec("Output 1 indicates an even parity input.", "input [6:0] data, output result")),
    (registers, spec("A D flip-flop samples on the positive edge of clk; reset is synchronous.", "input clk, input reset, input d, output q")),
    (registers, spec("A D flip-flop uses byte enables on the positive edge of clk.", "input clk, input [1:0] byteena, input [15:0] d, output [15:0] q")),
    (primitive, spec("A single D flip-flop.", "input clk, input d, output q")),
    (lfsr, spec("A 7-bit Fibonacci LFSR shifts left with feedback q[6] XOR q[3] inserted at the LSB. Reset to zero.", "input clk, input reset, output [6:0] q")),
    (mealy, spec("A Mealy detector for sequence 10011 on the positive edge of clk. Synchronous active-high reset.", "input clk, input reset, input bitin, output hit")),
])
def test_unsupported_facts_use_existing_none_handoff(module, text):
    assert module.synth(text, "unit") is None


@pytest.mark.parametrize("extra", ["If data is 7, result must be zero.", "The result is always all ones."])
def test_popcount_with_unparsed_output_constraint_declines(extra):
    assert counter.synth(spec("Return the population count of the input vector. " + extra,
                              "input [6:0] data, output [3:0] result"), "unit") is None


def test_counter_without_stated_wrap_declines():
    text = spec("A counter counts from 3 through 13. On the positive edge of clk it increments. The synchronous active-high reset resets to 3.",
                "input clk, input reset, output [3:0] q")
    assert counter.synth(text, "unit") is None


def test_lfsr_without_top_feedback_tap_declines():
    text = spec("A 7-bit Galois LFSR shifts right. Taps at bit positions 5 and 3. The synchronous active-high reset sets output to 7'h2. Update on the positive edge of clk.",
                "input clk, input reset, output [6:0] q")
    assert lfsr.synth(text, "unit") is None


def test_lfsr_reset_seed_is_bound_to_reset_clause(tmp_path):
    from pathlib import Path
    fixture = Path(__file__).parent / "fixtures/input_authority/lfsr_seed_scope"
    rtl = lfsr.synth((fixture / "input.txt").read_text(), "feedback_unit")
    assert rtl is not None
    design = tmp_path / "design.sv"
    design.write_text(rtl)
    executable = tmp_path / "check.vvp"
    compiled = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(executable),
                               str(design), str(fixture / "check.sv")], capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stderr
    run = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
