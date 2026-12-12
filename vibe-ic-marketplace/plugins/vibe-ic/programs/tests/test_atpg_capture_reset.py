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
    monkeypatch.setattr(flow_dft_steps, "functional_level", lambda project, chain: 0)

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
    monkeypatch.setattr(flow_dft_steps, "functional_level", lambda project, chain: 0)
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
    monkeypatch.setattr(flow_dft_steps, "functional_level", lambda project, chain: 0)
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


def _l20_functional_values(project, values):
    path = project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fields": {"test_mode": {"functional_values": values}}}))


@pytest.mark.parametrize("level", [0, 1])
def test_capture_uses_the_declared_functional_scan_enable_level(tmp_path, monkeypatch, level):
    # An active-low scan enable (functional level 1) must capture with se=1;
    # capturing with an assumed se=0 would grade every pattern in shift mode.
    reset = {"signal": "rst_n", "shift_value": 1}
    monkeypatch.setattr(flow_dft_steps, "scan_intent", lambda project: (CHAIN, reset))
    _l20_functional_values(tmp_path, {"se": level})
    assert flow_atpg._capture_controls(tmp_path, "clk") == {"se": level, "si": 0, "rst_n": 1, "clk": 0}


@pytest.mark.parametrize("declared", [None, {}, {"se": "low"}, {"other": 0}])
def test_capture_controls_refuse_an_undeclared_functional_scan_enable_level(tmp_path, monkeypatch, declared):
    monkeypatch.setattr(flow_dft_steps, "scan_intent",
                        lambda project: (CHAIN, {"signal": "rst_n", "shift_value": 1}))
    if declared is not None:
        _l20_functional_values(tmp_path, declared)
    with pytest.raises(ValueError, match="scan enable 'se'.*functional_values"):
        flow_atpg._capture_controls(tmp_path, "clk")


@pytest.mark.parametrize("engine", ["transition", "stuck_at", "path_delay"])
def test_atpg_rows_are_not_measured_without_the_declared_capture_level(tmp_path, monkeypatch, engine):
    import flow_native_adapters
    import path_delay_fault_atpg_run as pdf

    monkeypatch.setattr(flow_dft_steps, "scan_intent",
                        lambda project: (CHAIN, {"signal": "rst_n", "shift_value": 1}))
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, netlist: (str(tmp_path / "std.lib"),))
    (tmp_path / "std.lib").write_text("library(std) {}\n")
    netlist = tmp_path / "final.v"
    netlist.write_text("module core(input clk,output q); assign q=clk; endmodule\n")
    model = tmp_path / "cells.v"
    model.write_text("module UNUSED; endmodule\n")
    spef = tmp_path / "final.spef"
    spef.write_text("*SPEF\n")

    def launched(*args, **kwargs):
        raise AssertionError("no ATPG engine runs on an assumed capture level")

    monkeypatch.setattr(flow_native_adapters.Commands, "run", launched)
    monkeypatch.setattr(pdf, "run_pdf_atpg", launched)
    state = {"nl": str(netlist), "sdc": str(netlist), "spef": {"*": str(spef)}}
    config = {"CLOCK_PORT": "clk", "DESIGN_NAME": "core", "CELL_VERILOG_MODELS": [str(model)],
              "DEFAULT_CORNER": "nom"}
    directory = tmp_path / "row"
    directory.mkdir()
    result = getattr(flow_atpg, engine)(tmp_path, directory, state=state, config=config)
    assert result["ran"] is False and result["exit_code"] is None
    assert "functional_values" in result["detail"] and "'se'" in result["detail"]


