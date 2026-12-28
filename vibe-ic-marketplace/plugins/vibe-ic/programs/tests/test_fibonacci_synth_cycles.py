"""Overflow duration and recurrence through the record bridge."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fibonacci_synth
import record_prompt_context_bridge as bridge

PULSE = "Assert overflow_flag for exactly one clock cycle."
STICKY = "Keep overflow_flag sticky until reset."


def _fib(contract):
    prompt = ("Design a module named `series`, a 3-bit Fibonacci generator. "
              "Inputs clk, rst. Outputs fib_out, overflow_flag. "
              "Update each clock. Auto-restart on overflow. " + contract)
    record = {"input": {"prompt": prompt}}
    rtl = fibonacci_synth.solve(record)
    assert bridge.solve(record) == rtl
    return rtl


@pytest.mark.parametrize("contract", [PULSE + " " + STICKY,
                                      "Do not generate a one-cycle overflow pulse.",
                                      "Make overflow_flag a two-cycle pulse.",
                                      "Pulse overflow_flag for one or two cycles."])
def test_skip_unclear_or_unsupported_duration(contract):
    assert _fib(contract) is None


@pytest.mark.skipif(not shutil.which("iverilog"), reason="requires Icarus")
@pytest.mark.parametrize("contract,held", [
    (PULSE, 0), ("Generate a 1-cycle overflow pulse.", 0),
    ("The `overflow_flag` must pulse high for one clock cycle.", 0),
    ("Assert overflow_flag for a single cycle.", 0),
    ("Generate a one-cycle pulse on overflow_flag.", 0),
    ("Reset with a one-cycle pulse and set overflow_flag on overflow.", 1),
    ("Generate a one-cycle pulse on rst and keep overflow_flag sticky.", 1),
    (STICKY, 1), ("Set overflow_flag after one clock cycle.", 1),
    ("Use a one-cycle reset pulse. Hold overflow_flag until reset.", 1),
])
def test_overflow_cycles(tmp_path, contract, held):
    rtl = _fib(contract)
    (tmp_path / "sim.sv").write_text(rtl + f"""
module tb;
    reg clk = 0, rst = 1;
    wire [2:0] value;
    wire flag;
    series dut(clk, rst, value, flag);
    always #5 clk = !clk;
    integer errors = 0;
    task sample(input [2:0] expected, input expected_flag);
        begin
            @(negedge clk);
            $write("%d/%b ", value, flag);
            if (value !== expected || flag !== expected_flag) errors = errors + 1;
        end
    endtask
    integer restart;
    initial begin
        sample(0, 0);
        rst = 0;
        for (restart = 0; restart < 2; restart = restart + 1) begin
            sample(1, 0); sample(1, 0); sample(2, 0); sample(3, 0);
            sample(0, 1);
            if (restart == 0) begin
                sample(1, {held}); sample(1, {held}); sample(2, {held});
                rst = 1;
                sample(0, 0);
                rst = 0;
            end
        end
        rst = 1;
        sample(0, 0);
        rst = 0;
        sample(1, 0);
        $display("");
        if (errors) $fatal(1, "%0d mismatches", errors);
        $finish;
    end
endmodule
""")
    subprocess.run(["iverilog", "-g2012", "-o", "sim", "sim.sv"], cwd=tmp_path, check=True)
    subprocess.run(["vvp", "sim"], cwd=tmp_path, check=True)


@pytest.mark.skipif(not shutil.which("verilator"), reason="requires Verilator")
@pytest.mark.parametrize("contract", [PULSE, STICKY])
def test_overflow_lint(tmp_path, contract):
    (tmp_path / "series.sv").write_text(_fib(contract))
    subprocess.run(["verilator", "--lint-only", "series.sv"], cwd=tmp_path, check=True)


@pytest.mark.skipif(not shutil.which("iverilog"), reason="requires Icarus")
@pytest.mark.parametrize("contract,held", [
    ("Set overflow_flag on overflow and clear it on the next clock.", 0),
    ("Clear overflow_flag one cycle after overflow.", 0),
    ("Set overflow_flag, then clear it after 1 clock cycle.", 0),
    ("On overflow, assert overflow_flag and de-assert it next cycle.", 0),
    ("Assert overflow_flag. Deassert it on the following clock cycle.", 0),
    ("The overflow flag must be cleared on the next cycle.", 0),
    ("On the next rising clock edge, clear overflow_flag.", 0),
    ("overflow_flag goes low one clock later.", 0),
    ("Clear overflow_flag only on reset.", 1),
    ("Set overflow_flag on overflow. Clear fib_out on reset.", 1),
])
def test_clear_timing(tmp_path, contract, held):
    test_overflow_cycles(tmp_path, contract, held)


@pytest.mark.parametrize("contract", [
    "Clear overflow_flag after two cycles.",
    "If ready then clear overflow_flag next cycle.",
    "Clear overflow_flag on the next clock and only if enabled.",
    "On overflow, set fib_out and clear it next clock.",
    "Set overflow_flag and reset it after two clocks.",
    "The overflow flag returns to zero once read.",
    "overflow_flag resets when acknowledged.",
    "Set overflow_flag and hold it for five cycles.",
    "Clear overflow_flag next cycle. Clear it on read instead.",
    "Set overflow_flag. Clear it when acknowledged.",
    "Set overflow_flag and clear it on the next clock if enabled.",
    "Do not clear overflow_flag on the next cycle.",
    "Clear overflow_flag on the next falling edge.",
    "Clear overflow_flag one cycle after reset.",
    "The overflow flag drops after a programmable delay.",
    "The overflow flag stays high until acknowledged.",
    "Set overflow_flag and clear the flag later.",
    PULSE + " Clear overflow_flag only on reset.",
    STICKY + " Deassert overflow_flag next cycle.",
    "Clear overflow_flag on the next cycle or on request.",
])
def test_unsupported_clear_timing(contract):
    assert _fib(contract) is None
