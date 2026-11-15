"""Native data/valid pipeline alignment."""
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



@pytest.mark.parametrize("width", [3, 9])
def test_pipeline_valid_identifies_the_accepted_sum(tmp_path, width):
    prompt = f"""Module name:
    sum_stream
Implement a pipelined adder. Several registers synchronize the input enable.
The output enable indicates availability of the corresponding accepted sum.
Input ports:
    clock: Clock input.
    rst_n: Active low asynchronous reset.
    input_enable: Input enable.
    left: {width}-bit operand.
    right: {width}-bit operand.
Output ports:
    total: {width + 1}-bit sum.
    out_en: Output enable.
"""
    kind, rtl, rejected = chain.try_emit_ex(prompt, top="sum_stream")
    # Neither a sampling edge nor reset state values are supplied by this input.
    assert kind is None and rtl is None and rejected == []
