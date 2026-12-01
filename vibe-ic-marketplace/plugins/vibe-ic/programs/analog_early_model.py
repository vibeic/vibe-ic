"""Early-model correlation of the nominal analog measurements (flow109 base_A6.early_model_correlation).

The project declares the correlation in the file flow109 names for it,
`requirements/base_A6/early_model_correlation.json`:

    {"reference": "<project-relative JSON with {"measurements": {block: {name: value}},
                                              "units": {block: {name: unit}}}>",
     "limits": {block: {name: {"min"?: number, "max"?: number}}},
     "units":  {block: {name: unit}}}

Each declared point compares the block's native nominal value with the early
model's value for the same quantity; the declared limit bounds |native - reference|.
With no declaration the metric is NOT_MEASURED, reason METRIC_AUTHORITY_ABSENT
(the behaviour of the original producer, 370e21ed). A declaration that is present but unreadable,
or a point whose native or reference value is absent or non-finite, is
NOT_MEASURED. No limit is supplied here.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

DECLARATION = "requirements/base_A6/early_model_correlation.json"
METRIC = "early_model_correlation"


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _row(status, reason, **fields):
    return {"metric": METRIC, "value": None, "limit": None, "status": status, "reason": reason, **fields}


def _inside(project: Path, relative) -> Path:
    path = (project / str(relative)).resolve()
    if not path.is_relative_to(project.resolve()):
        raise ValueError(f"{relative} is outside the project")
    return path


def correlation_checks(project, metrics) -> list[dict]:
    project = Path(project)
    declaration = project / DECLARATION
    if not declaration.is_file():
        return [_row("NOT_MEASURED", f"METRIC_AUTHORITY_ABSENT: {DECLARATION}", source=str(declaration))]
    try:
        body = json.loads(declaration.read_text())
        limits, units = body["limits"], body["units"]
        reference_path = _inside(project, body["reference"])
        reference = json.loads(reference_path.read_text())
        known, known_units = reference["measurements"], reference["units"]
        if not isinstance(limits, dict) or not limits or not isinstance(units, dict):
            raise ValueError("limits must declare at least one block")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [_row("NOT_MEASURED", f"early-model declaration {DECLARATION} is unreadable: {exc}",
                     source=str(declaration))]
    rows = []
    for block, points in limits.items():
        if not isinstance(points, dict) or not points:
            rows.append(_row("NOT_MEASURED", f"{block}: the declaration lists no points", block=block))
            continue
        for name, edges in points.items():
            label = f"{METRIC}.{block}.{name}"
            row = {"metric": label, "block": block, "name": name, "limit": edges,
                   "source": str(declaration), "reference_source": str(reference_path)}
            unit = (units.get(block) or {}).get(name) if isinstance(units.get(block), dict) else None
            ref_unit = (known_units.get(block) or {}).get(name) if isinstance(known_units.get(block), dict) else None
            native = (metrics or {}).get(block) if isinstance((metrics or {}).get(block), dict) else {}
            value = native.get(name)
            expected = (known.get(block) or {}).get(name) if isinstance(known.get(block), dict) else None
            if (not isinstance(edges, dict) or not edges or set(edges) - {"min", "max"}
                    or not all(_number(bound) for bound in edges.values())):
                rows.append({**row, "value": None, "status": "NOT_MEASURED",
                             "reason": "declared correlation limit is malformed"})
            elif not unit or unit != ref_unit:
                rows.append({**row, "value": None, "status": "NOT_MEASURED",
                             "reason": f"declared unit {unit!r} and early-model unit {ref_unit!r} differ or are absent"})
            elif not _number(value) or not _number(expected):
                rows.append({**row, "value": None, "status": "NOT_MEASURED",
                             "reason": "native nominal value or early-model value is absent or non-finite"})
            else:
                delta = abs(value - expected)
                failed = ("min" in edges and delta < edges["min"]) or ("max" in edges and delta > edges["max"])
                rows.append({**row, "value": delta, "native_value": value, "reference_value": expected,
                             "unit": unit, "status": "FAIL" if failed else "PASS",
                             "reason": "|native - early model| compared with the declared correlation limit"})
    return rows
