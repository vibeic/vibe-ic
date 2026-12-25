from pathlib import Path
import shutil
import subprocess

import pytest

from cpu_boot_latency_oracle_tb_gen import bind_gls_boot_reset, emit_case_oracle_from_ports
from sdf_gate_sim import (bench_input_delays, bind_bench_clock, bridge_bench_inputs, declared_sdc_clocks,
                          delay_bench_start)
from testbench_gen import stamp_generated


def boot_fixture(reset, period=10, delay=2, mode="unnamed"):
    case = {
        "name": "boot_check",
        "stimulus": "Reset release before first activity",
        "expected": "within 10 cycles",
    }
    bench = stamp_generated(
        emit_case_oracle_from_ports(
            case, "core", [("clk", ""), (reset, "")], [("valid", "")], []
        ),
        "_emit_case_boot_latency_oracle",
    )
    physical = "clk" if mode == "unnamed" else "core_clock"
    reference = {
        "alias": "clk", "wrong": "other", "prefix": "core_clock-other",
    }.get(mode, physical)
    name = "" if mode == "unnamed" else " -name core_clock"
    virtual = (f"create_clock -name {reference} -period 20\n"
               if reference != physical else "")
    sdc = (
        "set_units -time ns\n"
        f"create_clock{name} -period {period} [get_ports {{clk}}]\n"
        f"{virtual}"
        f"set_input_delay {delay} -clock [get_clocks {{{reference}}}] [get_ports {{{reset}}}]\n"
    )
    return bench, sdc


def bound_fixture(tmp_path: Path, reset, period=10, delay=2, mode="unnamed"):
    producer, sdc = boot_fixture(reset, period, delay, mode)
    path = tmp_path / "case.sdc"
    path.write_text(sdc)
    clocks = declared_sdc_clocks(path, [])
    bench, clock = bind_bench_clock(producer, "u_dut", clocks)
    return producer, bench, clock, sdc, bench_input_delays(bench, clocks, sdc)


@pytest.mark.parametrize("reset,on,off", [("rst", 1, 0), ("rst_n", 0, 1)])
def test_boot_reset_binding_preserves_observations(tmp_path, reset, on, off):
    producer, bench, clock, sdc, delays = bound_fixture(tmp_path, reset, 14, 6, "named")
    bound, timing = bind_gls_boot_reset(bench, producer, clock, "u_dut", delays, sdc)
    assert "initial begin\n    #14;\n    forever #7 clk = ~clk;" in bound
    assert f"{reset} = 1'b{on};" in bound
    assert f"repeat (8) @(posedge clk);\n    {reset} <= 1'b{off};" in bound
    observation = "    _first_activity_cycle = -1;"
    assert bound.split(observation)[1] == bench.split(observation)[1]
    assert timing["pin_arrival"] == "6" and timing["asserted_captures"] == 8
    unrelated = ("create_clock -name clk -period 20\n"
                 "set_input_delay 2 -clock clk -clock_fall [get_ports {rdata}]\n")
    assert bind_gls_boot_reset(bench, producer, clock, "u_dut", delays, sdc + unrelated) == (bound, timing)
    assert bind_gls_boot_reset(bound, producer, clock, "u_dut", delays, sdc) == (bound, {})


def test_boot_binding_requires_producer_and_rising_input_delay(tmp_path):
    producer, bench, clock, sdc, _ = bound_fixture(tmp_path, "rst")
    assert bind_gls_boot_reset(bench, "", clock, "u_dut", {"rst": "2"}, sdc) == (bench, {})
    assert bind_gls_boot_reset(bench, producer, clock, "u_dut", {}, sdc) == (bench, {})
    falling_sdc = sdc.replace("set_input_delay 2", "set_input_delay 2 -clock_fall")
    assert bind_gls_boot_reset(
        bench, producer, clock, "u_dut", {"rst": "2"}, falling_sdc
    ) == (bench, {})


