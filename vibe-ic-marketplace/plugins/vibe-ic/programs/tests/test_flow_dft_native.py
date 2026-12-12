"""Selected DFT rows run native scan tools and preserve their verdicts."""
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

import flow_engine as engine


def test_scan_intent_reads_the_canonical_layer_filename(tmp_path):
    from flow_dft_steps import scan_intent

    payload = {"scan_chains": [{"clock": "clk", "scan_in": "sin", "scan_out": "sout", "scan_enable": "shift"}],
               "test_mode": {"reset": {"signal": "rst", "shift_value": 0}}}
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": payload}))
    assert scan_intent(tmp_path) == (payload["scan_chains"][0], payload["test_mode"]["reset"])


@pytest.mark.parametrize("name,step,metric", [
    ("dft_architecture_and_insertion", "VibeIC.ScanInsertion", "scan_test_protocol_integrity"),
    ("post_dft_optimization", "VibeIC.ScanPreservation", "scan_preservation_errors"),
    ("physical_scan_stitching", "VibeIC.PhysicalScan", "scan_flush_errors"),
])
@pytest.mark.parametrize("errors,ran,expected", [(0, True, "PASS"), (1, True, "FAIL"),
                                               (None, False, "NOT_MEASURED")])
def test_selected_scan_row_runs_native_tools(tmp_path, monkeypatch, name, step, metric, errors, ran, expected):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_TEST.json").write_text(json.dumps({"scan_required": True,
        "scan_chains": [{"clock": "clk", "scan_in": "sin", "scan_out": "sout", "scan_enable": "shift"}]}))
    calls = []

    def execute(self, directory, tool):
        calls.extend(tool["steps"])
        metrics = {metric: errors} if step in tool["steps"] and errors is not None else {}
        return engine.ToolResult(ran, 0 if ran else None, metrics)

    monkeypatch.setattr(engine.NativeChain, "execute", execute)
    route = {"entry_step": name, "verify_through": name,
             "delivery_target": "gds", "input_contract": "structured"}
    result = engine.run(tmp_path, route=route, from_name=name, to_name=name)
    assert step in calls
    assert result["steps"][0]["status"] == expected


@pytest.mark.parametrize("fault", ["healthy", "stuck_output", "short_chain"])
def test_serial_bench_measures_the_actual_chain(tmp_path, fault):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from flow_dft_steps import serial_bench

    ports = {"clk": "INPUT", "rst": "INPUT", "sin": "INPUT", "shift": "INPUT",
             **{f"q[{bit}]": "OUTPUT" for bit in range(4)}}
    chain = {"clock": "clk", "scan_in": "sin", "scan_out": "q[0]", "scan_enable": "shift"}
    bench = tmp_path / "tb.v"
    bench.write_text(serial_bench("core", ports, chain, {"signal": "rst", "shift_value": 0}, 4, 20))
    expression = "{sin,q[3:1]}" if fault == "healthy" else "{sin,q[3:2],1'b0}"
    if fault == "short_chain":
        expression = "{sin,1'b0,q[3:2]}"
    design = tmp_path / "core.v"
    design.write_text("module core(input clk,rst,sin,shift,output reg[3:0]q);"
                      f"always @(posedge clk) if(shift) q<={expression};endmodule\n")
    executable = tmp_path / "scan.vvp"
    compile = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(executable),
                              str(design), str(bench)], capture_output=True, text=True)
    assert compile.returncode == 0, compile.stderr
    run = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
    assert (run.returncode == 0) == (fault == "healthy"), run.stdout + run.stderr
    if fault == "healthy":
        assert "SCAN_FLUSH checked=32 errors=0" in run.stdout


