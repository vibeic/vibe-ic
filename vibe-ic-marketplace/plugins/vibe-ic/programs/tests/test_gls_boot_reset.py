from pathlib import Path
import shutil
import subprocess

import pytest

from cpu_boot_latency_oracle_tb_gen import bind_gls_boot_reset, emit_case_oracle_from_ports
from sdf_gate_sim import bench_input_delays, bind_bench_clock, bridge_bench_inputs, declared_sdc_clocks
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