@pytest.mark.parametrize("reset", ["rst", "rst_n"])
@pytest.mark.parametrize("mode", ["alias", "wrong", "prefix"])
def test_boot_binding_ignores_virtual_clock(tmp_path, reset, mode):
    producer, bench, clock, sdc, delays = bound_fixture(tmp_path, reset, 14, 6, mode)
    assert bind_gls_boot_reset(bench, producer, clock, "u_dut", delays, sdc) == (bench, {})
    assert bind_gls_boot_reset(bench, producer, clock, "u_dut", delays, "") == (bench, {})


@pytest.mark.parametrize("reset,asserted", [("rst", 1), ("rst_n", 0)])
@pytest.mark.parametrize("activity_cycle", [10, 11, 99])
@pytest.mark.parametrize("period,delay,captures", [(10, 2, 10), (14, 6, 8)])
def test_native_boot_deadline(tmp_path, reset, asserted, activity_cycle, period, delay, captures):
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("requires Icarus")
    producer, bench, clock, sdc, input_delays = bound_fixture(tmp_path, reset, period, delay)
    bench, timing = bind_gls_boot_reset(bench, producer, clock, "u_dut", input_delays, sdc)
    assert timing["asserted_captures"] == captures
    dut = f"""module core(input clk, input {reset}, output valid);
      integer edges = 0;
      integer active_edges = 0;
      integer reset_captures = 0;
      always @(posedge clk) begin
        edges <= edges + 1;
        if (edges == 0 && ($time != {period + period // 2} || {reset} !== 1'b{asserted}))
          $fatal(1, "initial inputs unsettled");
        if ({reset} === 1'b{asserted}) reset_captures <= reset_captures + 1;
        if ({reset} === 1'b{1 - asserted}) begin
          if (active_edges == 0 && reset_captures != {captures})
            $fatal(1, "reset capture count: %0d", reset_captures);
          if (active_edges == 0 && $time != {period * (captures + 1) + period // 2})
            $fatal(1, "wrong first capture");
          active_edges <= active_edges + 1;
        end
      end
      assign valid = active_edges >= {activity_cycle - 1};
    endmodule
    """
    bench, bridges = bridge_bench_inputs(bench, "core", "u_dut", {reset: 1}, dut, input_delays)
    assert f"assign #({delay}) {bridges[reset]} = {reset};" in bench
    source = tmp_path / "bench.v"
    source.write_text(bench + dut)
    sim = tmp_path / "sim.vvp"
    subprocess.run(["iverilog", "-g2012", "-s", "boot_check", "-o", sim, source], check=True)
    run = subprocess.run(["vvp", sim], capture_output=True, text=True)
    expected = {
        10: "observed at cycle 10",
        11: "at cycle 11 exceeds the design-declared max 10",
        99: "observed within 12 cycles of reset release",
    }
    assert expected[activity_cycle] in run.stdout
    assert (run.returncode == 0) == (activity_cycle == 10)


def _started_bench(tmp_path, period, inputs, declared, body, dut):
    """The output of `body` around `core u_dut` in the timing replay, and the record of its start."""
    if not (shutil.which("iverilog") and shutil.which("vvp")):
        pytest.skip("requires Icarus")
    ports = ", ".join(f".{name}({name})" for name in ("clk", *inputs))
    bench = (f"`timescale 1ns/1ps\nmodule bench;\n  reg clk = 0; wire [7:0] q; {declared}\n  core u_dut ({ports}, .q(q));\n"
             f"  initial #100000 $finish;\n{body}\nendmodule\n")
    sdc = (f"set_units -time ns\ncreate_clock -name c -period {period} [get_ports {{clk}}]\n"
           f"set_input_delay {period / 5} -clock [get_clocks {{c}}] [get_ports {{{' '.join(inputs)}}}]\n")
    (tmp_path / "c.sdc").write_text(sdc)
    clocks = declared_sdc_clocks(tmp_path / "c.sdc", [])
    text, clock = bind_bench_clock(bench, "u_dut", clocks)
    delays = bench_input_delays(text, clocks, sdc)
    text, start = delay_bench_start(text, "u_dut", clock)
    text, _ = bridge_bench_inputs(text, "core", "u_dut", inputs, dut, delays)
    (tmp_path / "b.v").write_text(text + dut)
    subprocess.run(["iverilog", "-g2012", "-s", "bench", "-o", tmp_path / "s", tmp_path / "b.v"], check=True)
    return subprocess.run(["vvp", tmp_path / "s"], capture_output=True, text=True, check=True).stdout, start


