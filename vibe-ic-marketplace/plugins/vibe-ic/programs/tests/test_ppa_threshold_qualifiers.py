"""Numeric qualifiers must not change the Boolean joins or metric bindings."""
import pytest

import ppa_area_threshold_check as area


@pytest.mark.parametrize("join", [
    "while reducing", "whilst reducing", "as well as", "along with", "plus",
    "and", "together with", "in addition to", "also reduce", "whereas",
])
@pytest.mark.parametrize("suffix", ["", " or more", " or better", " or less"])
def test_required_reductions(suffix, join):
    prompt = f"Reduce wires by 10%{suffix} {join} cells by 20%."
    parsed = area.parse_threshold_clauses_from_prompt(prompt)
    assert parsed == ([(10, "wires"), (20, "cells")], "and")
    assert area.decide_clauses(0, 10, *parsed)[0] == "BLOCK"
    assert area.decide_clauses(20, 10, *parsed)[0] == "PASS"


@pytest.mark.parametrize("prompt", [
    "Reduce by 10% or more for wires or by 20% for cells.",
    "Reduce wires by 10% or better, or reduce cells by 20%.",
    "Reduce wires by 10% or more. Alternatively, reduce cells by 20%.",
    "Reduce wires by 10% or more than 20% for cells.",
    "Reduce by 10% for wires or cells by 20%.",
])
def test_real_alternative_survives(prompt):
    parsed = area.parse_threshold_clauses_from_prompt(prompt)
    assert parsed == ([(10, "wires"), (20, "cells")], "or")
    assert area.decide_clauses(0, 10, *parsed)[0] == "PASS"
    assert area.decide_clauses(0, 0, *parsed)[0] == "BLOCK"


@pytest.mark.parametrize("suffix", ["or higher", "or greater", "or fewer", "or above"])
def test_numeric_modifier_before_named_metric(suffix):
    parsed = area.parse_threshold_clauses_from_prompt(
        f"Reduce by 10% {suffix} for wires and by 20% for cells.")
    assert parsed == ([(10, "wires"), (20, "cells")], "and")


def test_uncertain_join_needs_clarification():
    parsed = area.parse_threshold_clauses_from_prompt(
        "Reduce wires by 10% versus cells by 20%.")
    verdict, reason = area.decide_clauses(0, 10, *parsed)
    assert verdict == "NOT_APPLICABLE" and "clarif" in reason


@pytest.mark.parametrize("join", ["while reducing", "as well as", "plus", "and also", "but"])
def test_mixed_metric_positions(join):
    parsed = area.parse_threshold_clauses_from_prompt(
        f"Reduce by 10% or more for wires {join} cells by 20%.")
    assert parsed == ([(10, "wires"), (20, "cells")], "and")
    assert area.decide_clauses(20, 10, *parsed)[0] == "PASS"
    assert area.decide_clauses(0, 10, *parsed)[0] == "BLOCK"


@pytest.mark.parametrize("alternative", ["or better yet,", "or alternatively", "or instead reduce"])
def test_alternative_leading_modifier(alternative):
    parsed = area.parse_threshold_clauses_from_prompt(
        f"Reduce wires by 10% {alternative} cells by 20%.")
    assert parsed == ([(10, "wires"), (20, "cells")], "or")
    assert area.decide_clauses(0, 10, *parsed)[0] == "PASS"


@pytest.mark.parametrize("shared", ["both wires and cells each by", "cells and wires by no less than"])
def test_second_obligation_keeps_both_metrics(shared):
    parsed = area.parse_threshold_clauses_from_prompt(
        f"Reduce wires by 10% or more and {shared} 20%.")
    assert parsed == ([(10, "wires"), (20, "both")], "and")
    assert area.decide_clauses(20, 10, *parsed)[0] == "BLOCK"


@pytest.mark.parametrize("join", ["plus", "as well as", "along with"])
def test_shared_suffix_keeps_both_obligations(join):
    parsed = area.parse_threshold_clauses_from_prompt(
        f"Reduce by 10% or more for wires {join} cells.")
    assert area.decide_clauses(0, 10, *parsed)[0] == "BLOCK"
    assert area.decide_clauses(10, 0, *parsed)[0] == "BLOCK"
    assert area.decide_clauses(10, 10, *parsed)[0] == "PASS"


@pytest.mark.parametrize("join,expected", [("and", "BLOCK"), ("or", "PASS"), ("plus", "BLOCK")])
def test_separate_following_bar_is_not_shared(join, expected):
    parsed = area.parse_threshold_clauses_from_prompt(
        f"Reduce by 10% or more for wires {join} cells must drop by 20%.")
    assert parsed[0] == [(10, "wires"), (20, "cells")]
    assert area.decide_clauses(0, 10, *parsed)[0] == expected


@pytest.mark.parametrize("join", ["plus", "while", "or"])
def test_previous_metric_is_not_part_of_a_shared_pair(join):
    parsed = area.parse_threshold_clauses_from_prompt(
        f"Reduce 10% wires {join} cells by 20%.")
    assert parsed == ([(10, "wires"), (20, "cells")], "or" if join == "or" else "and")


def test_conditional_comma_does_not_impose_conjunction():
    parsed = area.parse_threshold_clauses_from_prompt(
        "Reduce wires by 10% or more, if cells drop by 20%.")
    verdict, reason = area.decide_clauses(0, 10, *parsed)
    assert verdict == "NOT_APPLICABLE" and "clarif" in reason
