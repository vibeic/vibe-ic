import json
import os
from pathlib import Path
import shutil

import pytest


@pytest.fixture
def native_design(tmp_path):
    if not all(shutil.which(tool) for tool in ("openroad", "iverilog", "vvp")):
        pytest.skip("Native OpenROAD and Icarus are required")
    pytest.importorskip("librelane")
    pdk_root = os.environ.get("PDK_ROOT")
    if not pdk_root or not (Path(pdk_root) / "gf180mcuD").is_dir():
        pytest.skip("An installed GF180MCU-D PDK is required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
        "scan_chains": [{"clock": "clk", "scan_in": "scan_in", "scan_out": "scan_out",
                         "scan_enable": "scan_enable"}],
        "test_mode": {"reset": {"signal": "rst", "shift_value": 0}}}))
    return tmp_path


@pytest.mark.parametrize("endpoint", ["absent", "output", "input"])
def test_native_scan_keeps_dedicated_output(native_design, endpoint):
    import odb
    from flow_config import create_native_flow
    from flow_dft_steps import PhysicalScan, ScanInsertion
    from librelane.common import Path as NativePath, Toolbox
    from librelane.state import DesignFormat, State
    from librelane.steps import StepError

    project = native_design
    netlist = project / "mapped.v"
    port = "" if endpoint == "absent" else f", {endpoint} scan_out"
    alias = "assign scan_out=q;\n" if endpoint == "output" else ""
    netlist.write_text(f"module core(input clk,rst,d,output q{port});\n"
        "gf180mcu_fd_sc_mcu7t5v0__dffq_1 ff(.CLK(clk),.D(d),.Q(q));\n"
        f"{alias}endmodule\n")
    sdc = project / "clock.sdc"
    sdc.write_text("create_clock -name core_clock -period 20 [get_ports clk]\n")
    owner = create_native_flow("Classic", {
        "DESIGN_NAME": "core", "PDK": "gf180mcuD", "VERILOG_FILES": [str(netlist)],
        "CLOCK_PORT": "clk", "CLOCK_PERIOD": 20}, design_dir=str(project),
        pdk_root=os.environ["PDK_ROOT"])
    state = State({DesignFormat.NETLIST: NativePath(str(netlist)),
                   DesignFormat.SDC: NativePath(str(sdc))})
    toolbox = Toolbox(str(project / "tool_tmp"))
    step = ScanInsertion(owner.config, state)
    if endpoint == "input":
        with pytest.raises(StepError):
            step.start(toolbox=toolbox, step_dir=str(project / "insertion"))
        logs = "\n".join(path.read_text() for path in (project / "insertion").glob("*.log"))
        assert "not an output port" in logs
        return
    inserted = step.start(toolbox=toolbox, step_dir=str(project / "insertion"))
    for name, result in [("insertion", inserted), ("restitch", PhysicalScan(owner.config, inserted).start(
            toolbox=toolbox, step_dir=str(project / "restitch")))]:
        database = odb.dbDatabase.create()
        odb.read_db(database, str(result[DesignFormat.ODB]))
        block = database.getChip().getBlock()
        assert [(port.getName(), port.getIoType()) for port in block.getBTerms()
                if port.getName() == "scan_out"] == [("scan_out", "OUTPUT")]
        assert block.findBTerm("q").getIoType() == "OUTPUT"
        assert block.findBTerm("q").getNet() == block.findBTerm("scan_out").getNet()
        assert result.metrics["dft__scan__bits"] == 1
        metric = "scan_test_protocol_integrity" if name == "insertion" else "scan_flush_errors"
        assert result.metrics[metric] == 0
        assert result.metrics["dft__scan__checked_edges"] == 8


@pytest.fixture
def buffered_design(native_design):
    project = native_design
    netlist = project / "mapped.v"
    netlist.write_text("module core(input clk,rst,d,scan_enable,scan_in,output q,scan_out);\n"
        "gf180mcu_fd_sc_mcu7t5v0__dffq_1 ff(.CLK(clk),.D(d),.Q(q));\n"
        "gf180mcu_fd_sc_mcu7t5v0__buf_1 control_receiver(.I(scan_enable),.Z());\n"
        "gf180mcu_fd_sc_mcu7t5v0__buf_1 serial_receiver(.I(scan_in),.Z());\n"
        "gf180mcu_fd_sc_mcu7t5v0__buf_1 serial_driver(.I(),.Z(scan_out));\n"
        "endmodule\n")
    pads = {"control_receiver": {"port": "scan_enable", "core_pin": "Z"},
            "serial_receiver": {"port": "scan_in", "core_pin": "Z"},
            "serial_driver": {"port": "scan_out", "core_pin": "I"}}
    return project, netlist, pads


