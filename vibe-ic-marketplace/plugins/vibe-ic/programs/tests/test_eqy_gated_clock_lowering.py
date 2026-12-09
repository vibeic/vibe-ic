"""EQY must not compare gated or derived clocks as one global clock.

EQY's sat and sby strategies run `formalff -clk2ff`, which treats every flip-flop as clocked
by the single global clock without checking. A gated clock built from discrete cells (a latch
and an AND) carries no Liberty clock-gate attribute, so the adapter has to read the clock
structure of the prepared designs: a flip-flop wired to the wrong clock must fail, and a
single-clock design must keep the original script.
"""
import json
import re
import shutil
from pathlib import Path

import pytest

from flow_native_adapters import Commands
from flow_native_verification import (_clock_census, eqy, eqy_clock_structure, eqy_partitions,
                                      eqy_probe_scripts)

NEUTRAL = "library(neutral) {}\n"

GATED_GOLD = '''module unit(input clk, stop, en, d, output reg q, output reg busy);
 reg ce = 0;
 wire gclk = clk & ce;
 initial begin q = 0; busy = 0; end
 always @(*) if (!clk) ce = en | busy;
 always @(posedge gclk) q <= d;
 always @(posedge clk) busy <= ~stop;
endmodule
'''


def _config(tmp_path, gold):
    liberty = tmp_path / "cells.lib"
    liberty.write_text(NEUTRAL)
    return {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
            "LIB": {"typical": [str(liberty)]}}


def _run(tmp_path, gold_text, gate_text):
    gold, gate = tmp_path / "gold.v", tmp_path / "gate.v"
    gold.write_text(gold_text)
    gate.write_text(gate_text)
    directory = tmp_path / "step"
    directory.mkdir()
    result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)},
                 config=_config(tmp_path, gold))
    return result, directory


def _need_tools():
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")


@pytest.mark.parametrize("case", ["equivalent", "flop_on_gated_clock", "wrong_gate_enable"])
def test_discrete_clock_gate_is_compared_as_a_clock_gate(tmp_path, case):
    _need_tools()
    gate = GATED_GOLD
    if case == "flop_on_gated_clock":
        gate = gate.replace("always @(posedge clk) busy", "always @(posedge gclk) busy")
    elif case == "wrong_gate_enable":
        gate = gate.replace("ce = en | busy", "ce = en")
    result, directory = _run(tmp_path, GATED_GOLD, gate)
    step = result["native_steps"][0]
    assert step["clock_model"] in {"declockgate", "clk2fflogic"}, step
    script = (directory / "equivalence.eqy").read_text()
    assert "formalff -declockgate" in script
    status, count, detail, _ = eqy_partitions(directory / "scratch")
    if case == "equivalent":
        assert step["status"] == "PASS" and status == "PASS" and count == 0, (result, detail)
    else:
        assert step["status"] == "FAIL" and status == "FAIL" and count > 0, (result, detail)


def test_single_clock_design_keeps_the_original_script(tmp_path):
    _need_tools()
    text = ("module unit(input clk, rst, d, output reg q);\n initial q = 0;\n"
            " always @(posedge clk) if (rst) q <= 0; else q <= d;\nendmodule\n")
    result, directory = _run(tmp_path, text, text)
    step = result["native_steps"][0]
    assert step["clock_model"] == "async2sync" and step["status"] == "PASS", result
    script = (directory / "equivalence.eqy").read_text()
    assert "async2sync\n" in script
    assert "declockgate" not in script and "clk2fflogic" not in script


def test_probe_script_follows_the_eqy_preparation_of_each_side(tmp_path):
    from librelane_eqy import eqy_script
    (tmp_path / "gold.v").write_text("module unit(input a, output y); assign y=a; endmodule\n")
    script = eqy_script("unit", [tmp_path / "gold.v"], tmp_path / "gate.v", "cells.lib", synthesis={},
                        views=tmp_path / "views")
    reads, body = eqy_probe_scripts(script)
    assert any("read_verilog" in line and "gold.v" in line for line in reads["gold"])
    assert any("read_verilog" in line and "gate.v" in line for line in reads["gate"])
    assert not any("gate.v" in line for line in reads["gold"])
    for side in ("gold", "gate"):
        assert "prep -top unit -flatten" in body[side] and body[side][-1] == "memory"
        assert not any(line.startswith(("write_json", "async2sync", "setundef")) for line in body[side])
    assert "fsm_detect" in body["gold"] and "fsm_detect" not in body["gate"]


def _cell(kind, **connections):
    return {"type": kind, "parameters": {}, "connections": connections}


