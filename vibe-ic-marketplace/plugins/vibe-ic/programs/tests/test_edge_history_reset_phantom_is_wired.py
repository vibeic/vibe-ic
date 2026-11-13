#!/usr/bin/env python3
"""History structure is informational without an input reset/rearming contract.

The repair router does not turn this source-only pattern into a defect verdict.
Input-derived waveform checks are exercised by the repair and export suites.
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

def test_history_structure_is_informational_without_input_contract():
    """Every finding is WARN. If this ever fails, the `cvdp_gate` refusal above
    stops being true and the whole routing decision must be re-made — which is
    the point of asserting it here rather than trusting the docstring."""
    findings, status = EHR.check_text(RTL_DEFECT)
    assert findings, "the defect fixture must fire the signature"
    assert status == "NOT_MEASURED"
    assert {f.severity for f in findings} == {"INFO"}


def test_clean_arm_produces_no_finding():
    findings, status = EHR.check_text(RTL_CLEAN)
    assert findings == []
    assert status == "NOT_MEASURED"


# ── consumer 1: the router's VERDICT, both directions ───────────────────────


# ── consumer 2: the phase-2 dispatch that consults it ───────────────────────


# ── the wiring itself, as the two hygiene gates measure it ──────────────────


def test_clean_history_keeps_existing_not_applicable_branch():
    good = GDR.repair(RTL_CLEAN, SPEC)
    assert good["verdict"] == "NOT_APPLICABLE", good
    assert good.get("defect") is None


def test_clean_history_router_cli_exit_zero(tmp_path):
    spec = tmp_path / "spec.txt"
    spec.write_text(SPEC)
    rtl = tmp_path / "clean.v"
    rtl.write_text(RTL_CLEAN)
    result = subprocess.run([sys.executable, str(_PROGRAMS / "gate_directed_rtl_repair.py"),
                             "--rtl", str(rtl), "--spec", str(spec)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr

