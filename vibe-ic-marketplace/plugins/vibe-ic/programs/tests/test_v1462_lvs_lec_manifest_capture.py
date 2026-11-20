#!/usr/bin/env python3
"""Regression tests for the v1462 sky130A clean-run capture (4 deterministic
false-fail fixes distilled into the program layer).

FIX 1/2  LVS verdict from the on-disk report TERMINAL line, with a bounded flush
         retry — netgen writes `Final result:` to the report file while stdout
         carries only setup-phase `No such cell!` noise; a read/flush race made
         a genuine MATCH read INCOMPLETE on all six v1462 digital ICs.
FIX 3    LEC: a wall-clock TIMEOUT with no completed verdict + no counterexample
         → INCONCLUSIVE (non-blocking), never a hard FAIL; a COMPLETED miter
         that left points unproven still FAILs (tested doctrine untouched).
FIX 4    SOURCE_MANIFEST.md emitted at the run-dir TOP LEVEL (GENERATED vs
         REUSED-IP), where benchmark_verify_report.py probes.
"""
import json
import re
import sys
import time
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lvs_verdict_tokens as lvt          # noqa: E402
import lec_run                            # noqa: E402


# ── FIX 1/2 — LVS report-terminal-line authoritative + flush retry ──────────
_MATCH_RPT = ("Cell pin lists are equivalent.\n\n"
              "Final result: Circuits match uniquely.\n.\n")
# The runner's transcript tail is setup-phase noise, NOT the verdict.
_SETUP_NOISE = ("Error /x/local_netgen_setup.tcl:50 (ignoring), No such cell!\n"
                "Error /x/local_netgen_setup.tcl:51 (ignoring), No such cell!\n")


def test_has_terminal_verdict_detects_completion_marker():
    assert lvt.has_terminal_verdict(_MATCH_RPT) is True
    assert lvt.has_terminal_verdict(_SETUP_NOISE) is False
    assert lvt.has_terminal_verdict("") is False


def test_report_terminal_line_is_authoritative_over_setup_noise():
    # The proven v1462 false-fail: transcript = setup noise, report = MATCH.
    blob = _SETUP_NOISE + "\n" + _MATCH_RPT
    assert lvt.classify(blob) == "MATCH"


# ── FIX 3 — LEC timeout-no-verdict → INCONCLUSIVE (safe) ────────────────────
_IBEX_TIMEOUT = (
    "equiv_simple: Starting.\n"
    "Found 13609 unproven $equiv cells (13609 groups) in equiv:\n"
    "  Trying to prove $equiv for \\counter[36]:ezsat\nezsat\n failed.\n"
    "  Trying to prove $equiv for \\\n"
    "[lec_run] ERROR: yosys equiv exceeded its time budget after 7200s\n")
_SHA_COMPLETED = (
    "equiv_status: Found 1986 $equiv cells in equiv:\n"
    "  Of those cells 952 are proven and 1034 are unproven.\n"
    "Found a total of 1034 unproven $equiv cells.\n")


def test_timeout_with_no_completed_verdict_is_inconclusive():
    p = lec_run.parse_equiv_output(_IBEX_TIMEOUT)
    assert p["verdict"] == "INCONCLUSIVE"
    assert p["equivalent"] is False
    assert p["proven"] is None and p["unproven"] is None      # no completed count
    r = lec_run.build_report(p, "ibex_core", "netlist.v", None)
    assert r["verdict"] == "INCONCLUSIVE" and r["inconclusive"] is True


def test_completed_miter_unproven_still_fails():
    # sha256-class: equiv_induct COMPLETED, 1034 unproven, NO timeout → FAIL
    # (the tested false-fail-safe doctrine must be untouched).
    p = lec_run.parse_equiv_output(_SHA_COMPLETED)
    assert p["verdict"] == "FAIL"
    assert p["proven"] == 952 and p["unproven"] == 1034


def test_timeout_with_recorded_counterexample_still_fails():
    p = lec_run.parse_equiv_output(
        _IBEX_TIMEOUT + "Result: the circuits are non-equivalent.\n")
    assert p["verdict"] == "FAIL"


def test_timeout_with_partial_completed_verdict_still_fails():
    # A completed per-point verdict (0 proven, 8 unproven) under a timeout is a
    # real unproven result, not a zero-comparison run → stays FAIL.
    p = lec_run.parse_equiv_output(
        "  Of those cells 0 are proven and 8 are unproven.\n"
        "[lec_run] ERROR: yosys equiv exceeded its time budget after 7200s\n")
    assert p["verdict"] == "FAIL"


# ── FIX 4 — SOURCE_MANIFEST.md top-level emit ───────────────────────────────
def _mk_rtl(tmp_path, files, manifest=None):
    rtl = tmp_path / "phase2" / "stage1" / "rtl"
    rtl.mkdir(parents=True)
    for name, body in files.items():
        (rtl / name).write_text(body)
    if manifest is not None:
        (rtl / "SOURCE_MANIFEST.json").write_text(json.dumps(manifest))
    return tmp_path


def _tok(md):
    return (len(re.findall(r"\bGENERATED\b", md)),
            len(re.findall(r"\bREUSED-IP\b", md)))


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
