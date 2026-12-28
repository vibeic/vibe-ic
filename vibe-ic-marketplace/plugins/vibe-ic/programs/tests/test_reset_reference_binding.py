"""Bind cross-sentence reset facts and interface names before emitting RTL."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _specrtl_common import reset_traits
from test_reset_mode_and_scope import SERIES, SORTER, ENCODER, DIE, emit


@pytest.mark.parametrize("separator", [". ", "; ", ".\n", "\n"])
@pytest.mark.parametrize("subject", ["It is", "Its polarity must be", "The signal is",
                                     "Polarity:", "The level is", "Its level shall be"])
def test_reset_reference(subject, separator):
    text = "Use a synchronous reset" + separator + subject + " active-low."
    assert reset_traits(text, "rst", default_high=True) == (False, False)
    rtl = emit(SERIES, text)
    assert rtl and "if (!rst)" in rtl


@pytest.mark.parametrize("body", [SERIES, SORTER, ENCODER, DIE])
def test_timing_reference(body):
    supported = "synchronous" if body == SERIES else "asynchronous"
    opposite = "asynchronous" if body == SERIES else "synchronous"
    text = "Use an active-low reset. Its timing must be "
    assert emit(body, text + supported + ".")
    assert emit(body, text + opposite + ".") is None


@pytest.mark.parametrize("body", [SERIES, SORTER, ENCODER, DIE])
@pytest.mark.parametrize("unplaced", ["Unclear whether active-low.", "Possibly asynchronous.",
                                     "Active-high.", "Synchronous.", "It is active-low."])
def test_unplaced_claim_blocks_defaults(body, unplaced):
    assert emit(body, unplaced) is None


@pytest.mark.parametrize("text,expected", [
    ("Use a synchronous reset. Enable is asserted separately. It is active-low.", (False, True)),
    ("Use a synchronous reset. The status signal is optional. Its level is active-low.", (False, True)),
    ("Enable is active-low. Reset is synchronous. It is active-high.", (False, True)),
    ("Enable is active-high. Reset is synchronous. It is active-low.", (False, False)),
    ("Use an active-high reset. It is active-low.", (None, None)),
    ("Use a synchronous reset. It is asynchronous.", (None, True)),
    ("Use a reset. It is active-low. Its mode is synchronous.", (False, False)),
    ("Reset is synchronous. It is not active-low.", (False, None)),
    ("Use a synchronous reset. No decision about active-low.", (False, None)),
    ("Reset is active-high. Unassigned active-low.", (None, True)),
])
def test_subject_and_unknowns(text, expected):
    assert reset_traits(text, "rst", default_high=True) == expected


@pytest.mark.parametrize("body,aliases", [
    (SERIES, "rst_n reset_n clock fibonacci_out ovf"),
    (SORTER, "rst_n reset_n clock data_in data_out"),
    (ENCODER, "rst_n reset_n clock din encoded_bit3"),
    (DIE, "rst_n reset_n clock btn roll result"),
])
@pytest.mark.parametrize("exclusion", ["Do not use {}.", "{} is not a port."])
def test_excluded_aliases(body, aliases, exclusion):
    clean = emit(body, "Active-high reset.")
    assert clean
    for alias in aliases.split():
        excluded = exclusion.format(alias)
        assert emit(body, "Active-high reset. " + excluded) == clean
        assert emit(excluded + " " + body, "Active-high reset.") == clean


@pytest.mark.parametrize("body,aliases", [
    (SERIES, {"clk": "clock", "fib_out": "fibonacci_out", "overflow_flag": "ovf"}),
    (SORTER, {"clk": "clock", "in_data": "data_in", "out_data": "data_out"}),
    (ENCODER, {"clk": "clock", "data_in": "din"}),
    (DIE, {"clk": "clock", "button": "btn", "dice_value": "result"}),
])
def test_interface_precedes_prose(body, aliases):
    for old, new in aliases.items():
        body = body.replace(old, new)
    excluded = " ".join(f"Do not use {name}." for name in aliases)
    rtl = emit(body, "Active-high reset. " + excluded)
    assert rtl
    for name in aliases.values():
        assert name in rtl.split("module unit", 1)[1].split(");")[0]


def test_firstbit_uses_declared_names():
    from test_firstbit_reset import record, bridge

    clean = record("Synchronous active-high reset")
    rtl = bridge.solve(clean)
    assert rtl
    clean["input"]["prompt"] += "\nDo not use Rst, Clk, In_Data or Out_Found."
    assert bridge.solve(clean) == rtl


@pytest.mark.parametrize("excluded", ["Do not use rst_n.", "rst_n is not a port.",
                                       "Do not use input rst_n."])
def test_exclusion_before_declaration(excluded):
    from phase1_port_extract import extract_reset

    text = excluded + " Inputs clk, rst. Outputs q. Use a synchronous reset. It is active-low."
    assert extract_reset(text) == {"name": "rst", "polarity": "active_low"}


@pytest.mark.parametrize("text", [
    "Enable is high and possibly active-low.",
    "Status is asynchronous and polarity remains provisionally active-low.",
    "Unclear whether active-low or active-high.",
])
def test_another_predicate_does_not_explain_every_word(text):
    assert reset_traits(text, "rst", default_high=True)[1] is None


@pytest.mark.parametrize("predicate", ["Its level must be low", "Level: low", "It should be low",
                                      "Its active level is low", "The signal shall be low"])
def test_bare_level_in_continuation(predicate):
    text = "Use a synchronous reset. " + predicate + "."
    assert reset_traits(text, "rst", default_high=True) == (False, False)
    assert emit(SERIES, text) == emit(SERIES, "Synchronous active-low reset.")


def test_unresolved_continuation_preserves_trait():
    assert reset_traits("Use a synchronous reset. Its polarity is unclear.",
                        "rst", default_high=True) == (False, None)
    assert reset_traits("Use an active-low reset. Its mode is unspecified.",
                        "rst", default_async=True) == (None, False)


def test_excluded_port_cannot_own_following_statement():
    clause = "Use a synchronous reset. rst_n is not a port. It is active-low."
    assert reset_traits(clause, "rst", default_high=True) == (False, None)
    assert emit(SERIES, clause) is None
