import re

import pytest

from test_flow_dft_dedicated_output import mapped_flow, native_design


@pytest.mark.parametrize("stage", ["insertion", "restitch", "post_resynthesis"])
def test_scan_keeps_current_powered_and_logical_views(native_design, stage):
    from flow_dft_steps import PhysicalScan, ScanInsertion, ScanPreservation
    from librelane.state import DesignFormat
    from librelane.steps import Step

    project = native_design
    netlist = project / "mapped.v"
    netlist.write_text(
        "module core(input clk,rst,d,inout VDD,VSS,output q);\n"
        "gf180mcu_fd_sc_mcu7t5v0__dffq_1 ff(.CLK(clk),.D(d),.Q(q));\n"
        "gf180mcu_fd_sc_mcu7t5v0__buf_1 unused_buffer(.I(d),.Z());\n"
        "endmodule\n"
    )
    owner, state, toolbox = mapped_flow(project, netlist, "Classic")
    owner.config = owner.config.copy(VDD_NETS=["VDD"], GND_NETS=["VSS"],
                                     PDN_ENABLE_GLOBAL_CONNECTIONS=True)
    result = ScanInsertion(owner.config, state).start(
        toolbox=toolbox, step_dir=str(project / "insertion"))
    if stage == "restitch":
        result = PhysicalScan(owner.config, result).start(
            toolbox=toolbox, step_dir=str(project / "restitch"))
    elif stage == "post_resynthesis":
        result = Step.factory.get("Yosys.Resynthesis")(owner.config, result).start(
            toolbox=toolbox, step_dir=str(project / "resynthesis"))
        result = ScanPreservation(owner.config, result).start(
            toolbox=toolbox, step_dir=str(project / "preservation"))

    powered = result.get(DesignFormat.POWERED_NETLIST)
    assert powered is not None, "The scan State has no powered view for equivalence."
    logical_text = open(result[DesignFormat.NETLIST]).read()
    powered_text = open(powered).read()
    assert not re.search(r"\.VDD\s*\(", logical_text)
    assert re.search(r"\.VDD\s*\(\s*VDD\s*\)", powered_text)
    assert re.search(r"\.VSS\s*\(\s*VSS\s*\)", powered_text)
    if stage == "post_resynthesis":
        assert "unused_buffer" not in logical_text
        assert "unused_buffer" not in powered_text
        assert result.metrics["scan_preservation_errors"] == 0
    assert result.metrics["dft__scan__bits"] == 1
    assert result.metrics["dft__scan__checked_edges"] == 8


def test_scan_preservation_accepts_state_without_sdc(native_design):
    from pathlib import Path

    from flow_dft_steps import ScanInsertion, ScanPreservation
    from librelane.state import DesignFormat, State
    from librelane.steps import Step

    project = native_design
    netlist = project / "mapped.v"
    netlist.write_text(
        "module core(input clk,rst,d,inout VDD,VSS,output q);\n"
        "gf180mcu_fd_sc_mcu7t5v0__dffq_1 ff(.CLK(clk),.D(d),.Q(q));\n"
        "endmodule\n"
    )
    owner, state, toolbox = mapped_flow(project, netlist, "Classic")
    config = owner.config.copy(VDD_NETS=["VDD"], GND_NETS=["VSS"],
                               PDN_ENABLE_GLOBAL_CONNECTIONS=True)
    inserted = ScanInsertion(config, state).start(
        toolbox=toolbox, step_dir=str(project / "insertion"))
    resynth = Step.factory.get("Yosys.Resynthesis")(config, inserted).start(
        toolbox=toolbox, step_dir=str(project / "resynthesis"))
    current = State(resynth, overrides={DesignFormat.SDC: None})
    logical = Path(current[DesignFormat.NETLIST]).read_bytes()
    result = ScanPreservation(config, current).start(
        toolbox=toolbox, step_dir=str(project / "preservation"))
    assert result.get(DesignFormat.SDC) is None
    assert result[DesignFormat.NETLIST] == current[DesignFormat.NETLIST]
    assert result[DesignFormat.ODB] == current[DesignFormat.ODB]
    assert Path(result[DesignFormat.NETLIST]).read_bytes() == logical
    assert result.metrics["scan_preservation_errors"] == 0
    assert result.metrics["dft__scan__bits"] == 1
    assert result.metrics["dft__scan__checked_edges"] == 8
    for log in (project / "preservation").rglob("vibeic-scanpoweredviews.log"):
        assert "Reading design constraints file" not in log.read_text()