SCAN_LIBERTY = """library(t) {
  cell(SDFF) {
    ff(IQ,IQN) { clocked_on : "CLK"; next_state : "(D&!SE)|(SI&SE)"; }
    pin(CLK) { direction : input; } pin(D) { direction : input; }
    pin(SI) { direction : input; } pin(SE) { direction : input; }
    pin(Q) { direction : output; function : "IQ"; }
    test_cell() {
      ff(IQ,IQN) { clocked_on : "CLK"; next_state : "D"; }
      pin(D) { direction : input; }
      pin(SI) { direction : input; signal_type : "test_scan_in"; }
      pin(SE) { direction : input; signal_type : "test_scan_enable"; }
      pin(Q) { direction : output; function : "IQ"; signal_type : "test_scan_out"; }
    }
  }
  cell(SDFFN) {
    ff(IQ,IQN) { clocked_on : "CLK"; next_state : "(D&SEN)|(SI&!SEN)"; }
    pin(CLK) { direction : input; } pin(D) { direction : input; }
    pin(SI) { direction : input; } pin(SEN) { direction : input; }
    pin(Q) { direction : output; function : "IQ"; }
    test_cell() {
      ff(IQ,IQN) { clocked_on : "CLK"; next_state : "D"; }
      pin(D) { direction : input; }
      pin(SI) { direction : input; signal_type : "test_scan_in"; }
      pin(SEN) { direction : input; signal_type : "test_scan_enable_inverted"; }
      pin(Q) { direction : output; function : "IQ"; signal_type : "test_scan_out"; }
    }
  }
  cell(BUF) { pin(A) { direction : input; } pin(Y) { direction : output; function : "A"; } }
  cell(INV) { pin(A) { direction : input; } pin(Y) { direction : output; function : "!A"; } }
  cell(PADIN) { pin(PAD) { direction : inout; } pin(Y) { direction : output; function : "PAD"; } }
}
"""


def _scan_netlist(tmp_path, path_cells, flop="SDFF", pin="SE"):
    """se -> the given buffer/inverter chain -> two scan flops' scan-enable pins."""
    lines, net = [], "se"
    for index, cell in enumerate(path_cells):
        source = "PAD" if cell == "PADIN" else "A"
        lines.append(f"  {cell} p{index} (.{source}({net}), .Y(n{index}));")
        net = f"n{index}"
    for index in range(2):
        lines.append(f"  {flop} f{index} (.CLK(clk), .D(d), .SI(si), .{pin}({net}), .Q(q{index}));")
    netlist = tmp_path / "scan.v"
    netlist.write_text("module core(clk, se, si, d, q0, q1);\n  input clk, se, si, d;\n  output q0, q1;\n"
                       + "\n".join(lines) + "\nendmodule\n")
    liberty = tmp_path / "scan.lib"
    liberty.write_text(SCAN_LIBERTY)
    return netlist, (str(liberty),)


@pytest.mark.parametrize("path_cells,flop,pin,expected", [
    ([], "SDFF", "SE", 0), (["PADIN", "BUF"], "SDFF", "SE", 0),
    (["INV"], "SDFF", "SE", 1), (["PADIN", "INV", "BUF"], "SDFF", "SE", 1),
    ([], "SDFFN", "SEN", 1), (["INV"], "SDFFN", "SEN", 0)],
    ids=["active_high", "active_high_through_pad", "active_low_inverter_at_port",
         "active_low_through_pad", "inverted_library_pin", "inverted_pin_behind_inverter"])
def test_the_capture_level_is_derived_from_the_netlist_and_liberty(tmp_path, monkeypatch, path_cells, flop, pin, expected):
    netlist, libraries = _scan_netlist(tmp_path, path_cells, flop, pin)
    level, why = flow_atpg._derived_capture_level(netlist, libraries, "se")
    assert level == expected, why
    monkeypatch.setattr(flow_dft_steps, "scan_intent",
                        lambda project: (CHAIN, {"signal": "rst_n", "shift_value": 1}))
    # No L20 level: the netlist decides.
    assert flow_atpg._capture_controls(tmp_path, "clk", netlist, libraries)["se"] == expected


def test_a_declared_level_that_contradicts_the_netlist_is_refused_naming_both(tmp_path, monkeypatch):
    netlist, libraries = _scan_netlist(tmp_path, ["INV"])
    monkeypatch.setattr(flow_dft_steps, "scan_intent",
                        lambda project: (CHAIN, {"signal": "rst_n", "shift_value": 1}))
    _l20_functional_values(tmp_path, {"se": 0})
    with pytest.raises(ValueError, match=r"captures at 1 in the native netlist.*declares 0"):
        flow_atpg._capture_controls(tmp_path, "clk", netlist, libraries)
    _l20_functional_values(tmp_path, {"se": 1})
    assert flow_atpg._capture_controls(tmp_path, "clk", netlist, libraries)["se"] == 1


