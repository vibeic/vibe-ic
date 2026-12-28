"""Exercise the registered decoder through its public record dispatch."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import firstbit_synth
import record_prompt_context_bridge as bridge
import spec_artifact_registry as registry


def record(declaration):
    return {"input": {"prompt": f"""Build a lowest set bit decoder.
One-cycle output latency on the rising edge of clk.
{declaration}. Reset all outputs to zero.
valid_out follows valid_in. found is high when any bit is set.
For zero input the index is zero.
module position(input clk, input rst, input [7:0] data_in, input valid_in,
output [2:0] index, output found, output valid_out);
endmodule"""}}


@pytest.mark.parametrize("declaration", [
    "Synchronous reset. valid_in is active-low",
    "Synchronous reset and active-high valid_in",
    "Synchronous reset. valid_in is active-low\nReset all outputs to zero",
    "Synchronous reset: active-low valid_in",
    "Synchronous active-low reset. valid_out must invert valid_in",
    "Active-low reset. valid_in is synchronous",
    "Asynchronous active-high reset. valid_in is synchronous",
    "Synchronous active-high reset. rst is asynchronous",
    "Synchronous active-low reset. rst is active-high",
])
def test_decline_incomplete_or_conflicting_contract(declaration):
    source = record(declaration)
    assert firstbit_synth.solve(source) is None
    assert registry.generate_from_record(source) is None
    assert bridge.solve(source) is None


def test_unsupported_valid_mapping_falls_through():
    source = record("Synchronous active-high reset. valid_in is active-low")
    data = source["input"]
    data["prompt"] = data["prompt"].replace("follows", "inverts")
    assert registry.generate_from_record(source) is None
    assert bridge.solve(source) is None


@pytest.mark.parametrize("declaration,asserted", [
    ("Synchronous active-high reset", 1),
    ("Synchronous active-low reset", 0),
    ("Synchronous active-high reset. valid_in is active-low", 1),
    ("Synchronous active-low reset and active-high valid_in", 0),
    ("Asynchronous valid_in. Synchronous active-high reset", 1),
    ("Synchronous reset. `rst` is active low", 0),
    ("Active-high synchronous reset", 1),
    ("Synchronous reset, active low", 0),
    ("Synchronous reset active-high", 1),
    ("Synchronous reset. rst is active-high and valid_in is active-low", 1),
])
@pytest.mark.parametrize("tool", [
    pytest.param("iverilog", marks=pytest.mark.skipif(
        not shutil.which("iverilog"), reason="Icarus unavailable")),
    pytest.param("verilator", marks=pytest.mark.skipif(
        not shutil.which("verilator"), reason="Verilator unavailable")),
])
def test_registered_reset(tmp_path, declaration, asserted, tool):
    source = record(declaration)
    rtl = registry.generate_from_record(source)
    assert rtl and rtl == firstbit_synth.solve(source) == bridge.solve(source)
    dut = tmp_path / "decoder.sv"
    dut.write_text(rtl + f"""
module tb;
    reg clk = 0, rst = {asserted}, valid_in = 1;
    wire [2:0] idx;
    wire found, valid_out;
    position dut(clk, rst, 8'h28, valid_in, idx, found, valid_out);
    always #5 clk = ~clk;
    initial begin
        #6 if ({{idx, found, valid_out}} !== 0) $fatal(1, "reset failed");
        rst = ~rst;
        #10 if ({{idx, found, valid_out}} !== 5'b01111) $fatal(1, "decode failed");
        valid_in = 0;
        #10 if (valid_out !== 0) $fatal(1, "valid failed");
        rst = ~rst;
        #2 if (found !== 1) $fatal(1, "early reset");
        #10 if ({{idx, found, valid_out}} !== 0) $fatal(1, "second reset failed");
        $finish;
    end
endmodule
""")
    if tool == "iverilog":
        build = [tool, "-g2012", "-s", "tb", "-o", "sim", dut]
        run = ["vvp", "sim"]
    else:
        build = [tool, "--binary", "--timing", "--top-module", "tb", dut]
        run = ["obj_dir/Vtb"]
    subprocess.run(build, cwd=tmp_path, check=True)
    subprocess.run(run, cwd=tmp_path, check=True)
