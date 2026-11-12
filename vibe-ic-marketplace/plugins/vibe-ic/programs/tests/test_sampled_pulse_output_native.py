"""Native sampled pulse output timing."""
import subprocess

import pytest

import deterministic_emit_chain as chain


def _native(tmp_path, rtl, testbench):
    design = tmp_path / "design.sv"
    test = tmp_path / "check.sv"
    executable = tmp_path / "simulation"
    design.write_text(rtl)
    test.write_text(testbench)
    result = subprocess.run(
        ["iverilog", "-g2012", "-s", "check", "-o", str(executable),
         str(design), str(test)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    result = subprocess.run(["vvp", str(executable)], capture_output=True,
                            text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CHECK_PASS" in result.stdout



@pytest.mark.parametrize("active_low", [False, True])
def test_pulse_output_changes_only_at_sample_or_reset(tmp_path, active_low):
    reset = "rst_n" if active_low else "reset"
    active = 0 if active_low else 1
    prompt = f"""Module name:
    sampled_pulse
Implement pulse detection on the rising clock edge. The sampled sequence
0,1,0 produces a one-cycle indication at its final sample. A sequence of
01010 produces 00101. The output is registered and asynchronously resets to 0.
Input ports:
    clock: Clock signal.
    {reset}: Active {'low' if active_low else 'high'} reset.
    sample: One-bit input.
Output ports:
    indication: One-bit pulse indication.
"""
    kind, rtl, rejected = chain.try_emit_ex(prompt, top="sampled_pulse")
    assert kind == "general_synth" and rtl, rejected
    _native(tmp_path, rtl, f"""module check;
reg clock=0, {reset}={1-active}, sample=0;
wire indication;
sampled_pulse dut(clock,{reset},sample,indication);
always #5 clock=~clock;
reg old1=0, old2=0, expected=0;
integer i;
reg [19:0] pattern=20'b01010110100010100010;
task step(input bit value);
begin
 @(negedge clock); sample=value; #1;
 if(indication!==expected) $fatal(1,"indication changed between samples");
 @(posedge clock);
 expected=!old2 && old1 && !value; old2=old1; old1=value;
 #1;
 if(indication!==expected) $fatal(1,"sampled pulse mismatch");
end endtask
initial begin
 #1; {reset}={active}; #1;
 if(indication!==0) $fatal(1,"reset did not clear indication");
 {reset}={1-active};
 for(i=19;i>=0;i=i-1) step(pattern[i]);
 @(negedge clock); {reset}={active}; #1;
 if(indication!==0) $fatal(1,"asynchronous reset failed");
 expected=0; old1=0; old2=0; {reset}={1-active};
 step(0); step(1); step(0); step(1); step(0);
 $display("CHECK_PASS"); $finish;
end endmodule
""")
