"""Independent temporal waveform owner: explicit four-state X versus unspecified."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _path_layout as pl
import design_one_shot_runner as runner
import sequential_waveform_synth as waveform


SOURCE = """Module name: waveform_unit
 - input clk
 - input stimulus
 - output held
 - output sampled
Implement the clocked storage outputs shown in the waveform.
time clk stimulus held sampled
0ns 1 0 0 x
2ns 1 1 1 x
4ns 0 0 1 1
6ns 0 1 1 1
8ns 1 0 0 1
10ns 1 1 1 1
12ns 0 0 1 1
14ns 1 0 0 1
16ns 0 1 0 0
"""


@pytest.fixture(autouse=True)
def restore_contract():
    before = pl._RTL_INPUT
    yield
    pl._RTL_INPUT = before


def generate(tmp_path, clause, source=SOURCE):
    root = tmp_path / "project"
    f = root / "input" / "phase1_prompt.md"
    f.parent.mkdir(parents=True)
    text = source + "\n" + clause + "\n"
    f.write_text(text)
    pl.select_rtl_input(root, "original", "1", "1")
    result = runner.step_rtl_gen(root, "unknown")
    rtl = pl.rtl_dir(root) / "waveform_unit.sv"
    return result, rtl, waveform.synth(text, "waveform_unit")


@pytest.mark.parametrize("clause", [
    "sampled must remain unknown before the first falling edge of clk.",
    "In this waveform, X denotes an unknown logic value.",
    "X means unknown.",
])
def test_real_waveform_owner_keeps_explicit_preedge_unknown(tmp_path, clause):
    result, rtl, raw = generate(tmp_path, clause)
    assert raw is not None
    assert result.status == "PASS"
    assert result.extras["deterministic_generator"] == "sequential_waveform_multibit"
    assert result.extras["startup_defaults"] == []
    row, = result.extras["startup_explicit_unknown"]
    assert row["register"] == "sampled" and row["value"] == "unknown"
    assert row["clock"] == "clk" and row["edge"] == "negedge"
    assert row["waveform_pretrigger_observations"] == 2
    assert rtl.read_text() == raw
    assert "initial held = 1'b0;" in raw
    assert "initial sampled" not in raw and "sampled = 0;" not in raw


@pytest.mark.parametrize("clause", [
    "",
    "X means don't-care.",
    "stimulus may be unknown before the first falling edge of clk.",
])
def test_bare_or_unrelated_x_does_not_invent_unknown_startup(tmp_path, clause):
    result, rtl, raw = generate(tmp_path, clause)
    assert raw is not None and result.status == "PASS"
    assert result.extras["deterministic_generator"] == "sequential_waveform_multibit"
    assert "startup_explicit_unknown" not in result.extras
    assert result.extras["startup_defaults"] == [
        {"register":"sampled","value":0,"mechanism":"initial","source":"zero"}]
    assert "sampled = 0;" in rtl.read_text() and "initial held = 1'b0;" in rtl.read_text()


@pytest.mark.parametrize("clause", [
    "sampled must remain unknown before the first falling edge of clk. sampled powers on as zero.",
    "sampled is unknown before the first rising edge of clk.",
    "sampled is unknown on power-on.",
    "sampled must remain unknown before the first falling edge of another_clock.",
    "held must remain unknown before the first rising edge of clk.",
    "X means unknown. X means don't-care.",
    "X means unknown. X means don't-care unless stated otherwise.",
    "In this waveform X represents don't-care for sampled.",
    "X may mean unknown or don't-care.",
    "X means unknown or don't-care.",
    "Unknown or don't-care is represented by X.",
    "X means unknown?",
    "If X means unknown, request clarification.",
    "sampled must remain unknown before the first falling edge of clk. In this waveform X represents don't-care for sampled.",
    "sampled must remain unknown before the first falling edge of clk. sampled is unspecified.",
    "sampled must remain unknown before the first clock edge of clk.",
    "X means don't-care. sampled must remain unknown before the first falling edge of clk.",
])
def test_unproved_or_conflicting_waveform_source_defers_without_zero(tmp_path, clause):
    result, rtl, raw = generate(tmp_path, clause)
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not rtl.exists()


@pytest.mark.parametrize(("clause","source"), [
    ("sampled must remain unknown before the first falling edge of clk.",
     SOURCE.replace("0ns 1 0 0 x", "0ns 1 0 0 0")),
    ("sampled must remain unknown before the first falling edge of clk.",
     SOURCE.replace("2ns 1 1 1 x", "2ns 1 1 1 z")),
    ("In this waveform, X denotes an unknown logic value.",
     SOURCE.replace("6ns 0 1 1 1", "6ns 0 1 1 x")),
])
def test_table_conflicting_unknown_or_high_impedance_defers(tmp_path, clause, source):
    result, rtl, raw = generate(tmp_path, clause, source)
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not rtl.exists()


def test_concrete_table_powerup_value_is_unchanged(tmp_path):
    source=SOURCE.replace("0ns 1 0 0 x","0ns 1 0 0 1").replace("2ns 1 1 1 x","2ns 1 1 1 1")
    result, rtl, raw=generate(tmp_path, "", source)
    assert raw is not None and result.status=="PASS"
    assert result.extras["deterministic_generator"]=="sequential_waveform_multibit"
    assert "startup_explicit_unknown" not in result.extras
    assert result.extras["startup_defaults"]==[]
    assert rtl.read_text()==raw and "initial sampled = 1'b1;" in raw
