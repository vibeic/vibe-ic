#!/usr/bin/env python3
"""The slow-corner section also teaches the CONTROL rewrite, in both places it ships.

WHAT WAS MEASURED
=================
A hash-core style datapath (one round per cycle, a 16-word message window read
through a step-counter index, a 64-entry constant table addressed by the same
counter) missed its declared sign-off corner at the slow corner by many
nanoseconds. Applying the three adder rewrites (carry-save, pre-add,
carry-propagate add as a parallel-prefix) alone moved the worst path OUT of the
adders: the remaining worst path started at the step counter and spent about
three quarters of its delay in buffers (a ladder distributing the select lines
of the window and table multiplexers). Rewriting those two structures (window as
a shift register with fixed taps; table value looked up one step ahead and
registered already summed with the word it meets) removed that path with the
cycle count unchanged, and the next worst path was a bare two-operand `+` that
the synthesiser had rebuilt as a word-long ripple (the case the third rewrite
already names).

WHAT THESE TESTS PIN
====================
That the fourth rewrite is carried by BOTH shipped documents (the skill an
author is handed and the rendered lessons digest every author receives), names
the two structures and the worst-path signature an author can check against the
report, keeps the cycle-count rule, and stays chip-agnostic (vibe-ic#2178).
They read the SHIPPED documents; a renamed section fails the premise test.
"""
from __future__ import annotations

import re
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent.parent  # plugins/vibe-ic/
SITES = {
    "skills/spec-to-rtl/SKILL.md": (
        PLUGIN_ROOT / "skills" / "spec-to-rtl" / "SKILL.md",
        "## The sign-off corner is the SLOW corner"),
    "agents/ic-expert-agent.md": (
        PLUGIN_ROOT / "agents" / "ic-expert-agent.md",
        "### Skill: multi-operand sums and the slow corner"),
}
FORBIDDEN_DESIGN_TOKENS = (
    "sha256", "spm", "subservient", "ibex", "caravel", "hawaii",
    "sky130", "gf180", "sg13g2", "tsmc",
)


def _section(path: Path, heading: str) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.find(heading)
    assert start >= 0, (
        f"{path.name} no longer carries {heading!r}; this guard reads the "
        f"shipped document and must not pass over an empty string.")
    level = len(heading) - len(heading.lstrip("#"))
    rest = text[start + len(heading):]
    nxt = re.search(r"^#{1,%d} " % level, rest, re.MULTILINE)
    return rest[: nxt.start()] if nxt else rest


def test_premise_the_three_adder_rewrites_survive():
    for name, (path, heading) in SITES.items():
        body = _section(path, heading)
        assert "CARRY-SAVE the multi-operand sum" in body, name
        assert "PRE-ADD what is already known a cycle early" in body, name
        assert "THE ONE CARRY-PROPAGATE ADD THAT REMAINS MUST ITSELF BE FAST" in body, name


def test_the_control_rewrite_is_the_fourth_item_in_both_places():
    for name, (path, heading) in SITES.items():
        body = _section(path, heading)
        assert re.search(r"^4\. \*\*TAKE THE STEP-COUNTER-INDEXED READS OFF THE PATH",
                         body, re.MULTILINE), name
        assert "four rewrites" in body.lower(), name


def test_both_structures_are_named_with_their_replacement():
    for name, (path, heading) in SITES.items():
        low = " ".join(_section(path, heading).lower().split())
        assert "shift register" in low, name
        assert "fixed" in low and "taps" in low, name
        assert "one step ahead" in low, name
        assert "table" in low, name


def test_the_author_can_recognise_it_in_the_report():
    """A rewrite with no signature in the report the author already has is advice."""
    for name, (path, heading) in SITES.items():
        low = " ".join(_section(path, heading).lower().split())
        assert "starts at the step counter" in low, name
        assert "buf_*" in low, name


def test_the_rewrite_keeps_the_cycle_count():
    for name, (path, heading) in SITES.items():
        low = " ".join(_section(path, heading).lower().split())
        assert "add registers and not cycles" in low, name
        assert "all four rewrites" in low, name


def test_the_section_stays_chip_agnostic_and_number_free():
    for name, (path, heading) in SITES.items():
        low = _section(path, heading).lower()
        for token in FORBIDDEN_DESIGN_TOKENS:
            assert token not in low, f"{name}: names {token!r} (vibe-ic#2178)"
        assert not re.search(r"-\d+\.\d+ ns", low), name


def test_explicit_structure_and_the_equivalence_cost_are_taught():
    for name, (path, heading) in SITES.items():
        low = " ".join(_section(path, heading).lower().split())
        assert "write the structure explicitly, as bit-level logic" in low, name
        assert "equivalence" in low and "more than five hours" in low, name
        assert "loop-free" in low, name
        assert "redundancy" in low, name


def test_the_measuring_program_is_named():
    for name, (path, heading) in SITES.items():
        body = " ".join(_section(path, heading).split())
        assert "--timing-report" in body, name
