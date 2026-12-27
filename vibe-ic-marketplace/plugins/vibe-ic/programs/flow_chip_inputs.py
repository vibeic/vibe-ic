#!/usr/bin/env python3
"""Generate native Chip inputs from the elaborated core and active PDK."""
from __future__ import annotations

import copy
import fnmatch
import json
import math
import os
from pathlib import Path
import re
import vibeic_temp as tempfile
import time
from typing import Any

import _l_doc_pad_placement as placement_docs
import _pad_ring as pads
import io_pad_chip_top_gen as electrical
import pad_ring_power_up as power_up


SIDES = {"N": "NORTH", "E": "EAST", "S": "SOUTH", "W": "WEST"}


def _required(config: dict, key: str):
    value = config.get(key)
    if value is None or value == [] or value == {} or value == "":
        raise FileNotFoundError(f"Missing {key}")
    return value


def _ports(header: dict, top: str) -> list[dict]:
    result = []
    for name, port in header["modules"][top]["ports"].items():
        direction = port["direction"]
        if direction not in {"input", "output"}:
            raise ValueError(f"Unsupported inout port {name!r}: missing output-enable behavior")
        width = len(port["bits"])
        low = int(port.get("offset", 0))
        high = low + width - 1
        msb, lsb = (low, high) if port.get("upto") else (high, low)
        result.append({"name": name, "direction": direction, "width": width,
                       "msb": msb, "lsb": lsb,
                       "indexed": width > 1 or bool(low) or "upto" in port})
    return result


def _bits(port: dict) -> list[str]:
    if not port["indexed"]:
        return [port["name"]]
    step = 1 if port["msb"] < port["lsb"] else -1
    return [f"{port['name']}[{i}]" for i in range(port["msb"], port["lsb"] + step, step)]


def _scan_ports(project: Path, core_ports: list[dict]) -> list[dict]:
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    _, document = load_l_doc(project, "L20")
    directions = {bit: port["direction"] for port in core_ports for bit in _bits(port)}
    result = []
    for chain in l_doc_fields(document).get("scan_chains") or []:
        for key, direction in (("scan_enable", "input"), ("scan_in", "input"), ("scan_out", "output")):
            name = chain.get(key)
            if not name:
                continue
            if name in directions:
                if directions[name] != direction:
                    raise ValueError(f"Conflicting scan endpoint direction: {name}")
                continue
            if "[" in name or "]" in name:
                raise ValueError(f"Missing scan endpoint port width: {name}")
            result.append({"name": name, "direction": direction, "width": 1,
                           "msb": 0, "lsb": 0, "indexed": False})
            directions[name] = direction
    tap = l_doc_fields(document).get("jtag_tap")
    for role, name in (tap.get("pins") or {}).items() if isinstance(tap, dict) else ():
        direction = "output" if role == "TDO" else "input"
        if directions.get(name, direction) != direction:
            raise ValueError(f"Conflicting TAP pin direction: {name}")
        if name not in directions:
            result.append({"name": name, "direction": direction, "width": 1,
                           "msb": 0, "lsb": 0, "indexed": False})
            directions[name] = direction
    return result


def _interface_source_documents(project: Path, scanned: list[str]):
    from l_doc_consumer_contract import load_l_doc, l_doc_fields
    from step_input_scope import deny_segments, DENY_FILENAME_RE
    from _reference_flow_boundary import has_name_word, ORACLE_TREE_SEGMENTS

    _, document = load_l_doc(project, "L20")
    sources = [*scanned, *l_doc_fields(document).get(
        "scan_topology_scan", {}).get("documents_scanned", [])]
    project_root = project.resolve()
    root = (project / "input/docs").resolve()
    excluded = set(deny_segments())
    result = []
    for source in dict.fromkeys(sources):
        path = project / source
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            continue
        for candidate in (path.relative_to(project), resolved.relative_to(project_root)):
            if candidate.suffix.lower() not in {".md", ".txt", ".rst"}:
                break
            if any(part.lower() in excluded or has_name_word(part, ORACLE_TREE_SEGMENTS)
                   for part in candidate.parts[:-1]):
                break
            denied = re.search(DENY_FILENAME_RE, candidate.name, re.I)
            if (denied and not denied[0].lower().startswith("_test.")
                    or has_name_word(candidate.stem, ORACLE_TREE_SEGMENTS)):
                break
        else:
            result.append(source)
    return result


def _interface_pad_sides(project: Path, ports: list[dict], params: dict, scanned: list[str]):
    from l20_dft_scan_topology_extract import _HEADING_RE, _INTENT_OPTION_RE

    by_name = {port["name"]: port for port in ports}
    directions = {bit: port["direction"] for port in ports for bit in _bits(port)}
    sides = {side: [] for side in SIDES}
    for path in scanned:
        columns, fence, sections = None, None, []
        for line in (project / path).read_text(errors="replace").splitlines():
            marker = re.match(r"^\s*(`{3,}|~{3,})(.*)$", line)
            if fence:
                if (marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1]
                        and not marker[2].strip()):
                    fence = None
                continue
            if marker:
                fence = (marker[1][0], len(marker[1]))
                columns = None
                continue
            heading = _HEADING_RE.match(line)
            if heading:
                depth, title = len(heading[1]), heading[2].strip()
                sections = [(level, name) for level, name in sections if level < depth]
                sections.append((depth, title))
                columns = None
                continue
            section = " / ".join(title for _, title in sections)
            if _INTENT_OPTION_RE.search(section) or placement_docs._is_denied(section) is not None:
                continue
            cells = placement_docs._cells(line)
            if not cells:
                if not line.strip().startswith("|"):
                    columns = None
                continue
            headings = [re.sub(r"[^a-z]", "", cell.lower()) for cell in cells]
            if headings[0] in {"signal", "signals", "port", "pin", "net"}:
                side = next((i for i, heading in enumerate(headings) if heading in
                             {"padside", "dieside", "padedge"}), None)
                if side is not None:
                    columns = (side, headings.index("direction") if "direction" in headings else None)
                    continue
            if columns is None or placement_docs._is_denied(line) is not None:
                continue
            side_column, direction_column = columns
            if len(cells) <= max(side_column, direction_column or 0):
                continue
            prefix = re.match(r"^`[^`]+`(?:\s*(?:,|and|、)\s*`[^`]+`)*", cells[0])
            names = placement_docs._TICKED_RE.findall(prefix[0]) if prefix else [cells[0]]
            side = placement_docs._side_of(cells[side_column])
            if side is None:
                continue
            direction = cells[direction_column].lower() if direction_column is not None else None
            if direction in {"supply", "power", "ground"}:
                continue
            for name in names:
                if not re.fullmatch(r"[A-Za-z_$][\w$]*(?:\[[^\]]+\])?", name):
                    continue
                bits = _bits(by_name[name]) if name in by_name else [name]
                indexed = re.fullmatch(r"(.+)\[([^\]]+)\]", name)
                if indexed:
                    base, expression = indexed.groups()
                    values = placement_docs.resolve_bits(expression, params)
                    if values is not None:
                        bits = [f"{base}[{value}]" for value in values]
                    elif base in by_name:
                        quantified = re.search(r"\bfor each\s+" + re.escape(expression)
                            + r"\s+from\s+(.+?)\s+through\s+(.+?)$", cells[0].replace("`", ""), re.I)
                        values = (placement_docs.resolve_bits(":".join(quantified.groups()), params)
                                  if quantified else None)
                        if values is not None:
                            bits = [f"{base}[{value}]" for value in values]
                for bit in bits:
                    if direction in {"input", "output", "inout"} and bit in directions and direction != directions[bit]:
                        raise ValueError(f"Conflicting pad interface direction: {bit}")
                    if bit not in sides[side]:
                        sides[side].append(bit)
    return sides


def netlist_area(config, state, toolbox, directory, on_tool_run=None, *, database=False):
    """Read native area from the current netlist or an imported routed database."""
    from librelane.steps import Step, StepError, StepException

    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "area.tcl"
    script.write_text("source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\n" +
        ("read_current_odb\n" if database else "read_pnr_libs\nread_lefs\nread_current_netlist\n") +
        "report_design_area_metrics\n" + ("report_cell_usage\n" if database else ""))
    step = Step.factory.get("OpenROAD.Floorplan")(config, state)
    if database:
        from librelane.state import DesignFormat
        step.inputs = [*step.inputs, DesignFormat.ODB]
    step.get_script_path = lambda: str(script)
    started = time.monotonic()
    code, ran, status, detail = None, False, "NOT_MEASURED", ""
    try:
        step.start(toolbox=toolbox, step_dir=str(directory))
        area = json.loads((directory / "or_metrics_out.json").read_text()).get("design__instance__area")
        code, ran, status = 0, True, "PASS" if area is not None else "NOT_MEASURED"
        return area
    except (StepException, FileNotFoundError) as exc:
        code, ran, status, detail = None, False, "NOT_MEASURED", str(exc)
        raise
    except StepError as exc:
        code, ran, status, detail = getattr(getattr(exc, "underlying_error", None), "returncode", 1) or 1, True, "FAIL", str(exc)
        raise
    except Exception as exc:
        detail = str(exc)
        raise
    finally:
        if on_tool_run is not None:
            on_tool_run({"name": "OpenROAD.ReportDesignArea", "ran": ran, "exit_code": code,
                "status": status, "tool_seconds": time.monotonic() - started,
                "detail": detail, "reports": str(directory)})


def _native_core(project: Path, core_config: dict, destination: Path, on_tool_run=None):
    from flow_config import create_native_flow, native_defaults
    from librelane.common import Toolbox
    from librelane.state import DesignFormat, State
    from librelane.steps import Step, StepError, StepException

    from flow_native_adapters import container_cpus
    os.environ["_OPENLANE_MAX_CORES"] = str(min(8, container_cpus()))
    owner = create_native_flow("Chip", core_config, design_dir=str(project),
                               pdk_root=os.environ.get("PDK_ROOT"))
    owner.config = native_defaults(owner.config)
    native = owner.config.to_raw_dict()
    run_root = Path(tempfile.mkdtemp(prefix="core_", dir=tempfile.current_run() / "core_inputs"))
    toolbox = Toolbox(str(run_root / "tool_tmp"))
    state = State()
    runs = []
    def observed(run):
        runs.append({"name": run["name"], "tool_seconds": run["tool_seconds"]})
        if on_tool_run is not None:
            on_tool_run(run)
    try:
        for name in ("Yosys.JsonHeader", "Yosys.Synthesis"):
            step = Step.factory.get(name)(owner.config, state)
            directory = run_root / name.lower().replace(".", "_")
            directory.mkdir(parents=True, exist_ok=True)
            started = time.monotonic()
            cwd = Path.cwd()
            code, ran, status, detail = None, False, "NOT_MEASURED", ""
            try:
                os.chdir(directory)
                state = step.start(toolbox=toolbox, step_dir=str(directory))
                code, ran, status = 0, True, "PASS"
            except StepException as exc:
                detail = str(exc)
                raise
            except StepError as exc:
                code = getattr(getattr(exc, "underlying_error", None), "returncode", None)
                ran, status, detail = True, "FAIL", str(exc)
                raise
            except Exception as exc:
                detail = str(exc)
                raise
            finally:
                os.chdir(cwd)
                elapsed = time.monotonic() - started
                observed({"name": name, "ran": ran, "exit_code": code,
                          "status": status, "tool_seconds": elapsed,
                          "detail": detail, "reports": str(directory)})
        area = netlist_area(owner.config, state, toolbox, run_root / "openroad_area", observed)
    finally:
        (destination / "sizing.json").write_text(json.dumps({"runs": runs,
            "top": core_config["DESIGN_NAME"], "state_out": str(run_root / "yosys_synthesis/state_out.json"),
            "tool_seconds": sum(run["tool_seconds"] for run in runs)}, indent=2) + "\n")
    header_path = Path(str(state[DesignFormat.JSON_HEADER]))
    header = json.loads(header_path.read_text())
    native["_json_header_dir"] = header_path.parent
    if area is None or float(area) <= 0:
        raise FileNotFoundError("Missing native OpenROAD design__instance__area")
    return native, _ports(header, core_config["DESIGN_NAME"]), float(area), runs


