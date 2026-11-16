#!/usr/bin/env python3
"""thermal_screen_check.py — power-density / junction-temperature screen.

The tapeout-signoff survey found thermal was MISSING from the flow — only
a recommendation string ("consider thermal"), never a deterministic
verdict. A design can pass DRC/LVS/STA/IR and still cook itself: if the
total power dissipated per unit die area (power density, W/mm²) is too
high for the package/cooling, the junction temperature Tj rises, which in
turn accelerates aging and can push Tj past its rated maximum.

This gate is a FIRST-ORDER power-density screen (honestly labeled — NOT a
full self-heating thermal solve):

    Compare power density and reported Tj only with supplied acceptance bounds.
    Without supplied bounds, retain the measurements as observations.

power_density = total_power_W / die_area_mm²

It reads:
  * total power from a power report — JSON keys
      total_power_w / total_power / power_w  (also *_mw → /1000);
      if only dynamic+leakage are present it SUMS them; OR a plain
      OpenROAD `report_power` .rpt ("Total ... <watts>" summary row,
      "Total Power = <n> W", etc.).
  * die area from — a supplied --die-area-mm2 / --die-area-um2, OR a DEF
      (DIEAREA ( x1 y1 ) ( x2 y2 ) ; scaled by UNITS DISTANCE MICRONS),
      OR a floorplan JSON key die_area_mm2 / die_area_um2.

Junction temperature (optional, gated only when available):
  * a Tj value from the power/thermal report (JSON tj_c / junction_temp_c,
    or "Tj = <n> C" text).
  The --theta-ja and --ambient options remain accepted for compatibility;
  they do not supply a measured junction temperature.
  Original L1/L25 document and selected-PDK bounds also apply, with citations
  in original_limit_checks. Without an applicable bound, Tj is an observation.
  Ambient and operating ranges require the corresponding native report values;
  they are never silently substituted for a junction-temperature rating.

Honest-verdict rules (NO vacuous pass on absence):
  * power report absent / unreadable                      → SKIP (rc 3)
  * unavailable required measurement, with no measured violation → SKIP (rc 3)
      (e.g. a power_report_gen fallback with "not_computed" — the open
       PDK could not compute power; SKIP, never fabricate a density)
  * no die area means no power density; reported Tj remains available
  * explicit --tj-max but no reported Tj                 → SKIP (rc 3)
  * degenerate die area means no power density; retain other measurements
  * power_density  >=  limit                               → FAIL (rc 1)
      (names the hotspot metric: power density)
  * Tj  >=  Tj_max  (when a Tj is available)               → FAIL (rc 1)
  * power_density < limit AND (Tj < Tj_max or no Tj)       → PASS (rc 0)
  * report/inputs path not found at all                    → rc 2 (IO/arg)

SKIP (rc 3) is a distinct "cannot judge / not supplied" verdict — it is
NEVER conflated with PASS.

Honest scope (disclosed, not fabricated):
  * A full thermal sign-off needs a THERMAL SOLVER (a self-heating map:
    per-cell power → chip/package thermal RC network → Tj hotspot map).
    This gate is a FIRST-ORDER lumped power-density screen: it flags a
    design whose average W/mm² exceeds a package limit, and gates Tj only
    against a Tj supplied by the report. It does not synthesize a temperature.
    It does NOT localize hotspots and does NOT replace a thermal solver.

Usage:
    python3 thermal_screen_check.py <power_report_or_dir>
            [--die-source DEF_OR_JSON | --die-area-mm2 A | --die-area-um2 A]
            [--limit-w-per-mm2 L] [--tj-max C]
            [--theta-ja C_per_W --ambient C] [--json OUT]

main(argv) -> int : 0 PASS / 1 FAIL / 2 IO-or-arg error / 3 SKIP.

chip-AGNOSTIC: reads only generic power/DEF schemas; no design/PDK literal
appears in any rule.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import thermal_original_limits as original_limits
import _declared_die as _dd                                     # noqa: E402

_VERSION = "1.0.0"

# Acceptance bounds come from supplied design/package requirements.
_DEFAULT_LIMIT_W_PER_MM2 = None
_DEFAULT_TJ_MAX_C = None

# --- power (Watts) JSON keys ---
_TOTAL_W_KEYS = ("total_power_w", "total_power", "power_w", "p_total_w",
                 "total_watts")
_TOTAL_MW_KEYS = ("total_power_mw", "power_mw", "total_mw")
_DYN_W_KEYS = ("dynamic_power_w", "switching_power_w", "dynamic_power",
               "internal_plus_switching_w")
_DYN_MW_KEYS = ("dynamic_power_mw", "switching_power_mw")
_LEAK_W_KEYS = ("leakage_power_w", "static_power_w", "leakage_power")
_LEAK_MW_KEYS = ("leakage_power_mw", "static_power_mw")

# --- junction temp JSON keys ---
_TJ_KEYS = ("tj_c", "junction_temp_c", "junction_temperature_c", "tj",
            "max_junction_temp_c")

# --- die-area JSON keys ---
_AREA_MM2_KEYS = ("die_area_mm2", "die_area_mm^2", "die_area_mm")
_AREA_UM2_KEYS = ("die_area_um2", "die_area_um^2", "die_area_um", "die_area")

# --- text scrapers ---
# OpenROAD report_power summary row is
#   Total   <internal> <switching> <leakage> <TOTAL> <pct>%
# The TOTAL-power column is the LAST watt-scale number AFTER the trailing
# percentage token is stripped (a naive "largest / last number" grabs the
# "100.0%" and is wrong).
_TOTAL_LINE_RE = re.compile(r"^[ \t]*Total\b(.*)$", re.IGNORECASE | re.MULTILINE)
_PCT_TOKEN_RE = re.compile(r"[-+]?\d+(?:\.\d+)?\s*%")
_FLOAT_RE = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_TOTAL_EQ_RE = re.compile(
    r"Total\s*Power\s*[=:]\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(m?)W",
    re.IGNORECASE)
_NOT_COMPUTED_RE = re.compile(r"not_computed", re.IGNORECASE)
_TJ_TEXT_RE = re.compile(
    r"\bTj\b\s*[=:]\s*([-+]?\d+(?:\.\d+)?)\s*(?:°?\s*C)?", re.IGNORECASE)

# DEF parsing.
_DIEAREA_RE = re.compile(
    r"DIEAREA\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)")
_UNITS_RE = re.compile(r"UNITS\s+DISTANCE\s+MICRONS\s+(\d+)", re.IGNORECASE)


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _first_key(scope: Dict[str, Any], keys, scale: float = 1.0
               ) -> Optional[float]:
    for k in keys:
        if k in scope:
            v = _num(scope[k])
            if v is not None:
                return v * scale
    return None


def _power_from_json(data: Any) -> Tuple[Optional[float], str]:
    """Return (total_power_W, provenance) — sums dyn+leak when total absent."""
    if not isinstance(data, dict):
        return None, "not_a_dict"
    scopes = [data]
    for k in ("summary", "power", "total"):
        sub = data.get(k)
        if isinstance(sub, dict):
            scopes.append(sub)
    for scope in scopes:
        tw = _first_key(scope, _TOTAL_W_KEYS)
        if tw is None:
            tw = _first_key(scope, _TOTAL_MW_KEYS, 1e-3)
        if tw is not None:
            return tw, "total_power_key"
    # Fall back to dynamic + leakage sum.
    for scope in scopes:
        dyn = _first_key(scope, _DYN_W_KEYS)
        if dyn is None:
            dyn = _first_key(scope, _DYN_MW_KEYS, 1e-3)
        leak = _first_key(scope, _LEAK_W_KEYS)
        if leak is None:
            leak = _first_key(scope, _LEAK_MW_KEYS, 1e-3)
        if dyn is not None and leak is not None:
            return dyn + leak, "dynamic_plus_leakage_sum"
    return None, "no_power_key"


def _power_from_text(text: str) -> Tuple[Optional[float], str]:
    """Return (total_power_W, provenance) scraped from a report_power .rpt."""
    m = _TOTAL_EQ_RE.search(text)
    if m:
        val = _num(m.group(1))
        if val is not None:
            return (val * 1e-3 if m.group(2).lower() == "m" else val), "total_eq"
    # OpenROAD "Total" summary row — strip the trailing percentage, then the
    # TOTAL-power column is the LAST watt-scale number. Use the LAST such
    # "Total" line so a bottom summary wins over any per-group "Total".
    result: Optional[float] = None
    for lm in _TOTAL_LINE_RE.finditer(text):
        rest = _PCT_TOKEN_RE.sub(" ", lm.group(1))
        nums = [n for n in (_num(x) for x in _FLOAT_RE.findall(rest))
                if n is not None]
        if nums:
            result = nums[-1]
    if result is not None:
        return result, "total_row"
    return None, "no_total"


def _tj_from(data: Any, text: str) -> Optional[float]:
    if isinstance(data, dict):
        scopes = [data]
        for k in ("summary", "thermal", "power"):
            sub = data.get(k)
            if isinstance(sub, dict):
                scopes.append(sub)
        for scope in scopes:
            v = _first_key(scope, _TJ_KEYS)
            if v is not None:
                return v
    m = _TJ_TEXT_RE.search(text)
    if m:
        return _num(m.group(1))
    return None


def _die_area_mm2_from_text(text: str) -> Tuple[Optional[float], str]:
    """Return (die_area_mm2, provenance) from a DEF's DIEAREA + UNITS."""
    m = _DIEAREA_RE.search(text)
    if not m:
        return None, "no_diearea"
    x1, y1, x2, y2 = (int(m.group(i)) for i in range(1, 5))
    dbu_m = _UNITS_RE.search(text)
    dbu = int(dbu_m.group(1)) if dbu_m else 1000  # sky130/gf180 default 1000
    w_um = (x2 - x1) / dbu
    h_um = (y2 - y1) / dbu
    area_um2 = w_um * h_um
    return area_um2 / 1e6, f"def_diearea(dbu={dbu})"