def mapped_flow(project, netlist, kind):
    from flow_config import create_native_flow
    from librelane.common import Path as NativePath, Toolbox
    from librelane.state import DesignFormat, State

    sdc = project / "clock.sdc"
    sdc.write_text("create_clock -name core_clock -period 20 [get_ports clk]\n")
    owner = create_native_flow(kind, {
        "DESIGN_NAME": "core", "PDK": "gf180mcuD", "VERILOG_FILES": [str(netlist)],
        "CLOCK_PORT": "clk", "CLOCK_PERIOD": 20}, design_dir=str(project),
        pdk_root=os.environ["PDK_ROOT"])
    state = State({DesignFormat.NETLIST: NativePath(str(netlist)),
                   DesignFormat.SDC: NativePath(str(sdc))})
    return owner, state, Toolbox(str(project / "tool_tmp"))


@pytest.mark.parametrize("endpoint", ["connected", "missing", "wrong_direction"])
def test_native_scan_uses_declared_pad_core_pins(buffered_design, endpoint):
    import odb
    from flow_dft_steps import PhysicalScan, ScanInsertion
    from librelane.state import DesignFormat
    from librelane.steps import StepError, StepException

    project, netlist, pads = buffered_design
    if endpoint == "missing":
        del pads["serial_driver"]
    elif endpoint == "wrong_direction":
        pads["serial_driver"]["core_pin"] = "Z"
    prepared = project / "work/flow/chip/preparation.json"
    prepared.parent.mkdir(parents=True)
    prepared.write_text(json.dumps({"pads": pads}))
    owner, state, toolbox = mapped_flow(project, netlist, "Chip")
    step = ScanInsertion(owner.config, state)
    if endpoint == "missing":
        with pytest.raises(StepException, match="scan_out.*pad core pin"):
            step.start(toolbox=toolbox, step_dir=str(project / "insertion"))
        return
    if endpoint == "wrong_direction":
        with pytest.raises(StepError):
            step.start(toolbox=toolbox, step_dir=str(project / "insertion"))
        logs = "\n".join(path.read_text() for path in (project / "insertion").glob("*.log"))
        assert "ITerm serial_driver/Z" in logs and "is a OUTPUT" in logs
        return
    inserted = step.start(toolbox=toolbox, step_dir=str(project / "insertion"))
    restitched = PhysicalScan(owner.config, inserted).start(
        toolbox=toolbox, step_dir=str(project / "restitch"))
    for name, result in [("insertion", inserted), ("restitch", restitched)]:
        database = odb.dbDatabase.create()
        odb.read_db(database, str(result[DesignFormat.ODB]))
        block = database.getChip().getBlock()
        for instance, pin, scan_pin in [("control_receiver", "Z", "SE"),
                                        ("serial_receiver", "Z", "SI"),
                                        ("serial_driver", "I", "Q")]:
            pad = block.findInst(instance)
            net = pad.findITerm(pin).getNet()
            assert net is not None, (instance, pin)
            assert any(term.getInst() != pad and term.getMTerm().getName() == scan_pin
                       for term in net.getITerms()), (instance, pin, scan_pin)
            assert net != block.findBTerm(pads[instance]["port"]).getNet()
        metric = "scan_test_protocol_integrity" if name == "insertion" else "scan_flush_errors"
        assert result.metrics[metric] == 0
        assert result.metrics["dft__scan__bits"] == 1
        assert result.metrics["dft__scan__checked_edges"] == 8


@pytest.mark.parametrize("stage", ["insertion", "restitch"])
@pytest.mark.parametrize("preparation", ["absent", "null", "null_root", "root_list",
                                        "pads_missing", "pads_list", "null_entry", "entry_list",
                                        "invalid_pin", "invalid_json", "blank_instance", "blank_pin"])