def _side_ports(project: Path, ports: list[dict]):
    placement, params, unreadable, scanned = placement_docs.read_project_placement(project)
    interface_sources = _interface_source_documents(project, scanned)
    interface_params = {}
    for source in interface_sources:
        if source not in scanned:
            scanned.append(source)
        try:
            text = (project / source).read_text(errors="replace")
            for name, value in placement_docs.parse_parameter_defaults(text).items():
                if name in interface_params and interface_params[name] != value:
                    raise placement_docs.PadPlacementError(
                        "L_DOC_PARAMETER_DEFAULT_AMBIGUOUS",
                        f"parameter {name!r} is given two different defaults "
                        f"({interface_params[name]} and {value}) across the design's own documents")
                interface_params[name] = value
        except OSError as exc:
            unreadable.append({"file": source, "reason": placement_docs.pathless_os_error(exc)})
        except placement_docs.PadPlacementError as exc:
            unreadable.append({"file": source, "reason": exc.message})
    if unreadable:
        raise ValueError(f"Unreadable pad placement documents: {unreadable}")
    by_name = {port["name"]: _bits(port) for port in ports}
    available = {bit for bits in by_name.values() for bit in bits}
    sides = {side: [] for side in SIDES}
    if placement is not None:
        declared, unresolved = placement_docs.expand_side_ports(placement, params)
        if unresolved:
            raise ValueError(f"Unresolved pad placement: {unresolved}")
        groups, records = placement_docs.resolve_declared_pad_groups(
            placement, ports, params=params, project=project)
        if any(not record["resolved_nets"] for record in records):
            raise ValueError(f"Unresolved pad placement groups: {records}")
        for side in SIDES:
            for name in [*declared.get(side, []), *groups.get(side, [])]:
                sides[side].extend(by_name.get(name, [name]))
    for side, names in _interface_pad_sides(project, ports, interface_params, interface_sources).items():
        sides[side].extend(name for name in names if name not in sides[side])
    assigned = [bit for side in sides.values() for bit in side]
    if len(set(assigned)) != len(assigned):
        raise ValueError("Conflicting pad placement: a signal occurs more than once")
    unknown = set(assigned) - available
    if unknown:
        raise ValueError(f"Unknown pad placement signals: {sorted(unknown)}")
    for port in ports:
        for bit in _bits(port):
            if bit not in assigned:
                side = min(SIDES, key=lambda item: len(sides[item]))
                sides[side].append(bit)
    return sides, placement, scanned


def _paths(value) -> list[Path]:
    if isinstance(value, dict):
        return list(dict.fromkeys(path for group in value.values() for path in _paths(group)))
    if isinstance(value, (str, os.PathLike)):
        return [Path(str(value))]
    return [Path(str(path)) for path in value or []]


