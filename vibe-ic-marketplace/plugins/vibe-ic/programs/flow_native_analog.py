"""Connect the native analog producers to the current flow's command runner."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import sys
import vibeic_temp
import time
from types import SimpleNamespace


HERE = Path(__file__).resolve().parent
ANALOG_STEPS = tuple(f"A{number:02d}" for number in range(1, 20))
NATIVE_STEPS = dict(zip((
    "analog_specifications", "analog_model_qualification", "analog_testability_and_trim_plan",
    "analog_topology", "analog_netlist_and_sizing", "analog_measurement_testbench",
    "analog_pre_layout_nominal_performance", "analog_pre_layout_pvt_and_operating_range",
    "analog_pre_layout_statistics", "calibration_algorithm_verification", "analog_layout",
    "analog_block_physical_verification", "analog_parasitic_extraction", "analog_post_layout_performance",
    "analog_post_layout_statistics", "analog_reliability", "analog_characterized_views",
    "analog_top_interconnect_pads_and_power", "analog_block_signoff",
), ANALOG_STEPS))
BRANCHES = {
    "die_floorplan_and_macros", "io_pad_ring_and_power_distribution", "routed_candidate_physical_checks",
    "antenna_checks", "candidate_parasitic_extraction", "candidate_signal_integrity",
    "post_layout_spice_correlation", "candidate_power_analysis", "candidate_ir_drop",
    "candidate_electromigration", "stream_out", "final_geometry_rc_and_pex", "final_electrical_analysis",
    "candidate_reliability_and_esd", "seal_ring_and_die_identification", "metal_density_fill",
    "final_physical_verification", "final_perc_esd_and_latch_up",
}


def _read(path, default=None):
    if not Path(path).is_file():
        return default
    return json.loads(Path(path).read_text())


def _block_declaration(project):
    project = Path(project)
    paths = [(project / "phase1/generated_docs/L5_ADI_SPEC.json", "analog_blocks"),
             (project / "phase3/analog/analog_block_list.json", "blocks"),
             (project / "analog/analog_block_list.json", "blocks"),
             (project / "phase1/analog/analog_block_list.json", "blocks")]
    for path, key in paths:
        body = _read(path)
        rows = body.get(key) if isinstance(body, dict) else body
        if rows is None:
            continue
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"analog block declaration must be an object list: {path}")
        names = [row.get("name") or row.get("block") for row in rows]
        if any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name)
               or name in (".", "..") for name in names) or len(names) != len(set(names)):
            raise ValueError(f"analog blocks must have unique usable names: {path}")
        return path, rows
    return paths[0][0], []


def declared_blocks(project):
    """Read source declarations without materializing a second declaration."""
    return _block_declaration(project)[1]


def _result_list(path, key):
    try:
        document = _read(path, {})
    except (OSError, ValueError):
        return []
    items = document.get(key) if isinstance(document, dict) else None
    return items if isinstance(items, list) else []


def _previous_results(project, *, current_nominal=False):
    previous = {}
    runtime = vibeic_temp.current_run()
    producers = {"A05": "analog_netlist_and_sizing"}
    if current_nominal:
        producers["A07"] = "analog_pre_layout_nominal_performance"
    paths = [path for parent in (project / "steps", project / "reports/native", runtime)
             for path in sorted(parent.glob("**/analog_results.json"), key=lambda item: item.stat().st_mtime_ns)]
    for path in paths:
        for row in _result_list(path, "blocks"):
            if not isinstance(row, dict):
                continue
            step, name = row.get("step"), row.get("block")
            if step in ANALOG_STEPS and step not in producers and name:
                previous.setdefault(step, {})[name] = row
    for step, producer in producers.items():
        # A retained or in-flight report is reusable only if the public
        # producer's current result published it.
        result_path = project / "steps" / producer / "result.json"
        seen, ambiguous = set(), set()
        for report in _result_list(result_path, "reports"):
            if not isinstance(report, str):
                continue
            path = (project / report).resolve()
            if path.name != "analog_results.json":
                continue
            if step == "A07" and not (path.is_relative_to(project)
                                     or path.is_relative_to(runtime.resolve())):
                continue
            for row in _result_list(path, "blocks"):
                if not isinstance(row, dict):
                    continue
                name = row.get("block")
                if row.get("step") == step and name:
                    if name in seen:
                        ambiguous.add(name)
                    seen.add(name)
                    previous.setdefault(step, {})[name] = row
        if step == "A07":
            for name in ambiguous:
                previous[step].pop(name)
    return previous


def _current_extractions(project):
    return _current_physical_results(project, "analog_parasitic_extraction", "A13")


def _current_physical_results(project, producer, step):
    from analog_native_physical import _read as read_record

    current = read_record(project / "steps" / producer / "result.json")
    reports = current.get("reports")
    if not isinstance(reports, list):
        return {}
    paths = [project / report for report in reports
             if isinstance(report, str) and Path(report).name == "analog_results.json"]
    if len(paths) != 1:
        return {}
    report = paths[0].resolve()
    if not any(report.is_relative_to(root.resolve())
               for root in (project / "reports/native", vibeic_temp.current_run())):
        return {}
    blocks = read_record(report).get("blocks")
    if not isinstance(blocks, list):
        return {}
    published = {project / path for path in reports if isinstance(path, str)}
    results = {}
    for row in blocks:
        if not isinstance(row, dict) or row.get("step") != step:
            continue
        name = row.get("block")
        if not isinstance(name, str):
            continue
        outputs = row.get("outputs")
        selected = [str(project / path) for path in outputs
                    if isinstance(path, str) and project / path in published] if isinstance(outputs, list) else []
        results[name] = {} if name in results else {
            **row, "outputs": selected, "current_report": str(report)}
    return results


def command_bridge(commands, project):
    def run(program, argv, *, cwd=None, outputs=None, input_text=None):
        command = ([program[1:]] if program.startswith("@") else [sys.executable, str(HERE / program)])
        command += [str(value) for value in argv]
        started = time.perf_counter()
        before = len(commands.records)
        kwargs = {"cwd": cwd or project}
        if input_text is not None:
            kwargs["input_text"] = input_text
        native_init, environment = None, {}
        native_tool = program[1:] if program.startswith("@") else ""
        if program == "@env":
            native_tool = next((str(value) for value in argv
                                if not re.match(r"^[A-Za-z_]\w*=", str(value))), "")
        if Path(native_tool).name == "ngspice":
            from analog_native_flow import _local_ngspice_startup
            environment, native_init = _local_ngspice_startup(
                project, kwargs["cwd"], os.environ.get("VIBEIC_EDA_IMAGE", ""))
            if environment:
                command = ["env", *[f"{key}={value}" for key, value in environment.items()], *command]
        completed = commands.run(command, **kwargs)
        paths = [str(path) for path in outputs or []]
        return {"returncode": completed.returncode if completed is not None else 127,
                "stdout": completed.stdout if completed is not None else "",
                "stderr": completed.stderr if completed is not None else f"executable unavailable: {command[0]}",
                "log": commands.records[-1]["log"] if len(commands.records) > before else None,
                "duration_s": time.perf_counter() - started, "outputs": paths,
                "missing_outputs": [path for path in paths if not Path(path).is_file()],
                "native_init": native_init, "native_environment": environment}
    return run


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _spec_rows(block):
    body = block.get("spec")
    specs = body.get("specs", body) if isinstance(body, dict) else []
    if isinstance(specs, dict):
        return [{"name": name, **value} for name, value in specs.items() if isinstance(value, dict)]
    return [row for row in specs if isinstance(row, dict)] if isinstance(specs, list) else []


def _features(project):
    features = {}
    for path in sorted((project / "phase1/generated_docs").glob("L*.json")):
        document = _read(path, {})
        if not isinstance(document, dict):
            continue
        for values in (document, document.get("fields", {}), document.get("features", {})):
            if isinstance(values, dict):
                features.update({key: value for key, value in values.items() if type(value) is bool})
    return features


def _source_unit_value(value, key, spec, native_units=None):
    from analog_a3_netlist_emit import _row_unit_scale
    from analog_a5_layout_emit import _CURRENT_UNIT_MA
    from analog_a9_cosim_emit import _UNIT_HZ

    unit = str(spec.get("unit") or spec.get("units") or "").strip()
    native_unit = str(native_units or "").strip()
    if not unit and not native_unit:
        return value, ""
    if key in {"vout", "vin", "vref", "vdd", "dropout", "vindiff"}:
        wanted = _row_unit_scale({"unit": unit}) if unit else 1.0
        native = _row_unit_scale({"unit": native_unit}) if native_unit else 1.0
    elif key in {"iout", "iq"}:
        wanted = _CURRENT_UNIT_MA.get(unit.casefold(), None) if unit else 1e3
        native = _CURRENT_UNIT_MA.get(native_unit.casefold(), None) if native_unit else 1e3
    elif key == "fclk":
        wanted = _UNIT_HZ.get(unit.casefold()) if unit else 1.0
        native = _UNIT_HZ.get(native_unit.casefold()) if native_unit else 1.0
    elif key in {"snr", "sndr", "psrr"}:
        wanted = 1.0 if unit.casefold() == "db" else None
        native = 1.0 if not native_unit or native_unit.casefold() == "db" else None
    elif key in {"enob", "resolution", "osr", "order"}:
        accepted = {"bit", "bits", "count", "ratio", "1", ""}
        wanted = 1.0 if unit.casefold() in accepted else None
        native = 1.0 if native_unit.casefold() in accepted else None
    elif native_unit and native_unit == unit:
        wanted = native = 1.0
    else:
        wanted = native = None
    if wanted is None or native is None:
        return None, "native measurement units cannot be converted to the declared spec unit"
    return value * native / wanted, ""


def declared_spec_checks(project, *, config=None, metrics=None, analysis=None, current_pvt=False):
    """Compare every source spec with each real corner's native number."""
    if analysis == "TOPOLOGY":
        from analog_topology_measurements import compare
        return compare(Path(project), metrics or {})
    from analog_real_corner_sweep import normalize_spec_label, resolve_spec, _verdict
    from corner_yield_vs_spec_check import _corner_measured, _violates

    project = Path(project)
    source, blocks = _block_declaration(project)
    reports = None
    if current_pvt:
        producer = project / "steps/analog_pre_layout_pvt_and_operating_range/result.json"
        reports = {(project / item).resolve() for item in _result_list(producer, "reports")
                   if isinstance(item, str)}
    checks = []
    for block in blocks:
        name = block.get("name") or block.get("block")
        kind = block.get("type") or block.get("block_type")
        report = project / "phase3/analog" / name / "corner_results.json"
        alternate = project / "analog" / name / "corner_results.json"
        if (reports is None and not report.is_file()
                or reports is not None and report.resolve() not in reports and alternate.resolve() in reports):
            report = alternate
        current = (metrics or {}).get(name)
        pvt_kind = (current.get("kind") if analysis != "POST_LAYOUT" and isinstance(current, dict)
                    and current.get("native_step") == "A08" else None)
        current_sweep = pvt_kind in ("declared_testbench", "incremental_capture")
        if analysis == "POST_LAYOUT":
            report = project / "steps/analog_post_layout_performance/result.json"
            measured = {}
            if not isinstance(current, dict) or current.get("native_step") != "A14":
                current = None
        elif current_sweep:
            measured = {}
        elif reports is None:
            measured = _read(report, {}) or {}
        elif report.resolve() in reports:
            from flow_native_analog_die import _read_json
            measured = _read_json(report)
        else:
            measured = {}
        if analysis == "OP":
            current = current if isinstance(current, dict) else {}
            corners = [{"name": "native OP", "measurements": current.get("op_measurements", {}),
                        "units": current.get("op_units", {}),
                        "executed": current.get("native_executed") is True and current.get("native_step") == "A05"}]
            measured = {}
            report = Path(current.get("native_report") or report)
        elif current_sweep:
            report = Path(current.get("native_report") or report)
            incremental = pvt_kind == "incremental_capture"
            rows = current.get("contexts" if incremental else "corners")
            results = current.get("spec_results")
            corners = []
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict):
                    continue
                ran = current.get("native_executed") is True and row.get("status") in ("PASS", "FAIL")
                if not incremental:
                    execution = row.get("execution")
                    corners.append({**row, "simulator_run": ran and isinstance(execution, dict)
                                    and execution.get("returncode") == 0})
                    continue
                process, temp = row.get("process"), row.get("temperature_c")
                if (analysis not in (None, "prelayout_performance") or current.get("stage") != "PRE"
                        or not isinstance(process, str) or not process.strip() or not _number(temp)):
                    continue
                outputs, values = row.get("measured_outputs"), row.get("measurements")
                grades = {}
                for result in results if isinstance(results, list) else []:
                    if (not isinstance(result, dict) or result.get("name") not in ("enob", "vref")
                            or result.get("process") != process or result.get("temperature_c") != temp):
                        continue
                    key, grade = result["name"], result.get("status")
                    if key in grades and grades[key] != grade:
                        grade = "FAIL" if "FAIL" in (grades[key], grade) else "NOT_MEASURED"
                    grades[key] = grade
                numbers = {}
                if isinstance(outputs, list) and isinstance(values, dict):
                    numbers = {k: values[k] for k in ("enob", "vref") if k in outputs and _number(values.get(k))
                               and ("spec_results" not in current or grades.get(k) in ("PASS", "OBSERVED", "FAIL"))}
                corners.append({"name": f"{process}@{temp:g}", "simulator_run": ran, "measurements": numbers,
                                "series": row, "grades": grades})
            if (not corners or (incremental and type(current.get("total_corners")) is not int)
                    or len(corners) != current.get("total_corners")
                    or len({row.get("name") for row in corners if row.get("name")}) != len(corners)):
                corners.append({})  # The available corners still report individual violations.
        elif isinstance(current, dict) and current.get("native_step") != "A08":
            corners = current.get("corners")
            if corners:
                corners = [{"executed": current.get("native_executed") is True, **corner}
                           for corner in corners if isinstance(corner, dict)]
                # Several measurement studies run at one extraction style are one
                # corner: grade their attributed contexts together, not per study.
                merged, by_label = [], {}
                for corner in corners:
                    label = corner.get("name") or corner.get("corner") or corner.get("style")
                    first = by_label.get(label)
                    if first is not None and isinstance(corner.get("attributed_measurements"), list):
                        first["attributed_measurements"] = first["attributed_measurements"] + corner["attributed_measurements"]
                        first["measurements"] = {**(corner.get("measurements") or {}), **(first.get("measurements") or {})}
                        continue
                    merged.append(dict(corner))
                    if label is not None and isinstance(corner.get("attributed_measurements"), list):
                        by_label[label] = merged[-1]
                corners = merged
            else:
                corners = [{"name": "native", "measurements": current,
                            "executed": current.get("native_executed") is True}]
            report = Path(current.get("native_report") or report)
        else:
            corners = measured.get("corners") or measured.get("pvt_grid") or [{}]
            total = measured.get("total_corners")
            if type(total) is int and total > 0:
                labels = {corner["name"] for corner in corners if isinstance(corner, dict)
                          and isinstance(corner.get("name"), str) and corner["name"]}
                if len(corners) != total or len(labels) != total:
                    checks.append({"metric": f"{name}.pvt_corner_population", "block": name,
                                   "value": None, "limit": total, "status": "NOT_MEASURED",
                                   "source": str(report), "report": str(report),
                                   "reason": f"Native PVT report lists {len(labels)} distinct named corners out of {total}."})
        target = resolve_spec(project, name, kind)
        for spec in _spec_rows(block):
            label = str(spec.get("name") or spec.get("spec") or "unnamed")
            key = normalize_spec_label(label, kind) or label.casefold()
            if analysis == "OP":
                from ams_analysis_select import _classify
                binding = spec.get("measurement") or {}
                bound_analysis = str(binding.get("analysis", "")).upper()
                if _classify(key, converter=True) != ".op" and bound_analysis != "OP":
                    continue
            limit = {field: spec[field] for field in ("min", "max", "target") if field in spec}
            # Only a row the analysis selector classifies as a measured quantity
            # AND that carries a numeric bound is graded; any other row (an
            # operating condition, an architecture fact, a description, a
            # best-effort report) is observed with its native number, if any.
            from ams_analysis_select import (_classify as _measured_class, _data_converter,
                                             declared_applied_condition)
            condition = declared_applied_condition(spec)
            required_analysis = None if condition else _measured_class(
                key, converter=_data_converter({"block_type": kind}))
            measured_quantity = required_analysis is not None
            ungraded = ("document row declares an applied condition; it is reported, not graded as a measurement"
                        if condition else
                        "" if measured_quantity and any(_number(spec.get(edge)) for edge in ("min", "max", "target"))
                        else "document row declares no numeric bound for its measured quantity" if measured_quantity
                        else "document row is an operating condition, architecture fact, description "
                             "or best-effort report, not a measured performance quantity")
            for corner in corners:
                if not isinstance(corner, dict):
                    continue
                has_attribution = "attributed_measurements" in corner
                attributed = corner.get("attributed_measurements")
                contexts = ([row for row in attributed if isinstance(row, dict) and
                             row.get("name") == key] if isinstance(attributed, list) else [])
                # A context taken under another analysis (e.g. an output read at a
                # DC-sweep point to qualify a dropout bound) does not stand in for,
                # or hold open, the row's own measurement when that one exists.
                own = [row for row in contexts if required_analysis
                       and "." + str(row.get("analysis") or "").lower() == required_analysis]
                contexts = own or contexts
                for context in (contexts or [None]) if has_attribution else [None]:
                    actual = _corner_measured(corner)
                    for field in ("measurements", "meas"):
                        actual.update(corner.get(field) or {} if isinstance(corner.get(field), dict) else {})
                    normalized = {normalize_spec_label(k, kind) or str(k).casefold(): v for k, v in actual.items()}
                    for native_key, canonical in (("vout_v", "vout"), ("sndr_db", "sndr"),
                                                   ("snr_db", "snr"), ("psrr_db", "psrr")):
                        if native_key in actual:
                            normalized.setdefault(canonical, actual[native_key])
                    value = normalized.get(key)
                    native_value, unit_reason = value, ""
                    units = corner.get("units") or measured.get("units") or {}
                    native_unit = units.get(key) if isinstance(units, dict) else None
                    if has_attribution:
                        native_value = context.get("native_value") if context else None
                        native_unit = context.get("native_unit") if context else None
                        value = native_value if context and context.get("status") in ("PASS", "OBSERVED") else None
                    if pvt_kind == "incremental_capture" and key == "vref" and "series" in corner:
                        # The summary is only the first value. Any violation stands
                        # alone, but a passing series needs a reading for every phase.
                        series = corner["series"]
                        refs = series.get("reference_observations")
                        refs = refs if isinstance(refs, list) else []
                        first, value, native_value = value, None, None
                        phases = set()
                        lo = spec.get("min") if _number(spec.get("min")) else None
                        hi = spec.get("max") if _number(spec.get("max")) else None
                        for i, ref in enumerate(refs):
                            if (not isinstance(ref, dict) or ref.get("name") != key or ref.get("status") != "PASS"
                                    or not _number(ref.get("native_value")) or not _number(ref.get("value"))
                                    or not isinstance(ref.get("native_unit"), str) or not ref["native_unit"].strip()
                                    or not isinstance(ref.get("unit"), str) or not ref["unit"].strip()):
                                continue
                            raw, unit = ref["native_value"], ref["native_unit"]
                            reading, reason = _source_unit_value(raw, key, spec, unit)
                            if reason or not _number(reading):
                                continue
                            if ref.get("violation") is True or _violates(reading, lo, hi):
                                value, native_value, native_unit = reading, raw, unit
                                corner["grades"][key] = "FAIL"
                                break
                            reported = reading
                            if ref["unit"] != (spec.get("unit") or spec.get("units")):
                                reported, _ = _source_unit_value(raw, key, ref, unit)
                            if ref["value"] != reported:
                                continue
                            phase = ref.get("phase_index", 0 if len(refs) == 1 else None)
                            if ref.get("violation") is False and type(phase) is int:
                                phases.add(phase)
                            if i == 0 and ref["value"] == first:
                                value, native_value, native_unit = reading, raw, unit
                        else:
                            if (series.get("reference_gaps") or phases != set(range(len(refs)))
                                    or corner["grades"].get(key) == "FAIL"):
                                value = native_value = native_unit = None
                    elif _number(value):
                        value, unit_reason = _source_unit_value(value, key, spec, native_unit)
                    if (has_attribution and context and
                            context.get("interpretation") == "upper_bound_when_regulated" and
                            _number(value)):
                        regulation = [row for row in attributed if isinstance(row, dict) and
                            row.get("label") == context.get("regulation_measurement")]
                        output_specs = [row for row in _spec_rows(block) if
                            normalize_spec_label(str(row.get("name") or row.get("spec") or ""), kind) == "vout"]
                        regulated = None
                        reg_reason = ""
                        if (len(regulation) == len(output_specs) == 1 and
                                _number(regulation[0].get("native_value"))):
                            regulated, reg_reason = _source_unit_value(
                                regulation[0].get("native_value"), "vout", output_specs[0],
                                regulation[0].get("native_unit"))
                        bounds = output_specs[0] if len(output_specs) == 1 else {}
                        edges = [bounds[edge] for edge in ("min", "max") if edge in bounds]
                        # A row with no bound at all is an observation of the
                        # regulated headroom; a stated bound must still be met.
                        observed_only = not any(edge in spec for edge in ("min", "max"))
                        if (not _number(regulated) or reg_reason or not edges or
                                any(not _number(edge) for edge in edges) or
                                _violates(regulated, bounds.get("min"), bounds.get("max")) or
                                value < 0 or (not observed_only and (_number(spec.get("min")) or
                                not _number(spec.get("max")) or value > spec["max"]))):
                            value = None
                            unit_reason = "upper bound or paired regulation does not establish the original L5 limit"
                    executed = (corner["simulator_run"] is True if "simulator_run" in corner else
                                corner.get("executed") is True or isinstance(corner.get("execution"), dict)
                                and corner["execution"].get("returncode") == 0)
                    status, reason = "NOT_MEASURED", "native SPICE number is missing"
                    if has_attribution and context and context.get("status") not in ("PASS", "OBSERVED"):
                        reason = context.get("detail") or "source measurement context is not established"
                    if unit_reason:
                        reason = unit_reason
                    if _number(value) and executed:
                        lo, hi = spec.get("min"), spec.get("max")
                        malformed = any(edge in spec and spec[edge] is not None and not _number(spec[edge])
                                        for edge in ("min", "max", "target"))
                        if malformed:
                            reason = "original numeric spec bound is malformed"
                        elif _number(lo) or _number(hi):
                            status = "FAIL" if _violates(value, lo if _number(lo) else None,
                                                         hi if _number(hi) else None) else "PASS"
                            reason = "native SPICE number compared with original L5 bounds"
                        elif (_number(spec.get("target")) and target.get("key") == key
                              and target.get("target_source") == "L5" and _number(target.get("tol"))):
                            limit["tolerance"] = target["tol"]
                            status = _verdict({key: value}, target)
                            reason = "native SPICE number compared with original target and native tolerance"
                        else:
                            status = "OBSERVED"
                            reason = "document nominal value has no acceptance bounds or tolerance"
                    elif _number(value):
                        reason = "corner has no executed SPICE result; derived numbers are not measurements"
                        value = None
                    if pvt_kind == "incremental_capture" and executed and corner["grades"].get(key) == "FAIL":
                        status, reason = "FAIL", "native incremental measurement failed the source specification"
                    elif ungraded:
                        status, reason = "OBSERVED", ungraded
                    checks.append({"metric": f"{name}.{label}", "block": name, "name": label,
                                   "value": value if _number(value) else None, "limit": limit,
                                   "native_value": native_value if _number(native_value) else None,
                                   "native_unit": native_unit,
                                   "unit": spec.get("unit"), "corner": corner.get("name") or corner.get("corner") or corner.get("style"),
                                   "status": status, "source": str(source), "report": str(report),
                                   "reason": reason,
                                   "missing_document_targets": [f"{name}.{label}.acceptance_bounds"]
                                       if status == "OBSERVED" and measured_quantity else []})
                    if context:
                        checks[-1]["measurement"] = context.get("label")
                        checks[-1]["study"] = (corner.get("native_measurement_study") or {}).get("pre_result")
    return checks


