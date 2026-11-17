"""Static glitch (functional) noise on quiet victim nets from the step's own SPEF and Liberty.

For every net with coupling capacitance, the net is held quiet at a rail by its driver while
every coupled net switches in the direction that pushes it off that rail. The peak bump of each
aggressor is computed by the OpenSTA fork's own SI2 engine (``noise_glitch_peak``: single-pole
victim, ramp aggressor); the aggressor bumps are added.

Inputs, all from the step's own views:
  * SPEF: per aggressor coupling cap Cc, the victim's ground cap, its driver and receiver pins,
    and its largest driver-to-node wire resistance.
  * Liberty: receiver pin capacitance; driver holding resistance = the largest slope of the
    output pin's cell_fall (held low) or cell_rise (held high) table versus load at the smallest
    input transition, divided by ln 2 (the 50 % point of an RC step); aggressor ramp = the
    fastest output transition of its driver at its own load and the smallest input transition,
    converted from the library's slew thresholds and slew_derate_from_library to the time
    constant of an exponential edge with that transition (a linear ramp of that length bounds
    the exponential edge).
  * Receiver noise margin: the library's own input_voltage / output_voltage groups
    (VIL - VOL for a low victim, VOH - VIH for a high victim) when they give a positive margin.

Assumptions (stated in every report): all aggressors switch together and in the worst
direction (no timing windows), so a FAIL may be pessimistic; a driver with no timing arc or an
external driver holds with infinite resistance (the capacitive-divider bound); an aggressor
with no known driver switches as a step.  No number here is a limit of ours.
"""
from __future__ import annotations

import gzip
import heapq
import itertools
import json
import math
import os
import re
from pathlib import Path

ASSUMPTIONS = [
    "All coupled nets switch together in the direction that pushes the victim off its rail "
    "(no timing windows), so a FAIL may be pessimistic.",
    "Holding resistance: the largest cell_rise/cell_fall slope versus load at the smallest "
    "input transition, divided by ln 2, plus the largest driver-to-node wire resistance.",
    "Aggressor edge: the fastest Liberty output transition at its own load, as the time "
    "constant of an exponential edge with that transition between the slew thresholds.",
    "A driver without a timing arc or outside the netlist holds with infinite resistance "
    "(capacitive divider); an aggressor without a known driver switches as a step.",
]
HOLD_STATES = ("low", "high")
#: Tier-2 wall time per step run (seconds): an execution budget, not a limit. Victims it does not
#: reach stay NOT_MEASURED.
SIMULATION_SECONDS = 3600
#: A holding resistance is the chord to this fraction of VDD; a bound above it is not used to pass.
HOLD_DEVIATION = 0.6


# ------------------------------------------------------------------- SPEF
def _unit(text, kind):
    match = re.search(rf"^\*{kind}_UNIT\s+([\d.eE+-]+)\s+(\w+)", text, re.M)
    if not match:
        return 1.0
    scale = {"F": 1, "PF": 1e-12, "FF": 1e-15, "NF": 1e-9, "UF": 1e-6, "OHM": 1, "KOHM": 1e3,
             "MOHM": 1e6}[match[2].upper()]
    return float(match[1]) * scale


def read_spef(path):
    """{net: {driver, sinks, ground_f, coupling_f{net: F}, wire_ohm, res, caps, ports}}."""
    text = Path(path).read_text(errors="replace")
    cunit, runit = _unit(text, "C"), _unit(text, "R")
    names = dict(re.findall(r"^\*(\d+)\s+(\S+)", text.split("*PORTS")[0].split("*NAME_MAP")[-1], re.M)) \
        if "*NAME_MAP" in text else {}
    divider = (re.search(r"^\*DELIMITER\s+(\S)", text, re.M) or [None, ":"])[1]

    def name(token):
        token = token.lstrip("*")
        if divider in token:
            head, pin = token.rsplit(divider, 1)
            return f"{names.get(head, head)}{divider}{pin}"
        return names.get(token, token)

    nets, node_net = {}, {}
    for block in re.split(r"^\*D_NET\s+", text, flags=re.M)[1:]:
        lines = block.splitlines()
        net = name(lines[0].split()[0])
        entry = {"driver": None, "sinks": [], "ports": [], "ground_f": 0.0, "coupling": [],
                 "res": [], "caps": []}
        section = None
        for line in lines[1:]:
            parts = line.split()
            if not parts:
                continue
            if parts[0] in ("*CONN", "*CAP", "*RES", "*END"):
                section = parts[0]
                continue
            if section == "*CONN" and parts[0] in ("*I", "*P"):
                node, direction = name(parts[1]), parts[2]
                cell = parts[parts.index("*D") + 1] if "*D" in parts else None
                if parts[0] == "*P":
                    entry["ports"].append(node)
                    if direction == "I":
                        entry["driver"] = entry["driver"] or {"node": node, "cell": None, "pin": None}
                    continue
                inst, pin = node.rsplit(divider, 1)
                pin_ref = {"node": node, "inst": inst, "cell": cell, "pin": pin}
                if direction == "O":
                    entry["driver"] = pin_ref
                else:
                    entry["sinks"].append(pin_ref)
            elif section == "*CAP" and len(parts) == 3:
                entry["ground_f"] += float(parts[2]) * cunit
                entry["caps"].append((name(parts[1]), float(parts[2]) * cunit))
            elif section == "*CAP" and len(parts) == 4:
                entry["coupling"].append((name(parts[1]), name(parts[2]), float(parts[3]) * cunit))
            elif section == "*RES" and len(parts) == 4:
                entry["res"].append((name(parts[1]), name(parts[2]), float(parts[3]) * runit))
        nets[net] = entry
        for node, _ in entry["caps"]:
            node_net[node] = net
        for a, b, _ in entry["res"]:
            node_net.setdefault(a, net)
            node_net.setdefault(b, net)
        for pin in [entry["driver"], *entry["sinks"]]:
            if pin:
                node_net.setdefault(pin["node"], net)
        for node in entry["ports"]:
            node_net.setdefault(node, net)
    for net, entry in nets.items():
        coupling = {}
        for a, b, value in entry["coupling"]:
            other = b if node_net.get(a, a.split(divider)[0]) == net else a
            other_net = node_net.get(other) or other.split(divider)[0]
            if other_net != net and value > 0:  # an extracted zero coupling is no aggressor
                coupling[other_net] = coupling.get(other_net, 0.0) + value
        entry["coupling_f"] = coupling
        entry["wire_ohm"] = _farthest_resistance(entry)
    return {"nets": nets, "node_net": node_net, "divider": divider}


def _farthest_resistance(entry):
    graph = {}
    for a, b, ohm in entry["res"]:
        graph.setdefault(a, []).append((b, ohm))
        graph.setdefault(b, []).append((a, ohm))
    start = entry["driver"]["node"] if entry["driver"] else None
    if start not in graph:
        return 0.0
    distance, queue = {start: 0.0}, [(0.0, start)]
    while queue:
        dist, node = heapq.heappop(queue)
        if dist > distance.get(node, math.inf):
            continue
        for other, ohm in graph[node]:
            if dist + ohm < distance.get(other, math.inf):
                distance[other] = dist + ohm
                heapq.heappush(queue, (dist + ohm, other))
    return max(distance.values())


# ---------------------------------------------------------------- Liberty
def _attrs(group):
    return {child.id: child.value.strip().strip('"') for child in group.children
            if child.value not in (None, "")}


def _numbers(node):
    raw = list(node.args) if node.args else [node.value or ""]
    return [float(x) for part in raw for x in part.replace("\\", "").replace('"', "").split(",")
            if x.strip()]


def _table(group, templates):
    found = {child.id: child for child in group.children}
    if "values" not in found:
        return None
    template = templates.get(group.args[0].strip('"') if group.args else "", {})
    index_1 = _numbers(found["index_1"]) if "index_1" in found else template.get("index_1", [])
    index_2 = _numbers(found["index_2"]) if "index_2" in found else template.get("index_2", [])
    values = _numbers(found["values"])
    order = (template.get("variable_1"), template.get("variable_2"))
    if not index_2:
        return {"slew": index_1, "load": [0.0], "values": [[v] for v in values]} \
            if order[0] == "input_net_transition" else \
            {"slew": [0.0], "load": index_1, "values": [values]}
    rows = [values[i * len(index_2):(i + 1) * len(index_2)] for i in range(len(index_1))]
    if order[0] == "total_output_net_capacitance":
        rows = [list(column) for column in zip(*rows)]
        index_1, index_2 = index_2, index_1
    return {"slew": index_1, "load": index_2, "values": rows}


def _unit_scale(text, table):
    match = re.match(r"\s*([\d.]+)\s*([a-zA-Z]+)", text or "")
    return float(match[1]) * table[match[2].lower()] if match else None


