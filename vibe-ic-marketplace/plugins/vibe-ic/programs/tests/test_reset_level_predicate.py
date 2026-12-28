"""A voltage outside reset does not establish assertion polarity."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _specrtl_common import reset_traits
from phase1_port_extract import extract_reset
from record_prompt_context_bridge import declared_record_names
from test_reset_mode_and_scope import SERIES, emit


@pytest.mark.parametrize("subject", ["It is", "Its level is", "rst is", "Reset signal is"])
@pytest.mark.parametrize("level", ["low", "high"])
@pytest.mark.parametrize("tail", ["when deasserted", "when inactive", "after reset release",
                                  "in normal operation and high during reset",
                                  "when asserted only in test mode"])
def test_unknown_level(subject, level, tail):
    text = f"Use a synchronous reset. {subject} {level} {tail}."
    assert reset_traits(text, "rst", default_high=True) == (False, None)
    assert emit(SERIES, text) is None


@pytest.mark.parametrize("tail", ["", " when asserted", " during reset", " to reset"])
@pytest.mark.parametrize("subject", ["It is", "rst is"])
@pytest.mark.parametrize("level", ["low", "high"])
def test_assertion_level(subject, level, tail):
    text = f"Use a synchronous reset. {subject} {level}{tail}."
    assert reset_traits(text, "rst") == (False, level == "high")
    assert emit(SERIES, text) == emit(SERIES, f"Synchronous active-{level} reset.")


@pytest.mark.parametrize("lead", ["When deasserted,", "During normal operation,", "After reset release,",
                                  "The output keeps counting when", "Do not clear the output when",
                                  "The design exits reset when", "Keep the circuit out of reset when",
                                  "When deasserted,\n", "The output is not reset when", "Release reset when", "Never reset when", "The reset ends when", "Reset stops when", "The reset clears when", "A high on rst asserts reset. It clears when", "Release reset\nwhen", "The logic only resets out when"])
@pytest.mark.parametrize("subject", ["rst must be", "reset is", "it is"])
@pytest.mark.parametrize("level", ["low", "high"])
def test_condition_before_the_level(lead, subject, level):
    if subject == "it is" and lead.endswith("when"):
        pytest.skip("the pronoun names the output")
    text = f"Use a synchronous reset. {lead} {subject} {level}."
    assert reset_traits(text, "rst", default_high=True) == (False, None)
    assert emit(SERIES, text) is None


@pytest.mark.parametrize("lead", ["", "The ", "- ", "Clear the output when ", "The counter resets if ",
                                  "The output is set to 0 while "])
@pytest.mark.parametrize("level", ["low", "high"])
def test_action_before_the_level(lead, level):
    assert reset_traits(f"Synchronous reset.\n{lead}rst is {level}.", "rst") == (False, level == "high")


@pytest.mark.parametrize("ports", ["clk, rst, not rst_n", "clk, not rst_n, rst",
                                   "clk, rst, not `rst_n`"])
def test_local_exclusion(ports):
    text = f"Inputs {ports}. Outputs q. Use a synchronous active-high reset."
    assert set(declared_record_names(text)) == {"clk", "rst", "q"}
    assert extract_reset(text) == {"name": "rst", "polarity": "active_high"}
    assert emit(SERIES.replace("clk, rst", ports), "Synchronous active-high reset.")
