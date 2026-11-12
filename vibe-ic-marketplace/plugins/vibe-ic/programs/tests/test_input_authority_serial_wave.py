import subprocess
from pathlib import Path

import pytest

import serdes_width_synth as serdes
import signal_gen_synth as signal


def qualified_receive(width=3, order="MSB"):
    from test_serial_receive_valid_gaps import unqualified_prompt
    return unqualified_prompt(width, order) + f"""
Update on the rising clk edge. Accept a sample iff data_valid=1.
When data_valid=0, hold receiver state.
Reset clears all receiver state and outputs to zero.
word_valid=1 for one cycle on the clock immediately after {width} accepted samples.
The output-cycle ignores input.
"""


def test_serial_receiver_does_not_invent_timing_or_valid_polarity():
    from test_serial_receive_valid_gaps import unqualified_prompt
    assert serdes.synth(unqualified_prompt(3, "MSB")) is None
    complete = qualified_receive()
    assert serdes.synth(complete) is not None
    assert serdes.synth(complete.replace("iff data_valid=1", "iff data_valid=0")) is None
    assert serdes.synth(complete.replace("rising clk edge", "falling clk edge")) is None


@pytest.mark.parametrize("width", [3, 5])
@pytest.mark.parametrize("order", ["MSB", "LSB"])
def test_complete_receiver_replays_gaps_and_output_cycle(tmp_path, monkeypatch, width, order):
    import test_serial_receive_valid_gaps as original
    complete = qualified_receive(width, order)
    monkeypatch.setattr(original, "prompt", lambda _width, _order: complete)
    original.test_native_accepted_bits_survive_gaps_and_output_cycle(tmp_path, width, order)


CLOCK = """A clock generator.
PERIOD=8. initial clk=1; #(PERIOD/2) clk=~clk;
module ClockUnit(output clk);
"""


def test_clock_generator_requires_phase_and_toggle_equation(tmp_path):
    assert signal.synth(CLOCK.replace("initial clk=1;", ""), "ClockUnit") is None
    assert signal.synth(CLOCK.replace("#(PERIOD/2) clk=~clk;", ""), "ClockUnit") is None
    rtl = signal.synth(CLOCK, "ClockUnit")
    assert rtl is not None
    design, bench, executable = tmp_path / "clock.sv", tmp_path / "probe.sv", tmp_path / "probe.vvp"
    design.write_text(rtl)
    bench.write_text('module probe; wire clk; ClockUnit dut(.*); initial begin #1; if(clk!==1) $fatal; #4; if(clk!==0) $fatal; #4; if(clk!==1) $fatal; $display("SOURCE_CLOCK=PASS"); $finish; end endmodule')
    subprocess.run(["iverilog", "-g2012", "-s", "probe", "-o", str(executable), str(design), str(bench)], check=True, capture_output=True)
    run = subprocess.run(["vvp", str(executable)], check=True, capture_output=True, text=True)
    assert "SOURCE_CLOCK=PASS" in run.stdout


SQUARE = """A square wave generator. Update on the rising clk edge.
reg [3:0] count; initial count=0; initial wave_out=0;
count==freq-1: count=0, wave_out=~wave_out; otherwise: count=count+1, wave_out holds.
module WaveUnit(input clk, input [3:0] freq, output wave_out);
"""


def test_square_wave_requires_the_complete_source_recurrence(tmp_path):
    assert signal.synth(SQUARE.replace("initial wave_out=0;", ""), "WaveUnit") is None
    assert signal.synth(SQUARE.replace("otherwise: count=count+1, wave_out holds.", ""), "WaveUnit") is None
    rtl = signal.synth(SQUARE, "WaveUnit")
    assert rtl is not None
    design, bench, executable = tmp_path / "square.sv", tmp_path / "probe.sv", tmp_path / "probe.vvp"
    design.write_text(rtl)
    body = ""
    for index in range(1, 10):
        body += f"#1; clk=1; #1; if(wave_out!=={(index // 3) % 2}) $fatal; clk=0;"
    bench.write_text("module probe; reg clk=0; reg [3:0] freq=3; wire wave_out; WaveUnit dut(.*); initial begin " + body + ' $display("SOURCE_SQUARE=PASS"); $finish; end endmodule')
    subprocess.run(["iverilog", "-g2012", "-s", "probe", "-o", str(executable), str(design), str(bench)], check=True, capture_output=True)
    run = subprocess.run(["vvp", str(executable)], check=True, capture_output=True, text=True)
    assert "SOURCE_SQUARE=PASS" in run.stdout


def test_triangle_peak_does_not_choose_endpoint_hold_or_reset_phase():
    text = """A signal generator for a triangle wave between 0 and 9; increment and decrement.
module WaveUnit(input clk, input rst_n, output [3:0] wave);
"""
    assert signal.synth(text, "WaveUnit") is None


def test_real_period_preserves_existing_ai_handoff():
    fixture = Path(__file__).parent / 'fixtures/input_authority/clock_real_period/input.txt'
    assert signal.synth(fixture.read_text(), 'dut') is None


@pytest.mark.parametrize('declaration', [
    'parameter real PERIOD=3;', 'PERIOD=3.0;', 'PERIOD=3e0;', 'PERIOD=3+2;',
])
def test_period_parser_does_not_accept_an_integer_prefix(declaration):
    assert signal.synth(CLOCK.replace('PERIOD=8.', declaration), 'ClockUnit') is None