def _selected_slot(project: Path):
    """Read the selected operator slot; its published rectangles are inputs."""
    import _submission_template as submission
    import yaml

    root = project / submission.SLOTS_DIR_REL
    files = sorted([*root.glob("*.yaml"), *root.glob("*.yml"), *root.glob("*.json")])
    if not files:
        return None
    report = project / submission.REPORT_REL
    declared = (json.loads(report.read_text()).get("ingest", {}).get("declared_slot")
                if report.is_file() else None)
    answers = project / submission.DESIGN_ANSWERS_REL
    if answers.is_file():
        operator = json.loads(answers.read_text()).get("operator_template") or {}
        selected = operator.get("slot")
        if declared and selected and declared != selected:
            raise ValueError(f"Conflicting selected operator slots: {declared!r}, {selected!r}")
        declared = selected or declared
    if not declared:
        raise ValueError("Operator slots are supplied but no slot is selected in the design inputs")
    records = []
    for path in files:
        try:
            value = yaml.safe_load(path.read_text())
        except yaml.YAMLError as exc:
            raise ValueError(f"Unreadable operator slot: {path}: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"Unreadable operator slot: {path}")
        record = value
        if "die_area" not in value:
            _, name = submission._first_key(value, submission.SLOT_NAME_KEYS)
            record = {"slot": name or path.stem,
                      "die_area": submission._rect_field(value, submission.DIE_AREA_KEY),
                      "core_area": submission._rect_field(value, submission.CORE_AREA_KEY),
                      "pads": submission._pad_lists(value, set())}
        if record.get("slot") == declared:
            records.append(record)
    if len(records) != 1:
        raise ValueError(f"Selected operator slot {declared!r} has {len(records)} matching records")
    return records[0]


def _slot_geometry(native: dict, slot: dict) -> dict:
    import _submission_template as submission

    native = dict(native)
    for field, key in (("die_area", "DIE_AREA"), ("core_area", "CORE_AREA")):
        value = slot.get(field)
        if value is None and field == "core_area":
            continue
        rect = submission.parse_rect((value or {}).get("rect") or (value or {}).get("raw"))
        if (rect is None or not all(number.is_finite() for number in rect)
                or min(submission.rect_wh(rect)) <= 0):
            raise ValueError(f"Selected operator slot {slot['slot']!r} has no usable {key}")
        native[key] = [float(number) for number in rect]
    return native


def _slot_pads(project: Path, chosen: dict, ordered: dict, slot: dict):
    """Resolve the slot's pad instances against this generated wrapper."""
    from die_finishing_gen import provider_declaration

    profile = provider_declaration(project)
    if (profile and profile.get("provider") == "wafer.space"
            and profile["technical_target"].get("packaging") in
            ("bare_die", "non-CoB bare-die technical profile")):
        return chosen, ordered
    lists = (slot.get("pads") or {}).get("lists") or []
    if not lists:
        return chosen, ordered
    sides = {side: [] for side in SIDES}
    reverse_sides = {"PAD_" + name: side for side, name in SIDES.items()}
    for entry in lists:
        key = str(entry["key"]).upper()
        if key not in reverse_sides:
            raise ValueError(f"Operator slot pad list {key!r} names no die side")
        sides[reverse_sides[key]] = entry["raw"]
    by_port = {}
    for instance, entry in chosen.items():
        if entry.get("port"):
            by_port.setdefault(entry["port"], []).append(instance)
    bound = electrical._bind_side_names(project, sides, list(by_port))
    result, used = {}, set()
    for side, names in sides.items():
        for name, port in zip(names, bound[side]):
            candidates = [name] if name in chosen else by_port.get(port, [])
            if len(candidates) != 1 or candidates[0] in used or name in result:
                raise ValueError(f"Operator slot pad {name!r} does not resolve to one unused wrapper pad")
            original = candidates[0]
            result[name] = chosen[original]
            used.add(original)
    if used != set(chosen):
        raise ValueError(f"Operator slot omits wrapper pads: {sorted(set(chosen) - used)}")
    return result, sides


def _library(native: dict):
    from libparse import LibertyParser
    root, pdk = str(_required(native, "PDK_ROOT")), str(_required(native, "PDK"))
    lefs = _paths(_required(native, "PAD_LEFS"))
    libs = _paths(_required(native, "PAD_LIBS"))
    configs = pads.discover_io_library_configs(root, pdk, context=native)
    tech_views = _required(native, "TECH_LEFS")
    tech_lefs = _paths({pattern: paths for pattern, paths in tech_views.items()
                       if fnmatch.fnmatchcase(native.get("DEFAULT_CORNER", ""), pattern)}
                      if isinstance(tech_views, dict) else tech_views)
    sizes, classes, roles, sources, pin_ports = {}, {}, {}, {}, {}
    for path in lefs:
        with pads.lef_database([path], tech_lefs) as database:
            for library in database.getLibs():
                units = database.getTech().getDbUnitsPerMicron()
                for master in library.getMasters():
                    name = master.getName()
                    sizes[name] = (master.getWidth() / units, master.getHeight() / units)
                    classes[name] = master.getType().replace("_", " ", 1)
                    roles[name] = {terminal.getName(): (
                        terminal.getIoType(), terminal.getSigType())
                        for terminal in master.getMTerms()}
                    master_ports = {terminal.getName(): [
                        (shape.getTechLayer().getName(), (
                            shape.xMin() / units, shape.yMin() / units,
                            shape.xMax() / units, shape.yMax() / units))
                        for pin in terminal.getMPins() for shape in pin.getGeometry()
                        if shape.getTechLayer() is not None]
                        for terminal in master.getMTerms()}
                    master_ports = {pin: shapes for pin, shapes in master_ports.items() if shapes}
                    if master_ports:
                        pin_ports[name] = master_ports
                    sources.setdefault(name, []).append(path)
    corners = _required(native, "PAD_CORNER")
    if isinstance(corners, str):
        corners = [corners]
    prefix = corners[0].split("__", 1)[0] + "__" if "__" in corners[0] else None
    terminals = pads.io_terminals(configs, prefix, context=native)
    cells, conflicts = electrical.merge_liberty_pad_cells(libs)
    verilog, _, _ = electrical.io_model_context(native)
    libraries = []
    for path in libs:
        with path.open() as stream:
            libraries.append(LibertyParser(stream).ast)
    pg_pins = {cell.args[0].strip('"'): {name.strip('"') for pin in cell.children
                                      if pin.id == "pg_pin" for name in pin.args}
               for library in libraries for cell in library.children if cell.id == "cell"}
    return {"sizes": sizes, "classes": classes, "roles": roles, "sources": sources,
            "prefix": prefix, "terminals": terminals, "cells": cells,
            "conflicts": conflicts, "lefs": lefs, "libs": libs,
            "configs": configs, "root": root, "pdk": pdk, "verilog": verilog,
            "pg_pins": pg_pins, "pin_ports": pin_ports, "tech_lefs": tech_lefs}


def _core_side_supply_pin_layers(chosen: dict, library: dict, power: str, ground: str) -> list[str]:
    """The layers of the supply pads' core-side supply pins: the pin shapes on the cell's core-facing
    edge (LEF y = 0, the edge a pad row turns toward the core), away from the side edges, of each pin
    tied to the core power or ground net. The core ring connects to these; the IO-ring bus stubs a pad library draws at every
    cell's side edges (SKY130 sky130_fd_io VCCD/VSSD on met4/met5) are not core-side pins, and a
    stripe drawn to one can block the opposite net's ring via (measured: ground grid cut off)."""
    layers = set()
    for entry in chosen.values():
        if not entry.get("is_supply_pad"):
            continue
        for key in ("power_connections", "supply_connections"):
            for pin, net in entry.get(key, {}).items():
                if net not in (power, ground):
                    continue
                width = library["sizes"][entry["master"]][0]
                for layer, rect in library["pin_ports"].get(entry["master"], {}).get(pin, []):
                    # on the core-facing edge, and not a ring bus rail or stub (those reach a side
                    # edge, where the ring abuts the neighbouring cell)
                    if (min(rect[1], rect[3]) <= 0.0 and min(rect[0], rect[2]) > 0.0
                            and max(rect[0], rect[2]) < width):
                        layers.add(layer)
    return sorted(layers)


def _librelane_knows(name: str) -> bool:
    """True when the running LibreLane declares the configuration variable."""
    try:
        from librelane.steps.openroad import GeneratePDN
    except ImportError:
        return False
    return any(variable.name == name for variable in GeneratePDN.config_vars)


def _place_supply_pads(ordered: dict, groups: list[list[str]], width, *, spread: bool) -> None:
    """Place the supply groups on the ring. Spread (_spread_supply_pads) only when the core ring can
    connect to the supply pads' core-side pins (LibreLane declares PDN_CORE_RING_CONNECT_TO_PAD_LAYERS):
    without that, a spread order can cut the ground grid (latent VGND cut), so the order stays the one
    used before: every group, in order, at the end of the side whose pads are narrowest."""
    if spread:
        _spread_supply_pads(ordered, groups, width)
        return
    side = min(ordered, key=lambda item: sum(map(width, ordered[item])))
    ordered[side].extend(instance for group in groups for instance in group)


def _spread_supply_pads(ordered: dict, groups: list[list[str]], width, *, core_sides=()) -> None:
    """Spread the supply pads around the ring, interleaved with the signal pads.

    Each group (the core power/ground pair, the IO supply pads, each ring connector) goes,
    in turn, to the side whose pads are narrowest so far, so the sides stay close to even;
    on a side, the groups sit at evenly spaced positions between that side's signal pads,
    whose own order is kept. A power/ground pair stays adjacent (short supply loop).

    Basis (professional pad-ring practice; no fixed count is published for these libraries):
    - IO-ring design rules bound the spacing between power cells and the distance from any
      IO to its nearest power cell, and require power cells in every ring section
      (SemiWiki, "Pad ring design rules ... DRM", https://semiwiki.com/?p=4673;
      EDABoard "power ground pad placement in io ring",
      https://www.edaboard.com/threads/power-ground-pad-placement-in-io-ring.248456/ :
      ESD and IR-drop/EM drive the placement).
    - SKY130 sky130_fd_io is rail-based ESD with the RC clamps inside the power/ground pads
      (google/skywater-pdk-libs-sky130_fd_io docs/user_guide.rst, "Rail-Based ESD"): an IO's
      discharge path runs along the ring rail to the nearest clamped supply pad.
    - Caravel's padframe places supply pads on all four sides, between signal pads
      (efabless/caravel openlane/chip_io/padframe.cfg).
    - OpenROAD pad placement (`place_pads -mode uniform`) spreads the pads of a row evenly
      (The-OpenROAD-Project/OpenROAD pad README)."""
    added = {side: [] for side in ordered}
    for side, group in zip(core_sides, groups):
        added[side].append(group)
    for group in groups[len(core_sides):]:
        side = min(ordered, key=lambda item: sum(map(width, [*ordered[item], *(
            instance for placed in added[item] for instance in placed)])))
        added[side].append(group)
    for side, placed in added.items():
        signals, merged, count = ordered[side], [], len(placed)
        cuts = [round((number + 1) * len(signals) / (count + 1)) for number in range(count)]
        for position, signal in enumerate([*signals, None]):
            while placed and cuts and cuts[0] == position:
                cuts.pop(0)
                merged.extend(placed.pop(0))
            if signal is not None:
                merged.append(signal)
        ordered[side] = merged


def _core_supply_pairs(project: Path, pair: list[dict], used_ports: set[str]) -> tuple:
    """Keep the PDK's ring-rail wiring and give each extra bond its own port."""
    from _submission_template import DESIGN_ANSWERS_REL
    from flow_config import _load

    sides = _load(project / DESIGN_ANSWERS_REL).get("core_supply_pad_sides")
    if sides is None:
        return (), [pair]
    if (not isinstance(sides, list) or not sides
            or any(not isinstance(side, str) or side not in SIDES for side in sides)):
        raise ValueError("core_supply_pad_sides must list a side from N, E, S, W for each pair")
    if len(sides) > 1 and any(pad.get("grid_net") in (None, pad["port"]) for pad in pair):
        raise ValueError("Multiple core supply pairs require separate bond and grid terminals")
    pairs = [pair]
    counts = {sides[0]: 1}
    for side in sides[1:]:
        count = counts.get(side, 0) + 1
        counts[side] = count
        suffix = side if count == 1 else f"{side}{count}"
        replicas = []
        for pad in pair:
            port = f"{pad['port']}_{suffix}"
            if port in used_ports:
                raise ValueError(f"Core supply bond port {port!r} is already in use")
            connections = {**pad["supply_connections"], pad["terminal"]: port}
            replicas.append({**pad, "port": port, "supply_connections": connections})
            used_ports.add(port)
        pairs.append(replicas)
    return sides, pairs


def _core_supply_groups(pairs: list[list[dict]], connectors: list[dict], power: str) -> tuple:
    """Feed a bridged core rail locally at every bonded supply pair."""
    bridges = [entry for entry in connectors if power in entry["supply_connections"].values()]
    independent = [entry for entry in connectors if entry not in bridges]
    return [[*bridges, *pair] for pair in pairs], independent


def ring_track_status(plan: dict, gap: str | None) -> dict:
    """The ring-track fact the chip preparation persists for one supply plan."""
    if "ring_track_joins" in plan:
        return {"status": "MEASURED", "joins": plan["ring_track_joins"],
                "split": plan.get("ring_rails_split", []),
                "measurement": plan.get("ring_track_measurement", {})}
    if "core_rails_on_ring" not in plan:
        return {"status": "NOT_APPLICABLE",
                "reason": "same-domain IO library: no multi-rail ring tracks to join"}
    return {"status": "NOT_MEASURED",
            "ring_tracks_not_measured": plan.get("ring_tracks_not_measured") or gap
            or "ring tracks not measured"}


def _ring(project: Path, native: dict, ports: list[dict], library: dict):
    sides, placement, scanned = _side_ports(project, ports)
    directions = {bit: port["direction"] for port in ports for bit in _bits(port)}
    try:
        switched = electrical.output_enable_bindings(
            project, directions, library["roles"], library["cells"])
    except electrical.Refusal as exc:
        raise ValueError(str(exc)) from exc
    chosen, ordered = {}, {side: [] for side in SIDES}
    for side, bits in sides.items():
        for bit in bits:
            if bit in switched:
                master = switched[bit][0]
                if library["classes"].get(master) != "PAD INOUT":
                    raise ValueError(f"{bit}: L9 output-enable binding requires its PAD INOUT master")
            else:
                master, _, _ = electrical._select_master(directions[bit], library["classes"],
                    library["sizes"], library["prefix"], library["terminals"])
            instance = f"u_pad_signal_{len(chosen)}"
            chosen[instance] = {"port": bit, "master": master,
                                "direction": directions[bit]}
            ordered[side].append(instance)
    power = str((native.get("VDD_NETS") or [_required(native, "VDD_PIN")])[0])
    ground = str((native.get("GND_NETS") or [_required(native, "GND_PIN")])[0])
    core_libs = _paths(_required(native, "LIB"))
    # Ring tracks of a multi-rail ring are measured in PDK GDS metal so a PDK
    # supply cell can join a separate track to the bond. Without the IO GDS,
    # layer map or tech LEF nothing is measured: recorded NOT_MEASURED
    # (`ring_tracks`), and main's plan stands.
    track_measure, track_gap = electrical.ring_track_measurer(
        gds_paths=_paths(native.get("PAD_GDS")),
        layer_map=electrical.klayout_layer_map(native, library["root"], library["pdk"]),
        tech_lefs=library.get("tech_lefs") or [], fillers=list(native.get("PAD_FILLERS") or []),
        sizes=library["sizes"], pin_ports=library.get("pin_ports") or {}, pin_roles=library["roles"])

    def resolve(connectors=()):
        def io_libraries():
            from libparse import LibertyParser
            libraries = []
            for path in library["libs"]:
                with path.open() as stream:
                    libraries.append(LibertyParser(stream).ast)
            return libraries

        def core_library():
            from libparse import LibertyParser
            with core_libs[0].open() as stream:
                return LibertyParser(stream).ast

        return electrical.resolve_supply_pad_pair(
            library["classes"], library["sizes"], library["roles"], library["prefix"],
            power, ground, library["sources"], library["terminals"],
            liberty_libraries=io_libraries,
            netlist_texts=lambda: [path.read_text() for path in pads.discover_io_netlists(
                library["root"], library["pdk"])],
            core_library=core_library,
            ring_implementation={"connector_masters": list(connectors)},
            verilog_models=library["verilog"], verilog_defines=defines,
            verilog_include_dirs=include_dirs,
            ring_track_joins=track_measure,
            ring_members=sorted({str(entry["master"]) for entry in chosen.values()}),
            ring_fillers=list(native.get("PAD_FILLERS") or []))

    _, defines, include_dirs = electrical.io_model_context(native)

    def resolve_with_connectors(*, fallback=False):
        pair, plan, _ = resolve()
        unbound = set(plan.get("ring_rails_without_bond", []))
        connectors = set()
        if unbound:
            for master, macro_class in library["classes"].items():
                if (macro_class.upper() not in ("PAD AREAIO", "PAD SPACER")
                        or (library["prefix"] and not master.startswith(library["prefix"]))):
                    continue
                bridges = pads.rail_model_connections(
                    library["verilog"], master, defines=defines, include_dirs=include_dirs,
                    options=("--no-synthesis-define", "--single-unit"))
                if bridges and any(a in unbound or b in unbound for a, b in bridges):
                    connectors.add(master)
        if not connectors:
            return pair, plan
        without_connectors = pair, plan
        while connectors:
            pair, plan, _ = resolve(sorted(connectors))
            if not fallback:
                return pair, plan

            # A passive short can only be placed when every shorted pair
            # reaches a bond and shares a wrapper net. Re-resolve after
            # pruning because other paths can depend on a removed connector.
            entries = plan["ring_connectors"]
            bonded = set(plan["core_rails_on_ring"].values()) | set(plan["ring_rail_bond_paths"])
            trial = copy.deepcopy(pair + plan["supplemental_supply_pads"] + entries)
            electrical.connect_bonded_ring_rails(trial, plan, library["roles"], power, ground)
            retained = {
                entry["master"] for entry in trial if entry.get("is_ring_connector")
                and all(a in bonded and b in bonded
                        and entry["supply_connections"][a] == entry["supply_connections"][b]
                        for a, b in entry["rail_bridges"])
            }
            if retained == connectors:
                return pair, plan
            connectors = retained
        return without_connectors

    pair, plan = resolve_with_connectors()
    # JsonHeader needs every joiner, including those with synthesis Liberty.
    # Reuse its resolved models from core sizing, before the wrapper is added.
    library["joiner_blackbox"] = None
    joiners = {str(entry["master"]) for entry in plan.get("supplemental_supply_pads") or []
               if entry.get("derivation", {}).get("ring_track_join")}
    if joiners:
        unlibertied = sorted(joiners - set(library["cells"]))
        header = native.get("_json_header_dir")
        models = json.loads((header / "extra.json").read_text())["blackbox_models"] if header else library["verilog"]
        try:
            library["joiner_blackbox"] = electrical.liberty_less_blackbox(
                unlibertied, models,
                Path(tempfile.mkdtemp(prefix="pad-blackbox-")) / "pad-blackbox.v",
                defines=defines, include_dirs=include_dirs, required=sorted(joiners),
                header_config=header / "config.json" if header else None)
            if unlibertied and library["joiner_blackbox"] is None:
                raise RuntimeError(f"no PDK Verilog model for {', '.join(unlibertied)}")
        except Exception as exc:  # noqa: BLE001 - the joiner is optional; main's plan is the fallback
            reason = f"ring tracks not measured: joiner black box failed: {type(exc).__name__}: {exc}"

            def unmeasured(_masters):
                raise RuntimeError(reason)
            track_measure = unmeasured
            pair, plan = resolve_with_connectors(fallback=True)
            plan["ring_tracks_not_measured"] = reason
    library["ring_tracks"] = ring_track_status(plan, track_gap)
    supplemental = list(plan.get("supplemental_supply_pads") or [])
    connectors = list(plan.get("ring_connectors") or [])
    supply = pair + supplemental + connectors
    electrical.connect_bonded_ring_rails(supply, plan, library["roles"], power, ground,
                                        signal_pads=list(chosen.values()))
    core_sides, pairs = _core_supply_pairs(project, pair, set(directions) | {
        str(entry["port"]) for entry in supply if entry.get("is_supply_pad")})
    if core_sides:
        pairs, connectors = _core_supply_groups(pairs, connectors, power)
    groups, index = [], 0
    for group in (*pairs, supplemental, *([entry] for entry in connectors)):
        if group:
            groups.append([f"u_pad_supply_{index + offset}" for offset in range(len(group))])
            for offset, entry in enumerate(group):
                chosen[f"u_pad_supply_{index + offset}"] = {key: value for key, value in entry.items()
                                                            if key != "source_lefs"}
            index += len(group)
    width = lambda instance: library["sizes"][chosen[instance]["master"]][0]
    spread = _librelane_knows("PDN_CORE_RING_CONNECT_TO_PAD_LAYERS")
    if core_sides:
        if not spread or not native.get("PDN_CORE_RING_CONNECT_TO_PADS"):
            raise ValueError("Declared core supply pad sides require native core-ring-to-pad connections")
        _spread_supply_pads(ordered, groups, width, core_sides=core_sides)
    else:
        _place_supply_pads(ordered, groups, width, spread=spread)
    declared = electrical.declared_aux_levels([project / path for path in scanned])
    for instance, entry in chosen.items():
        if entry.get("supply_connections"):
            continue
        master = entry["master"]
        if master in library["conflicts"]:
            raise ValueError(f"Conflicting Liberty for {master}: {library['conflicts'][master]}")
        pins = library["cells"].get(master)
        if pins is None:
            raise FileNotFoundError(f"Missing pad Liberty cell {master}")
        core_power_pins = [pin for pin, net in entry.get("power_connections", {}).items() if net == power]
        faces = pads.pad_cell_faces(pins, entry["direction"], declared.get(entry["port"]),
                                    master=master, core_power_pins=core_power_pins)
        if entry["port"] in switched:
            try:
                entry["enable_connections"] = electrical.bind_output_enable(
                    entry["port"], pins, faces, switched[entry["port"]])
            except electrical.Refusal as exc:
                raise ValueError(str(exc)) from exc
        if faces.refused:
            raise ValueError(f"Cannot connect {entry['port']} through {master}: {faces.refused}")
        entry.update(terminal=faces.terminal, core_pin=faces.core_pin,
                     ties=faces.ties, tie_reasons=faces.reasons,
                     local_tie_sources=electrical._local_pad_tie_sources(
                         pins, faces.ties, entry.get("power_connections", {})))
        tri = pads._product_literals(pins[faces.terminal].get("three_state"))
        if (str(entry["direction"]).startswith("out") and tri and len(tri) == 1
                and "enable_connections" not in entry):
            # The one Liberty three_state literal and the level that drives the terminal.
            entry["output_enable"] = {"pin": tri[0][1], "level": 1 if tri[0][0] else 0}
    reset_port = _declared_enable_reset_port(project)
    if reset_port is not None:
        _bind_reset_receiver_enable(chosen, library, reset_port, _declared_clock_ports(project, native))
    supplies = list(dict.fromkeys(str(entry["port"]) for entry in chosen.values()
                                  if entry.get("is_supply_pad")))
    return chosen, ordered, supplies, power, ground, placement


def _declared_enable_reset_port(project: Path):
    """The input port the design declares as the output pads' enable, or None when it declares nothing.

    One structured answer of the design's own answers file (`pad_enable_reset_port`); no
    document text is read. A declared value that is not a port name is refused, never ignored."""
    import _submission_template as submission
    import _tapeout_declaration as declaration

    path = project / submission.DESIGN_ANSWERS_REL
    if not path.is_file():
        return None
    document, error = declaration.load(path)
    if error or not isinstance(document, dict):
        return None
    value = declaration.answer(document, "pad_enable_reset_port")
    if value == declaration.NOT_DETERMINED:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"pad_enable_reset_port must name an input port, got {value!r}")
    return value.strip()


