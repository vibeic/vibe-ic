import re
import shutil
import subprocess
import pytest

import nextstate_misc_synth as nextstate
import shift_register_synth as shift
import threshold_ladder_synth as ladder
import shift_counter_synth as counter


LADDER = """
Charge Level | Sensors Asserted | Outputs to be Asserted
High | c[1], c[2] | None
Middle | c[1] | shed
Low | None | shed

If the previous level was lower than the current level, boost should be asserted.
An active-high synchronous reset places the controller in the state with
no sensors asserted, and all two outputs asserted.
When the zone does not change, boost holds its value.
module LevelUnit(input clk, input reset, input [2:1] c, output shed, output boost);
"""


def test_explicit_encoding_names_override_transition_table_order():
    text = "codes = 0001, 0010 for states maple, cedar, respectively"
    assert nextstate._parse_onehot_encoding(text, ["cedar", "maple"]) == {
        "maple": 1, "cedar": 2}


def test_unbound_external_outputs_do_not_borrow_interface_order():
    text = "next-state signals corresponding to signals state[0] and state[1]"
    assert nextstate._parse_named_bit_map(text, ["landing", "departing"], "state") is None


def test_explicit_output_binding_survives_neutral_names(tmp_path):
    text = """
one-hot state vector
state[1:0] = 01(cedar), 10(maple)
cedar (0) --0--> cedar
cedar (0) --1--> maple
maple (1) --0--> cedar
maple (1) --1--> maple
landing corresponds to state[0]. Departing corresponds to state[1].
module StateUnit(input [1:0] state, input bit_in, output landing, output Departing);
"""
    rtl = nextstate.synth(text, "StateUnit")
    assert rtl is not None
    if shutil.which("iverilog") and shutil.which("vvp"):
        design = tmp_path / "state.sv"
        design.write_text(rtl)
        bench = tmp_path / "probe.sv"
        bench.write_text("""module probe;
reg [1:0] state; reg bit_in; wire landing, Departing;
StateUnit dut(.*);
initial begin
state=1; bit_in=0; #1; if ({landing,Departing}!==2'b10) $fatal;
state=2; bit_in=1; #1; if ({landing,Departing}!==2'b01) $fatal;
$display("INPUT_BINDING=PASS"); $finish;
end endmodule
""")
        executable = tmp_path / "probe.vvp"
        subprocess.run(["iverilog", "-g2012", "-s", "probe", "-o", str(executable),
                        str(design), str(bench)], check=True, capture_output=True)
        run = subprocess.run(["vvp", str(executable)], check=True, capture_output=True, text=True)
        assert "INPUT_BINDING=PASS" in run.stdout


def test_binary_next_state_name_is_not_a_source_binding():
    text = """
Next state Y[1:0]. Implement logic function Y[1] and the Moore flag.
00 | 00, 01 | 0
01 | 00, 01 | 1
module StateUnit(input [1:0] state, input bit_in, output Y0, output flag);
"""
    assert nextstate.synth(text, "StateUnit") is None


def test_synchronous_reset_does_not_choose_the_clock_edge():
    assert ladder.synth(LADDER, "LevelUnit") is None


def test_explicit_falling_clock_is_preserved(tmp_path):
    rtl = ladder.synth(LADDER + "\nThe controller updates on the falling clk edge.\n", "LevelUnit")
    assert rtl is not None
    assert re.search(r"always\s*@\(negedge clk\)", rtl)
    if shutil.which("iverilog"):
        path = tmp_path / "level.sv"
        path.write_text(rtl)
        subprocess.run(["iverilog", "-g2012", "-s", "LevelUnit", "-o",
                        str(tmp_path / "level.vvp"), str(path)], check=True, capture_output=True)


def test_ladder_requires_reset_values_and_hold_semantics():
    text = LADDER.replace("no sensors asserted, and all two outputs asserted", "a known state")
    assert ladder.synth(text + "\nUpdate on the rising clk edge.\n", "LevelUnit") is None


def test_shift_stage_does_not_choose_load_priority():
    text = """
Shift register. E is for enabling shift. R is for value to load.
L is asserted when it should load. w is the input from the previous stage.
Update on the rising clk edge.
module ShiftUnit(input clk, input E, input R, input L, input w, output q);
"""
    assert shift.synth(text, "ShiftUnit") is None


def test_explicit_shift_codes_and_priority_remain_supported():
    text = """
Arithmetic shift register. load has higher priority than ena.
load is active-high. ena is active-high.
Update on the rising clk edge.
2'b0: shift left by 1 bit.
2'b1: shift right by 1 bit.
module ShiftUnit(input clk, input load, input ena, input amount,
input [3:0] data, output [3:0] q);
"""
    assert shift.synth(text, "ShiftUnit") is not None
    assert shift.synth(text.replace("load is active-high", "load is active-low"), "ShiftUnit") is None


def test_explicit_saturating_unit_step_remains_supported():
    text = """
Saturating counter with minimum value 0 and maximum value 7; clamp at both bounds.
Update on the rising clk edge. An active-high synchronous reset sets q to 0.
q = q + 1
module CountUnit(input clk, input reset, output [2:0] q);
"""
    rtl = counter._try_saturating_counter(text, [("clk", 1), ("reset", 1)], [("q", 3)], "CountUnit")
    assert rtl is not None
    assert "if (q < 7) q <= q + 1" in rtl
    assert counter._try_saturating_counter(text.replace("q = q + 1", ""), [("clk", 1), ("reset", 1)], [("q", 3)], "CountUnit") is None


@pytest.mark.parametrize("relation", ["lower", "higher"])
@pytest.mark.parametrize("polarity", ["active-high", "active-low"])
def test_original_generic_ladder_with_explicit_facts(tmp_path, monkeypatch, relation, polarity):
    import test_threshold_ladder_synth as original
    complete = original.LADDER + "\nUpdate on the rising clk edge. When zone does not change, boost holds its value.\n"
    monkeypatch.setattr(original, "LADDER", complete)
    original.test_native_direction_sequence(tmp_path, relation, polarity, "direct")
