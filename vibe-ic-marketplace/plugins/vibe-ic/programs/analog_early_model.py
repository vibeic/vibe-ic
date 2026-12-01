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

A declaration that carries any of the fields below is an extended declaration;
one without them takes the path above unchanged.

    {"source": {"model": "<what the model is>", "version": "<its version>", ...},
     "model_role": "predictive" | "descriptive",
     "reference": "<project-relative JSON>" | {"native_study_field": "<field>"},
     "not_predicted": {block: {name: "<why the model does not predict it>"}},
     "limits": {...}, "units": {...},
     "limit_basis": "<derivation of the tolerance>", "limit_date": "YYYY-MM-DD"}
  or {"required": false, "reason": "...", "decided_by": "...", "date": "YYYY-MM-DD"}

- `reference: {"native_study_field": F}` takes the model value of a point from the
  run's own native study record (the value the flow computed for the same stimulus
  and beside the measurement), so it cannot drift from the measured condition.
- Source declared, `limits` absent: every predicted point is NOT_MEASURED and its
  early-model value, native value and their difference are reported as observed.
- `limits` are graded only for a `predictive` model with `limit_basis` and
  `limit_date`; `not_predicted` points (each with a reason) leave the graded
  population, and a point cannot be both predicted and not predicted.
- `required: false` with reason, decider and date: NOT_APPLICABLE showing them.
  It is refused (NOT_MEASURED) when the project holds a reference model: a
  registered early-model source, a model value computed by the flow, or a model
  cited in the design documents' sources.
The topology step registers the source of a block whose loop it declares
(`register_source`); with no declaration file that registration is the declared
source, without a tolerance. No status is added and no limit is supplied here.
"""
from __future__ import annotations

import datetime
import json
import math
from pathlib import Path
import re

DECLARATION = "requirements/base_A6/early_model_correlation.json"
METRIC = "early_model_correlation"
ANALOG = "phase3/analog"
REGISTRATION = "early_model_source.json"
EXTENDED = {"source", "model_role", "not_predicted", "limit_basis", "limit_date", "required", "reason",
            "decided_by", "date"}
ROLES = ("predictive", "descriptive")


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


def _graded_rows(limits, units, known, known_units, native, declaration, reference_path) -> list[dict]:
    """Full population, native unit and |native - early model| against the declared limit."""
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


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _date(value):
    try:
        return _text(value) and bool(datetime.date.fromisoformat(value.strip()))
    except ValueError:
        return False


def _points(table, leaf) -> dict:
    """{(block, name): value} of a {block: {name: value}} table whose every value satisfies `leaf`."""
    if not isinstance(table, dict) or not all(isinstance(points, dict) and points for points in table.values()):
        raise ValueError("points must be declared per block")
    flat = {(str(block), str(name)): value for block, points in table.items() for name, value in points.items()}
    if not all(leaf(value) for value in flat.values()):
        raise ValueError("a declared point is malformed")
    return flat


def register_source(block_directory, ir) -> Path | None:
    """Written by the step that declares a block's loop: the early-model source of that block.

    The model is the declared loop itself (its ideal difference equations), fixed
    before any transistor-level result exists, so its role is predictive. The file
    is removed when the block declares no loop.
    """
    path = Path(block_directory) / REGISTRATION
    loop = ir.get("loop_declaration") if isinstance(ir, dict) else None
    if not isinstance(loop, dict):
        path.unlink(missing_ok=True)
        return None
    body = {"schema": 1, "block": ir.get("block"),
            "source": {"model": "ideal difference equations of the declared loop (quantization only: "
                                "no device, no noise, no simulator)",
                       "version": f"loop_declaration schema {loop.get('schema')}, {loop.get('family')} "
                                  f"order {loop.get('order')}",
                       "registered_by": "topology step, with the loop declaration"},
            "model_role": "predictive",
            "reference": {"native_study_field": "ideal_quantization_bound"}}
    path.write_text(json.dumps(body, indent=2) + "\n")
    return path


def registered_sources(project, metrics) -> dict | None:
    """The early-model declaration formed by the native blocks' registered sources, or None."""
    found = {}
    for block in sorted(metrics or {}):
        path = Path(project) / ANALOG / str(block) / REGISTRATION
        try:
            body = json.loads(path.read_text()) if path.is_file() else None
        except (OSError, ValueError):
            body = None
        if isinstance(body, dict) and isinstance(body.get("source"), dict):
            found[str(block)] = body
    if not found:
        return None
    bodies = list(found.values())
    first = {key: bodies[0].get(key) for key in ("source", "model_role", "reference")}
    if any({key: body.get(key) for key in first} != first for body in bodies):
        same = lambda key: all(body.get(key) == first[key] for body in bodies)
        first = {"source": {"model": "; ".join(dict.fromkeys(str(body["source"].get("model")) for body in bodies)),
                            "version": "; ".join(f"{block}: {body['source'].get('version')}"
                                                 for block, body in found.items())},
                 "model_role": first["model_role"] if same("model_role") else None,
                 "reference": first["reference"] if same("reference") else None}
    return {**first, "registered_blocks": sorted(found)}


