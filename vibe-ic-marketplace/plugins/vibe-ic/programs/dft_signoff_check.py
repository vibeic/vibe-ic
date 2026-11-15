#!/usr/bin/env python3
"""Read native DFT measurements against document-declared targets. Coverage without a target is reported, with no plugin floor."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

try:
    import _path_layout as _pl  # type: ignore
except Exception:  # pragma: no cover - standalone fallback
    _pl = None

# Sibling checker — reused as a library (recompute + foundry floor).
try:
    import dft_atpg_coverage_check as _sa
except Exception:  # pragma: no cover - path fallback
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dft_atpg_coverage_check as _sa  # type: ignore

try:
    import dft_signoff_common
except Exception:  # pragma: no cover - path fallback
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dft_signoff_common  # type: ignore

try:
    import fault_scan_chain_insert as _scan
    import l_doc_consumer_contract as _ldoc
except Exception:  # pragma: no cover - path fallback
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fault_scan_chain_insert as _scan  # type: ignore
    import l_doc_consumer_contract as _ldoc  # type: ignore

_PROGRAM = "dft_signoff_check"
_VERSION = "1.1.0"

COVERAGE_TARGET_DEFAULT = None
TRANSITION_TARGET_DEFAULT = None


def _load_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _coverage_json_path(project: Path, override: Optional[str]) -> Optional[Path]:
    if override:
        p = Path(override)
        return p if p.is_file() else None
    cands = []
    if _pl is not None:
        cands.append(_pl.report_path(project, "dft/coverage.json"))
        cands.append(_pl.reports_phase2_dir(project) / "dft" / "coverage.json")
    cands.append(project / "reports" / "phase2" / "dft" / "coverage.json")
    cands.append(project / "reports" / "dft" / "coverage.json")
    return next((p for p in cands if p.is_file()), None)


def _bsdl_plan_path(project: Path, override: Optional[str]) -> Optional[Path]:
    if override:
        p = Path(override)
        return p if p.is_file() else None
    cands = []
    if _pl is not None:
        cands.append(_pl.report_path(project, "dft/bsdl_plan.json"))
        cands.append(_pl.reports_phase2_dir(project) / "dft" / "bsdl_plan.json")
    cands.append(project / "reports" / "phase2" / "dft" / "bsdl_plan.json")
    cands.append(project / "reports" / "dft" / "bsdl_plan.json")
    return next((p for p in cands if p.is_file()), None)


def _dft_inputs_absent(project: Path,
                       coverage_json_override: Optional[str]) -> bool:
    """True iff NONE of the DFT sign-off inputs are present: no coverage.json,
    no atpg_coverage.rpt, and no scan_netlist.v. Used ONLY to GUARD the
    disclosed-skip path so a real run (ANY real DFT input present) is judged
    normally — a real low coverage still FAILs."""
    cov_candidates, rpt_candidates = _sa._resolve_paths(project,
                                                        coverage_json_override)
    if any(p.is_file() for p in cov_candidates):
        return False
    if any(p.is_file() for p in rpt_candidates):
        return False
    scan_cands = []
    if _pl is not None:
        scan_cands.append(_pl.dft_dir(project) / "scan_netlist.v")
    scan_cands.append(project / "phase2" / "stage2" / "dft" / "scan_netlist.v")
    if any(p.is_file() for p in scan_cands):
        return False
    return True


# ── sub-check: transition ──────────────────────────────────────────────

#: Step 11's declared at-speed deliverable, spelled as the flow yaml spells it.
#: `fault_atpg_run.run_transition_atpg` writes it and records the same relative
#: path in the coverage record's `plan_file` field.
TRANSITION_PLAN_REL = "phase2/stage2/dft/transition_atpg_plan.md"

#: A plan shorter than this is a placeholder, not a mechanism description.
#: `fault_atpg_run._TRANSITION_PLAN_TEMPLATE` renders well over a kilobyte.
_MIN_PLAN_BYTES = 200


def _resolve_plan(project: Optional[Path], plan_file: Optional[str]):
    """``(path, present)`` for the at-speed plan, or ``(None, None)`` when no
    project root was supplied and nothing can be looked for.

    THE RECORD DOES NOT GET TO OPT OUT. The first cut drove this off the
    record's own ``plan_file`` field alone and returned ``(None, None)`` when
    the field was missing, which made the requirement opt-in BY THE VERY
    DOCUMENT UNDER AUDIT: measured, an ``engine_limited`` record naming
    ``plan_file`` with the plan absent came back FAIL, and the identical record
    with that one key deleted — same empty disk — came back ENGINE_LIMITED.
    Deleting a field from a hand-authored coverage.json defeated the check.

    So the canonical path step 11 declares, :data:`TRANSITION_PLAN_REL`, is the
    fallback. A record that names its own document is still honoured at the
    path it names (``fault_atpg_run.build_transition_report`` sets
    ``plan_file`` on every record it emits, and a project may legitimately keep
    the document elsewhere); a record that names nothing is held to the path
    the flow declares, which is exactly where `fault_atpg_run` writes it.
    """
    if project is None:
        return None, None
    rel = (plan_file or "").strip() or TRANSITION_PLAN_REL
    path = Path(rel)
    if not path.is_absolute():
        path = project / rel
    try:
        # `_TRANSITION_PLAN_TEMPLATE` renders well over a kilobyte, so the
        # floor separates "the document exists" from "a placeholder was
        # touched at the path the record names".
        present = path.is_file() and path.stat().st_size >= _MIN_PLAN_BYTES
    except OSError:
        present = False
    return path, present


def evaluate_transition(coverage_json: Optional[dict],
                        transition_target: float,
                        strict: bool = False,
                        project: Optional[Path] = None) -> dict:
    """Evaluate the transition (at-speed) fault-model sub-check from the
    coverage.json `transition` block (or flat mirror fields). Honest:
      * missing transition record          → FAIL (no evidence)
      * engine_limited + documented reason  → ENGINE_LIMITED (accepted unless
                                              --strict-transition)
      * supported + number >= target        → PASS
      * supported + number < target         → FAIL
      * supported + no number               → FAIL (claimed but unproven)

    THE DOCUMENT BEHIND "DOCUMENTED" (step 11's third declared artefact).
    ENGINE_LIMITED is the tier that lets a design ship with NO at-speed
    coverage number, and the module docstring's own rule for it is "a
    DOCUMENTED OSS engine limitation ... WITH a reason". The document is
    ``phase2/stage2/dft/transition_atpg_plan.md`` — step 11 declares it, the
    fault ATPG runner writes it, and the coverage record names it back in
    ``transition.plan_file``. Nothing opened it, so the "documented" in
    ENGINE_LIMITED rested on a free-text ``reason`` string alone and the
    launch-off-capture mechanism plan the step claims to deliver was never
    checked to exist.

    Scope of the requirement, kept as narrow as the defect:
      * the ENGINE_LIMITED tier ONLY — a measured PASS stands on its number,
        not on a memo;
      * only when a ``project`` is supplied, so the pure-dict callers are
        unchanged.

    It is NOT scoped to records that name a ``plan_file``: see
    :func:`_resolve_plan` for why that made the requirement opt-in by the
    document under audit.
    """
    reasons = []
    if coverage_json is None:
        return {"status": "FAIL",
                "reasons": ["no coverage.json — cannot read a transition "
                            "(at-speed) fault-model record"]}

    block = coverage_json.get("transition")
    if not isinstance(block, dict):
        # Fall back to flat mirror fields if present.
        if "transition_engine_limited" in coverage_json or \
           "transition_coverage_pct" in coverage_json:
            block = {
                "engine_limited": coverage_json.get("transition_engine_limited"),
                "supported": coverage_json.get("transition_supported"),
                "coverage_pct": coverage_json.get("transition_coverage_pct"),
                "target_pct": coverage_json.get("transition_target_pct"),
                "ge_target": coverage_json.get("transition_ge_target"),
                "reason": coverage_json.get("transition_reason"),
            }
        else:
            return {"status": "FAIL",
                    "reasons": ["coverage.json has NO `transition` fault-model "
                                "record — at-speed ATPG was never attempted "
                                "(missing evidence, not a pass)"]}

    target = transition_target
    measured = block.get("coverage_pct")
    engine_limited = bool(block.get("engine_limited"))
    reason = block.get("reason") or ""

    if engine_limited:
        if not reason.strip():
            return {"status": "FAIL", "target_pct": target,
                    "reasons": ["transition marked engine_limited but with NO "
                                "documented reason — undocumented limitation "
                                "cannot be accepted"]}
        if strict:
            return {"status": "FAIL", "target_pct": target,
                    "reasons": [f"--strict-transition: engine-limited "
                                f"transition ATPG not accepted; a real "
                                f"at-speed coverage number is required. "
                                f"({reason})"]}
        plan_path, plan_present = _resolve_plan(project, block.get("plan_file"))
        if plan_present is False:
            return {"status": "FAIL", "target_pct": target,
                    "plan_file": str(plan_path) if plan_path else None,
                    "plan_present": False,
                    "reasons": [
                        f"transition marked engine_limited and accepted on a "
                        f"DOCUMENTED limitation, but the at-speed mechanism "
                        f"plan the record names ({plan_path}) is absent or is "
                        f"under {_MIN_PLAN_BYTES} B — step 11 declares "
                        f"{TRANSITION_PLAN_REL} and the launch-off-capture "
                        f"plan is the whole documentation this tier rests on. "
                        f"({reason})"]}
        return {"status": "ENGINE_LIMITED", "target_pct": target,
                "measured_pct": None,
                "plan_file": str(plan_path) if plan_path else None,
                "plan_present": plan_present,
                "reasons": [f"transition ATPG engine-limited (documented): "
                            f"{reason}"]}

    # Engine claims support → require a real number.
    if measured is None:
        return {"status": "FAIL", "target_pct": target,
                "reasons": ["transition claims engine support but carries NO "
                            "coverage number — unproven, cannot pass"]}
    ge = measured >= target if target is not None else None
    return {
        "status": "FAIL" if ge is False else "PASS",
        "measured_pct": measured,
        "target_pct": target,
        "reasons": ([] if ge is not False else
                    [f"transition coverage {measured:.2f}% < target "
                     f"{target:.2f}% — at-speed coverage below floor"]),
    }


# ── sub-check: BSDL ────────────────────────────────────────────────────

def evaluate_bsdl(bsdl_plan: Optional[dict]) -> dict:
    """Evaluate the BSDL sub-check from bsdl_emit's plan. Honest:
      * missing plan            → FAIL (cannot prove boundary-scan status)
      * N_A (bare core)         → SKIP
      * padded + bsdl_present   → PASS
      * padded + missing bsdl   → FAIL
    """
    if bsdl_plan is None:
        return {"status": "FAIL",
                "reasons": ["no bsdl_plan.json — boundary-scan status unknown; "
                            "run bsdl_emit.py (a padded design must ship a "
                            "BSDL; a bare core is recorded N/A). Missing "
                            "evidence is not a pass."]}
    verdict = bsdl_plan.get("verdict") or bsdl_plan.get("status")
    padded = bsdl_plan.get("padded")
    if verdict == "N_A":
        return {"status": "SKIP", "padded": padded,
                "reasons": ["design is a bare core / no pad ring — boundary "
                            "scan N/A (honest SKIP)"]}
    if verdict == "PASS" and bsdl_plan.get("bsdl_present"):
        return {"status": "PASS", "padded": True,
                "boundary_length": bsdl_plan.get("boundary_length"),
                "reasons": [f"padded design has BSDL "
                            f"({bsdl_plan.get('boundary_length')} boundary "
                            f"cells)"]}
    # padded but FAIL / no bsdl
    return {"status": "FAIL", "padded": padded,
            "reasons": [f"padded design missing a valid BSDL "
                        f"(bsdl verdict={verdict}, "
                        f"bsdl_present={bsdl_plan.get('bsdl_present')})"]}


def evaluate_scan_shift_timing(project: Path) -> dict:
    """Consume the current L20-bound scan-mode SDC when frequency is owed.

    A design without a declared scan frequency has no scan-shift timing
    contract to sign off and is an explicit SKIP. Once L20 declares one, the
    dedicated SDC and the scan-chain receipt are BLOCKING inputs; functional
    timing constraints are never substituted or modified here.
    """
    binding, problems = _scan.load_l20_scan_contract(project)
    if binding is None:
        _path, doc = _ldoc.load_l_doc(project, "L20")
        fields = _ldoc.l_doc_fields(doc) if isinstance(doc, dict) else {}
        chains = fields.get("scan_chains") if isinstance(fields, dict) else []
        declared = any(
            isinstance(chain, dict) and any(
                chain.get(key) not in (None, "") for key in (
                    "frequency_mhz", "shift_frequency_mhz", "shift_freq_mhz"))
            for chain in (chains if isinstance(chains, list) else []))
        if not declared:
            return {"status": "SKIP", "required": False,
                    "reasons": ["L20 declares no scan-shift frequency"]}
        return {"status": "FAIL", "required": True,
                "reasons": problems or ["declared scan timing contract is invalid"]}
    chain = binding.get("chain") or {}
    if chain.get("frequency_mhz") is None:
        return {"status": "SKIP", "required": False,
                "reasons": ["L20 declares no scan-shift frequency"]}
    receipt_path = project / "reports/phase2/dft/scan_chain.json"
    receipt = _load_json(receipt_path)
    if receipt is None:
        return {"status": "FAIL", "required": True,
                "reasons": ["scan_chain.json is missing or unparseable"]}
    if receipt.get("published") is not True:
        return {"status": "FAIL", "required": True,
                "reasons": ["scan_chain.json is not a published scan result"]}
    current, reason = _scan.l20_binding_is_current(project, receipt)
    constraint = receipt.get("scan_mode_constraint")
    if not current:
        return {"status": "FAIL", "required": True,
                "constraint": constraint, "reasons": [reason]}
    return {
        "status": "PASS", "required": True,
        "constraint": constraint,
        "reasons": ["current scan-mode SDC is bound to L20 and consumed by DFT sign-off"],
    }


# ── aggregate ──────────────────────────────────────────────────────────

def audit(project: Path,
          foundry_floor: float = COVERAGE_TARGET_DEFAULT,
          transition_target: float = TRANSITION_TARGET_DEFAULT,
          coverage_json_override: Optional[str] = None,
          bsdl_plan_override: Optional[str] = None,
          strict_transition: bool = False) -> dict:
    cov_path = _coverage_json_path(project, coverage_json_override)
    plan_path = _bsdl_plan_path(project, bsdl_plan_override)
    coverage_json = _load_json(cov_path) if cov_path else None
    bsdl_plan = _load_json(plan_path) if plan_path else None

    # 1) stuck-at (delegated recompute + foundry floor)
    #    The coverage gate ALSO applies L20 applicability: a design whose own
    #    L20 declares no DFT has its below-floor FAIL downgraded to
    #    INFORMATIONAL (see dft_atpg_coverage_check.l20_dft_applicability). We
    #    re-derive NONE of that here — we consume the recorded disposition and
    #    carry `floor_enforced` + `l20_applicability` through so this aggregate
    #    discloses WHY it accepted a non-PASS stuck-at (degrade loudly).
    sa = _sa.audit(project, coverage_json_override, foundry_floor=foundry_floor)
    stuck_at = {
        "status": sa.get("verdict"),
        "measured_pct": sa.get("measured_coverage_pct"),
        "effective_target_pct": sa.get("effective_target_pct"),
        "foundry_floor_pct": sa.get("foundry_floor_pct"),
        "floor_enforced": sa.get("floor_enforced"),
        "l20_applicability": sa.get("l20_applicability"),
        "reasons": sa.get("reasons", []),
    }

    # 2) transition — `project` is passed so the ENGINE_LIMITED tier can
    #    require the at-speed plan document step 11 declares.
    target_error = None
    if transition_target is None:
        from flow_atpg import coverage_target
        try:
            transition_target = coverage_target(project, "early_fault_coverage")
        except ValueError as exc:
            target_error = str(exc)
    transition = evaluate_transition(coverage_json, transition_target,
                                     strict=strict_transition,
                                     project=project)
    if target_error and transition["status"] != "FAIL":
        transition.update(status="NOT_MEASURED", reasons=[target_error])
    # 3) BSDL
    bsdl = evaluate_bsdl(bsdl_plan)
    # 4) scan-shift timing — BLOCKING only when L20 declares a frequency.
    scan_shift_timing = evaluate_scan_shift_timing(project)

    # The stuck-at dimension is non-blocking for exactly the dispositions the
    # coverage gate's OWN rc mapping treats as rc=0 — read from the SINGLE
    # shared predicate, never re-listed here. This is what makes the two gates
    # agree by construction: an INFORMATIONAL disposition the coverage gate
    # emitted (design's L20 declares no DFT) is accepted here for the SAME
    # reason it was rc=0 there, and a real below-floor FAIL still blocks.
    stuck_ok = _sa.stuck_at_signoff_passes(stuck_at["status"])
    trans_ok = transition["status"] in ("PASS", "ENGINE_LIMITED")
    bsdl_ok = bsdl["status"] in ("PASS", "SKIP")
    scan_timing_ok = scan_shift_timing["status"] in ("PASS", "SKIP")

    overall = "PASS" if (stuck_ok and trans_ok and bsdl_ok
                          and scan_timing_ok) else "FAIL"

    return {
        "program": _PROGRAM,
        "version": _VERSION,
        "project_dir": str(project),
        "coverage_json": str(cov_path) if cov_path else None,
        "bsdl_plan": str(plan_path) if plan_path else None,
        "stuck_at": stuck_at,
        "transition": transition,
        "bsdl": bsdl,
        "scan_shift_timing": scan_shift_timing,
        "verdict": overall,
        "status": overall,
    }


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Aggregate DFT sign-off gate: stuck-at + transition "
                    "(at-speed) + BSDL for a padded design.")
    ap.add_argument("project_dir", help="Project root directory")
    ap.add_argument("--coverage-target", "--foundry-floor", dest="foundry_floor", type=float, default=COVERAGE_TARGET_DEFAULT,
                    help=f"Stuck-at foundry floor %% (default "
                         f"{COVERAGE_TARGET_DEFAULT})")
    ap.add_argument("--transition-target", type=float,
                    default=TRANSITION_TARGET_DEFAULT,
                    help=f"Transition (at-speed) target %% (default "
                         f"{TRANSITION_TARGET_DEFAULT})")
    ap.add_argument("--coverage-json", default=None,
                    help="Explicit coverage.json path")
    ap.add_argument("--bsdl-plan", default=None,
                    help="Explicit bsdl_plan.json path")
    ap.add_argument("--strict-transition", action="store_true",
                    help="Demote an engine-limited transition result to FAIL "
                         "(require a real at-speed coverage number)")
    ap.add_argument("--json", default=None, help="JSON report output path")
    args = ap.parse_args(argv)

    project = Path(args.project_dir)
    if not project.is_dir():
        print(f"ERROR: not a directory: {project}", file=sys.stderr)
        return 2

    # HONEST disclosed-skip (flow step-11): when NONE of the DFT sign-off
    # inputs exist (the runner removed atpg_coverage.rpt, left no measurable
    # coverage.json, and renamed scan_netlist.v because the OSS Fault ATPG
    # engine could not measure sign-off coverage) AND a sibling
    # dft_atpg_not_run.json honestly self-reports the skip
    # (verdict ∈ SKIP/SKIPPED/SKIPPED-CONDITION), resolve to SKIPPED-CONDITION
    # (rc=2 → VACUOUS_PASS) instead of a hard missing-evidence FAIL. Guarded
    # on BOTH conditions — any real DFT input present means normal judgment.
    _skip = dft_signoff_common.disclosed_atpg_skip(project)
    if _skip is not None and _dft_inputs_absent(project, args.coverage_json):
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
                                "DFT sign-off inputs and a sibling sentinel "
                                "honestly self-reports the skip"],
                }, indent=2, ensure_ascii=False) + "\n")
            except OSError as exc:  # pragma: no cover - IO edge
                print(f"WARN: could not write --json {args.json}: {exc}",
                      file=sys.stderr)
        return 2

    report = audit(project,
                   foundry_floor=args.foundry_floor,
                   transition_target=args.transition_target,
                   coverage_json_override=args.coverage_json,
                   bsdl_plan_override=args.bsdl_plan,
                   strict_transition=args.strict_transition)

    out = json.dumps(report, indent=2, ensure_ascii=False)
    if args.json:
        try:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(out + "\n")
        except OSError as exc:  # pragma: no cover - IO edge
            print(f"WARN: could not write --json {args.json}: {exc}",
                  file=sys.stderr)
    print(out)

    print(f"{_PROGRAM}: stuck_at={report['stuck_at']['status']} "
          f"transition={report['transition']['status']} "
          f"bsdl={report['bsdl']['status']} "
          f"scan_shift_timing={report['scan_shift_timing']['status']} "
          f"verdict={report['verdict']}",
          file=sys.stderr)
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
