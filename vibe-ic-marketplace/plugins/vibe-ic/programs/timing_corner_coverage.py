#!/usr/bin/env python3
"""Which characterized library corners inside the declared operating range were timed.

Timing is signed off at every corner the libraries are characterized for inside
the operating range the design declares. The characterized corners are the
library's own Liberty files: the files next to the ones the run configures
(same directory, same cells), each with the nominal voltage and temperature
its own header declares (``nom_voltage``, ``nom_temperature``). The declared
range is the operating supply voltage and temperature resolved in Phase 1
(``signoff_inputs``). A corner is inside the range when both its voltage and its
temperature are; a design declaring a narrower range than the library needs
only the corners inside it.

A characterized in-range corner whose Liberty is read by none of the timed
corners is NOT_MEASURED, naming it. Timed corners are the corners the native
STA reported (``timing__setup__ws__corner:*``), or at the planning step the
``STA_CORNERS`` the native step was given. Without a declared range nothing is
required here: the missing declaration is already reported by its signoff input.

The signoff corners are the selected corners at the lowest and the highest
characterized voltage inside the declared range, at every temperature
characterized there, read from the Liberty headers only. Delay falls
monotonically with supply voltage but not with temperature, so these corners
bound every intermediate-voltage corner, which is therefore not required. A
library whose Liberty files all state one operating point (headers that do not
name their corner), whose headers state no operating point, or whose one file
is mapped for every corner, is reported and does not select corners. A library whose voltage_map carries more than one
supply (core and IO) is identified by all of them: it is characterized at a
corner where it ships a file with the same full supply set as the file the
configuration maps at that core voltage; otherwise the corner is not timeable,
naming the supply variants it ships (or that no file is mapped at that core
voltage). RC corners: every
RC corner the configuration defines extraction rules for must be timed; rule
files shipped for RC corners the configuration leaves unset are reported.

A design is timed only where every library it instantiates has foundry data:
the required corners are the characterized in-range corners common to the
libraries its netlist instantiates. Each native step's STA_CORNERS
(``timeable_config``) takes the listed corners and the PDK's opt-in corners (a
standard-cell Liberty mapped for a corner the default list leaves out) at which
every instantiated library has a Liberty. A corner one of them lacks is left out
and published as a "not timeable" observation naming that library, not as
NOT_MEASURED.

A corner where OpenSTA black-boxed cells because no Liberty defines them there
(its own link warning, e.g. pad cells of an IO library not characterized at that
corner) is not a timed corner: it is NOT_MEASURED, naming the cells and the
libraries that map no Liberty for it.
A placed master and a PDK filler list do not describe the instances linked
by OpenSTA. Keep its warnings, including warnings about configured fillers,
when the native report does not prove those instances have no signal connections.

    python3 timing_corner_coverage.py <project> --config <resolved config.json>
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import sys
from functools import lru_cache
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

LIBRARY_KEYS = ("CELL_LIBS", "LIB", "PAD_LIBS")
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_SCALE = {"V": 1.0, "mV": 1e-3, "uV": 1e-6}


def liberty_pvt(path: Path) -> tuple[float, float] | None:
    """(volts, degrees C) from the Liberty header's own nominal operating point."""
    found = {}
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", errors="replace") as handle:
        for line in handle:
            if re.match(r"\s*cell\s*\(", line):
                break
            match = re.match(r'\s*(nom_voltage|nom_temperature|voltage_unit)\s*:\s*"?([^;"]+?)"?\s*;', line)
            if match:
                found.setdefault(match[1], match[2].strip())
    unit = re.fullmatch(rf"({_NUMBER})?\s*(V|mV|uV)", found.get("voltage_unit", "1V"))
    try:
        scale = float(unit[1] or 1) * _SCALE[unit[2]] if unit else 1.0
        return float(found["nom_voltage"]) * scale, float(found["nom_temperature"])
    except (KeyError, ValueError):
        return None


def liberty_supplies(path: Path) -> tuple[float, ...]:
    """The distinct non-zero supply voltages of the Liberty header's voltage_map, in volts."""
    values, unit = set(), 1.0
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", errors="replace") as handle:
        for line in handle:
            if re.match(r"\s*cell\s*\(", line):
                break
            scale = re.match(rf'\s*voltage_unit\s*:\s*"?({_NUMBER})?\s*(V|mV|uV)"?\s*;', line)
            if scale:
                unit = float(scale[1] or 1) * _SCALE[scale[2]]
            match = re.match(rf'\s*voltage_map\s*\(\s*"?[^,"]+"?\s*,\s*({_NUMBER})\s*\)', line)
            if match and float(match[1]):
                values.add(round(float(match[1]) * unit, 6))
    return tuple(sorted(values))


