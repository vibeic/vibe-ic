"""Bounded native candidates for public exploration, reusing the PPA kernels.

The baseline-first Cartesian ordering and private seeded shuffle are ported from
pre-cutover _ppa/search.py:propose. This module proposes native settings only;
flow_explore owns execution, native results and adoption.
"""
from __future__ import annotations

import random
from decimal import Decimal, InvalidOperation
from pathlib import Path

from _ppa import synthesis
from constraint_prose_tokens import scan_inputs
from flow_config import (SETTING_ALIASES, _input_docs, _load, _value, core_utilization_range,
                         native_excluded_cells, setting_scope_matches)
from _prose_polarity import is_denied
from flow_ppa_pdn import capacity_options, SETTINGS as PDN_SETTINGS
from flow_ppa_knob_probe import inert_settings


RECOVERY = "VIBEIC_PRR_RECOVER_POWER_PCT"
SLEW_REPAIR = "VIBEIC_PRR_SLEW_MARGIN_PCT"
SAMPLE_SEED = 42
MAX_UTIL = ("PL_RESIZER_SETUP_MAX_UTIL_PCT", "PL_RESIZER_HOLD_MAX_UTIL_PCT",
            "VIBEIC_PRR_MAX_UTIL_PCT")
SIZING = {"VIBEIC_PRR_LIMIT_SIZING_AREA": 1, "VIBEIC_PRR_LIMIT_SIZING_LEAKAGE": 1}
CLOCK_GATE_SETTINGS = {"SYNTH_CLOCKGATE_MIN_WIDTH", "SYNTH_CLOCKGATE_SYNC_RESET"}
L2_SETTINGS = {"GPL_CELL_PADDING", "DPL_CELL_PADDING", "PL_TARGET_DENSITY_PCT",
               "PL_TIMING_DRIVEN", "PL_ROUTABILITY_DRIVEN", "GRT_ADJUSTMENT",
               "GRT_LAYER_ADJUSTMENTS", "CTS_SINK_CLUSTERING_SIZE",
               "CTS_SINK_CLUSTERING_MAX_DIAMETER", "PL_RESIZER_SETUP_REPAIR_TNS_PCT",
               "GRT_RESIZER_SETUP_REPAIR_TNS_PCT", "GRT_RESIZER_SETUP_MAX_UTIL_PCT",
               "GRT_RESIZER_HOLD_MAX_UTIL_PCT", "SYNTH_STRATEGY", SLEW_REPAIR,
               *CLOCK_GATE_SETTINGS, *PDN_SETTINGS}