def _declared_clock_ports(project: Path, native: dict) -> set:
    """Every input port the chip's constraints time as a clock: the core CLOCK_PORT(s), the source pins
    of the declared clock domains and the declared JTAG TCK."""
    from l_doc_consumer_contract import load_l_doc, l_doc_fields
    from flow_config import declared_clocks

    names = native.get("CLOCK_PORT") or []
    names = {names} if isinstance(names, str) else set(names)
    names |= {str(clock["source_pin"]) for clock in declared_clocks(project, native["PDK"])
              if clock.get("source_pin")}
    _, document = load_l_doc(project, "L20")
    tap = l_doc_fields(document).get("jtag_tap") if isinstance(document, dict) else None
    pins = (tap.get("pins") or {}) if isinstance(tap, dict) else {}
    if pins.get("TCK"):
        names.add(str(pins["TCK"]))
    return names


#: The gpiov2 model makes IN_H follow PAD only while ENABLE_H===1, DM!==000, INP_DIS!==1 and the
#: latched controls are loaded (HLD_H_N===1): `disable_inp_buff = ENABLE_H===1 ? (dm_final===3'b000 ||
#: inp_dis_final===1) : ENABLE_INP_H===0` and `IN_H = ... disable_inp_buff===1 ? 0 : PAD`
#: (sky130_fd_io.v:4989-4990); LATCH_dm/LATCH_inp_dis force dm_final=000 / inp_dis_final=1 while
#: ENABLE_H===0 and only load DM / INP_DIS while HLD_H_N===1 (:5017-5047). User guide, Tables 102/104/
#: 108/110 (cited in _pad_ring.py): DM=001..111 enable the input buffer, DM=000 disables it.
def _receiver_refusal(reset: dict, pins: dict, receiver: str, enable: str) -> str | None:
    """Why IN_H of this pad does not follow its PAD, or None when every control that gates it is active."""
    ties = reset.get("ties") or {}
    literals = pads._product_literals((pins.get(receiver) or {}).get("function"))
    if literals is None:
        return f"the Liberty function of {receiver} is not a product of controls, so nothing says when it follows the pad"
    terminal = reset.get("terminal")
    if reset.get("core_pin") == receiver or (False, terminal) not in literals or (True, terminal) in literals:
        return f"{receiver} must be a separate, non-inverting receiver of {terminal}"
    high_z = pins[receiver].get("three_state")
    if high_z and high_z != "0":
        terms = pads._product_literals(high_z)
        if not terms or not any(ties.get(pin) == int(negated) for negated, pin in terms):
            return f"{receiver} is not proved to drive with three_state={high_z!r}"
    wanted = {enable: 1, "HLD_H_N": 1, "INP_DIS": 0}
    for negated, pin in literals:
        if pin != terminal and wanted.setdefault(pin, int(not negated)) != int(not negated):
            return f"conflicting requirements for {pin}"
    for pin, level in wanted.items():
        if ties.get(pin) != level:
            return (f"{pin} is {ties.get(pin, 'not tied')} on that pad, but {receiver} follows the pad only with "
                    f"{pin}={level}")
    dm = [ties.get(f"DM[{bit}]") for bit in (2, 1, 0)]
    if None in dm or not any(dm):
        return f"its DM is {''.join(str(bit) for bit in dm) if None not in dm else 'not tied'}; DM=000 disables the input buffer"
    return None


def _bind_reset_receiver_enable(chosen: dict, library: dict, port: str, clocks=()) -> None:
    """Drive ENABLE_H of every output pad from the declared port's receiver output (IN_H).

    Convention flow/rtl_conventions.json#pad_ring_reset_receiver_enable. Only the output pads whose
    enable is tied to their own TIE_HI_ESD change; the declared port's pad, every input pad and every
    other control keep the supply-tied ring. Anything the option cannot do is a refusal: the declared
    port must be an existing scalar input that is not a clock and whose receiver follows its pad."""
    rule = power_up.convention()["applies_to"]
    option = power_up.reset_enable_convention()["applies_to"]
    enable, receiver, net = option["enable_pin"], option["receiver_pin"], option["net"]
    if enable != rule["enable_pin"]:
        raise ValueError("The reset-receiver enable convention names another enable pin than the supply-tied ring.")
    declaration = f"pad_enable_reset_port {port!r}"
    source = [name for name, entry in chosen.items()
              if entry.get("port") == port and not entry.get("is_supply_pad")]
    if len(source) != 1:
        bits = sorted(str(entry.get("port")) for entry in chosen.values()
                      if str(entry.get("port")).startswith(f"{port}[") and not entry.get("is_supply_pad"))
        hint = f" (it is a bus: {bits[0]} ... {bits[-1]}; name one scalar input port)" if bits else ""
        raise ValueError(f"{declaration} names {len(source)} pads; it must name exactly one input port{hint}")
    if "[" in port:
        raise ValueError(f"{declaration} is a bit of a bus; it must name a scalar input port")
    reset = chosen[source[0]]
    if port in set(clocks):
        raise ValueError(f"{declaration} is a clock port of the chip's constraints; a clock cannot be the reset enable")
    if reset.get("direction") != "input":
        raise ValueError(f"{declaration} is an {reset.get('direction')} port; it must be an input port")
    pins = library["cells"].get(reset["master"], {})
    if reset["master"] not in option["masters"] or pins.get(receiver, {}).get("direction") != "output":
        raise ValueError(f"{declaration}: its pad {reset['master']} is not an input pad with "
                         f"a {receiver} receiver output")
    why = _receiver_refusal(reset, pins, receiver, enable)
    if why:
        raise ValueError(f"{declaration}: the receiver {receiver} of pad {reset['master']} does not follow its pad: {why}")
    if reset.get("receiver_output") or any(net == str(other.get("port")) for other in chosen.values()):
        raise ValueError(f"The reserved net {net} collides with a design or pad identity")
    outputs = [(name, entry) for name, entry in chosen.items()
               if str(entry.get("direction")).startswith("out") and entry.get("master") in option["masters"]]
    for name, entry in outputs:
        if (entry.get("tie_reasons") or {}).get(enable) == "declared by the design":
            raise ValueError(f"{declaration} would replace the {enable} that the design declares for output port "
                             f"{entry.get('port')!r}; an explicit design control is not overridden")
        if (entry.get("ties") or {}).get(enable) != 1 or (entry.get("local_tie_sources") or {}).get(enable) != rule["supply_tie_source"]:
            raise ValueError(f"{declaration}: output port {entry.get('port')!r} does not have a supply-tied {enable} to replace")
    targets = [entry for _, entry in outputs]
    if not targets:
        raise ValueError(f"{declaration} is declared but no output pad has a supply-tied {enable} to replace")
    reset["receiver_output"] = {receiver: net}
    for entry in targets:
        entry["ties"].pop(enable)
        entry["tie_reasons"].pop(enable, None)
        entry["local_tie_sources"].pop(enable)
        entry["enable_net"] = {enable: net}
        entry["enable_source"] = {"port": port, "pin": receiver,
                                  "convention": power_up.RESET_ENABLE_CONVENTION}


class SlotCapacityError(ValueError):
    pass


def _floorplan(native: dict, chosen: dict, ordered: dict, library: dict, area: float, placement, pdn_geometry=None):
    sizes = library["sizes"]
    corners = _required(native, "PAD_CORNER")
    if isinstance(corners, str):
        corners = [corners]
    corner = max(max(sizes[name]) for name in corners)
    fillers = [sizes[name][0] for name in _required(native, "PAD_FILLERS")]
    edge = float(_required(native, "PAD_EDGE_SPACING"))
    site_library = pads.IoLibrary(library["lefs"], pads.discover_io_library_configs(
        library["root"], library["pdk"], context=native), tech_lefs=library["tech_lefs"], context=native)
    site = site_library.resolve_site(str(_required(native, "PAD_SITE_NAME")))
    if site is None:
        raise FileNotFoundError("Missing PAD_SITE_NAME dimensions")
    site_width = float(site["size"][0])
    with pads.lef_database([], library["tech_lefs"]) as database:
        tech = database.getTech()
        if tech is None or not tech.hasManufacturingGrid():
            raise FileNotFoundError("Missing PDK LEF DATABASE MICRONS or MANUFACTURINGGRID")
        units = tech.getDbUnitsPerMicron()
        grid = tech.getManufacturingGrid() / units
    snap = lambda value: math.ceil((value - 1e-9) / grid) * grid
    util = float(_required(native, "FP_CORE_UTIL")) / 100
    if not 0 < util <= 1:
        raise ValueError("FP_CORE_UTIL must be a percentage greater than zero and at most 100")
    aspect = float(_required(native, "FP_ASPECT_RATIO"))
    if aspect <= 0:
        raise ValueError("FP_ASPECT_RATIO must be positive")
    depth = max(sizes[entry["master"]][1] for entry in chosen.values())
    envelope = 0.0
    supply_count = len(native["VDD_NETS"]) + len(native["GND_NETS"])
    if native.get("PDN_CORE_RING"):
        envelope = max(float(_required(native, f"PDN_CORE_RING_{axis}OFFSET"))
            + supply_count * float(_required(native, f"PDN_CORE_RING_{axis}WIDTH"))
            + (supply_count - 1) * float(_required(native, f"PDN_CORE_RING_{axis}SPACING")) for axis in ("V", "H"))
    inset = snap(edge + max(depth, corner) + envelope)
    spans = {side: sum(sizes[chosen[inst]["master"]][0] for inst in instances)
             for side, instances in ordered.items()}
    minimum_gap = placement.min_pad_distance_um if placement else None
    minimum_gap = float(minimum_gap or 0)
    if native["PDK"] == "sky130A" and library["prefix"] == "sky130_ef_io__":
        minimum_gap = max(minimum_gap, 12.0)
    minimum = {side: spans[side] + max(len(ordered[side]) - 1, 0) * minimum_gap
               + 2 * (corner + edge) for side in SIDES}
    required_width, required_height = math.sqrt(area / util / aspect), math.sqrt(area / util * aspect)
    minimum_core = {}
    for axis in ("V", "H"):
        keys = [f"PDN_{axis}{suffix}" for suffix in ("OFFSET", "WIDTH", "SPACING")]
        if pdn_geometry and all(native.get(key) is not None for key in keys):
            offset, width, spacing = (float(native[key]) for key in keys)
            minimum_core[axis] = offset + supply_count * width + (supply_count - 1) * spacing
    required_width = max(required_width, minimum_core.get("V", 0), minimum_core.get("H", 0) / aspect)
    required_height = required_width * aspect
    explicit_die, explicit_core = native.get("DIE_AREA"), native.get("CORE_AREA")
    width = max(minimum["N"], minimum["S"], required_width + 2 * inset)
    height = max(minimum["E"], minimum["W"], required_height + 2 * inset)
    if explicit_core:
        width = max(width, float(explicit_core[2]) + inset)
        height = max(height, float(explicit_core[3]) + inset)
    if explicit_die:
        die = [float(value) for value in explicit_die]
    else:
        die = [0.0, 0.0, snap(width), snap(height)]
    filler_units = [round(value * units) for value in fillers]
    site_units = round(site_width * units)
    filler_gcd = math.gcd(*filler_units)
    # Native spacing repeats after these whole-micron/site/filler periods.
    base_period = math.lcm(site_units, filler_gcd, units)
    for axis, edges in ((2, ("N", "S")), (3, ("E", "W"))):
        periods = [2 * (len(ordered[side]) + 1) * base_period for side in edges]
        period = math.lcm(*periods)
        seen = set()
        while True:
            available = round((die[axis] - die[axis - 2] - 2 * (corner + edge)) * units)
            legal = True
            gaps = []
            for side in edges:
                count, total = len(ordered[side]), round(spans[side] * units)
                if not count:
                    side_gaps = [available]
                else:
                    spacing = pads.side_spacing(total, count, available, site_units, units=units)
                    if spacing is None:
                        legal = False
                        continue
                    between, start = spacing
                    side_gaps = [start, available - total - start - between * (count - 1)]
                    if count > 1:
                        side_gaps.append(between)
                        legal &= between >= minimum_gap * units
                gaps.extend(side_gaps)
                legal &= all(pads.gap_is_fillable(gap, filler_units) for gap in side_gaps)
            if legal:
                break
            if explicit_die:
                raise SlotCapacityError(f"Declared DIE_AREA cannot fit the pad ring on {edges}")
            conductor = max(filler_units) ** 2 // filler_gcd
            if available - max(round(spans[side] * units) for side in edges) >= (
                    max(len(ordered[side]) for side in edges) + 1) * (
                    conductor + base_period + math.ceil(minimum_gap * units)):
                residue = available % period
                if residue in seen:
                    raise ValueError(f"PDK pad site/filler geometry cannot close the ring on {edges}")
                seen.add(residue)
            die[axis] = snap(die[axis] + grid)
    core = ([float(value) for value in explicit_core] if explicit_core else
            [die[0] + inset, die[1] + inset, die[2] - inset, die[3] - inset])
    if (core[0] < die[0] + inset or core[1] < die[1] + inset
            or core[2] > die[2] - inset or core[3] > die[3] - inset
            or (core[2] - core[0]) * (core[3] - core[1]) < area / util
            or core[2] - core[0] < minimum_core.get("V", 0)
            or core[3] - core[1] < minimum_core.get("H", 0)):
        raise SlotCapacityError("Declared geometry cannot fit mapped core area/utilization and native pad/PDN inset")
    return die, core, {"mapped_cell_area_um2": area, "core_utilization_percent": util * 100,
                       "pad_depth_um": depth, "corner_um": corner, "edge_spacing_um": edge,
                       "pdn_envelope_um": envelope, "core_inset_um": inset,
                       "pad_side_widths_um": spans, "manufacturing_grid_um": grid}