def _paths(value) -> list[str]:
    if isinstance(value, dict):
        return [path for group in value.values() for path in _paths(group)]
    if isinstance(value, (list, tuple)):
        return [path for item in value for path in _paths(item)]
    return [] if value in (None, "") else str(value).split()


def _cells(path: Path) -> frozenset:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as handle:
        return frozenset(re.findall(rb'^\s*cell\s*\(\s*"?([^"\s)]+)', handle.read(), re.M))


@lru_cache(maxsize=None)
def _cell_names(path: str) -> frozenset:
    return frozenset(name.decode() for name in _cells(Path(path)))


@lru_cache(maxsize=8)
def _instantiated(netlist: str, stamp: float) -> frozenset:
    text = Path(netlist).read_text(errors="replace")
    return frozenset(re.findall(r"^\s*([A-Za-z_][\w$]*)\s+(?:#\s*\([^;]*?\)\s*)?\\?[^\s(;]+\s*\(", text, re.M))


@lru_cache(maxsize=8)
def _header_cells(header: str, stamp: float) -> frozenset:
    modules = json.loads(Path(header).read_text()).get("modules") or {}
    return frozenset(cell.get("type", "") for module in modules.values()
                     for cell in (module.get("cells") or {}).values())


def instantiated(netlist, header=None) -> frozenset:
    """Cell types the design instantiates: from the Verilog netlist, or before synthesis from
    Yosys's JSON header of the RTL (its cells name the library cells the RTL instantiates)."""
    for source, read in ((netlist, _instantiated), (header, _header_cells)):
        path = Path(str(source)) if source else None
        if path is not None and path.is_file():
            return read(str(path), path.stat().st_mtime)
    return frozenset()


def mapped_corners(config) -> list[str]:
    """STA_CORNERS plus the opt-in corners the PDK maps but does not list.

    A standard-cell Liberty mapped for a PVT pattern (``*_<pvt>``) that no listed corner
    matches is an opt-in corner; it is added at each RC corner the list already uses."""
    import fnmatch
    corners = list(config.get("STA_CORNERS") or [])
    mapping = config.get("CELL_LIBS" if config.get("CELL_LIBS") else "LIB")
    if not isinstance(mapping, dict):
        return corners
    pvts = [pattern[2:] for pattern in mapping if pattern.startswith("*_") and not
            any(character in pattern[2:] for character in "*?[")]
    rcs = list(dict.fromkeys(corner[:-len(pvt) - 1] for corner in corners for pvt in pvts
                             if corner.endswith("_" + pvt)))
    added = [f"{rc}_{pvt}" for pvt in pvts if not any(fnmatch.fnmatchcase(corner, "*_" + pvt)
                                                       for corner in corners) for rc in rcs]
    return corners + added


def timeable_corners(config, netlist, header=None) -> list[str]:
    """STA corners at which every library cell the design instantiates has a Liberty.

    Candidates are the listed corners and the PDK's opt-in corners (``mapped_corners``). A
    corner where some instantiated cell's library maps no Liberty cannot be timed (STA would
    black-box the cell); it is left out. Without a netlist or JSON header the listed
    corners are returned unchanged."""
    from flow_power_basis import corner_libraries
    listed = list(config.get("STA_CORNERS") or [])
    used = instantiated(netlist, header)
    if not used:
        return listed
    corners = mapped_corners(config)
    held = {corner: frozenset().union(*[_cell_names(str(path)) for path in corner_libraries(config, corner)
                                        if Path(path).is_file()]) for corner in corners}
    needed = used & frozenset().union(*held.values())
    return [corner for corner in corners if needed <= held[corner]] or listed


def timeable_config(config, state):
    """The step's config with STA_CORNERS set to the corners its design can be timed at."""
    try:
        from librelane.state import DesignFormat
        netlist, header = state.get(DesignFormat.NETLIST), state.get(DesignFormat.JSON_HEADER)
    except Exception:  # noqa: BLE001 - no State: nothing to limit
        return config
    kept = timeable_corners(config, netlist, header)
    return config if kept == list(config.get("STA_CORNERS") or []) else config.copy(STA_CORNERS=kept)


