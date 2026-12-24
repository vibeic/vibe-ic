"""Internal rollover clearing is distinct from a reset interface."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spec_coverage_check as cov

@pytest.mark.parametrize("text", [
    "When accumulator reaches its terminal value, the accumulator is reset to 0.",
    "When the count reaches (limit - 1), the count is reset to 0 and output toggles.",
    "Once index reaches 7, index is reset to zero.",
])
def test_explicit_self_rollover_not_external_reset(text):
    assert not cov._has_reset(text)

@pytest.mark.parametrize("text", [
    "When reset is asserted, the counter is reset to zero.",
    "When count reaches 9, count is reset to 0. An external reset signal clears output.",
    "When count reaches 9, a reset is asserted.",
    "On reset the counter clears to zero.",
    "An active-low reset clears the register.",
    "When counter reaches 9, counter is reset to 0 when reset is high.",
])
def test_actual_or_ambiguous_reset_requirement_not_dropped(text):
    assert cov._has_reset(text)


ROLLOVER = "When count reaches 9, count is reset to 0."


def test_rollover_alone_lists_no_reset():
    assert not [i for i in cov.extract_checklist(ROLLOVER) if i.kind == "reset"]


@pytest.mark.parametrize("text", [
    "The module has input rst_n. rst_n is active low and asynchronous. " + ROLLOVER,
    "The arst_n input clears all registers. " + ROLLOVER,
    "init_n is active low and asynchronous. " + ROLLOVER,
    "When count reaches 9 or rst_n is low, count is reset to 0.",
    "When count reaches 9 or areset is high, count is reset to 0.",
    "When count reaches 9 or the button is pressed, count is reset to 0.",
])
def test_design_with_a_reset_port_keeps_its_reset_item(text):
    assert [i for i in cov.extract_checklist(text) if i.kind == "reset"]


def test_reset_port_named_only_in_the_initial_state_clause_counts():
    assert not cov._has_reset(ROLLOVER)
    assert cov._has_reset(ROLLOVER, "rst_n is low before operation. " + ROLLOVER)