def _study_values(metrics, field) -> tuple[dict, dict]:
    """Model values the flow computed beside its own measurements: ({block: {name: value}}, units)."""
    native = native_points(metrics)
    known, units = {}, {}
    for block, values in (metrics or {}).items():
        studies = values.get("native_measurement_studies") if isinstance(values, dict) else None
        seen = {}
        for study in studies if isinstance(studies, list) else []:
            model, measured = (study.get(field), study.get("measurements")) if isinstance(study, dict) else (None, None)
            if not isinstance(model, dict) or not isinstance(measured, dict):
                continue
            for name in measured:
                if _number(model.get(name)):
                    seen.setdefault(str(name), set()).add(model[name])
        for name, numbers in seen.items():
            native_units = {_unit(unit) for _, unit in native.get((str(block), name), [])}
            if len(numbers) == 1 and len(native_units) == 1:
                known.setdefault(str(block), {})[name] = next(iter(numbers))
                units.setdefault(str(block), {})[name] = next(iter(native_units))
    return known, units


def reference_models_held(project, metrics) -> list[str]:
    """Reference models the project itself holds; an owner cannot declare such a block needs none."""
    project = Path(project)
    held = [f"registered early-model source of {block}"
            for block in (registered_sources(project, metrics) or {}).get("registered_blocks", [])]
    for block, values in (metrics or {}).items():
        studies = values.get("native_measurement_studies") if isinstance(values, dict) else None
        for study in studies if isinstance(studies, list) else []:
            for key, value in (study.items() if isinstance(study, dict) else ()):
                if (key.startswith("ideal_") and isinstance(value, dict)
                        and any(_number(number) for number in value.values())):
                    held.append(f"{block}: the flow computes {key}")
    for path in sorted([*project.glob("input/docs/*.md"), *project.glob("phase1/input_doc/*.txt")]):
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        front = re.match(r"\s*---\n(.*?)\n---\s*\n", text, re.S)
        block = re.search(r"(?m)^sources:\s*\n((?:[ \t]+.*\n?)+)", front.group(1)) if front else None
        for line in block.group(1).splitlines() if block else []:
            if re.search(r"(?i)\bmodels?\b", line):
                held.append(f"{path.name} cites a model in its sources: {line.strip().lstrip('- ').strip()}")
    return list(dict.fromkeys(held))