def selected_level(project: Path, requested: int | None = None) -> tuple[int, str]:
    """CLI overrides a document PPA_LEVEL; ordinary exploration defaults to two."""
    if requested is not None:
        if type(requested) is not int or requested not in range(5):
            raise ValueError("PPA level must be an integer from 0 through 4")
        return requested, "CLI"
    fields = _load(project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json").get("fields", {})
    declarations = [(fields["ppa_level"], "L19 fields.ppa_level")] if "ppa_level" in fields else []
    rows = fields.get("constraint_declarations", [])
    rows += scan_inputs(_input_docs(project).items())["settings"]
    declarations += [(row["value"], f"{row.get('source', 'L19')}:{row.get('line', '')}")
                     for row in rows if row.get("token") == "PPA_LEVEL"
                     and not is_denied(str(row.get("evidence", "")))]
    levels = []
    for value, source in declarations:
        value = _value(value)
        if type(value) is not int or value not in range(5):
            raise ValueError(f"Invalid document PPA_LEVEL at {source}: {value!r}")
        levels.append((value, source))
    if len({level for level, _ in levels}) > 1:
        raise ValueError("Conflicting document PPA_LEVEL declarations")
    return levels[0] if levels else (2, "default")


def _declared_settings(project):
    from l19_constraint_token_emit import collect

    fields = _load(project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json").get("fields", {})
    return [row for row in [*collect(project), *fields.get("constraint_declarations", [])]
            if row.get("kind") == "flow_setting" and row.get("token")]


def pinned_settings(project: Path) -> set[str]:
    """Reuse the existing input-domain declaration reader before proposing edits."""
    return {SETTING_ALIASES.get(row["token"], row["token"]) for row in _declared_settings(project)}


def _compact_core_utilization(project, resolved, pinned):
    geometry = {"DIE_AREA", "CORE_AREA", "FP_DEF_TEMPLATE"}
    if geometry & pinned or any(resolved.get(key) for key in geometry):
        return None
    current = _normalized(resolved.get("FP_CORE_UTIL"))
    if not isinstance(current, Decimal) or not current.is_finite() or not 0 < current < 60:
        return None
    target = min(60, float(current) + 5)
    if "FP_CORE_UTIL" in pinned:
        pdk = resolved.get("PDK") or ""
        bounds = [core_utilization_range(row.get("value")) for row in _declared_settings(project)
                  if row["token"] == "FP_CORE_UTIL" and setting_scope_matches(row.get("scope"), pdk)]
        if not bounds or any(pair is None for pair in bounds):
            return None
        low = max(pair[0] for pair in bounds)
        high = min(pair[1] for pair in bounds)
        if not low <= current < high:
            return None
        target = min(target, high)
    return target


def _normalized(value):
    if isinstance(value, list):
        return [_normalized(item) for item in value]
    if isinstance(value, bool) or value is None:
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return value


def _effective(settings):
    values = {key: _normalized(value) for key, value in settings.items()}
    for key in ("GPL_CELL_PADDING", "DPL_CELL_PADDING"):
        if values.get(key) is not None:
            values[key] = int(values[key]) // 2
    layers = values.get("GRT_LAYER_ADJUSTMENTS")
    if layers and values.get("GRT_ADJUSTMENT") is not None:
        values["GRT_LAYER_ADJUSTMENTS"] = [value or values["GRT_ADJUSTMENT"] for value in layers]
        values.pop("GRT_ADJUSTMENT")
    return values


def level_two_axes(resolved, activity):
    """Native names/units from ppa_pnr_search_space and the reference tool run."""
    active = set(activity.get("steps", []))
    axes, skipped = {}, {}
    strategy = resolved.get("SYNTH_STRATEGY")
    knobs = activity.get("knob_probe") or {}
    for name, knob in knobs.items():
        if knob.get("effect") == "none" and knob.get("kind") == "reference_point":
            skipped[name] = ("Not active at the reference point only (reference clock and floorplan); "
                             "probe again when either moves: "
                             + knob["evidence"])
    gating = knobs.get("clock gating") or {}
    if gating.get("effect") == "none":
        skipped["clock gating"] = "Structural: no effect on this netlist at any setting: " + gating["evidence"]
    elif "Yosys.Synthesis" not in active:
        skipped["clock gating"] = "Reference has no executed native Synthesis"
    elif strategy not in synthesis.STRATEGIES:
        skipped["clock gating"] = "Reference has no recognized native synthesis strategy"
    else:
        axes["clock_gate"] = [None, *[
            synthesis.strategy_config({}, strategy, width)
            for width in synthesis.CLOCK_GATE_WIDTHS if width is not None]]
    if "OpenROAD.GlobalPlacement" in active:
        axes["placement"] = [None, *[
            {"GPL_CELL_PADDING": global_pad, "DPL_CELL_PADDING": detailed_pad}
            for global_pad, detailed_pad in ((0, 0), (2, 0), (2, 2), (4, 0), (4, 2), (4, 4))]]
        axes["density"] = [None, *[{"PL_TARGET_DENSITY_PCT": v} for v in (40, 50, 60)]]
        axes["placement_mode"] = [None, {"PL_TIMING_DRIVEN": True},
                                  {"PL_ROUTABILITY_DRIVEN": True}]
    else:
        skipped["placement"] = "Reference has no executed native GlobalPlacement"
    if "OpenROAD.GlobalRouting" in active:
        axes["routing"] = [None, *[{"GRT_ADJUSTMENT": v} for v in (.1, .3, .5)]]
        layers = resolved.get("GRT_LAYER_ADJUSTMENTS")
        if layers:
            axes["routing"] += [{"GRT_LAYER_ADJUSTMENTS": [v] * len(layers)} for v in (.1, .3, .5)]
            if all(_normalized(value) != 0 for value in layers):
                axes["routing"] = [v for v in axes["routing"] if not v or "GRT_ADJUSTMENT" not in v]
    else:
        skipped["routing"] = "Reference has no executed native GlobalRouting"
    for step, prefix in (("OpenROAD.ResizerTimingPostGPL", "PL"),
                         ("OpenROAD.ResizerTimingPostGRT", "GRT")):
        if step in active:
            axes[prefix + "_resizer"] = [None,
                {prefix + "_RESIZER_SETUP_REPAIR_TNS_PCT": 50},
                {prefix + "_RESIZER_SETUP_MAX_UTIL_PCT": 80,
                 prefix + "_RESIZER_HOLD_MAX_UTIL_PCT": 80}]
    if "Vibeic.PostRouteSizing" in active:
        axes["routed_slew"] = [None, *[{SLEW_REPAIR: margin} for margin in (20, 40)]]
    else:
        skipped["routed slew"] = "Reference has no executed native PostRouteSizing"
    pdn, why = capacity_options(resolved, activity)
    if pdn:
        axes["pdn_capacity"] = pdn
    else:
        skipped["PDN capacity"] = why
    if activity.get("cts_preclustering") is True:
        limit = resolved.get("MAX_FANOUT_CONSTRAINT")
        sizes = sorted({min(size, int(Decimal(str(limit)))) if limit else size for size in (2, 4, 8)})
        axes["cts"] = [None, *[{"CTS_SINK_CLUSTERING_SIZE": size,
                                "CTS_SINK_CLUSTERING_MAX_DIAMETER": diameter}
                               for size in sizes for diameter in (25, 50, 100)]]
    else:
        skipped["CTS clustering"] = "Reference native log has no executed preclustering solution"
    skipped["density addon"] = "LibreLane consumes a density target; native ORFS addon stays in Stage A"
    return axes, skipped


def native_candidates(project: Path, original: dict, resolved: dict, *, level: int,
                      seed: int = SAMPLE_SEED, activity=None) -> list[tuple[str, dict]]:
    """Reference first; six bounded Level1 moves or up to24 native combinations.

    A document-pinned setting is never changed to manufacture another trial.
    The population can therefore be smaller than its budget; publish that fact.
    Level3 is owned by the native-tool lane, not an algorithm in this module.
    """
    pinned = pinned_settings(project)
    base = {}
    for key, value in original.items():
        canonical = SETTING_ALIASES.get(key, key)
        if canonical not in pinned:
            base[canonical] = float(value) * 100 if key == "PL_TARGET_DENSITY" else value
    if level == 0:
        return [("reference", base)]
    if level not in (1, 2):
        raise ValueError("Levels3/4 require the native-tool result handoff; they are not knob enumeration")
    excluded = resolved.get("EXTRA_EXCLUDED_CELLS")
    if excluded is None:
        excluded = native_excluded_cells(original)
    toggle = ([cell for cell in excluded if cell != "*_1"] if "*_1" in excluded
              else [*excluded, "*_1"])
    utilization = {key: 80 for key in MAX_UTIL}
    proposals = [
        ("reference", base),
        ("allow_min_drive" if "*_1" in excluded else "exclude_min_drive", {"EXTRA_EXCLUDED_CELLS": toggle}),
        ("recover_power_50", {RECOVERY: 50}),
        ("recover_power_100", {RECOVERY: 100}),
        ("resizer_util_80", utilization),
        ("power_sizing", {RECOVERY: 100, **SIZING}),
        ("power_util_80", {RECOVERY: 100, **utilization}),
    ]
    activity = activity or {}
    active = set(activity.get("steps", []))
    knobs = activity.get("knob_probe") or {}
    inert = {keeps: inert_settings(knobs, keeps_reference_point=keeps) for keeps in (True, False)}

    def live(settings):
        """Drop settings the reference run's reports show cannot act in this trial."""
        keeps = not {"FP_CORE_UTIL", "CLOCK_PERIOD", "DIE_AREA", "CORE_AREA"} & settings.keys()
        return {key: value for key, value in settings.items() if key not in inert[keeps]}
    strategy = {}
    if ("Yosys.Synthesis" in active and "SYNTH_STRATEGY" not in pinned
            and resolved.get("SYNTH_STRATEGY") not in (None, "AREA 2")):
        strategy = {"SYNTH_STRATEGY": "AREA 2"}
        if level == 1:
            proposals.insert(2, ("synthesis_area_2", strategy))
    if ("Yosys.Synthesis" in active and "SYNTH_STRATEGY" not in pinned
            and activity.get("setup_violated") is True
            and not str(resolved.get("SYNTH_STRATEGY") or "").startswith("DELAY")):
        # An area mapping may rebuild a wide authored prefix adder as a
        # word-long majority-gate ripple. Trial the delay mappings; the
        # original setup limit and native adoption still decide. Measured on
        # three designs, no one delay script wins everywhere: DELAY 1 closed
        # one datapath but was worse than the area mapping on a hash core,
        # while DELAY 4 (the buffered, &nf-based script) left that core almost
        # closed before layout and closed a small processor's pre-layout
        # violation outright. So both are proposed, DELAY 4 first.
        proposals.insert(1, ("synthesis_delay_4", {"SYNTH_STRATEGY": "DELAY 4"}))
        proposals.insert(2, ("synthesis_delay", {"SYNTH_STRATEGY": "DELAY 1"}))
    if level == 2:
        # Port the old proposer without Candidate identities, digests or receipts.
        # The axes are bounded native settings, so the complete grid is small.
        values = {"drive": [None, {"EXTRA_EXCLUDED_CELLS": toggle}],
                  "recover": [None, {RECOVERY: 50}, {RECOVERY: 100}],
                  "util": [None, *[{key: value for key in MAX_UTIL} for value in (80, 90)]],
                  "sizing": [None, SIZING]}
        extra, _ = level_two_axes(resolved, activity)
        if CLOCK_GATE_SETTINGS & pinned:
            extra.pop("clock_gate", None)
        values.update(extra)
        # Keep both native electrical-repair probes inside the existing L2
        # budget instead of relying on a sampled multi-axis combination.
        proposals.extend((f"routed_slew_{i}", setting)
                         for i, setting in enumerate(extra.get("routed_slew", [])[1:], 1))
        pdn = extra.get("pdn_capacity", [])[1:]
        proposals.extend((f"pdn_capacity_{i}", setting) for i, setting in enumerate(pdn, 1))
        # Geometry and electrical repair affect each other. These are ordinary
        # measured native trials, never an acceptance shortcut or a retry loop.
        clocks = [None]
        cts = extra.get("cts", [])[1:]
        if activity.get("fanout_violations", 0) > 0 and cts:
            clocks = [cts[0], cts[-1]] if cts[0] != cts[-1] else [cts[0]]
        # Try the area mapping together with the measured electrical repair
        # families. A smaller floorplan must still pass the same native checks.
        compact = dict(strategy)
        if "Yosys.Synthesis" in active and "*_1" in excluded and "EXTRA_EXCLUDED_CELLS" not in pinned:
            compact["EXTRA_EXCLUDED_CELLS"] = toggle
        if "OpenROAD.Floorplan" in active:
            core_util = _compact_core_utilization(project, resolved, pinned)
            if core_util is not None:
                compact["FP_CORE_UTIL"] = core_util
                # Only this bounded proposal uses the document's range.
                pinned.discard("FP_CORE_UTIL")
        if compact:
            margins = extra.get("routed_slew", [])[1:]
            proposals.extend((f"compact_electrical_{i}_{j}", {**compact, **grid, **margin, **(clocks[-1] or {})})
                             for i, grid in enumerate(pdn or [{}], 1)
                             for j, margin in enumerate([{}, *margins[-1:]], 1))
            power = {RECOVERY: 100} if "Vibeic.PostRouteSizing" in active and RECOVERY not in pinned else {}
            grid = pdn[0] if pdn else {}
            if power:
                proposals.append(("compact_recover_power", {**compact, **grid, **(clocks[-1] or {}), **power}))
            # Zero selects OpenROAD's native CTS characterization. Keep both
            # document-pinned CTS axes and the original electrical checks.
            cts_characterization = {"CTS_MAX_CAP": 0, "CTS_MAX_SLEW": 0}
            if ("OpenROAD.CTS" in active and not cts_characterization.keys() & pinned
                    and any(resolved.get(key) for key in cts_characterization)):
                proposals.append(("compact_native_clock", {**compact, **grid, **power, **cts_characterization}))
        proposals.extend((f"electrical_{i}_{j}_{k}", {**grid, **margin, **(clock or {})})
                         for i, grid in enumerate(pdn, 1)
                         for j, margin in enumerate(extra.get("routed_slew", [])[1:], 1)
                         for k, clock in enumerate(clocks, 1))
        # Remove document-pinned axes before constructing the Cartesian grid.
        # Keep distinct effective settings, including native padding/route aliases.
        reference_settings = {**resolved, **base}
        for axis, options in values.items():
            filtered = [None]
            for option in options:
                setting = {key: value for key, value in (option or {}).items() if key not in pinned}
                if (setting and _effective({**reference_settings, **setting}) != _effective(reference_settings)
                        and setting not in filtered):
                    filtered.append(setting)
            values[axis] = filtered
        # Each axis has its own stream: draw i takes, on every axis, the option
        # random.Random(f"{seed}:{axis}:{i}") picks. Adding an axis therefore
        # leaves every other coordinate of every draw unchanged.
        rest = []
        for draw in range(1, 97):
            point = {axis: options[random.Random(f"{seed}:{axis}:{draw}").randrange(len(options))]
                     for axis, options in sorted(values.items())}
            if any(point.values()):
                rest.append((draw, point))
        # Keep the high-value Level1 moves and one isolated move per new axis.
        for axis, options in sorted(values.items()):
            proposals.extend((f"{axis}_{i}", value) for i, value in enumerate(options[1:2], 1))
        for draw, point in rest:
            settings = {key: value for axis in sorted(point)
                        for key, value in (point[axis] or {}).items()}
            proposals.append((f"native_{draw:03d}", settings))
    candidates = []
    effective_seen = []
    for name, settings in proposals:
        moved = settings if name == "reference" else live(settings)
        effective = {**base, **{key: value for key, value in moved.items() if key not in pinned}}
        signature = _effective({**resolved, **effective})
        if signature not in effective_seen:
            candidates.append((name, effective))
            effective_seen.append(signature)
        if len(candidates) == (7 if level == 1 else 24):
            break
    return candidates
