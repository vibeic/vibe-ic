"""Cycle checks on the RTL returned through the record bridge."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import record_prompt_context_bridge as bridge
import sort_synth


def _sort(n):
    prompt = (f"Design a module named `order_words` for ascending bubble sort. "
              f"N (default is {n}). WIDTH (default is 4). No early termination. "
              "Latency N*(N-1)+2. Inputs clk, rst, start, [N*WIDTH-1:0] in_data. "
              "Outputs done (one cycle), [N*WIDTH-1:0] out_data.")
    record = {"input": {"prompt": prompt}}
    rtl = sort_synth.solve(record)
    assert bridge.solve(record) == rtl
    return rtl


@pytest.mark.parametrize("n", [0, "unspecified"])
def test_skip_invalid_or_unknown_count(n):
    assert _sort(n) is None


@pytest.mark.skipif(not shutil.which("iverilog"), reason="requires Icarus")
@pytest.mark.parametrize("default,n", [(1, 1), (3, 3), (3, 1), (1, 3)])
def test_sort_cycles(tmp_path, default, n):
    rtl = _sort(default)
    assert f"parameter N = {default}" in rtl
    (tmp_path / "sim.sv").write_text(rtl + f"""
module tb;
    localparam N = {n};
    reg clk = 0, rst = 1, start = 0;
    reg [N*4-1:0] data;
    wire [N*4-1:0] result;
    wire done;
    order_words #(.N(N)) dut(clk, rst, start, data, done, result);
    always #5 clk = !clk;
    initial begin
        @(negedge clk);
        rst = 0;
        start = 1;
        data = 12'h219;
        @(negedge clk);
        start = 0;
        data = 0;
        repeat (N*(N-1)) begin
            if (done !== 0) $fatal(1, "early done");
            @(negedge clk);
        end
        if (done !== 0) $fatal(1, "early done");
        @(negedge clk);
        $display("N=%0d done=%b result=%h", N, done, result);
        if (done !== 1 || result !== (N == 1 ? 9 : 12'h921)) $fatal(1);
        @(negedge clk);
        if (done !== 0) $fatal(1, "long done");
        $finish;
    end
endmodule
""")
    subprocess.run(["iverilog", "-g2012", "-o", "sim", "sim.sv"], cwd=tmp_path, check=True)
    subprocess.run(["vvp", "sim"], cwd=tmp_path, check=True)


@pytest.mark.skipif(not shutil.which("verilator"), reason="requires Verilator")
@pytest.mark.parametrize("n", [1, 3])
def test_sort_lint(tmp_path, n):
    (tmp_path / "order_words.sv").write_text(_sort(n))
    subprocess.run(["verilator", "--lint-only", "order_words.sv"], cwd=tmp_path, check=True)