def _extended_rows(project, body, metrics, declaration, registered=False) -> list[dict]:
    where = ("the registered early-model source" if registered else f"early-model declaration {DECLARATION}")
    if "required" in body:
        if body["required"] is not False or {"source", "reference", "limits", "not_predicted"}.intersection(body):
            return [_not_measured(f"{where}: `required` must be false and stand without a source, reference, "
                                  "limits or not_predicted points")]
        if not (_text(body.get("reason")) and _text(body.get("decided_by")) and _date(body.get("date"))):
            return [_not_measured(f"{where}: a declaration that no early model is needed must state its "
                                  "reason, who decided it and the date (YYYY-MM-DD)")]
        held = reference_models_held(project, metrics)
        if held:
            return [_not_measured(f"{where} says no early model is needed, but the project holds a reference "
                                  "model: " + "; ".join(held) + ". Declare it as the source instead.",
                                  reference_models_held=held)]
        return [{"metric": METRIC, "value": None, "limit": None, "status": "NOT_APPLICABLE",
                 "reason": (f"The design owner declares this block needs no early model: {body['reason'].strip()} "
                            f"(decided by {body['decided_by'].strip()}, {body['date'].strip()})."),
                 "declaration": str(declaration)}]
    source, role, reference = body.get("source"), body.get("model_role"), body.get("reference")
    try:
        if not (isinstance(source, dict) and _text(source.get("model")) and _text(source.get("version"))):
            raise ValueError("`source` must name the model and its version")
        if role not in ROLES:
            raise ValueError("`model_role` must be predictive or descriptive")
        skipped = _points(body["not_predicted"], _text) if "not_predicted" in body else {}
        if isinstance(reference, dict):
            if set(reference) != {"native_study_field"} or not _text(reference["native_study_field"]):
                raise ValueError("`reference` must be a project file or {\"native_study_field\": name}")
            known, known_units = _study_values(metrics, reference["native_study_field"])
            reference_path = f"native study field {reference['native_study_field']}"
        else:
            reference_path = _inside(Path(project), reference)
            table = json.loads(reference_path.read_text())
            known, known_units = table["measurements"], table["units"]
            if not isinstance(known, dict) or not isinstance(known_units, dict):
                raise ValueError("reference must hold measurements and units per block")
        limits, units = body.get("limits"), body.get("units")
        if limits is not None:
            if (not isinstance(limits, dict) or not limits or not isinstance(units, dict)
                    or not all(isinstance(points, dict) for points in limits.values())):
                raise ValueError("limits must declare points per block")
            if not (_text(body.get("limit_basis")) and _date(body.get("limit_date"))):
                raise ValueError("a declared tolerance must state its derivation (`limit_basis`) and "
                                 "`limit_date` (YYYY-MM-DD)")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [_not_measured(f"{where} is unreadable: {exc}")]
    predicted = {(str(block), str(name)) for block, points in known.items() if isinstance(points, dict)
                 for name in points}
    graded = {(str(block), str(name)) for block, points in (limits or {}).items() for name in points}
    both = sorted(set(skipped) & (predicted | graded))
    if both:
        return [_not_measured(f"{where} lists points as not predicted that the model predicts or the limits "
                              "grade: " + ", ".join(f"{block}.{name}" for block, name in both))]
    native = native_points(metrics)
    described = {"model_source": source, "model_role": role, "declaration": str(declaration),
                 "reference_source": str(reference_path),
                 "not_predicted": {f"{block}.{name}": reason for (block, name), reason in sorted(skipped.items())}}
    if limits is not None and role == "predictive":
        rows = _graded_rows(limits, units, known, known_units,
                            {key: value for key, value in native.items() if key not in skipped},
                            declaration, reference_path)
        return [{**described, "limit_basis": body["limit_basis"], "limit_date": body["limit_date"], **row}
                for row in rows]
    why = ("a descriptive model (fitted to transistor-level results) is not graded" if limits is not None
           else "correlation tolerance not declared")
    label = f"early-model source declared ({source['model'].strip()}; {source['version'].strip()}), {why}"
    rows, without = [], []
    for block, name in sorted(predicted):
        expected = known[block][name]
        observed = set(native.get((block, name), []))
        value, native_unit = next(iter(observed)) if len(observed) == 1 else (None, None)
        unit = (known_units.get(block) or {}).get(name) if isinstance(known_units.get(block), dict) else None
        if not (_number(value) and _number(expected) and _unit(native_unit) and _unit(native_unit) == _unit(unit)):
            without.append(f"{block}.{name}")
            continue
        point = {**described, "block": block, "name": name, "native_value": value, "native_unit": native_unit,
                 "reference_value": expected, "unit": native_unit, "limit": None}
        delta = abs(value - expected)
        rows.append({**point, "metric": f"{METRIC}.{block}.{name}", "value": None, "status": "NOT_MEASURED",
                     "observed_difference": delta,
                     "missing": (f"{label}: {block}.{name} early model {expected:.6g} {native_unit}, native "
                                 f"{value:.6g} {native_unit}, |native - early model| {delta:.6g} {native_unit} "
                                 "(observed, not graded)")})
        rows.append({**point, "metric": f"{METRIC}.{block}.{name}.observed_difference", "value": delta,
                     "status": "OBSERVED",
                     "reason": f"|native - early model|; {why}, so the difference is an observation"})
    if without or not rows:
        rows.insert(0, _not_measured(
            f"{label}; no early-model value and single finite native value in one unit for: "
            + (", ".join(without) or "any native point"), **described))
    return rows


def correlation_checks(project, metrics) -> list[dict]:
    project = Path(project)
    declaration = project / DECLARATION
    if not declaration.is_file():
        registered = registered_sources(project, metrics)
        if registered:
            return _extended_rows(project, registered, metrics, declaration, registered=True)
        return [_not_measured(f"METRIC_AUTHORITY_ABSENT: {DECLARATION}")]
    try:
        body = json.loads(declaration.read_text())
        if isinstance(body, dict) and EXTENDED.intersection(body):
            return _extended_rows(project, body, metrics, declaration)
        limits, units = body["limits"], body["units"]
        reference_path = _inside(project, body["reference"])
        reference = json.loads(reference_path.read_text())
        known, known_units = reference["measurements"], reference["units"]
        if (not isinstance(limits, dict) or not limits or not isinstance(units, dict)
                or not all(isinstance(points, dict) for points in limits.values())):
            raise ValueError("limits must declare points per block")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [_not_measured(f"early-model declaration {DECLARATION} is unreadable: {exc}")]
    return _graded_rows(limits, units, known, known_units, native_points(metrics), declaration, reference_path)