def _die_area_mm2_from_json(data: Any) -> Tuple[Optional[float], str]:
    if not isinstance(data, dict):
        return None, "not_a_dict"
    scopes = [data]
    for k in ("summary", "floorplan", "die"):
        sub = data.get(k)
        if isinstance(sub, dict):
            scopes.append(sub)
    for scope in scopes:
        mm2 = _first_key(scope, _AREA_MM2_KEYS)
        if mm2 is not None:
            return mm2, "json_mm2"
        um2 = _first_key(scope, _AREA_UM2_KEYS)
        if um2 is not None:
            return um2 / 1e6, "json_um2"
    return None, "no_area_key"


def _resolve_die_area_mm2(die_source: Optional[Path],
                          area_mm2: Optional[float],
                          area_um2: Optional[float],
                          project: Optional[Path] = None,
             require_reported_tj: bool = False,
                          ) -> Tuple[Optional[float], str]:
    """Resolve die area to mm² — the RUN'S DECLARED DIE before any DEF.

    vibe-ic#2058 FP-15. A power DENSITY is a power divided by a die area, and
    on a SLOT run `DIEAREA` is the placeable CORE, not the die: measured
    1052 x 1647 um stated as the die of a 1936 x 2531 um slot, which is 2.4x
    too small and makes every density on such a run 2.4x too large. The run's
    own floorplan record answers first; the DEF is consulted only after it, and
    the provenance token says which of the two the number came from, so a
    reader is never left to infer it.
    """
    if area_mm2 is not None:
        return area_mm2, "cli_mm2"
    if area_um2 is not None:
        return area_um2 / 1e6, "cli_um2"
    if project is not None:
        rect, why, _rec = _dd.declared(project)
        if rect is not None:
            w, h = rect[2] - rect[0], rect[3] - rect[1]
            return (w * h) / 1e6, f"declared_die_record({why})"
    if die_source is None:
        return None, "no_die_source"
    try:
        raw = die_source.read_text(errors="replace")
    except OSError as exc:
        return None, f"die_source_unreadable:{exc}"
    if die_source.suffix.lower() == ".json":
        try:
            return _die_area_mm2_from_json(json.loads(raw))
        except json.JSONDecodeError as exc:
            return None, f"die_source_bad_json:{exc}"
    return _die_area_mm2_from_text(raw)


