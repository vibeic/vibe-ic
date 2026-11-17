"""Step-77 native leaf power on placed regions, then a declared native Elmer solve.

A power map needs no package assumption. A temperature does: absent package
boundary/material declarations remain unmeasured, including a bare die.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from flow_activity import _paths

DECLARATION = "input/thermal/package.json"
HOTTEST = "thermal__hottest_temperature_c"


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
    powers = json.loads(reports[0].read_text())
    corner = config.get("DEFAULT_CORNER", "")
    odb = _paths(state.get("odb"), project, corner)
    if len(odb) != 1 or not odb[0].is_file():
        raise ValueError("Final State has no unique readable placed OpenDB")
    instances, missing = [], []
    with def_block(None, odb_path=odb[0]) as block:
        scale = 1e-6 / block.getDbUnitsPerMicron()
        die = block.getDieArea()
        bounds = [v * scale for v in (die.xMin(), die.yMin(), die.xMax(), die.yMax())]
        for item in powers:
            name, watts = item["name"], float(item["total"])
            if not math.isfinite(watts) or watts < 0:
                raise ValueError(f"Native OpenSTA power for {name} is not finite and nonnegative")
            inst = block.findInst(name)
            if inst is None or not inst.isPlaced():
                if watts != 0:
                    missing.append(name)
                continue
            box = inst.getBBox()
            instances.append((name, watts, (box.xMin() + box.xMax()) * scale / 2,
                              (box.yMin() + box.yMax()) * scale / 2))
    if missing:
        raise ValueError("Native powered leaves lack placement: " + ", ".join(missing))
    return {"method": "4x4 equal die regions; whole native leaf power in its placed bbox centroid bin",
            "source": str(reports[0]), "corner": corner, "die_bounds_m": bounds,
            "instance_count": len(powers), "total_power_w": sum(float(p["total"]) for p in powers),
            "regions": region_map(instances, bounds)}


def _columns(project, config, state):
    from flow_power_basis import corner_libraries
    from timing_corner_coverage import timed_corners, liberty_pvt, declared_range
    columns = []
    declared = declared_range(project)
    if declared:
        columns.append({"name": "declared operating range", "min_c": declared["temperature"][0],
                        "max_c": declared["temperature"][1],
                        "source": declared["temperature_source"]})
    for corner in timed_corners(config, state.get("metrics", {})):
        for path in corner_libraries(config, corner):
            pvt = liberty_pvt(Path(path))
            if pvt is not None:
                columns.append({"name": "STA " + corner, "max_c": pvt[1],
                                "source": {"file": path, "field": "nom_temperature"}})
    # The actual EM report retains the per-cut rule the native checker applied.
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
    return columns


def _observed(metric, value=None, **data):
    return {"metric": metric, "value": value,
            "status": "OBSERVED" if value is not None else "NOT_MEASURED", **data}


def report(directory, config, *, project=None):
    from flow_native_adapters import Commands
    from thermal_elmer import solve
    if project is None:
        return {}
    project, directory = Path(project), Path(directory)
    destination = directory.parent / "thermal"
    destination.mkdir(exist_ok=True)
    reports, observations, metrics = [], [], {}
    try:
        state = json.loads((directory / "state_out.json").read_text())
        power = _power_map(project, state, config)
        output = destination / "power-map.json"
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
    columns = _columns(project, config, state)
    observations.append(_observed("thermal_temperature_columns", columns or None))
    if solved["status"] == "MEASURED":
        metrics[HOTTEST] = solved["hottest_temperature_c"]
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


def temperature_checks(project, *, config, metrics):
    """Only a declared thermal model enables temperature checks; no new default gate."""
    project = Path(project)
    if not (project / DECLARATION).is_file():
        return []
    row = project / "steps/final_electrical_analysis/thermal/temperature.json"
    columns = json.loads(row.read_text()).get("columns", []) if row.is_file() else []
    declared = [c for c in columns if c["name"] == "declared operating range"]
    sta = [c for c in columns if c["name"].startswith("STA ")]
    em = [c for c in columns if c["name"].startswith("EM ")]
    selected = [*declared, *([max(sta, key=lambda c: c["max_c"])] if sta else []), *em]
    return [{"metric": HOTTEST,
             "operator": "within_declared_bounds" if "min_c" in c else "<=",
             "limit": {"min": c["min_c"], "max": c["max_c"]} if "min_c" in c else c["max_c"],
             "unit": "C", "source": c["source"], "reason": c["name"]} for c in selected]