def characterized(config: dict) -> dict[str, list[Path]]:
    """Per configured library: every Liberty file in its directory with the same cells, i.e. the
    same library characterized at another corner. Keyed by the configured file's name."""
    key = "CELL_LIBS" if config.get("CELL_LIBS") else "LIB"
    configured: dict[Path, set[Path]] = {}
    for path in _paths(config.get(key)) + _paths(config.get("PAD_LIBS")):
        configured.setdefault(Path(path).parent, set()).add(Path(path))
    found = {}
    for directory, paths in configured.items():
        if not directory.is_dir():
            continue
        cells = {path: _cells(path) for path in sorted(directory.iterdir())
                 if path.is_file() and ".lib" in path.suffixes}
        for path in sorted(paths, key=lambda item: item.name):
            family = cells.get(path)
            if family and not any(cells.get(Path(member)) == family for members in found.values()
                                  for member in members[:1]):
                found[path.name] = sorted((other for other, held in cells.items() if held == family),
                                          key=lambda item: (len(item.name), item.name))
    return found


BLACK_BOX = "timing__black_box_cells__corner:"
LINK_LOG_CORNERS = "timing__link_log_corners"
_SETUP_SLACK = "timing__setup__ws__corner:"
_BLACK_BOX = re.compile(
    r"Warning(?: \d+)?: .+ line \d+, module (\S+) not found\. Creating black box for (\S+)\."
)


def timed_corners(config: dict, metrics: dict) -> list[str]:
    """Keep the planner's candidate corners separate from completed STA reports."""
    if LINK_LOG_CORNERS in metrics:
        candidates = [corner for corner in metrics[LINK_LOG_CORNERS]
                      if _measured_slack(metrics.get(_SETUP_SLACK + corner))]
    else:
        candidates = [key[len(_SETUP_SLACK):] for key in metrics if key.startswith(_SETUP_SLACK)]
        candidates = candidates or metrics.get(PLANNED) or list(config.get("STA_CORNERS") or [])
    return [corner for corner in candidates if not metrics.get(BLACK_BOX + corner)]


def _measured_slack(value) -> bool:
    try:
        return value is not True and value is not False and math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _black_box_diagnostics(lines):
    for line in lines:
        match = _BLACK_BOX.fullmatch(line)
        if match and line.count("Warning") == 1 and "Creating black box" not in match[1]:
            yield f"{match[1]} (instance {match[2]})"
        elif re.search(r"\bWarning 198:|Creating black box|\bmodule .+ not found", line):
            # An incomplete or combined diagnostic cannot clear this corner.
            yield line


def _completed_link_log(lines, corner, netlist, design):
    """Read the top-level link and final report delimiters emitted by LibreLane."""
    if not netlist or not isinstance(design, str) or not design:
        return False
    headers = [line for line in lines if line.startswith((
        "Reading timing models for corner ", "Reading top-level netlist at ", "Linking design "))]
    if headers != [f"Reading timing models for corner {corner}…",
                   f"Reading top-level netlist at '{netlist}'…",
                   f"Linking design '{design}' from netlist…"]:
        return False
    start = "%OL_CREATE_REPORT clock.rpt"
    end = "%OL_END_REPORT"
    delimiters = [(index, line) for index, line in enumerate(lines)
                  if line.startswith(("%OL_CREATE_REPORT ", end))]
    if [line for _, line in delimiters[-2:]] != [start, end] or lines.count(start) != 1:
        return False
    first, last = delimiters[-2][0], delimiters[-1][0]
    return (lines.index(headers[-1]) < first
            and any(line.strip() == "report_clock_min_period" for line in lines[first + 1:last]))


INSTANTIATED = "timing__instantiated_libraries"
PLANNED = "timing__planned_corners"


