"""Source-declared unknown startup must outrank the zero-default convention."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _path_layout as pl
import design_one_shot_runner as runner


@pytest.fixture(autouse=True)
def restore_contract():
    before = pl._RTL_INPUT
    yield
    pl._RTL_INPUT = before


def generate(tmp_path, clause, reset=False):
    root = tmp_path / "project"
    prompt = root / "input" / "phase1_prompt.md"
    prompt.parent.mkdir(parents=True)
    ports = " - input clk\n - input [4:0] d\n - output [4:0] q\n"
    if reset:
        ports += " - input reset\n"
    base = "A D flip-flop samples d on the positive edge of clk."
    base += " A synchronous active-high reset resets to 7." if reset else " There is no reset."
    prompt.write_text("Module name: buffer_unit\n" + ports + base + "\n" + clause)
    pl.select_rtl_input(root, "original", "1", "1")
    result = runner.step_rtl_gen(root, "unknown")
    rtl = pl.rtl_dir(root) / "buffer_unit.sv"
    return result, rtl


@pytest.mark.parametrize("clause", [
    "q must remain unknown before the first rising edge of clk.",
    "q is unknown until the first positive clock edge.",
    "The output `q` shall be X until the first clock edge.",
    "Before the first rising edge of clk, q is unknown.",
    "q is unknown prior to the first rising edge of clk.",
    "q must remain unknown before the first rising edge clk.",
])
def test_explicit_named_unknown_startup_keeps_owned_dff_uninitialized(tmp_path, clause):
    result, rtl = generate(tmp_path, clause)
    assert result.status == "PASS"
    assert result.extras["deterministic_generator"] == "dff_edge"
    assert result.extras["startup_defaults"] == []
    evidence, = result.extras["startup_explicit_unknown"]
    assert evidence["register"] == "q" and evidence["value"] == "unknown"
    assert evidence["clock"] == "clk" and evidence["edge"] == "posedge"
    assert "initial" not in rtl.read_text() and "q <= d;" in rtl.read_text()


@pytest.mark.parametrize("clause", [
    "",
    "The input d may be unknown before the first rising edge of clk.",
    "d is unknown until the first positive clock edge.",
    "q must not remain unknown before the first rising edge of clk.",
    "If q is unknown until the first positive clock edge, signal a diagnostic.",
    "Q is unknown until the first positive clock edge.",
    "q may be unknown until the first positive clock edge.",
    "q is unknown until the first positive clock edge?",
    "q may be unknown on power-on.",
    "If q is unknown on power-on, signal a diagnostic.",
    "d powers on as unknown.",
    "q is don't-care before the first rising edge of clk.",
])
def test_no_qualified_contrary_output_intent_keeps_existing_default(tmp_path, clause):
    result, rtl = generate(tmp_path, clause)
    assert result.status == "PASS"
    assert result.extras["startup_defaults"] == [
        {"register": "q", "value": 0, "mechanism": "initial", "source": "zero"}]
    assert "q = 0;" in rtl.read_text()


def test_known_explicit_startup_keeps_existing_author_path(tmp_path):
    result, rtl = generate(tmp_path, "At startup q starts at 5.")
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not rtl.exists()


def test_reset_value_not_overridden_by_unknown_before_reset(tmp_path):
    result, rtl = generate(tmp_path, "q is unknown before the first rising edge of clk.", reset=True)
    assert result.status == "PASS"
    assert not result.extras.get("startup_defaults")
    text = rtl.read_text()
    assert "initial" not in text and "5'h7" in text


@pytest.mark.parametrize("clause", [
    "q is unknown before the first rising edge of clk. At startup q starts at 5.",
    "q is unknown before the first rising edge of clk. q must be zero before the first rising edge of clk.",
    "q is unknown before the first falling edge of clk.",
    "q is unknown before the first rising edge of another_clock.",
    "q is unknown before the first rising edge of clk. q is zero at time zero.",
    "q is unknown before the first rising edge of clk. q must be zero prior to the first rising edge.",
    "q is unknown before the first rising edge of clk. Upon power-on, q must be zero.",
    "q is unknown before the first rising edge of clk. q must always be zero whenever clk is low.",
    "q must remain unknown before the first asserted enable event.",
    "q must remain unknown prior to the first rising transition of clk.",
    "q is unknown before the first rising edge of clk; q powers on as zero.",
    "q is unknown on power-on.",
    "q powers on as unknown.",
    "q begins as X.",
    "q must start unknown.",
    "q is initially unknown.",
    "Initially, q is unknown.",
    "q is unknown before first rising edge clk. q begins as zero.",
])
def test_contradiction_or_unowned_trigger_defers_without_default(tmp_path, clause):
    result, rtl = generate(tmp_path, clause)
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not rtl.exists()


def test_multiple_outputs_refuse_unproven_startup_ownership(tmp_path):
    root=tmp_path/"project"
    prompt=root/"input"/"phase1_prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("Module name: buffer_unit\n - input clk\n - input [4:0] d\n"
                      " - output [4:0] q\n - output [4:0] other\n"
                      "A D flip-flop samples d on the positive edge of clk. There is no reset. "
                      "q is unknown before the first rising edge of clk.")
    pl.select_rtl_input(root,"original","1","1")
    result=runner.step_rtl_gen(root,"unknown")
    assert result.status=="PASS_WITH_WAIVERS"
    assert not list(pl.rtl_dir(root).glob("*.sv"))


def test_owned_exclusion_does_not_suppress_other_register_defaults(tmp_path):
    from rtl_hygiene_lint import autofix_uninit_registered_output
    path = tmp_path / "two.sv"
    path.write_text("module two(input clk, input d, output reg q, output reg r);\n"
                    "always @(posedge clk) begin q<=d; r<=d; end\nendmodule\n")
    _, defaults = autofix_uninit_registered_output(path, preserve_uninitialized={"q"})
    assert defaults == ["r"]
    assert "r = 0;" in path.read_text() and "q = 0;" not in path.read_text()
