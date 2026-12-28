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


@pytest.mark.parametrize("ports", ["clk, rst, not rst_n", "clk, not rst_n, rst",
                                   "clk, rst, not `rst_n`"])
def test_local_exclusion(ports):
    text = f"Inputs {ports}. Outputs q. Use a synchronous active-high reset."
    assert set(declared_record_names(text)) == {"clk", "rst", "q"}
    assert extract_reset(text) == {"name": "rst", "polarity": "active_high"}
    assert emit(SERIES.replace("clk, rst", ports), "Synchronous active-high reset.")
