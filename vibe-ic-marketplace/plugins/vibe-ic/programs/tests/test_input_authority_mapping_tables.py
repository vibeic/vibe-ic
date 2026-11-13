import shutil
import subprocess

import mux_synth as mux
import mux_compare_synth as compare
import oracle_table_synth as oracle
import residual_combinational_synth as residual
import table_lut_synth as lut
import waveform_ext_synth as wave_ext
import waveform_truth_table_synth as wave


LEGAL_FSM = """Implement just the next-state logic for state[0].
The output next_bit is state[0].
module LegalDomain(input [1:0] state, input event_bit, output next_bit);
The state codes state = 00, 01 for states Cedar, Birch, respectively.
Cedar (0) --0--> Cedar
Cedar (0) --1--> Birch
Birch (1) --0--> Cedar
Birch (1) --1--> Birch
"""


def test_declared_fsm_domain_may_exclude_unused_encodings():
    assert oracle.synth(LEGAL_FSM, "LegalDomain") is not None


def test_declared_fsm_domain_still_requires_every_transition():
    assert oracle.synth(LEGAL_FSM.replace("Birch (1) --1--> Birch", ""), "LegalDomain") is None


def test_conflicting_fsm_transition_is_not_overwritten():
    import kmap_truth_table_oracle_check as tables
    assert tables.build_oracle(LEGAL_FSM + "Cedar (0) --0--> Birch\n") is None


MUX = """A combinational two-input multiplexer.
module SelectUnit(input sel, input [2:0] first, input [2:0] second, output [2:0] value);
"""


def test_mux_requires_source_mapping():
    assert mux.synth(MUX, "SelectUnit") is None


def test_reversed_mapping_is_taken_from_input(tmp_path):
    rtl = mux.synth(MUX + "\nsel=0 selects second. sel=1 selects first.\n", "SelectUnit")
    assert rtl is not None
    if shutil.which("iverilog") and shutil.which("vvp"):
        design = tmp_path / "select.sv"
        design.write_text(rtl)
        bench = tmp_path / "probe.sv"
        bench.write_text("""module probe;
reg sel; reg [2:0] first=2, second=5; wire [2:0] value;
SelectUnit dut(.*);
initial begin sel=0; #1; if(value!==5) $fatal;
sel=1; #1; if(value!==2) $fatal;
$display("SOURCE_MAP=PASS"); $finish; end endmodule
""")
        executable = tmp_path / "probe.vvp"
        subprocess.run(["iverilog", "-g2012", "-s", "probe", "-o", str(executable),
                        str(design), str(bench)], check=True, capture_output=True)
        run = subprocess.run(["vvp", str(executable)], check=True, capture_output=True, text=True)
        assert "SOURCE_MAP=PASS" in run.stdout


def test_packed_mux_word_does_not_supply_slice_order():
    text = """A combinational multiplexer over a packed input.
module PackedUnit(input [1:0] sel, input [3:0] data, output value);
"""
    assert mux.synth(text, "PackedUnit") is None


def test_original_generic_sequential_waveform_with_complete_relation():
    from test_waveform_truth_table_synth import _SEQ_FF_PROMPT
    complete = _SEQ_FF_PROMPT
    assert wave.synth(complete, "TopModule") is not None
    assert wave.synth(complete.replace("Update on the rising clk edge.", ""), "TopModule") is None


def test_record_mux_without_mapping_declines():
    assert compare.solve({"input":{"prompt":MUX}}) is None


def test_comparator_enable_polarity_is_not_inferred():
    text = """An unsigned combinational comparator.
module CompareUnit(input [2:0] left, input [2:0] right, input enable,
output gt, output lt, output eq);
"""
    assert compare.solve({"input":{"prompt":text}}) is None


def test_uncontrolled_unsigned_compare_remains_available():
    text = """An unsigned combinational comparator.
gt is 1 exactly when left > right; lt is 1 exactly when left < right;
eq is 1 exactly when left == right. These flags are otherwise zero.
module CompareUnit(input [2:0] left, input [2:0] right, output gt, output lt, output eq);
"""
    assert compare.solve({"input":{"prompt":text}}) is not None


def test_conflicting_truth_table_does_not_overwrite_source():
    text = """Implement this truth table.
module LogicUnit(input a, input b, output result);
a | b | result
0 | 0 | 0
0 | 1 | 1
1 | 0 | 1
1 | 1 | 0
0 | 0 | 1
"""
    assert oracle.synth(text, "LogicUnit") is None


def test_complete_truth_table_is_retained():
    text = """Implement this truth table.
module LogicUnit(input a, input b, output result);
a | b | result
0 | 0 | 0
0 | 1 | 1
1 | 0 | 1
1 | 1 | 0
"""
    assert oracle.synth(text, "LogicUnit") is not None


def test_equality_clause_does_not_invent_true_arm():
    text = """Combinational ready is 0 if a equals b, otherwise ready is 0.
module EqualityUnit(input [2:0] a, input [2:0] b, output ready);
"""
    assert residual.synth(text, "EqualityUnit") is None


def test_constant_output_retains_its_complete_meaning():
    assert residual.synth("Always drive logic low. module ConstantUnit(output q);", "ConstantUnit")


def test_map_defaults_are_not_shared_between_outputs():
    text = """A combinational literal map. Invalid codes set data_out to 3'b001.
Invalid codes set flag_out to 3'b010.
module LookupUnit(input [1:0] code_in, output [2:0] data_out, output [2:0] flag_out);
| code_in | data_out | flag_out |
|---|---|---|
| 2'b00 | 3'b001 | 3'b010 |
| 2'b01 | 3'b010 | 3'b011 |
| 2'b10 | 3'b011 | 3'b100 |
"""
    rtl = lut.solve({"input":{"prompt":text}})
    assert rtl is not None
    assert "default: begin data_out = 3'd1; flag_out = 3'd2; end" in rtl
    assert lut.solve({"input":{"prompt":text.replace(
        "Invalid codes set flag_out to 3'b010.", "")}}) is None
    assert lut.solve({"input":{"prompt":text +
        "\nInvalid codes set flag_out to 3'b001."}}) is None


def test_complete_declared_table_remains_supported():
    text = """A combinational literal table.
module LookupUnit(input [1:0] code_in, output data_out);
| code_in | data_out |
|---|---|
| 2'b00 | 1'b0 |
| 2'b01 | 1'b1 |
| 2'b10 | 1'b1 |
| 2'b11 | 1'b0 |
"""
    assert lut.solve({"input":{"prompt":text}}) is not None


def test_sparse_waveform_does_not_set_unobserved_combinations_to_zero():
    body = """module WaveUnit(
input a,
input b,
output q
);
time a b q
0ns 0 0 0
1ns 0 1 1
"""
    assert wave.synth("A combinational circuit.\n"+body, "WaveUnit") is None
    assert wave_ext.synth("A circuit described by this waveform.\n"+body, "WaveUnit") is None


def test_complete_waveform_boolean_relation_is_retained():
    body = """module WaveUnit(
input a,
input b,
output q
);
time a b q
0ns 0 0 0
1ns 0 1 1
2ns 1 0 1
3ns 1 1 0
"""
    assert wave.synth("A combinational circuit.\n"+body, "WaveUnit")
    assert wave_ext.synth("A circuit described by this waveform.\n"+body, "WaveUnit")
