"""Final ATPG keeps raw coverage and measured protocol errors separate."""
import json
from pathlib import Path
import subprocess

import pytest

pytest.importorskip("librelane")
from librelane.steps import StepError, StepException

import flow_dft_steps
import flow_engine as engine
import flow_native_adapters as adapters


@pytest.mark.parametrize("code,coverage,protocol,measured,atpg_exit,expected", [
    (0, 99, "PASS", True, 0, "PASS"), (1, 80, "PASS", True, 0, "FAIL"),
    (0, 90, "PASS", True, 0, "FAIL"), (2, None, "PASS", False, 0, "NOT_MEASURED"),
    (0, 99, "FAIL", True, 0, "FAIL"), (0, 99, "NOT_MEASURED", True, 0, "NOT_MEASURED"),
    (0, 99, "PASS", False, 0, "NOT_MEASURED"),
    (0, 99, "PASS", True, 1, "FAIL"),
    (0, float("nan"), "PASS", True, 0, "NOT_MEASURED"),
])
@pytest.mark.parametrize("declared", [None, 90, 99, 0])
def test_final_atpg_uses_native_coverage_and_serial_replay(tmp_path, monkeypatch, code, coverage, protocol, measured, atpg_exit, expected, declared):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_in": "sin", "scan_out": "sout", "scan_enable": "shift", "clock": "clk"}],
        "test_mode": {"reset": {"signal": "rst", "shift_value": 0}, "functional_values": {"shift": 0}}}}))
    if declared is not None:
        (docs / "L22_VERIFICATION_PLAN.json").write_text(json.dumps({"fields": {"coverage_goals": [{
            "name": "Stuck-at fault coverage", "target_pct": declared, "signoff_gate": True}]}}))
    netlist, database, model = (tmp_path / name for name in ["core.v", "core.odb", "models.v"])
    for path in [netlist, database, model]:
        path.write_text("")
    calls = []

    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        calls.append(argv)
        assert argv[argv.index("--reset") + 1] == "rst"
        assert "--no-transition" in argv
        assert [argv[index + 1] for index, value in enumerate(argv) if value == "--bypassing"] == ["shift=0", "sin=0"]
        if declared is None:
            assert "--observe-only" in argv
            assert "--min-coverage" not in argv
        else:
            assert "--observe-only" not in argv
            assert float(argv[argv.index("--min-coverage") + 1]) == declared
        report = Path(argv[argv.index("--json") + 1])
        report.write_text(json.dumps({"faults_total": 10 if coverage is not None else 0,
                                     "coverage_pct": coverage, "test_coverage_pct": 100,
                                     "coverage_measured": measured, "atpg_exit": atpg_exit}))
        self.records.append({"exit_code": code, "log": str(self.directory / "native.log")})
        return subprocess.CompletedProcess(argv, code)

    def replay(step, state, metric):
        assert metric == "test_protocol_errors"
        if protocol == "FAIL":
            raise StepError("native Icarus mismatch")
        if protocol == "NOT_MEASURED":
            raise StepException("native scan data missing")
        return {metric: 0}

    monkeypatch.setattr(adapters.Commands, "run", run)
    monkeypatch.setattr(flow_dft_steps, "replay", replay)
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "final_test_patterns_and_test_activity")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        state={"nl": str(netlist), "odb": str(database)},
        config={"DESIGN_DIR": str(tmp_path), "DESIGN_NAME": "core", "CLOCK_PORT": "clk",
                "CELL_VERILOG_MODELS": [str(model)]}))
    checks = [*row["checks"], {**row["observations"][0], "limit": {"min": 95}}]
    measurements = engine.measure(checks, native.metrics, {}, {"requires_dft": True})
    assert len(calls) == 1
    assert engine.evaluate(native, measurements) == expected
    if coverage is not None and measured and atpg_exit == 0 and coverage == coverage:
        assert native.metrics["final_test_pattern_coverage"] == coverage
        assert native.metrics["test_coverage_pct"] == 100