def _branch(name, project, directory, options, run):
    if name == "post_layout_spice_correlation":
        from analog_a7_post_layout_resim_check import _check_specs
        rows, outputs, deltas = [], [], []
        for block in declared_blocks(project):
            block_name = block.get("name") or block.get("block")
            prior = options["previous_results"].get("A14", {}).get(block_name, {})
            measured, _ = _check_specs((prior.get("metrics") or {}).get("specs") or [])
            status = prior.get("status", "NOT_MEASURED")
            if not measured:
                status = "NOT_MEASURED"
            rows.append({"block": block_name, "status": status,
                         "max_delta_pct": max(measured) if measured else None})
            deltas.extend(measured)
            outputs.extend(prior.get("outputs") or [])
        status = ("FAIL" if any(row["status"] == "FAIL" for row in rows) else
                  "PASS" if rows and all(row["status"] == "PASS" for row in rows) else "NOT_MEASURED")
        return {"status": status,
                "detail": "Existing native pre/post comparison" if deltas else
                          "No native post-layout SPICE comparison was produced by the earlier analog step.",
                "metrics": {"max_delta_pct": max(deltas) if deltas else None, "blocks": rows},
                "outputs": outputs, "reused_native": bool(deltas)}
    if name in ("die_floorplan_and_macros", "io_pad_ring_and_power_distribution"):
        from flow_native_analog_die import physical_rows
        return physical_rows(name, project, directory, options, run)
    from flow_native_analog_die import execute as die
    return die(name, project, directory, run, state=options["state"],
               config=options["native_config"], route=options["route"])