@pytest.mark.parametrize("toggle", ["clk = ~clk", "clk <= !clk"])
def test_values_set_at_time_zero_keep_the_declared_setup(tmp_path, toggle):
    """An input stable from time 0 arrives after its SDC delay, with a full period less that delay before the first edge."""
    # The path from the pin needs 14 ns: more than half a period, less than a period without the input delay.
    out, start = _started_bench(
        tmp_path, 20, {"d": 2}, "reg [1:0] d = 2;", f"  always #5 {toggle};\n"
        "  initial begin repeat (3) @(posedge clk); $finish; end",
        "module core(input clk, input [1:0] d, output [7:0] q); wire [1:0] s; assign #14 s = d;\n"
        "  always @(posedge clk) if (s !== 2) $display(\"UNSETTLED at %0t\", $time);\nendmodule\n")
    assert start["bound"] and start["wait"] == "20" and "UNSETTLED" not in out


RESET = "repeat (4) @(posedge clk); $display(\"%s\", q === 8'h2b ? \"PASS\" : \"FAIL\"); $finish;"


@pytest.mark.parametrize("period", [10, 20, 24])
@pytest.mark.parametrize("stimulus", [
    f"initial begin #20 rst_n = 1; {RESET} end",
    f"initial fork begin repeat (100) @(posedge clk); $finish; end begin #20 rst_n = 1; {RESET} end join",
    f"initial begin wait (!rst_n); #20 rst_n = 1; {RESET} end",
    f"initial repeat (1) begin #20 rst_n = 1; {RESET} end",
    f"task tick; @(posedge clk); endtask initial begin #20 rst_n = 1; tick; tick; #1; {RESET} end",
    f"initial begin #20 rst_n = 1; {RESET} end always @(posedge clk) if ($time > 25 && ^q === 1'bx) $display(\"FAIL\");"])
def test_a_reset_held_for_a_fixed_time_still_spans_a_clock_edge(tmp_path, period, stimulus):
    """The whole bench starts later: a `#20` reset keeps its place among the clock edges."""
    out, _ = _started_bench(
        tmp_path, period, {"rst_n": 1}, "reg rst_n = 0;", f"  always #5 clk = ~clk;\n  {stimulus}",
        "module core(input clk, input rst_n, output reg [7:0] q = 0); reg done;\n"
        "  always @(posedge clk) if (!rst_n) done <= 0; else if (!done) begin q <= 8'h2b; done <= 1; end\nendmodule\n")
    assert "PASS" in out and "FAIL" not in out


@pytest.mark.parametrize("extra", ["always @(posedge clk) if ($time > 25) d = 1;", "assign #25 por = 1;",
                                   "wire #25 late = 1;", "por u_por (.rst_n(por));"])
def test_a_bench_with_time_the_start_cannot_hold_runs_as_authored(extra):
    bench = (f"module bench;\n  reg clk = 0, d = 0; wire por;\n  always #5 clk = ~clk;\n"
             f"  core u_dut (.clk(clk), .d(d));\n  {extra}\nendmodule\n")
    text, start = delay_bench_start(bench, "u_dut", {"clocks": [{"signal": "clk", "bench_half_period": "5"}]})
    assert text == bench and not start["bound"]