def _discover_power_report(path: Path) -> Optional[Path]:
    if path.is_file():
        return path
    if path.is_dir():
        for pat in ("*power*.json", "*power*.rpt", "*power*.log",
                    "*Power*.rpt", "*Power*.log"):
            hits = sorted(path.rglob(pat))
            if hits:
                return hits[0]
    return None


def _discover_die_source(path: Path) -> Optional[Path]:
    """Find a DEF (DIEAREA) or floorplan JSON under a project dir."""
    if path.is_file():
        return path
    if not path.is_dir():
        return None
    for pat in ("*floorplan*.def", "*.def", "*floorplan*.json",
                "*die_area*.json"):
        hits = sorted(path.rglob(pat))
        if hits:
            return hits[0]
    return None


def evaluate(power_path: Path, die_source: Optional[Path],
             area_mm2: Optional[float], area_um2: Optional[float],
             limit_w_per_mm2: Optional[float], tj_max_c: Optional[float],
             theta_ja: Optional[float], ambient_c: Optional[float],
             project: Optional[Path] = None,
             require_reported_tj: bool = False,
             pdk: Optional[str] = None,
             ) -> Tuple[str, Dict[str, Any]]:
    """Return (verdict, report). verdict in {PASS, FAIL, SKIP}."""
    rep: Dict[str, Any] = {
        "program": "thermal_screen_check",
        "version": _VERSION,
        "power_report": str(power_path),
        "limit_w_per_mm2": limit_w_per_mm2,
        "tj_max_c": tj_max_c,
        "findings": [],
    }

    bounds = original_limits.read_limits(project, pdk)
    rep["original_limit_checks"] = original_limits.compare(bounds, {})

    # (1) power report.
    try:
        raw = power_path.read_text(errors="replace")
    except OSError as exc:
        rep["verdict"] = "SKIP"
        rep["skip_reason"] = "power_report_unreadable"
        rep["findings"].append({"severity": "SKIP", "rule": "POWER_REPORT_UNREADABLE",
                                "message": f"cannot read power report: {exc}"})
        return "SKIP", rep

    data = None
    if power_path.suffix.lower() == ".json":
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            rep["verdict"] = "SKIP"
            rep["skip_reason"] = "power_report_bad_json"
            rep["findings"].append({"severity": "SKIP", "rule": "POWER_REPORT_BAD_JSON",
                                    "message": f"unparseable JSON: {exc}"})
            return "SKIP", rep

    total_w, p_prov = (_power_from_json(data) if data is not None
                       else _power_from_text(raw))
    die_mm2, a_prov = _resolve_die_area_mm2(die_source, area_mm2, area_um2,
                                         project=project)
    density_reason = None
    if total_w is None or total_w < 0:
        density_reason = ("power_not_computed" if data is None and _NOT_COMPUTED_RE.search(raw)
                          else "no_total_power_value")
    elif die_mm2 is None:
        density_reason = "no_die_area"
    elif die_mm2 <= 0:
        density_reason = "degenerate_die_area"
    power_density = None if density_reason else total_w / die_mm2

    # Junction temperature belongs to the supplied native report.
    tj_c = _tj_from(data, raw)
    tj_prov = "report" if tj_c is not None else None

    rep["measured"] = {
        "total_power_w": total_w,
        "power_provenance": p_prov,
        "die_area_mm2": round(die_mm2, 6) if die_mm2 is not None else None,
        "die_area_provenance": a_prov,
        "power_density_w_per_mm2": round(power_density, 6) if power_density is not None else None,
        "tj_c": tj_c,
        "tj_provenance": tj_prov,
    }

    # Ambient/operating measurements require their own report keys. Never
    # substitute Tj or a CLI ambient assumption for either physical quantity.
    for metric in ("ambient_temperature_c", "operating_temperature_c"):
        scopes = [data] if isinstance(data, dict) else []
        if isinstance(data, dict):
            scopes.extend(data[key] for key in ("thermal", "summary") if isinstance(data.get(key), dict))
        value = next((_num(scope[metric]) for scope in scopes
                      if metric in scope and _num(scope[metric]) is not None), None)
        rep["measured"][metric] = value
    # Compare original (unrounded) measurements; display rounding is not a limit.
    measured = {**rep["measured"], "power_density_w_per_mm2": power_density}
    if total_w is not None and total_w < 0:
        measured["total_power_w"] = None
    checks = original_limits.compare(bounds, measured)
    rep["original_limit_checks"] = checks

    # Available measurements decide their supplied bounds independently.
    fails: List[str] = [
        f"{check['metric']} {check['value']} violates original bound "
        f"{ {edge: check[edge] for edge in ('min', 'max') if edge in check} }; "
        f"source: {check['source']}"
        for check in checks if check["status"] == "FAIL"]
    if limit_w_per_mm2 is not None and power_density is not None and power_density >= limit_w_per_mm2:
        fails.append(
            f"power density {power_density:.4f} W/mm² >= limit "
            f"{limit_w_per_mm2:.4f} W/mm² (total {total_w:.4g} W over "
            f"{die_mm2:.4g} mm²)")
    if tj_max_c is not None and tj_c is not None and tj_c >= tj_max_c:
        fails.append(f"junction temperature Tj {tj_c:.2f} °C >= Tj_max "
                     f"{tj_max_c:.2f} °C ({tj_prov})")

    if fails:
        rep["verdict"] = "FAIL"
        for msg in fails:
            rep["findings"].append({"severity": "ERROR",
                                    "rule": "THERMAL_OVER_LIMIT", "message": msg})
        return "FAIL", rep

    unavailable = [check for check in checks if check["status"] == "NOT_MEASURED"]
    if unavailable:
        rep["verdict"] = "SKIP"
        rep["skip_reason"] = "original_thermal_limit_not_measured"
        rep["findings"].append({"severity": "SKIP", "rule": "THERMAL_ORIGINAL_LIMIT_NOT_MEASURED",
                                "message": "An original bound lacks a valid measurement or declaration; see original_limit_checks."})
        return "SKIP", rep

    temperature_required = require_reported_tj or tj_max_c is not None
    if ((limit_w_per_mm2 is not None and power_density is None)
            or temperature_required and tj_c is None
            or power_density is None and tj_c is None and not checks):
        rep["verdict"] = "SKIP"
        rep["skip_reason"] = ("junction_temperature_not_reported" if temperature_required and tj_c is None
                              else density_reason)
        rep["findings"].append({
            "severity": "SKIP", "rule": "THERMAL_MEASUREMENT_NOT_AVAILABLE",
            "message": "A required thermal measurement is unavailable; all available measured values are retained."})
        return "SKIP", rep

    rep["verdict"] = "PASS"
    checked_metrics = {check["metric"] for check in checks}
    messages = [f"{check['metric']} {check['value']} within original bound; source: {check['source']}"
                for check in checks]
    if power_density is not None:
        messages.append(f"power density {power_density:.4f} W/mm²" +
                        (f" < supplied limit {limit_w_per_mm2:.4f} W/mm²" if limit_w_per_mm2 is not None
                         else " checked against original bound" if "power_density_w_per_mm2" in checked_metrics
                         else " observed; no supplied acceptance bound"))
    else:
        messages.append("power density not measured: " + str(density_reason))
    if tj_c is not None:
        messages.append(f"Tj {tj_c:.2f} °C" +
                        (f" < supplied limit {tj_max_c:.2f} °C" if tj_max_c is not None
                         else " checked against original bound" if "tj_c" in checked_metrics
                         else " observed; no supplied acceptance bound"))
    else:
        messages.append("junction temperature not measured; power-density screen only")
    rep["findings"].append({
        "severity": "INFO", "rule": "THERMAL_OBSERVATIONS" if limit_w_per_mm2 is None
            and tj_max_c is None and not checks else "THERMAL_WITHIN_LIMIT", "message": "; ".join(messages)})
    return "PASS", rep


