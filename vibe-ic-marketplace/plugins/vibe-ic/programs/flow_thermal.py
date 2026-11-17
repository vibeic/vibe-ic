"""Step-77 native leaf power on placed regions, then a declared native Elmer solve.

A power map needs no package assumption. A temperature does: absent package
boundary/material declarations remain unmeasured, including a bare die.
"""
from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path

from flow_activity import _paths

DECLARATION = "input/thermal/package.json"
HOTTEST = "thermal__hottest_temperature_c"
COLDEST = "thermal__coldest_temperature_c"


def region_map(instances, bounds, divisions=4):
    """Centroid bins preserve each native leaf's entire power exactly once."""
    x0, y0, x1, y1 = bounds
    dx, dy = (x1 - x0) / divisions, (y1 - y0) / divisions
    if dx <= 0 or dy <= 0:
        raise ValueError("OpenDB die bounds have no positive area")
    regions = [{"name": f"r{x}_{y}", "x0_m": x0 + x * dx, "x1_m": x0 + (x + 1) * dx,
                "y0_m": y0 + y * dy, "y1_m": y0 + (y + 1) * dy, "power_w": 0.0}
               for y in range(divisions) for x in range(divisions)]
    for name, watts, cx, cy in instances:
        if not (x0 <= cx <= x1 and y0 <= cy <= y1):
            raise ValueError(f"Powered instance {name} centroid lies outside the native die")
        x = min(divisions - 1, int((cx - x0) / dx))
        y = min(divisions - 1, int((cy - y0) / dy))
        regions[y * divisions + x]["power_w"] += watts
    return regions


def _power_map(project, state, config):
    from _pad_ring import def_block
    row = project / "steps/functional_activity_and_external_loads/result.json"
    if not row.is_file():
        raise ValueError("Step 77 left no functional activity result")
    result = json.loads(row.read_text())
    if result.get("status") != "PASS":
        raise ValueError("Step 77 did not complete functional activity power: " + str(result.get("status")))
    reports = [Path(p) for p in result.get("reports", []) if Path(p).name == "instance-power.json"]
    if len(reports) != 1 or not reports[0].is_file():
        raise ValueError("Step 77 left no unique native OpenSTA instance-power.json")
    power_report = reports[0]
    try:
        powers = json.loads(power_report.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"native power report is not valid JSON at {power_report}, "
                         f"line {error.lineno}, column {error.colno}: {error.msg}") from error
    except UnicodeDecodeError as error:
        raise ValueError(f"native power report is not valid JSON at {power_report}, "
                         f"byte {error.start}: invalid UTF-8") from error
    corner = config.get("DEFAULT_CORNER", "")
    native_total = result.get("native_metrics", {}).get("power__total__corner:" + corner)
    if type(native_total) not in (int, float) or not math.isfinite(native_total) or native_total < 0:
        raise ValueError("Step 77 has no finite native power total for " + corner)
    if not isinstance(powers, list) or any(not isinstance(item, dict) or type(item.get("total")) not in (int, float) for item in powers):
        raise ValueError("Native instance-power report has no numeric leaf power list")
    if any(not isinstance(item.get("name"), str) or not item["name"] for item in powers):
        raise ValueError("Native leaf power has no instance name")
    counts = Counter(item["name"] for item in powers)
    duplicates = sorted(name for name, count in counts.items() if count != 1)
    if duplicates:
        raise ValueError("Native leaf power must appear exactly once; duplicate instances: " + ", ".join(duplicates))
    names_reports = [Path(path) for path in result.get("reports", []) if Path(path).name == "leaf-instances.txt"]
    if len(names_reports) != 1 or not names_reports[0].is_file():
        raise ValueError("Missing unique native leaf-instances.txt from step 77")
    native_names = names_reports[0].read_text().splitlines()
    if any(not name for name in native_names) or len(native_names) != len(set(native_names)):
        raise ValueError("Native leaf-instance name report is not a unique instance set")
    missing, unexpected = set(native_names) - counts.keys(), counts.keys() - set(native_names)
    if missing or unexpected:
        raise ValueError(f"Native leaf power set is incomplete: missing {sorted(missing)}; unexpected {sorted(unexpected)}")
    leaf_watts = [float(item["total"]) for item in powers]
    if any(not math.isfinite(value) or value < 0 for value in leaf_watts):
        raise ValueError("Native leaf power is not finite and nonnegative")
    leaf_sum = math.fsum(leaf_watts)
    # OpenSTA PowerResult stores binary32, even when report_power prints more digits.
    # Intersect the aggregate and summed leaf rounding intervals; no watt/percent tolerance.
    def quantum(value):
        return math.ldexp(1.0, max(math.frexp(value)[1] - 24, -149)) if value else math.ldexp(1.0, -149)
    precision = (quantum(native_total) + math.fsum(quantum(value) for value in leaf_watts)) / 2
    if abs(leaf_sum - native_total) > precision:
        raise ValueError(f"Native leaf power does not reconcile with step 77 total: {leaf_sum:.17g} W "
                         f"versus {native_total:.17g} W; missing/extra leaf power or an incomplete report "
                         f"(native binary32 rounding interval {precision:.17g} W)")
    odb = _paths(state.get("odb"), project, corner)
    if len(odb) != 1 or not odb[0].is_file():
        raise ValueError("Final State has no unique readable placed OpenDB")
    instances, missing = [], []
    with def_block(None, odb_path=odb[0]) as block:
        scale = 1e-6 / block.getDbUnitsPerMicron()
        die = block.getDieArea()
        bounds = [v * scale for v in (die.xMin(), die.yMin(), die.xMax(), die.yMax())]
        db_instances = {inst.getName(): inst for inst in block.getInsts()}
        unmatched = counts.keys() - db_instances.keys()
        if unmatched:
            raise ValueError("name differs between OpenSTA and OpenDB: " + ", ".join(sorted(unmatched)))
        missing_power = []
        for name in db_instances.keys() - counts.keys():
            inst = db_instances[name]
            if not inst.isPlaced():
                continue
            # Use the same native master classes as the flow's physical-only netlist exclusion.
            kind = str(inst.getMaster().getType())
            if kind not in {"PAD_SPACER", "CORE_SPACER", "CORE_WELLTAP"} and not kind.startswith("ENDCAP_"):
                missing_power.append(name)
        if missing_power:
            raise ValueError("Placed OpenDB instances missing native power records: " + ", ".join(sorted(missing_power)))
        for item, watts in zip(powers, leaf_watts):
            name = item["name"]
            inst = db_instances[name]
            if not inst.isPlaced():
                if watts != 0:
                    missing.append(name)
                continue
            box = inst.getBBox()
            instances.append((name, watts, (box.xMin() + box.xMax()) * scale / 2,
                              (box.yMin() + box.yMax()) * scale / 2))
    if missing:
        raise ValueError("Native powered leaves lack placement: " + ", ".join(missing))
    return {"method": "4x4 equal die regions; whole native leaf power in its placed bbox centroid bin",
            "source": str(reports[0]), "leaf_instances_source": str(names_reports[0]), "corner": corner, "die_bounds_m": bounds,
            "instance_count": len(powers), "total_power_w": native_total,
            "leaf_sum_power_w": leaf_sum, "native_rounding_interval_w": precision,
            "regions": region_map(instances, bounds)}


