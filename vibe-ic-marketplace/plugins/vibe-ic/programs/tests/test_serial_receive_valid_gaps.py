"""Accepted serial bits survive gaps and the output cycle consumes no input."""
import subprocess

import pytest

import deterministic_emit_chain as chain
import serdes_width_synth as serdes


def unqualified_prompt(width, order):
    return f"""Implement a serial-to-parallel conversion circuit.
Collect {width} valid serial data bits. Shift {order} first.
Output the completed word on the next clock, whose
input is ignored. Clear receiver state and outputs on asynchronous active-low
reset.
Module name:
 packet_word
Input ports:
 clk: Clock signal.
 rst_n: Active-low reset.
 serial_data: Serial input data.
 data_valid: Input valid.
Output ports:
 word_data: Parallel output data ({width} bits wide).
 word_valid: Output valid.
"""


def prompt(width, order):
    return unqualified_prompt(width, order) + f"""
Update on the rising clk edge. Accept a sample iff data_valid=1.
When data_valid=0, hold receiver state.
Reset clears all receiver state and outputs to zero.
word_valid=1 for one cycle on the clock immediately after {width} accepted samples.
The output-cycle ignores input.
"""


def test_missing_receiver_clock_valid_and_reset_facts_declines():
    assert serdes.synth(unqualified_prompt(3, "MSB")) is None


@pytest.mark.parametrize("width", [3, 5])
@pytest.mark.parametrize("order", ["MSB", "LSB"])
def test_native_accepted_bits_survive_gaps_and_output_cycle(tmp_path, width, order):
    source = prompt(width, order)
    kind, rtl, rejected = chain.try_emit_ex(source, top="packet_word")
    assert kind == "serdes_width", rejected
    assert rtl == serdes.synth(source)
    (tmp_path / "dut.sv").write_text(rtl)
    bit_index = "W-1-i" if order == "MSB" else "i"
    tb = f"""module check;
localparam W={width};
reg clk=0, rst_n=1, serial_data=0, data_valid=0;
wire [W-1:0] word_data;
wire word_valid;
packet_word dut(.*);
task tick(input v, input b, input expected_valid, input [W-1:0] expected_word);
begin
 data_valid=v; serial_data=b; #2; clk=1; #1;
 if(word_valid!==expected_valid) begin
  $display("CHECK_FAIL valid actual=%b expected=%b",word_valid,expected_valid);
  $fatal(1);
 end
 if(expected_valid && word_data!==expected_word) begin
  $display("CHECK_FAIL word actual=%h expected=%h",word_data,expected_word);
  $fatal(1);
 end
 clk=0; #1;
end
endtask
task put_word(input [W-1:0] value, input gaps, input output_input_valid);
integer i;
begin
 for(i=0;i<W;i=i+1) begin
  tick(1,value[{bit_index}],0,0);
  if(gaps && i<W-1) begin tick(0,1,0,0); tick(0,0,0,0); end
 end
 tick(output_input_valid,~value[0],1,value);
end
endtask
task reset;
begin
 rst_n=0; #1;
 if(word_valid!==0 || word_data!==0) $fatal(1,"reset outputs");
 rst_n=1; #1;
end
endtask
initial begin
 reset;
 put_word(5'b10101,1,0);
 tick(0,1,0,0); tick(0,0,0,0);
 put_word(5'b01010,0,1);
 put_word(5'b11100,0,0);
 tick(0,0,0,0);
 tick(1,1,0,0); tick(1,0,0,0);
 reset;
 put_word(5'b00111,1,1);
 put_word(5'b00001,0,0);
 tick(0,0,0,0);
 $display("CHECK_PASS"); $finish;
end
endmodule
"""
    (tmp_path / "check.sv").write_text(tb)
    compiled = subprocess.run(
        ["iverilog", "-g2012", "-s", "check", "-o", str(tmp_path / "sim"),
         str(tmp_path / "dut.sv"), str(tmp_path / "check.sv")],
        capture_output=True, text=True, timeout=20)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    result = subprocess.run(["vvp", str(tmp_path / "sim")],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CHECK_PASS" in result.stdout