def read_liberty(path):
    """Cells, pins and the library electrical declarations the analysis uses."""
    from libparse import LibertyParser
    opener = gzip.open if str(path).endswith(".gz") else open
    # The parser takes over the stream and closes its descriptor itself.
    library = LibertyParser(opener(path, "rt")).ast
    top = _attrs(library)
    load_unit = next((child for child in library.children if child.id == "capacitive_load_unit"), None)
    cap = (float(load_unit.args[0].strip().strip('"')) *
           {"pf": 1e-12, "ff": 1e-15}[load_unit.args[1].strip().strip('"').lower()]
           if load_unit is not None and load_unit.args else 1e-12)
    time = _unit_scale(top.get("time_unit"), {"ns": 1e-9, "ps": 1e-12, "us": 1e-6}) or 1e-9
    templates = {}
    for child in library.children:
        if child.id == "lu_table_template":
            entry = _attrs(child)
            for key in ("index_1", "index_2"):
                node = next((c for c in child.children if c.id == key), None)
                if node is not None:
                    entry[key] = _numbers(node)
            templates[child.args[0].strip('"')] = entry
    levels = {kind: {child.args[0].strip('"'): {k: float(v) for k, v in _attrs(child).items()}
                     for child in library.children if child.id == kind}
              for kind in ("input_voltage", "output_voltage")}
    lower = float(top.get("slew_lower_threshold_pct_rise", 20)) / 100
    upper = float(top.get("slew_upper_threshold_pct_rise", 80)) / 100
    cells = {}
    for group in library.children:
        if group.id != "cell":
            continue
        cell = {"pins": {}, "state": {}}
        for child in group.children:
            if child.id in ("ff", "latch"):
                names = [a.strip().strip('"') for arg in child.args for a in arg.split(",")]
                for variable in names:
                    cell["state"][variable] = {"kind": child.id, **_attrs(child)}
                cell["state"].setdefault("_names", []).append(names)
            if child.id in ("statetable",):
                cell["state"]["_unsupported"] = child.id
            if child.id != "pin":
                continue
            attrs = _attrs(child)
            pin = {"direction": attrs.get("direction"), "function": attrs.get("function"),
                   "capacitance_f": float(attrs.get("capacitance", 0)) * cap,
                   "clock": attrs.get("clock") == "true",
                   "input_voltage": attrs.get("input_voltage"),
                   "output_voltage": attrs.get("output_voltage"), "arcs": []}
            for timing in (t for t in child.children if t.id == "timing"):
                arc = {"related": _attrs(timing).get("related_pin"),
                       "type": _attrs(timing).get("timing_type", "combinational")}
                for table in timing.children:
                    if table.id in ("cell_rise", "cell_fall", "rise_transition", "fall_transition"):
                        arc[table.id] = _table(table, templates)
                pin["arcs"].append(arc)
            for name in child.args[0].split(","):
                cell["pins"][name.strip().strip('"')] = pin
        cells[group.args[0].strip('"')] = cell
    supplies = {child.args[0].strip().strip('"'): float(child.args[1].strip().strip('"'))
                for child in library.children
                if child.id == "voltage_map" and len(child.args) > 1}
    for condition in (c for c in library.children if c.id == "operating_conditions"):
        for rail in (r for r in condition.children if r.id == "power_rail" and len(r.args) > 1):
            supplies.setdefault(rail.args[0].strip().strip('"'), float(rail.args[1].strip().strip('"')))
    for cell in cells.values():  # supply pins declared as ordinary pins are rails, not inputs
        for name, pin in cell["pins"].items():
            if name in supplies:
                pin["direction"] = "supply"
    return {"path": str(path), "cells": cells, "voltage": float(top.get("nom_voltage", 0)),
            "supplies": supplies,
            "temperature": float(top["nom_temperature"]) if "nom_temperature" in top else None,
            "levels": levels, "time_s": time, "cap_f": cap,
            "slew": {"lower": lower, "upper": upper,
                     "derate": float(top.get("slew_derate_from_library", 1))}}


def _interpolate(xs, ys, x):
    if len(xs) == 1:
        return ys[0]
    i = max(0, min(len(xs) - 2, next((k for k in range(len(xs) - 1) if x <= xs[k + 1]), len(xs) - 2)))
    x0, x1 = xs[i], xs[i + 1]
    return ys[i] + (ys[i + 1] - ys[i]) * (x - x0) / (x1 - x0)


def holding_ohm(lib, pin, state):
    """Largest delay-versus-load slope at the smallest input transition / ln 2, in ohm."""
    key = "cell_fall" if state == "low" else "cell_rise"
    slopes = []
    for arc in pin["arcs"]:
        table = arc.get(key)
        if table and len(table["load"]) > 1:
            row = table["values"][0]
            slopes += [(row[k + 1] - row[k]) / (table["load"][k + 1] - table["load"][k])
                       for k in range(len(row) - 1)]
    if not slopes:
        return None
    return max(slopes) * lib["time_s"] / lib["cap_f"] / math.log(2)


def edge_tau_s(lib, pin, direction, load_f):
    """Time constant of the fastest exponential output edge the library states at this load."""
    key = "rise_transition" if direction == "rise" else "fall_transition"
    fastest = []
    for arc in pin["arcs"]:
        table = arc.get(key)
        if table:
            fastest.append(_interpolate(table["load"], table["values"][0], load_f / lib["cap_f"]))
    if not fastest:
        return None
    slew = lib["slew"]
    measured = max(min(fastest), 0.0) * slew["derate"] * lib["time_s"]
    return measured / math.log((1 - slew["lower"]) / (1 - slew["upper"]))


def library_margin(lib, receiver_pin, driver_pin, state):
    """VIL - VOL (low victim) or VOH - VIH (high victim) from the library's own groups."""
    inputs = lib["levels"]["input_voltage"].get(receiver_pin.get("input_voltage") or "default")
    outputs = lib["levels"]["output_voltage"].get(
        (driver_pin or {}).get("output_voltage") or "default")
    if not inputs or not outputs:
        return None
    margin = (inputs.get("vil", 0) - outputs.get("vol", 0) if state == "low"
              else outputs.get("voh", 0) - inputs.get("vih", 0))
    return margin if margin > 0 else None


# --------------------------------------------------------------- analysis
def _cell(libs, name):
    for lib in libs:
        if name in lib["cells"]:
            return lib, lib["cells"][name]
    return None, None


def held_states(pin):
    """The rails a driver can hold: a constant function holds only its own."""
    function = ((pin or {}).get("function") or "").strip().strip("()")
    return {"0": ("low",), "1": ("high",)}.get(function, HOLD_STATES)


def _plain(name):
    return (name or "").replace("\\", "")


def slew_tau_s(lib, seconds):
    """Time constant of an exponential edge with this Liberty-convention transition."""
    slew = lib["slew"]
    return seconds * slew["derate"] / math.log((1 - slew["lower"]) / (1 - slew["upper"]))