def corner_report(directory: Path, config: dict, *, project: Path | None = None) -> dict:
    """Report instantiated libraries and native link diagnostics for each corner."""
    metrics, reports, incomplete_links = {}, [], []
    try:
        state = json.loads((Path(directory) / "state_in.json").read_text())
    except (OSError, ValueError):
        state = {}
    views = [state.get(key) if isinstance(state, dict) and isinstance(state.get(key), str) else None
             for key in ("nl", "json_h")]
    used = instantiated(*views)
    if config.get("STA_CORNERS"):
        metrics[PLANNED] = list(config["STA_CORNERS"])
    if used:
        # Synthesis maps every design onto the standard-cell library; other libraries count
        # when the design instantiates their cells.
        cells = {Path(path) for path in _paths(config.get("CELL_LIBS" if config.get("CELL_LIBS") else "LIB"))}
        metrics[INSTANTIATED] = sorted(label for label, files in characterized(config).items()
                                       if cells & set(files) or used & _cell_names(str(files[0])))
    signoff = Path(directory).name == "openroad_stapostpnr"
    if signoff:
        metrics[LINK_LOG_CORNERS] = []
    for log in sorted(Path(directory).glob("*/sta.log")):
        try:
            lines = log.read_text(errors="replace").splitlines()
        except OSError:
            continue
        corner = log.parent.name
        missing_ports = set()
        if signoff and corner in metrics.get(PLANNED, []):
            # OpenSTA warns and omits the named connection from its linked graph.
            missing_ports = {line for line in lines if re.search(r"\bWarning 201:", line)}
            if missing_ports:
                incomplete_links.append(
                    f"{corner}: {len(missing_ports)} OpenSTA missing instance port diagnostics")
            elif _completed_link_log(lines, corner, views[0], config.get("DESIGN_NAME")):
                metrics[LINK_LOG_CORNERS].append(corner)
        untimed = sorted(set(_black_box_diagnostics(lines)))
        if untimed:
            metrics[BLACK_BOX + corner] = untimed
        if untimed or missing_ports:
            reports.append(str(log))
    black_boxes = [f"{key.split(':', 1)[1]}: {len(value)} OpenSTA black-box diagnostics"
                   for key, value in metrics.items() if key.startswith(BLACK_BOX)]
    return {"metrics": metrics, "reports": reports, "detail": "; ".join(black_boxes + incomplete_links)}


def _libraries_without(config: dict, corner: str) -> list[str]:
    """Configured corner-mapped libraries (by directory) that map no Liberty for this corner."""
    import fnmatch
    missing = []
    for key in ("CELL_LIBS" if config.get("CELL_LIBS") else "LIB", "PAD_LIBS"):
        value = config.get(key)
        if isinstance(value, dict) and value and not any(
                fnmatch.fnmatchcase(corner, pattern) for pattern in value):
            missing.extend(sorted({Path(path).parent.parent.name for path in _paths(value)}))
    return missing


def _numbers(value, unit_scale: dict[str, float], default_unit: str) -> list[float]:
    if isinstance(value, dict):
        scale = unit_scale.get(str(value.get("unit", default_unit)).replace("°", "").strip())
        if scale is None:
            return []
        return [float(value[key]) * scale for key in ("value", "lo", "hi", "min", "max", "typ", "nom")
                if isinstance(value.get(key), (int, float)) and not isinstance(value.get(key), bool)]
    if isinstance(value, (list, tuple)):
        return [number for item in value for number in _numbers(item, unit_scale, default_unit)]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [float(value) * unit_scale[default_unit]]
    if isinstance(value, str):
        return [float(number) * unit_scale[default_unit] for number in re.findall(_NUMBER, value)]
    return []


def declared_range(project: Path) -> dict | None:
    """{'voltage': (lo, hi) V, 'temperature': (lo, hi) C, 'citations': ...} from Phase 1, or None."""
    from signoff_inputs import DECLARED, resolve
    record = resolve(project, "ic")["inputs"]
    span = {}
    for key, name, scale, unit in (
            ("voltage", "operating_supply_voltage_range", _SCALE, "V"),
            ("temperature", "operating_temperature_range", {"C": 1.0, "degC": 1.0}, "C")):
        item = record.get(name, {})
        numbers = _numbers(item.get("value"), scale, unit) if item.get("status") in DECLARED else []
        if not numbers:
            return None
        span[key] = (min(numbers), max(numbers))
        span[key + "_source"] = {field: item[field] for field in ("status", "citations", "citation", "source")
                                 if field in item}
    return span