def _columns(project, config, state):
    from flow_power_basis import corner_libraries
    from timing_corner_coverage import timed_corners, liberty_pvt, declared_range
    columns = []
    try:
        declared = declared_range(project)
        if declared:
            columns.append({"name": "declared operating range", "min_c": declared["temperature"][0],
                            "max_c": declared["temperature"][1],
                            "source": declared["temperature_source"]})
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        columns.append({"name": "declared operating range", "missing": str(error)})
    try:
        for corner in timed_corners(config, state.get("metrics", {})):
            for path in corner_libraries(config, corner):
                pvt = liberty_pvt(Path(path))
                if pvt is not None:
                    columns.append({"name": "STA " + corner, "max_c": pvt[1],
                                    "source": {"file": path, "field": "nom_temperature"}})
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        columns.append({"name": "STA metadata", "missing": str(error)})
    # Keep the physical range even when optional EM metadata cannot be read.
    try:
        em = project / "steps/candidate_electromigration/result.json"
        if em.is_file():
            for path in json.loads(em.read_text()).get("reports", []):
                path = Path(path)
                if path.suffix != ".json" or not path.is_file():
                    continue
                data = json.loads(path.read_text())
                rule = data.get("per_cut_authority") if isinstance(data, dict) else None
                if isinstance(rule, dict) and rule.get("temperature_c") is not None:
                    columns.append({"name": "EM per-cut column", "max_c": rule["temperature_c"],
                                    "source": {"file": str(path), **rule["source"]}})
        if not any(c["name"].startswith("EM ") for c in columns):
            from em_current_density_check import native_jmax_table
            tech = _paths(config.get("TECH_LEFS"), project, config.get("DEFAULT_CORNER", ""))
            if len(tech) == 1 and tech[0].is_file():
                _, rule = native_jmax_table(tech[0].read_text(), config.get("PDK"))
                if rule:
                    columns.append({"name": "EM configured per-cut column", "max_c": rule["temperature_c"],
                                    "source": rule["source"]})
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        columns.append({"name": "EM metadata", "missing": str(error)})
    return columns


def _observed(metric, value=None, **data):
    return {"metric": metric, "value": value,
            "status": "OBSERVED" if value is not None else "NOT_MEASURED", **data}