def recommend_provider_slot(project: Path, records: list[dict], directory: Path, *,
                            pdk=None, on_tool_run=None) -> dict:
    import _submission_template as submission
    from librelane.steps import StepError, StepException
    from flow_pdn_current import current_settings
    from flow_chip_seal_geometry import declared_edge
    from flow_config import build_config
    from die_finishing_gen import provider_declaration, PROVIDER_TARGET_REL
    from decimal import Decimal

    originals = {}
    for record in records:
        source = Path(record["source_file"])
        key = source.resolve()
        previous = originals.get(key)
        if previous is None or (Path(previous["source_file"]).stem.startswith("slot_")
                                and not source.stem.startswith("slot_")):
            originals[key] = record
    candidates = []
    for record in originals.values():
        die = record.get("die_area") or {}
        rect = submission.parse_rect(die.get("rect") or die.get("raw"))
        area = None
        if rect is not None and all(number.is_finite() for number in rect):
            width, height = submission.rect_wh(rect)
            if width.is_finite() and height.is_finite() and width > 0 and height > 0:
                area = width * height
        candidates.append({"slot": record["slot"], "source_file": record["source_file"],
                           "die_area": die, "core_area": record.get("core_area"),
                           "die_area_um2": str(area) if area is not None else None,
                           "fits": None, "reason": record.get("unreadable_reason") or
                               ("Native fit has not been measured" if area is not None else
                                "The original slot has no usable die rectangle for ranking"),
                           "_record": record, "_area": area})
    candidates.sort(key=lambda row: (row["_area"] is None, row["_area"] or 0, str(row["slot"])))
    token_counts = {row["slot"]: sum(other["slot"] == row["slot"] for other in candidates)
                    for row in candidates}
    observed = []
    def observe(run):
        observed.append(run)
        if on_tool_run is not None:
            on_tool_run(run)
    result = {"status": "NOT_MEASURED", "selected_slot": None,
              "chooser": "program", "candidates": candidates, "native_steps": observed}
    if not candidates:
        return {**result, "reason": "No original provider slot records are available", "tool_seconds": 0}
    directory.mkdir(parents=True, exist_ok=True)
    try:
        declaration = provider_declaration(project)
        dimensions = (declaration or {}).get("technical_target", {}).get("dimensions_um")
        required_dimensions = [Decimal(str(value)) for value in dimensions] if dimensions is not None else None
        core_config = build_config(project, route="ic", pdk=pdk)
        native, core_ports, area, runs = _native_core(project, core_config, directory, observe)
        native = copy.deepcopy(native)
        ports = [*core_ports, *_scan_ports(project, core_ports)]
        library = _library(native)
        chosen, ordered, supplies, power, ground, placement = _ring(project, native, ports, library)
        native.update(VDD_NETS=[power], GND_NETS=[ground])
        explicit_edge = declared_edge(project, core_config)
        if explicit_edge is not None:
            native["PAD_EDGE_SPACING"] = explicit_edge
        settings = current_settings(project, native, metrics={})
        result["pdn_basis"] = "Native or declared grid; current-run power is not yet available at Step 2"
        result.update(mapped_cell_area_um2=area, pad_count=len(chosen),
                      pad_side_counts={side: len(items) for side, items in ordered.items()},
                      sizing_runs=runs)
        for candidate in candidates:
            if candidate["_area"] is None:
                continue
            if token_counts[candidate["slot"]] != 1:
                candidate["reason"] = "Slot token is declared by multiple original files"
                continue
            try:
                current = _slot_geometry(native, candidate["_record"])
                if required_dimensions is not None:
                    die = candidate["_record"]["die_area"]
                    spans = submission.rect_wh(submission.parse_rect(die.get("rect") or die.get("raw")))
                    if list(spans) != required_dimensions:
                        candidate.update(fits=False, reason=(
                            f"{PROVIDER_TARGET_REL}: authored dimensions_um {dimensions} do not match "
                            f"DIE_AREA spans {list(map(str, spans))} in {candidate['source_file']}"))
                        continue
                current_pads, current_sides = _slot_pads(project, copy.deepcopy(chosen),
                    copy.deepcopy(ordered), candidate["_record"])
                current.update(settings)
                _, _, geometry = _floorplan(current, current_pads, current_sides,
                    library, area, placement, settings)
                candidate.update(fits=True, reason="Existing native pad and mapped-core sizing fits",
                                 geometry=geometry)
            except SlotCapacityError as exc:
                candidate.update(fits=False, reason=str(exc))
            except (OSError, ValueError, StepException) as exc:
                candidate["reason"] = str(exc)
        unrankable = any(row["_area"] is None for row in candidates)
        unknown_areas = [row["_area"] for row in candidates
                         if row["fits"] is None and row["_area"] is not None]
        for candidate in candidates:
            if candidate["fits"] is not True:
                continue
            if result["selected_slot"] is not None:
                candidate["reason"] = "A smaller or equal-area fitting slot was selected first"
            elif unrankable or any(area < candidate["_area"] for area in unknown_areas):
                candidate["reason"] = "Fit measured, but a smaller or unrankable candidate is unknown"
            else:
                result.update(selected_slot=candidate["slot"], status="RECOMMENDED")
                candidate["reason"] = "Smallest slot satisfying the existing native sizing rules"
        if result["selected_slot"] is None:
            result["reason"] = "No smallest measured fit is established; inspect every candidate's native reason"
    except (OSError, ValueError, StepError, StepException) as exc:
        result["reason"] = str(exc)
        for candidate in candidates:
            if candidate["_area"] is not None and candidate["fits"] is None:
                candidate["reason"] = str(exc)
        if isinstance(exc, StepError) or any(run.get("status") == "FAIL" for run in observed):
            result["status"] = "FAIL"
            result["exit_code"] = getattr(getattr(exc, "underlying_error", None), "returncode", None) or next(
                (run["exit_code"] for run in observed if run.get("status") == "FAIL" and run.get("exit_code")), 1)
    finally:
        result["tool_seconds"] = sum(run.get("tool_seconds", 0) for run in observed)
        for candidate in candidates:
            candidate.pop("_record")
            candidate.pop("_area")
    return result


