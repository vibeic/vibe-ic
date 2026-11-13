import json
import re
import shutil
import subprocess

import pytest

pytest.importorskip("librelane")

import atpg_pattern_replay as replay
import flow_atpg
import flow_dft_steps
import transition_fault_atpg_run as tdf


CHAIN = {"clock": "clk", "scan_enable": "se", "scan_in": "si", "scan_out": "so"}
RESET_CASES = [("hold_control", 1), ("domain_hold", 0)]
NATIVE_TOOLS = ("yosys", "iverilog", "vvp")


@pytest.mark.parametrize("signal,inactive", RESET_CASES, ids=["active_low", "active_high"])
@pytest.mark.parametrize("clock", [None, "clk"], ids=["without_clock", "with_clock"])
def test_capture_controls_bind_the_documented_reset_name_and_level(
        tmp_path, monkeypatch, signal, inactive, clock):
    reset = {"signal": signal, "shift_value": inactive}
    monkeypatch.setattr(flow_dft_steps, "scan_intent", lambda project: (CHAIN, reset))

    expected = {"se": 0, "si": 0, signal: inactive}
    if clock:
        expected[clock] = 0
    assert flow_atpg._capture_controls(tmp_path, clock) == expected


def _native_fixture(project, signal, inactive):
    clear = "!RN" if inactive else "RN"
    edge = "negedge" if inactive else "posedge"
    library = '''library(std) {
cell(STD_AND) {
pin(A) { direction:input; } pin(B) { direction:input; }
pin(Y) { direction:output; function:"A & B"; }
}
cell(STD_INV) {
pin(A) { direction:input; }
pin(Y) { direction:output; function:"!A"; }
}
cell(STD_FF) {
ff(IQ,IQN) { clocked_on:"CLK"; next_state:"D"; clear:"RESET_CLEAR"; }
pin(CLK) { direction:input; } pin(RN) { direction:input; }
pin(SE) { direction:input; } pin(SI) { direction:input; }
pin(D) { direction:input; }
pin(Q) { direction:output; function:"IQ"; }
}
}
'''.replace("RESET_CLEAR", clear)
    source = f'''module core(clk,{signal},d,se,si,y,so);
input clk;
input {signal};
input d;
input se;
input si;
output y;
output so;
wire q,next_d,n;
STD_FF ff0(.CLK(clk),.RN({signal}),.SE(se),.SI(si),.D(next_d),.Q(q));
STD_INV next0(.A(q),.Y(next_d));
STD_AND gate0(.A(q),.B(d),.Y(n));
STD_INV observe0(.A(n),.Y(y));
assign so=q;
endmodule
'''
    cut = rf'''module core(clk,{signal},d,se,si,ff0,y,so,\ff0.d );
input clk;
input {signal};
input d;
input se;
input si;
input ff0;
output y;
output so;
output \ff0.d ;
wire n;
STD_INV next0(.A(ff0),.Y(\ff0.d ));
STD_AND gate0(.A(ff0),.B(d),.Y(n));
STD_INV observe0(.A(n),.Y(y));
assign so=ff0;
endmodule
'''
    models = f'''module STD_AND(input A,B,output Y);
assign Y=A&B;
endmodule
module STD_INV(input A,output Y);
assign Y=~A;
endmodule
module STD_FF(input CLK,RN,SE,SI,D,output reg Q);
always @(posedge CLK or {edge} RN)
  if({clear}) Q<=1'b0;
  else if(SE) Q<=SI;
  else Q<=D;
endmodule
'''
    (project / "cells.lib").write_text(library)
    (project / "core.v").write_text(source)
    (project / "cells.v").write_text(models)
    cut_path = project / "phase2/stage2/dft/cut_netlist.v"
    cut_path.parent.mkdir(parents=True)
    cut_path.write_text(cut)
    reset = {"signal": signal, "shift_value": inactive}
    return replay.ReplayContext("core", replay._ports(source, "core"),
        replay.NativeChain(("ff0",), {}), CHAIN, reset, 40.0,
        (str(project / "cells.v"),))


