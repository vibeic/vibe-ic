"""Other controls cannot supply reset timing or polarity to an RTL producer."""
import importlib
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

OTHER = " The external status indicator is asynchronous and active-low."
SYNC = " Synchronous active-high reset."
ASYNC = " Asynchronous active-high reset."


@pytest.mark.parametrize("family,description,timing,output,value", [
    ("fibonacci", "3-bit Fibonacci generator. Inputs clk, rst. Outputs fib_out, overflow_flag. "
     "Update each clock. Auto-restart on overflow. Keep overflow_flag sticky until reset.",
     SYNC, "fib_out", 0),
    ("sort", "ascending bubble sort. N (default is 3). WIDTH (default is 4). No early termination. "
     "Latency N*(N-1)+2. Inputs clk, rst, start, [N*WIDTH-1:0] in_data. "
     "Outputs done (one cycle), [N*WIDTH-1:0] out_data.", ASYNC, "done", 0),
    ("conv_encoder", 'convolutional encoder. The constraint length (K) is fixed at 3. '
     'The generator polynomial g1 is "111" and g2 is "101". Inputs: clk, rst, data_in. '
     'Outputs: encoded_bit1, encoded_bit2.', ASYNC, "encoded_bit1", 0),
    ("dice_roller", "digital dice roller for a 6-sided die. Inputs clk, reset, button. "
     "The counter cycles 1 to 6 while button is HIGH and holds when LOW. "
     "Output dice_value. The FSM has IDLE and ROLLING states.", ASYNC, "dice_value", 1),
])
def test_record_reset(tmp_path, family, description, timing, output, value):
    import record_prompt_context_bridge as bridge
    producer = importlib.import_module(family + "_synth")
    prompt = "Design a module named `device` for " + description

    def emit(suffix):
        record = {"input": {"prompt": prompt + suffix}}
        rtl = producer.solve(record)
        assert rtl and bridge.solve(record) == rtl
        return rtl

    clean = emit(timing)
    rtl = emit(timing + OTHER)
    if shutil.which("iverilog"):
        reset = "reset" if family == "dice_roller" else "rst"
        (tmp_path / "dut.sv").write_text(rtl + f"""
module tb;
  reg clk=0, r=0;
  device dut(.clk(clk), .{reset}(r));
  initial begin
    #1 r=1; #1 clk=1; #1;
    if (dut.{output} !== {value}) $fatal(1,"reset did not initialize {output}");
    $finish;
  end
endmodule
""")
        subprocess.run(["iverilog", "-g2012", "-s", "tb", "dut.sv"], cwd=tmp_path, check=True)
        subprocess.run(["vvp", "a.out"], cwd=tmp_path, check=True)
    assert rtl == clean
    assert emit(OTHER) == emit("")
    assert emit(timing.replace("high", "low")) != clean


MOORE = """Resets into state A. On the positive edge of clk update the Moore state.
A (0) --1--> B
A (0) --0--> A
B (1) --1--> A
B (1) --0--> B
"""


@pytest.mark.parametrize("family,ports,description", [
    ("counter_advanced", "input en, output [3:0] q",
     "A counter counting from 0 to 9. Pause when en is low." + ASYNC),
    ("counter_advanced", "input dir, output [3:0] q",
     "4-bit up/down counter. If dir=1 increment, otherwise decrement." + ASYNC),
    ("dff_edge", "input d, output q",
     "A D flip-flop samples d on the positive edge of clk. Synchronous active-high reset to zero."),
    ("lfsr", "output [6:0] q", "A 7-bit Galois LFSR shifts right. Taps at bit positions 7 and 5. "
     "The synchronous active-high reset sets output to 7'h2. Update on the positive edge of clk."),
    ("serial_protocol_fsm", "input x, output z",
     "A serial two's complement Moore machine receives the least significant bit first. "
     "Update on the rising clk edge. An active-high synchronous reset begins a new number with z=0."),
    ("mealy_sequence", "input bitin, output hit", """A Mealy machine updates on the positive edge of clk.
Resets into state A. The reset is synchronous active-high.
A=3'b001, B=3'b010, C=3'b100.
A --0 (0)--> A
A --1 (0)--> B
B --0 (1)--> C
B --1 (0)--> B
C --0 (0)--> A
C --1 (1)--> B
"""),
    ("full_moore_fsm", "input w, output z", MOORE + SYNC),
    ("behavioral_fsm", "input sample, output result",
     "Detect sequence 101. Set result to 1 forever until reset." + SYNC),
])
def test_text_reset(family, ports, description):
    synth = importlib.import_module(family + "_synth").synth
    prompt = f"module device(input clk, input reset, {ports});\n" + description
    clean = synth(prompt, "device")
    assert clean
    assert synth(prompt + OTHER, "device") == clean