@pytest.mark.parametrize("checked,errors,expected", [
    (32, 0, "PASS"), (0, 0, "NOT_MEASURED"), (31, 0, "NOT_MEASURED"),
    (31, 1, "FAIL"),
])
def test_serial_replay_needs_the_generated_edge_population(
        tmp_path, monkeypatch, checked, errors, expected):
    import flow_dft_steps as dft

    chain = {"clock": "clk", "scan_in": "sin", "scan_out": "sout", "scan_enable": "shift"}
    monkeypatch.setattr(dft, "scan_intent", lambda *a, **k: (chain, {"signal": "rst", "shift_value": 0}))
    scan_list = SimpleNamespace(getScanInsts=lambda: [SimpleNamespace(getBits=lambda: 4)])
    partition = SimpleNamespace(getScanLists=lambda: [scan_list])
    native_chain = SimpleNamespace(getScanPartitions=lambda: [partition])
    block = SimpleNamespace(getDft=lambda: SimpleNamespace(getScanChains=lambda: [native_chain]))
    monkeypatch.setattr(dft, "_block", lambda _: (None, block))
    ports = {"clk": "INPUT", "sin": "INPUT", "sout": "OUTPUT", "shift": "INPUT", "rst": "INPUT"}
    monkeypatch.setattr(dft, "_interface", lambda *a: (ports, {}))
    monkeypatch.setattr(dft, "shift_level", lambda *a: 1)
    monkeypatch.setattr(dft, "simulate", lambda *a: f"SCAN_FLUSH checked={checked} errors={errors}\n")
    step = SimpleNamespace(step_dir=str(tmp_path), config={
        "DESIGN_DIR": str(tmp_path), "DESIGN_NAME": "core", "CLOCK_PERIOD": 10})
    state = {dft.DesignFormat.ODB: tmp_path / "core.odb"}
    if expected == "NOT_MEASURED":
        with pytest.raises(dft.StepException, match="NOT_MEASURED"):
            dft.replay(step, state, "scan_preservation_errors")
    else:
        assert dft.replay(step, state, "scan_preservation_errors")["scan_preservation_errors"] == errors


@pytest.mark.parametrize("signal_inout", [False, True])
@pytest.mark.parametrize("supply_ports", [False, True])
@pytest.mark.parametrize("supply_kinds,configured_supplies", [
    (("POWER", "GROUND"), False), (("SIGNAL", "SIGNAL"), True),
])
def test_supply_inouts_replay_while_signal_inout_is_unmeasured(
        tmp_path, monkeypatch, signal_inout, supply_ports, supply_kinds, configured_supplies):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    from flow_dft_steps import replay
    from librelane.state import DesignFormat
    from librelane.steps import StepException

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
        "scan_chains": [{"clock": "clk", "scan_in": "sin", "scan_out": "q[0]", "scan_enable": "shift"}],
        "test_mode": {"reset": {"signal": "rst", "shift_value": 0}}}))
    models, netlist = tmp_path / "scan_cell.v", tmp_path / "routed.v"
    supply_inputs = ",VDD,VSS" if supply_ports else ""
    power_condition = "VDD===1'b1 && VSS===1'b0 && " if supply_ports else ""
    models.write_text(f"module scan_cell(input clk,shift,sin{supply_inputs},output reg q);"
        f"always @(posedge clk) if({power_condition}shift) q<=sin; endmodule\n")
    signal_port = ",inout data_pad" if signal_inout else ""
    supply_port = ",inout VDD,VSS" if supply_ports else ""
    netlist.write_text(f"module core(input clk,rst,sin,shift{supply_port},output[3:0]q{signal_port});\n"
        f"scan_cell b3(clk,shift,sin{supply_inputs},q[3]);\nscan_cell b2(clk,shift,q[3]{supply_inputs},q[2]);\n"
        f"scan_cell b1(clk,shift,q[2]{supply_inputs},q[1]);\nscan_cell b0(clk,shift,q[1]{supply_inputs},q[0]);\nendmodule\n")
    port_types = {name: ("INPUT", "SIGNAL") for name in ("clk", "rst", "sin", "shift")}
    port_types.update({f"q[{bit}]": ("OUTPUT", "SIGNAL") for bit in range(4)})
    port_types.update(VDD=("INOUT", supply_kinds[0]), VSS=("INOUT", supply_kinds[1]))
    if signal_inout:
        port_types["data_pad"] = ("INOUT", "SIGNAL")
    ports = [SimpleNamespace(getName=lambda name=name: name, getIoType=lambda direction=direction: direction,
                             getSigType=lambda kind=kind: kind) for name, (direction, kind) in port_types.items()]
    cell = SimpleNamespace(getBits=lambda: 4)
    scan_list = SimpleNamespace(getScanInsts=lambda: [cell])
    partition = SimpleNamespace(getScanLists=lambda: [scan_list])
    chain = SimpleNamespace(getScanPartitions=lambda: [partition])
    block = SimpleNamespace(getBTerms=lambda: ports,
        getDft=lambda: SimpleNamespace(getScanChains=lambda: [chain]))
    database = SimpleNamespace(getChip=lambda: SimpleNamespace(getBlock=lambda: block))
    monkeypatch.setitem(sys.modules, "odb", SimpleNamespace(
        dbDatabase=SimpleNamespace(create=lambda: database), read_db=lambda *args: None))
    step = SimpleNamespace(step_dir=str(tmp_path), config={"DESIGN_DIR": str(tmp_path),
        "DESIGN_NAME": "core", "CLOCK_PERIOD": 20, "CELL_VERILOG_MODELS": [str(models)]})
    if configured_supplies:
        step.config.update(VDD_NETS=["VDD"], GND_NETS=["VSS"])
    state = {DesignFormat.ODB: tmp_path / "routed.odb", DesignFormat.NETLIST: netlist}
    if signal_inout:
        with pytest.raises(StepException, match="bidirectional"):
            replay(step, state, "scan_flush_errors")
    else:
        metrics = replay(step, state, "scan_flush_errors")
        assert metrics["scan_flush_errors"] == 0 and metrics["dft__scan__checked_edges"] == 32
        bench = (tmp_path / "scan_tb.v").read_text()
        if supply_ports:
            assert "assign VDD=1'b1;" in bench and "assign VSS=1'b0;" in bench
        else:
            assert ".VDD(" not in bench and ".VSS(" not in bench


