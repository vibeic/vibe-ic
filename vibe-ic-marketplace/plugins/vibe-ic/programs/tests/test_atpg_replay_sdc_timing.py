"""Native serial-readout observations honor the SDC receiver deadline."""
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")
import atpg_pattern_replay as replay
from .test_atpg_pattern_replay import _fixture, _run


def _timed_scan(tmp_path, *, delay, output_delay, defect="none", receiver_falling=False):
    ports = tuple(replay.Port(name, direction, left, right, left != right)
        for name, direction, left, right in [
            ("clk", "input", 0, 0), ("rst", "input", 0, 0),
            ("scan_enable", "input", 0, 0), ("scan_in", "input", 0, 0),
            ("data", "input", 1, 0), ("p", "output", 0, 0),
            ("scan_out", "output", 0, 0)])
    sdc = "create_clock -name clock -period 24 [get_ports {clk}]\n"
    if output_delay is not None:
        sdc += f"set_output_delay {output_delay} -clock clock " + ("-clock_fall " if receiver_falling else "") + "[get_ports {scan_out}]\n"
    context = SimpleNamespace(top="scan_unit", ports=ports,
        chain=replay.NativeChain(("ff0", "ff1"), {}),
        controls={"clock": "clk", "scan_enable": "scan_enable",
                  "scan_in": "scan_in", "scan_out": "scan_out"},
        reset={"signal": "rst", "shift_value": 0}, period=24, sdc_text=sdc)
    pattern = tmp_path / "patterns.mem"
    # Initial state 00, data 10/01, p=0, captured scan state 10/01.
    pattern.write_text("1001000\n0100100\n")
    frames = (replay.Frame((replay.Field(ports[4], 2),), (replay.Field(ports[5], 4),)),)
    text, module, _ = replay._bench(context, frames, 5, 7, 2, pattern, "timed")
    bench = tmp_path / "tb.v"
    bench.write_text(text)
    observed = "~q[1]" if defect == "wrong" else "previous" if defect == "late_cycle" else "q[1]"
    model = tmp_path / "unit.v"
    model.write_text(f"""`timescale 1ns/1ps
module scan_unit(input clk,rst,scan_enable,scan_in,input [1:0] data,
output p,scan_out);
reg [1:0] q=0;
reg previous=0;
realtime last_rise=-1,last_fall=-1;
reg previous_shift=0;
always @(posedge clk) begin
  if(scan_enable && previous_shift && last_rise>=0 && $realtime-last_rise!=24)
    $fatal(1,"shift clock period changed");
  if(scan_enable && previous_shift && last_fall>=0 && $realtime-last_fall!=12)
    $fatal(1,"shift clock low phase changed");
  last_rise=$realtime;
  previous_shift=scan_enable;
  previous<=q[1];
  q<=scan_enable ? {{q[0],scan_in}} : data;
end
always @(negedge clk) begin
  if(last_rise>=0 && $realtime-last_rise!=12)
    $fatal(1,"shift clock high phase changed");
  last_fall=$realtime;
end
assign p=0;
assign #{delay} scan_out={observed};
endmodule
""")
    exe = tmp_path / "sim.vvp"
    compiled = subprocess.run(["iverilog", "-g2012", "-s", module, "-o", str(exe), str(bench), str(model)],
        text=True, capture_output=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    result = subprocess.run(["vvp", "-n", str(exe)], text=True, capture_output=True)
    return result


@pytest.mark.parametrize("delay,output_delay", [(13, 4.8), (3, 18), (20, None), (3, 0)])
def test_readout_at_sdc_deadline_accepts_valid_delayed_output(tmp_path, delay, output_delay):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus required")
    result = _timed_scan(tmp_path, delay=delay, output_delay=output_delay)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ATPG_REPLAY vectors=2 checked_bits=6 errors=0" in result.stdout


@pytest.mark.parametrize("delay,output_delay,defect", [(21, 4.8, "none"), (8, 20, "none"),
    (0, 4.8, "wrong"), (0, 4.8, "late_cycle")])
def test_readout_at_sdc_deadline_rejects_wrong_or_late_output(tmp_path, delay, output_delay, defect):
    result = _timed_scan(tmp_path, delay=delay, output_delay=output_delay, defect=defect)
    assert result.returncode != 0
    assert "state_bit=" in result.stdout
    assert "manufacturing pattern mismatch" in result.stdout


def test_native_state_sdc_reaches_generated_replay_observer(tmp_path, monkeypatch):
    state, config, _ = _fixture(tmp_path, monkeypatch)
    netlist = Path(state["nl"])
    netlist.write_text("`timescale 1ns/1ps\n" + netlist.read_text().replace(
        "assign scan_out=q1;", "assign #6 scan_out=q1;"))
    sdc = tmp_path / "implementation.sdc"
    sdc.write_text("create_clock -name clock -period 10 [get_ports {clk}]\n"
                   "set_output_delay 2 -clock clock [get_ports {scan_out}]\n")
    state["sdc"] = str(sdc)
    manifest = replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
    metrics = _run(manifest, state, tmp_path / "simulate")
    assert metrics["final_pattern_good_machine_errors"] == 0


@pytest.mark.parametrize("delay,passes", [(3, True), (8, False)])
def test_falling_receiver_observes_its_sdc_deadline(tmp_path, delay, passes):
    result = _timed_scan(tmp_path, delay=delay, output_delay=4.8, receiver_falling=True)
    assert (result.returncode == 0) == passes, result.stdout + result.stderr
    if passes:
        assert "ATPG_REPLAY vectors=2 checked_bits=6 errors=0" in result.stdout
    else:
        assert "state_bit=" in result.stdout
        assert "manufacturing pattern mismatch" in result.stdout