def test_paths_that_disagree_or_reach_no_scan_cell_derive_nothing(tmp_path):
    netlist, libraries = _scan_netlist(tmp_path, [])
    text = netlist.read_text().replace(".SE(se), .Q(q1)", ".SE(n9), .Q(q1)")
    netlist.write_text(text.replace("endmodule", "  INV x (.A(se), .Y(n9));\nendmodule"))
    assert flow_atpg._derived_capture_level(netlist, libraries, "se")[0] is None
    assert flow_atpg._derived_capture_level(netlist, libraries, "other")[0] is None


@pytest.mark.parametrize("report", [None, '{"coverage_measured":'])
def test_stuck_at_holds_the_derived_level(tmp_path, monkeypatch, report):
    import flow_native_adapters
    netlist, libraries = _scan_netlist(tmp_path, ["INV"])
    model = tmp_path / "cells.v"
    model.write_text("module UNUSED; endmodule\n")
    monkeypatch.setattr(flow_dft_steps, "scan_intent",
                        lambda project: (CHAIN, {"signal": "rst_n", "shift_value": 1}))
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, nl: libraries)
    monkeypatch.setattr(flow_atpg, "declared_stuck_at_checks", lambda project: [])
    calls = []
    def run(self, argv, **kwargs):
        calls.append(list(map(str, argv)))
        if report is not None:
            report_path = argv[argv.index("--json") + 1]
            report_path.write_text(report)
        return subprocess.CompletedProcess(argv, 0 if report else 2)

    monkeypatch.setattr(flow_native_adapters.Commands, "run", run)
    directory = tmp_path / "row"
    directory.mkdir()
    result = flow_atpg.stuck_at(tmp_path, directory, state={"nl": str(netlist)},
                               config={"CLOCK_PORT": "clk", "CELL_VERILOG_MODELS": [str(model)]})
    from flow_engine import ToolResult, evaluate
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED"
    assert not (tmp_path / "reports/phase2/dft/coverage.json").exists()
    argv = calls[0]
    assert [argv[i + 1] for i, word in enumerate(argv) if word == "--bypassing"] == ["se=1", "si=0"]


@pytest.mark.parametrize("path_cells,shift", [([], 1), (["INV"], 0), (["PADIN", "BUF"], 1), (["PADIN", "INV"], 0)],
                         ids=["active_high", "active_low", "through_pad", "active_low_through_pad"])
def test_the_parallel_scan_load_shifts_at_the_derived_level(tmp_path, monkeypatch, path_cells, shift):
    # No L20 level: the small-delay parallel scan load shifts at NOT(derived capture level), never an assumed 1.
    netlist, libraries = _scan_netlist(tmp_path, path_cells)
    monkeypatch.setattr(flow_dft_steps, "scan_intent",
                        lambda project: (CHAIN, {"signal": "rst_n", "shift_value": 1}))
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, nl: libraries)
    assert flow_atpg._parallel_scan_controls(tmp_path, {"nl": str(netlist)}, {}) == {
        "controls": CHAIN, "shift_value": shift, "reset_port": "rst_n",
    }


def test_the_parallel_scan_load_refuses_a_shift_level_it_cannot_establish(tmp_path, monkeypatch):
    netlist, libraries = _scan_netlist(tmp_path, ["INV"])
    monkeypatch.setattr(flow_dft_steps, "scan_intent",
                        lambda project: (CHAIN, {"signal": "rst_n", "shift_value": 1}))
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, nl: libraries)
    _l20_functional_values(tmp_path, {"se": 0})
    with pytest.raises(ValueError, match=r"captures at 1 in the native netlist.*declares 0"):
        flow_atpg._parallel_scan_controls(tmp_path, {"nl": str(netlist)}, {})
    (tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json").unlink()
    netlist.write_text(netlist.read_text().replace(".SE(n0)", ".SE(x)"))
    with pytest.raises(ValueError, match=r"scan enable 'se'.*not derived.*functional_values"):
        flow_atpg._parallel_scan_controls(tmp_path, {"nl": str(netlist)}, {})
