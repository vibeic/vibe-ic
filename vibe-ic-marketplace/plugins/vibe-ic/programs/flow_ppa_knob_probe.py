#!/usr/bin/env python3
"""Which search knobs can act on this design, read from the reference run's own reports.

Two kinds of finding, kept apart:
- structural: a fact of the synthesized netlist. Yosys ``clockgate`` only converts flip-flops
  that have a clock enable; with none in the netlist, clock gating cannot act at any setting.
  Macro placement likewise cannot act on a native floorplan containing no macros.
- reference_point: what the tool did at the reference clock and floorplan. A resizer that found
  no violation, or stayed below the lowest searched utilisation limit, makes those limits
  inactive there. Such a knob may be skipped only by trials that keep the reference clock and
  floorplan, and must be probed again when the period or the utilisation moves.

Each finding names the report and the line that decided it.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from flow_macro_placement import SETTING as MACRO_PLACEMENT_SETTING

CLOCK_GATE = ("SYNTH_CLOCKGATE_MIN_WIDTH", "SYNTH_CLOCKGATE_SYNC_RESET")
RESIZER_STEPS = {
    "OpenROAD.ResizerTimingPostCTS": ("openroad-resizertimingpostcts.log",
                                      ("PL_RESIZER_SETUP_MAX_UTIL_PCT", "PL_RESIZER_HOLD_MAX_UTIL_PCT"),
                                      ("PL_RESIZER_SETUP_REPAIR_TNS_PCT",)),
    "OpenROAD.ResizerTimingPostGRT": ("openroad-resizertimingpostgrt.log",
                                      ("GRT_RESIZER_SETUP_MAX_UTIL_PCT", "GRT_RESIZER_HOLD_MAX_UTIL_PCT"),
                                      ("GRT_RESIZER_SETUP_REPAIR_TNS_PCT",)),
    "Vibeic.PostRouteSizing": ("vibeic-postroutesizing.log", ("VIBEIC_PRR_MAX_UTIL_PCT",), ()),
}
# Yosys internal flip-flop cells with a clock-enable input (fine-grained and coarse).
ENABLE_FF = re.compile(r"^\$_(?:DFF|SDFF|SDFFC|DFFSR|ALDFF)E_|^\$(?:dffe|adffe|sdffe|sdffce|dffsre|aldffe)$")
ANY_FF = re.compile(r"^\$_(?:DFF|SDFF|SDFFC|DFFSR|ALDFF)E?_|^\$(?:a|s|al)?dff(?:sr)?c?e?$")
NO_SETUP = "RSZ-0098] No setup violations found"
NO_HOLD = "RSZ-0033] No hold violations found"


def _cell_types(stat: dict) -> dict:
    design = stat.get("design") or {}
    if design.get("num_cells_by_type"):
        return design["num_cells_by_type"]
    totals = {}
    for module in (stat.get("modules") or {}).values():
        for cell, count in (module.get("num_cells_by_type") or {}).items():
            totals[cell] = totals.get(cell, 0) + count
    return totals


def clock_gating(synthesis: Path | None) -> dict:
    finding = {"settings": list(CLOCK_GATE), "kind": "structural"}
    path = synthesis / "reports/pre_techmap.json" if synthesis else None
    try:
        types = _cell_types(json.loads(path.read_text()))
    except (OSError, ValueError, AttributeError, TypeError):
        return {**finding, "effect": None, "evidence": "NOT_MEASURED: no Yosys pre_techmap.json statistics"}
    flops = {cell: count for cell, count in types.items() if ANY_FF.match(cell)}
    enabled = {cell: count for cell, count in flops.items() if ENABLE_FF.match(cell)}
    listed = ", ".join(f"{count} {cell}" for cell, count in sorted(flops.items())) or "no flip-flops"
    rpt = path.with_suffix(".rpt").name
    if enabled:
        return {**finding, "effect": "possible",
                "evidence": f"{rpt}: {sum(enabled.values())} flip-flops with a clock enable ({listed})"}
    return {**finding, "effect": "none",
            "evidence": f"{rpt}: {listed}; none has a clock enable, and Yosys clockgate converts only "
                        "flip-flops with an enable"}


def _utilisation(directory: Path):
    try:
        value = json.loads((directory / "state_out.json").read_text())["metrics"]["design__instance__utilization"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return value if isinstance(value, (int, float)) else None


def macro_placement(floorplan: Path | None) -> dict:
    finding = {"settings": [MACRO_PLACEMENT_SETTING], "kind": "structural"}
    path = floorplan / "state_out.json" if floorplan else None
    metric = "design__instance__count__macros"
    try:
        count = json.loads(path.read_text())["metrics"][metric]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {**finding, "effect": None,
                "evidence": f"NOT_MEASURED: no native Floorplan state_out.json {metric}"}
    if type(count) not in (int, float) or count < 0 or count % 1 != 0:
        return {**finding, "effect": None,
                "evidence": f"NOT_MEASURED: invalid native Floorplan {path}: {metric}={count!r}"}
    return {**finding, "effect": "possible" if count else "none",
            "evidence": f"{path}: {metric}={count}; "
                        + ("native floorplan contains macros" if count else "native floorplan contains no macros")}


def resizer(calls: list, lowest_limit_pct: float) -> dict:
    findings = {}
    for call in calls:
        name = call.get("name")
        if name not in RESIZER_STEPS or not call.get("reports"):
            continue
        log_name, limits, tns = RESIZER_STEPS[name]
        directory = Path(call["reports"])
        log = directory / log_name
        text = log.read_text(errors="replace") if log.is_file() else ""
        no_setup = NO_SETUP in text
        no_hold = NO_HOLD in text
        utilisation = _utilisation(directory)
        if no_setup and no_hold:
            effect, evidence = "none", f"{log_name}: [INFO {NO_SETUP}; [INFO {NO_HOLD}"
        elif utilisation is not None and utilisation * 100 < lowest_limit_pct:
            effect = "none"
            evidence = (f"{directory.name}/state_out.json: design__instance__utilization {utilisation:.4f} "
                        f"after the repair, below the lowest searched limit {lowest_limit_pct:g} %")
        elif text:
            effect, evidence = "possible", f"{log_name}: the resizer repaired violations"
        else:
            effect, evidence = None, f"NOT_MEASURED: no {log_name}"
        findings[f"{name} max utilisation"] = {"settings": list(limits), "kind": "reference_point",
                                                "effect": effect, "evidence": evidence}
        if tns:
            findings[f"{name} setup repair share"] = {
                "settings": list(tns), "kind": "reference_point",
                "effect": "none" if no_setup else "possible" if text else None,
                "evidence": (f"{log_name}: [INFO {NO_SETUP}" if no_setup else
                             f"{log_name}: setup violations were repaired" if text
                             else f"NOT_MEASURED: no {log_name}")}
    return findings


def probe(calls: list, *, lowest_limit_pct: float = 80) -> dict:
    """Per knob: settings, kind (structural / reference_point), effect (none / possible / None) and evidence."""
    calls = [call for call in calls if call.get("ran") and call.get("exit_code") == 0]
    synthesis = next((Path(call["reports"]) for call in calls
                      if call.get("name") == "Yosys.Synthesis" and call.get("reports")), None)
    floorplan = next((Path(call["reports"]) for call in calls
                     if call.get("name") == "OpenROAD.Floorplan" and call.get("reports")), None)
    return {"clock gating": clock_gating(synthesis), "macro placement": macro_placement(floorplan),
            **resizer(calls, lowest_limit_pct)}


def inert_settings(knobs: dict, *, keeps_reference_point: bool) -> dict:
    """Settings a trial may skip, each with its knob's evidence. Reference-point findings
    count only for trials that keep the reference clock period and floorplan."""
    skip = {}
    for knob in knobs.values():
        if knob.get("effect") != "none":
            continue
        if knob.get("kind") == "reference_point" and not keeps_reference_point:
            continue
        for setting in knob["settings"]:
            skip[setting] = knob["evidence"]
    return skip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("project", type=Path)
    args = parser.parse_args()
    report = json.loads((args.project / "reports/flow_engine.json").read_text())
    calls = [call for step in report.get("steps", []) for call in step.get("native_steps", [])]
    print(json.dumps(probe(calls), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