@pytest.mark.parametrize("shape", ["pdk_blackbox_only", "empty_pad"])
def test_final_atpg_refuses_blackboxed_pad_models(tmp_path, monkeypatch, shape):
    import os
    import shutil
    import flow_atpg

    model_dir = tmp_path / "isolated_pad"
    model_dir.mkdir()
    pad = model_dir / "pad.v"
    if shape == "pdk_blackbox_only":
        root = os.environ.get("PDK_ROOT")
        candidates = list(Path(root).glob(
            "gf180mcuD/libs.ref/gf180mcu_fd_io/verilog/gf180mcu_fd_io__blackbox_pp.v")) if root else []
        assert candidates, "native stock GF180 PDK required"
        shutil.copyfile(candidates[0], pad)
    else:
        pad.write_text("module gf180mcu_fd_io__in_c(input PU,PD,PAD,output Y,inout DVDD,DVSS,VDD,VSS); endmodule\n")
    netlist = tmp_path / "core.v"
    netlist.write_text("module core(input d,output y);\ngf180mcu_fd_io__in_c u(.PAD(d),.Y(y));\nendmodule\n")
    std = tmp_path / "std.v"
    std.write_text("module INV(input A,output Y); assign Y=~A; endmodule\n")

    original_run = adapters.Commands.run

    def unexpected_run(self, argv, **kwargs):
        if "fault_atpg_run.py" in str(argv[1] if len(argv) > 1 else ""):
            pytest.fail("blackboxed pad must not publish measured Fault coverage")
        return original_run(self, argv, **kwargs)

    monkeypatch.setattr(adapters.Commands, "run", unexpected_run)
    result = flow_atpg.stuck_at(tmp_path, tmp_path / "native", state={"nl": str(netlist)},
        config={"CLOCK_PORT": "clk", "CELL_VERILOG_MODELS": [str(std)],
                "PAD_VERILOG_MODELS": [str(pad)]})
    assert result["ran"] is False
    assert result["exit_code"] is None
    assert "gf180mcu_fd_io__in_c" in result["detail"]
    assert "final_test_pattern_coverage" not in result.get("metrics", {})
    assert not (tmp_path / "native/fault_atpg_run.json").exists()


@pytest.mark.parametrize("pg_role,expected_call", [(True, True), (False, False)])
@pytest.mark.parametrize("std_timing", [False, True], ids=["logic", "unrelated_timing"])
def test_final_atpg_empty_fill_uses_existing_native_pg_exemption(tmp_path, monkeypatch,
                                                               pg_role, expected_call, std_timing):
    import atpg_pattern_replay as replay
    import flow_atpg
    from types import SimpleNamespace

    std = tmp_path / "std.v"
    std.write_text("module INV(input A,output Y); assign Y=~A; endmodule\n")
    if std_timing:
        with std.open("a") as output:
            output.write("module TIMING(input A,output Y); assign Y=A;\n"
                         "specify ifnone (posedge A => (Y:A))=(1,1); endspecify\n"
                         "endmodule\n")
    pads = tmp_path / "pads"
    pads.mkdir()
    pad = pads / "fill.v"
    pad.write_text("module FILL(inout VDD,VSS); endmodule\n")
    netlist = tmp_path / "core.v"
    netlist.write_text("module core(input d,output y,inout VDD,VSS);\nFILL fill0(.VDD(VDD),.VSS(VSS));\nINV inv0(.A(d),.Y(y));\nendmodule\n")
    monkeypatch.setattr(flow_dft_steps, "scan_intent", lambda project: (
        {"clock": "clk", "scan_in": "sin", "scan_out": "sout", "scan_enable": "shift",
         "metadata": {"order": ["stage0"]}},
        {"signal": "rst", "shift_value": 0}))
    monkeypatch.setattr(flow_dft_steps, "functional_level", lambda project, chain: 0)
    # This adapter test supplies the existing native reader's result; the retained
    # SPM run independently exercises the real OpenDB MTerm roles.
    def native_chain(database, config, controls):
        assert set(controls) == {"clock", "scan_in", "scan_out", "scan_enable", "reset"}
        assert all(isinstance(value, str) for value in controls.values())
        return SimpleNamespace(pg_only_masters=frozenset({"FILL"}) if pg_role else frozenset())

    monkeypatch.setattr(replay, "_native_chain", native_chain)
    monkeypatch.setattr(flow_atpg, "declared_stuck_at_checks", lambda project: [])
    original_run = adapters.Commands.run
    calls = []

    def run(self, argv, **kwargs):
        if "fault_atpg_run.py" not in str(argv[1] if len(argv) > 1 else ""):
            return original_run(self, argv, **kwargs)
        calls.append(argv)
        return None

    monkeypatch.setattr(adapters.Commands, "run", run)
    flow_atpg.stuck_at(tmp_path, tmp_path / "native", state={"nl": str(netlist)},
        config={"CLOCK_PORT": "clk", "CELL_VERILOG_MODELS": [str(std)],
                "PAD_VERILOG_MODELS": [str(pad)]})
    assert bool(calls) == expected_call