def _emit(rep: Dict[str, Any], json_out: Optional[str]) -> None:
    out = json.dumps(rep, indent=2, ensure_ascii=False)
    if json_out:
        Path(json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(json_out).write_text(out + "\n")
    print(out)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("power_report", help="power report (JSON/.rpt) or project dir")
    ap.add_argument("--project", type=Path, default=None,
                    help="project whose original L-doc thermal targets apply")
    ap.add_argument("--pdk", default=None,
                    help="selected PDK; only its cited thermal bounds apply")
    ap.add_argument("--die-source", default=None,
                    help="DEF (DIEAREA) or floorplan JSON for die area")
    ap.add_argument("--die-area-mm2", type=float, default=None,
                    help="die area in mm² (overrides --die-source)")
    ap.add_argument("--die-area-um2", type=float, default=None,
                    help="die area in µm² (overrides --die-source)")
    ap.add_argument("--limit-w-per-mm2", type=float,
                    default=_DEFAULT_LIMIT_W_PER_MM2,
                    help="supplied power-density limit W/mm²; otherwise report an observation")
    ap.add_argument("--tj-max", type=float, default=None,
                    help="supplied junction-temperature ceiling °C; requires a reported Tj")
    ap.add_argument("--theta-ja", type=float, default=None,
                    help="compatibility option; no junction-temperature estimate is emitted")
    ap.add_argument("--ambient", type=float, default=None,
                    help="compatibility option; no junction-temperature estimate is emitted")
    ap.add_argument("--json", default=None, help="JSON report output path")
    args = ap.parse_args(argv)

    if args.limit_w_per_mm2 is not None and args.limit_w_per_mm2 <= 0:
        print("ERROR: --limit-w-per-mm2 must be positive", file=sys.stderr)
        return 2

    in_path = Path(args.power_report)
    if not in_path.exists():
        print(f"ERROR: power report path not found: {in_path}", file=sys.stderr)
        return 2

    power_path = _discover_power_report(in_path)
    if power_path is None:
        # a directory that exists but holds NO power report — §4.05: the
        # thermal screen has no power to screen → SKIP, never a vacuous pass.
        rep = {
            "program": "thermal_screen_check", "version": _VERSION,
            "power_report": str(in_path), "verdict": "SKIP",
            "original_limit_checks": original_limits.compare(original_limits.read_limits(
                args.project or (in_path if in_path.is_dir() else None), args.pdk), {}),
            "skip_reason": "power_report_absent",
            "findings": [{
                "severity": "SKIP", "rule": "POWER_REPORT_ABSENT",
                "message": (f"no power report found under {in_path} — §4.05: "
                            "SKIP, never a vacuous pass")}],
        }
        _emit(rep, args.json)
        return 3

    # Resolve a die source: explicit --die-source, or discover under the dir
    # the power report came from (only when no area override was supplied).
    die_source: Optional[Path] = None
    if args.die_area_mm2 is None and args.die_area_um2 is None:
        if args.die_source is not None:
            ds = Path(args.die_source)
            if not ds.exists():
                print(f"ERROR: --die-source not found at {ds}", file=sys.stderr)
                return 2
            die_source = _discover_die_source(ds)
        elif in_path.is_dir():
            die_source = _discover_die_source(in_path)

    verdict, rep = evaluate(
        power_path, die_source, args.die_area_mm2, args.die_area_um2,
        args.limit_w_per_mm2, args.tj_max,
        args.theta_ja, args.ambient,
        project=args.project or (in_path if in_path.is_dir() else None),
        require_reported_tj=args.tj_max is not None, pdk=args.pdk)
    _emit(rep, args.json)
    return {"PASS": 0, "FAIL": 1, "SKIP": 3}[verdict]


if __name__ == "__main__":
    sys.exit(main())
