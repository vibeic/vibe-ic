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
one without them takes the path above (it may not contradict a model value the
flow itself computes).

    {"source": {"model": "<what the model is>", "version": "<its version>", ...},
     "model_role": "predictive" | "descriptive",
     "reference": "<project-relative JSON>" | {"native_study_field": "<field>"},
     "not_predicted": {block: {name: "<why the model does not predict it>"}},
     "limits": {...}, "units": {...},
     "limit_basis": "<derivation of the tolerance>", "limit_decided_by": "<who declared it>",
     "limit_date": "YYYY-MM-DD",
     "blocks": {block: {"required": true | false, "reason": "...", "decided_by": "...",
                        "date": "YYYY-MM-DD"}}}

- A FLOW MODEL VALUE is a value the flow computes from the declared model and the
  stimulus without reading the simulated outputs. The producer marks such a study
  field with `role: MODEL_REFERENCE_ROLE` where it writes it; nothing else in a run
  record is one. `reference: {"native_study_field": F}` may name only such a field.
- A flow model value is always the model value of its point. A declaration can add
  the tolerance and other points; it cannot list such a point as not predicted,
  give it another value, or declare its block needs no model.
- Source known (declared, or registered by the topology step), `limits` absent:
  every predicted point is NOT_MEASURED and its early-model value, native value
  and their difference are reported as observed.
- `limits` are graded only for a `predictive` model (the declarer's statement,
  shown as declared) with `limit_basis`, `limit_decided_by` and `limit_date`
  (recorded, not judged); `not_predicted` points, each with a reason, leave the
  graded population. Each declared point is graded on its own; native points with
  neither a tolerance nor a stated reason are one NOT_MEASURED row beside them
  (they are never graded, and the check cannot pass while they remain).
- Every native block answers "is there an early model, and if not why": the flow
  answers for a block it holds a model for (registered source, declared loop or a
  marked model value in the run record); every other block answers in its entry
  `blocks.<block>` = required true (it has one) or false (it needs none), with
  reason, decider and date. A block without an answer is one NOT_MEASURED row
  naming it. `required: false` is the only way to NOT_APPLICABLE: that block reads
  NOT_APPLICABLE showing the reason, decider and date, unless the flow holds a
  model for it.
- A PROTECTED block has a registered source or declares a loop in its topology.
  It is never exempted, and when the run record does not hold exactly one marked
  model value for it (none computed, or two that disagree) the comparison is
  NOT_MEASURED naming the block: nothing of it is graded, skipped or replaced.
- The check always returns a row: a declaration that grades and predicts nothing
  is NOT_MEASURED.
The topology step registers the source of a block whose loop it declares
(`register_source`). No status is added and no limit is supplied here.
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
EXTENDED = {"source", "model_role", "not_predicted", "limit_basis", "limit_decided_by", "limit_date", "blocks",
            "required", "reason", "decided_by", "date"}
ALLOWED = {"source", "model_role", "reference", "not_predicted", "limits", "units", "limit_basis", "limit_decided_by",
           "limit_date", "blocks"}
TOLERANCE = ("limit_basis", "limit_decided_by", "limit_date")
NOT_REQUIRED = {"required", "reason", "decided_by", "date"}
#: Written by a producer on a study field it computes from the declared model and
#: the stimulus alone. Only a field carrying it is a model value of the run record.
MODEL_REFERENCE_ROLE = "architecture quantization reference, not a limit"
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


def _graded_rows(limits, units, known, known_units, native, declaration, reference_path, per_point=False) -> list[dict]:
    """Native unit and |native - early model| against the declared limit.

    Legacy form: the declared points must be the full native population, else one
    NOT_MEASURED row. `per_point` (extended form): each declared point is graded and
    the points left out are one NOT_MEASURED row beside the graded ones.
    """
    declared = {(block, name) for block, points in limits.items() for name in points}
    uncovered = sorted(set(native) - declared)
    absent = sorted(declared - set(native))
    gap = []
    if (uncovered or absent) and per_point:
        names = lambda keys: ", ".join(f"{block}.{name}" for block, name in keys)
        gap = [_not_measured("native points with no declared tolerance and no stated reason are not compared"
                             + (f": {names(uncovered)}" if uncovered else "")
                             + (f"; declared points with no native value: {names(absent)}" if absent else ""),
                             uncovered=[f"{b}.{n}" for b, n in uncovered], absent=[f"{b}.{n}" for b, n in absent])]
        declared -= set(absent)
    elif uncovered or absent:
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
    return [*gap, *rows]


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
        raise ValueError("points must be declared per block, at least one per named block")
    flat = {(str(block), str(name)): value for block, points in table.items() for name, value in points.items()}
    if not all(leaf(value) for value in flat.values()):
        raise ValueError("a declared point is malformed")
    return flat