def victims(spef, libs, holding=None, slews=None):
    """Per victim and hold state: the inputs of the SI2 engine for each aggressor.
    `holding` {(cell, pin, state): ohm} from the PDK cell's DC output characteristic wins over
    the Liberty delay slope; `slews` {instance/pin: (min rise s, min fall s)} from OpenSTA set
    each aggressor's edge, else the library's fastest transition. A coupled net driven by a
    constant (tie) cell cannot switch and is not an aggressor."""
    nets = spef["nets"]
    divider = spef.get("divider", ":")
    out = []
    for net, entry in nets.items():
        if not entry["coupling_f"]:
            continue
        sinks = []
        pin_cap = 0.0
        for sink in entry["sinks"]:
            lib, cell = _cell(libs, sink["cell"])
            pin = cell["pins"].get(sink["pin"]) if cell else None
            pin_cap += pin["capacitance_f"] if pin else 0.0
            sinks.append({**sink, "known": pin is not None})
        driver = entry["driver"] or {}
        dlib, dcell = _cell(libs, driver.get("cell"))
        dpin = dcell["pins"].get(driver.get("pin")) if dcell else None
        total = entry["ground_f"] + pin_cap + sum(entry["coupling_f"].values())
        for state in held_states(dpin):
            key = (driver.get("cell"), driver.get("pin"), state)
            if holding and key in holding:
                ohm, basis = holding[key], HOLDING_LABEL
            else:
                ohm = holding_ohm(dlib, dpin, state) if dpin else None
                basis = "liberty" if ohm is not None else "divider (no driver arc)"
            aggressors, static = [], []
            for other, cc in sorted(entry["coupling_f"].items()):
                odrv = (nets.get(other) or {}).get("driver") or {}
                alib, acell = _cell(libs, odrv.get("cell"))
                apin = acell["pins"].get(odrv.get("pin")) if acell else None
                if apin is not None and held_states(apin) != HOLD_STATES:
                    static.append(other)
                    continue
                edge = "rise" if state == "low" else "fall"
                measured = (slews or {}).get(_plain(f"{odrv.get('inst')}/{odrv.get('pin')}"))
                tau, basis_edge = None, "step (no driver arc)"
                if apin is not None and measured and measured[0 if edge == "rise" else 1]:
                    tau, basis_edge = slew_tau_s(alib, measured[0 if edge == "rise" else 1]), "sta"
                elif apin is not None:
                    oentry = nets.get(other)
                    aload = (oentry["ground_f"] + sum(oentry["coupling_f"].values())) if oentry else 0.0
                    tau = edge_tau_s(alib, apin, edge, aload)
                    basis_edge = "liberty" if tau is not None else basis_edge
                aggressors.append({"net": other, "cc_f": cc, "driver": odrv.get("cell"),
                                   "ramp_s": tau if tau is not None else 0.0, "ramp_basis": basis_edge,
                                   "swing_v": (alib or libs[0])["voltage"] or max(l["voltage"] for l in libs)})
            if not aggressors:
                continue
            out.append({"net": net, "state": state, "driver": driver.get("cell"),
                        "driver_inst": driver.get("inst"), "driver_pin": driver.get("pin"),
                        "holding_ohm": None if ohm is None else ohm + entry["wire_ohm"],
                        "holding_basis": basis, "static_neighbours": static,
                        "wire_ohm": entry["wire_ohm"], "ground_f": entry["ground_f"] + pin_cap
                        + sum(entry["coupling_f"][n] for n in static),
                        "total_f": total, "sinks": sinks, "aggressors": aggressors})
    return out


def engine_tcl(cases, out_path):
    """One `noise_glitch_peak` call per victim/aggressor pair; the fork prints each peak."""
    lines = []
    for i, case in enumerate(cases):
        # No holding resistance: a step aggressor gives the engine's exact capacitive divider.
        divider = case["holding_ohm"] is None
        ohm = 1.0 if divider else case["holding_ohm"]
        for k, agg in enumerate(case["aggressors"]):
            swing = agg["swing_v"] if case["state"] == "low" else -agg["swing_v"]
            ramp = 0.0 if divider else agg["ramp_s"]
            lines.append(
                f'puts "GLITCH {i} {k} [sta::noise_glitch_peak -victim_holding_resistance {ohm:.9g} '
                f'-victim_ground_cap {case["total_f"] - agg["cc_f"]:.9g} -coupling_cap {agg["cc_f"]:.9g} '
                f'-aggressor_swing {swing:.9g} -aggressor_ramp {ramp:.9g}]"')
    Path(out_path).write_text("\n".join(lines) + "\nexit\n")


def collect(cases, stdout):
    peaks = {}
    for i, k, value in re.findall(r"^GLITCH (\d+) (\d+) (\S+)$", stdout, re.M):
        peaks[(int(i), int(k))] = float(value)
    for i, case in enumerate(cases):
        missing = [k for k in range(len(case["aggressors"])) if (i, k) not in peaks]
        if missing:
            raise RuntimeError(f"noise_glitch_peak printed no value for {case['net']} aggressors {missing}")
        for k, agg in enumerate(case["aggressors"]):
            agg["peak_v"] = abs(peaks[(i, k)])
        case["peak_v"] = sum(agg["peak_v"] for agg in case["aggressors"])
    return cases


def state_changing(cell, pin_name):
    """A clock, enable, clear or preset input of the cell's ff/latch: a glitch there changes state."""
    pattern = re.compile(rf"(?<![\w\[\].]){re.escape(pin_name)}(?![\w\[\].])")
    return any(pattern.search(group.get(key, "")) for group in cell["state"].values()
               if isinstance(group, dict) for key in ("clocked_on", "enable", "clear", "preset"))


def judge(cases, libs, margins=None):
    """Attach the receiver margin: the library's own groups, else `margins` (a convention
    source keyed by (cell, pin, state)), else none (observed)."""
    for case in cases:
        dlib, dcell = _cell(libs, case["driver"])
        dpin = dcell["pins"].get(case["driver_pin"]) if dcell else None
        receivers = []
        for sink in case["sinks"]:
            lib, cell = _cell(libs, sink["cell"])
            pin = cell["pins"].get(sink["pin"]) if cell else None
            margin, basis = (library_margin(lib, pin, dpin, case["state"]), "liberty") if pin else (None, None)
            if margin is None and margins is not None:
                found = margins.get((sink["cell"], sink["pin"], case["state"]))
                if found is not None:
                    margin, basis = found, CONVENTION_LABEL
            sequential = bool(pin and (pin["clock"] or state_changing(cell, sink["pin"])))
            receivers.append({"cell": sink["cell"], "inst": sink["inst"], "pin": sink["pin"], "margin_v": margin,
                              "margin_basis": basis, "state_changing_input": sequential})
        judged = [r for r in receivers if r["margin_v"] is not None]
        case["receivers"] = receivers
        if judged:
            weakest = min(judged, key=lambda r: r["margin_v"])
            case["margin_v"], case["margin_basis"] = weakest["margin_v"], weakest["margin_basis"]
            # The formula is a bound: below the margin proves the victim safe; above it proves
            # nothing until the victim is simulated (resolve()).
            reach = (HOLD_DEVIATION * max(lib["voltage"] for lib in libs)
                     if case["holding_basis"] == HOLDING_LABEL else math.inf)
            if case["peak_v"] <= weakest["margin_v"] and case["peak_v"] <= reach:
                case["verdict"], case["verdict_basis"] = "PASS", "bound below margin"
            else:
                case["verdict"], case["verdict_basis"] = "NOT_MEASURED", "bound above margin; not simulated"
        else:
            case["margin_v"], case["margin_basis"], case["verdict"] = None, None, "OBSERVED"
    return cases


def summary(cases, voltage):
    ranked = sorted(cases, key=lambda c: c["peak_v"], reverse=True)
    failures = [c for c in ranked if c["verdict"] == "FAIL"]
    sequential = [c for c in failures if any(r["state_changing_input"] for r in c["receivers"])]
    simulated = [c for c in cases if c.get("simulation", {}).get("simulated_v") is not None]
    worst = max(simulated, key=lambda c: c["simulation"]["receiver_max_v"] - c["margin_v"], default=None)
    return {"victims": len({c["net"] for c in cases}), "cases": len(cases),
            "judged": sum(c["verdict"] != "OBSERVED" for c in cases),
            "observed": sum(c["verdict"] == "OBSERVED" for c in cases),
            "safe_by_bound": sum(c.get("verdict_basis") == "bound below margin" for c in cases),
            "simulated": len(simulated),
            "not_measured": sum(c["verdict"] == "NOT_MEASURED" for c in cases),
            "worst_simulated": None if worst is None else {
                "net": worst["net"], "state": worst["state"], "bound_v": worst["peak_v"],
                "simulated_receiver_v": worst["simulation"]["receiver_max_v"], "margin_v": worst["margin_v"],
                "margin_basis": worst["margin_basis"], "verdict": worst["verdict"]},
            "violations": len(failures),
            "state_changing_violations": len(sequential),
            "peak_max_v": ranked[0]["peak_v"] if ranked else 0.0,
            "peak_max_ratio": (ranked[0]["peak_v"] / voltage) if ranked and voltage else None,
            "worst": [_brief(c) for c in ranked[:20]],
            "violation_list": [_brief(c) for c in sequential + [c for c in failures if c not in sequential]]}


def _brief(case):
    return {k: case.get(k) for k in ("net", "state", "driver", "peak_v", "margin_v", "margin_basis",
                                     "verdict", "verdict_basis", "holding_ohm", "holding_basis", "wire_ohm", "total_f")} | {
        "aggressors": len(case["aggressors"]),
        "coupling_f": sum(a["cc_f"] for a in case["aggressors"])}


# ----------------------------------------------------- ngspice correlation
def evaluate(expr, values):
    """Liberty boolean function under {name: 0/1}."""
    tokens = [t for t in re.findall(r"[A-Za-z_][\w\[\]\.]*|[01]|[()!'&|+^*]", expr)]
    position = [0]

    def peek():
        return tokens[position[0]] if position[0] < len(tokens) else None

    def take():
        position[0] += 1
        return tokens[position[0] - 1]

    def primary():
        token = take()
        if token == "!":
            value = 1 - primary()
        elif token == "(":
            value = alternative()
            take()
        elif token in ("0", "1"):
            value = int(token)
        else:
            value = values[token]
        while peek() == "'":
            take()
            value = 1 - value
        return value

    def conjunction():
        value = primary()
        while peek() not in (None, ")", "|", "+", "^"):
            if peek() in ("&", "*"):
                take()
            value &= primary()
        return value

    def exclusive():
        value = conjunction()
        while peek() == "^":
            take()
            value ^= conjunction()
        return value

    def alternative():
        value = exclusive()
        while peek() in ("|", "+"):
            take()
            value |= exclusive()
        return value

    return alternative()