def coverage(project: Path, config: dict, metrics: dict | None = None) -> dict | None:
    """Characterized corners inside the declared range, timed or not, per configured library."""
    declared = declared_range(project)
    if declared is None:
        return None
    from flow_power_basis import corner_libraries
    corners = timed_corners(config, metrics or {})
    read = {Path(path) for corner in corners for path in corner_libraries(config, corner)}
    (vlo, vhi), (tlo, thi) = declared["voltage"], declared["temperature"]
    libraries = {}
    mapped = set(_paths(config.get("CELL_LIBS" if config.get("CELL_LIBS") else "LIB"))
                 + _paths(config.get("PAD_LIBS")) + _paths(config.get("EXTRA_LIBS")))
    used = (metrics or {}).get(INSTANTIATED)
    for library, files in characterized(config).items():
        if used is not None and library not in used:
            continue
        points = {}
        # A library with more than one supply (core and IO) is identified by all of them, and
        # nom_voltage names one: it has data at a corner only where the configuration maps it.
        supplies = {path: liberty_supplies(path) for path in files}
        several = any(len(values) > 1 for values in supplies.values())
        for path in files:
            pvt = liberty_pvt(path)
            if pvt is not None:
                entry = points.setdefault((round(pvt[0], 6), round(pvt[1], 6)),
                                          {"files": [], "timed": False, "mapped": False})
                entry["files"].append(path)
                entry["timed"] = entry["timed"] or path in read
                entry["mapped"] = entry["mapped"] or str(path) in mapped
        # Its reference at a core voltage is the full supply set of the file the configuration
        # maps there; another temperature of that core voltage is characterized when the library
        # ships a file there with the same full supply set.
        references = {}
        for (volts, _), entry in points.items():
            references.setdefault(volts, set()).update(
                supplies[path] for path in entry["files"] if str(path) in mapped)
        rows = []
        for (volts, celsius), entry in sorted(points.items()):
            inside = vlo - 1e-9 <= volts <= vhi + 1e-9 and tlo - 1e-9 <= celsius <= thi + 1e-9
            reference = references.get(volts, set())
            rows.append({"corner": entry["files"][0].name.split(".lib")[0], "voltage_v": volts,
                         "temperature_c": celsius, "in_declared_range": inside, "timed": entry["timed"],
                         "has_data": not several or entry["mapped"]
                                     or any(supplies[path] in reference for path in entry["files"]),
                         "reference": sorted(reference),
                         "supplies": sorted({supplies[path] for path in entry["files"]}),
                         "liberty": [str(path) for path in entry["files"]]})
        libraries[library] = rows
    # A library whose Liberty files all state one operating point does not say which corner each
    # file is, and a single file the configuration maps for every timed corner is corner-
    # independent by the PDK's own mapping: neither selects corners; both are reported.
    every = [set(corner_libraries(config, corner)) for corner in config.get("STA_CORNERS") or []]
    unlabelled = sorted(library for library, rows in libraries.items()
                        if not rows or len(rows) == 1 and (len(rows[0]["liberty"]) > 1 or every and all(
                            rows[0]["liberty"][0] in paths for paths in every)))
    # A design is timed only where every library it instantiates has foundry data.
    names = {library: Path(files[0]).parent.parent.name for library, files in characterized(config).items()}
    inside = {library: {(row["voltage_v"], row["temperature_c"]) for row in rows
                        if row["in_declared_range"] and row["has_data"]}
              for library, rows in libraries.items() if library not in unlabelled}
    variants = {library: {(row["voltage_v"], row["temperature_c"]): {"shipped": row["supplies"],
                                                                     "reference": row["reference"]}
                          for row in rows if not row["has_data"]} for library, rows in libraries.items()}
    common = set.intersection(*inside.values()) if inside else set()
    # Delay falls monotonically with supply voltage but not with temperature: the signoff corners
    # are the common corners at the lowest and the highest voltage, at every temperature there.
    low = min((volts for volts, _ in common), default=None)
    high = max((volts for volts, _ in common), default=None)
    for library, rows in libraries.items():
        for row in rows:
            point = (row["voltage_v"], row["temperature_c"])
            row["timeable"] = point in common
            row["voltage_extreme"] = low is not None and not low < row["voltage_v"] < high
            row["libraries_without"] = sorted({names[other] for other, points in inside.items()
                                               if point not in points})
            row["supply_variants"] = {names[other]: variants[other][point] for other, points in inside.items()
                                      if point not in points and point in variants.get(other, {})}
    return {"declared": declared, "timed_corners": corners, "libraries": libraries,
            "unlabelled": {library: [path for row in libraries.pop(library) for path in row["liberty"]]
                                    or [str(path) for path in characterized(config)[library]]
                           for library in unlabelled}}