def _names(keys) -> str:
    return ", ".join(f"{block}.{name}" for block, name in sorted(keys))


def register_source(block_directory, ir) -> Path | None:
    """Written by the step that declares a block's loop: the early-model source of that block.

    The model is the declared loop itself (its ideal difference equations), fixed
    before any transistor-level result exists. The file is removed when the block
    declares no loop.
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
                       "registered_by": "topology step, with the loop declaration"}}
    path.write_text(json.dumps(body, indent=2) + "\n")
    return path


def registered_sources(project, metrics) -> dict:
    """{block: source} the topology step registered for the native blocks."""
    found = {}
    for block in sorted(metrics or {}):
        path = Path(project) / ANALOG / str(block) / REGISTRATION
        try:
            body = json.loads(path.read_text()) if path.is_file() else None
        except (OSError, ValueError):
            body = None
        source = body.get("source") if isinstance(body, dict) else None
        if isinstance(source, dict) and _text(source.get("model")) and _text(source.get("version")):
            found[str(block)] = {"model": source["model"], "version": source["version"]}
    return found


def protected_blocks(project, metrics, registered) -> dict:
    """{block: why} for native blocks the flow holds a model for: a registered source or a declared loop."""
    held = {block: "the topology step registered its early-model source" for block in registered}
    for block in sorted(metrics or {}):
        path = Path(project) / ANALOG / str(block) / "topology.json"
        try:
            ir = json.loads(path.read_text()) if path.is_file() else None
        except (OSError, ValueError):
            ir = None
        if isinstance(ir, dict) and isinstance(ir.get("loop_declaration"), dict):
            held.setdefault(str(block), "its topology declares a loop")
    return held


def unresolved_blocks(protected, flow) -> list[str]:
    """Protected blocks for which the run record does not hold exactly one marked model value per marked point."""
    known, _, _, _, disagree = flow
    return sorted(block for block in protected
                  if not any(point[0] == block for point in known) or any(point[0] == block for point in disagree))


def flow_model_values(metrics, field=None) -> tuple[dict, dict, dict, set, set]:
    """The run record's flow model values: ({(block, name): value}, {(block, name): unit}, {block: fields},
    {every point with a marked occurrence}, {points whose marked occurrences disagree}).

    A study field counts only when its producer marked it MODEL_REFERENCE_ROLE.
    A point's value is used when every marked field that gives it agrees and the
    native point has one unit (the model value is in the unit of the measurement
    it stands beside). `field` restricts the reading to one field name.
    """
    native = native_points(metrics)
    seen, fields = {}, {}
    for block, values in (metrics or {}).items():
        studies = values.get("native_measurement_studies") if isinstance(values, dict) else None
        for study in studies if isinstance(studies, list) else []:
            measured = study.get("measurements") if isinstance(study, dict) else None
            for key, model in (study.items() if isinstance(measured, dict) else ()):
                if (not isinstance(model, dict) or model.get("role") != MODEL_REFERENCE_ROLE
                        or field not in (None, key)):
                    continue
                for name in measured:
                    if _number(model.get(name)):
                        seen.setdefault((str(block), str(name)), set()).add(model[name])
                        fields.setdefault(str(block), set()).add(key)
    known, units = {}, {}
    for point, numbers in seen.items():
        native_units = {_unit(unit) for _, unit in native.get(point, [])}
        if len(numbers) == 1 and len(native_units) == 1 and next(iter(native_units)):
            known[point], units[point] = next(iter(numbers)), next(iter(native_units))
    return (known, units, {block: sorted(names) for block, names in fields.items()}, set(seen),
            {point for point, numbers in seen.items() if len(numbers) > 1})


def _marked_field(metrics, field) -> bool:
    """`field` occurs in the run record and every occurrence carries the producer's model-reference mark."""
    marks = [isinstance(study[field], dict) and study[field].get("role") == MODEL_REFERENCE_ROLE
             for values in (metrics or {}).values() if isinstance(values, dict)
             for study in (values.get("native_measurement_studies") or []) if isinstance(study, dict) and field in study]
    return bool(marks) and all(marks)


def _nested(flat) -> dict:
    table = {}
    for (block, name), value in flat.items():
        table.setdefault(block, {})[name] = value
    return table