def drive_plan(cell, pin_name, target, *, toggle):
    """Input levels so that `pin_name` reaches `target` (and, for a toggle, starts at the
    opposite value).  Returns {"static": {pin: v}, "before": {pin: v}, "after": {pin: v},
    "clock": (pin, inactive, active) or None} or None when the cell is not modelled."""
    pin = cell["pins"][pin_name]
    inputs = sorted(p for p, a in cell["pins"].items() if a["direction"] in ("input", "inout")
                    and p != pin_name)
    if cell["state"].get("_unsupported") or len(inputs) > 8 or not pin.get("function"):
        return None
    flops = [s for k, s in cell["state"].items() if k != "_names" and isinstance(s, dict)
             and s.get("kind") == "ff"]
    if any(isinstance(s, dict) and s.get("kind") == "latch" for s in cell["state"].values()):
        return None
    names = cell["state"].get("_names", [[]])
    if not flops:
        for vector in itertools.product((0, 1), repeat=len(inputs)):
            values = dict(zip(inputs, vector))
            if evaluate(pin["function"], values) != target:
                continue
            if not toggle:
                return {"static": values, "clock": None}
            for flip in inputs:
                other = {**values, flip: 1 - values[flip]}
                if evaluate(pin["function"], other) == 1 - target:
                    return {"before": other, "after": values, "clock": None}
        return None
    flop = flops[0]
    state_names = names[0]
    clock_pins = [p for p in inputs if re.search(rf"\b{re.escape(p)}\b", flop.get("clocked_on", ""))]
    if len(clock_pins) != 1:
        return None
    clock = clock_pins[0]
    others = [p for p in inputs if p != clock]
    levels = {}
    for state in (0, 1):
        variables = {state_names[0]: state, **({state_names[1]: 1 - state} if len(state_names) > 1 else {})}
        for vector in itertools.product((0, 1), repeat=len(others)):
            values = dict(zip(others, vector))
            if any(flop.get(k) and evaluate(flop[k], {**values, clock: 0}) for k in ("clear", "preset")):
                continue
            if evaluate(flop["next_state"], {**values, clock: 0}) == state:
                levels.setdefault(state, values)
                break
    edge = [(v, w) for v in (0, 1) for w in (0, 1)
            if evaluate(flop["clocked_on"], {clock: v}) == 0 and evaluate(flop["clocked_on"], {clock: w}) == 1]
    state_for = {s: s for s in (0, 1)}
    wanted = [s for s in (0, 1) if evaluate(pin["function"], {state_names[0]: s,
                                                              **({state_names[1]: 1 - s} if len(state_names) > 1 else {})}) == target]
    if not edge or not wanted or any(s not in levels for s in (0, 1)):
        return None
    final = state_for[wanted[0]]
    return {"before": levels[1 - final], "after": levels[final], "clock": (clock, *edge[0]),
            "sequential": True}


def stimulus_edge_s(libs):
    """The smallest input transition the libraries characterize: the stimulus edge."""
    return min((table["slew"][0] * lib["time_s"] for lib in libs for cell in lib["cells"].values()
                for pin in cell["pins"].values() for arc in pin["arcs"]
                for table in (arc.get("rise_transition"),) if table and table["slew"][0] > 0),
               default=2e-11)


#: The PDK's intended model binning: ngspice selects a bin by per-finger width only with
#: wnflag=1 (HSPICE/Spectre do so by default); without it a multi-finger IO-cell device
#: (e.g. w=120u nf=2) falls outside every bin and the deck fails.
BINNING = ".option wnflag=1"


def _node(name):
    return "n_" + re.sub(r"[^A-Za-z0-9_]", "_", name)


def deck(case, spef, libs, cells_path, models_path, power, ground, ports, *, t_switch, shifts,
         slews=None):
    """A transient deck: real cells for the victim driver, its receivers and every aggressor
    driver; full SPEF RC and coupling of the victim and its aggressors."""
    nets = spef["nets"]
    lines = [f"* glitch correlation: victim {case['net']} held {case['state']}",
             f".include {models_path}", f".include {cells_path}", BINNING]
    vdd = max(lib["voltage"] for lib in libs)
    lines += [f"VSUP vdd 0 {vdd}", ".option method=gear"]
    involved = [case["net"]] + [a["net"] for a in case["aggressors"]]
    target_low = case["state"] == "low"
    edge = stimulus_edge_s(libs)
    sources = 0

    def source(node, value_before, value_after, at, ramp=None):
        nonlocal sources
        sources += 1
        ramp = ramp or edge
        v0, v1 = value_before * vdd, value_after * vdd
        if v0 == v1 or at is None:
            return f"VS{sources} {node} 0 {v1}"
        return f"VS{sources} {node} 0 PWL(0 {v0} {at:.9g} {v0} {at + ramp:.9g} {v1})"

    def input_ramp(lib, inst, port):
        """The input edge OpenSTA reports for this pin (its fastest), as a full-swing ramp."""
        measured = (slews or {}).get(_plain(f"{inst}/{port}")) if inst else None
        values = [v for v in (measured or ()) if v]
        if not values:
            return edge
        slew = lib["slew"]
        return min(values) * slew["derate"] / (slew["upper"] - slew["lower"])

    def instance(name, cell_name, connections, plan, at, inst=None):
        lib, cell = _cell(libs, cell_name)
        port_order = ports[cell_name.lower()]
        nodes = []
        for port in port_order:
            ramp = input_ramp(lib, inst, port)
            if port == power:
                nodes.append("vdd")
            elif port == ground:
                nodes.append("0")
            elif port in connections:
                nodes.append(connections[port])
            else:
                nodes.append(f"{name}_{port}")
                if plan is None:
                    if cell["pins"].get(port, {}).get("direction") == "input":
                        lines.append(source(f"{name}_{port}", 0, 0, None))
                    continue
                if plan.get("clock") and port == plan["clock"][0]:
                    _, inactive, active = plan["clock"]
                    lines.append(f"VS_{name}_{port} {name}_{port} 0 PWL(0 {inactive * vdd} 0.5n {inactive * vdd} "
                                 f"{0.5e-9 + edge:.9g} {active * vdd} 1.5n {active * vdd} {1.5e-9 + edge:.9g} {inactive * vdd} "
                                 f"{at:.9g} {inactive * vdd} {at + ramp:.9g} {active * vdd})" if at is not None else
                                 f"VS_{name}_{port} {name}_{port} 0 PWL(0 {inactive * vdd} 0.5n {inactive * vdd} "
                                 f"{0.5e-9 + edge:.9g} {active * vdd})")
                elif "static" in plan:
                    lines.append(source(f"{name}_{port}", 0, plan["static"].get(port, 0), None))
                elif port in plan.get("before", {}):
                    switch = 1.8e-9 if plan.get("sequential") else at
                    lines.append(source(f"{name}_{port}", plan["before"][port], plan["after"][port], switch,
                                        None if plan.get("sequential") else ramp))
        lines.append(f"X{name} {' '.join(nodes)} {cell_name}")

    for net in involved:
        entry = nets.get(net)
        if entry is None:
            continue
        for i, (a, b, ohm) in enumerate(entry["res"]):
            lines.append(f"R_{_node(net)}_{i} {_node(a)} {_node(b)} {max(ohm, 1e-3):.9g}")
        for i, (node, cap) in enumerate(entry["caps"]):
            lines.append(f"C_{_node(net)}_{i} {_node(node)} 0 {cap:.9g}")
    seen = set()
    for net in involved:
        for a, b, cap in (nets.get(net) or {}).get("coupling", []):
            key = tuple(sorted((a, b)))
            if key in seen:
                continue
            seen.add(key)
            other = spef["node_net"].get(b if spef["node_net"].get(a) == net else a)
            both = other in involved
            na, nb = _node(a), _node(b)
            if both:
                lines.append(f"CC_{len(seen)} {na} {nb} {cap:.9g}")
            else:
                inside = na if spef["node_net"].get(a) in involved else nb
                lines.append(f"CC_{len(seen)} {inside} 0 {cap:.9g}")
    # victim driver held at its rail
    victim = nets[case["net"]]
    drv = victim["driver"]
    lib, cell = _cell(libs, drv["cell"])
    plan = drive_plan(cell, drv["pin"], 0 if target_low else 1, toggle=False)
    if plan is not None and plan.get("sequential"):
        plan = {**plan, "before": plan["after"]}
    instance("vdrv", drv["cell"], {drv["pin"]: _node(drv["node"])}, plan, None)
    for k, sink in enumerate(victim["sinks"]):
        instance(f"vrcv{k}", sink["cell"], {sink["pin"]: _node(sink["node"])}, None, None)
    for k, agg in enumerate(case["aggressors"]):
        entry = nets[agg["net"]]
        adrv = entry["driver"]
        alib, acell = _cell(libs, adrv["cell"])
        aplan = drive_plan(acell, adrv["pin"], 1 if target_low else 0, toggle=True)
        instance(f"adrv{k}", adrv["cell"], {adrv["pin"]: _node(adrv["node"])}, aplan,
                 t_switch - shifts.get(agg["net"], 0.0), adrv.get("inst"))
        for j, sink in enumerate(entry["sinks"]):
            slib, scell = _cell(libs, sink["cell"])
            pin = scell["pins"].get(sink["pin"]) if scell else None
            if pin:
                lines.append(f"CP_a{k}_{j} {_node(sink['node'])} 0 {pin['capacitance_f']:.9g}")
    watch = sorted({_node(n) for n in [drv["node"], *(s["node"] for s in victim["sinks"]),
                                       *(n for n, _ in victim["caps"])]})
    drivers = [_node(nets[a["net"]]["driver"]["node"]) for a in case["aggressors"]]
    return "\n".join(lines), watch, drivers


