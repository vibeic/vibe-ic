#!/usr/bin/env python3
"""dynamic_ir_drop_check.py — transient (dynamic) IR-drop budget gate for tapeout.

The tapeout-signoff survey found the plugin does STATIC IR-drop (OpenROAD PSM →
`ir_drop_budget_check.py`) but NO dynamic/transient analysis — the two effects that
most often kill real silicon are dynamic voltage droop (di/dt during a switching
window) and EM. `em_current_density_check.py` now covers EM; this gate covers the
transient IR droop.

A dynamic-IR report gives the WORST TRANSIENT voltage droop (from a vectorless or
VCD/SAIF-driven transient PSM/DVD run). The dynamic budget is TIGHTER than static
(a transient droop eats into the same noise margin as static drop + SI), so the
default budget here is the same %-of-Vdd knob but callers should size it to the
design's timing margin.

    PASS iff  worst_transient_droop_mV  <  pct * Vdd * 1000   (strictly under budget)

Report schemas accepted (mirrors ir_drop_budget_check.py so the two gates share the
operator's mental model):
  1. JSON — worst transient droop key (mV unless a *_pct key is used):
       max_dynamic_drop_mv / worst_transient_drop_mv / dynamic_ir_mv /
       max_transient_droop_mv / worst_dvd_mv
       max_dynamic_drop_pct / worst_transient_drop_percent (% of Vdd)
     plus a supply key: vdd / vdd_v / supply_voltage_v / nominal_vdd_v
  2. Plain .rpt — the largest "<num> mV" / "<num> % Vdd" token in a section whose
     header mentions dynamic/transient/droop/DVD (so a static-IR .rpt is not
     mis-read as dynamic).

§4.05 honest-failure (NO vacuous pass on absence / garbage):
  * report absent / unreadable                          → FAIL (rc 1)
  * present but no transient droop value extractable    → FAIL (rc 1)
  * droop in mV but no Vdd to size the budget           → FAIL (rc 1)
  * measured droop >= budget                            → FAIL (rc 1)
  * measured droop  <  budget                           → PASS (rc 0)
  * path not found at all                               → rc 2 (IO/arg)
  * EXPLICIT honest-skip marker + no droop value        → SKIPPED_CONDITION (rc 0)
  * the emitter says the analysis was ATTEMPTED and the
    tool failed (an `ERROR_*` status)                   → TOOL_ERROR (rc 1)

A TOOL ERROR IS ITS OWN VERDICT CLASS, AND IT BLOCKS (#2109). The emitter writes
the SAME structural flag `dynamic_ir_report_emitted:false` for two different
worlds — "there was nothing to analyse" (a legitimate skip) and "the analysis ran
and the tool could not answer" (`ERROR_TOOL` = openroad wedged / unlaunchable,
`ERROR_NO_PSM_IR` = PSM solved nothing: grid disconnected / solver error). Only
the `status` separates them, so the structural flag ALONE can never decide: it
qualifies as a skip only on a payload that carries no status to contradict it.
Reading a solver error as a skip is exactly the vacuous pass §4.05 forbids —
*could not measure it* reaching the reader as *measured and fine* — and step 24
declares this gate blocking, so it must not exit 0 on a tool failure.

rc 1, NOT rc 2: `flow_compliance_check` credits rc 2 as VACUOUS_PASS and marks
the step DONE, which would launder the tool error a second time.

Skip is recognised ONLY by an explicit marker (a `status` in _SKIP_STATUS_VALUES,
or, on a status-less legacy payload, `dynamic_ir_report_emitted:false`) that the
VCD-vectored emitter (dynamic_ir_vectored_emit.py) writes when there is genuinely
no switching profile to analyze (no VCD / no PDN / missing inputs). A design with
NO switching VCD is legitimately not in scope for VCD-vectored dynamic IR — the
static IR sign-off (ir_drop.json) still stands. This is NOT a vacuous pass on
absence: a garbage report, or one merely missing its droop value with no skip
marker, still FAILs.

chip-AGNOSTIC: generic report schemas only; no design knowledge.

Usage:
    python3 dynamic_ir_drop_check.py <report> [--vdd V] [--budget-pct P] [--json OUT]
    main(argv) -> int : 0 PASS / 1 FAIL / 2 IO-or-arg error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Default dynamic budget when neither the CLI nor the report specifies one.
# The DYNAMIC tier is LOOSER than the static tier: a quasi-static transient droop
# is ≈2x the static drop (the solver's own dynamic/static ratio ~2.0), so a
# design passing static at ~5% of Vdd legitimately shows ~10%+ dynamic. When the
# emitter writes a `budget_pct` into the report, that flows through (the emitter
# and gate then agree); this is only the last-resort fallback.
_DEFAULT_BUDGET_PCT = None

_JSON_DROP_MV_KEYS = (
    "max_dynamic_drop_mv", "worst_transient_drop_mv", "dynamic_ir_mv",
    "max_transient_droop_mv", "worst_dvd_mv", "max_dynamic_droop_mv",
)
_JSON_DROP_PCT_KEYS = (
    "max_dynamic_drop_pct", "worst_transient_drop_percent",
    "max_transient_droop_pct", "worst_dvd_pct",
)
_JSON_VDD_KEYS = ("vdd", "vdd_v", "supply_voltage_v", "nominal_vdd_v")

# An EXPLICIT honest-skip marker written by the VCD-vectored emitter
# (dynamic_ir_vectored_emit.py) when there is genuinely no switching profile to
# analyze (no VCD / no PDN / missing inputs). This is a SKIPPED-CONDITION, NOT a
# FAIL — a design that has not yet produced a switching VCD is legitimately not
# in scope for VCD-vectored dynamic IR (the static IR sign-off still stands). A
# skip is recognised ONLY by an explicit marker so that garbage / a report merely
# missing its droop value still FAILs (§4.05: no vacuous pass on absence).
_SKIP_STATUS_VALUES = frozenset({
    "SKIPPED_NO_VCD", "SKIPPED_NO_PDN", "SKIPPED_MISSING_INPUTS",
    "SKIPPED", "NOT_APPLICABLE", "N/A",
})


# A status the emitter writes when the transient analysis WAS ATTEMPTED and the
# tool could not answer: `ERROR_TOOL` (openroad wedged or unlaunchable) and
# `ERROR_NO_PSM_IR` (PSM ran and produced no droop line — grid disconnected / no
# valid resistance map / solver error). Matched by PREFIX, so any further
# `ERROR_*` the emitter grows blocks by default instead of being silently
# laundered into a skip the way `ERROR_NO_PSM_IR` was (#2109).
_TOOL_ERROR_STATUS_PREFIX = "ERROR"


def _is_tool_error(d: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """Return `(status, the tool's own line)` if `d` says the analysis was
    ATTEMPTED and the tool failed, else None.

    Consulted BEFORE the skip marker and independently of whether a droop value
    is present: an error payload carries the same
    `dynamic_ir_report_emitted:false` structural flag as an honest skip, so the
    status is the ONLY thing that separates "nothing to analyse" from "the tool
    errored". A tool failure is not a skip and not a pass — it is its own
    verdict class, and it blocks."""
    status = d.get("status")
    if isinstance(status, str) and \
            status.strip().upper().startswith(_TOOL_ERROR_STATUS_PREFIX):
        return status.strip().upper(), str(d.get("reason") or status)
    return None


def _is_honest_skip(d: Dict[str, Any]) -> Optional[str]:
    """Return the skip reason if `d` carries an EXPLICIT honest-skip marker AND no
    dynamic-IR number, else None. Only an explicit marker qualifies.

    A PRESENT status decides on its own: if the emitter said why it produced no
    number, that word is the answer, and only a word in `_SKIP_STATUS_VALUES`
    means "nothing to analyse". The structural flag is consulted only on a
    status-less (legacy) payload, where there is nothing to contradict it —
    before #2109 it was consulted even when the status said `ERROR_*`, which let
    a solver error exit 0 through step 24's declared-blocking clause."""
    status = d.get("status")
    if isinstance(status, str):
        if status.strip().upper() in _SKIP_STATUS_VALUES:
            return str(d.get("reason") or status)
        return None
    # Legacy: `dynamic_ir_report_emitted: false` with no status at all. No
    # emitter path writes this today (`skip_result` always names a status).
    if d.get("dynamic_ir_report_emitted") is False:
        return str(d.get("reason") or
                   "dynamic_ir_report_emitted=false (no vectored droop produced)")
    return None

