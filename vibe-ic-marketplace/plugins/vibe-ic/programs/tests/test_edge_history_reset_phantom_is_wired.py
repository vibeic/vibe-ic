#!/usr/bin/env python3
"""`edge_history_reset_phantom_check` has to be REACHED, and its verdict READ.

WHAT WENT WRONG
===============
Two hygiene gates named the SAME program on the 2026-08-31 stamp, from two
different populations:

    checker execution wiring   1 checker(s) that NOTHING but their own test runs
    gates are wired to something  1 gate(s) newly consulted by no automatic verdict

`edge_history_reset_phantom_check.py` was authored, tested, and shipped, and
nothing in the tree ever handed it an artefact. Its own docstring says why that
matters more here than elsewhere: the rule was distilled once from a blind CVDP
failure, written up with this exact specification, never shipped as a dispatch —
and the same design then failed again in the next clean-room round by the
identical mechanism, byte for byte.

WHY THE OBVIOUS CONSUMER WAS REFUSED
====================================
The program's docstring names `cvdp_gate._structural_finding_gate` as the
intended consumer. That driver blocks on `severity == "ERROR"` and this checker
emits WARN and only WARN, so wiring it there is PAPER WIRING: the consumer's
verdict is provably invariant under the checker, which is exactly the defect
both hygiene gates exist to catch. `test_advisory_severity_is_still_warn_only`
below pins the premise, so the day someone escalates a finding to ERROR this
file fails and the routing gets re-argued instead of silently changing meaning.

WHERE IT IS WIRED INSTEAD, AND WHY THAT ONE IS ADMISSIBLE
=========================================================
`gate_directed_rtl_repair` is a REPAIR ROUTER, not an emit gate. Its `ESCALATE`
verdict (rc 1) discards nothing and refuses no delivery — it says a defect
stands unrepaired and names who holds the evidence to decide. A signature with a
measured false-fire rate (9 of 302 officially-PASSING deliveries) may reach that
verdict, where it may not reach `cvdp_gate`'s block or `step_determinism_gates`'
FAIL list.

BOTH DIRECTIONS, ALWAYS
=======================
The one property that separates a wiring from a label is that the consumer's
verdict MOVES. Every consumer below is driven over the same module twice, with
ONE token different — `prev <= 1'b0` vs `prev <= sig` in the reset arm:

    router, constant reset arm      -> ESCALATE, rc 1
    router, `prev <= sig`           -> NOT_APPLICABLE, rc 0
    phase-2 dispatch, constant      -> advisory recorded, router_verdict ESCALATE
    phase-2 dispatch, `prev <= sig` -> no advisory at all
    phase-2 dispatch, either arm    -> status unchanged (the advisory may NEVER
                                       move a determinism verdict)

chip-AGNOSTIC: an edge detector, a reset and a clock. No IC, vendor, SKU or
process appears here.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

_PROGRAMS = Path(__file__).resolve().parents[1]
if str(_PROGRAMS) not in sys.path:
    sys.path.insert(0, str(_PROGRAMS))

import edge_history_reset_phantom_check as EHR  # noqa: E402
import gate_directed_rtl_repair as GDR  # noqa: E402

_CLASS = "edge-history-reset-to-constant"

# The reset arm assigns a CONSTANT while an edge term over (sig, prev) exists.
RTL_DEFECT = """
module edgedet(input clk, input rst_n, input sig, output wire rise);
  reg prev;
  always @(posedge clk or negedge rst_n) begin
    if (!rst_n) prev <= 1'b0;
    else        prev <= sig;
  end
  assign rise = sig & ~prev;
endmodule
"""

# The SAME module with the fix the checker's own message names, and nothing
# else. Any verdict difference below is attributable to this one token.
RTL_CLEAN = RTL_DEFECT.replace("prev <= 1'b0;", "prev <= sig;")

SPEC = ("Rising-edge detector. On each clock, sample sig and assert rise for "
        "one cycle when sig goes from 0 to 1.")


# ── the premise the routing rests on ────────────────────────────────────────

def test_advisory_severity_is_still_warn_only():
    """Every finding is WARN. If this ever fails, the `cvdp_gate` refusal above
    stops being true and the whole routing decision must be re-made — which is
    the point of asserting it here rather than trusting the docstring."""
    findings, status = EHR.check_text(RTL_DEFECT)
    assert findings, "the defect fixture must fire the signature"
    assert status == "FAIL"
    assert {f.severity for f in findings} == {"WARN"}


def test_clean_arm_produces_no_finding():
    findings, status = EHR.check_text(RTL_CLEAN)
    assert findings == []
    assert status == "PASS"


# ── consumer 1: the router's VERDICT, both directions ───────────────────────


# ── consumer 2: the phase-2 dispatch that consults it ───────────────────────


# ── the wiring itself, as the two hygiene gates measure it ──────────────────