def execute(project, directory, tool, commands, *, state=None, config=None, route=None):
    import analog_native_flow as native
    from flow_native_adapters import container_cpus
    from analog_one_shot_runner import _effective_analog_pdk, _pdk_contradiction

    project, directory = Path(project).resolve(), Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    name = tool.get("step", "")
    step = NATIVE_STEPS.get(name, name)
    if name not in NATIVE_STEPS and name not in BRANCHES:
        return commands.result(detail="unsupported native analog step: " + name)
    features = {**_features(project), **tool.get("features", {})}
    current_nominal = step == "A14"
    options = {"container": "", "image": "", "transport": "HOST", "config": {},
               "features": features, "current_nominal": current_nominal,
               "previous_results": _previous_results(
                   project, current_nominal=current_nominal or step in ("A08", "A09")),
               "pdk": str((config or {}).get("PDK") or _effective_analog_pdk(SimpleNamespace(pdk=""), project)),
               # Independent native points run side by side on the job's whole CPU grant;
               # the CPU budget never drops below the former fixed 8 a method's threads may need.
               "cpus": max(8, container_cpus(thread_budget=False)),
               "workers": container_cpus(thread_budget=False),
               "attempt_dir": str(directory), "active_blocks": [],
               "state": state, "native_config": config or {}, "route": route or {}}
    if step == "A14":
        options["current_extractions"] = _current_extractions(project)
    if step == "A15":
        options["current_postlayout"] = _current_physical_results(
            project, "analog_post_layout_performance", "A14")
    run = command_bridge(commands, project)
    rows, reports, metrics, native_steps = [], [], {}, []
    try:
        analog_config = _read(project / "input" / "analog_flow.json", {})
        if not isinstance(analog_config, dict):
            raise ValueError("input/analog_flow.json must contain an object")
        options["config"] = analog_config
        options["active_blocks"] = analog_config.get("active_blocks", [])
        native_pdk = (config or {}).get("PDK")
        if native_pdk is None or native_pdk == "":
            selected_pdk = analog_config.get("pdk")
        else:
            selected_pdk = native_pdk
        if selected_pdk is None:
            selected_pdk = ""
        if not isinstance(selected_pdk, str):
            raise ValueError("analog PDK selection must be a string")
        pdk_args = SimpleNamespace(pdk=selected_pdk)
        contradiction = _pdk_contradiction(pdk_args, project)
        if contradiction:
            raise ValueError(f"PDK mismatch: requested {contradiction[0]}, declared {contradiction[1]}")
        options["pdk"] = _effective_analog_pdk(pdk_args, project)
        blocks = declared_blocks(project)
        if step == "A19":
            checks = declared_spec_checks(project, config=config, current_pvt=True)
            metrics["spec_results"] = checks
            reports.extend(dict.fromkeys(row["report"] for row in checks if row["value"] is not None))
            native_steps = [{"name": row["metric"], "ran": row["value"] is not None,
                             "exit_code": 0 if row["value"] is not None else None,
                             "reused": True, **row} for row in checks]
            if not checks:
                native_steps = [{"name": step, "ran": False, "exit_code": None,
                                 "status": "NOT_MEASURED", "reason": "declared L5 numeric analog specs are absent"}]
        else:
            population = blocks if step in ANALOG_STEPS else [None]
            if step == "A18":
                population = population[:1]
            layout_result = (_read(project / "steps/analog_layout/result.json", {}) or {}
                             if step in ("A12", "A13", "A17") else {})
            layout_incomplete = layout_result.get("status") in ("FAIL", "NOT_MEASURED")
            for block in population:
                before = len(commands.records)
                block_name = block.get("name") or block.get("block") if block is not None else "die"
                matches = [item for item in layout_result.get("native_steps") or []
                           if isinstance(item, dict) and item.get("name") == f"A11.{block_name}"]
                current = (len(matches) == 1 and matches[0].get("status") == "PASS"
                           and matches[0].get("ran") is True and matches[0].get("reused") is False
                           and type(matches[0].get("exit_code")) is int and matches[0]["exit_code"] == 0)
                if layout_incomplete and not current:
                    if step == "A17":
                        result = native._dispatch(step, project, block,
                                                  {**options, "block_layout_incomplete": True}, run)
                    else:
                        result = {"status": "NOT_MEASURED",
                                  "detail": f"{block_name}: the current analog layout result has no completed block layout"}
                else:
                    result = (native._dispatch(step, project, block, options, run) if block is not None
                              else _branch(name, project, directory, options, run))
                if step == "A18":
                    block_name = "die"
                row = {"step": step, "block": block_name, **result}
                rows.append(row)
                ran = result.get("native_ran", len(commands.records) > before or result.get("reused_native") is True)
                status = result.get("status", "NOT_MEASURED")
                if not ran and status == "PASS":
                    status = "NOT_MEASURED"
                native_steps.extend(result.get("native_steps", []))
                exit_code = result.get("exit_code", next((r["exit_code"]
                    for r in commands.records[before:] if r["exit_code"]), 0))
                if step == "A06":
                    exit_code = {"PASS": 0, "FAIL": exit_code or 1,
                                 "NOT_MEASURED": 2}.get(status, exit_code)
                native_steps.append({"name": f"{step}.{block_name}", "ran": ran, "status": status,
                                     "exit_code": exit_code if ran else None,
                                     "reused": result.get("reused_native", False),
                                     "reason": result.get("detail", "")})
                reports.extend(result.get("outputs") or [])
                if step == "A18" and result.get("state_identity"):
                    metrics["state_identity"] = result["state_identity"]
                if step == "A18" and ran:
                    measurements = result.get("measurements", {}).get("metrics", {})
                    metrics.update({key: item["value"] for key, item in measurements.items()
                                    if item.get("status") in ("PASS", "FAIL") and "value" in item})
                    route_metric = "analog_sensitive_route_constraints"
                    if "length_status" in measurements.get(route_metric, {}):
                        metrics[route_metric] = measurements[route_metric]
                values = result.get("metrics")
                if isinstance(values, list):
                    values = {"measurements": values}
                if isinstance(values, dict):
                    metrics[block_name] = {**values, "native_executed": ran,
                                     "native_step": step,
                                     "native_report": str(directory / "analog_results.json")}
                    if len(population) == 1:
                        metrics.update(values)
                    for key, value in values.items():
                        if _number(value):
                            metrics[f"{block_name}.{key}"] = value
            if not population:
                native_steps.append({"name": step, "ran": False, "exit_code": None,
                                     "status": "NOT_MEASURED", "reason": "declared analog blocks are absent"})
            if step == "A06" and population:
                # The step's own checks name these counts; publish their sum
                # only when every block reported it.
                for key in ("measurement_window_errors", "unit_mismatches", "known_stimulus_calibration"):
                    counts = [metrics.get(block.get("name") or block.get("block"), {}).get(key)
                              for block in population]
                    if all(type(value) is int and value >= 0 for value in counts):
                        metrics[key] = sum(counts)
            if step == "A12" and population:
                counts = []
                for block in population:
                    name = block.get("name") or block.get("block")
                    measured = metrics.get(name, {})
                    drc = measured.get("drc", {})
                    engine = (drc.get("native") or {}).get("engines", {}).get("KLayout.DRC", {})
                    metric = engine.get("metric") or {}
                    value = metric.get("value")
                    if (measured.get("native_executed") is True and drc.get("executed") is True
                            and metric.get("status") == "MEASURED" and type(value) is int and value >= 0):
                        counts.append(value)
                if len(counts) == len(population):
                    metrics["klayout__drc_error__count"] = sum(counts)
                for key in ("magic__illegal_overlap__count", "design__lvs_error__count"):
                    counts = []
                    for block in population:
                        name = block.get("name") or block.get("block")
                        measured = metrics.get(name, {})
                        value = ((measured.get("librelane_lvs") or {}).get("metrics") or {}).get(key)
                        if measured.get("native_executed") is True and type(value) is int and value >= 0:
                            counts.append(value)
                    if len(counts) == len(population):
                        metrics[key] = sum(counts)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        native_steps.append({"name": step, "ran": False, "exit_code": None,
                             "status": "NOT_MEASURED", "reason": str(exc)})
    report = directory / "analog_results.json"
    from flow_engine import write_json
    write_json(report, {"step": step, "blocks": rows})
    result = commands.result(metrics, [report, *reports], "; ".join(row.get("reason", "") for row in native_steps))
    result["native_steps"] = native_steps
    result["tool_seconds"] += sum(row.get("tool_seconds", 0) for row in rows if row.get("native_steps"))
    result["ran"] = any(row["ran"] for row in native_steps)
    result["exit_code"] = next((row["exit_code"] for row in native_steps if row.get("exit_code")),
                               0 if result["ran"] else None)
    return result
