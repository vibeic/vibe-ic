"""A combinational name is not a cut point: the registers and the ports are.

EQY cuts every name both sides kept. A name inside a cone then becomes a free
input whose value contradicts the inputs it is computed from, and an equivalent
netlist is reported as different. The same happens to an output port that is
also read inside, and a register that synthesis merged into its duplicate
leaves the reference with a register that has no partner.
"""
import json
import shutil

import pytest

from flow_native_adapters import Commands
from flow_native_verification import eqy, eqy_partitions
from librelane_eqy import register_correspondence, register_cut_script

# is_short is a name inside the cone and an output; copy_q duplicates word_q without a reset.
GOLD = """module unit(input clk, rst_n, load, input [3:0] d, output is_short, output reg [3:0] y);
 reg [3:0] word_q, copy_q; reg fixed_q;
 wire [1:0] kind = word_q[1:0];
 assign is_short = kind != 2'b11;
 always @(posedge clk) if (load) begin word_q <= d; copy_q <= d; end
 always @(posedge clk or negedge rst_n) if (!rst_n) fixed_q <= 0; else fixed_q <= fixed_q & load;
 always @(posedge clk or negedge rst_n)
  if (!rst_n) y <= 0; else y <= is_short ? {copy_q[3:2], kind} : {4{fixed_q}} | {copy_q[2], kind, 1'b1};
endmodule
"""
# With kind == 3 the second arm is {copy_q[2], 3'b111}; the netlist kept is_short and used that fact.
GATE = """module unit(input clk, rst_n, load, input [3:0] d, output is_short, output reg [3:0] y);
 reg [3:0] word_q; wire [1:0] kind = word_q[1:0];
 assign is_short = ~(word_q[0] & word_q[1]);
 always @(posedge clk) if (load) word_q <= d;
 always @(posedge clk or negedge rst_n)
  if (!rst_n) y <= 0; else y <= {is_short ? word_q[3] : word_q[2], is_short ? word_q[2] : 1'b1, 1'b1 & word_q[1], word_q[0]};
endmodule
"""


def _run(tmp_path, gate_text):
    if not (shutil.which("eqy") and shutil.which("yosys")):
        pytest.skip("Native EQY and Yosys are required")
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text(GOLD)
    gate.write_text(gate_text)
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}}
    directory = tmp_path / "step"
    directory.mkdir()
    return eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(gate)}, config=config), directory


def test_equivalent_netlist_with_a_name_inside_the_cone_is_proven(tmp_path):
    result, directory = _run(tmp_path, GATE)
    assert result["native_steps"][0]["status"] == "PASS", result["detail"]
    assert result["exit_code"] == result["native_steps"][0]["exit_code"] == 0
    assert eqy_partitions(directory / "scratch")[:2] == ("PASS", 0)


def test_the_register_cut_compares_every_output_and_register_function(tmp_path):
    result, directory = _run(tmp_path, GATE)
    assert eqy_partitions(directory / "scratch-name-cuts")[0] == "FAIL"
    assert "option aigsmt none" not in (directory / "equivalence.eqy").read_text()
    assert "Register cut: 8 register bit(s) matched" in result["detail"], result["detail"]
    parts = [json.loads(path.read_text())["partition"]["outbits"]
             for path in (directory / "scratch/partitions").glob("*.json")]
    compared = [name for part in parts for name in part]
    assert len(compared) == len(set(compared)) and len(parts) > 4
    assert {"is_short", *(f"y[{index}]" for index in range(4))} <= set(compared)
    # Next value and clock of all eight registers, reset and reset value of the four that have one.
    assert [sum(name.endswith(kind) for name in compared) for kind in (".d", ".c", ".r", ".v")] == [8, 8, 4, 4]