def supply_analysis_corners(config) -> list[str]:
    """STA corners for IR drop and electromigration.

    Every STA corner, except a corner that is at both the lowest voltage and the lowest
    temperature of the list (by its first library's own Liberty header): there supply current
    and leakage are lowest, so it is never the IR-drop or current-density worst case, which is
    high voltage and high temperature. A list without such a corner is returned unchanged."""
    from flow_power_basis import corner_libraries
    corners = list(config.get("STA_CORNERS") or [])
    points = {}
    for corner in corners:
        libraries = [Path(path) for path in corner_libraries(config, corner)[:1]]
        pvt = liberty_pvt(libraries[0]) if libraries and libraries[0].is_file() else None
        if pvt is None:
            return corners
        points[corner] = pvt
    if not points:
        return corners
    lowest = (min(volts for volts, _ in points.values()), min(celsius for _, celsius in points.values()))
    return [corner for corner in corners if points[corner] != lowest] or corners


def rc_corners(config) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """RC corners the configuration defines extraction rules for, and rule files for further RC
    corners that only sit beside the configured ones (same name but the RC corner's field).

    Only a configured rule set is offered for signoff; a shipped file the configuration does
    not set is reported, not required."""
    rules = config.get("RCX_RULESETS")
    if not isinstance(rules, dict):
        return {}, {}
    defined = {}
    for pattern, path in rules.items():
        if pattern.endswith("_*") and path:
            defined.setdefault(pattern[:-2], []).append(str(path))
    shipped = {}
    for directory in {Path(str(path)).parent for path in _paths(rules)}:
        if not directory.is_dir():
            continue
        groups = {}
        for path in (path for path in directory.iterdir() if path.is_file()):
            parts = path.name.split(".")
            for index in range(len(parts)):
                groups.setdefault((len(parts), index, tuple(parts[:index] + parts[index + 1:])), []).append(path)
        for (_, index, _), members in groups.items():
            tokens = {member.name.split(".")[index]: member for member in members}
            if len(tokens) > 1 and set(defined) & set(tokens):
                for token, member in tokens.items():
                    if token not in defined:
                        shipped.setdefault(token, [])
                        if str(member) not in shipped[token]:
                            shipped[token].append(str(member))
    return defined, shipped


def rc_corner_checks(config: dict) -> list[dict]:
    """NOT_MEASURED for each RC corner the configuration defines rules for that no STA corner
    times; an observation for rule files shipped for RC corners the configuration leaves unset."""
    timed = {corner.split("_", 1)[0] for corner in config.get("STA_CORNERS") or []}
    defined, shipped = rc_corners(config)
    checks = [{"metric": "rc_corner_timed:" + name, "operator": "==", "limit": True, "unit": "corner",
               "rule_files": files, "source": {"files": files, "variable": "RCX_RULESETS"},
               "missing": (f"RC corner {name}: the configuration defines extraction rules for it "
                           f"({', '.join(files)}) and no STA corner is timed at it. "
                           f"Timed RC corners: {', '.join(sorted(timed))}.")}
              for name, files in sorted(defined.items()) if name not in timed]
    if shipped:
        files = sorted(file for group in shipped.values() for file in group)
        checks.append({"metric": "rc_corner_rules_not_configured:" + ",".join(sorted(shipped)),
                       "applicable": False, "rule_files": files,
                       "reason": (f"{' and '.join(sorted(shipped))} RC rule files are shipped ({', '.join(files)}) "
                                  f"but not set by the PDK configuration; timing covers the "
                                  f"{', '.join(sorted(timed & set(defined)))} RC corner(s) only.")})
    return checks


def _variant_text(library: str, found: dict) -> str:
    def text(groups):
        return ", ".join("/".join(f"{value:g} V" for value in group) for group in groups)
    if not found["reference"]:
        return f"; {library}: no mapped reference for this core voltage (ships supplies {text(found['shipped'])})"
    return (f"; {library} ships it only with supplies {text(found['shipped'])}, not the configured "
            f"{text(found['reference'])}")


