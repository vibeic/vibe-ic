import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flow_native_adapters import Commands, _clock_model  # noqa: E402

HEAD = "module unit(input clk, input clk2, input en, input a, input b, input d, output reg q);\n"
# name: (body, expected single-clock, condition that decides)
DESIGNS = {
    "single_clock": ("always @(posedge clk) q <= d;\n"
                     "always @(posedge clk) holds: assert (q == q);\n", True, "every flip-flop"),
    "two_clocks": ("reg r; always @(posedge clk) q <= d;\nalways @(posedge clk2) r <= q;\n", False, "condition 1"),
    "mixed_edges": ("reg r; always @(posedge clk) q <= d;\nalways @(negedge clk) r <= q;\n", False, "condition 1"),
    "async_reset": ("always @(posedge clk or negedge en) if (!en) q <= 0; else q <= d;\n", False, "condition 2"),
    "latch": ("reg l; always @* if (en) l = d;\nalways @(posedge clk) q <= l;\n", False, "condition 2"),
    "memory": ("reg [1:0] m [0:3]; always @(posedge clk) begin m[{a,b}] <= {d,d}; q <= m[{b,a}][0]; end\n",
               False, "condition 2"),
    "global_clock_step_count": ("reg [3:0] n = 0; always @($global_clock) n <= n + 1;\n"
                                "always @(posedge clk) q <= d;\n"
                                "always @(posedge clk) if (n < 4) assume (!d);\n", False, "condition 2"),
    "clock_read_as_data": ("always @(posedge clk) q <= d;\n"
                           "always @(posedge clk) clock_low: assert (!clk);\n", False, "condition 3"),
    "assumption_on_clock": ("always @(posedge clk) q <= d;\nalways @* assume (clk == en);\n", False, "condition 3"),
    "property_on_other_event": ("always @(posedge clk) q <= d;\n"
                                "always @(posedge en) other_event: assert (q == d);\n", False, "condition 4"),
    "generated_clock": ("wire g = a & b; always @(posedge g) q <= d;\n", False, "condition 6"),
}


@pytest.mark.parametrize("name", sorted(DESIGNS))
def test_clock_model_follows_the_netlist(tmp_path, name):
    if not (shutil.which("sby") and shutil.which("yosys")):
        pytest.skip("Native formal tools are required")
    body, expected, condition = DESIGNS[name]
    (tmp_path / "unit.sv").write_text(HEAD + body + "endmodule\n")
    deck = tmp_path / "unit.sby"
    deck.write_text("[tasks]\nprove\n\n[options]\nprove: mode prove\nmulticlock on\n\n[engines]\nabc pdr\n\n"
                    "[script]\nread_verilog -formal -sv unit.sv\nhierarchy -top unit\nproc\nflatten\nprep -top unit\n\n"
                    "[files]\nunit.sv\n")
    single, reason = _clock_model(Commands(tmp_path), deck, tmp_path, "prove", tmp_path / "model")
    assert single is expected, reason
    assert condition in reason, reason


def _flop(polarity, clock=2):
    return {"type": "$dff", "parameters": {"CLK_POLARITY": polarity, "WIDTH": "1"},
            "port_directions": {"CLK": "input", "D": "input", "Q": "output"},
            "connections": {"CLK": [clock], "D": [3], "Q": [4 + len(str(polarity))]}}


@pytest.mark.parametrize("spellings,expected", [
    (("1", "00000000000000000000000000000001"), True),   # the same edge, two parameter widths
    (("1", "0"), False),                                  # a real positive and negative edge
    ((1, "00000000000000000000000000000001"), True),
])
def test_the_same_clock_edge_in_two_parameter_spellings_is_one_edge(spellings, expected):
    from flow_native_adapters import clock_model_of_netlist
    cells = {f"f{index}": _flop(value) for index, value in enumerate(spellings)}
    single, reason = clock_model_of_netlist({"unit": {"cells": cells}})
    assert single is expected, reason
    if not expected:
        assert "condition 1" in reason


@pytest.mark.parametrize("kind", ["$ff", "$_FF_"])
@pytest.mark.parametrize("clocked", [False, True])
def test_global_clock_cells_always_keep_multiclock(kind, clocked):
    from flow_native_adapters import clock_model_of_netlist

    cells = {"global": {"type": kind, "parameters": {},
                        "port_directions": {"D": "input", "Q": "output"},
                        "connections": {"D": [3], "Q": [4]}}}
    if clocked:
        cells["clocked"] = _flop(1)
    single, reason = clock_model_of_netlist({"unit": {"cells": cells}})
    assert single is False, reason
    assert "condition 2" in reason and kind in reason


@pytest.mark.parametrize("kind", ["$ff", "$_FF_"])
@pytest.mark.parametrize("mutant", [False, True])
def test_native_global_clock_state_does_not_become_a_vacuous_proof(tmp_path, kind, mutant):
    if not (shutil.which("sby") and shutil.which("yosys")):
        pytest.skip("Native formal tools are required")
    from flow_native_adapters import formal

    next_high = "1'b0" if mutant else "n[0]"
    if kind == "$_FF_":
        cells = (r"\$_FF_ f0(.D(n[1]),.Q(n[0]));" + "\n"
                 + rf"\$_FF_ f1(.D({next_high}),.Q(n[1]));")
    else:
        cells = rf"\$ff #(.WIDTH(2)) ff(.D({{{next_high}, n[1]}}),.Q(n));"
    (tmp_path / "unit.sv").write_text(
        "module unit(input clk);\n(* init=2'b01 *) wire [1:0] n; reg q=0;\n"
        + cells + "\nalways @(posedge clk) q <= 1;\n"
        "always @* begin assume (!q); one_hot: assert(n[0] != n[1]); end\nendmodule\n")
    deck = tmp_path / "unit.sby"
    deck.write_text(
        "[tasks]\nprove\n[options]\nmode prove\ndepth 8\ntimeout 60\nmulticlock on\n"
        "[engines]\nabc pdr\n[script]\nread_verilog -formal -sv -icells unit.sv\n"
        "hierarchy -top unit\nproc\nflatten\nprep -top unit\n[files]\nunit.sv\n")
    output = tmp_path / "native"
    output.mkdir()
    commands = Commands(output)
    single, reason = _clock_model(commands, deck, tmp_path, "prove", output / "probe")
    result = formal(tmp_path, output, {"top": "unit", "properties": [str(deck)]}, commands)
    statuses = [step["status"] for step in result["native_steps"]
                if step["name"] == "SymbiYosys.prove"]
    assert statuses == ["FAIL" if mutant else "PASS"], result
    assert single is False, reason
    assert "condition 2" in reason and kind in reason
