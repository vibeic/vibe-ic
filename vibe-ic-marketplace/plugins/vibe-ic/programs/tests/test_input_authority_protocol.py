import shutil
import subprocess

import modify_complete_synth as supplied
import sequential_waveform_synth as waveform
import serial_protocol_fsm_synth as serial


def record(prompt, ports):
    return {"input": {"prompt": "Module name: DerivedUnit.\n" + prompt,
                      "context": {"unit.v": "module DerivedUnit(" + ports + "); endmodule"}}}


def test_literal_contract_without_unrelated_clock_or_reset(tmp_path):
    rec = record("""Combinational mapping.
| address | result |
|---|---|
| 1'b0 | 2'b10 |
| 1'b1 | 2'b01 |
""", "input address, output [1:0] result")
    rtl = supplied.solve(rec)
    assert rtl is not None
    probe(tmp_path, rtl, "reg address; wire [1:0] result; DerivedUnit dut(.*);",
          "address=0; #1; if(result!==2) $fatal; address=1; #1; if(result!==1) $fatal;")


PIPELINE = """Each stage is registered on the rising clk edge.
An active-high synchronous reset is provided. Reset clears all state and outputs to zero.
Stage 1: result = payload + 4'd1
"""


def test_explicit_pipeline_retains_input_algorithm(tmp_path):
    rtl = supplied.solve(record(PIPELINE, "input clk, input reset, input [3:0] payload, output [3:0] result"))
    assert rtl is not None
    probe(tmp_path, rtl, "reg clk=0, reset=1; reg [3:0] payload=7; wire [3:0] result; DerivedUnit dut(.*);",
          "#1; clk=1; #1; if(result!==0) $fatal; clk=0; reset=0; #1; clk=1; #1; if(result!==8) $fatal;")


def test_pipeline_missing_reset_facts_names_existing_handoff():
    notes = []
    text = PIPELINE.replace("An active-high synchronous reset is provided. Reset clears all state and outputs to zero.", "")
    assert supplied.solve(record(text, "input clk, input reset, input [3:0] payload, output [3:0] result"), notes) is None
    assert any("sequential_timing" in note for note in notes)


def test_conventional_operation_does_not_supply_pipeline_timing():
    text = "Complete a convolutional encoder with constraint length K=3, rate 1/2, g1=111 and g2=101."
    assert supplied.solve(record(text, "input clk, input reset, input data_in, output out1, output out2")) is None


def test_empty_contract_metadata_does_not_invent_output_requirements():
    rec = record("Describe this module interface.", "input payload, output result")
    contract = supplied.extract_contract(rec, [("payload", 1)], [("result", 1)])
    assert contract.is_empty()
    assert contract.unresolved == []


SERIAL = """A serial two's complement Moore machine receives the least significant bit first.
Update on the rising clk edge. An active-high synchronous reset begins a new number with z=0.
module DerivedUnit(input clk, input reset, input x, output z);
"""


def test_serial_complement_requires_clock_and_reset_phase():
    assert serial.synth(SERIAL, "DerivedUnit") is not None
    assert serial.synth(SERIAL.replace("Update on the rising clk edge.", ""), "DerivedUnit") is None
    assert serial.synth(SERIAL.replace("begins a new number with z=0", "is provided"), "DerivedUnit") is None


def test_serial_complement_executes_the_stated_lsb_algorithm(tmp_path):
    rtl = serial.synth(SERIAL, "DerivedUnit")
    assert rtl is not None
    steps = "#1; clk=1; #1; if(z!==0) $fatal; clk=0; reset=0;"
    for bit, expected in [(0, 0), (1, 1), (1, 0), (0, 1)]:
        steps += f" x={bit}; #1; clk=1; #1; if(z!=={expected}) $fatal; clk=0;"
    probe(tmp_path, rtl, "reg clk=0, reset=1, x=0; wire z; DerivedUnit dut(.*);", steps)


def test_serial_framing_does_not_invent_error_recovery():
    text = """Serial receiver: start bit 0, 8 data bits, stop bit 1, idle high, LSB first.
Synchronous active-high reset. module DerivedUnit(input clk, input reset, input in, output done);
"""
    assert serial.synth(text, "DerivedUnit") is None


def test_storage_connection_requires_a_unique_source():
    from test_waveform_storage_transfer import observations, prompt_for
    rows = observations("peer")
    for row in rows:
        if row[0] in (23, 47, 89):
            row[2] = row[3]
    assert waveform.synth(prompt_for(rows), "storage_pair") is None


def probe(tmp_path, rtl, declarations, body):
    assert shutil.which("iverilog") and shutil.which("vvp")
    design, bench, executable = tmp_path / "unit.sv", tmp_path / "probe.sv", tmp_path / "probe.vvp"
    design.write_text(rtl)
    bench.write_text("module probe; " + declarations + " initial begin " + body +
                     ' $display("SOURCE_PROTOCOL=PASS"); $finish; end endmodule')
    subprocess.run(["iverilog", "-g2012", "-s", "probe", "-o", str(executable), str(design), str(bench)], check=True, capture_output=True)
    run = subprocess.run(["vvp", str(executable)], check=True, text=True, capture_output=True)
    assert "SOURCE_PROTOCOL=PASS" in run.stdout