@pytest.mark.parametrize("stuck_input", [False, True])
def test_replay_uses_behavioral_pad_model_siblings(tmp_path, monkeypatch, stuck_input):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    from flow_dft_steps import replay
    from librelane.state import DesignFormat
    from librelane.steps import StepError

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
        "scan_chains": [{"clock": "clk", "scan_in": "sin", "scan_out": "q[0]", "scan_enable": "shift"}],
        "test_mode": {"reset": {"signal": "rst", "shift_value": 0}}}))
    cells, pads = tmp_path / "cells", tmp_path / "pads"
    cells.mkdir()
    pads.mkdir()
    models = cells / "scan_cell.v"
    models.write_text("module scan_cell(input clk,shift,sin,output reg q);"
                      "always @(posedge clk) if(shift) q<=sin; endmodule\n")
    pad_blackbox = pads / "pads_blackbox_pp.v"
    pad_blackbox.write_text("module clock_pad(input a,output z);endmodule\n"
                            "module input_pad(input a,output z);endmodule\n")
    pad_behavior = pads / "pads.v"
    pad_input = "1'b0" if stuck_input else "a"
    pad_behavior.write_text("module clock_pad(input a,output z);assign z=a;endmodule\n"
                            f"module input_pad(input a,output z);assign z={pad_input};endmodule\n")
    netlist = tmp_path / "routed.v"
    netlist.write_text("module core(input clk,rst,sin,shift,output[3:0]q);\n"
                       "wire padded_clk,padded_sin;\n"
                       "clock_pad p_clk(.a(clk),.z(padded_clk));\n"
                       "input_pad p_sin(.a(sin),.z(padded_sin));\n"
                       "scan_cell b3(padded_clk,shift,padded_sin,q[3]);\n"
                       "scan_cell b2(padded_clk,shift,q[3],q[2]);\n"
                       "scan_cell b1(padded_clk,shift,q[2],q[1]);\n"
                       "scan_cell b0(padded_clk,shift,q[1],q[0]);\nendmodule\n")
    port_types = {name: "INPUT" for name in ("clk", "rst", "sin", "shift")}
    port_types.update({f"q[{bit}]": "OUTPUT" for bit in range(4)})
    ports = [SimpleNamespace(getName=lambda name=name: name, getIoType=lambda direction=direction: direction,
                             getSigType=lambda: "SIGNAL") for name, direction in port_types.items()]
    cell = SimpleNamespace(getBits=lambda: 4)
    scan_list = SimpleNamespace(getScanInsts=lambda: [cell])
    partition = SimpleNamespace(getScanLists=lambda: [scan_list])
    chain = SimpleNamespace(getScanPartitions=lambda: [partition])
    block = SimpleNamespace(getBTerms=lambda: ports,
        getDft=lambda: SimpleNamespace(getScanChains=lambda: [chain]))
    database = SimpleNamespace(getChip=lambda: SimpleNamespace(getBlock=lambda: block))
    monkeypatch.setitem(sys.modules, "odb", SimpleNamespace(
        dbDatabase=SimpleNamespace(create=lambda: database), read_db=lambda *args: None))
    step = SimpleNamespace(step_dir=str(tmp_path), config={"DESIGN_DIR": str(tmp_path),
        "DESIGN_NAME": "core", "CLOCK_PERIOD": 20, "CELL_VERILOG_MODELS": [str(models)],
        "PAD_VERILOG_MODELS": [str(pad_blackbox)]})
    state = {DesignFormat.ODB: tmp_path / "routed.odb", DesignFormat.NETLIST: netlist}
    if stuck_input:
        with pytest.raises(StepError, match="Native scan simulate exited"):
            replay(step, state, "scan_flush_errors")
        assert "scan flush mismatch" in (tmp_path / "scan_simulate.log").read_text()
    else:
        metrics = replay(step, state, "scan_flush_errors")
        assert metrics["scan_flush_errors"] == 0 and metrics["dft__scan__checked_edges"] == 32