def _native_replay(project, context, controls, actual_controls):
    observed_path = project / "observed.json"
    observed = {"scope": "Generic component native LOC replay; no final-State claim.",
        "fixture_reset": context.reset, "actual_capture_helper_controls": actual_controls,
        "capture_controls": controls, "tools": {name: shutil.which(name) for name in NATIVE_TOOLS},
        "replay_ran": False}

    def record():
        observed_path.write_text(json.dumps(observed, indent=2) + "\n")
        return observed

    code, report = tdf.run_tdf_atpg(project, "core.v", "phase2/stage2/dft/cut_netlist.v",
        "cells.lib", "core", "clk", None, None, 0, None, timeout=60,
        capture_controls=controls)
    (project / "native-producer.json").write_text(
        json.dumps({"exit": code, "report": report}, indent=2) + "\n")
    observed.update(native_producer_exit=code, native_producer_verdict=report.get("verdict"))
    record()
    if code or report.get("verdict") != "PASS":
        return observed

    metadata = report["native_two_pattern_models"]
    signal = context.reset["signal"]
    observed["native_reset_samples"] = [
        replay._wave_values(project / model["path"], {signal: 1})[signal]
        for model in metadata["models"]]
    observed["native_vector_count"] = len(metadata["models"])
    record()
    rows, frames, offset, width = replay._two_pattern_vectors(project, context, metadata)
    manifest = replay._write_replay(context, project / "replay", rows, frames, offset,
                                    width, "capture_reset")
    case = json.loads(manifest.read_text())["cases"][0]
    executable = project / "replay/sim.vvp"
    command = ["iverilog", "-g2012", "-DFUNCTIONAL", "-s", case["module"],
        "-o", str(executable), str(project / "cells.v"), str(project / "core.v"),
        case["testbench"]]
    compiled = subprocess.run(command, capture_output=True, text=True, cwd=project, timeout=60)
    (project / "replay/compile.log").write_text(compiled.stdout + compiled.stderr)
    observed.update(compile_command=command, compile_exit=compiled.returncode,
                    pattern=case["pattern"], testbench=case["testbench"])
    record()
    if compiled.returncode:
        return observed

    simulated = subprocess.run(["vvp", str(executable)], capture_output=True, text=True,
                               cwd=project, timeout=60)
    output = simulated.stdout + simulated.stderr
    (project / "replay/simulate.log").write_text(output)
    match = re.search(r"ATPG_REPLAY vectors=(\d+) checked_bits=(\d+) errors=(\d+)", output)
    counts = dict(zip(("vectors", "checked_bits", "errors"), map(int, match.groups()))) if match else None
    observed.update(replay_ran=True, sim_exit=simulated.returncode,
                    native_replay_counts=counts, simulation_output=output)
    return record()


@pytest.mark.skipif(any(shutil.which(name) is None for name in NATIVE_TOOLS),
                    reason="Native Yosys and Icarus are required")
@pytest.mark.parametrize("signal,inactive", RESET_CASES, ids=["active_low", "active_high"])
def test_native_loc_from_actual_capture_controls_replays_with_inactive_reset(
        tmp_path, monkeypatch, signal, inactive):
    context = _native_fixture(tmp_path, signal, inactive)
    monkeypatch.setattr(flow_dft_steps, "scan_intent", lambda project: (CHAIN, context.reset))
    controls = flow_atpg._capture_controls(tmp_path, "clk")
    observed = _native_replay(tmp_path, context, controls, controls)

    assert observed["native_producer_exit"] == 0, observed
    assert observed["native_producer_verdict"] == "PASS", observed
    assert observed.get("compile_exit") == 0, observed
    assert observed["replay_ran"], observed
    assert observed["sim_exit"] == 0, observed
    counts = observed["native_replay_counts"]
    assert counts and counts["vectors"] > 0 and counts["checked_bits"] > 0, observed
    assert counts["vectors"] == observed["native_vector_count"], observed
    assert counts["errors"] == 0, observed
    assert observed["native_reset_samples"] == [inactive] * counts["vectors"], observed


@pytest.mark.skipif(any(shutil.which(name) is None for name in NATIVE_TOOLS),
                    reason="Native Yosys and Icarus are required")
@pytest.mark.parametrize("signal,inactive", RESET_CASES, ids=["active_low", "active_high"])
def test_native_asserted_reset_is_still_a_strict_replay_failure(
        tmp_path, monkeypatch, signal, inactive):
    context = _native_fixture(tmp_path, signal, inactive)
    monkeypatch.setattr(flow_dft_steps, "scan_intent", lambda project: (CHAIN, context.reset))
    actual_controls = flow_atpg._capture_controls(tmp_path, "clk")
    controls = {**actual_controls, signal: 1 - inactive}
    observed = _native_replay(tmp_path, context, controls, actual_controls)

    assert observed["native_producer_exit"] == 0, observed
    assert observed["native_producer_verdict"] == "PASS", observed
    assert observed.get("compile_exit") == 0, observed
    assert observed["replay_ran"], observed
    assert observed["sim_exit"] == 1, observed
    counts = observed["native_replay_counts"]
    assert counts and counts["vectors"] > 0 and counts["checked_bits"] > 0, observed
    assert counts["vectors"] == observed["native_vector_count"], observed
    assert counts["errors"] > 0, observed
    assert observed["native_reset_samples"] == [1 - inactive] * counts["vectors"], observed
    assert "manufacturing pattern mismatch" in observed["simulation_output"], observed