def test_clock_census_counts_nets_and_latches(tmp_path):
    design = {"modules": {"unit": {"cells": {
        "a": _cell("$dff", CLK=[2], D=[3], Q=[4]),
        "b": _cell("$_DFF_P_", C=[2], D=[3], Q=[5]),
        "c": _cell("$_DFF_N_", C=[7], D=[3], Q=[6]),
        "d": _cell("$adff", CLK=["1"], D=[3], Q=[8]),
        "e": _cell("$dlatch", EN=[9], D=[3], Q=[10]),
        "f": _cell("$ff", D=[3], Q=[11]),
        "g": {"type": "$mem_v2", "parameters": {"WR_CLK_ENABLE": "10", "RD_CLK_ENABLE": "0"},
              "connections": {"WR_CLK": [12, "0"], "RD_CLK": [13]}}}}}}
    path = tmp_path / "design.json"
    path.write_text(json.dumps(design))
    assert _clock_census(path) == (3, 1)


class _FakeYosys:
    """Writes the census files a probe script asks for; `stages` maps side to three (clocks, latches)."""

    def __init__(self, directory, stages, returncode=0):
        self.directory, self.stages, self.returncode = directory, stages, returncode
        self.records = []

    def run(self, argv, cwd=None):
        import subprocess
        script = Path(argv[-1])
        side = "gold" if "gold" in script.name else "gate"
        for stage, path in enumerate(re.findall(r'write_json "([^"]+)"', script.read_text())):
            clocks, latches = self.stages[side][stage]
            cells = {f"ff{index}": _cell("$dff", CLK=[10 + index], D=[1], Q=[2 + index])
                     for index in range(clocks)}
            cells.update({f"l{index}": _cell("$dlatch", EN=[40], D=[1], Q=[50 + index])
                          for index in range(latches)})
            Path(path).write_text(json.dumps({"modules": {"unit": {"cells": cells}}}))
        return subprocess.CompletedProcess(argv, self.returncode, "", "")


SCRIPT = ("[gold]\nread_verilog gold.v\n[gate]\nread_verilog gate.v\n[script]\nhierarchy -top unit\n"
          "proc\nprep -top unit -flatten\nmemory\nasync2sync\nsetundef -init -zero\n")


@pytest.mark.parametrize("stages,model", [
    (((1, 0), (1, 0), (0, 0)), "async2sync"),
    (((2, 1), (1, 0), (0, 0)), "declockgate"),
    (((2, 1), (2, 1), (0, 0)), "clk2fflogic"),
    (((1, 1), (1, 1), (0, 0)), "clk2fflogic"),
    (((2, 1), (2, 1), (1, 1)), "unresolved"),
])
def test_clock_model_is_chosen_from_what_the_preparation_leaves(tmp_path, stages, model):
    gate = ((1, 0), (1, 0), (0, 0)) if model == "async2sync" else stages
    commands = _FakeYosys(tmp_path, {"gold": ((1, 0), (1, 0), (0, 0)), "gate": gate})
    chosen, detail, reports = eqy_clock_structure(tmp_path, SCRIPT, commands)
    assert chosen == model, detail
    assert (detail == "") == (model == "async2sync")
    assert (tmp_path / "clock_probe_gold.ys") in reports


def test_one_side_with_a_gated_clock_lowers_both(tmp_path):
    commands = _FakeYosys(tmp_path, {"gold": ((1, 0), (1, 0), (0, 0)), "gate": ((2, 1), (1, 0), (0, 0))})
    assert eqy_clock_structure(tmp_path, SCRIPT, commands)[0] == "declockgate"


def test_unpreparable_side_is_unresolved(tmp_path):
    commands = _FakeYosys(tmp_path, {"gold": ((1, 0),) * 3, "gate": ((1, 0),) * 3}, returncode=1)
    commands.run = lambda argv, cwd=None: __import__("subprocess").CompletedProcess(argv, 1, "", "")
    model, detail, _ = eqy_clock_structure(tmp_path, SCRIPT, commands)
    assert model == "unresolved" and "could not be read" in detail


def test_unavailable_yosys_leaves_the_script_unchanged(tmp_path):
    commands = Commands(tmp_path)
    commands.run = lambda argv, cwd=None: None
    assert eqy_clock_structure(tmp_path, SCRIPT, commands) == (None, "", [tmp_path / "clock_probe_gold.ys"])


def test_unresolved_clocks_are_not_measured(tmp_path, monkeypatch):
    pytest.importorskip("libparse")
    import flow_native_verification as module
    gold, gate = tmp_path / "gold.v", tmp_path / "gate.v"
    gold.write_text("module unit(input a, output y); assign y=a; endmodule\n")
    gate.write_text(gold.read_text())
    commands = Commands(tmp_path)
    monkeypatch.setattr(module, "eqy_clock_structure",
                        lambda directory, script, commands: ("unresolved", "latch left", []))
    ran = []
    monkeypatch.setattr(commands, "run", lambda argv, cwd=None: ran.append(argv))
    result = eqy(tmp_path, tmp_path, {}, commands, state={"nl": str(gate)}, config=_config(tmp_path, gold))
    step = result["native_steps"][0]
    assert step["status"] == "NOT_MEASURED" and step["clock_model"] == "unresolved"
    assert result["metrics"] == {} and "latch left" in result["detail"]
    assert ran == []