UNRESOLVED = ("the flow holds an early model for {blocks} but the run record does not hold exactly one model value "
              "computed for it; the block is not graded, skipped or replaced")


def _extended_rows(project, body, metrics, declaration, registered, flow, protected) -> list[dict]:
    where = f"early-model declaration {DECLARATION}"
    flow_known, flow_units, flow_fields, flow_seen, _ = flow
    native = native_points(metrics)
    refused = lambda text, **fields: [_not_measured(f"{where}: {text}", **fields)]
    unknown = sorted(set(body) - ALLOWED)
    if unknown:
        return refused("keys not accepted: " + ", ".join(unknown) + (
            " (a block that needs no early model is declared per block under `blocks`)"
            if NOT_REQUIRED.intersection(unknown) else ""))
    # --- blocks the design owner declares need no early model ---
    exempt, exempt_rows, answers = set(), [], {}
    blocks = body.get("blocks", {})
    if not isinstance(blocks, dict) or ("blocks" in body and not blocks):
        return refused("`blocks` must name each block that answers whether it has an early model")
    for block, entry in sorted(blocks.items()):
        block = str(block)
        if (not isinstance(entry, dict) or set(entry) != NOT_REQUIRED
                or (entry["required"] is not False and entry["required"] is not True)):
            return refused(f"blocks.{block} must be exactly required (true or false), reason, decided_by and date"
                           + (f"; keys not accepted: {', '.join(sorted(set(entry) - NOT_REQUIRED))}"
                              if isinstance(entry, dict) and set(entry) - NOT_REQUIRED else ""))
        if not (_text(entry["reason"]) and _text(entry["decided_by"]) and _date(entry["date"])):
            return refused(f"blocks.{block} must state its reason, who decided it and a date (YYYY-MM-DD)")
        if block not in (metrics or {}):
            return refused(f"blocks.{block} is not a block with native nominal measurements")
        answers[block] = {key: entry[key].strip() if isinstance(entry[key], str) else entry[key]
                          for key in ("required", "reason", "decided_by", "date")}
        if entry["required"] is True:
            continue
        held = ([protected[block]] if block in protected else []) + [
            f"the run record carries the flow's model value {name}" for name in flow_fields.get(block, [])]
        if held:
            return refused(f"blocks.{block} is declared to need no early model, but the project holds a reference "
                           f"model for it: {'; '.join(held)}", reference_models_held=held)
        named = [key for key in ("limits", "units", "not_predicted")
                 if isinstance(body.get(key), dict) and block in body[key]]
        if named:
            return refused(f"blocks.{block} is declared to need no early model and is also named under "
                           + ", ".join(named))
        exempt.add(block)
        exempt_rows.append({"metric": f"{METRIC}.{block}", "block": block, "value": None, "limit": None,
                            "status": "NOT_APPLICABLE", "declaration": str(declaration),
                            "reason": (f"The design owner declares {block} needs no early model: "
                                       f"{entry['reason'].strip()} (decided by {entry['decided_by'].strip()}, "
                                       f"{entry['date'].strip()}).")})
    native = {point: rows for point, rows in native.items() if point[0] not in exempt}
    unanswered = sorted({block for block, _ in native} - set(answers) - set(protected) - set(flow_fields))
    if unanswered:
        # A block is never exempted, nor counted as having a model, by saying nothing.
        exempt_rows.append(_not_measured(
            f"{where}: no answer whether {', '.join(unanswered)} has an early model; each such block answers in "
            "blocks.<block> with required (true or false), reason, decided_by and date",
            unanswered_blocks=unanswered))
    unresolved = unresolved_blocks(protected, flow)
    if unresolved:
        return [*exempt_rows, *refused(UNRESOLVED.format(blocks=", ".join(unresolved)), unresolved_blocks=unresolved)]
    # --- the model: declared source and/or flow model values ---
    source, role, reference = body.get("source"), body.get("model_role"), body.get("reference")
    known, known_units, reference_path = {}, {}, None
    try:
        if source is None:
            if "model_role" in body or "reference" in body:
                raise ValueError("`model_role` and `reference` describe a declared `source`; none is declared")
        else:
            if not (isinstance(source, dict) and _text(source.get("model")) and _text(source.get("version"))):
                raise ValueError("`source` must name the model and its version")
            if role not in ROLES:
                raise ValueError("`model_role` must be predictive or descriptive")
            if isinstance(reference, dict):
                field = reference.get("native_study_field")
                if set(reference) != {"native_study_field"} or not _text(field):
                    raise ValueError("`reference` must be a project file or {\"native_study_field\": name}")
                if not _marked_field(metrics, field):
                    raise ValueError(f"reference field {field!r} is not a model value the flow computes without "
                                     "reading the simulated outputs (no study record marks it as one)")
                reference_path = f"native study field {field}"
            else:
                reference_path = _inside(Path(project), reference)
                table = json.loads(reference_path.read_text())
                values, value_units = table["measurements"], table["units"]
                if not isinstance(values, dict) or not isinstance(value_units, dict):
                    raise ValueError("reference must hold measurements and units per block")
                for block, points in values.items():
                    for name, value in (points.items() if isinstance(points, dict) else ()):
                        unit = value_units.get(block, {}).get(name) if isinstance(value_units.get(block), dict) else None
                        known[(str(block), str(name))], known_units[(str(block), str(name))] = value, unit
                replaced = sorted(point for point in known if point in flow_known and known[point] != flow_known[point])
                if replaced:
                    raise ValueError("the reference gives another value for points whose model value the flow "
                                     "computes: " + _names(replaced))
        known.update(flow_known)
        known_units.update(flow_units)
        known = {point: value for point, value in known.items() if point[0] not in exempt}
        skipped = _points(body["not_predicted"], _text) if "not_predicted" in body else {}
        limits, units = body.get("limits"), body.get("units")
        if limits is not None:
            graded = set(_points(limits, lambda edges: True))
            if not isinstance(units, dict):
                raise ValueError("units must be declared per block")
            if not (_text(body.get("limit_basis")) and _text(body.get("limit_decided_by"))
                    and _date(body.get("limit_date"))):
                raise ValueError("a declared tolerance must state its derivation (`limit_basis`), who declared it "
                                 "(`limit_decided_by`) and `limit_date` (YYYY-MM-DD)")
        else:
            graded = set()
            if "units" in body or any(key in body for key in TOLERANCE):
                raise ValueError("units, limit_basis, limit_decided_by and limit_date describe `limits`; "
                                 "none are declared")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return refused(f"unreadable: {exc}")
    held = sorted(set(skipped) & (set(flow_known) | flow_seen))
    if held:
        return refused("not_predicted names points whose model value the flow computes: " + _names(held)
                       + ". They are always compared.")
    both = sorted(set(skipped) & (set(known) | graded))
    if both:
        return refused("not_predicted names points the model predicts or the limits grade: " + _names(both))
    flow_blocks = sorted({block for block, _ in flow_known} | set(registered))
    described = {"declaration": str(declaration),
                 **({"block_answers": answers} if answers else {}),
                 "not_predicted": {f"{block}.{name}": reason for (block, name), reason in sorted(skipped.items())},
                 **({"model_source": source, "model_role": role, "model_role_basis": "as declared",
                     "reference_source": str(reference_path)} if source is not None else {}),
                 **({"flow_registered_sources": {block: registered[block] for block in flow_blocks
                                                 if block in registered}} if flow_blocks else {})}
    if not known and not graded:
        blocks_left = sorted({block for block, _ in native})
        if not blocks_left and exempt_rows:
            return exempt_rows
        return [*exempt_rows, _not_measured(
            f"{where} predicts no point and grades none"
            + (f"; no early-model source is declared for: {', '.join(blocks_left)}" if source is None else ""),
            **described)]
    if limits is not None and (source is None or role == "predictive"):
        population = {point: rows for point, rows in native.items() if point not in skipped}
        rows = _graded_rows(limits, units, _nested(known), _nested(known_units), population, declaration,
                            reference_path or "flow model values of the run record", per_point=True)
        return [*exempt_rows, *({**described, **{key: body[key] for key in TOLERANCE}, **row} for row in rows)]
    return [*exempt_rows, *_open_rows(known, known_units, native, skipped, registered, flow_known, described,
                                      source, role, graded)]


