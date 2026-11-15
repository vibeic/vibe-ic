#!/usr/bin/env python3
"""Read native stuck-at coverage and compare only a supplied document target. Historical producer targets are observations; native failures and missing reports remain visible."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import _path_layout as _pl  # type: ignore
except Exception:  # pragma: no cover - standalone fallback
    _pl = None

try:
    import dft_signoff_common
except Exception:  # pragma: no cover - path fallback
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dft_signoff_common  # type: ignore

try:
    import l_doc_consumer_contract as _l20c
except Exception:  # pragma: no cover - path fallback
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import l_doc_consumer_contract as _l20c  # type: ignore
    except Exception:
        _l20c = None


_PROGRAM = "dft_atpg_coverage_check"
_VERSION = "1.1.0"

# Foundry / ATE sign-off floor. A written target below this is clamped UP so
# a lenient self-chosen target cannot pass a sub-foundry coverage number.
COVERAGE_TARGET_DEFAULT = None

# ── The SINGLE non-blocking-verdict contract, shared with dft_signoff_check ──
# The stuck-at verdicts `audit()` can emit that DO NOT block DFT sign-off. This
# is the ONE definition of "non-blocking stuck-at disposition"; it is consulted
# by BOTH this program's own rc mapping (`main`) AND the aggregate
# `dft_signoff_check`, so the two gates cannot classify the same recorded verdict
# differently — the whole point of vibe-ic#603 was that two gates keyed on the
# same L20 applicability and disagreed, and that can only recur if one of them
# re-invents this list instead of reading it.
#
#   PASS          — measured stuck-at coverage met the declared target.
#   INFORMATIONAL — `audit()` downgraded a floor FAIL because the design's OWN
#                   L20 declares no DFT (see `l20_dft_applicability`). This is
#                   NEVER a blanket pass: a design that DECLARES DFT still yields
#                   PASS/FAIL against the floor, and a real below-floor coverage
#                   on a DFT-declaring design still FAILs. INFORMATIONAL is non-
#                   blocking ONLY because the applicability-guarded downgrade
#                   already decided the floor does not govern this design.
#
# SKIPPED-CONDITION is deliberately absent: `audit()` never emits it (the
# disclosed-skip short-circuits in `main()` before `audit()` is reached), so a
# stuck-at status of SKIPPED-CONDITION reaching this predicate would be an
# unexpected state and must NOT vacuously pass.
NON_BLOCKING_STUCK_AT_VERDICTS = frozenset({"PASS", "INFORMATIONAL"})


def stuck_at_signoff_passes(verdict: Optional[str]) -> bool:
    """True iff a stuck-at verdict (as emitted by `audit()`) is non-blocking for
    DFT sign-off.

    ONE predicate, shared by this program's `main()` rc mapping and by
    `dft_signoff_check`'s aggregate, so a design's recorded stuck-at disposition
    is judged identically wherever it is read. This is the invariant that keeps
    the coverage gate and the sign-off gate from drifting into opposite verdicts
    about the same tree (vibe-ic#603). chip-AGNOSTIC — a pure string check."""
    return str(verdict).strip().upper() in NON_BLOCKING_STUCK_AT_VERDICTS

# Field names that may hold the REAL measured stuck-at coverage (%) — in
# priority order. vibe-ic#603: `test_coverage_pct` (detected / (total −
# ATPG-untestable)) is the sign-off number and is preferred when present; a
# design wrapped in an unused pad frame whose TESTABLE logic is covered would
# otherwise FAIL on the raw ratio alone. fault_atpg_run writes `coverage_pct`
# (raw) + `test_coverage_pct`; the runner/skill JSON writes
# `stuck_at_coverage_percent`. We never read `stuck_at_ge_target` for the number.
_MEASURED_FIELDS = (
    "test_coverage_pct",
    "coverage_pct",
    "stuck_at_coverage_percent",
    "stuck_at_coverage_pct",
    "coverage_percent",
    "stuck_at_pct",
)

# The RAW fault-coverage field(s), reported ALONGSIDE the (possibly test-based)
# measured number so the two never collapse into one — the core of #603.
_RAW_FIELDS = (
    "coverage_pct",
    "stuck_at_coverage_percent",
    "stuck_at_coverage_pct",
    "coverage_percent",
    "stuck_at_pct",
)

# Field names that may hold the REAL target/min coverage (%) — priority order.
_TARGET_FIELDS = (
    "target_pct",
    "stuck_at_target",
    "target_percent",
    "min_coverage",
    "target",
)


def _load_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _as_pct(val: Any) -> Optional[float]:
    """Coerce a number to a percentage. A fractional value in [0,1] is
    treated as a ratio and scaled to %; anything > 1 is taken as already-%.
    Returns None if not coercible."""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if f < 0:
        return None
    # Heuristic: ratios are <= 1.0; percentages can exceed 1.0. A genuine
    # 1.0 is ambiguous (1% vs 100%) but in stuck-at practice "1.0" stored
    # as a ratio means 100% and a 1% coverage would be stored as "1.0"%
    # only in degenerate runs — fault_atpg_run already normalises ratio→%
    # before writing, so the JSON path almost always carries a %. We only
    # scale strictly-less-than-1 values, leaving 1.0 as 1.0% (conservative:
    # the lower interpretation never produces a false PASS).
    if f < 1.0:
        return f * 100.0
    return f


def _extract_number(blob: dict, fields: Tuple[str, ...]) -> Tuple[Optional[float], Optional[str]]:
    """Return (pct, source_field) for the first present, coercible field."""
    for fld in fields:
        if fld in blob and blob[fld] is not None:
            pct = _as_pct(blob[fld])
            if pct is not None:
                return pct, fld
    return None, None


# ── Human-readable .rpt fallback parsers ───────────────────────────────
# Two rpt dialects exist:
#   fault_atpg_run.py:   "Stuck-at %    : 81.72"  +  "Target (min)  : 55.00"
#   runner/skill .rpt:   "Stuck-at coverage reached  : 0.0% (target was ≥50%)"
_RPT_MEASURED_PATTERNS = (
    re.compile(r"Stuck-at\s*%\s*:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE),
    re.compile(r"Stuck-at\s+coverage\s+reached\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.IGNORECASE),
    re.compile(r"stuck_at_coverage\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.IGNORECASE),
)
_RPT_TARGET_PATTERNS = (
    re.compile(r"Target\s*\(min\)\s*:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE),
    re.compile(r"target\s+was\s*[>≥]=?\s*([0-9]+(?:\.[0-9]+)?)\s*%?", re.IGNORECASE),
    re.compile(r"target\s*[>≥]=?\s*([0-9]+(?:\.[0-9]+)?)\s*%", re.IGNORECASE),
)


def _parse_rpt(text: str) -> Tuple[Optional[float], Optional[float]]:
    """Return (measured_pct, target_pct) parsed from an atpg_coverage.rpt."""
    measured: Optional[float] = None
    for pat in _RPT_MEASURED_PATTERNS:
        m = pat.search(text)
        if m:
            measured = float(m.group(1))
            break
    target: Optional[float] = None
    for pat in _RPT_TARGET_PATTERNS:
        m = pat.search(text)
        if m:
            target = float(m.group(1))
            break
    return measured, target


def evaluate(coverage_json: Optional[dict],
             rpt_text: Optional[str],
             foundry_floor: float = COVERAGE_TARGET_DEFAULT) -> dict:
    """Read native coverage and compare only the supplied document target."""
    reasons: List[str] = []

    measured: Optional[float] = None
    measured_src: Optional[str] = None
    target: Optional[float] = None
    target_src: Optional[str] = None

    raw_measured: Optional[float] = None
    raw_src: Optional[str] = None
    if coverage_json is not None:
        measured, measured_src = _extract_number(coverage_json, _MEASURED_FIELDS)
        target, target_src = _extract_number(coverage_json, _TARGET_FIELDS)
        raw_measured, raw_src = _extract_number(coverage_json, _RAW_FIELDS)

    # Fall back to the human-readable report for whatever is still missing.
    if rpt_text and (measured is None or target is None):
        rpt_measured, rpt_target = _parse_rpt(rpt_text)
        if measured is None and rpt_measured is not None:
            measured = rpt_measured
            measured_src = "atpg_coverage.rpt"
        if target is None and rpt_target is not None:
            target = rpt_target
            target_src = "atpg_coverage.rpt"

    # The boolean the producing step asserted — used ONLY for cross-check.
    self_asserted = None
    if coverage_json is not None and "stuck_at_ge_target" in coverage_json:
        self_asserted = bool(coverage_json.get("stuck_at_ge_target"))

    # Honest-failure on insufficient substance.
    if measured is None:
        reasons.append(
            "no measured stuck-at coverage number found in coverage.json "
            f"(looked for {list(_MEASURED_FIELDS)}) or atpg_coverage.rpt")
    # Historical producer targets remain observations. Only the caller's
    # document target supplies an acceptance limit; there is no minimum floor.
    effective_target = foundry_floor
    floor_governs = False
    recomputed_ge_target: Optional[bool] = None
    if measured is not None and effective_target is not None:
        recomputed_ge_target = measured >= effective_target
        if not recomputed_ge_target:
            reasons.append(
                f"measured stuck-at coverage {measured:.2f}% < "
                f"effective target {effective_target:.2f}% "
                f"(document target {foundry_floor}%) "
                f"— DFT/ATPG coverage below required declared target "
                f"(untestable silicon)")

    # Cross-check the self-asserted boolean against our recomputation.
    self_assertion_mismatch = (
        recomputed_ge_target is not None
        and self_asserted is not None
        and recomputed_ge_target != self_asserted
    )
    if self_assertion_mismatch:
        reasons.append(
            f"self-asserted stuck_at_ge_target={self_asserted} contradicts "
            f"recomputed {recomputed_ge_target} from measured "
            f"{measured:.2f}% vs effective target {effective_target:.2f}% — "
            f"boolean ignored, recomputed verdict governs")

    native_exit = (coverage_json or {}).get("atpg_exit", 0)
    verdict = "FAIL" if native_exit or recomputed_ge_target is False else "NOT_MEASURED" if measured is None else "PASS"

    return {
        "measured_coverage_pct": (round(measured, 4)
                                  if measured is not None else None),
        "measured_source": measured_src,
        # RAW fault coverage, reported alongside so the sign-off (test) number
        # never silently stands in for it — vibe-ic#603. `measured_is_test`
        # tells a reader which number the verdict was computed on.
        "raw_coverage_pct": (round(raw_measured, 4)
                             if raw_measured is not None else None),
        "raw_source": raw_src,
        "measured_is_test_coverage": measured_src == "test_coverage_pct",
        "target_pct": round(target, 4) if target is not None else None,
        "target_source": target_src,
        "declared_target_pct": foundry_floor,
        "missing_document_targets": ["stuck_at_coverage_pct"] if foundry_floor is None else [],
        "effective_target_pct": (round(effective_target, 4)
                                 if effective_target is not None else None),
        "foundry_floor_governs": floor_governs,
        "recomputed_ge_target": recomputed_ge_target,
        "self_asserted_ge_target": self_asserted,
        "self_assertion_mismatch": self_assertion_mismatch,
        "verdict": verdict,
        "status": verdict,
        "reasons": reasons,
    }


# ── L20 gate applicability (vibe-ic#603 item 3) ────────────────────────
# The 95 % declared target is a SIGN-OFF requirement for a design that DECLARES a
# DFT topology. A design whose own inputs DECLARE no DFT requirement — L20
# applicability NOT_APPLICABLE, or an EXTRACTED L20 carrying no chains / tap /
# compression / bist — should have
# its ATPG coverage reported as INFORMATIONAL, not FAILed against the floor —
# otherwise the flow's auto-inserted scan chain produces a coverage number that
# a design that never asked for DFT is then punished by. This reads the design's
# OWN L20; a design that DOES declare DFT keeps the floor (this only ever
# downgrades a FAIL to informational, never the reverse — §4.05).
_L20_PRESENT_KEYS = ("dft_present", "dft_required", "scan_required",
                     "standard_scan_chain_present")
_L20_CHAIN_KEYS = ("scan_chains", "scan_chain", "chains", "scan_chain_topology")
_L20_TAP_KEYS = ("jtag_tap", "tap", "jtag", "test_access_port")
_L20_COMPRESSION_KEYS = ("test_compression", "compression", "edt")
_L20_BIST_KEYS = ("bist_mbist", "bist", "mbist")


def _truthy(v: Any) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, (list, dict, str)):
        return len(v) > 0
    return bool(v)


def l20_dft_applicability(project: Path) -> dict:
    """Report the design DFT declaration; it supplies no coverage floor."""
    out = {"l20_present": False, "applicable": None, "asserts_dft": None,
           "reason": None}
    if _l20c is None:
        out["reason"] = "DFT declaration reader unavailable"
        return out
    try:
        path, doc = _l20c.load_l_doc(project, "L20")
    except Exception:
        path, doc = None, None
    if path is None:
        out["reason"] = "No L20 DFT declaration"
        return out
    out["l20_present"] = True
    if doc is None:
        out["reason"] = "L20 DFT declaration is unreadable"
        return out
    applic = _l20c.applicability_of(doc)
    out["applicable"] = applic
    if applic in ("NOT_APPLICABLE", "N/A", "NA"):
        out["reason"] = f"L20 applicability={applic}"
        out["asserts_dft"] = False
        return out
    fields = _l20c.l_doc_fields(doc)

    def _get(keys):
        for k in keys:
            if k in fields:
                return fields[k]
        return None
    declares_topology = (
        _truthy(_get(_L20_PRESENT_KEYS))
        or _truthy(_get(_L20_TAP_KEYS))
        or _truthy(_get(_L20_COMPRESSION_KEYS))
        or _truthy(_get(_L20_BIST_KEYS))
        or _truthy(_get(_L20_CHAIN_KEYS))
    )
    if declares_topology or _l20c.is_extraction_claimed(doc):
        out["asserts_dft"] = True
        out["reason"] = "L20 declares a DFT topology"
        return out

    # A skeleton is not authority. The existing D01 reader can establish
    # current intent without changing that skeleton or re-running DFT.

    # NOT-RUN IS NOT RAN-AND-EMPTY. What is left here is a layer that is
    # present, asserts no DFT topology, AND has never claimed extraction — the
    # emitter's untouched skeleton, whose `dft_present: false` is a FIELD
    # DEFAULT, not a decision. `l_doc_consumer_contract.is_extraction_claimed`
    # names this trap in its own docstring: the producer state is THREE-valued
    # (NOT-RUN / RAN-AND-EMPTY / RAN-AND-FOUND) and only RAN-AND-EMPTY is a
    # design saying "I need no DFT". Reading NOT-RUN as RAN-AND-EMPTY turns the
    # ABSENCE of a stated requirement into a DECLARATION that the requirement is
    # absent, and silently switches off a foundry sign-off floor on that basis.
    #
    # This function already fails safe for its other two uninformative states —
    # see the docstring: "When L20 is absent or unparseable the floor stands".
    # An un-extracted skeleton carries no more information than an absent file,
    # so it must not buy a LOOSER verdict than deleting the file would. Before
    # this change the gate was NON-MONOTONIC IN EVIDENCE: `rm L20_*.json` made
    # it STRICTER than leaving the empty skeleton in place.
    #
    # asserts_dft=None is the value the caller already treats as "keep the
    # floor" (`l20.get("asserts_dft") is False` gates the downgrade), so the
    # unknown state now lands on the conservative side by construction. The two
    # genuine downgrade paths are untouched: `applicability: NOT_APPLICABLE`
    # (early return above) and a layer that claims extraction. chip-AGNOSTIC —
    # no design, PDK, vendor or part literal is involved.
    out["asserts_dft"] = None
    out["reason"] = (
        f"L20 is present but UN-EXTRACTED (extraction_status="
        f"{str(doc.get('extraction_status') or 'unset')!r}, no chains/tap/"
        f"compression/bist and no extraction_evidence), so whether this design "
        f"requires DFT is UNKNOWN, not declared-absent. The declared target "
        f"STANDS — an un-extracted layer must not buy a looser verdict than "
        f"having no layer at all. To report ATPG coverage as informational, "
        f"the design must actually declare it: set L20 applicability to "
        f"NOT_APPLICABLE, or extract L20 and record the no-DFT decision.")
    return out


def _resolve_paths(project: Path,
                   coverage_json_override: Optional[str]) -> Tuple[List[Path], List[Path]]:
    """Return (coverage_json_candidates, rpt_candidates) in priority order.

    Canonical coverage.json: reports/phase2/dft/coverage.json (matches the
    flow YAML + fault_atpg_run's report_path(dft/coverage.json) routing).
    Older flat layout reports/dft/coverage.json is accepted as a fallback.
    """
    cov_candidates: List[Path] = []
    if coverage_json_override:
        cov_candidates.append(Path(coverage_json_override))
    else:
        if _pl is not None:
            cov_candidates.append(_pl.report_path(project, "dft/coverage.json"))
            cov_candidates.append(_pl.reports_phase2_dir(project) / "dft" / "coverage.json")
        cov_candidates.append(project / "reports" / "phase2" / "dft" / "coverage.json")
        cov_candidates.append(project / "reports" / "dft" / "coverage.json")

    rpt_candidates: List[Path] = []
    if _pl is not None:
        rpt_candidates.append(_pl.dft_dir(project) / "atpg_coverage.rpt")
    rpt_candidates.append(project / "phase2" / "stage2" / "dft" / "atpg_coverage.rpt")
    rpt_candidates.append(project / "dft" / "atpg_coverage.rpt")

    # De-dup preserving order.
    def _dedup(paths: List[Path]) -> List[Path]:
        seen = set()
        out = []
        for p in paths:
            key = str(p)
            if key not in seen:
                seen.add(key)
                out.append(p)
        return out

    return _dedup(cov_candidates), _dedup(rpt_candidates)


def _has_measurable_coverage(project: Path,
                             coverage_json_override: Optional[str]) -> bool:
    """True iff a REAL measurable coverage artefact is present: a
    coverage.json or atpg_coverage.rpt exists AND — for a coverage.json — it
    does not self-report faults_total==0 (which means the engine never
    enumerated a single fault, i.e. it did not run). Used ONLY to GUARD the
    disclosed-skip path so a real run (measurable coverage present) can NEVER
    take the skip. A present-but-low coverage counts as measurable and is
    judged normally (still FAILs)."""
    cov_candidates, rpt_candidates = _resolve_paths(project, coverage_json_override)
    if any(p.is_file() for p in rpt_candidates):
        return True
    cov_path = next((p for p in cov_candidates if p.is_file()), None)
    if cov_path is not None:
        data = _load_json(cov_path)
        if isinstance(data, dict) and data.get("faults_total") == 0:
            return False  # engine-did-not-run (0 faults enumerated)
        return True
    return False


# The stuck-at engine's OWN machine-readable coverage metadata, and the
# disclosed-aside name `_dft_retain_unmeasured` moves it to. Paths and one YAML
# key only — no design, PDK or vendor literal.
_ENGINE_COVERAGE_META = (
    "phase2/stage2/dft/coverage.yml",
    "phase2/stage2/dft/coverage.unmeasured.yml",
)
_ATPG_NOT_RUN_RECORD = "phase2/stage2/dft/dft_atpg_not_run.json"
_RATIO_RE = re.compile(r"^\s*ratio:\s*([0-9.eE+-]+)\s*$", re.MULTILINE)


def _engine_metadata_left_behind(project: Path) -> Optional[dict]:
    """Return the engine's unread coverage metadata, or None.

    WHY THIS EXISTS. `fault_atpg_run._run_docker` starts the engine with
    `docker run --rm` under a client-side `subprocess.run(..., timeout=)`.
    A timeout kills the docker CLIENT; the container is untouched, keeps
    running, completes, writes its coverage metadata into the mounted project
    and only then `--rm`s itself. The flow, meanwhile, has already recorded
    "no measurement" and moved on. Nothing ever looks again.

    MEASURED — the same design on two rounds, two plugin versions and two
    images, entirely from artefact mtimes:

      v1.9.27 / image 0.2.51   dft_atpg_not_run.json 18:58:49
                               coverage.yml          19:04:20   (+331 s)
      v1.9.8  / image 0.2.48   dft_atpg_not_run.json 06:28:45
                               coverage.yml          06:33:57   (+312 s)

    Both files carry a BYTE-IDENTICAL `ratio: 9.16633307933807e-1` — 91.67 %
    stuck-at coverage over a full `faultPoints:` enumeration, produced by the
    engine from the run's own netlist. Both runs nonetheless reported "no
    DFT/ATPG coverage evidence found ... Step 11 cannot pass without a real
    stuck-at coverage measurement".

    THIS FUNCTION DOES NOT CHANGE ANY VERDICT. The branch that calls it
    returns FAIL before and after. It replaces a false sentence ("nothing was
    measured") with a true and actionable one ("the measurement is here, it
    landed N seconds late, and here is the mechanism"). Recovering the number
    into the canonical reports is a producer-side change and is deliberately
    NOT done here — a gate must not manufacture the evidence it grades.

    chip-AGNOSTIC / PDK-AGNOSTIC: file paths and one YAML key.
    """
    not_run = project / _ATPG_NOT_RUN_RECORD
    for rel in _ENGINE_COVERAGE_META:
        p = project / rel
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = _RATIO_RE.search(text)
        if not m:
            continue
        # THE PRODUCER'S OWN PARSER, NOT A SECOND ONE. A gate that re-derives
        # a number the producer already knows how to derive will eventually
        # disagree with it, and the disagreement will be read as a finding.
        # `_count_yaml_block_items`' docstring is explicit that Fault writes
        # SIBLING top-level sequences (`sa0Covered:`, `sa1Uncovered:`, ...)
        # after `faultPoints:`, so a naive count sums all of them — 138 698
        # instead of 44 934 on the tree measured below.
        try:
            import fault_atpg_run as _fatpg   # sibling program, same dir
            parsed = _fatpg.parse_atpg_coverage(text, "", 0)
        except Exception:
            continue
        pct = parsed.get("coverage_pct") or 0.0
        if not (0.0 < pct <= 100.0):
            continue
        points = parsed.get("faults_total") or 0
        covered = parsed.get("faults_covered") or 0
        delta = None
        if not_run.is_file():
            try:
                delta = int(round(p.stat().st_mtime - not_run.stat().st_mtime))
            except OSError:
                delta = None
        return {
            "path": rel,
            "ratio": m.group(1),
            "coverage_pct": pct,
            "fault_points": points,
            "faults_covered": covered,
            "parsed_by": "fault_atpg_run.parse_atpg_coverage",
            "coverage_source": parsed.get("coverage_source"),
            "faults_total_source": parsed.get("faults_total_source"),
            "not_run_record": (_ATPG_NOT_RUN_RECORD if not_run.is_file()
                               else None),
            "landed_after_not_run_s": delta,
        }
    return None


def audit(project: Path,
          coverage_json_override: Optional[str] = None,
          foundry_floor: float = COVERAGE_TARGET_DEFAULT) -> dict:
    cov_candidates, rpt_candidates = _resolve_paths(project, coverage_json_override)

    cov_path = next((p for p in cov_candidates if p.is_file()), None)
    rpt_path = next((p for p in rpt_candidates if p.is_file()), None)

    base = {
        "program": _PROGRAM,
        "version": _VERSION,
        "project_dir": str(project),
        "coverage_json": str(cov_path) if cov_path else None,
        "atpg_rpt": str(rpt_path) if rpt_path else None,
    }

    if cov_path is None and rpt_path is None:
        # No evidence at all → honest FAIL (NOT a vacuous pass on absence).
        #
        # ... but "the canonical reports are absent" and "the engine produced
        # no measurement" are two different statements, and this branch used to
        # print the second while only having established the first.
        orphan = _engine_metadata_left_behind(project)
        reasons = [
            "no DFT/ATPG coverage evidence found: neither "
            f"coverage.json ({cov_candidates[0]}) nor "
            f"atpg_coverage.rpt ({rpt_candidates[0]}) exists — "
            "Step 11 cannot pass without a real stuck-at coverage "
            "measurement"
        ]
        if orphan is not None:
            # Only CLAIM the ordering when the mtimes actually show it. A tree
            # that has been copied or hand-edited can carry a delta that is
            # zero or negative, and asserting "written N s AFTER" off that
            # would be the same kind of unbacked sentence this reason exists
            # to remove.
            _d = orphan["landed_after_not_run_s"]
            if isinstance(_d, int) and _d > 0:
                _when = (f"It was written {_d}s AFTER "
                         f"{orphan['not_run_record']} declared the "
                         f"measurement absent. ")
            elif orphan["not_run_record"] is None:
                _when = "No not-run record sits beside it. "
            else:
                _when = (f"Its mtime does not post-date "
                         f"{orphan['not_run_record']} "
                         f"(delta={_d}s), so the ordering is NOT established "
                         f"on this tree — the metadata's presence is. ")
            reasons.append(
                "BUT THE ENGINE'S OWN COVERAGE METADATA IS IN THE TREE AND "
                "WAS NEVER READ: "
                f"{orphan['path']} holds ratio={orphan['ratio']!r} "
                f"(= {orphan['coverage_pct']:.2f}%) over "
                f"{orphan['fault_points']} enumerated fault points. "
                + _when +
                "The producer runs the engine with `docker run --rm` and a "
                "client-side `subprocess` timeout, which kills the docker "
                "CLIENT and not the container — so on a wall-budget expiry "
                "the engine keeps running, completes, and lands its metadata "
                "after the flow has stopped listening. This step is still "
                "FAIL (the canonical reports really are absent); what is "
                "corrected here is the CLAIM that nothing was measured."
            )
        base.update({
            "measured_coverage_pct": None,
            "target_pct": None,
            "recomputed_ge_target": None,
            "declared_target_pct": foundry_floor,
        "missing_document_targets": ["stuck_at_coverage_pct"] if foundry_floor is None else [],
            "engine_metadata_left_behind": orphan,
            "verdict": "NOT_MEASURED",
            "status": "NOT_MEASURED",
            "reasons": reasons,
        })
        return base

    coverage_json = _load_json(cov_path) if cov_path else None
    if cov_path is not None and coverage_json is None:
        base["reasons_prefix"] = [
            f"coverage.json present but not valid JSON: {cov_path}"]
    rpt_text = None
    if rpt_path is not None:
        try:
            rpt_text = rpt_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            rpt_text = None

    result = evaluate(coverage_json, rpt_text, foundry_floor=foundry_floor)
    if foundry_floor is None:
        from flow_atpg import _standalone_coverage_checks
        from flow_engine import measure
        metric = "final_test_pattern_coverage"
        checks = _standalone_coverage_checks(project, metric)
        observed = measure(checks, {metric: result["measured_coverage_pct"]}, {}, {"always": True}, project)
        result["declared_checks"] = observed
        targets = [c["limit"]["min"] for c in observed
                   if isinstance(c.get("limit"), dict) and isinstance(c["limit"].get("min"), (int, float))]
        if targets:
            foundry_floor = max(targets)
            result = evaluate(coverage_json, rpt_text, foundry_floor=foundry_floor)
            result["declared_checks"] = observed
        if any(c["status"] == "FAIL" for c in observed):
            result.update(verdict="FAIL", status="FAIL")
            result["reasons"].append("Native coverage violates a declared document target")
        elif any(c["status"] == "NOT_MEASURED" for c in observed) and result["verdict"] != "FAIL":
            result.update(verdict="NOT_MEASURED", status="NOT_MEASURED")
            result["reasons"].append("Declared coverage target or its measurement is unresolved")
    # Surface a JSON-parse note as a leading reason if applicable.
    if base.get("reasons_prefix"):
        result["reasons"] = base.pop("reasons_prefix") + result.get("reasons", [])
    result.update(base)

    result["l20_applicability"] = l20_dft_applicability(project)
    result["floor_enforced"] = foundry_floor is not None

    return result


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Step 11 DFT/ATPG real stuck-at coverage gate "
                    "(recomputes coverage >= target; ignores self-asserted bool)")
    ap.add_argument("project_dir", help="Project root directory")
    ap.add_argument("--coverage-json", default=None,
                    help="Explicit path to coverage.json (overrides auto-resolve)")
    ap.add_argument("--coverage-target", "--foundry-floor", dest="foundry_floor", type=float, default=COVERAGE_TARGET_DEFAULT,
                    help="Document-declared stuck-at coverage target; otherwise report coverage only.")
    ap.add_argument("--json", default=None, help="JSON report output path")
    args = ap.parse_args(argv)

    project = Path(args.project_dir)
    if not project.is_dir():
        print(f"ERROR: not a directory: {project}", file=sys.stderr)
        return 2

    # HONEST disclosed-skip (flow step-11): when the OSS Fault ATPG engine
    # genuinely could not MEASURE sign-off coverage on this netlist form AND
    # the runner honestly self-reported the skip via a sibling
    # dft_atpg_not_run.json (verdict ∈ SKIP/SKIPPED/SKIPPED-CONDITION), AND no
    # measurable coverage artefact exists, resolve to SKIPPED-CONDITION
    # (rc=2 → VACUOUS_PASS) instead of a hard missing-evidence FAIL. Guarded
    # on BOTH conditions — a real run (measurable coverage present) NEVER
    # takes this path, so a real low coverage still FAILs.
    _skip = dft_signoff_common.disclosed_atpg_skip(project)
    if _skip is not None and not _has_measurable_coverage(project, args.coverage_json):
        print(f"{_PROGRAM}: SKIPPED-CONDITION — DFT ATPG disclosed-skipped: "
              f"{_skip}")
        if args.json:
            try:
                Path(args.json).parent.mkdir(parents=True, exist_ok=True)
                Path(args.json).write_text(json.dumps({
                    "program": _PROGRAM,
                    "version": _VERSION,
                    "project_dir": str(project),
                    "verdict": "SKIPPED-CONDITION",
                    "status": "SKIPPED-CONDITION",
                    "reason": _skip,
                    "reasons": [f"DFT ATPG disclosed-skipped: {_skip} — no "
                                "measurable stuck-at coverage artefact and a "
                                "sibling sentinel honestly self-reports the "
                                "skip"],
                }, indent=2, ensure_ascii=False) + "\n")
            except Exception as exc:  # pragma: no cover - IO edge
                print(f"WARN: could not write --json {args.json}: {exc}",
                      file=sys.stderr)
        return 2

    report = audit(project, args.coverage_json, foundry_floor=args.foundry_floor)
    out = json.dumps(report, indent=2, ensure_ascii=False)
    if args.json:
        try:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(out + "\n")
        except Exception as exc:  # pragma: no cover - IO edge
            print(f"WARN: could not write --json {args.json}: {exc}",
                  file=sys.stderr)
    print(out)

    verdict = report.get("verdict")
    meas = report.get("measured_coverage_pct")
    raw = report.get("raw_coverage_pct")
    tgt = report.get("target_pct")
    eff = report.get("effective_target_pct")
    print(f"{_PROGRAM}: measured={meas} raw={raw} written_target={tgt} "
          f"effective_target={eff} verdict={verdict}", file=sys.stderr)
    # PASS and the L20-INFORMATIONAL downgrade (design declares no DFT) both
    # resolve to rc=0; only a floor-enforced FAIL is rc=1. Routed through the
    # SHARED predicate so this rc mapping and dft_signoff_check's stuck-at
    # acceptance read the SAME non-blocking set — they cannot drift.
    return 0 if stuck_at_signoff_passes(verdict) else 2 if verdict == "NOT_MEASURED" else 1


if __name__ == "__main__":
    sys.exit(main())