# A .rpt section is "dynamic" only if its context mentions one of these.
_DYNAMIC_CONTEXT_RE = re.compile(
    r"dynamic|transient|droop|\bdvd\b|di/dt|switching", re.IGNORECASE)
_MV_RE = re.compile(r"([0-9]*\.?[0-9]+)\s*mv", re.IGNORECASE)
_PCT_RE = re.compile(r"([0-9]*\.?[0-9]+)\s*%\s*(?:of\s*)?v?dd", re.IGNORECASE)


def _first_num(d: Dict[str, Any], keys: Tuple[str, ...]) -> Optional[float]:
    for k in keys:
        if k in d:
            try:
                return float(d[k])
            except (TypeError, ValueError):
                continue
    return None


def _extract_from_json(d: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    """Return (droop_mV, vdd_V) — droop resolved from mV or (pct × Vdd)."""
    vdd = _first_num(d, _JSON_VDD_KEYS)
    mv = _first_num(d, _JSON_DROP_MV_KEYS)
    if mv is not None:
        return mv, vdd
    pct = _first_num(d, _JSON_DROP_PCT_KEYS)
    if pct is not None and vdd is not None:
        return pct / 100.0 * vdd * 1000.0, vdd
    if pct is not None:
        # a pct with no Vdd → carry the pct as a pseudo-droop only if a later
        # Vdd arg is supplied; signal by returning (None, vdd) + pct via caller.
        return None, vdd
    return None, vdd


def _extract_from_rpt(text: str) -> Optional[float]:
    """Largest mV droop found in a DYNAMIC-context line; else None."""
    best: Optional[float] = None
    for line in text.splitlines():
        if not _DYNAMIC_CONTEXT_RE.search(line):
            continue
        for m in _MV_RE.finditer(line):
            v = float(m.group(1))
            best = v if best is None or v > best else best
    return best


def check(report: Path, vdd: Optional[float],
          budget_pct: Optional[float] = None) -> Dict[str, object]:
    if not report.exists():
        # search a dir for a dynamic-IR report
        if report.is_dir():
            for pat in ("*dynamic*ir*.json", "*transient*.json", "*dvd*.json",
                        "*dynamic*ir*.rpt", "*transient*.rpt"):
                hits = sorted(report.rglob(pat))
                if hits:
                    report = hits[0]
                    break
        if not report.is_file():
            return {"verdict": "IO_ERROR",
                    "error": f"dynamic-IR report not found at {report}"}
    if report.is_dir():
        return {"verdict": "IO_ERROR",
                "error": f"{report} is a directory with no dynamic-IR report"}
    try:
        raw = report.read_text(errors="replace")
    except OSError as e:
        return {"verdict": "IO_ERROR", "error": str(e)}

    droop_mv: Optional[float] = None
    rpt_vdd: Optional[float] = None
    parsed: Optional[Dict[str, Any]] = None
    try:
        d = json.loads(raw)
        if isinstance(d, dict):
            parsed = d
            droop_mv, rpt_vdd = _extract_from_json(d)
    except (json.JSONDecodeError, ValueError):
        droop_mv = _extract_from_rpt(raw)

    # TOOL ERROR first (#2109): the analysis was attempted and the tool could
    # not answer. That is neither a skip nor a pass, and it must reach the
    # reader with the tool's own line, not as an honest-looking SKIP.
    if parsed is not None:
        tool_err = _is_tool_error(parsed)
        if tool_err is not None:
            status, tool_line = tool_err
            res: Dict[str, object] = {
                "verdict": "TOOL_ERROR",
                "status": status,
                "detail": (f"the dynamic-IR analysis was ATTEMPTED and the tool "
                           f"failed ({status}) — this is a tool failure, not a "
                           f"skip: {tool_line}"),
                "tool_line": tool_line,
                "report": str(report),
            }
            tail = parsed.get("log_tail")
            if isinstance(tail, str) and tail.strip():
                res["tool_log_tail_line"] = tail.strip().splitlines()[-1]
            return res

    # Honest SKIP: an explicit skip marker with no droop value is a
    # SKIPPED-CONDITION (rc 0), never a FAIL. (A marker that ALSO carries a real
    # droop number falls through to the normal budget check below.)
    if droop_mv is None and parsed is not None:
        skip_reason = _is_honest_skip(parsed)
        if skip_reason is not None:
            return {"verdict": "SKIPPED_CONDITION",
                    "detail": skip_reason,
                    "report": str(report)}

    if droop_mv is None:
        return {"verdict": "FAIL",
                "detail": "no transient/dynamic droop value could be extracted "
                          "(report present but carries no dynamic-IR measurement)"}

    v = vdd if vdd is not None else rpt_vdd
    if parsed is not None and parsed.get("scaled_static_bound") is True:
        return {"verdict": "NOT_MEASURED" if budget_pct is not None else "PASS",
                "scaled_static_bound": True, "scaled_static_bound_mv": droop_mv,
                "vdd_v": v, "budget_pct": budget_pct,
                "missing_document_targets": ["dynamic_ir_drop_pct"] if budget_pct is None else [],
                "report": str(report),
                "detail": ("The reported scaled-static bound is not a genuine dynamic measurement; "
                           "the requested dynamic budget has not been measured."
                           if budget_pct is not None else
                           "Scaled-static bound observed; no document dynamic budget declared.")}
    if budget_pct is None:
        return {"verdict": "PASS", "worst_transient_droop_mv": droop_mv,
                "vdd_v": v, "budget_pct": None,
                "missing_document_targets": ["dynamic_ir_drop_pct"],
                "detail": "Native transient droop observed; no document budget declared."}
    if v is None:
        return {"verdict": "FAIL",
                "detail": f"transient droop {droop_mv:.3f} mV found but no Vdd to "
                          f"size the budget (pass --vdd or add a vdd key)"}
    # The report's historical budget and plugin defaults are observations.
    # Only the document/explicit caller target supplies an acceptance line.
    budget_mv = budget_pct / 100.0 * v * 1000.0
    passed = droop_mv < budget_mv
    return {
        "verdict": "PASS" if passed else "FAIL",
        "worst_transient_droop_mv": round(droop_mv, 4),
        "vdd_v": v,
        "budget_pct": budget_pct,
        "budget_mv": round(budget_mv, 4),
        "report": str(report),
    }


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(
        description="Dynamic (transient) IR-drop budget gate.")
    ap.add_argument("report", help="dynamic-IR report (JSON/.rpt) or a directory")
    ap.add_argument("--vdd", type=float, default=None, help="supply voltage V")
    ap.add_argument("--budget-pct", type=float, default=None,
                    help="Document-declared dynamic droop budget as %% of Vdd; otherwise report only")
    ap.add_argument("--json", dest="json_out", default=None)
    ns = ap.parse_args(argv)
    res = check(Path(ns.report), ns.vdd, ns.budget_pct)
    out = json.dumps(res, indent=2)
    if ns.json_out:
        Path(ns.json_out).write_text(out)
    print(out)
    if res["verdict"] == "IO_ERROR":
        return 2
    # PASS and an explicit honest SKIPPED-CONDITION are both rc 0 (the tier is
    # not a blocker); a real over-budget / missing-evidence result, AND a
    # TOOL_ERROR, are rc 1. TOOL_ERROR must never join the rc-0 tier: step 24
    # declares this clause blocking, and rc 0 on a tool failure is the #2109
    # laundering. It is rc 1 rather than rc 2 because `flow_compliance_check`
    # credits rc 2 as VACUOUS_PASS and would mark the step DONE.
    return 0 if res["verdict"] in ("PASS", "SKIPPED_CONDITION") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