def test_vector_state_reset():
    import fsm_vector_rtl_emit as vector
    header = "module device(input clk, input reset, input w, output z);"
    def emit(extra):
        return vector.emit({"ifc": header, "prompt": MOORE + SYNC + extra})[1]
    assert emit("") and emit("") == emit(OTHER)


def test_contracts():
    import phase1_port_extract
    import spec_complete_extract
    text = "rst is synchronous active-high." + OTHER
    assert phase1_port_extract.extract(text)["reset"]["polarity"] == "active_high"
    assert spec_complete_extract.assess_spec(text, ["rst"], ["q"])["reset"] == {
        "sync": "sync", "polarity": "active_high"}


@pytest.mark.parametrize("declaration,expected", [
    ("Synchronous reset and active-low enable.", (False, None)),
    ("Synchronous reset, active-low enable.", (False, None)),
    ("Enable is active-low, synchronous reset.", (False, None)),
    ("Enable is active-low. Reset is synchronous.", (False, None)),
    ("Active-high reset and asynchronous data.", (None, True)),
    ("Active-high reset. Enable is synchronous.", (None, True)),
    ("Asynchronous, active-low reset.", (True, False)),
    ("An asynchronous reset (active low).", (True, False)),
    ("Synchronous reset. rst is active-low. rst is active-high.", (False, None)),
    ("Synchronous active-high reset. rst is asynchronous.", (None, True)),
    ("rst is synchronous active-high and status is asynchronous active-low.", (False, True)),
    ("Synchronous reset. valid_in is active-low\nReset all outputs to zero.", (False, None)),
])
def test_only_reset_modifiers(declaration, expected):
    from _specrtl_common import reset_traits
    assert reset_traits(declaration, "rst") == expected


def test_source_contract_without_polarity():
    from _specrtl_common import extract_spec_contract
    import spec_complete_extract
    prompt = "Use a synchronous reset and an active-low indicator."
    assert extract_spec_contract(prompt, confirm=False).reset_polarity is None
    assert spec_complete_extract.assess_spec(prompt, ["reset"], ["q"])["reset"] == {
        "sync": "sync", "polarity": None}


def test_reset_on_control_only_does_not_authorize_counter():
    from counter_advanced_synth import synth
    body = "module device(input clk, input reset, output [3:0] q);\n"
    assert synth(body + "4-bit Johnson counter. Q[0] is the least significant bit."
                 + ASYNC + OTHER) is None
    assert synth(body + "4-bit ring counter. Output 0001 shifts to the next bit. "
                 "Asynchronous active-low reset. Status is active-high.") is None


def test_clock_and_level_consumers():
    from test_input_authority_state_updates import predictor_spec
    from test_threshold_ladder_registry_route import LADDER
    from test_counter_packed_port_bounds import complete_extension, prompt
    from test_input_authority_cascade_mapping import calendar_spec
    from test_v1_1_76_serial_protocol_fsm import _word_message_prompt
    from waveform_table_conformance_check import source_multioutput_contract
    from test_public_arithmetic_and_clock_contracts import odd_prompt
    for family, text in [
        ("gshare_predictor", predictor_spec()),
        ("calendar_counter", calendar_spec().replace("active-low", "active-high")),
        ("threshold_ladder", LADDER),
        ("counter_advanced", complete_extension(prompt())),
        ("counter_advanced", odd_prompt()),
    ]:
        synth = importlib.import_module(family + "_synth").synth
        clean = synth(text)
        extra = OTHER if "active low" not in text else " The indicator is synchronous and active-high."
        assert clean and synth(text + extra) == clean, family
    text = _word_message_prompt()
    clean = source_multioutput_contract(text)[0]
    assert clean and source_multioutput_contract(text + OTHER)[0] == clean


def test_record_dispatch_preserves_serial_timing():
    from spec_artifact_registry import generate_from_record
    from test_serdes_decode_synth import _PISO_PROMPT, _SIPO_PROMPT, _SEQ_DEC_PROMPT
    from test_compose_synth import _CASCADE_PROMPT
    from test_accumulate_synth import _ACC_PROMPT

    def emit(text):
        return generate_from_record({"input": {"prompt": text}})

    for text in [
        _PISO_PROMPT,
        _SIPO_PROMPT.replace("### Inputs:", "### Inputs:\n- **`rst`** (1-bit): synchronous active-high reset."),
        _SEQ_DEC_PROMPT.replace("i_rstb", "i_rst").replace("Asynchronous reset (active low)", SYNC),
        "Design the module `sum_unit`.\n\n" + _ACC_PROMPT,
        _CASCADE_PROMPT.replace("rst_n", "rst").replace("active-low", "active-high")
        .replace("When low", "When high").rstrip() + " Reset is active-high",
    ]:
        clean = emit(text)
        assert clean and emit(text + " and the indicator is active-low and asynchronous.") == clean