def sized_floorplan(project: Path, native: dict, settings: dict, area: float) -> dict:
    from flow_config import _load

    path = project / "work/flow/chip/preparation.json"
    prepared = _load(path)
    fields = _load(project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json").get("fields", {})
    # The project's explicit native overrides apply last, as in build_config and prepare.
    overrides = _load(project / "work/flow/native_overrides.json")
    native = {**native, **settings,
              "DIE_AREA": overrides.get("DIE_AREA", fields.get("die_area_um")),
              "CORE_AREA": overrides.get("CORE_AREA", fields.get("core_area_um"))}
    slot = _selected_slot(project)
    if slot is not None:
        native = _slot_geometry(native, slot)
    _, placement, _ = _side_ports(project, prepared["ports"])
    library = _library(native)
    if prepared.get("seal_footprint") is not None:
        from flow_chip_seal_geometry import pad_setback, declared_edge
        authored = {**_load(project / "plugin_output/declaration.json"), **overrides}
        explicit = declared_edge(project, authored)
        native["PAD_EDGE_SPACING"] = pad_setback(native, prepared["pads"], prepared["pad_sides"],
            library, area, placement, settings, _floorplan, prepared["seal_footprint"], explicit)
    die, core, geometry = _floorplan(native, prepared["pads"], prepared["pad_sides"],
        library, area, placement, settings)
    prepared.update(geometry=geometry, die_area_um=die, core_area_um=core)
    path.write_text(json.dumps(prepared, indent=2, default=str) + "\n")
    return {"DIE_AREA": die, "CORE_AREA": core, "PAD_EDGE_SPACING": native["PAD_EDGE_SPACING"]}


def _identifier(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9$]*", name) else "\\" + name.lstrip("\\") + " "


def _package_ports(ports, chosen, library):
    # Receiver bonds follow the direction of the pad model's terminal.
    bidirectional = {entry["port"] for entry in chosen.values() if entry.get("core_pin")
                     and library["cells"][entry["master"]][entry["terminal"]]["direction"] == "inout"}
    return [{**port, "direction": "inout"}
            if port["direction"] == "input" and bidirectional.intersection(_bits(port)) else port
            for port in ports]


def _publish_chip_l9(project, destination, core, top, core_ports, package_ports):
    from _atomic_artefact import write_json
    from _specrtl_common import _norm_dir
    from l_doc_consumer_contract import L9_INTERFACE, generated_docs_dir, read_l9_interface

    source = generated_docs_dir(project) / L9_INTERFACE
    try:
        if not source.resolve().is_relative_to(project):
            raise ValueError("L9 is outside this project")
        fields = read_l9_interface(source)
    except (OSError, ValueError):
        fields = {}
    declared = fields.get("top_ports", fields.get("ports"))
    alternatives = [fields[key] for key in ("ports", "top_module_pins")
                    if key in fields and fields[key] != declared]
    if alternatives:
        # A disagreeing alias cannot establish a complete interface. Keep any
        # async declaration so the existing walker can still report a violation.
        declared = list(declared) if isinstance(declared, list) else []
        declared.extend(row for alternative in alternatives if isinstance(alternative, list)
                        for row in alternative if isinstance(row, dict)
                        and row.get("timing_class") == "asynchronous" and row not in declared)
    package = {port["name"]: port for port in package_ports}
    logical = {port["name"]: port for port in core_ports}
    rows = []
    logical_top = fields.get("top_module")
    if logical_top in (None, core) and isinstance(declared, list) and declared:
        for row in declared:
            name = row.get("name") if isinstance(row, dict) else None
            if isinstance(name, str) and name in package:
                original = logical.get(name, package[name])
                direction = _norm_dir(str(row.get("direction") or row.get("mode") or row.get("dir") or ""))
                if direction == original["direction"]:
                    row = {**row, "direction": package[name]["direction"]}
            rows.append(row)
        present = {row.get("name") for row in rows
                   if isinstance(row, dict) and isinstance(row.get("name"), str)}
        rows.extend(port for name, port in package.items() if name not in logical and name not in present)
    publication = {"schema_version": 2, "doc_class": "integration_spec",
                   "top_module": top if logical_top == core and not alternatives else None,
                   "top_ports": rows}
    # Replace the prior publication, including after a failed declaration read.
    write_json(destination / L9_INTERFACE, publication)
    return publication


def _wrapper(core: str, top: str, ports: list[dict], chosen: dict, ordered: dict,
             supplies: list[str], native: dict, library: dict, *, test_ports=(), chip_ports=None) -> str:
    if chip_ports is None:
        chip_ports = _package_ports([*ports, *test_ports], chosen, library)
    ties = {}
    for level, key in ((1, "SYNTH_TIEHI_CELL"), (0, "SYNTH_TIELO_CELL")):
        master, pin = str(_required(native, key)).rsplit("/", 1)
        ties[level] = {"master": master, "pin": pin}
    aux, used = electrical._auxiliary_pin_signal_connections(chosen, ties)
    ranges = lambda port: f"[{port['msb']}:{port['lsb']}] " if port["indexed"] else ""
    declarations = [f"    {port['direction']} wire "
                    f"{ranges(port)}{_identifier(port['name'])}" for port in chip_ports]
    declarations += [f"    inout wire {_identifier(name)}" for name in supplies]
    lines = [f"module {_identifier(top)} (", ",\n".join(declarations), ");"]
    net_for_bit = {}
    core_connections = []
    for index, port in enumerate(ports):
        net = f"_core_port_{index}"
        lines.append(f"    wire {ranges(port)}{net};")
        core_connections.append(f".{_identifier(port['name'])}({net})")
        for bit in _bits(port):
            suffix = bit[len(port["name"]):]
            net_for_bit[bit] = net + suffix
    internal = {str(net) for entry in chosen.values() for key in ("supply_connections", "power_connections")
                for net in entry.get(key, {}).values()} - set(supplies)
    internal |= {str(tie["net"]) for tie in used.values()}
    internal |= {str(net) for entry in chosen.values() for key in ("enable_net", "receiver_output")
                 for net in entry.get(key, {}).values()}
    lines.extend(f"    wire {_identifier(net)};" for net in sorted(internal))
    for tie in used.values():
        if tie.get("source") != "pad":
            lines.append(f"    {tie['master']} {_identifier(tie['instance'])} (.{tie['pin']}({tie['net']}));")
    _, defines, include_dirs = electrical.io_model_context(native)
    buses = electrical.io_bus_ports(library["verilog"], defines=defines, include_dirs=include_dirs)
    for instances in ordered.values():
        for instance in instances:
            entry = chosen[instance]
            pairs = dict(entry.get("supply_connections") or entry.get("power_connections") or {})
            if entry.get("core_pin"):
                port = entry["port"]
                match = next((p for p in chip_ports if port in _bits(p)), None)
                suffix = port[len(match["name"]):]
                pairs[entry["terminal"]] = _identifier(match["name"]) + suffix
                pairs[entry["core_pin"]] = net_for_bit.get(port, "")
            pairs.update({pin: ("~" if invert else "") + net_for_bit[net]
                          for pin, (net, invert) in entry.get("enable_connections", {}).items()})
            pairs.update(entry.get("enable_net", {}))
            pairs.update(entry.get("receiver_output", {}))
            pairs.update(aux.get(instance, {}))
            pairs.update({tie["pin"]: tie["net"] for tie in used.values()
                          if tie.get("source") == "pad" and tie["instance"] == instance})
            pg = library["pg_pins"].get(entry["master"], set())
            if (not pg and entry["master"] not in library.get("cells", {})
                    and entry.get("derivation", {}).get("ring_track_join")):
                # No Liberty pg_pin: the LEF's USE POWER/GROUND names the supply
                # pins; the bond terminal (a chip supply port) stays a regular pin.
                pg = {pin for pin, (_, use) in library.get("roles", {}).get(entry["master"], {}).items()
                      if str(use).upper() in {"POWER", "GROUND"} and pairs.get(pin) not in supplies}
            regular = electrical._named_connections(instance, entry["master"],
                [(pin, net) for pin, net in pairs.items() if pin not in pg], buses)
            power = [f".{pin}({_identifier(net)})" for pin, net in pairs.items() if pin in pg]
            # Every selected pad is a physical ring instance, including a
            # receiver whose core-side output is unused after optimization.
            lines.append("    (* keep = 1 *)")
            lines.extend([f"    {entry['master']} {_identifier(instance)} (", "        " + ", ".join(regular)])
            if power:
                lines.extend(["`ifdef USE_POWER_PINS", ("        , " if regular else "        ") + ", ".join(power), "`endif"])
            lines.append("    );")
    lines.extend([f"    {_identifier(core)} u_core ({', '.join(core_connections)});", "endmodule", ""])
    return "\n".join(lines)


def _tcl_word(value):
    return "".join({"\n": r"\n", "\r": r"\r", "\t": r"\t"}.get(char,
        "\\" + char if char in '\\ $;{}[]"' else char) for char in str(value))


def _clock_periods(project: Path, config: dict) -> dict:
    from flow_config import declared_clocks, clock_period_ns
    path = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    document = json.loads(path.read_text()) if path.is_file() else {}
    override = document.get('fields', {}).get('clock_target', {}).get('period_ns')
    clocks = declared_clocks(project, config['PDK'])
    return {clock.get('source_pin') or clock.get('name'):
            override if override is not None and len(clocks) == 1 else clock_period_ns(clock)
            for clock in clocks}


def _pad_sdc(chosen: dict, library: dict) -> str:
    """Model DC bonds, using PDK supply roles and native output constants."""
    lines = []
    for instance, entry in chosen.items():
        if not entry.get("port"):
            continue
        port = _tcl_word(entry["port"])
        bond = f"[get_ports [list [[[sta::top_instance] cell] find_port {port}]]]"
        if entry.get("is_supply_pad"):
            use = library["roles"][entry["master"]][entry["terminal"]][1]
            if use in {"POWER", "GROUND"}:
                lines.append(f"set_case_analysis {int(use == 'POWER')} {bond}")
        elif entry.get("direction") == "output":
            pin = _tcl_word(instance + "/" + entry["core_pin"])
            # A fixed output pad drives its bond from this pin. Dynamic
            # values remain X and receive no case analysis.
            lines.extend((
                f"set _chip_pad_value [sta::pin_sim_logic_value [sta::find_pin {pin}]]",
                "if {$_chip_pad_value in {0 1}} {",
                f"  set_case_analysis $_chip_pad_value {bond}",
                "}"))
    return "\n".join(lines) + "\n" if lines else ""


def _electrical_sdc(config: dict, declared: set[str]) -> list[str]:
    lines = []
    for key, command in (("MAX_FANOUT_CONSTRAINT", "set_max_fanout"),
                         ("MAX_TRANSITION_CONSTRAINT", "set_max_transition"),
                         ("MAX_CAPACITANCE_CONSTRAINT", "set_max_capacitance")):
        if config.get(key) is None:
            continue
        if key not in declared:
            continue
        value = f"{float(config[key]):g}"
        if key == "MAX_TRANSITION_CONSTRAINT":
            value = f"[sta::time_sta_ui [expr {{{value} * 1e-9}}]]"
        elif key == "MAX_CAPACITANCE_CONSTRAINT":
            value = f"[sta::capacitance_sta_ui [expr {{{value} * 1e-12}}]]"
        lines.append(f"{command} {value} [current_design]")
    scoped = {key for key in ("MAX_TRANSITION_CONSTRAINT", "MAX_CAPACITANCE_CONSTRAINT", "MAX_FANOUT_CONSTRAINT")
              if config.get(key) is not None and key not in declared}
    if not scoped:
        return lines
    libraries = " ".join(_tcl_word(str(path)) for path in _paths(_required(config, "LIB")))
    # The same PDK sits at another path in every image; a retained SDC names its files below libs.ref.
    lines.extend((
        "set _chip_core_files [dict create]",
        f"foreach _chip_file [list {libraries}] {{",
        r"  dict set _chip_core_files [regsub {^.*/libs\.ref/} [file normalize $_chip_file] libs.ref/] 1",
        "}",
        "set _chip_core_libraries [dict create]",
        "foreach _chip_library [get_libs *] {",
        "  set _chip_file [file normalize [get_property $_chip_library filename]]",
        r"  if {[dict exists $_chip_core_files [regsub {^.*/libs\.ref/} $_chip_file libs.ref/]]} {",
        "    dict set _chip_core_libraries $_chip_library 1",
        "  }",
        "}",
        "if {![dict size $_chip_core_libraries]} {error {Selected core timing libraries are not loaded}}",
        "set _chip_core_cells [list]",
        "foreach _chip_lib_cell [get_lib_cells *] {",
        "  if {[dict exists $_chip_core_libraries [get_property $_chip_lib_cell library]]} {",
        "    lappend _chip_core_cells [$_chip_lib_cell cell]",
        "  }",
        "}",
        "set _chip_core_nets [dict create]",
        "foreach _chip_pin [get_pins -hierarchical *] {",
        "  set _chip_lib_pin [$_chip_pin liberty_port]",
        '  if {$_chip_lib_pin eq "NULL"} {continue}',
        "  set _chip_library [get_property [get_property $_chip_lib_pin lib_cell] library]",
        "  if {![dict exists $_chip_core_libraries $_chip_library]} {continue}",
        "  foreach _chip_net [get_nets -of_objects $_chip_pin] {",
        '    if {$_chip_net eq "NULL" || $_chip_net eq ""} {continue}',
        "    set _chip_net [$_chip_net highest_connected_net]",
        "    dict set _chip_core_nets [get_full_name $_chip_net] 1",
        "  }",
        "}",
        "set _chip_core_pins [list]",
        "foreach _chip_pin [get_pins -hierarchical *] {",
        "  foreach _chip_net [get_nets -of_objects $_chip_pin] {",
        '    if {$_chip_net eq "NULL" || $_chip_net eq ""} {continue}',
        "    set _chip_net [$_chip_net highest_connected_net]",
        "    if {[dict exists $_chip_core_nets [get_full_name $_chip_net]]} {",
        "      lappend _chip_core_pins $_chip_pin",
        "    }",
        "  }",
        "}",
        "set _chip_core_objects [concat $_chip_core_cells $_chip_core_pins]",
        "if {[llength $_chip_core_objects]} {"))
    if "MAX_FANOUT_CONSTRAINT" in scoped:
        lines.append(f"  set_max_fanout {float(config['MAX_FANOUT_CONSTRAINT']):g} $_chip_core_objects")
    if "MAX_TRANSITION_CONSTRAINT" in scoped:
        lines.append(f"  set_max_transition [sta::time_sta_ui [expr {{{float(config['MAX_TRANSITION_CONSTRAINT']):g} * 1e-9}}]] $_chip_core_objects")
    if "MAX_CAPACITANCE_CONSTRAINT" in scoped:
        lines.append(f"  set_max_capacitance [sta::capacitance_sta_ui [expr {{{float(config['MAX_CAPACITANCE_CONSTRAINT']):g} * 1e-12}}]] $_chip_core_objects")
    lines.append("}")
    return lines


def _tap_sdc(project: Path, config: dict) -> str:
    """The declared IEEE 1149.1 TCK as its own clock, asynchronous to the core clocks.

    TMS, TDI and TDO are timed against TCK with the design's I/O delay fraction of
    the declared maximum TCK period; a design without a declared TAP adds nothing.
    """
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    _, document = load_l_doc(project, "L20")
    tap = l_doc_fields(document).get("jtag_tap") if isinstance(document, dict) else None
    pins = (tap.get("pins") or {}) if isinstance(tap, dict) else {}
    if not pins.get("TCK") or not tap.get("tck_max_hz"):
        return ""
    def port(role):
        return "[get_ports [list [[[sta::top_instance] cell] find_port " + _tcl_word(pins[role]) + "]]]"
    period = 1e9 / float(tap["tck_max_hz"])
    lines = [f"create_clock -name jtag_tck -period [sta::time_sta_ui [expr {{{period:g} * 1e-9}}]] {port('TCK')}",
             "set_clock_groups -asynchronous -group [get_clocks jtag_tck]"]
    path = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    document = json.loads(path.read_text()) if path.is_file() else {}
    fraction = document.get("constraints", {}).get("io_delay", {}).get("default_fraction_percent")
    if fraction is None:
        fraction = config.get("IO_DELAY_CONSTRAINT")
    if fraction is not None:
        budget = period * float(fraction) / 100
        for role, command in (("TMS", "set_input_delay"), ("TDI", "set_input_delay"), ("TDO", "set_output_delay")):
            if pins.get(role):
                lines.append(f"{command} [sta::time_sta_ui [expr {{{budget:g} * 1e-9}}]] -clock jtag_tck -add_delay {port(role)}")
    return "\n".join(lines) + "\n"


def _io_delay_fraction(project: Path, config: dict):
    """The declared I/O delay, percent of the clock period: L19 io_delay, else IO_DELAY_CONSTRAINT."""
    path = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    document = json.loads(path.read_text()) if path.is_file() else {}
    delay = document.get("constraints", {}).get("io_delay", {}).get("default_fraction_percent")
    return _required(config, "IO_DELAY_CONSTRAINT") if delay is None else delay


def _io_budget_ns(period: float, delay) -> float:
    return period * float(delay) / 100


def core_input_delays_ns(project: Path, config: dict, ports: list[dict]) -> dict:
    """The `set_input_delay` that `_sdc` writes for every non-clock input bit, in ns,
    with the clock period it is a fraction of: {"clock", "period_ns", "input_delays_ns"}.
    A documented reset release window (`reset_release`) is a range, not an arrival: not here.

    Empty when the SDC is the design's own (PNR_SDC_FILE) or there is more than
    one core clock (the delays are then per clock, not one number per input)."""
    if config.get("PNR_SDC_FILE"):
        return {}
    clocks = _required(config, "CLOCK_PORT")
    clocks = [clocks] if isinstance(clocks, str) else clocks
    if len(clocks) != 1:
        return {}
    period = float(_clock_periods(project, config).get(clocks[0]) or _required(config, "CLOCK_PERIOD"))
    budget = _io_budget_ns(period, _io_delay_fraction(project, config))
    return {"clock": clocks[0], "period_ns": period,
            "input_delays_ns": {bit: budget for port in ports for bit in _bits(port)
                                if port["direction"] == "input" and bit not in clocks}}


def reset_release(project: Path, config: dict, ports: list[dict]) -> dict:
    """The documented reset release window `_sdc` writes, or why it writes none."""
    from sdc_environment import reset_release_window
    if config.get("PNR_SDC_FILE"):
        return {"not_written": "the design supplies its own SDC"}
    clocks = _required(config, "CLOCK_PORT")
    clocks = [clocks] if isinstance(clocks, str) else clocks
    period = float(_clock_periods(project, config).get(clocks[0]) or _required(config, "CLOCK_PERIOD"))
    return reset_release_window(project, [bit for port in ports if port["direction"] == "input"
                                          for bit in _bits(port)], clocks, period,
                                _io_budget_ns(period, _io_delay_fraction(project, config)))


def _sdc(project: Path, config: dict, ports: list[dict], *, declared: set[str] | None = None) -> str:
    directions = {bit: port["direction"] for port in ports for bit in _bits(port)}
    def collection(names):
        ports = ["[[[sta::top_instance] cell] find_port " + _tcl_word(name) + "]" for name in names]
        return "[get_ports [list " + " ".join(ports) + "]]"
    original = config.get("PNR_SDC_FILE")
    if original:
        text = Path(str(original)).read_text()
        core = config.get("DESIGN_NAME")
        if core:
            name = re.escape(core)
            text = re.sub(r"(?m)^([ \t]*current_design[ \t]+)(?:" + name +
                          r"|\{" + name + r"\}|\"" + name + r"\")(?=[ \t]*(?:;|$))",
                          lambda match: match[1] + _tcl_word(core + "_chip"), text)
        inputs = [bit for bit, value in directions.items() if value == "input"]
        outputs = [bit for bit, value in directions.items() if value == "output"]
        clocks = config.get("CLOCK_PORT") or []
        clocks = [clocks] if isinstance(clocks, str) else clocks
        text = text.replace("[all_inputs]", collection(inputs))
        text = text.replace("[all_inputs -no_clocks]", collection([name for name in inputs if name not in clocks]))
        return text.replace("[all_outputs]", collection(outputs))
    delay = _io_delay_fraction(project, config)
    clocks = _required(config, "CLOCK_PORT")
    if isinstance(clocks, str):
        clocks = [clocks]
    periods = _clock_periods(project, config)
    if any(clock not in directions or directions[clock] != "input" for clock in clocks):
        raise ValueError("CLOCK_PORT must name an elaborated core input")
    lines = []
    for index, clock in enumerate(clocks):
        period = float(periods.get(clock) or _required(config, "CLOCK_PERIOD"))
        budget = _io_budget_ns(period, delay)
        lines.append(f"create_clock -name core_clock_{index} -period [sta::time_sta_ui [expr {{{period:g} * 1e-9}}]] {collection([clock])}")
        for key, command in (("CLOCK_UNCERTAINTY_CONSTRAINT", "set_clock_uncertainty"),
                             ("CLOCK_TRANSITION_CONSTRAINT", "set_clock_transition")):
            if config.get(key) is not None:
                lines.append(f"{command} [sta::time_sta_ui [expr {{{float(config[key]):g} * 1e-9}}]] [get_clocks core_clock_{index}]")
        for direction, command in (("input", "set_input_delay"), ("output", "set_output_delay")):
            names = [bit for bit, value in directions.items() if value == direction and bit not in clocks]
            if names:
                additive = " -add_delay" if index else ""
                lines.append(f"{command} [sta::time_sta_ui [expr {{{budget:g} * 1e-9}}]] -clock core_clock_{index}{additive} {collection(names)}")
    release = reset_release(project, config, ports)
    if "port" in release:
        # Only the release edge moves; the asserting edge keeps the generic delay.
        lines.extend("# Documented reset release: " + source.encode("ascii", "replace").decode().replace("\\", "/")
                     for source in release["sources"])
        lines.extend(f"set_input_delay [sta::time_sta_ui [expr {{{release[side + '_ns']:g} * 1e-9}}]] "
                     f"-clock core_clock_0 -{release['edge']} -{side} {collection([release['port']])}"
                     for side in ("max", "min") if side + "_ns" in release)
    lines.extend(_electrical_sdc(config, set(config) if declared is None else declared))
    if config.get("TIME_DERATING_CONSTRAINT") is not None:
        fraction = float(config["TIME_DERATING_CONSTRAINT"]) / 100
        lines.extend((f"set_timing_derate -early {1 - fraction:.17g}",
                      f"set_timing_derate -late {1 + fraction:.17g}"))
    outputs = [bit for bit, value in directions.items() if value == "output"]
    if outputs and config.get("OUTPUT_CAP_LOAD") is not None:
        lines.append(f"set_load [sta::capacitance_sta_ui [expr {{{float(config['OUTPUT_CAP_LOAD']):g} * 1e-15}}]] {collection(outputs)}")
    # Core driving cells model block interfaces, not an off-chip bond-pad driver.
    # Without a documented edge, leave the native STA input defaults in place.
    from sdc_environment import _design_input_transition
    declared_edge = _design_input_transition(project)
    if declared_edge:
        inputs = [bit for bit, value in directions.items() if value == "input"]
        if inputs:
            lines.append(f"set_input_transition [sta::time_sta_ui [expr {{{declared_edge[0]} * 1e-9}}]] {collection(inputs)}")
    return "\n".join(lines) + "\n"


def _check_input_edge(project: Path, chosen: dict, library: dict) -> None:
    from _drv_row_class import liberty_limits
    from libparse import LibertyParser
    from sdc_environment import _design_input_transition
    declared = _design_input_transition(project)
    if not declared:
        return
    edge = float(declared[0])
    receivers = sorted({(entry["master"], entry["terminal"]) for entry in chosen.values()
                        if entry.get("direction") == "input" and not entry.get("is_supply_pad")})
    for path in library["libs"]:
        with path.open() as stream:
            limits = liberty_limits(LibertyParser(stream).ast)
        for master, terminal in receivers:
            limit = limits["cells"].get(master, {}).get(terminal, {}).get("max_slew")
            if limit is None:
                limit = limits["defaults"]["max_slew"]
            if limit is not None and edge > limit:
                raise ValueError(f"Documented input transition {edge:g} ns ({declared[1]}) exceeds "
                                 f"max_transition {limit:g} ns of {master}/{terminal} in {path}")


def _platform_fanout_default(project: Path, core_config: dict[str, Any]):
    from flow_config import create_native_flow, native_defaults

    platform_config = {key: value for key, value in core_config.items()
                       if key != "MAX_FANOUT_CONSTRAINT"}
    owner = create_native_flow("Chip", platform_config, design_dir=str(project),
                               pdk_root=os.environ.get("PDK_ROOT"))
    return native_defaults(owner.config).get("MAX_FANOUT_CONSTRAINT")


#: Port fields that define the chip interface a pad plan was made for.
_PLAN_PORT_FIELDS = ("name", "direction", "width", "msb", "lsb")


def _plan_ports(ports):
    return [{key: port.get(key) for key in _PLAN_PORT_FIELDS if key in port} for port in ports]


def _pad_identity(chosen):
    """{instance: (master, port, supply role)}: the pad-ring plan of a layout."""
    return {str(instance): (str(entry.get("master")), str(entry.get("port")),
                            bool(entry.get("is_supply_pad")), bool(entry.get("supply_connections")))
            for instance, entry in chosen.items()}


def built_ring_plan(project: Path):
    """`(record, None)`: the pad-ring plan recorded by the preparation that
    built the existing layout, or `(None, reason)` when no usable record exists."""
    path = Path(project) / "work/flow/chip/preparation.json"
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return None, "no chip preparation record of the built layout"
    if not isinstance(record, dict) or not all(
            isinstance(record.get(key), expected)
            for key, expected in (("pads", dict), ("pad_sides", dict), ("ports", list))):
        return None, "the chip preparation record of the built layout has no pad plan"
    return record, None


def keep_built_ring(record, ports, chosen, ordered, supplies, library):
    """The pad-ring plan for a run that resumes after the layout exists.

    Only the plan is taken from the build: which pad cell sits where under
    which instance name and supply role. Everything else stays what the
    current code derived. A current plan that equals the built one is
    returned as is. When the current inputs no longer fit the built plan
    (chip ports, signal pads, or an IO cell the library no longer has),
    a ValueError names the change: the chip must be rebuilt from the
    floorplan; a new plan is never laid over the existing layout."""
    built_ports, current_ports = _plan_ports(record["ports"]), _plan_ports(ports)
    if built_ports != current_ports:
        names = lambda rows: {row.get("name"): row for row in rows}
        before, after = names(built_ports), names(current_ports)
        changed = sorted({*before, *after} - {name for name in before if before[name] == after.get(name)})
        raise ValueError("The chip ports changed since the layout was built (" + ", ".join(map(str, changed))
                         + "); rebuild the chip from the die floorplan.")
    built, current = _pad_identity(record["pads"]), _pad_identity(chosen)
    if built == current and record["pad_sides"] == ordered:
        return chosen, ordered, supplies
    signal = lambda identity: {key: value for key, value in identity.items() if not value[3]}
    if signal(built) != signal(current):
        changed = sorted(set(signal(built).items()) ^ set(signal(current).items()))
        raise ValueError("The signal pads changed since the layout was built (" + "; ".join(
            f"{instance}: {master} for {port}" for instance, (master, port, _, _) in changed)
            + "); rebuild the chip from the die floorplan.")
    absent = sorted({str(entry.get("master")) for entry in record["pads"].values()} - set(library["sizes"]))
    if absent:
        raise ValueError("The IO library no longer has the pad cell(s) of the built layout ("
                         + ", ".join(absent) + "); rebuild the chip from the die floorplan.")
    placed = sorted(instance for side in record["pad_sides"].values() for instance in side)
    if placed != sorted(record["pads"]):
        raise ValueError("The recorded pad sides do not place every recorded pad; "
                         "rebuild the chip from the die floorplan.")
    kept = {instance: (chosen[instance] if not built[instance][3] else
                       {key: value for key, value in entry.items() if key != "source_lefs"})
            for instance, entry in record["pads"].items()}
    supplies = list(dict.fromkeys(str(entry["port"]) for entry in kept.values() if entry.get("is_supply_pad")))
    return kept, {side: list(instances) for side, instances in record["pad_sides"].items()}, supplies


def _protect_receiver_nets(config: dict, chosen: dict, native: dict) -> None:
    # Pad-to-pad receiver outputs swing to the IO rail. A core buffer would
    # overdrive its own input and underdrive the pad enables.
    nets = [net for pad in chosen.values() for net in pad.get("receiver_output", {}).values()]
    if nets:
        # Use the list LibreLane compiled, not a possible legacy string override.
        existing = native.get("RSZ_DONT_TOUCH_LIST") or []
        config["RSZ_DONT_TOUCH_LIST"] = list(dict.fromkeys([*existing, *nets]))


def prepare(project: Path, core_config: dict[str, Any], on_tool_run=None, *, on_chip_l9=None,
            keep_built_ring_plan: bool = False) -> dict[str, Any]:
    """Return a native Chip config, with all generated inputs under work/flow/chip.

    `keep_built_ring_plan` (a run that resumes after the layout exists) keeps
    the pad-ring plan of that layout; every file and setting is still
    generated by the current code (`keep_built_ring`)."""
    project = Path(project).resolve()
    destination = project / "work/flow/chip"
    built_record, built_gap = built_ring_plan(project) if keep_built_ring_plan else (None, None)
    destination.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    native, core_ports, area, runs = _native_core(project, core_config, destination, on_tool_run)
    test_ports = _scan_ports(project, core_ports)
    ports = [*core_ports, *test_ports]
    slot = _selected_slot(project)
    if slot is not None:
        native = _slot_geometry(native, slot)
    library = _library(native)
    chosen, ordered, supplies, power, ground, placement = _ring(project, native, ports, library)
    if slot is not None:
        chosen, ordered = _slot_pads(project, chosen, ordered, slot)
    built_plan = None
    if built_record is not None:
        # Compared after the operator-slot renaming: the record holds the final instance names.
        joiners = {instance for instance, entry in chosen.items()
                   if entry.get("derivation", {}).get("ring_track_join")}
        planned, planned_sides = _pad_identity(chosen), ordered
        chosen, ordered, supplies = keep_built_ring(built_record, ports, chosen, ordered, supplies, library)
        kept_joiners = {instance for instance, entry in chosen.items()
                        if entry.get("derivation", {}).get("ring_track_join")}
        differs = sorted(instance for instance in set(planned) | set(_pad_identity(chosen))
                         if planned.get(instance) != _pad_identity(chosen).get(instance))
        moved = sorted({instance for side, instances in ordered.items() for instance in instances
                        if instance not in planned_sides.get(side, [])})
        built_plan = "kept: the pad-ring plan of the built layout" + (
            "" if not differs and not moved else
            " (the current code planned it differently: "
            + "; ".join(([f"pads {', '.join(differs)}"] if differs else [])
                        + ([f"sides of {', '.join(moved)}"] if moved else [])) + ")")
        if joiners != kept_joiners:
            # The black box follows the kept plan's joiners, made by the current code.
            _, model_defines, model_includes = electrical.io_model_context(native)
            unlibertied = sorted({str(chosen[i]["master"]) for i in kept_joiners} - set(library["cells"]))
            library["joiner_blackbox"] = (electrical.liberty_less_blackbox(
                unlibertied, library["verilog"], Path(tempfile.mkdtemp(prefix="pad-blackbox-")) / "pad-blackbox.v",
                defines=model_defines, include_dirs=model_includes) if unlibertied else None)
        # ring_tracks stays the current code's own measurement (current paths); only the
        # plan above is taken from the build.
    elif keep_built_ring_plan:
        built_plan = f"NOT_MEASURED: {built_gap}; the pad ring was planned with the current code"
    _check_input_edge(project, chosen, library)
    from flow_pdn_current import current_settings
    native.update(VDD_NETS=[power], GND_NETS=[ground])
    from flow_chip_seal_geometry import declared_edge
    explicit_edge = declared_edge(project, core_config)
    if explicit_edge is not None:
        native["PAD_EDGE_SPACING"] = explicit_edge
    die, _, _ = _floorplan(native, chosen, ordered, library, area, placement)
    seal_footprint = None
    if slot is None and not native.get("PAD_CFG") and not native.get("FP_DEF_TEMPLATE"):
        from flow_chip_seal_geometry import footprint, pad_setback
        seal_footprint = footprint(project, native, die, destination / "seal_footprint", on_tool_run)
        setback = pad_setback(native, chosen, ordered, library, area,
            placement, None, _floorplan, seal_footprint, explicit_edge)
        if setback != native["PAD_EDGE_SPACING"]:
            native["PAD_EDGE_SPACING"] = setback
            die, _, _ = _floorplan(native, chosen, ordered, library, area, placement)
    pdn_settings = current_settings(project, native, max(die[2] - die[0], die[3] - die[1]))
    native.update(pdn_settings)
    die, core, geometry = _floorplan(native, chosen, ordered, library, area, placement, pdn_settings)
    top = core_config["DESIGN_NAME"] + "_chip"
    wrapper = destination / "wrapper.v"
    chip_ports = _package_ports(ports, chosen, library)
    wrapper.write_text(_wrapper(core_config["DESIGN_NAME"], top, core_ports, chosen, ordered,
                                supplies, native, library, chip_ports=chip_ports))
    sdc = destination / "constraints.sdc"
    sdc_config = {**native, **core_config}
    sdc_declared = set(core_config)
    from flow_config import synthesis_only_fanout
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    fields = json.loads(l19.read_text()).get("fields", {}) if l19.is_file() else {}
    if (not sdc_config.get("PNR_SDC_FILE") and "MAX_FANOUT_CONSTRAINT" in core_config
            and synthesis_only_fanout(fields, native["PDK"])):
        default = _platform_fanout_default(project, core_config)
        sdc_declared.discard("MAX_FANOUT_CONSTRAINT")
        if default is None:
            sdc_config.pop("MAX_FANOUT_CONSTRAINT", None)
        else:
            sdc_config["MAX_FANOUT_CONSTRAINT"] = default
    sdc.write_text(_sdc(project, sdc_config, ports, declared=sdc_declared)
                   + _tap_sdc(project, sdc_config) + _pad_sdc(chosen, library))
    result = dict(core_config)
    _protect_receiver_nets(result, chosen, native)
    pad_spice = list(dict.fromkeys([*(native.get("PAD_SPICE_MODELS") or []),
                                   *(native.get("PAD_CDLS") or [])]))
    if pad_spice:
        result["PAD_SPICE_MODELS"] = pad_spice
    if native.get("PAD_GDS"):
        # Magic.DRC compares each pad-library cell of the final GDS with the released
        # PDK GDS and reads only geometrically identical cells as pre-verified.
        result["MAGIC_DRC_PREVERIFIED_GDS"] = list(native["PAD_GDS"])
    result.update(pdn_settings)
    from flow_clock_geometry import clock_settings
    result.update(clock_settings(native))
    for axis in ("VERTICAL", "HORIZONTAL"):
        key = f"PDN_CORE_{axis}_LAYER"
        if result.get(key) == native.get(f"PDN_{axis}_LAYER"):
            result.pop(key, None)
    # A track joiner without pad Liberty reaches synthesis as a port-only
    # model from the PDK Verilog, generated alongside the ring plan.
    blackbox = None
    if library.get("joiner_blackbox") is not None:
        blackbox = destination / "pad-blackbox.v"
        blackbox.write_text(Path(library["joiner_blackbox"]).read_text())
    if blackbox is not None:
        result["EXTRA_VERILOG_MODELS"] = [*(result.get("EXTRA_VERILOG_MODELS") or []), str(blackbox)]
    # LibreLane places a chip BTerm only for a listed master/pin. A supplemental
    # track joiner may have a proved bond even when the PDK list omits its master.
    joiner_terminals = [f"{entry['master']}/{entry['terminal']}" for entry in chosen.values()
                        if entry.get("derivation", {}).get("ring_track_join")]
    if joiner_terminals:
        result["PAD_PLACE_IO_TERMINALS"] = list(dict.fromkeys(
            [*(native.get("PAD_PLACE_IO_TERMINALS") or []), *joiner_terminals]))
    result.update(DESIGN_NAME=top, VERILOG_FILES=[*core_config["VERILOG_FILES"], str(wrapper)],
                  FP_SIZING="absolute", DIE_AREA=die, CORE_AREA=core,
                  PAD_EDGE_SPACING=native["PAD_EDGE_SPACING"],
                  PDN_ENABLE_PINS=False, MAGIC_EXT_USE_GDS=True,
                  VDD_NETS=[power], GND_NETS=[ground], FALLBACK_SDC=str(sdc),
                  PNR_SDC_FILE=str(sdc), SIGNOFF_SDC_FILE=str(sdc))
    if native.get("MAGICRC"):
        magicrc = destination / "pad-extraction.magicrc"
        if Path(native["MAGICRC"]) != magicrc:
            # Magic reads its rc before LibreLane's wrapper loads the step environment.
            # Preload pad LEFs only for extraction; other Magic steps keep full views.
            io_recipe = Path(native["MAGICRC"]).with_name("gds_import_io.tcl")
            magicrc.write_text("if {[info exists ::env(_TCL_ENV_IN)]} {source $::env(_TCL_ENV_IN)}\n"
                + "source " + _tcl_word(native["MAGICRC"]) + "\n"
                + ("source " + _tcl_word(str(io_recipe)) + "\n" if io_recipe.is_file() else "") + r'''
# Vendor pad libraries can instance cells before defining them; read them in the
# order Magic asks for instead of its rewind fallback, which LibreLane counts as fatal.
gds ordering true
# The IO recipe can flatten small cells, hiding overlaps between core siblings.
# Keep its named flatglobs, but preserve other leaf cells during verification.
if {[info exists ::env(STEP_ID)] && $::env(STEP_ID) in {Magic.DRC Magic.SpiceExtraction}} {
    gds flatten false
}
if {[info exists ::env(STEP_ID)] && $::env(STEP_ID) eq "Magic.SpiceExtraction"
    && [info exists ::env(PAD_LEFS)]} {
    ext2spice port makeall off
    foreach lef $::env(PAD_LEFS) {lef read $lef}
''' + "".join("    cellname delete " + _tcl_word(master) + "\n"
              for master in sorted({entry["master"] for entry in chosen.values()
                                    if entry.get("is_ring_connector")})) + r'''
    gds noduplicates true
    # Read the finished chip stream the way LibreLane's Magic.DRC reads it: as vendor
    # GDS. Its PDK seal-ring cells carry foundry layers outside the user-facing tech.
    gds readonly true
}
''')
        result["MAGICRC"] = str(magicrc)
    if native.get("PDN_CORE_RING") and native.get("PDN_CORE_RING_CONNECT_TO_PADS"):
        pad_layers = _core_side_supply_pin_layers(chosen, library, power, ground)
        if pad_layers and _librelane_knows("PDN_CORE_RING_CONNECT_TO_PAD_LAYERS"):
            result["PDN_CORE_RING_CONNECT_TO_PAD_LAYERS"] = pad_layers
        ring_layers = {native.get(f"PDN_CORE_{axis}_LAYER") or native[f"PDN_{axis}_LAYER"]
                       for axis in ("VERTICAL", "HORIZONTAL")}
        connected_layers = ring_layers | {native[f"PDN_{axis}_LAYER"]
                                         for axis in ("VERTICAL", "HORIZONTAL")}
        if native.get("PDN_ENABLE_RAILS"):
            connected_layers.add(native["PDN_RAIL_LAYER"])
        access_layers = {layer for entry in chosen.values()
                         for key in ("power_connections", "supply_connections")
                         for pin, net in entry.get(key, {}).items()
                         if net in (power, ground)
                         and library["roles"].get(entry["master"], {}).get(pin, (None, None))[1]
                         in ("POWER", "GROUND")
                         for layer, _ in library["pin_ports"].get(entry["master"], {}).get(pin, [])}
        access_layers -= connected_layers
        if access_layers:
            text = Path(str(_required(native, "PDN_CFG"))).read_text()
            for layer in sorted(access_layers):
                for ring_layer in sorted(ring_layers):
                    command = "add_pdn_connect -grid stdcell_grid -layers {" + layer + " " + ring_layer + "}"
                    reverse = "add_pdn_connect -grid stdcell_grid -layers {" + ring_layer + " " + layer + "}"
                    if command not in text and reverse not in text:
                        text += "\n" + command + "\n"
            pdn = destination / "pdn_cfg.tcl"
            pdn.write_text(text)
            result["PDN_CFG"] = str(pdn)
    result.update({"PAD_" + full: ordered[side] for side, full in SIDES.items()})
    tool_seconds = sum(run["tool_seconds"] for run in runs)
    report = {"ports": ports, "port_map": {port["name"]: port["name"] for port in ports},
              # The input arrivals written to constraints.sdc, for benches that place
              # stimulus by them (the same computation, not a second reading).
              "input_delay_basis": core_input_delays_ns(project, sdc_config, ports),
              "reset_release": reset_release(project, sdc_config, ports),
              "pads": chosen, "pad_sides": ordered,
              # Supply order a supply-tied pad enable relies on (pad_ring_power_up.CONVENTION).
              "power_up_sequence": power_up.sequence(chosen),
              "operator_slot": slot.get("slot") if slot else None,
              "geometry": geometry, "die_area_um": die, "core_area_um": core,
              "seal_footprint": seal_footprint,
              "sizing_runs": runs, "tool_seconds": tool_seconds,
              "program_seconds": time.monotonic() - started - tool_seconds,
              "ring_tracks": library.get("ring_tracks"),
              **({"built_ring_plan": built_plan} if built_plan is not None else {}),
              "assumptions": [
                  *([f"NOT_MEASURED: {library['ring_tracks']['ring_tracks_not_measured']}"]
                    if (library.get("ring_tracks") or {}).get("status") == "NOT_MEASURED" else []),
                  "The explicit IC route delivers a bare die when no package is declared.",
                  "The pad wrapper preserves the elaborated core functional interface.",
                  "Unassigned signal bits use the least populated edge; documented sides take precedence.",
                  "One PDK-derived bonded supply pair is the initial ring population; native IR signoff measures adequacy.",
              ]}
    (destination / "preparation.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    (destination / "config.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
    interface = _publish_chip_l9(project, destination, core_config["DESIGN_NAME"], top, core_ports, chip_ports)
    if on_chip_l9 is not None:
        on_chip_l9(interface)
    return result
