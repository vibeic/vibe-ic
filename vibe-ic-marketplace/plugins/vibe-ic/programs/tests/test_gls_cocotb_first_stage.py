"""The cocotb GLS route hands the simulator the same first-stage list as the directed benches (tool-free)."""
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow_native_adapters import Commands

RECORD = {"port": "a", "port_bit_index": 0, "to_domain": "clk", "stage1_cell": "$flatten\\s1.$ff$1",
          "stage1_instance": "s1", "stage1_d_index": 0, "stage1_label": "s1.Q",
          "stage2_cells": ["$flatten\\s2.$ff$1"], "stage2_instances": ["s2"], "stage2_labels": ["s2.D"],
          "declaration_sources": [{"file": "input/docs/requirements.md", "line": 1}]}


@pytest.mark.parametrize("bound", [True, False])
def test_cocotb_bench_receives_the_first_stage_list(tmp_path, monkeypatch, bound):
    from flow_native_verification import gls

    project, directory = tmp_path / "project", tmp_path / "run"
    project.mkdir()
    directory.mkdir()
    model = project / "model.v"
    model.write_text("`timescale 1ns/1ps\nmodule dff(input CLK, D, output reg Q); always @(posedge CLK) Q <= D;\n"
                     "specify $setup(D, posedge CLK, 1); $hold(posedge CLK, D, 1); endspecify endmodule\n")
    netlist = project / "netlist.v"
    reader = "" if bound else " dff other (.CLK(clk), .D(q1), .Q(q3));\n"
    netlist.write_text("module unit(clk, a, y); input clk, a; output y;\n"
                       " dff s1 (.CLK(clk), .D(a), .Q(q1));\n dff s2 (.CLK(clk), .D(q1), .Q(y));\n"
                       + reader + "endmodule\n")
    sdf = project / "timing.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns))\n')
    bench = project / "tb_unit.py"
    bench.write_text("import cocotb\n@cocotb.test()\nasync def check(dut):\n    pass\n")
    makefiles = []

    def run(self, argv, cwd=None, **kwargs):
        argv = [str(item) for item in argv]
        stdout = ""
        if argv[0] == "make" and argv[-1].endswith("sim.vvp"):
            (Path(cwd) / argv[-1]).parent.mkdir(parents=True, exist_ok=True)
            (Path(cwd) / argv[-1]).write_text("")
        elif argv[0] == "make":
            makefiles.append(Path(argv[2]).read_text())
            (Path(cwd) / "results.xml").write_text(
                '<testsuites><testsuite name="t" tests="1"><testcase name="check" classname="tb_unit"/>'
                "</testsuite></testsuites>")
            stdout = "TCHK INFO: notifier off for 2 $setup/$hold check(s) in 1 of 1 listed instance(s) from x\n"
        self.records.append({"command": argv, "exit_code": 0, "seconds": 0.0, "log": str(directory / "log")})
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(Commands, "run", run)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/" + name)
    result = gls(project, directory, {"testbenches": [str(bench)]}, Commands(directory),
                 state={"nl": str(netlist), "sdf": {"nom": str(sdf)}},
                 config={"DESIGN_NAME": "unit", "CELL_VERILOG_MODELS": [str(model)]},
                 first_stage_selection={"records": [dict(RECORD)], "reason": None})
    row = result["native_steps"][0]
    assert makefiles, result
    listed = [line for line in makefiles[-1].splitlines() if "-tchk-notifier-off=" in line]
    if bound:
        assert len(listed) == 1 and listed[0].startswith("COCOTB_PLUSARGS += -tchk-notifier-off=")
        listing = Path(listed[0].split("=", 2)[2])
        assert [line for line in listing.read_text().splitlines() if not line.startswith("#")] == [
            "flow_sdf_tb.dut.s1 D"]
        assert row["synchroniser_first_stage"]["applied"] is True
        assert row["synchroniser_first_stage"]["instances_applied"] == 1
    else:
        assert listed == []
        assert row["synchroniser_first_stage"]["applied"] is False
        assert row["synchroniser_first_stage"]["unbound"]