def subckt_names(paths):
    """Lower-case subcircuit names defined in the given SPICE files."""
    names = set()
    for path in paths:
        names.update(m.lower() for m in re.findall(r"^\s*\.subckt\s+(\S+)", Path(path).read_text(errors="replace"),
                                                   re.M | re.I))
    return names


def core_case(case, names):
    """The victim's driver and every receiver are cells of `names` (the core-logic scope)."""
    return all(cell and cell.lower() in names
               for cell in [case["driver"], *(s["cell"] for s in case["sinks"])])


def simulatable(case, spef, libs, ports=None):
    """Every cell of the deck has a drive plan and, when `ports` is given, a PDK subcircuit."""
    nets = spef["nets"]
    victim = nets[case["net"]]
    if not victim["driver"] or not victim["driver"].get("cell"):
        return False
    groups = [(victim["driver"], 0 if case["state"] == "low" else 1, False)]
    groups += [(nets[a["net"]]["driver"] if a["net"] in nets else None, 1 if case["state"] == "low" else 0, True)
               for a in case["aggressors"]]
    for driver, target, toggle in groups:
        if not driver or not driver.get("cell"):
            return False
        _, cell = _cell(libs, driver["cell"])
        if cell is None or drive_plan(cell, driver["pin"], target, toggle=toggle) is None:
            return False
        if ports is not None and driver["cell"].lower() not in ports:
            return False
    return all(_cell(libs, s["cell"])[1] is not None and (ports is None or s["cell"].lower() in ports)
               for s in victim["sinks"])


def choose_samples(cases, spef, libs, count, ports=None):
    """The `count` largest bumps, plus the weakest-driver and the longest-wire victims."""
    usable = [c for c in cases if c["holding_basis"] in ("liberty", HOLDING_LABEL) and c["peak_v"] > 0
              and all(a["ramp_basis"] in ("liberty", "sta") for a in c["aggressors"])
              and simulatable(c, spef, libs, ports)]
    picks, reasons = [], {}
    for case in sorted(usable, key=lambda c: c["peak_v"], reverse=True)[:count]:
        picks.append(case)
        reasons[id(case)] = "largest bump"
    ties = [c for c in usable if c["holding_basis"] == HOLDING_LABEL]
    for pool, key, reason in ((usable, lambda c: c["holding_ohm"] - c["wire_ohm"], "weakest driver"),
                              (ties, lambda c: c["peak_v"], "tie driver"),
                              (usable, lambda c: c["wire_ohm"], "longest wire")):
        if pool:
            best = max(pool, key=key)
            if id(best) not in reasons:
                picks.append(best)
            reasons[id(best)] = reasons.get(id(best), "") and reasons[id(best)] + ", " + reason or reason
    return [(case, reasons[id(case)]) for case in picks]


def resolve(pending, seconds, simulate, workers=1):
    """Tier 2: victims whose bound exceeds the margin are simulated, largest bound/margin first,
    on `workers` parallel decks until `seconds` of wall time have passed; the simulated bump at
    each receiver decides against that receiver's margin. A victim not reached, or without a
    deck, stays NOT_MEASURED."""
    import time
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    ordered = sorted(pending, key=lambda item: item[0]["peak_v"] / item[0]["margin_v"], reverse=True)
    deadline = time.monotonic() + seconds
    queue = list(ordered)
    timings = []

    def one(item):
        started = time.monotonic()
        result = simulate(*item)
        return item, result, time.monotonic() - started

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        running = set()
        while queue or running:
            while queue and len(running) < max(1, workers) and time.monotonic() < deadline:
                running.add(pool.submit(one, queue.pop(0)))
            if not running:
                break
            done, running = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                (case, _), result, spent = future.result()
                timings.append(spent)
                _decide(case, result)
    for case, _ in queue:
        case["verdict_basis"] = "bound above margin; not reached within the run's simulation wall time"
    return {"pending": len(ordered), "simulated_decks": len(timings), "not_reached": len(queue),
            "workers": max(1, workers), "wall_budget_s": seconds,
            "deck_seconds_mean": sum(timings) / len(timings) if timings else None,
            "deck_seconds_max": max(timings, default=None)}


def _decide(case, result):
    case["simulation"] = result
    if result.get("receiver_max_v") is None:
        case["verdict_basis"] = f"bound above margin; not simulated: {result.get('error', 'no receiver measured')}"
        return
    failing = [r for r in case["receivers"] if r["margin_v"] is not None
               and result["receivers_v"].get(f"{_sink_inst(case, r)}/{r['pin']}", 0.0) > r["margin_v"]]
    case["verdict"] = "FAIL" if failing else "PASS"
    case["verdict_basis"] = "simulated bump against the receiver margin"
    case["failing_receivers"] = [{"cell": r["cell"], "pin": r["pin"], "margin_v": r["margin_v"],
                                  "state_changing_input": r["state_changing_input"]} for r in failing]


def _sink_inst(case, receiver):
    return receiver.get("inst", "")


def read_wrdata(path, columns):
    rows = []
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        try:
            numbers = [float(x) for x in parts]
        except ValueError:
            continue
        if len(numbers) >= 2 * len(columns):
            rows.append((numbers[0], numbers[1::2][:len(columns)]))
    return rows


def simulate_case(case, spef, libs, cells_path, models_path, power, ground, ports, directory, run, cwd,
                  slews=None):
    """Two passes: the first finds each aggressor driver's 50 % output time, the second aligns
    every aggressor edge to the same instant (the formula's assumption), then the peak
    deviation of every victim node from its settled value is measured."""
    directory.mkdir(parents=True, exist_ok=True)
    t_switch, stop = 6e-9, 20e-9
    vdd = max(lib["voltage"] for lib in libs)
    shifts = {}
    measured = None
    for attempt in ("probe", "aligned"):
        text, watch, drivers = deck(case, spef, libs, cells_path, models_path, power, ground, ports,
                                    t_switch=t_switch, shifts=shifts, slews=slews)
        columns = watch + drivers
        wave = directory / f"{attempt}.txt"
        body = text + "\n.control\nset wr_singlescale\nset numdgt=7\n" \
            f"tran 2p {stop:.9g}\nwrdata {wave} " + " ".join(f"v({c})" for c in columns) + "\n.endc\n.end\n"
        deck_path = directory / f"{attempt}.sp"
        deck_path.write_text(body)
        process = run(["ngspice", "-b", deck_path], cwd)
        if process is None or process.returncode or not wave.is_file():
            # ngspice's own convergence aids, then one retry of the same circuit.
            wave.unlink(missing_ok=True)
            deck_path = directory / f"{attempt}_retry.sp"
            deck_path.write_text(body.replace(".option method=gear",
                                              ".option method=gear reltol=0.003 itl4=500 gminsteps=20"))
            process = run(["ngspice", "-b", deck_path], cwd)
        if process is None or process.returncode or not wave.is_file():
            tail = " ".join(((process.stdout or "") + (process.stderr or "")).split()[-40:]) if process else ""
            return {"error": f"ngspice {attempt} did not complete: {tail}"}
        rows = []
        for line in wave.read_text().splitlines():
            try:
                numbers = [float(x) for x in line.split()]
            except ValueError:
                continue
            if len(numbers) == len(columns) + 1:
                rows.append((numbers[0], numbers[1:]))
        if not rows:
            return {"error": f"ngspice {attempt} wrote no waveform"}
        crossing = {}
        for k, agg in enumerate(case["aggressors"]):
            series = [(t, v[len(watch) + k]) for t, v in rows]
            hit = next((t for (t0, a), (t, b) in zip(series, series[1:])
                        if t > t_switch - 3e-9 and (a - vdd / 2) * (b - vdd / 2) <= 0 and a != b), None)
            if hit is not None:
                crossing[agg["net"]] = hit
        if attempt == "probe":
            if len(crossing) != len(case["aggressors"]):
                return {"error": "an aggressor driver did not switch in the probe pass",
                        "switched": len(crossing), "aggressors": len(case["aggressors"])}
            target = max(crossing.values())
            shifts = {net: crossing[net] - target for net in crossing}
            continue
        settled = [v for t, v in rows if t <= t_switch - 0.5e-9]
        if not settled:
            return {"error": "no settled window"}
        base = settled[-1][:len(watch)]
        peaks = [0.0] * len(watch)
        for t, values in rows:
            if t < t_switch - 1e-9:
                continue
            peaks = [max(peaks[i], abs(values[i] - base[i])) for i in range(len(watch))]
        spread = (max(crossing.values()) - min(crossing.values())) if crossing else None
        victim = spef["nets"][case["net"]]
        receivers = {f"{s['inst']}/{s['pin']}": peaks[watch.index(_node(s["node"]))]
                     for s in victim["sinks"] if _node(s["node"]) in watch}
        measured = {"simulated_v": max(peaks), "receivers_v": receivers,
                    "receiver_max_v": max(receivers.values(), default=None),
                    "held_v": max(base) if case["state"] == "high" else min(base),
                    "aggressor_edge_spread_s": spread}
    return measured


