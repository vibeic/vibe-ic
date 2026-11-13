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


@pytest.mark.parametrize("endpoint", ["connected", "missing", "wrong_direction"])
def test_native_scan_uses_declared_pad_core_pins(native_design, endpoint):
    import odb
    from flow_config import create_native_flow
    from flow_dft_steps import PhysicalScan, ScanInsertion
    from librelane.common import Path as NativePath, Toolbox
    from librelane.state import DesignFormat, State
    from librelane.steps import StepError, StepException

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
    if endpoint == "missing":
        del pads["serial_driver"]
    elif endpoint == "wrong_direction":
        pads["serial_driver"]["core_pin"] = "Z"
    prepared = project / "work/flow/chip/preparation.json"
    prepared.parent.mkdir(parents=True)
    prepared.write_text(json.dumps({"pads": pads}))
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