def _open_rows(known, known_units, native, skipped, registered, flow_known, described, source=None, role=None,
               graded=()) -> list[dict]:
    """Source known, nothing graded: each predicted point NOT_MEASURED with its observed difference."""
    why = ("a descriptive model (fitted to transistor-level results) is not graded" if graded
           else "correlation tolerance not declared")
    rows, without = [], []
    for block, name in sorted(known):
        if (block, name) in flow_known:
            origin = (f"early-model source registered by the topology step ({registered[block]['model'].strip()}; "
                      f"{registered[block]['version'].strip()})" if block in registered
                      else "early-model value computed by the flow (run record)")
        else:
            origin = (f"early-model source declared ({source['model'].strip()}; {source['version'].strip()}; "
                      f"role {role} as declared)")
        expected = known[(block, name)]
        observed = set(native.get((block, name), []))
        value, native_unit = next(iter(observed)) if len(observed) == 1 else (None, None)
        if not (_number(value) and _number(expected) and _unit(native_unit)
                and _unit(native_unit) == _unit(known_units.get((block, name)))):
            without.append((block, name))
            continue
        point = {**described, "block": block, "name": name, "native_value": value, "native_unit": native_unit,
                 "reference_value": expected, "unit": native_unit, "limit": None}
        delta = abs(value - expected)
        rows.append({**point, "metric": f"{METRIC}.{block}.{name}", "value": None, "status": "NOT_MEASURED",
                     "observed_difference": delta,
                     "missing": (f"{origin}, {why}: {block}.{name} early model {expected:.6g} {native_unit}, native "
                                 f"{value:.6g} {native_unit}, |native - early model| {delta:.6g} {native_unit} "
                                 "(observed, not graded)")})
        rows.append({**point, "metric": f"{METRIC}.{block}.{name}.observed_difference", "value": delta,
                     "status": "OBSERVED",
                     "reason": f"|native - early model|; {why}, so the difference is an observation"})
    uncovered = sorted(set(native) - set(known) - set(skipped))
    if without or uncovered or not rows:
        rows.insert(0, _not_measured(
            f"early-model comparison, {why}"
            + (f"; no early-model value and single finite native value in one unit for: {_names(without)}"
               if without else "")
            + (f"; native points with no early-model value and no stated reason: {_names(uncovered)}"
               if uncovered else "")
            + ("" if without or uncovered else "; no point is predicted"),
            uncovered=[f"{b}.{n}" for b, n in uncovered], **described))
    return rows