def characterized_corner_checks(project: Path, *, config: dict | None = None,
                                metrics: dict | None = None) -> list[dict]:
    """NOT_MEASURED for each signoff corner inside the declared range that no timed corner reads, and
    for each RC corner the PDK ships rules for that no timed corner uses."""
    checks = []
    if metrics is not None and LINK_LOG_CORNERS in metrics:
        expected = set(metrics.get(PLANNED, ()))
        expected.update(key[len(_SETUP_SLACK):] for key in metrics if key.startswith(_SETUP_SLACK))
        complete = {corner for corner in metrics[LINK_LOG_CORNERS]
                    if _measured_slack(metrics.get(_SETUP_SLACK + corner))}
        if not complete or expected - complete:
            missing = ", ".join(sorted(expected - complete)) or "no corners reported"
            checks.append({"metric": "timing_link_complete", "operator": "==", "limit": True,
                           "missing": f"No complete OpenSTA link and setup report: {missing}."})
    for key, modules in sorted((metrics or {}).items()):
        if not key.startswith(BLACK_BOX) or not modules:
            continue
        corner = key[len(BLACK_BOX):]
        libraries = _libraries_without(config or {}, corner)
        checks.append({
            "metric": "timing_without_black_boxes:" + corner, "operator": "==", "limit": True,
            "unit": "corner", "black_boxed_cells": modules, "libraries_without_corner": libraries,
            "source": {"tool": "OpenSTA link_design", "message": "Warning 198: module ... not found. "
                       "Creating black box"},
            "missing": (f"Corner {corner} is not timed: OpenSTA link reported {', '.join(modules)} "
                        f"and black-boxed them, so paths through them are untimed. "
                        + (f"Not characterized at this corner: {', '.join(libraries)}."
                           if libraries else ""))})
    checks.extend(rc_corner_checks(config or {}))
    report = coverage(Path(project), config or {}, metrics)
    if report is None:
        return checks
    (vlo, vhi), (tlo, thi) = report["declared"]["voltage"], report["declared"]["temperature"]
    for library, files in report["unlabelled"].items():
        checks.append({"metric": "liberty_corner_unstated:" + library, "applicable": False, "liberty": files,
                       "reason": (f"The Liberty files of {library}'s library ({len(files)}) state one operating "
                                  f"point between them, or one file is mapped for every corner, so they do "
                                  f"not say which corner each is; that library does not select the timed "
                                  f"corners.")})
    for library, rows in report["libraries"].items():
        timed = [row["corner"] for row in rows if row["in_declared_range"] and row["timed"]]
        for row in rows:
            if not row["in_declared_range"] or row["timed"] or not row["has_data"]:
                continue
            if not row["voltage_extreme"]:
                continue
            if not row["timeable"]:
                checks.append({
                    "metric": "corner_not_timeable:" + row["corner"], "applicable": False,
                    "voltage_v": row["voltage_v"], "temperature_c": row["temperature_c"],
                    "libraries_without_corner": row["libraries_without"],
                    **({"supply_variants": row["supply_variants"]} if row["supply_variants"] else {}),
                    "reason": (f"not timeable: {', '.join(row['libraries_without'])} has no Liberty at "
                               f"{row['voltage_v']:g} V, {row['temperature_c']:g} C ({row['corner']}); "
                               f"foundry data"
                               + "".join(_variant_text(library, found)
                                         for library, found in row["supply_variants"].items()))})
                continue
            checks.append({
                "metric": "characterized_corner_timed:" + row["corner"], "operator": "==", "limit": True,
                "unit": "corner", "liberty": row["liberty"],
                "voltage_v": row["voltage_v"], "temperature_c": row["temperature_c"],
                "declared_range": {"voltage_v": [vlo, vhi], "temperature_c": [tlo, thi],
                                   "sources": {key: report["declared"][key + "_source"]
                                               for key in ("voltage", "temperature")}},
                "source": {"file": row["liberty"][0], "attributes": ["nom_voltage", "nom_temperature"]},
                "missing": (f"Characterized corner {row['corner']} ({row['voltage_v']:g} V, "
                            f"{row['temperature_c']:g} C) is inside the declared operating range "
                            f"({vlo:g} to {vhi:g} V, {tlo:g} to {thi:g} C) and no timed corner reads its "
                            f"Liberty. Timed corners: {', '.join(report['timed_corners']) or 'none'}; "
                            f"in-range characterized corners of the library of {library} timed: "
                            f"{', '.join(timed) or 'none'}.")})
    return checks


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("project", type=Path)
    parser.add_argument("--config", type=Path, required=True, help="resolved LibreLane config.json")
    parser.add_argument("--metrics", type=Path, help="JSON object of native metrics")
    args = parser.parse_args(argv)
    metrics = json.loads(args.metrics.read_text()) if args.metrics else {}
    report = coverage(args.project, json.loads(args.config.read_text()), metrics)
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