# ------------------------------------- PDK cell DC characteristics (convention)
CONVENTION_LABEL = "noise margin from the PDK cell's DC transfer curve (convention)"
HOLDING_LABEL = "holding resistance from the PDK cell's DC output characteristic"


def cell_devices(text, power, ground):
    """{subckt: (ports, [(drain, gate, source, kind)])}; kind from the bulk tie (folded rails)."""
    out, current = {}, None
    statement = []
    for raw in text.splitlines() + [""]:
        if raw.startswith("+") and statement:
            statement[-1] += " " + raw[1:]
            continue
        statement.append(raw)
    for line in statement:
        tokens = line.split()
        if not tokens:
            continue
        head = tokens[0].lower()
        if head == ".subckt":
            current = tokens[1].lower()
            out[current] = ([t for t in tokens[2:] if "=" not in t], [])
        elif head == ".ends":
            current = None
        elif current and head[:1] in "xm":
            nodes = [t for t in tokens[1:] if "=" not in t]
            if len(nodes) == 5 and nodes[3] in (power, ground):
                kind = "p" if nodes[3] == power else "n"
                out[current][1].append((nodes[0], nodes[1], nodes[2], kind))
    return out


def stage_nodes(devices, pin, power, ground):
    """Static CMOS nodes switched directly by `pin`: a channel of a pin-gated device whose
    other terminal is a rail or a single-type stack node, on a node both device types touch."""
    touching = {}
    for drain, _, source, kind in devices:
        for node in (drain, source):
            touching.setdefault(node, set()).add(kind)
    rails = {power, ground}
    found = set()

    def stack_outputs(start, kind):
        """Static nodes reached from a single-type stack node through same-type channels."""
        seen, pending, reached = {start}, [start], set()
        while pending:
            node = pending.pop()
            for d, _, s_, k in devices:
                if k != kind or node not in (d, s_):
                    continue
                other = s_ if node == d else d
                if other in rails or other in seen:
                    continue
                seen.add(other)
                if touching.get(other) == {"n", "p"}:
                    reached.add(other)
                elif touching.get(other) == {kind}:
                    pending.append(other)
        return reached

    for drain, gate, source, kind in devices:
        if gate != pin:
            continue
        for node, other in ((drain, source), (source, drain)):
            if node in rails or not (other in rails or len(touching.get(other, ())) == 1):
                continue
            if touching.get(node) == {"n", "p"}:
                found.add(node)
            elif touching.get(node) == {kind}:
                found |= stack_outputs(node, kind)
    return sorted(found)


def unity_gain_points(xs, ys, vdd):
    """(VIL, VIH) of a full-swing transfer curve: the outermost inputs where |gain| = 1."""
    if len(xs) < 5 or abs(ys[0] - ys[-1]) < 0.8 * vdd:
        return None
    gains = [(ys[i + 1] - ys[i - 1]) / (xs[i + 1] - xs[i - 1]) for i in range(1, len(xs) - 1)]
    steep = [i for i, gain in enumerate(gains, 1) if abs(gain) >= 1]
    if not steep:
        return None
    return xs[steep[0]], xs[steep[-1]]