def correlation_checks(project, metrics) -> list[dict]:
    rows = _correlation_rows(project, metrics)
    if not any(row.get("status") != "OBSERVED" for row in rows):
        # The check always answers: a declaration that grades and predicts nothing does not close it.
        return [_not_measured(f"early-model declaration {DECLARATION} grades no point and predicts none"), *rows]
    return rows


def _correlation_rows(project, metrics) -> list[dict]:
    project = Path(project)
    declaration = project / DECLARATION
    flow = flow_model_values(metrics)
    registered = registered_sources(project, metrics)
    protected = protected_blocks(project, metrics, registered)
    unresolved = unresolved_blocks(protected, flow)
    if not declaration.is_file():
        if registered:
            if unresolved:
                return [_not_measured("early-model comparison: " + UNRESOLVED.format(blocks=", ".join(unresolved)),
                                      unresolved_blocks=unresolved, flow_registered_sources=registered)]
            known = {point: value for point, value in flow[0].items() if point[0] in registered}
            return _open_rows(known, flow[1], native_points(metrics), {}, registered, flow[0],
                              {"flow_registered_sources": registered})
        return [_not_measured(f"METRIC_AUTHORITY_ABSENT: {DECLARATION}")]
    try:
        body = json.loads(declaration.read_text())
        if isinstance(body, dict) and EXTENDED.intersection(body):
            return _extended_rows(project, body, metrics, declaration, registered, flow, protected)
        limits, units = body["limits"], body["units"]
        reference_path = _inside(project, body["reference"])
        reference = json.loads(reference_path.read_text())
        known, known_units = reference["measurements"], reference["units"]
        if (not isinstance(limits, dict) or not limits or not isinstance(units, dict)
                or not all(isinstance(points, dict) for points in limits.values())):
            raise ValueError("limits must declare points per block")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [_not_measured(f"early-model declaration {DECLARATION} is unreadable: {exc}")]
    if unresolved:
        return [_not_measured(f"early-model declaration {DECLARATION}: " + UNRESOLVED.format(blocks=", ".join(unresolved)),
                              unresolved_blocks=unresolved)]
    replaced = sorted((block, name) for (block, name), value in flow[0].items()
                      if (known.get(block) if isinstance(known.get(block), dict) else {}).get(name, value) != value)
    if replaced:
        return [_not_measured(f"early-model declaration {DECLARATION}: the reference gives another value for points "
                              f"whose model value the flow computes: {_names(replaced)}")]
    return _graded_rows(limits, units, known, known_units, native_points(metrics), declaration, reference_path)
