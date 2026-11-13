"""Native stitching preserves the documented scan output beside functional outputs."""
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