def characterize(libs, cells_path, models_path, devices, receivers, drivers, power, ground,
                 directory, run, cwd, *, points=400, vector_limit=256):
    """One ngspice deck: DC transfer curves of every receiver pin (all other-input vectors) and
    the DC output characteristic of every driver without a timing arc."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    vdd = max(lib["voltage"] for lib in libs)
    lines = [f"* PDK cell DC characteristics", f".include {models_path}", f".include {cells_path}", BINNING,
             f"VSUP vdd 0 {vdd}", "VIN vin 0 0"]
    probes, curves, holds = [], [], []
    for cell_name, pin in sorted(receivers):
        entry = devices.get(cell_name.lower())
        _, cell = _cell(libs, cell_name)
        if not entry or not cell:
            continue
        ports, devs = entry
        nodes = stage_nodes(devs, pin, power, ground)
        others = [p for p in ports if p not in (power, ground, pin)
                  and (cell["pins"].get(p) or {}).get("direction") == "input"]
        if not nodes or 2 ** len(others) > vector_limit:
            continue
        for vector in itertools.product((0, 1), repeat=len(others)):
            name = f"xr{len(curves)}"
            tie = dict(zip(others, vector))
            mapped = []
            for port in ports:
                if port == power:
                    mapped.append("vdd")
                elif port == ground:
                    mapped.append("0")
                elif port == pin:
                    mapped.append("vin")
                elif port in tie:
                    mapped.append("vdd" if tie[port] else "0")
                else:
                    mapped.append(f"{name}_{port}")
            lines.append(f"{name} {' '.join(mapped)} {cell_name}")
            for node in nodes:
                external = mapped[ports.index(node)] if node in ports else f"{name}.{node}"
                probes.append(external)
                curves.append((cell_name, pin, len(probes) - 1, node, tie))
    try:
        holding, held = hold_resistance(libs, cells_path, models_path, devices, drivers, power, ground,
                                        directory, run, cwd)
    except RuntimeError as exc:
        holding, held = {}, {"error": repr(exc)}
    if not curves:
        return {}, holding, {"curves": 0, "holding": held}
    wave = directory / "dc.txt"
    vectors = [f"v({p})" for p in probes]
    deck = directory / "dc.sp"
    deck.write_text("\n".join(lines) + "\n.control\nset wr_singlescale\nset numdgt=7\n"
                    f"dc VIN 0 {vdd} {vdd / points:.9g}\n"
                    f"wrdata {wave} " + " ".join(vectors) + "\n.endc\n.end\n")
    process = run(["ngspice", "-b", deck], cwd)
    if process is None or process.returncode or not wave.is_file():
        raise RuntimeError("ngspice DC characterization did not complete")
    rows = []
    for line in wave.read_text().splitlines():
        try:
            numbers = [float(x) for x in line.split()]
        except ValueError:
            continue
        if len(numbers) == len(vectors) + 1:
            rows.append(numbers)
    if not rows:
        raise RuntimeError("ngspice DC characterization wrote no data")
    xs = [r[0] for r in rows]
    margins, detail = {}, {"curves": len(curves), "valid": 0, "pins": {}}
    for cell_name, pin, column, node, tie in curves:
        points_ = unity_gain_points(xs, [r[column + 1] for r in rows], vdd)
        key = f"{cell_name}/{pin}"
        record = detail["pins"].setdefault(key, {"vil": None, "vih": None, "curves": 0, "nodes": set()})
        record["curves"] += 1
        if points_ is None:
            continue
        detail["valid"] += 1
        record["nodes"].add(node)
        vil, vih = points_
        record["vil"] = vil if record["vil"] is None else min(record["vil"], vil)
        record["vih"] = vih if record["vih"] is None else max(record["vih"], vih)
    for key, record in detail["pins"].items():
        record["nodes"] = sorted(record["nodes"])
        cell_name, pin = key.rsplit("/", 1)
        if record["vil"] is not None:
            margins[(cell_name, pin, "low")] = record["vil"]
            margins[(cell_name, pin, "high")] = vdd - record["vih"]
    detail["holding"] = held
    return margins, holding, detail


def hold_plans(cell, pin_name, target, limit=64):
    """Every input level set that holds `pin_name` at `target` (a flop: its loading plan)."""
    plan = drive_plan(cell, pin_name, target, toggle=False)
    if plan is None or plan.get("sequential"):
        return [] if plan is None else [{**plan, "before": plan["after"]}]
    pin = cell["pins"][pin_name]
    inputs = sorted(p for p, a in cell["pins"].items() if a["direction"] in ("input", "inout"))
    plans = []
    for vector in itertools.product((0, 1), repeat=len(inputs)):
        values = dict(zip(inputs, vector))
        if evaluate(pin["function"], values) == target:
            plans.append({"static": values, "clock": None})
        if len(plans) >= limit:
            break
    return plans


def hold_resistance(libs, cells_path, models_path, devices, drivers, power, ground, directory, run,
                    cwd, *, fraction=HOLD_DEVIATION):
    """Chord resistance of each driver holding its rail with its output forced `fraction` x VDD
    away from it, in every input set that holds that rail; the largest one is kept. A current
    that does not pull back toward the rail (the forced output changed the cell's state)
    leaves that set unmeasured."""
    directory = Path(directory)
    vdd = max(lib["voltage"] for lib in libs)
    level = fraction * vdd
    edge = stimulus_edge_s(libs)
    lines = ["* PDK cell holding resistance", f".include {models_path}", f".include {cells_path}", BINNING,
             f"VSUP vdd 0 {vdd}"]
    probes = []
    for cell_name, pin, state in sorted(drivers):
        entry = devices.get(cell_name.lower())
        _, cell = _cell(libs, cell_name)
        if not entry or not cell or pin not in cell["pins"]:
            continue
        ports, _ = entry
        for plan in hold_plans(cell, pin, 0 if state == "low" else 1):
            name = f"xh{len(probes)}"
            mapped = []
            for port in ports:
                if port == power:
                    mapped.append("vdd")
                elif port == ground:
                    mapped.append("0")
                else:
                    mapped.append(f"{name}_{port}")
                    if port == pin:
                        continue
                    if plan.get("clock") and port == plan["clock"][0]:
                        _, inactive, active = plan["clock"]
                        lines.append(f"V{name}_{port} {name}_{port} 0 PWL(0 {inactive * vdd} 0.5n {inactive * vdd} "
                                     f"{0.5e-9 + edge:.9g} {active * vdd})")
                    else:
                        values = plan.get("static") or plan.get("before") or {}
                        if port in values:
                            lines.append(f"V{name}_{port} {name}_{port} 0 {values[port] * vdd}")
            lines.append(f"{name} {' '.join(mapped)} {cell_name}")
            forced = level if state == "low" else vdd - level
            lines.append(f"VF{name} {name}_{pin} 0 {forced}")
            probes.append((cell_name, pin, state, f"vf{name}"))
    if not probes:
        return {}, {}
    wave = directory / "hold.txt"
    deck = directory / "hold.sp"
    deck.write_text("\n".join(lines) + "\n.control\nset wr_singlescale\nset numdgt=7\n"
                    "tran 10p 3n\nwrdata " + str(wave) + " "
                    + " ".join(f"i({p[3]})" for p in probes) + "\n.endc\n.end\n")
    process = run(["ngspice", "-b", deck], cwd)
    if process is None or process.returncode or not wave.is_file():
        raise RuntimeError("ngspice holding characterization did not complete")
    last = None
    for line in wave.read_text().splitlines():
        try:
            numbers = [float(x) for x in line.split()]
        except ValueError:
            continue
        if len(numbers) == len(probes) + 1:
            last = numbers
    if last is None:
        raise RuntimeError("ngspice holding characterization wrote no data")
    holding, detail = {}, {}
    for k, (cell_name, pin, state, _) in enumerate(probes):
        current = last[k + 1]
        # ngspice reports a source's current flowing into its + node: the cell sinks it when
        # holding low (source current negative) and sources it when holding high (positive).
        pulls_back = current < 0 if state == "low" else current > 0
        key = (cell_name, pin, state)
        record = detail.setdefault(f"{cell_name}/{pin}/{state}", {"sets": 0, "valid": 0, "ohm": None})
        record["sets"] += 1
        if not pulls_back or current == 0:
            continue
        record["valid"] += 1
        ohm = level / abs(current)
        holding[key] = max(holding.get(key, 0.0), ohm)
        record["ohm"] = holding[key]
    for key, record in detail.items():
        if record["valid"] != record["sets"]:
            cell_name, pin, state = key.rsplit("/", 2)
            holding.pop((cell_name, pin, state), None)
            record["ohm"] = None
    return holding, {"level_v": level, "drivers": detail}


# ------------------------------------------------------------- orchestration
def needs(spef, libs):
    """Receiver pins whose library states no margin, and every victim driver's held state."""
    receivers, drivers = set(), set()
    for case in victims(spef, libs):
        dlib, dcell = _cell(libs, case["driver"])
        dpin = dcell["pins"].get(case["driver_pin"]) if dcell else None
        if dpin is not None:
            drivers.add((case["driver"], case["driver_pin"], case["state"]))
        for sink in case["sinks"]:
            lib, cell = _cell(libs, sink["cell"])
            pin = cell["pins"].get(sink["pin"]) if cell else None
            if pin is not None and library_margin(lib, pin, dpin, case["state"]) is None:
                receivers.add((sink["cell"], sink["pin"]))
    return receivers, drivers


def sta_slews(lib_paths, netlist, sdc, spef_path, top, time_s, run, directory):
    """{instance/pin: (fastest rise s, fastest fall s)} as OpenSTA reports them for this corner."""
    directory = Path(directory)
    tcl = directory / "glitch_slews.tcl"
    lines = [f"read_liberty {{{path}}}" for path in lib_paths]
    lines += [f"read_verilog {{{netlist}}}", f"link_design {top}"]
    if sdc:
        lines.append(f"read_sdc {{{sdc}}}")
    lines += [f"read_spef {{{spef_path}}}",
              "foreach pin [get_pins -hierarchical *] {",
              "  if {[catch {get_property $pin slew_min_rise} rise]} {set rise NA}",
              "  if {[catch {get_property $pin slew_min_fall} fall]} {set fall NA}",
              "  puts \"SLEW [get_full_name $pin] $rise $fall\"",
              "}", "exit"]
    tcl.write_text("\n".join(lines) + "\n")
    process = run(["sta", "-no_init", "-no_splash", "-exit", tcl], directory)
    if process is None or process.returncode:
        return {}
    slews = {}
    for name, rise, fall in re.findall(r"^SLEW (\S+) (\S+) (\S+)$", process.stdout, re.M):
        try:
            values = (float(rise) * time_s, float(fall) * time_s)
        except ValueError:
            continue
        slews[_plain(name)] = tuple(v if v > 0 else None for v in values)
    return slews


def analyze_corner(spef_path, libs, run, directory, characterization=None, slews=None):
    """SI2 engine over every victim of one corner; returns (spef, cases, summary).
    `characterization(receivers, drivers)` supplies the PDK-cell DC margins and holding
    resistances (the convention) for what the library does not state."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    spef = read_spef(spef_path)
    margins = holding = None
    detail = None
    if characterization is not None:
        margins, holding, detail = characterization(*needs(spef, libs))
    cases = victims(spef, libs, holding, slews)
    tcl = directory / "glitch_engine.tcl"
    engine_tcl(cases, tcl)
    process = run(["openroad", "-no_init", "-no_splash", "-exit", tcl], directory)
    if process is None or process.returncode:
        raise RuntimeError("OpenSTA noise_glitch_peak (openroad) did not complete")
    collect(cases, process.stdout)
    judge(cases, libs, margins)
    voltage = max(lib["voltage"] for lib in libs)
    result = summary(cases, voltage)
    if detail is not None:
        result["characterization"] = detail
    result["aggressor_edges"] = {basis: sum(a["ramp_basis"] == basis for c in cases for a in c["aggressors"])
                                 for basis in ("sta", "liberty", "step (no driver arc)")}
    return spef, cases, result


def spice_views(libs, cell_sources, tech_dir, power, ground, directory):
    """Folded PDK cell subcircuits and the corner's device models (the step-30 helpers)."""
    from path_spice_tool import device_names, fold_subckts, model_file, subckt_ports
    voltages = {}
    for lib in libs:
        for name, volts in lib["supplies"].items():
            voltages.setdefault(name, volts)
    cells = fold_subckts([Path(p) for p in cell_sources], voltages, power, ground,
                         Path(directory) / "cells_folded.spice")
    text = Path(cells["path"]).read_text()
    models = model_file(Path(tech_dir), str(tech_dir), "ngspice", Path(libs[0]["path"]).name,
                        device_names(text), libs[0]["temperature"], Path(directory) / "models_ngspice.sp")
    startup = Path(directory) / ".spiceinit"
    if startup.is_file():  # decks run side by side, one simulator thread each
        startup.write_text(re.sub(r"(?im)^([ \t]*set[ \t]+num_threads[ \t]*=[ \t]*)[0-9]+", r"\g<1>1",
                                  startup.read_text()))
    return cells["path"], models["path"], {k.lower(): v for k, v in subckt_ports(text).items()}


def settle(pending, *, cell_sources, tech_dir, power, ground, folder, run, seconds, workers):
    """Tier 2 over (case, (key, spef, libs, slews)) pairs: decks on the corner's own cell
    views, `workers` side by side, within `seconds` of wall time."""
    import threading
    folder = Path(folder)
    views, lock, numbers = {}, threading.Lock(), itertools.count()

    def view(key, libs):
        with lock:
            if key not in views:
                place = folder / f"views_{len(views)}"
                try:
                    views[key] = (place, *spice_views(libs, cell_sources, tech_dir, power, ground, place))
                except Exception as exc:
                    views[key] = (None, repr(exc))
            return views[key]

    def simulate(case, context):
        key, spef, libs, slews = context
        found = view(key, libs)
        if found[0] is None:
            return {"error": found[1]}
        place, cells_path, models_path, ports = found
        if not simulatable(case, spef, libs, ports):
            return {"error": "a driver or receiver has no drive plan or PDK subcircuit"}
        return simulate_case(case, spef, libs, cells_path, models_path, power, ground, ports,
                             folder / f"deck_{next(numbers):04d}", run, place, slews)

    return resolve(pending, seconds, simulate, workers)


def characterizer(libs, cell_sources, tech_dir, power, ground, directory, run, workers=1):
    """The `characterization` callable of analyze_corner for one library corner: one deck per
    cell type, side by side; a cell whose deck fails keeps its nets on the library values."""
    from concurrent.futures import ThreadPoolExecutor

    def characterization(receivers, drivers):
        try:
            cells_path, models_path, _ = spice_views(libs, cell_sources, tech_dir, power, ground, directory)
        except Exception as exc:  # without the cell views the victims stay observed
            return {}, {}, {"error": repr(exc)}
        devices = cell_devices(Path(cells_path).read_text(), power, ground)
        names = sorted({c for c, _ in receivers} | {c for c, _, _ in drivers})

        def one(cell_name):
            try:
                return cell_name, characterize(
                    libs, cells_path, models_path, devices,
                    {r for r in receivers if r[0] == cell_name}, {d for d in drivers if d[0] == cell_name},
                    power, ground, Path(directory) / "dc" / re.sub(r"[^\w]", "_", cell_name), run, directory)
            except Exception as exc:
                return cell_name, ({}, {}, {"error": repr(exc)})

        margins, holding = {}, {}
        detail = {"curves": 0, "valid": 0, "pins": {}, "holding": {"drivers": {}}, "cell_errors": {}}
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for cell_name, (m, h, d) in pool.map(one, names):
                margins.update(m)
                holding.update(h)
                if d.get("error"):
                    detail["cell_errors"][cell_name] = d["error"]
                detail["curves"] += d.get("curves", 0)
                detail["valid"] += d.get("valid", 0)
                detail["pins"].update(d.get("pins", {}))
                held = d.get("holding") or {}
                detail["holding"]["drivers"].update(held.get("drivers", {}))
                if "level_v" in held:
                    detail["holding"]["level_v"] = held["level_v"]
        return margins, holding, detail
    return characterization


def correlate(spef, cases, libs, cell_sources, tech_dir, power, ground, directory, run, *,
              count=10, extra=(), slews=None, workers=1):
    """ngspice decks of real PDK cells and the SPEF RC for the sampled victims, `workers` side
    by side: the analytic bump must bound the simulated one on every deck."""
    from concurrent.futures import ThreadPoolExecutor
    directory = Path(directory)
    cells_path, models_path, ports = spice_views(libs, cell_sources, tech_dir, power, ground, directory)
    samples = choose_samples(cases, spef, libs, count, ports)
    chosen = {id(c) for c, _ in samples}
    for net in extra:
        for case in cases:
            if case["net"] == net and id(case) not in chosen and simulatable(case, spef, libs, ports):
                samples.append((case, "requested"))
                chosen.add(id(case))
    def deck(indexed):
        index, (case, _) = indexed
        return simulate_case(case, spef, libs, cells_path, models_path, power, ground, ports,
                             directory / f"deck_{index:02d}", run, directory, slews)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(deck, enumerate(samples)))
    rows = []
    for (case, reason), result in zip(samples, results):
        row = {"net": case["net"], "state": case["state"], "reason": reason, "driver": case["driver"],
               "aggressors": len(case["aggressors"]), "analytic_v": case["peak_v"],
               "holding_ohm": case["holding_ohm"], "wire_ohm": case["wire_ohm"], **result}
        if "simulated_v" in row:
            row["analytic_over_simulated"] = (row["analytic_v"] / row["simulated_v"]
                                              if row["simulated_v"] > 0 else None)
            row["bounds"] = row["analytic_v"] >= row["simulated_v"]
        rows.append(row)
    done = [r for r in rows if "simulated_v" in r]
    return {"decks": len(rows), "simulated": len(done),
            "bound_violations": sum(not r["bounds"] for r in done),
            "min_ratio": min((r["analytic_over_simulated"] for r in done
                              if r["analytic_over_simulated"] is not None), default=None),
            "max_ratio": max((r["analytic_over_simulated"] for r in done
                              if r["analytic_over_simulated"] is not None), default=None),
            "rows": rows}


