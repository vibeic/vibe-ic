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


# A CDC row that adopted a functional (scan) mode; without it the cocotb route is main's (no list, main's default row field).
SCAN_MODE = {"cdc_functional_mode": {"pin": "scan_enable", "value": 0, "graphs": ["untied.json", "tied.json"]}}


@pytest.mark.parametrize("bound, acknowledgement, mode", [
    (False, "current", SCAN_MODE), (True, "current", SCAN_MODE), (True, "foreign", SCAN_MODE),
    (True, "duplicate", SCAN_MODE), (True, "zero", SCAN_MODE), (True, "wrong_count", SCAN_MODE),
    (True, "missing", SCAN_MODE), (True, "truncated", SCAN_MODE), (True, "nan", SCAN_MODE),
    (True, "duplicate_truncated", SCAN_MODE), (True, "duplicate_nan", SCAN_MODE),
    (True, "current", {}), (False, "current", {}),
])
def test_cocotb_bench_receives_the_first_stage_list(tmp_path, monkeypatch, bound, acknowledgement, mode):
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
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns)\n'
                   + ''.join(f'(CELL (CELLTYPE "dff") (INSTANCE {name}))\n' for name in ("s1", "s2", "other")) + ')\n')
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
            listing = Path(cwd) / "synchroniser_first_stages.txt"
            if acknowledgement == "foreign":
                listing = project / "earlier-run" / listing.name
            checks, applied, listed = {
                "zero": (0, 0, 1), "wrong_count": (2, 1, 2),
            }.get(acknowledgement, (2, 1, 1))
            info = (f"TCHK INFO: notifier off for {checks} $setup/$hold check(s) in {applied} "
                    f"of {listed} listed instance(s) from {listing}\n")
            info = {
                "duplicate": info * 2, "missing": "", "truncated": info.split(" from ")[0] + "\n",
                "nan": info.replace("for 2", "for NaN"),
                "duplicate_truncated": info + "TCHK INFO: notifier off\n",
                "duplicate_nan": info + info.replace("for 2", "for NaN"),
            }.get(acknowledgement, info)
            finding = ("Timing violation: $setup at 1 (module units), interval=0 limit=1, "
                       "model.v:2, scope=flow_sdf_tb.dut.s1 (notifier off)\n")
            stdout = info + finding
        self.records.append({"command": argv, "exit_code": 0, "seconds": 0.0, "log": str(directory / "log")})
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(Commands, "run", run)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/" + name)
    result = gls(project, directory, {"testbenches": [str(bench)]}, Commands(directory),
                 state={"nl": str(netlist), "sdf": {"nom": str(sdf)}},
                 config={"DESIGN_NAME": "unit", "CELL_VERILOG_MODELS": [str(model)]},
                 first_stage_selection={"records": [dict(RECORD)], "reason": None, **mode})
    row = result["native_steps"][0]
    if not mode:  # no adopted functional mode: exactly main's cocotb route
        assert row["unexcused_timing_violations"] == 1 and row["synchroniser_first_stage"] == {"applied": False}
        assert not [line for line in makefiles[-1].splitlines() if "-tchk-notifier-off=" in line]
        return
    acknowledged = bound and acknowledgement == "current"
    assert row["unexcused_timing_violations"] == (0 if acknowledged else 1)
    assert makefiles, result
    listed = [line for line in makefiles[-1].splitlines() if "-tchk-notifier-off=" in line]
    if bound:
        assert len(listed) == 1 and listed[0].startswith("COCOTB_PLUSARGS += -tchk-notifier-off=")
        listing = Path(listed[0].split("=", 2)[2])
        assert [line for line in listing.read_text().splitlines() if not line.startswith("#")] == [
            "flow_sdf_tb.dut.s1 D"]
        observer = row["synchroniser_first_stage"]
        assert observer["applied"] is acknowledged
        assert observer.get("first_stage_violations", 0) == int(acknowledged)
    else:
        assert listed == []
        assert row["synchroniser_first_stage"]["applied"] is False
        assert row["synchroniser_first_stage"]["unbound"]
