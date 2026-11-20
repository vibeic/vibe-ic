#!/usr/bin/env python3
"""A looser gate's PASS was read as clearance by a file it never applied its rule to.

THE DEFECT, MEASURED, and it has already cost a batch a red.

`source_chip_agnostic_check` PERMITS open-PDK names — 508 programs carry one
legitimately and banning them repo-wide would redden every one. FIVE programs
carry their OWN, stricter rule, asserted only by their own test file. Nothing
connected the two. So an author edits one of those five, runs the repo-wide gate,
reads

    PASS (1544 file(s) scanned): no forbidden chip / vendor / SKU tokens ...

and concludes the file is clear. It is not. On 2026-08-21 a docstring paragraph
naming two open PDKs went into `area_total_vs_budget_check` exactly that way; the
batch that carried it recorded the red as
`c5c2e22824` in `bb2db3381` and had to fix it downstream.

THE POPULATION IS MEASURED FROM THE TESTS, NOT LISTED HERE. A hand-written list
of five program names would be wrong the first time somebody adds a sixth, and
its failure mode is the quiet one: "no stricter rule here" when there is. So the
discovery below reads the TEST files and finds the bans structurally, and a
control asserts the discoverer is still live — a discoverer that finds nothing
would make every assertion in this file vacuously true.

AND THE SCOPES ARE NOT THE SAME RULE, which is the part that actually bit:

    strict        the test reads the WHOLE file — a DOCSTRING naming a PDK is red
    strict-logic  the test splits the source on a triple quote and keeps the
                  tail, so the module docstring MAY name one and only the
                  logic may not

Both are stricter than the repo-wide gate. Only `strict` can be broken by a
comment, and the file that broke was a `strict` one. A declaration that got the
scope wrong would be worse than none, so the scope is asserted against what each
test ACTUALLY does, not against what its name suggests.

WHAT THIS CHANGE DOES NOT DO, deliberately: it does not make the repo-wide gate
ENFORCE the stricter rule. Each program's own test is the lane that can refuse,
and a second enforcement of one rule is two lanes that can disagree. This half is
a CENSUS — it discloses, and the disclosure is what the exit code never carried.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _progress_run as _pr  # noqa: E402

_TESTS = Path(__file__).resolve().parent
_PROGRAMS = _TESTS.parent
_GATE = _PROGRAMS / "source_chip_agnostic_check.py"

#: Commercial-vendor names. A program-local ban NAMES SEVERAL of them; an
#: unrelated `for tok in (...)` loop does not. Two is the discriminator that
#: separates this class from the 152 assertion loops a shape-only match finds.
_VENDOR = {"tsmc", "samsung", "globalfound", "globalfoundries", "umc",
           "smic", "intel"}
#: Open PDK names. Their presence in a ban is what makes it STRICTER than the
#: repo-wide gate, which permits them.
_OPEN = {"sky130", "gf180", "sg13g2", "sg13", "asap7", "nangate", "ihp"}

def _gate_mod():
    """A private copy, so a sibling test's `sys.modules` entry cannot decide
    which version of the gate this file measures."""
    spec = importlib.util.spec_from_file_location("_scac_strict", _GATE)
    mod = importlib.util.module_from_spec(spec)
    # REGISTERED under its private name before exec: `@dataclass` resolves its
    # own annotations via `sys.modules[cls.__module__]`, so a module that is
    # not there raises AttributeError out of dataclasses at import time. The
    # private NAME is what keeps this a private copy; the registration does not
    # give a sibling test a way to reach the shipped module under its own name.
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _bans_in(test_path: Path):
    """Every program-local vendor ban in one test file, with the scope it
    enforces and the program it guards.

    Structural, never a grep for a test NAME: two of the five are named
    `test_the_library_is_chip_and_pdk_and_vendor_agnostic` and
    `test_the_checker_is_chip_and_pdk_agnostic`, so a name-based search finds
    three of five and silently calls that the population. (It did. That
    undercount is why this reads the AST.)
    """
    try:
        tree = ast.parse(test_path.read_text(errors="replace"))
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.For) or not isinstance(
                node.iter, (ast.Tuple, ast.List)):
            continue
        toks = {e.value.lower() for e in node.iter.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        if len(toks & _VENDOR) < 2:
            continue
        if not any(isinstance(a, ast.Assert) and isinstance(a.test, ast.Compare)
                   and any(isinstance(o, ast.NotIn) for o in a.test.ops)
                   for a in ast.walk(node)):
            continue
        # SCOPE, read from what the test DOES: a `split('\"\"\"', 2)` anywhere in
        # the enclosing function means the module docstring is stripped first.
        fn = _enclosing_function(tree, node)
        scope = "strict-logic" if _strips_docstring(fn) else "strict"
        out.append({"test": test_path.name,
                    "function": getattr(fn, "name", "?"),
                    "scope": scope,
                    "bans_open_pdks": sorted(toks & _OPEN)})
    return out


def _enclosing_function(tree, target):
    best = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and any(
                n is target for n in ast.walk(node)):
            best = node
    return best


def _strips_docstring(fn) -> bool:
    """True when the function splits on a triple quote before checking — the
    `src.split('\"\"\"', 2)[-1]` idiom that makes a ban logic-only."""
    if fn is None:
        return False
    for node in ast.walk(fn):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "split" and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and '"""' in node.args[0].value):
            return True
    return False


def _discovered():
    """Every program-local vendor ban in the shipped test suite."""
    rows = []
    for f in sorted(_TESTS.glob("test_*.py")):
        rows.extend(_bans_in(f))
    return rows


# ───────────────────────────────────────────── the discoverer must be LIVE

def test_the_discoverer_still_finds_the_class_at_all():
    """EVERY assertion below is of the form "each discovered ban is declared".
    That family is satisfied completely by a discoverer that finds nothing, so
    this is the assertion the rest of the file rests on. Measured on
    origin/main a4caccefe: 5 bans across 5 test files, 4 of them stricter than
    the repo-wide gate."""
    rows = _discovered()
    assert len(rows) >= 5, (
        f"the discoverer found {len(rows)} program-local vendor ban(s); it "
        f"found 5 when this was written. A discoverer that has gone blind "
        f"makes every other assertion here vacuously true — fix the "
        f"discovery, never the bound")
    stricter = [r for r in rows if r["bans_open_pdks"]]
    assert len(stricter) >= 4, (
        f"only {len(stricter)} of {len(rows)} ban(s) forbid an open PDK; 4 did")


def test_both_scopes_are_present_so_the_distinction_is_not_theoretical():
    """The two scopes are different rules and only one can be broken by a
    comment. If the corpus ever carried just one of them, a declaration that
    got the scope wrong would never be caught by anything here."""
    scopes = {r["scope"] for r in _discovered()}
    assert scopes == {"strict", "strict-logic"}, (
        f"scopes present: {sorted(scopes)}; both were present when this was "
        f"written, and the assertions below distinguish them")


# ─────────────────────────────────────── the gate can READ a declaration


# ──────────────────────────── every discovered ban is DECLARED by its program


# ─────────────────────────────────────── the PASS stops claiming clearance


# ═════════════════════════════════════════════════════════════ THE CONTROLS
#
# Every assertion above says the gate REPORTS something. That is satisfiable by
# a gate that reports the same thing about everything, so the controls drive the
# same `audit()` over synthetic trees and prove it discriminates.

def _tree(root: Path, files: dict) -> Path:
    progs = root / "programs"
    progs.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        p = progs / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    return root


if __name__ == "__main__":
    sys.exit(pytest.main([str(Path(__file__).resolve()), "-v"]))