def subprocess_runner(argv, cwd):
    import subprocess
    return subprocess.run([str(a) for a in argv], cwd=str(cwd), capture_output=True, text=True)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spef", required=True)
    parser.add_argument("--lib", action="append", required=True)
    parser.add_argument("--cell-spice", action="append", default=[])
    parser.add_argument("--tech-dir")
    parser.add_argument("--power", default="VDD")
    parser.add_argument("--ground", default="VSS")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--extra-net", action="append", default=[])
    parser.add_argument("--seconds", type=float, default=SIMULATION_SECONDS)
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--netlist")
    parser.add_argument("--sdc")
    parser.add_argument("--top")
    parser.add_argument("--pdk-margins", action="store_true",
                        help="receiver margins / holding resistance from the PDK cells (convention)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    libs = [read_liberty(path) for path in args.lib]
    slews = (sta_slews(args.lib, args.netlist, args.sdc, args.spef, args.top, libs[0]["time_s"],
                       subprocess_runner, out) if args.netlist and args.top else None)
    characterization = (characterizer(libs, args.cell_spice, args.tech_dir, args.power, args.ground,
                                      out / "pdk_dc", subprocess_runner, args.workers)
                        if args.pdk_margins and args.cell_spice and args.tech_dir else None)
    spef, cases, result = analyze_corner(args.spef, libs, subprocess_runner, out, characterization, slews)
    pending = [(c, ("corner", spef, libs, slews)) for c in cases if c["verdict"] == "NOT_MEASURED"]
    if pending and args.cell_spice and args.tech_dir:
        first = result
        tier2 = settle(pending, cell_sources=args.cell_spice, tech_dir=args.tech_dir, power=args.power,
                       ground=args.ground, folder=out / "tier2", run=subprocess_runner,
                       seconds=args.seconds, workers=args.workers)
        result = {**summary(cases, max(lib["voltage"] for lib in libs)), "tier2": tier2}
        for key in ("characterization", "aggressor_edges"):
            if key in first:
                result[key] = first[key]
    report = {"assumptions": ASSUMPTIONS, "spef": args.spef, "libraries": args.lib, **result}
    if args.cell_spice and args.tech_dir:
        report["spice_correlation"] = correlate(spef, cases, libs, args.cell_spice, args.tech_dir,
                                                args.power, args.ground, out / "spice", subprocess_runner,
                                                count=args.samples, extra=args.extra_net, slews=slews,
                                                workers=args.workers)
    (out / "glitch_noise.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    (out / "glitch_cases.json").write_text(json.dumps(cases, indent=1, default=str) + "\n")
    print(json.dumps({k: report.get(k) for k in ("victims", "judged", "observed", "safe_by_bound", "simulated",
                                                 "not_measured", "violations", "peak_max_v")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