@pytest.mark.parametrize("old,new", [
    ("word_q[0] & word_q[1]", "word_q[0] | word_q[1]"),
    ("is_short ? word_q[3]", "is_short ? word_q[2]"),
    ("if (load) word_q", "word_q"),
    ("always @(posedge clk) if (load)", "always @(negedge clk) if (load)"),
    ("if (!rst_n) y <= 0", "if (!rst_n) y <= 1"),
    ("negedge rst_n)\n  if (!rst_n)", "posedge rst_n)\n  if (rst_n)"),
])
def test_a_changed_netlist_still_fails(tmp_path, old, new):
    assert old in GATE
    result, directory = _run(tmp_path, GATE.replace(old, new))
    # The register cut itself has to see the change, whatever the later refinement reports.
    assert eqy_partitions(directory / "scratch-register-cuts")[0] == "FAIL"
    assert result["native_steps"][0]["status"] in {"FAIL", "NOT_MEASURED"}, result
    if old != "always @(posedge clk) if (load)":
        assert result["native_steps"][0]["status"] == "FAIL", result


def _module(registers, nets, ports=()):
    return {"ports": {name: {} for name in ports}, "netnames": {name: {"bits": bits} for name, bits in nets.items()},
            "cells": {f"r{bit}": {"type": "$_DFF_P_", "connections": {"Q": [bit]}} for bit in registers}}


def test_registers_are_paired_once_and_the_rest_is_named():
    gold = _module([2, 3, 4], {"a": [2, 3], "alias": [3], "b": [4]})
    gate = _module([7, 8, 9], {"a": [7, 9], "alias": [8], "own": [9]})
    matched, gate_only, gold_only = register_correspondence(gold, gate)
    assert matched[0] == "a[0]" and len(matched) == 2
    assert len(gate_only) == 1 and gold_only == ["b"]


def test_a_two_edge_clock_model_keeps_its_own_script(tmp_path):
    source = "[script]\nformalff -declockgate\nopt_clean\nclk2fflogic\n[match *]\n[strategy sat]\nuse sat\n"
    assert register_cut_script(source, "unit", [("y", 1)], tmp_path / "registers.sel") == ""


def test_register_cut_cannot_discard_a_different_power_on_value(tmp_path, monkeypatch):
    # The two outputs differ before the first active edge.
    design = """module unit(input clk, a, d, output y);
      reg q = 1'b0;
      always @(posedge clk) q <= d;
      assign y = q ^ a;
    endmodule
    """
    monkeypatch.setitem(globals(), "GOLD", design)
    result, directory = _run(tmp_path, design.replace("1'b0", "1'b1"))
    assert result["native_steps"][0]["status"] != "PASS", result["detail"]


def test_flattened_output_keeps_its_register_proof(tmp_path, monkeypatch):
    def flattened(text):
        return text.replace("is_short", r"\wrapper.is_short ")

    monkeypatch.setitem(globals(), "GOLD", flattened(GOLD))
    result, directory = _run(tmp_path, flattened(GATE))
    assert "Register cut: 8 register bit(s) matched" in result["detail"], result["detail"]
    assert eqy_partitions(directory / "scratch")[:2] == ("PASS", 0)
    assert any("wrapper.is_short" in json.loads(path.read_text())["partition"]["outbits"]
               for path in (directory / "scratch/partitions").glob("*.json"))


def test_booth_comparison_covers_the_product_and_detects_a_changed_bit(tmp_path, monkeypatch):
    import librelane_eqy as adapter
    if not shutil.which("yosys") or not shutil.which("cc"):
        pytest.skip("Yosys and C compiler required")
    shape = (6, 6, 12, 1)
    assert adapter.prove_booth(tmp_path, Commands(tmp_path), shape)
    original = adapter.booth_script
    # Mutate the Verilog expression so the low bit differs for every input.
    def flipped(dims):
        script = original(dims)
        gate = script.split("copy gold gate")[0].replace("module gold", "module gate")
        return script.replace("copy gold gate", gate.replace("a * b;", "(a * b) ^ 1'b1;"))

    monkeypatch.setattr(adapter, "booth_script", flipped)
    changed = tmp_path / "changed"
    changed.mkdir()
    commands = Commands(changed)
    assert not adapter.prove_booth(changed, commands, shape)
    assert (changed / "command_3.log").is_file(), [
        log.read_text()[-400:] for log in sorted(changed.glob("command_*.log"))]
    assert "Product mismatch" in (changed / "command_3.log").read_text()