def test_chip_scan_requires_preparation(buffered_design, stage, preparation):
    from flow_dft_steps import PhysicalScan, ScanInsertion
    from librelane.steps import StepException

    project, netlist, pads = buffered_design
    owner, state, toolbox = mapped_flow(project, netlist, "Chip")
    if stage == "restitch":
        direct, state, _ = mapped_flow(project, netlist, "Classic")
        state = ScanInsertion(direct.config, state).start(
            toolbox=toolbox, step_dir=str(project / "initial"))
    payloads = {"null": {"pads": None}, "null_root": None, "root_list": [pads],
                "pads_missing": {}, "pads_list": {"pads": [pads["control_receiver"]]},
                "null_entry": {"pads": {**pads, "control_receiver": None}},
                "entry_list": {"pads": {**pads, "control_receiver": []}},
                "invalid_pin": {"pads": {**pads, "control_receiver": {
                    **pads["control_receiver"], "core_pin": ["Z"]}}},
                "blank_instance": {"pads": {**{k: v for k, v in pads.items() if k != "serial_driver"},
                                              " ": pads["serial_driver"]}},
                "blank_pin": {"pads": {**pads, "serial_driver": {
                    **pads["serial_driver"], "core_pin": " "}}}}
    if preparation != "absent":
        prepared = project / "work/flow/chip/preparation.json"
        prepared.parent.mkdir(parents=True)
        prepared.write_text("{" if preparation == "invalid_json" else json.dumps(payloads[preparation]))
    step = (ScanInsertion if stage == "insertion" else PhysicalScan)(owner.config, state)
    with pytest.raises(StepException, match="NOT_MEASURED: .*pad"):
        step.start(toolbox=toolbox, step_dir=str(project / stage))
    assert not list((project / stage).glob("*.odb"))


@pytest.mark.parametrize("stage", ["insertion", "restitch"])
@pytest.mark.parametrize("preparation", ["stale", "null_root", "null_entry", "invalid_json"])
def test_classic_scan_ignores_retained_chip_preparation(native_design, stage, preparation):
    import odb
    from flow_dft_steps import PhysicalScan, ScanInsertion
    from librelane.state import DesignFormat

    project = native_design
    netlist = project / "mapped.v"
    netlist.write_text("module core(input clk,rst,d,output q);\n"
        "gf180mcu_fd_sc_mcu7t5v0__dffq_1 ff(.CLK(clk),.D(d),.Q(q));\nendmodule\n")
    owner, state, toolbox = mapped_flow(project, netlist, "Classic")
    if stage == "restitch":
        state = ScanInsertion(owner.config, state).start(
            toolbox=toolbox, step_dir=str(project / "initial"))
    prepared = project / "work/flow/chip/preparation.json"
    prepared.parent.mkdir(parents=True)
    stale = {"pads": {
        "old_enable": {"port": "scan_enable", "core_pin": "Y"},
        "old_input": {"port": "scan_in", "core_pin": "Y"},
        "old_output": {"port": "scan_out", "core_pin": "A"}}}
    payloads = {"stale": stale, "null_root": None, "null_entry": {"pads": {"old_enable": None}}}
    prepared.write_text("{" if preparation == "invalid_json" else json.dumps(payloads[preparation]))
    step = (ScanInsertion if stage == "insertion" else PhysicalScan)(owner.config, state)
    result = step.start(toolbox=toolbox, step_dir=str(project / stage))
    database = odb.dbDatabase.create()
    odb.read_db(database, str(result[DesignFormat.ODB]))
    block = database.getChip().getBlock()
    assert block.findBTerm("scan_out").getIoType() == "OUTPUT"
    assert block.findBTerm("q").getIoType() == "OUTPUT"
    assert result.metrics["dft__scan__checked_edges"] == 8
    assert result.metrics["scan_test_protocol_integrity" if stage == "insertion" else "scan_flush_errors"] == 0


@pytest.mark.parametrize("stage", ["insertion", "restitch"])
def test_scan_without_run_context_is_not_measured(native_design, stage):
    from flow_dft_steps import PhysicalScan, ScanInsertion
    from librelane.steps import StepException

    project = native_design
    netlist = project / "mapped.v"
    netlist.write_text("module core(input clk,rst,d,output q);\n"
        "gf180mcu_fd_sc_mcu7t5v0__dffq_1 ff(.CLK(clk),.D(d),.Q(q));\nendmodule\n")
    owner, state, toolbox = mapped_flow(project, netlist, "Classic")
    inserted = ScanInsertion(owner.config, state).start(
        toolbox=toolbox, step_dir=str(project / "initial"))
    loaded = ScanInsertion.load(project / "initial/config.json", str(project / "initial/state_in.json"),
                                pdk_root=os.environ["PDK_ROOT"])
    step = loaded if stage == "insertion" else PhysicalScan(loaded.config, inserted)
    with pytest.raises(StepException, match="run context"):
        step.start(toolbox=toolbox, step_dir=str(project / stage))