def test_stuck_at_leaves_transition_generation_to_its_native_owner(tmp_path):
    import shutil
    import flow_atpg

    if not shutil.which("fault"):
        pytest.skip("native Fault required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_in": "sin", "scan_out": "q", "scan_enable": "shift", "clock": "clk"}],
        "test_mode": {"reset": {"signal": "rst", "shift_value": 0}, "functional_values": {"shift": 0}}}}))
    netlist = tmp_path / "native.v"
    netlist.write_text("module unit(clk,rst,sin,shift,d,q);\ninput clk,rst,sin,shift,d;\noutput q;\nwire state;\nDFF ff(.CLK(clk),.D(d),.Q(state));\nBUF b(.A(state),.Y(q));\nendmodule\n")
    model = tmp_path / "cells.v"
    model.write_text("module DFF(input CLK,input D,output reg Q); always @(posedge CLK) Q<=D; endmodule\nmodule BUF(input A,output Y); assign Y=A; endmodule\n")
    transition = tmp_path / "reports/phase2/dft/transition_coverage.json"
    transition.parent.mkdir(parents=True)
    native_record = b'{"owner":"independent transition producer"}\n'
    transition.write_bytes(native_record)
    directory = tmp_path / "native-stuck-at"
    directory.mkdir()
    result = flow_atpg.stuck_at(tmp_path, directory,
        state={"nl": str(netlist)}, config={"DESIGN_DIR": str(tmp_path),
        "DESIGN_NAME": "unit", "CLOCK_PORT": "clk", "CELL_VERILOG_MODELS": [str(model)]})
    assert (tmp_path / "native-stuck-at/fault_atpg_run.json").is_file(), json.dumps(result)
    native = json.loads((tmp_path / "native-stuck-at/fault_atpg_run.json").read_text())
    assert native["atpg_exit"] == 0
    assert native["coverage_measured"] is True
    assert result["native_steps"][0]["status"] == "PASS"
    report = (tmp_path / "phase2/stage2/dft/atpg_coverage.rpt").read_text()
    assert "Transition     : SKIPPED (--no-transition)" in report
    assert "ENGINE-LIMITED" not in report
    assert "transition" not in native
    assert not (tmp_path / "phase2/stage2/dft/transition_atpg_plan.md").exists()
    assert transition.read_bytes() == native_record


@pytest.mark.parametrize("summary", ["stripped", "absent"])
def test_final_atpg_row_says_which_cell_model_fault_simulated(tmp_path, monkeypatch, summary):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_in": "sin", "scan_out": "sout", "scan_enable": "shift", "clock": "clk"}],
        "test_mode": {"reset": {"signal": "rst", "shift_value": 0}, "functional_values": {"shift": 0}}}}))
    netlist, database, model = (tmp_path / name for name in ["core.v", "core.odb", "models.v"])
    for path in [netlist, database, model]:
        path.write_text("")
    record = {"faults_total": 10, "coverage_pct": 70.0, "coverage_measured": True, "atpg_exit": 0,
              "cell_model": str(model)}
    if summary == "stripped":
        record["cell_model_zero_delay"] = {
            "simulated_model": "phase2/stage2/dft/cell_model_combined.v", "zero_delay_copy": True,
            "primitive_delays_removed": 10,
            "modules_stripped": {"gf180mcu_fd_io__bi_24t": 4, "gf180mcu_fd_io__in_c": 1},
            "modules_kept": {"keeper": "feedback through net k"}}

    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        Path(argv[argv.index("--json") + 1]).write_text(json.dumps(record))
        self.records.append({"exit_code": 0, "log": str(self.directory / "native.log")})
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(adapters.Commands, "run", run)
    monkeypatch.setattr(flow_dft_steps, "replay", lambda step, state, metric: {metric: 0})
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "final_test_patterns_and_test_activity")
    native = engine.ToolResult(**adapters.execute(tmp_path, tmp_path / "step", row["tool"], {},
        state={"nl": str(netlist), "odb": str(database)},
        config={"DESIGN_DIR": str(tmp_path), "DESIGN_NAME": "core", "CLOCK_PORT": "clk",
                "CELL_VERILOG_MODELS": [str(model)]}))
    canonical = json.loads((tmp_path / "reports/phase2/dft/coverage.json").read_text())
    assert canonical["cell_model"] == str(model)
    if summary == "stripped":
        assert ("measured on a zero-delay copy of the cell model: 10 primitive delays removed from "
                "gf180mcu_fd_io__bi_24t, gf180mcu_fd_io__in_c") in native.detail
        assert "Modules left with their delays: keeper (feedback through net k)." in native.detail
        assert canonical["cell_model_zero_delay"]["modules_stripped"] == record["cell_model_zero_delay"]["modules_stripped"]
    else:
        assert "zero-delay" not in native.detail