def test_sync_only_emitters_ignore_unrelated_async_status():
    import dff_primitive_synth
    import moore_arrow_fsm_synth
    for producer, ports, text in [
        (dff_primitive_synth, "input d, output q",
         "D flip-flop on the positive edge of clk. Active high synchronous reset to 0."),
        (moore_arrow_fsm_synth, "input w, output z", MOORE + SYNC),
    ]:
        prompt = f"module device(input clk, input reset, {ports});\n" + text
        clean = producer.synth(prompt, "device")
        assert clean, producer
        assert producer.synth(prompt + OTHER, "device") == clean, producer


def test_checklist_does_not_infer_timing_from_status():
    from spec_coverage_check import extract_checklist
    items = extract_checklist("Active-high reset and asynchronous active-low status.")
    reset = next(item for item in items if item.kind == "reset")
    assert reset.requirement == "reset behavior (active-high)"


def test_named_reset_in_cascade():
    import calendar_counter_synth as calendar
    from test_input_authority_cascade_mapping import calendar_spec
    text = calendar_spec()
    named = text.replace("active-low reset", "active-low reset_guard")
    assert calendar.synth(text) and calendar.synth(named + OTHER) == calendar.synth(text)


def test_explicit_named_reset_beats_a_different_port():
    import compose_synth
    from test_compose_synth import _CASCADE_PROMPT
    prompt = _CASCADE_PROMPT.replace("rst_n", "rst").replace("active-low", "active-high")
    prompt = prompt.replace("When low", "When high")

    def emit(text):
        return compose_synth.solve({"input": {"prompt": text}})

    assert emit(prompt) and emit(prompt + " The external rst_n is active-low.") == emit(prompt)


def test_pulse_detector_keeps_declared_level():
    from general_synth import synth
    text = ("Pulse detection. rst: Active high reset. On the rising clock edge the "
            "sampled sequence 0,1,0 produces a one-cycle indication at its final sample. "
            "Sequence of 01010 produces 00101. Output is registered and asynchronously resets to 0.")
    inputs = [("clk", 1), ("rst", 1), ("d", 1)]
    clean = synth(text, inputs, [("y", 1)])
    assert clean and synth(text + OTHER, inputs, [("y", 1)]) == clean


@pytest.mark.parametrize("declaration", [
    "The reset is an active-low synchronous input.",
    "Reset: active-low (synchronous).",
    "Synchronous reset with active low polarity.",
    "Synchronous reset is active-low when asserted.",
])
def test_plain_reset_descriptions(declaration):
    from _specrtl_common import reset_traits
    assert reset_traits(declaration + " Ready is active-high.", "rst") == (False, False)


def test_registered_status_does_not_set_reset_mode():
    from _specrtl_common import extract_spec_contract
    contract = extract_spec_contract(
        "Active-high reset and a status signal synchronized to the clock.", confirm=False)
    assert contract.reset_mode is None


@pytest.mark.skipif(not shutil.which("verilator"), reason="Verilator unavailable")
def test_verilator_series_reset(tmp_path):
    import record_prompt_context_bridge as bridge
    prompt = ("Design a module named `series`, a 3-bit Fibonacci generator. "
              "Inputs clk, rst. Outputs fib_out, overflow_flag. Update each clock. "
              "Auto-restart on overflow. Assert overflow_flag for exactly one clock cycle."
              + SYNC + OTHER)
    rtl = bridge.solve({"input": {"prompt": prompt}})
    assert rtl
    (tmp_path / "series.sv").write_text(rtl + """
module tb;
  reg clk=0, rst=1;
  wire [2:0] fib_out;
  wire overflow_flag;
  series dut(.*);
  initial begin
    #1 clk=1; #1;
    if (fib_out !== 0 || overflow_flag !== 0) $fatal;
    clk=0; rst=0; #1 clk=1; #1;
    if (fib_out !== 1) $fatal;
    $finish;
  end
endmodule
""")
    subprocess.run(["verilator", "--binary", "--timing", "--top-module", "tb", "series.sv"],
                   cwd=tmp_path, check=True)
    subprocess.run(["obj_dir/Vtb"], cwd=tmp_path, check=True)


def test_reset_status_outputs_are_not_reset_ports():
    from _specrtl_common import extract_spec_contract
    text = "Synchronous active-high reset. reset_done is active-low. rst_status is asynchronous."
    contract = extract_spec_contract(text, confirm=False)
    assert (contract.reset_mode, contract.reset_polarity) == ("synchronous", "active-high")