def _report(directory, config, *, project=None):
    from flow_native_adapters import Commands
    from thermal_elmer import solve
    if project is None:
        return {}
    project, directory = Path(project), Path(directory)
    destination = directory.parent / "thermal"
    destination.mkdir(exist_ok=True)
    (destination / "temperature.json").unlink(missing_ok=True)
    output = destination / "power-map.json"
    output.unlink(missing_ok=True)
    reports, observations, metrics = [], [], {}
    try:
        state = json.loads((directory / "state_out.json").read_text())
        power = _power_map(project, state, config)
        output.write_text(json.dumps(power, indent=2) + "\n")
        reports.append(str(output))
        observations.append(_observed("thermal_region_power_w", power["total_power_w"],
                                      unit="W", regions=power["regions"], source=power["source"]))
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {"observations": [_observed("thermal_region_power_w", missing=str(error)),
                                  _observed(HOTTEST, missing="No complete placed activity power map")],
                "detail": "Thermal power map NOT_MEASURED: " + str(error)}
    model = project / DECLARATION
    declaration = json.loads(model.read_text()) if model.is_file() else {}
    commands = Commands(destination)
    solved = solve(destination, power["regions"], declaration, commands)
    columns = _columns(project, config, state) if model.is_file() else []
    if columns:
        observations.append(_observed("thermal_temperature_columns", columns))
        observations.extend(_observed("thermal_column_metadata", missing=c["missing"], column=c["name"])
                            for c in columns if "missing" in c)
        observations.extend(_coverage(columns, solved.get("hottest_temperature_c")))
    if solved["status"] == "MEASURED":
        metrics[HOTTEST] = solved["hottest_temperature_c"]
        metrics[COLDEST] = solved["coldest_temperature_c"]
        observations.append(_observed("thermal_temperature_rise_c", solved["temperature_rise_c"],
                                      unit="C", source=str(model)))
    else:
        observations.extend([_observed("thermal_temperature_rise_c", unit="C", missing=solved["detail"]),
                             _observed(HOTTEST, unit="C", missing=solved["detail"])])
    output = destination / "temperature.json"
    output.write_text(json.dumps({**solved, "columns": columns, "declaration": str(model)}, indent=2) + "\n")
    return {"metrics": metrics, "reports": [*reports, str(output), *solved["reports"]],
            "observations": observations, "native_steps": solved["native_steps"],
            "tool_seconds": commands.seconds, "detail": solved["detail"]}


def report(directory, config, *, project=None):
    try:
        return _report(directory, config, project=project)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        reason = f"Thermal metadata NOT_MEASURED: {type(error).__name__}: {error}"
        return {"observations": [_observed(HOTTEST, missing=reason)], "detail": reason}


def _coverage(columns, hottest):
    for label in ("STA", "EM"):
        usable = [c for c in columns if c["name"].startswith(label + " ")
                  and type(c.get("max_c")) in (int, float) and math.isfinite(c["max_c"])]
        column = max(usable, key=lambda c: c["max_c"]) if usable else None
        covered = (type(hottest) in (int, float) and math.isfinite(hottest)
                   and column is not None and hottest <= column["max_c"])
        reason = (f"{label} temperature coverage: hottest {hottest} C; "
                  + (f"hottest available analysis column {column['max_c']} C" if column else "no readable analysis column"))
        yield _observed("thermal__" + label.lower() + "_temperature_coverage", True if covered else None,
                        reason=reason, source=column.get("source") if column else None,
                        **({"missing": reason + "; NOT COVERED / NOT_MEASURED, not a physical temperature violation"}
                           if not covered else {}))


def temperature_checks(project, *, config, metrics):
    """Only the declared junction range is a physical limit; analysis gaps stay unmeasured."""
    project = Path(project)
    try:
        if not (project / DECLARATION).is_file():
            return []
        row = project / "steps/final_electrical_analysis/thermal/temperature.json"
        columns = json.loads(row.read_text())["columns"]
        for column in columns:
            if column["name"] == "declared operating range" and "max_c" in column:
                if any(type(column[key]) not in (int, float) or not math.isfinite(column[key])
                       for key in ("min_c", "max_c") if key in column):
                    raise ValueError("Declared thermal range metadata has no finite numeric bounds")
                if column.get("min_c", column["max_c"]) > column["max_c"]:
                    raise ValueError("Declared thermal range metadata has reversed bounds")
        checks = []
        for column in columns:
            if column["name"] != "declared operating range" or "max_c" not in column:
                continue
            if "min_c" in column:
                checks.append({"metric": COLDEST, "operator": ">=", "limit": column["min_c"],
                               "unit": "C", "source": column["source"],
                               "reason": "declared operating range minimum"})
            checks.append({"metric": HOTTEST, "operator": "<=", "limit": column["max_c"],
                           "unit": "C", "source": column["source"],
                           "reason": "declared operating range maximum"})
        checks.extend({"metric": c["metric"], "limit": None,
                       "source": c["source"], "reason": c["reason"], "missing": c["missing"]}
                      for c in _coverage(columns, metrics.get(HOTTEST)) if c["value"] is None)
        return checks
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
        return [{"metric": "thermal__temperature_metadata", "limit": None,
                 "missing": f"Thermal metadata NOT_MEASURED: {type(error).__name__}: {error}"}]
