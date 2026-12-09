"""An undriven wire the gold RTL reads is not proven equivalent by EQY.

EQY runs `check -initdrv` on gold and then `setundef -undriven -undef`: the undriven
bits become x, and a gold x is a don't-care in EQY's comparison, so any gate
behaviour in that cone matches. Yosys `check` already reports the read in EQY's own
gold.log ("Wire <m>.<w> is used but has no driver."); the row is not PASS when it does.
"""
import shutil
import subprocess

import pytest

import flow_native_verification
from flow_native_adapters import Commands
from flow_native_verification import eqy, eqy_gold_undriven

from test_flow_native_verification import reset_docs


def _fake_eqy(gold_log, gate_log="Found and reported 0 problems.\n"):
    def run(self, argv, **kwargs):
        if argv[0] != "eqy":
            return None  # the clock-structure probe is Yosys; only EQY is faked here
        scratch = argv[argv.index("-d") + 1]
        from pathlib import Path
        scratch = Path(scratch)
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "partition.list").write_text("unit r : r\n")
        status = scratch / "strategies/r/sat/status"
        status.parent.mkdir(parents=True)
        status.write_text("PASS\n")
        (scratch / "gold.log").write_text(gold_log)
        (scratch / "gate.log").write_text(gate_log)
        return subprocess.CompletedProcess(argv, 0, "", "")
    return run


def _config(tmp_path):
    gold, gate, cells = [tmp_path / n for n in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input a, output y); wire u; assign y=a^u; endmodule\n")
    gate.write_text("module unit(input a, output y); assign y=~a; endmodule\n")
    cells.write_text("library(neutral) {}\n")
    return gate, {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
                  "LIB": {"typical": [str(cells)]}}


UNDRIVEN = "Warning: Wire unit.\\u is used but has no driver.\nFound and reported 1 problems.\n"
CLEAN = "Found and reported 0 problems.\n"


@pytest.mark.parametrize("gold_log,gate_log,expected", [
    (UNDRIVEN, CLEAN, "NOT_MEASURED"),
    (CLEAN, CLEAN, "PASS"),
    (UNDRIVEN, UNDRIVEN, "PASS")], ids=["gold_only_undriven", "fully_driven", "undriven_on_both_sides"])
def test_an_undriven_gold_read_the_gate_drives_is_not_a_pass(tmp_path, monkeypatch, gold_log, gate_log, expected):
    gate, config = _config(tmp_path)
    monkeypatch.setattr(Commands, "run", _fake_eqy(gold_log, gate_log))
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.EQY"] == expected, result
    assert str(tmp_path / "scratch/gold.log") in result["reports"]
    if expected == "PASS":
        assert result["metrics"]["unproved_equivalence"] == 0
    else:
        assert "unproved_equivalence" not in result["metrics"] and "\\u" in result["detail"]
    # Undriven on both sides is the same free value: PASS stands, and the row says so.
    assert ("Undriven on both sides" in result["detail"]) == (gate_log == UNDRIVEN)


def test_the_undriven_reader_names_each_bit_once_and_splits_by_the_gate(tmp_path):
    (tmp_path / "gold.log").write_text("Warning: Wire unit.\\u is used but has no driver.\n" * 2
                                       + "Warning: Wire unit.\\v [3] is used but has no driver.\n")
    (tmp_path / "gate.log").write_text("Warning: Wire unit.\\v [3] is used but has no driver.\n")
    gold_only, shared, logs = eqy_gold_undriven(tmp_path)
    assert gold_only == ["unit.\\u"] and shared == ["unit.\\v [3]"]
    assert logs == [tmp_path / "gold.log", tmp_path / "gate.log"]
    assert eqy_gold_undriven(tmp_path / "absent") == ([], [], [])


NATIVE = pytest.mark.skipif(not all(shutil.which(n) for n in ("yosys", "eqy")),
                            reason="Native Yosys and EQY are required")


@NATIVE
@pytest.mark.parametrize("gold_body,expected", [
    ("wire u;\nalways @(posedge clk) if(!rst_n) r<=0; else r<=a^u;", "NOT_MEASURED"),
    ("always @(posedge clk) if(!rst_n) r<=0; else r<=a^1'b1;", "PASS")],
    ids=["undriven_read_negative_control", "fully_driven_positive_control"])
def test_native_eqy_does_not_prove_a_cone_that_reads_an_undriven_gold_wire(tmp_path, gold_body, expected):
    # Reviewer's case (rev-eqy-keys item 2): gold reads undriven u, gate computes ~a. On main
    # EQY PASSes (u becomes a gold x, a don't-care); the fully driven twin is still PASS.
    reset_docs(tmp_path)
    synthesis = tmp_path / "steps/synthesis/yosys_synthesis"
    synthesis.mkdir(parents=True)
    gold, source, cells = [tmp_path / n for n in ("gold.v", "gate_source.v", "cells.lib")]
    gold.write_text("module unit(input clk,rst_n,a,output reg r);\n" + gold_body + "\nendmodule\n")
    source.write_text("module unit(input clk,rst_n,a,output reg r);\n"
                      "always @(posedge clk) if(!rst_n) r<=0; else r<=~a;\nendmodule\n")
    cells.write_text("library(neutral) {}\n")
    gate = synthesis / "unit.nl.v"
    built = subprocess.run(["yosys", "-p", f"read_verilog {source}\nsynth -top unit -flatten\n"
                            f"write_verilog -noattr -noexpr {gate}\n"], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(cells)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.EQY"] == expected, result
