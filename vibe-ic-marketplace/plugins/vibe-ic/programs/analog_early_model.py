"""Early-model correlation of the nominal analog measurements (flow109 base_A6.early_model_correlation).

The project declares the correlation in the file flow109 names for it,
`requirements/base_A6/early_model_correlation.json`:

    {"reference": "<project-relative JSON with {"measurements": {block: {name: value}},
                                              "units": {block: {name: unit}}}>",
     "limits": {block: {name: {"min"?: number, "max"?: number}}},
     "units":  {block: {name: unit}}}

This restores the original comparison (370e21ed, v1.34.40) without the
approval/hash layer removed on 11-05 (857885f8):
- the population is FULL: the declared points must be exactly the native nominal
  measurements of every native block (each block's attributed native values);
  otherwise the metric is one NOT_MEASURED row naming the uncovered points;
- each point's NATIVE unit is compared with the declared unit (incompatible: FAIL);
- each point compares |native - early model| with the declared limit (PASS/FAIL).
No declaration: NOT_MEASURED, METRIC_AUTHORITY_ABSENT. A damaged declaration,
malformed limit, reference unit differing from the declared unit, or an absent
or non-finite value: NOT_MEASURED. No limit is supplied here.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

DECLARATION = "requirements/base_A6/early_model_correlation.json"
METRIC = "early_model_correlation"


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _unit(value):
    return str(value).replace("µ", "u").replace("μ", "u").strip() if value is not None else ""


def _not_measured(missing, **fields):
    return {"metric": METRIC, "value": None, "limit": None, "status": "NOT_MEASURED", "missing": missing, **fields}


def _inside(project: Path, relative) -> Path:
    path = (project / str(relative)).resolve()
    if not path.is_relative_to(project.resolve()):
        raise ValueError(f"{relative} is outside the project")
    return path


def native_points(metrics) -> dict:
    """{(block, name): [(native value, native unit), ...]} from each native block's attributed measurements."""
    points = {}
    for block, values in (metrics or {}).items():
        rows = values.get("attributed_measurements") if isinstance(values, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, dict) and row.get("name"):
                points.setdefault((block, str(row["name"])), []).append(
                    (row.get("native_value"), row.get("native_unit")))
    return points


def correlation_checks(project, metrics) -> list[dict]:
    project = Path(project)
    declaration = project / DECLARATION
    if not declaration.is_file():
        return [_not_measured(f"METRIC_AUTHORITY_ABSENT: {DECLARATION}")]
    try:
        body = json.loads(declaration.read_text())
        limits, units = body["limits"], body["units"]
        reference_path = _inside(project, body["reference"])
        reference = json.loads(reference_path.read_text())
        known, known_units = reference["measurements"], reference["units"]
        if (not isinstance(limits, dict) or not limits or not isinstance(units, dict)
                or not all(isinstance(points, dict) for points in limits.values())):
            raise ValueError("limits must declare points per block")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [_not_measured(f"early-model declaration {DECLARATION} is unreadable: {exc}")]
    native = native_points(metrics)
    declared = {(block, name) for block, points in limits.items() for name in points}
    uncovered = sorted(set(native) - declared)
    absent = sorted(declared - set(native))
    if uncovered or absent:
        names = lambda keys: ", ".join(f"{block}.{name}" for block, name in keys)
        return [_not_measured("early-model declaration does not cover the native nominal population"
                              + (f"; native points not declared: {names(uncovered)}" if uncovered else "")
                              + (f"; declared points with no native value: {names(absent)}" if absent else ""),
                              uncovered=[f"{b}.{n}" for b, n in uncovered], absent=[f"{b}.{n}" for b, n in absent])]
    rows = []
    for block, name in sorted(declared):
        edges = limits[block][name]
        label = f"{METRIC}.{block}.{name}"
        row = {"metric": label, "block": block, "name": name, "limit": edges,
               "declaration": str(declaration), "reference_source": str(reference_path)}
        unit = (units.get(block) or {}).get(name) if isinstance(units.get(block), dict) else None
        ref_unit = (known_units.get(block) or {}).get(name) if isinstance(known_units.get(block), dict) else None
        expected = (known.get(block) or {}).get(name) if isinstance(known.get(block), dict) else None
        observed = {(value, native_unit) for value, native_unit in native[(block, name)]}
        value, native_unit = next(iter(observed)) if len(observed) == 1 else (None, None)
        if (not isinstance(edges, dict) or not edges or set(edges) - {"min", "max"}
                or not all(_number(bound) for bound in edges.values())):
            rows.append({**row, "value": None, "status": "NOT_MEASURED",
                         "missing": "declared correlation limit is malformed"})
        elif not unit or _unit(unit) != _unit(ref_unit):
            rows.append({**row, "value": None, "status": "NOT_MEASURED",
                         "missing": f"declared unit {unit!r} and early-model unit {ref_unit!r} differ or are absent"})
        elif len(observed) != 1 or not _number(value) or not _number(expected):
            rows.append({**row, "value": None, "status": "NOT_MEASURED",
                         "missing": "native nominal value (one, finite) or early-model value is absent or non-finite"})
        elif not _unit(native_unit):
            rows.append({**row, "value": None, "status": "NOT_MEASURED", "missing": "native unit is absent"})
        elif _unit(native_unit) != _unit(unit):
            rows.append({**row, "value": value, "native_value": value, "native_unit": native_unit, "unit": unit,
                         "status": "FAIL",
                         "reason": f"native unit {native_unit!r} is not the declared unit {unit!r}"})
        else:
            delta = abs(value - expected)
            failed = ("min" in edges and delta < edges["min"]) or ("max" in edges and delta > edges["max"])
            rows.append({**row, "value": delta, "native_value": value, "native_unit": native_unit,
                         "reference_value": expected, "unit": unit, "status": "FAIL" if failed else "PASS",
                         "reason": "|native - early model| compared with the declared correlation limit"})
    return rows
