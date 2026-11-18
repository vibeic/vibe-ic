"""Native Elmer steady-state heat solve for an explicitly declared die/package boundary.

Regions tile one rectangular die. The declared top-to-ambient resistance is a
boundary resistance, not thetaJA: die conduction is solved separately by Elmer.
Other die faces are adiabatic only when the declaration explicitly says so.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

BOUNDARY = "uniform_top_convection_other_faces_adiabatic"
REQUIRED = ("ambient_temperature_c", "die_thickness_m", "die_thermal_conductivity_w_per_m_k",
            "package_top_to_ambient_resistance_k_per_w", "boundary_condition")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _regions(regions):
    if not isinstance(regions, list) or not regions:
        raise ValueError("no powered regions were supplied")
    for r in regions:
        if (any(not _number(r.get(k)) for k in ("x0_m", "x1_m", "y0_m", "y1_m", "power_w"))
                or r["x1_m"] <= r["x0_m"] or r["y1_m"] <= r["y0_m"] or r["power_w"] < 0):
            raise ValueError("region bounds and native power must be finite, ordered and nonnegative")
    xs = sorted({r[k] for r in regions for k in ("x0_m", "x1_m")})
    ys = sorted({r[k] for r in regions for k in ("y0_m", "y1_m")})
    cells = {(r["x0_m"], r["x1_m"], r["y0_m"], r["y1_m"]): r for r in regions}
    keys = [(a, b, c, d) for c, d in zip(ys, ys[1:]) for a, b in zip(xs, xs[1:])]
    if len(cells) != len(regions) or set(cells) != set(keys):
        raise ValueError("regions must tile a nonoverlapping Cartesian rectangular die")
    return xs, ys, [cells[k] for k in keys]


def _grid(path, xs, ys, thickness):
    nx, ny = len(xs) - 1, len(ys) - 1
    ids = [[1 + y * nx + x for x in range(nx)] for y in range(ny)]
    join = lambda values: " ".join(format(v, ".17g") for v in values)
    path.write_text("\n".join([
        "Version = 210903", "Coordinate System = Cartesian 3D",
        f"Subcell Divisions in 3D = {nx} {ny} 1",
        "Subcell Limits 1 = " + join(xs), "Subcell Limits 2 = " + join(ys),
        "Subcell Limits 3 = " + join([0, thickness]), "Material Structure in 2D",
        *(" ".join(map(str, row)) for row in reversed(ids)), "End",
        f"Materials Interval = 1 {nx * ny}", "Boundary Definitions",
        *(f"1 0 {i} 1" for i in range(1, nx * ny + 1)), "End",
        "Numbering = Horizontal", "Element Degree = 1", "Element Innernodes = False",
        "Triangles = False", "Surface Elements = 64", "Minimum Element Divisions = 2 2 2", ""]))


def _top_boundary(mesh):
    nodes = {int(p[0]): float(p[4]) for line in (mesh / "mesh.nodes").read_text().splitlines()
             if (p := line.split())}
    highest = max(nodes.values())
    lines, count = [], 0
    for line in (mesh / "mesh.boundary").read_text().splitlines():
        parts = line.split()
        top = all(nodes[int(n)] == highest for n in parts[5:])
        parts[1] = "1" if top else "2"
        count += int(top)
        lines.append(" ".join(parts))
    if not count:
        raise ValueError("native ElmerGrid mesh contains no top boundary elements")
    (mesh / "mesh.boundary").write_text("\n".join(lines) + "\n")


def _sif(path, regions, d, area):
    ambient_k = d["ambient_temperature_c"] + 273.15
    h = 1 / (d["package_top_to_ambient_resistance_k_per_w"] * area)
    body = []
    for i, r in enumerate(regions, 1):
        volume = (r["x1_m"] - r["x0_m"]) * (r["y1_m"] - r["y0_m"]) * d["die_thickness_m"]
        body.extend([f"Body {i}", "  Equation = 1", "  Material = 1", f"  Body Force = {i}", "End",
                     f"Body Force {i}", f"  Volumetric Heat Source = Real {r['power_w'] / volume:.17g}", "End"])
    path.write_text("\n".join([
        "Header", '  Mesh DB "." "thermal"', "End", "Simulation",
        '  Coordinate System = "Cartesian 3D"', "  Simulation Type = Steady State",
        "  Steady State Max Iterations = 1", "  Output Intervals = 1", '  Post File = "temperature.vtu"', "End",
        "Equation 1", "  Active Solvers(2) = 1 2", "End",
        "Solver 1", "  Equation = Heat Equation", '  Procedure = "HeatSolve" "HeatSolver"',
        "  Variable = Temperature", "  Variable Dofs = 1", "  Linear System Solver = Direct",
        "  Nonlinear System Max Iterations = 1", "End",
        "Solver 2", "  Equation = SaveScalars", '  Procedure = "SaveData" "SaveScalars"',
        '  Filename = "temperature.dat"', "  Json Format = Logical True", "  File Append = Logical False",
        "  Variable 1 = Temperature", "  Operator 1 = max",
        "  Variable 2 = Temperature", "  Operator 2 = min", "End",
        "Material 1", f"  Heat Conductivity = Real {d['die_thermal_conductivity_w_per_m_k']:.17g}", "End",
        *body, "Boundary Condition 1", "  Target Boundaries(1) = 1",
        f"  Heat Transfer Coefficient = Real {h:.17g}", f"  External Temperature = Real {ambient_k:.17g}", "End",
        "Boundary Condition 2", "  Target Boundaries(1) = 2", "  Heat Flux = Real 0", "End", ""]))


def _temperatures(path):
    native = json.loads(path.read_text())
    if not isinstance(native, dict) or not isinstance(native.get("names"), list) or not isinstance(native.get("values"), list):
        raise ValueError("Native SaveScalars JSON has no temperature sample table")
    names, samples = native["names"], native["values"]
    if not samples or not isinstance(samples[-1], list) or len(samples[-1]) != len(names):
        raise ValueError("Native SaveScalars JSON has no complete temperature sample")
    if not all(isinstance(name, str) for name in names):
        raise ValueError("Native SaveScalars JSON has invalid temperature names")
    values = samples[-1]
    output = {}
    for name, value in zip(names, values):
        words = set(re.findall(r"[a-z]+", name.lower()))
        for key in ("min", "max"):
            if {key, "temperature"} <= words and _number(value):
                output[key] = value - 273.15
    if set(output) != {"min", "max"}:
        raise ValueError("native SaveScalars JSON has no finite min/max temperature")
    if output["min"] > output["max"]:
        raise ValueError("Native temperature minimum exceeds maximum")
    return output


def solve(directory, regions, declaration, commands):
    """Run native Elmer; return measurements, never choose a signoff limit or default physics."""
    directory = Path(directory)
    declaration = declaration if isinstance(declaration, dict) else {}
    missing = [k for k in REQUIRED if declaration.get(k) is None]
    result = {"status": "NOT_MEASURED", "reports": [], "native_steps": [], "missing_declarations": missing}
    if missing:
        result["detail"] = "Missing declared package thermal data: " + ", ".join(missing)
        return result
    if (declaration["boundary_condition"] != BOUNDARY
            or any(not _number(declaration[k]) for k in REQUIRED[:-1])
            or any(declaration[k] <= 0 for k in REQUIRED[1:-1])
            or declaration["ambient_temperature_c"] <= -273.15):
        result["detail"] = "Invalid declared die material, thermal boundary or ambient temperature."
        return result
    try:
        xs, ys, ordered = _regions(regions)
        directory.mkdir(parents=True, exist_ok=True)
        grid, sif = directory / "thermal.grd", directory / "thermal.sif"
        _grid(grid, xs, ys, declaration["die_thickness_m"])
        first = len(commands.records)
        run = commands.run(["ElmerGrid", "1", "2", grid.name, "-out", "thermal"], cwd=directory)
        result["reports"] = [str(grid)]
        result["native_steps"].append({"name": "ElmerGrid", "ran": run is not None,
                                       "exit_code": run.returncode if run is not None else None})
        if run is None or run.returncode:
            result["detail"] = "Native ElmerGrid did not complete the declared geometry mesh."
        else:
            _top_boundary(directory / "thermal")
            _sif(sif, ordered, declaration, (xs[-1] - xs[0]) * (ys[-1] - ys[0]))
            (directory / "temperature.dat.json").unlink(missing_ok=True)
            run = commands.run(["ElmerSolver", sif.name], cwd=directory)
            result["native_steps"].append({"name": "Elmer.HeatSolver", "ran": run is not None,
                                           "exit_code": run.returncode if run is not None else None})
            result["reports"].append(str(sif))
            report = directory / "temperature.dat.json"
            if run is None or run.returncode or not report.is_file():
                result["detail"] = "Native Elmer HeatSolver left no completed steady-state temperature report."
            else:
                temp = _temperatures(report)
                result.update(status="MEASURED", hottest_temperature_c=temp["max"],
                              coldest_temperature_c=temp["min"],
                              temperature_rise_c=temp["max"] - declaration["ambient_temperature_c"],
                              detail="Native Elmer steady state on declared die and uniform top-package boundary; other faces declared adiabatic.")
                result["reports"].extend(str(p) for p in directory.glob("temperature*"))
                result["reports"].extend(str(p) for p in (directory / "thermal").glob("temperature*.vtu"))
        result["reports"].extend(r["log"] for r in commands.records[first:])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["detail"] = "Thermal solve NOT_MEASURED: " + str(exc)
    return result
