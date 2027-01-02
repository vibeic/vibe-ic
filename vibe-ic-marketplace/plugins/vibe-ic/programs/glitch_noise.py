"""Static glitch (functional) noise on quiet victim nets from the step's own SPEF and Liberty.

For every net with coupling capacitance, the net is held quiet at a rail by its driver while
every coupled net switches in the direction that pushes it off that rail.

Scope first: a net that only IO pad cells receive is observed; every other net
with a receiver is core and must be resolved. A net driven from an input port is held by the
driver its constraints declare, then the configured or LibreLane PDK holding cell if available. Per core case, in order:
  * margin at EVERY receiver: the design documents' stated margin, else the Liberty's own
    input_voltage group (VIL, VDD - VIH), else the PDK cell's DC transfer curve (convention);
  * tier 1, the bound (rc_bound): the charge-sharing bound, sum over aggressors of swing x the
    largest Cc / C of any victim node, which holds for any aggressor edge, alignment and
    holding driver (charge_sharing_bound), never below the resistive and linear RC values
    from the aggressors' OpenSTA slopes. Within every receiver's margin passes; where a second
    OpenSTA run with measured IO-cell receiver capacitances (receiver_capacitance) gives an
    aggressor a steeper edge, the same bound must also hold at that edge;
  * tier 2, ngspice: the PDK cells and the full SPEF RC and coupling, aggressors aligned; each
    receiver's simulated bump against its margin. Where that all-aligned deck fails a receiver,
    the aggressors are constrained by their OpenSTA switching windows (window_bound): the
    linear superposition of each aggressor's own response, each at its worst time within its
    window, bounds every staggered placement; a second deck at the bound's worst instant, each
    aggressor where it attains it, decides.
The OpenSTA fork's SI2 engine (``noise_glitch_peak``: single-pole victim, ramp aggressor) gives
each victim's reported estimate. Assumptions are stated in every report; no number here is a
limit of ours.
"""
from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager, nullcontext, suppress
import functools
import gzip
import hashlib
import heapq
import itertools
import json
import math
import os
import re
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from pathlib import Path

ASSUMPTIONS = [
    "All coupled nets switch together in the direction that pushes the victim off its rail. Where "
    "that all-aligned deck fails a receiver and OpenSTA gives arrival windows on one clock, each "
    "aggressor switches somewhere in its window (every period): on the linear network, the sum over "
    "aggressors of each one's largest response the window allows at an instant bounds every staggered "
    "or aligned placement, its maximum over the period is the window bound, and the PDK-cell deck "
    "with every aggressor placed where it attains that maximum decides; an aggressor without a "
    "bounded window may be at any time. A response older than one period counts at most its value "
    "at the period's end. An input port's window is the constraints' set_input_delay, and every net "
    "timed from that port (e.g. a reset buffer tree) carries that delay plus its path; aggressors "
    "driven directly by a port are listed (port_windows_from_set_input_delay). Without windows, with no common aggressor clock, with a clock the constraints "
    "do not propagate, or without the linear network, the all-aligned result stands.",
    "Holding resistance: the chord resistance of the driving PDK cell's output forced HOLD_DEVIATION x VDD "
    "from its rail (the largest over the input sets that hold it); a tier-1 pass needs the bound at the "
    "driver node within that deviation. The transistor decks hold the victim driver with that same weakest "
    "input set among those the netlist ties allow (a driver without measured sets: its first holding set).",
    "Aggressor edge: OpenSTA's fastest transition at its driver pin (else the Liberty's fastest at its "
    "load), as an exponential edge whose steepest slope is swing / time constant. The tier-2 deck drives "
    "each aggressor by its real PDK driver cell and wire; an aggressor without a PDK subcircuit (an IO pad) "
    "is a full-swing step applied straight to its coupling capacitors (no monotone edge gives more); the "
    "window bound then counts that aggressor by its charge-sharing term, which on the linear network holds for any "
    "edge, at every instant; the deck that decides is still placed by the aggressors' own linear responses.",
    "The bounds leave out a receiver's own Miller feedback, which acts only once that receiver switches "
    "(its input past the margin).",
    "Tier-1 bound: an aggressor switching alone lifts each victim node at most by the capacitive divider "
    "Cc / C at that node (C = every SPEF capacitor there; pin and device capacitance left out), and the "
    "largest node voltage of a network of capacitors, resistors and a driver conducting toward its rail "
    "cannot rise after it; so the bump is at most the sum over aggressors of swing x the largest such "
    "divider, for any edge, alignment and holding resistance. An aggressor moves monotonically by its "
    "rail-to-rail swing (its driver's own Miller kick before the edge is not added). The resistive and "
    "linear RC values from OpenSTA slopes only raise it (a deck switches an unmodelled aggressor as a "
    "near step, steeper than its OpenSTA edge).",
]
HOLD_STATES = ("low", "high")
#: Tier-2 wall time per victim (seconds). None = no clock (vibe-ic#2051): every deck runs until
#: ngspice answers, however long this host needs. A caller that DECLARES a budget passes seconds;
#: a victim whose decks are stopped at that declared budget stays NOT_MEASURED (deck_timeout).
SIMULATION_SECONDS = None
#: Two-stage tier-2 numerics (owner step-70 plan r2, §8 D4 with WP5.6/5.7), per PDK where the
#: pre-registered criteria were met on measured data. A candidate transient (a larger maximum step
#: and Gear tolerances, both passes, crossing times interpolated) runs first; it decides only a PASS
#: whose every receiver is farther than the guard band, max(2 x `candidate_error_v`, 1 % of that
#: receiver's margin), below its margin, with no bump above a bound and no retry. Every other case runs
#: the original `tran 2p` decks, which decide. `candidate_error_v` and `base_error_v` are the largest
#: |level - REF-B level| of the candidate (both arms) and of the original (`tran 2p`) over the tuning,
#: outlier and held-out sets; where `base_error_v` exceeds 1 % of a receiver's margin, an original PASS closer to that margin
#: than `base_error_v` is decided by REF-B (`tran 2p`, REFERENCE_OPTIONS). A PDK not listed runs the
#: original decks only.
TWO_STAGE = {
    "gf180mcuD": {"candidate": "C2", "tmax": "50p", "options": "trtol=1 reltol=1e-4 chgtol=1e-16",
                  "candidate_error_v": 5.7526e-3, "base_error_v": 71.2676e-3, "decision_tier": True,
                  "evidence": ["decision tier: 10 standard B decision-tier decks (6 aligned, 4 window) of one design, "
                               "PWM4-DFT IC (gf180mcuD), first-vector holding plan, run on image 0.5.38: every saved "
                               "vector within 0.14 mV of REF-B; C2 CPU 0.20-0.27 of REF-B on the aligned decks and "
                               "0.28-0.90 on the window decks; a case C2 does not clear costs C2 plus REF-B",
                               "tuning set: 150 cases of the SPM-DFT IC (gf180mcuD)",
                               "outlier sets: the 40 largest |C1 - tran 2p| cases of the SPM-DFT IC, all near-step",
                               "base_error_v = max(64.8984 mV measured vs REF-B, 65.515 mV max |C2 - tran 2p| over the "
                               "SPM-DFT IC's full Step 70 A/B + 5.7526 mV)"]},
    "sky130A": {"candidate": "C2", "tmax": "50p", "options": "trtol=1 reltol=1e-4 chgtol=1e-16",
                "candidate_error_v": 1.7538e-3, "base_error_v": 22.0198e-3,
                "evidence": ["tuning set: 150 cases of the Subservient IP (sky130A)",
                             "held-out set: 150 cases of the SHA256 IC (sky130A), 62 near-step"]},
}
REFERENCE_OPTIONS = "reltol=1e-5 trtol=1 chgtol=1e-17"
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
                 "res": [], "caps": [], "complete": any(l.strip() == "*END" for l in lines[1:])}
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
    # A coupling capacitor is one element between two nodes, whichever block lists it (one or
    # both): each net sees it once, from its own side.
    pairs = {}
    for net, entry in nets.items():
        for a, b, value in entry["coupling"]:
            pairs.setdefault(tuple(sorted((a, b))), (a, b, value, net))
    for entry in nets.values():
        entry["pairs"], entry["coupling_f"], entry["zero_couplings"] = [], {}, 0
    for a, b, value, listed in pairs.values():
        a_net = node_net.get(a) or (listed if node_net.get(b) != listed else a.split(divider)[0])
        b_net = node_net.get(b) or (listed if a_net != listed else b.split(divider)[0])
        if a_net == b_net:
            continue
        for own, other, own_net, other_net in ((a, b, a_net, b_net), (b, a, b_net, a_net)):
            entry = nets.get(own_net)
            if entry is None:
                continue
            entry["pairs"].append((own, other, other_net, value))
            if value > 0:  # an extracted zero coupling is no aggressor
                entry["coupling_f"][other_net] = entry["coupling_f"].get(other_net, 0.0) + value
            else:
                entry["zero_couplings"] += 1
    for entry in nets.values():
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
            if child.id in ("bus", "bundle", "memory"):  # pins this reader does not parse
                cell["unparsed_groups"] = sorted({*cell.get("unparsed_groups", []), child.id})
            if child.id != "pin":
                continue
            attrs = _attrs(child)
            pin = {"direction": attrs.get("direction"), "function": attrs.get("function"),
                   "three_state": attrs.get("three_state"),
                   "capacitance_f": float(attrs.get("capacitance", 0)) * cap,
                   "clock": attrs.get("clock") == "true",
                   "input_voltage": attrs.get("input_voltage"),
                   "output_voltage": attrs.get("output_voltage"),
                   "related_power": (attrs.get("related_power_pin") or "").strip('" ') or None, "arcs": []}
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


def io_rail_cell(cell, power, ground):
    """The cell has an input in another supply domain than the core's (an IO cell): its Liberty pins are
    related to a rail that is neither the power nor the ground name."""
    return any(pin.get("related_power") not in (None, power, ground)
               for pin in cell["pins"].values() if pin.get("direction") == "input")


def core_supply(libs):
    """The supply of the core nets of one corner: the nom_voltage of the core standard-cell library, which the flow
    lists first. An IO library's nom_voltage is not that supply: the four sky130 clamp-pad libraries state 1.8 V in
    every corner while their voltage_map gives the core rails of the corner (1.6 V in ss_100C_1v60).
    The voltage_map of every library that states a nom_voltage has to confirm it: one of its rails is at that
    voltage, and a rail the core library also names at it is at the same voltage. Anything else raises ValueError, and
    the corner is NOT_MEASURED. A library without a nom_voltage states no corner (sky130's slices_stubs lists one fixed
    map for all of them) and one without a voltage_map states no rail; neither confirms nor contradicts."""
    core, vdd = libs[0], libs[0]["voltage"]
    if not vdd:
        raise ValueError(f"no core supply: {Path(core.get('path') or '').name} states no nom_voltage")
    shared = {name for name, volts in (core.get("supplies") or {}).items() if volts == vdd}
    for lib in libs:
        rails = lib.get("supplies") or {}
        if lib["voltage"] and rails and (vdd not in rails.values() or any(rails.get(name, vdd) != vdd for name in shared)):
            raise ValueError(f"core supply contradiction: {Path(core.get('path') or '').name} states {vdd} V, the "
                             f"voltage_map of {Path(lib.get('path') or '').name} states {rails}")
    return vdd


def library_margin(lib, receiver_pin, state, supply=None):
    """The receiver's own input level from the library's input_voltage group: VIL (low victim)
    or VDD - VIH (high victim). The victim sits at the rail its PDK driver holds and every bump
    is measured from that rail, so this is the quantity the PDK-curve convention gives (its
    unity-gain VIL, VDD - VIH). The driver's output_voltage VOL/VOH is not subtracted: VIL - VOL
    is the budget of a driver sitting at its worst stated output level, which the analysis does
    not assume (it models the driver). `supply`: the core supply the victim net is held at (default: the library's)."""
    supply = lib["voltage"] if supply is None else supply
    inputs = lib["levels"]["input_voltage"].get(receiver_pin.get("input_voltage") or "default")
    if not inputs:
        return None
    margin = inputs.get("vil", 0) if state == "low" else supply - inputs.get("vih", supply)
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


SCOPES = ("core", "pad", "no_receiver")


def net_scope(entry, pads):
    """Decided before any judging, from the cells on the net: `pad` when only IO pad cells
    receive it (observed: the libraries state no noise margin for a pad input), `no_receiver` when
    nothing receives it, else `core` (judged at every core receiver: every core case must be
    resolved; a pad input on the net is a load). A net that an IO pad cell drives into the core is
    core: the pad's own circuit holds it in the deck, and without that circuit the case is
    unresolved. A net driven
    from an input port is core: its driver is what the constraints declare for that port
    (declare_port_drivers), and without a declaration the case is unresolved."""
    if not entry["sinks"]:
        return "no_receiver"
    if all(s["cell"] in pads for s in entry["sinks"]):
        return "pad"
    return "core"


DECLARED_LABEL = "drive resistance declared by the constraints (set_drive)"


def resolved_sdc_loads(text):
    """{port: largest set_load} (library capacitance unit) from an SDC OpenSTA wrote back."""
    out = {}
    for line in re.sub(r"\\\n", " ", text).splitlines():
        words = line.split()
        if not words or words[0] != "set_load":
            continue
        value = re.search(r"\s(-?[\d.eE+-]+)\s+\[get_ports", line)
        if not value:
            continue
        for group in re.findall(r"\[get_ports\s+(\{[^}]*\}|\S+?)\]", line):
            for port in group.strip("{}").split():
                port = _plain(port.strip("{}"))
                out[port] = max(float(value[1]), out.get(port, float("-inf")))
    return out


def resolved_sdc_uncertainty(text):
    """The largest set_clock_uncertainty (library time unit) of an SDC OpenSTA wrote back; 0.0 without one."""
    return max((abs(float(value)) for command in re.findall(r"^\s*set_clock_uncertainty\s(.*)$",
                                                            re.sub(r"\\\n", " ", text), re.M)
                for value in re.findall(r"(?:^|\s)([-+]?[\d.]+(?:[eE][-+]?\d+)?)(?=\s|$)", command)), default=0.0)


def resolved_sdc_drivers(text):
    """{port: {"cell", "pin"} or {"ohm": {"low", "high"}}} from an SDC OpenSTA wrote back
    (write_sdc: literal names, no variables): set_driving_cell and set_drive. Several set_driving_cell
    lines for one port (-min/-max, -rise/-fall) keep every distinct cell in "cells" (declare_port_drivers
    picks the worst for each role); several set_drive values keep the largest resistance per edge (the
    weakest holder; a port with only a resistance never drives an aggressor deck)."""
    out = {}
    for line in re.sub(r"\\\n", " ", text).splitlines():
        words = line.split()
        if not words or words[0] not in ("set_driving_cell", "set_drive"):
            continue
        ports = [_plain(p.strip("{}")) for group in re.findall(r"\[get_ports\s+(\{[^}]*\}|\S+?)\]", line)
                 for p in group.strip("{}").split()]
        if words[0] == "set_driving_cell":
            cell = re.search(r"-lib_cell\s+\{?([^\s}]+)", line)
            pin = re.search(r"-pin\s+\{?([^\s}]+)", line)
            if cell:
                for port in ports:
                    found = (cell[1], pin[1] if pin else None)
                    earlier = out.get(port) if "cell" in (out.get(port) or {}) else None
                    if earlier is None:
                        out[port] = {"cell": found[0], "pin": found[1]}
                    elif found != (earlier["cell"], earlier["pin"]):
                        cells = earlier.setdefault("cells", [(earlier["cell"], earlier["pin"])])
                        if found not in cells:
                            cells.append(found)
        else:
            value = re.search(r"\s(-?[\d.eE+-]+)\s+\[get_ports", line)
            if value:
                rise, fall = "-rise" in words, "-fall" in words
                for port in ports:
                    entry = out.setdefault(port, {"ohm": {}})
                    if "ohm" not in entry:
                        continue
                    for state, applies in (("high", rise or not fall), ("low", fall or not rise)):
                        if applies:
                            entry["ohm"][state] = max(float(value[1]), entry["ohm"].get(state, -math.inf))
    return out


def declare_port_drivers(spef, libs, declared, time_s=1e-9, cap_f=1e-12, fallback=None):
    """Give every port-driven net the driver its constraints declare: a set_driving_cell cell
    (its pin; the cell's only output when no pin is named) or a set_drive resistance (in the
    library's resistance unit: time / capacitance). Only ports without a drive constraint use the fallback."""
    for entry in spef["nets"].values():
        driver = entry["driver"]
        if not driver or driver.get("cell") or driver.get("inst") or not entry["sinks"]:
            continue
        port = _plain(driver["node"])
        found = (declared or {}).get(port, fallback)
        driver["port"] = port
        if not found:
            continue
        if found.get("cell"):
            options = []
            for name, named_pin in found.get("cells") or [(found["cell"], found.get("pin"))]:
                lib, cell = _cell(libs, name)
                outputs = [p for p, a in (cell or {"pins": {}})["pins"].items() if a["direction"] == "output"]
                pin = named_pin or (outputs[0] if len(outputs) == 1 else None)
                if cell is not None and pin in cell["pins"] and (not found.get("source") or pin in outputs):
                    ohm = [holding_ohm(lib, cell["pins"][pin], state) for state in ("low", "high")]
                    options.append((name, pin, None if None in ohm else ohm))
            if len(options) == 1:
                driver.update(cell=options[0][0], pin=options[0][1], declared=found.get("source", "set_driving_cell"))
            elif options and all(o[2] is not None for o in options):
                # The weakest holds a victim; the strongest (lowest drive resistance) switches an aggressor.
                weak = max(options, key=lambda o: max(o[2]))
                strong = min(options, key=lambda o: min(o[2]))
                driver.update(cell=weak[0], pin=weak[1], declared="set_driving_cell")
                if strong[:2] != weak[:2]:
                    driver["aggressor"] = {"cell": strong[0], "pin": strong[1]}
        # A zero set_drive is not a holding resistance, even on a port with a specified slew.
        elif "ohm" in found and all(0 < found["ohm"].get(state, 0) < math.inf for state in HOLD_STATES):
            driver["declared_ohm"] = {k: v * time_s / cap_f for k, v in found["ohm"].items()}
            driver["declared"] = "set_drive"


def logic_receiver(cell, pin_name=None):
    """A Liberty cell an input glitch can upset: it has an output or inout pin, or stored state
    (ff, latch, statetable). A cell with neither (an antenna diode, say) is a load on the net but
    not a receiver: there is no output or state for a bump to change, so it needs no margin.
    Fail closed: only a cell whose Liberty was read in full is ever excluded (no bus, bundle or
    memory group, every pin with a direction, and the connected pin among the parsed pins)."""
    if cell.get("unparsed_groups") or any(not pin.get("direction") for pin in cell["pins"].values()):
        return True
    if pin_name is not None and pin_name not in cell["pins"]:
        return True
    return bool(cell["state"]) or any(pin["direction"] in ("output", "inout") for pin in cell["pins"].values())


def logic_loads(entry, libs):
    """The net's sinks with whether each is a receiver: an unknown cell counts as one."""
    out = []
    for sink in entry["sinks"]:
        _, cell = _cell(libs, sink["cell"])
        out.append((sink, cell is None or logic_receiver(cell, sink["pin"])))
    return out


def non_receiver_loads(spef, libs, pads=frozenset()):
    """Per corner: core sink pins on cells that are not receivers (logic_receiver), and the core
    nets whose only loads are such pins (no receiver: not victims)."""
    pins, nets = 0, 0
    for entry in spef["nets"].values():
        if net_scope(entry, pads) != "core":
            continue
        loads = logic_loads(entry, libs)
        pins += sum(not receiver for _, receiver in loads)
        nets += not any(receiver for _, receiver in loads)
    return {"non_receiver_pins": pins, "nets_without_receiver": nets,
            "rule": "a load cell with no output/inout pin and no ff/latch/statetable (Liberty) is not a receiver"}


def _driver_component(entry):
    graph = {}
    for a, b, _ in entry["res"]:
        graph.setdefault(a, []).append(b)
        graph.setdefault(b, []).append(a)
    connected = {entry["driver"]["node"]}
    pending = list(connected)
    while pending:
        for node in graph.get(pending.pop(), ()):
            if node not in connected:
                connected.add(node)
                pending.append(node)
    return connected


def _endpoint_gaps(entry, nets, aggressors, components):
    """The shortcut has one waveform per aggressor. Require a common extracted terminal."""
    endpoints = {}
    for _, other, net, cap in entry["pairs"]:
        if cap > 0:
            endpoints.setdefault(net, set()).add(other)
    gaps = {}
    for agg in aggressors:
        net = agg["net"]
        terminals = sorted(endpoints.get(net, ()))
        source = nets.get(net) or {}
        if not source.get("complete") or not source.get("driver") or not terminals:
            gaps[net] = {"reason": "missing complete aggressor SPEF, driver or coupling terminal",
                         "terminals": terminals}
        else:
            if net not in components:
                components[net] = _driver_component(source)
            if not set(terminals) <= components[net]:
                gaps[net] = {"reason": "coupling terminal is disconnected from the aggressor driver",
                             "terminals": terminals}
            elif len(terminals) > 1:
                gaps[net] = {"reason": "coupling terminals are distinct in the extracted circuit",
                             "terminals": terminals}
    return gaps


def _driver_input_nets(nets):
    """{instance: {net: [sinks]}} of every extracted load pin: the nets each cell has as its inputs."""
    out = {}
    for net, entry in nets.items():
        for sink in entry["sinks"]:
            if sink.get("inst") is not None:
                out.setdefault(sink["inst"], {}).setdefault(net, []).append(sink)
    return out


def _input_can_switch(cell, pin_name, target, port, ties):
    """Whether some hold state of the cell lets input `port` switch while `pin_name` stays at `target`. True also where
    its logic does not tell: an unknown cell or function, a sequential or three-state cell, too many inputs to
    enumerate, or no state that holds the output."""
    pin = ((cell or {}).get("pins") or {}).get(pin_name) or {}
    if not pin or pin.get("three_state") or cell["state"].get("_unsupported") or port not in cell["pins"]:
        return True
    implicants = _held_implicants(cell, pin_name, target, ties)
    return not implicants or any(port not in implicant for implicant in implicants)


def _driver_input_gaps(case, input_nets, spef, libs):
    """The nets of a coupled case's deck that are inputs of its held driver and can switch while it holds. Such a net
    also couples through that cell's transistors: the bounds leave this path out, and only the full-load deck connects
    the pin and runs every hold state (victim_hold_scenarios)."""
    inputs = input_nets.get(case["driver_inst"], {}) if case["aggressors"] else {}
    found = {net: inputs[net] for net in [case["net"]] + [a["net"] for a in case["aggressors"]] if net in inputs}
    if not found:
        return {}
    driver = spef["nets"][case["net"]]["driver"]
    _, cell = _cell(libs, driver.get("cell"))
    ties, target = netlist_ties(spef, libs, driver), 0 if case["state"] == "low" else 1
    return {net: {"reason": "the net is an input of the held victim's driver and can switch while it holds",
                  "terminals": sorted(sink["node"] for sink in sinks)} for net, sinks in found.items()
            if any(_input_can_switch(cell, driver["pin"], target, sink["pin"], ties) for sink in sinks)}


def _receiver_input_gaps(case, input_nets):
    """The aggressors of a case's deck that are also an input of a cell the victim net feeds. Such a net couples into
    the victim's pin through that receiver's transistors: the bounds leave this path out, and only the full-load deck
    can wire both pins to one instance. It does not where the receiver also drives an aggressor: the neighbour's pin
    is then on a separate copy (driver_connections)."""
    aggressors, gaps = {a["net"] for a in case["aggressors"]}, {}
    for inst in sorted({sink["inst"] for sink in case["sinks"] if sink.get("inst") is not None}):
        for net, sinks in input_nets.get(inst, {}).items():
            if net in aggressors:
                gap = gaps.setdefault(net, {"reason": "the net is another input of a receiver of the victim",
                                            "terminals": []})
                gap["terminals"] = sorted({*gap["terminals"], *(sink["node"] for sink in sinks)})
    return gaps


def _receiver_output_gaps(case, nets):
    """The aggressors of a case's deck that a cell the victim net feeds drives. Their edge feeds back into the
    victim's pin through that cell. The bounds and the simple deck leave this path out; the full-load deck keeps the pin
    on the driver where the aggressor's plan holds it at the victim's level, and on a separate copy elsewhere."""
    fed = {}
    for sink in case["sinks"]:
        if sink.get("inst") is not None:
            fed.setdefault(sink["inst"], []).append(sink["node"])
    drivers = {a["net"]: ((nets.get(a["net"]) or {}).get("driver") or {}).get("inst") for a in case["aggressors"]}
    return {net: {"reason": "the net is driven by a receiver of the victim", "terminals": sorted(fed[inst])}
            for net, inst in drivers.items() if inst in fed}


def gate_path_gaps(case, input_nets, spef, libs):
    """The neighbours of a case that reach the held net through a cell, so that only the full-load deck decides it."""
    return {**_receiver_output_gaps(case, spef["nets"]), **_receiver_input_gaps(case, input_nets),
            **_driver_input_gaps(case, input_nets, spef, libs)}


def victims(spef, libs, holding=None, slews=None, pads=frozenset(), unannotated=frozenset(), *, connections=None):
    """Per victim and hold state: the inputs of the SI2 engine for each aggressor, tagged with
    the net's scope. `holding` {(cell, pin, state): ohm} from the PDK cell's DC output
    characteristic wins over the Liberty delay slope; `slews` {instance/pin: (min rise s, min
    fall s)} from OpenSTA set each aggressor's edge, else the library's fastest transition. A
    coupled net driven by a constant (tie) cell cannot switch and is not an aggressor. A core
    net without a switching neighbour is a case too (its bump is zero when its SPEF block is
    complete)."""
    nets = spef["nets"]
    components = {}
    input_nets = _driver_input_nets(nets)
    out = []
    for net, entry in nets.items():
        scope = net_scope(entry, pads)
        if scope == "no_receiver" or (scope != "core" and not entry["coupling_f"]):
            continue
        loads = logic_loads(entry, libs)
        if scope == "core":
            loads = [(sink, receiver and sink["cell"] not in pads) for sink, receiver in loads]
            if not any(receiver for _, receiver in loads):
                if not any(sink["cell"] in pads for sink, _ in loads) or not entry["coupling_f"]:
                    continue  # only non-receiver loads (non_receiver_loads counts these nets)
                scope = "pad"  # a pad input and loads that are no receiver, such as an antenna diode
        sinks = []
        pin_cap = 0.0
        for sink, receiver in loads:
            lib, cell = _cell(libs, sink["cell"])
            pin = cell["pins"].get(sink["pin"]) if cell else None
            pin_cap += pin["capacitance_f"] if pin else 0.0
            sinks.append({**sink, "known": pin is not None, "receiver": receiver})
        driver = entry["driver"] or {}
        dlib, dcell = _cell(libs, driver.get("cell"))
        dpin = dcell["pins"].get(driver.get("pin")) if dcell else None
        total = entry["ground_f"] + pin_cap + sum(entry["coupling_f"].values())
        for state in held_states(dpin):
            key = (driver.get("cell"), driver.get("pin"), state)
            if driver.get("declared_ohm"):
                ohm, basis = driver["declared_ohm"][state], DECLARED_LABEL
            elif holding and key in holding:
                ohm, basis = holding[key], HOLDING_LABEL
            else:
                ohm = holding_ohm(dlib, dpin, state) if dpin else None
                basis = "liberty" if ohm is not None else "divider (no driver arc)"
            aggressors, static = [], []
            for other, cc in sorted(entry["coupling_f"].items()):
                odrv = (nets.get(other) or {}).get("driver") or {}
                alib, acell = _cell(libs, odrv.get("cell"))
                apin = acell["pins"].get(odrv.get("pin")) if acell else None
                # A bus output may be absent from the scalar Liberty pin map. Use
                # the routed child only to identify ties, preserving the STA endpoint.
                resolved = _macro_output(odrv, connections, libs) if apin is None else None
                if resolved:
                    _, internal = _cell(libs, resolved["cell"])
                    pin = internal["pins"][resolved["pin"]]
                    if not pin.get("three_state") and held_states(pin) != HOLD_STATES:
                        static.append(other)
                        continue
                if apin is not None and held_states(apin) != HOLD_STATES:
                    static.append(other)
                    continue
                edge = "rise" if state == "low" else "fall"
                at = _plain(f"{odrv.get('inst')}/{odrv.get('pin')}" if odrv.get("inst") else odrv.get("node"))
                measured = (slews or {}).get(at)
                tau, basis_edge = None, "step (no driver arc)"
                if measured and measured[0 if edge == "rise" else 1]:
                    tau, basis_edge = slew_tau_s(alib or libs[0], measured[0 if edge == "rise" else 1]), "sta"
                elif apin is not None:
                    oentry = nets.get(other)
                    aload = (oentry["ground_f"] + sum(oentry["coupling_f"].values())) if oentry else 0.0
                    tau = edge_tau_s(alib, apin, edge, aload)
                    basis_edge = "liberty" if tau is not None else basis_edge
                steeper = _measured_edge_tau(slews, at, edge, alib or libs[0], tau if basis_edge == "sta" else None)
                # Adding core loads can slow a previously steep IO-only STA edge. Keep the faster
                # edge for both early bounds, but retain the all-pin run for its own RC screen.
                io = _measured_edge_tau(slews, at, edge, alib or libs[0],
                                        (steeper or tau) if basis_edge == "sta" else None, "_io_measured")
                aggressors.append({"net": other, "cc_f": cc, "driver": odrv.get("cell"),
                                   "ramp_s": tau if tau is not None else 0.0, "ramp_basis": basis_edge,
                                   "swing_v": (alib or libs[0])["voltage"] or core_supply(libs),
                                   **({"measured_ramp_s": io, "screen_ramp_s": steeper or tau} if io is not None
                                      else {"measured_ramp_s": steeper} if steeper is not None else {})})
            if not aggressors and scope != "core":
                continue
            case = {"net": net, "state": state, "scope": scope, "driver": driver.get("cell"),
                    "driver_inst": driver.get("inst"), "driver_pin": driver.get("pin"),
                    "holding_ohm": None if ohm is None else ohm + entry["wire_ohm"],
                    "holding_basis": basis, "static_neighbours": static,
                    "wire_ohm": entry["wire_ohm"], "ground_f": entry["ground_f"] + pin_cap
                    + sum(entry["coupling_f"][n] for n in static),
                    "total_f": total, "sinks": sinks, "aggressors": aggressors,
                    "pad_aggressors": [a["net"] for a in aggressors if a["driver"] in pads],
                    "spef_complete": entry["complete"],
                    "port": driver.get("port"), "declared_driver": driver.get("declared"),
                    "annotated": not ((driver.get("port") or _plain(f"{driver.get('inst')}/{driver.get('pin')}"))
                                      in unannotated)}
            gaps = {**gate_path_gaps(case, input_nets, spef, libs),
                    **_endpoint_gaps(entry, nets, aggressors, components)}
            if gaps:
                case["endpoint_gaps"] = gaps
            pad_nets = [n for n in [net] + [a["net"] for a in aggressors]
                        if any(s.get("cell") in pads for s in (nets.get(n) or {}).get("sinks", ()))]
            if pad_nets:  # an IO pad cell loads these nets (standard B's screen does not model it)
                case["pad_sink_nets"] = pad_nets
            if scope == "core" and driver.get("cell") in pads:
                case["pad_driven"] = True
            if scope == "pad":
                case["only_pads_receive"] = True
            case["rc_bound"] = rc_bound(case, entry, None if ohm is None else ohm,
                                        core_supply(libs))
            if any("measured_ramp_s" in a for a in aggressors):
                # The same bound at the steeper edges of the OpenSTA run with measured IO receiver capacitances:
                # the case passes tier 1 or 1.5 only where both hold (judge(), tighten()).
                case["measured_edge_bound"] = rc_bound(_measured_edges(case), entry, None if ohm is None else ohm,
                                                       core_supply(libs))
            out.append(case)
    return out


def _measured_edge_tau(slews, pin, edge, lib, tau, source="_measured"):
    """The selected measured STA edge at `pin` if steeper than `tau`, otherwise None."""
    found = ((slews or {}).get(source) or {}).get(pin)
    value = found[0 if edge == "rise" else 1] if found else None
    if tau is None or not value:
        return None
    steeper = slew_tau_s(lib, value)
    return steeper if steeper < tau else None


def _measured_edges(case, *, screen=False):
    """`case` with every aggressor at its measured_ramp_s where it has one (for the bounds and the additional screen)."""
    key = "screen_ramp_s" if screen else "measured_ramp_s"
    return {**case, "aggressors": [{**a, "ramp_s": a.get(key, a.get("measured_ramp_s", a["ramp_s"]))}
                                   for a in case["aggressors"]]}


def _measured_edges_clear(case, bound, reach):
    """True when the case has no steeper measured aggressor edge, or when `bound` (its tier-1 or tier-1.5 bound at
    those edges) keeps every receiver within its margin and, for a chord, the driver node within reach."""
    if not any("measured_ramp_s" in a for a in case["aggressors"]):
        return True
    if not bound or bound.get("error") is not None:
        return False
    nodes, driver = bound.get("nodes") or {}, bound.get("driver_v")
    return ((case["holding_basis"] == DECLARED_LABEL or (driver is not None and driver <= reach))
            and all(nodes.get(r["node"]) is not None and nodes[r["node"]] <= r["margin_v"]
                    for r in case["receivers"]))


def rc_bound(case, entry, holding_ohm, swing):
    """Tier-1 bound of the coupled bump at every victim node: the larger of the charge-sharing
    bound (charge_sharing_bound), which holds for any aggressor edge and any holding driver,
    and the resistive value (resistive_bound). The resistive value alone is not a bound: it
    takes each aggressor's slope from its OpenSTA edge, while the tier-2 deck switches an
    aggressor it cannot model as a near step, and on Subservient IC that deck exceeded it up to
    2.95x (_0051_, max_ss_100C: 0.052 V against 0.155 V). It is kept in the maximum so that no
    verdict moves toward PASS. Returns {"nodes": {node: V}, "driver_v": V, ...} or {"error": reason}."""
    resistive = resistive_bound(case, entry, holding_ohm, swing)
    if resistive.get("error") is not None:
        return resistive
    shared = charge_sharing_bound(case, entry, swing)
    nodes = {n: max(v, shared) for n, v in resistive["nodes"].items()}
    return {**resistive, "nodes": nodes, "driver_v": max(resistive["driver_v"], shared),
            "resistive_v": resistive["nodes"], "charge_sharing_v": shared,
            "capped": resistive.get("capped", False) or shared >= swing}


def charge_sharing_bound(case, entry, swing):
    """Upper bound of the bump at every node of the victim for ANY aggressor edges and alignment.

    Superposition on the victim network, each aggressor j alone (every other coupling is then a
    capacitor to a constant node): its response to a unit step at t0 is h_j(t - t0) per node. At
    the step's instant the resistors carry no impulse, so node k jumps by the capacitive divider
    Cc_jk / C_k, C_k being every capacitor at node k (ground and all couplings in the SPEF; pin
    and device capacitance are left out, they only lower it). After it the victim is a network
    of capacitors to constant nodes, resistors, and a driver that conducts toward its rail
    (current a monotone function of the node voltage, linear or not): the largest node voltage
    cannot rise (maximum principle), so 0 <= h_j <= max_k Cc_jk / C_k at every node and time.
    A monotone edge of swing S is a positive combination of delayed steps of total weight S, so
    aggressor j adds at most S_j max_k Cc_jk / C_k whenever it switches, and the bump is at most
    sum_j S_j max_k Cc_jk / C_k (a lumped net: Cc_total / C_total x S). This needs no holding
    resistance, aggressor slope or timing window. Assumed: an aggressor moves monotonically by
    its rail-to-rail swing (its driver's own Miller kick before the edge is not added), and a
    receiver stays below its switching point (its Miller feedback is left out, as in tier 2)."""
    return min(sum(charge_sharing_terms(case, entry).values()), swing)


def charge_sharing_terms(case, entry):
    """{aggressor net: S_j max_k Cc_jk / C_k}, each aggressor's term of charge_sharing_bound():
    the most it adds at any victim node and time for any edge of its swing."""
    lumped = not entry.get("res")
    caps, coupled = {}, {}
    for node, cap in entry.get("caps", []):
        key = None if lumped else node
        caps[key] = caps.get(key, 0.0) + max(cap, 0.0)
    for own, _, other_net, cc in entry.get("pairs", []):
        if cc <= 0:
            continue
        key = None if lumped else own
        caps[key] = caps.get(key, 0.0) + cc
        coupled.setdefault(other_net, {})
        coupled[other_net][key] = coupled[other_net].get(key, 0.0) + cc
    return {agg["net"]: agg["swing_v"] * max(cc / caps[k] for k, cc in coupled[agg["net"]].items())
            for agg in case["aggressors"] if coupled.get(agg["net"])}


def resistive_bound(case, entry, holding_ohm, swing):
    """The coupled bump at every victim node of the extracted RC network from the aggressors'
    OpenSTA slopes (not a bound when an aggressor edge is steeper; rc_bound).

    The victim is its SPEF resistor network, held to its rail at the driver node through the
    holding resistance; every aggressor coupling injects Cc x (its edge's steepest slope) at its
    own node. For any RC network the response to a constant injected current rises
    monotonically to the resistive solution G^-1 I (the network's derivative obeys a Metzler
    system), and a finite edge injects that current for a limited time only, so G^-1 I bounds
    the bump at every node whatever the ground capacitance and wherever it sits (Devgan's noise
    metric, generalised to non-tree networks), provided no aggressor edge is steeper than its
    stated slope. The aggressor swing bounds it as well. Returns
    {"nodes": {node: V}, "driver_v": V} or {"error": reason}."""
    injections = {}
    for own, _, other_net, cc in entry.get("pairs", []):
        agg = next((a for a in case["aggressors"] if a["net"] == other_net), None)
        if agg is None or cc <= 0:
            continue
        if agg["ramp_s"] <= 0:
            return {"nodes": {}, "driver_v": swing, "step_aggressor": agg["net"], "capped": True}
        injections[own] = injections.get(own, 0.0) + cc * agg["swing_v"] / agg["ramp_s"]
    receivers = [s["node"] for s in case["sinks"]]
    root = (entry["driver"] or {}).get("node")
    if holding_ohm is None or not holding_ohm > 0 or root is None:
        return {"nodes": {n: swing for n in receivers}, "driver_v": swing, "capped": True}
    if not entry["res"]:  # one lumped node
        v = min(holding_ohm * sum(injections.values()), swing)
        return {"nodes": {n: v for n in receivers}, "driver_v": v, "capped": v >= swing}
    graph = {}
    for a, b, ohm in entry["res"]:
        g_ = 1.0 / max(ohm, 1e-3)
        graph.setdefault(a, {}).setdefault(b, 0.0)
        graph.setdefault(b, {}).setdefault(a, 0.0)
        graph[a][b] += g_
        graph[b][a] += g_
    if root not in graph:
        return {"error": f"the driver node {root} is not in the net's resistor network"}
    seen, order = {root}, [root]
    for node in order:
        for other in graph[node]:
            if other not in seen:
                seen.add(other)
                order.append(other)
    loose = [n for n in [*receivers, *injections] if n not in seen]
    if loose:
        return {"error": f"node {loose[0]} is not connected to the driver through the net's resistors"}
    volts = _resistive_solution(graph, order, root, 1.0 / holding_ohm, injections)
    nodes = {n: min(volts[n], swing) for n in receivers}
    return {"nodes": nodes, "driver_v": min(volts[root], swing),
            "capped": any(volts[n] >= swing for n in receivers)}


def _resistive_solution(graph, order, root, ground_s, injections):
    """Node voltages of G v = I: a tree by accumulating the downstream currents, otherwise
    conjugate gradients on the (symmetric positive definite) conductance matrix."""
    edges = sum(len(v) for v in graph.values()) // 2
    if edges == len(order) - 1:
        parent, children = {root: None}, {}
        for node in order:
            for other in graph[node]:
                if other not in parent:
                    parent[other] = node
                    children.setdefault(node, []).append(other)
        below = {}
        for node in reversed(order):
            below[node] = injections.get(node, 0.0) + sum(below[c] for c in children.get(node, []))
        volts = {root: below[root] / ground_s}
        for node in order[1:]:
            volts[node] = volts[parent[node]] + below[node] / graph[node][parent[node]]
        return volts
    index = {n: i for i, n in enumerate(order)}
    diag = [sum(graph[n].values()) + (ground_s if n == root else 0.0) for n in order]

    def apply(x):
        return [diag[i] * x[i] - sum(g_ * x[index[o]] for o, g_ in graph[n].items())
                for i, n in enumerate(order)]
    b = [injections.get(n, 0.0) for n in order]
    x = [0.0] * len(order)
    r, p = list(b), list(b)
    rr = sum(v * v for v in r)
    limit = (1e-24 * sum(v * v for v in b)) or 0.0
    for _ in range(10 * len(order) + 10):
        if rr <= limit:
            break
        ap = apply(p)
        alpha = rr / sum(pi * a for pi, a in zip(p, ap))
        x = [xi + alpha * pi for xi, pi in zip(x, p)]
        r = [ri - alpha * a for ri, a in zip(r, ap)]
        new = sum(v * v for v in r)
        p = [ri + new / rr * pi for ri, pi in zip(r, p)]
        rr = new
    return {n: x[index[n]] for n in order}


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


DESIGN_LABEL = "noise margin stated by the design documents"
MARGIN_QUANTITY = ("simulated receiver voltage (its quiet level plus the bump) as a distance from the held rail, "
                   "against the receiver's threshold from that rail: VIL for a low victim, VDD - VIH for a high one")


def macro_connections(macros, directory, run):
    """Yosys bit IDs resolve net aliases and bus ordering without changing the routed network."""
    connections = {}
    for index, (name, macro) in enumerate((macros or {}).items()):
        for view in (macro.nl, macro.pnl):
            if not view or not all(Path(path).is_file() for path in view):
                continue
            output = directory / f"macro_{index}.json"
            # Positional Verilog inputs can remain abstract until hierarchy elaborates the top.
            process = run(["yosys", "-r", name, "-p", f"write_json {output.name}", *map(str, view)], directory)
            if process is None or process.returncode or not output.is_file():
                continue
            module = json.loads(output.read_text())["modules"].get(name)
            if not module or module.get("attributes", {}).get("blackbox"):
                continue
            # Only an explicit empty list proves no receiver. A missing key is unknown.
            exposed = {bit for port in module["ports"].values() if port["direction"] != "input"
                       for bit in port["bits"]}
            inputs = {bit for port in module["ports"].values() if port["direction"] != "output"
                      for bit in port["bits"]}
            loads = {}
            for inst, cell in module["cells"].items():
                for pin, bits in cell["connections"].items():
                    for bit in bits:
                        if isinstance(bit, int):
                            loads.setdefault(bit, []).append((inst, cell["type"], pin))
            for port, info in module["ports"].items():
                bits = info["bits"]
                for i, bit in enumerate(reversed(bits) if info.get("upto") else bits):
                    number = info.get("offset", 0) + i
                    pin = port if len(bits) == 1 else f"{port}[{number}]"
                    if not isinstance(bit, int):
                        continue
                    if info["direction"] == "output" and bit not in inputs:
                        connections[name, pin, "output"] = loads.get(bit, [])
                    elif bit not in exposed:
                        connections[name, pin] = sorted((cell, p) for _, cell, p in loads.get(bit, ()))
            break
    return connections


def _internal_receivers(sink, connections, libs, *, include_loads=False):
    for name, pin in (connections or {}).get((sink["cell"], _plain(sink["pin"])), ()):
        lib, cell = _cell(libs, name)
        port = cell["pins"].get(pin) if cell else None
        if port and (port["direction"] == "output" or (not include_loads and not logic_receiver(cell, pin))):
            continue
        yield name, pin, lib, cell, port


def _macro_output(driver, connections, libs):
    """Resolve a single output only when all other terminals are known inputs."""
    if not connections or not driver or not driver.get("inst"):
        return None
    output = None
    for inst, name, pin in connections.get((driver["cell"], _plain(driver["pin"]), "output"), ()):
        _, cell = _cell(libs, name)
        direction = cell and cell["pins"].get(pin, {}).get("direction")
        if direction == "output" and output is None:
            output = {**driver, "sta_pin": f"{driver['inst']}/{driver['pin']}",
                      "inst": f"{driver['inst']}/{inst}", "cell": name, "pin": pin}
        elif direction != "input":
            return None
    return output


def _macro_deck_loads(spef, connections, libs):
    """Keep extracted nodes and STA slews. Resolve internal cells only for transistor decks."""
    for entry in spef["nets"].values():
        output = _macro_output(entry.get("driver"), connections, libs)
        if output:
            entry["driver"] = output
        loads = []
        for sink in entry["sinks"]:
            key = sink["cell"], _plain(sink["pin"])
            if key not in connections:
                loads.append(sink)
                continue
            # Each connected input loads the pin, even repeated instances of the same cell.
            inputs = list(_internal_receivers(sink, connections, libs, include_loads=True))
            if (connections[key] and not inputs) or any(port is None for _, _, _, _, port in inputs):
                loads.append(sink)  # unresolved fanout cannot substitute for the macro
                continue
            for i, (name, pin, _, _, _) in enumerate(inputs):
                loads.append({"cell": name, "pin": pin, "node": sink["node"],
                              "inst": f"{sink['node']}/load{i}"})
        if loads != entry["sinks"]:
            entry["deck_sinks"] = loads


def _deck_sinks(entry):
    return entry.get("deck_sinks", entry["sinks"])


def judge(cases, libs, margins=None, design=None, connections=None):
    """Verdict per case, scope first. Out-of-scope cases are OBSERVED. A core case needs a
    margin at EVERY receiver: the design's stated margin, else the library's own groups, else
    `margins` (the PDK-curve convention keyed by (cell, pin, state)); a receiver without one
    leaves the case NOT_MEASURED. A core case PASSes by bound only when the RC bound at every
    receiver is within that receiver's margin (with the PDK holding resistance, whose chord
    stays valid while the driver node moves less than HOLD_DEVIATION x VDD); otherwise it is
    pending for simulation (resolve())."""
    supply = core_supply(libs)
    reach = HOLD_DEVIATION * supply
    for case in cases:
        receivers = []
        unloaded = False
        for sink in (s for s in case["sinks"] if s.get("receiver", True)):
            if connections and connections.get((sink["cell"], _plain(sink["pin"]))) == []:
                unloaded = True
                continue
            lib, cell = _cell(libs, sink["cell"])
            pin = cell["pins"].get(sink["pin"]) if cell else None
            margin, basis = None, None
            if design and design.get(case["state"]) is not None:
                margin, basis = design[case["state"]], DESIGN_LABEL
            if margin is None and pin:
                margin = library_margin(lib, pin, case["state"], supply)
                basis = "liberty" if margin is not None else None
            if margin is None and margins is not None:
                found = margins.get((sink["cell"], sink["pin"], case["state"]))
                if found is not None:
                    margin, basis = found, CONVENTION_LABEL
            sequential = bool(pin and (pin["clock"] or state_changing(cell, sink["pin"])))
            internal = {}
            if margin is None and connections:
                for name, port, inner_lib, inner_cell, inner_pin in _internal_receivers(sink, connections, libs):
                    value = library_margin(inner_lib, inner_pin, case["state"], supply) if inner_pin else None
                    source = "liberty"
                    if value is None and inner_pin:
                        value = (margins or {}).get((name, port, case["state"]))
                        source = CONVENTION_LABEL
                    if value is None:  # A partial fanout cannot establish clearance.
                        margin, basis, internal = None, None, {}
                        break
                    sequential |= inner_pin["clock"] or state_changing(inner_cell, port)
                    if margin is None or value < margin:
                        margin, basis = value, "macro_internal_receiver"
                        internal = {"internal_cell": name, "internal_pin": port, "internal_basis": source}
            bound = (case.get("rc_bound") or {}).get("nodes", {}).get(sink["node"])
            receivers.append({"cell": sink["cell"], "inst": sink["inst"], "pin": sink["pin"], "node": sink["node"],
                              "margin_v": margin, "margin_basis": basis, "bound_v": bound,
                              "state_changing_input": sequential, **internal})
        case["receivers"] = receivers
        known = [r for r in receivers if r["margin_v"] is not None]
        weakest = min(known, key=lambda r: r["margin_v"], default=None)
        case["margin_v"] = weakest and weakest["margin_v"]
        case["margin_basis"] = weakest and weakest["margin_basis"]
        bounds = [r["bound_v"] for r in receivers if r["bound_v"] is not None]
        case["bound_v"] = max(bounds) if bounds else None
        if case["scope"] != "core":
            _set(case, "OBSERVED", case["scope"], f"{case['scope']} victim: observed, outside the judged core scope")
        elif unloaded and not receivers and case["spef_complete"]:
            case["margin_basis"] = "macro_pin_unloaded"
            _set(case, "NOT_APPLICABLE", "no_receiver", "macro_pin_unloaded")
        elif not (case["driver"] or case.get("declared_driver")):
            if case.get("port"):
                _set(case, "NOT_MEASURED", "no_declared_port_driver",
                     f"no declared driver for input port {case['port']}")
            else:
                _set(case, "NOT_MEASURED", "no_driver", "the net has no driver in the SPEF")
        elif not case["spef_complete"]:
            _set(case, "NOT_MEASURED", "spef_incomplete", "the net's SPEF block is truncated (no *END)")
        elif not case.get("annotated", True):
            _set(case, "NOT_MEASURED", "unannotated", "OpenSTA reports the victim driver unannotated by the SPEF")
        elif not case["aggressors"]:
            _set(case, "PASS", "uncoupled", "no switching coupled neighbour in the complete SPEF block")
        elif len(known) != len(receivers):
            missing = [f"{r['cell']}/{r['pin']}" for r in receivers if r["margin_v"] is None]
            _set(case, "NOT_MEASURED", "no_margin", "no noise margin at receiver " + ", ".join(sorted(set(missing))))
        elif case.get("endpoint_gaps"):
            _set(case, "NOT_MEASURED", "pending", "native deck required: aggressor endpoint "
                 "equivalence unproven, or a net of the deck reaches the held net through its driver or a receiver")
        elif (case["rc_bound"].get("error") is None and case["holding_basis"] in (HOLDING_LABEL, DECLARED_LABEL)
              and (case["holding_basis"] == DECLARED_LABEL or case["rc_bound"]["driver_v"] <= reach)
              and all(r["bound_v"] is not None and r["bound_v"] <= r["margin_v"] for r in receivers)):
            if _measured_edges_clear(case, case.get("measured_edge_bound"), reach):
                _set(case, "PASS", "bound", "bound below margin")
            else:
                case["liberty_edge_pass"] = "bound"
                _set(case, "NOT_MEASURED", "pending", MEASURED_EDGE_HELD % "bound")
        else:
            _set(case, "NOT_MEASURED", "pending", "bound does not establish margin clearance; not simulated")
    return cases


#: Why a case the Liberty-run aggressor edges pass on a bound stays pending (liberty_edge_pass).
MEASURED_EDGE_HELD = ("%s below margin at the Liberty-run aggressor edges, not at the steeper edges of the OpenSTA run "
                      "with measured IO receiver capacitances; not simulated")


def _set(case, verdict, reason, basis):
    case["verdict"], case["reason"], case["verdict_basis"] = verdict, reason, basis


#: Discretisation allowance on a linear-deck peak (ngspice's adaptive transient samples the peak).
LINEAR_ALLOWANCE = 1.02
#: Largest linear-deck time step as a fraction of its window (ngspice's own control may take smaller ones).
LINEAR_STEPS = 1000


def linear_deck(cases, spef, *, start=1e-9):
    """One ngspice deck bounding each case's bump on its exact extracted RC network: the
    victim's SPEF resistors and ground capacitance, its driver held to the rail by the holding
    (chord) resistance, and one copy per aggressor, where that aggressor is an ideal source
    with its exponential edge at the coupling nodes themselves (no aggressor wire or driver
    resistance) and every other coupling is a capacitor to ground. Receiver pin capacitance is
    left out (it only lowers the bump). The network is linear and positive, so each copy's
    peak at a node bounds that aggressor's contribution at any alignment, and their sum bounds
    the bump; the chord conductance is at most the driver's own while the driver node moves
    less than HOLD_DEVIATION x VDD. Returns (deck text, {case index: {node: [meas names]}},
    stop time)."""
    nets = spef["nets"]
    lines, probes = ["* glitch linear RC bound"], {}
    stop = 0.0
    for c, case in enumerate(cases):
        entry = nets[case["net"]]
        root = entry["driver"]["node"]
        watch = [root, *(s["node"] for s in case["sinks"])]
        probes[c] = {}
        total = entry["ground_f"] + sum(entry["coupling_f"].values())
        for k, agg in enumerate(case["aggressors"]):
            prefix = f"c{c}a{k}_"

            def n(node, lumped=not entry["res"]):  # a net without resistors is one node
                return prefix + _node(root if lumped else node)
            for i, (a, b, ohm) in enumerate(entry["res"]):
                lines.append(f"R{prefix}{i} {n(a)} {n(b)} {max(ohm, 1e-3):.9g}")
            for i, (node, cap) in enumerate(entry["caps"]):
                if cap > 0:
                    lines.append(f"C{prefix}{i} {n(node)} 0 {cap:.9g}")
            src = prefix + "src"
            for i, (own, _, other_net, cap) in enumerate(entry["pairs"]):
                if cap > 0:
                    lines.append(f"CC{prefix}{i} {n(own)} {src if other_net == agg['net'] else 0} {cap:.9g}")
            lines.append(f"RH{prefix} {n(root)} 0 {case['holding_ohm'] - case['wire_ohm']:.9g}")
            tau = agg["ramp_s"] if agg["ramp_s"] > 0 else 1e-13
            lines.append(f"V{prefix} {src} 0 EXP(0 {agg['swing_v']:.9g} {start:.9g} {tau:.9g} 1 {tau:.9g})")
            for r, node in enumerate(dict.fromkeys(watch)):
                name = f"m{c}_{k}_{r}"
                lines.append(f".meas tran {name} MAX v({n(node)})")
                probes[c].setdefault(node, []).append(name)
            stop = max(stop, start + 20 * tau + 10 * (case["holding_ohm"]) * total)
    return "\n".join(lines), probes, stop


def tighten(cases, spef, folder, run, *, reach, chunk=25, workers=1, seconds=SIMULATION_SECONDS):
    """The linear RC bound (linear_deck) for core cases pending after the resistive bound, in
    chunked decks side by side; a case within every receiver's margin passes ("linear bound"),
    the rest stay pending for the full deck. A case with steeper measured aggressor edges
    (measured_ramp_s) passes only where the same bound at those edges, in decks of their own,
    holds too; so does a case judge() held at tier 1 for them (liberty_edge_pass "bound"). The
    Liberty-edge decks and every bound_v are exactly what they are without measured edges.
    Returns run statistics."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    run = bounded(run, None if seconds is None else time.monotonic() + seconds)

    def eligible(c):
        return (not c.get("endpoint_gaps") and c["holding_basis"] in (HOLDING_LABEL, DECLARED_LABEL)
                and not c["rc_bound"].get("error") and spef["nets"][c["net"]]["driver"])
    todo = [c for c in cases if c.get("reason") == "pending" and not c.get("liberty_edge_pass") and eligible(c)]
    todo.sort(key=lambda c: (c["holding_ohm"] or 0) * (spef["nets"][c["net"]]["ground_f"]
                                                       + sum(spef["nets"][c["net"]]["coupling_f"].values()))
              + 20 * max((a["ramp_s"] for a in c["aggressors"]), default=0))
    groups = [todo[i:i + chunk] for i in range(0, len(todo), chunk)]

    def one(indexed, measured=False):
        index, group = indexed
        text, probes, stop = linear_deck([_measured_edges(c) for c in group] if measured else group, spef)
        place = folder / f"linear_{'measured_' if measured else ''}{index:04d}"
        place.mkdir(parents=True, exist_ok=True)
        path = place / "linear.sp"
        path.write_text(text + f"\n.option method=gear\n.tran {stop / LINEAR_STEPS:.6g} {stop:.6g} 0 {stop / LINEAR_STEPS:.6g}\n.end\n")
        process = run(["ngspice", "-b", path], place)
        if process is None or process.returncode:
            return group, probes, None
        values = {m.lower(): float(v) for m, v in
                  re.findall(r"^\s*(m\d+_\d+_\d+)\s*=\s*([-+\d.eE]+)", process.stdout or "", re.M)}
        return group, probes, values

    def node_peaks(bound, names_by_node, values):
        peaks = {}
        for node, names in names_by_node.items():
            found = [values.get(name) for name in names]
            if None in found:
                return None
            # The deck takes each aggressor's OpenSTA edge, so like the resistive value it
            # bounds nothing alone; the charge-sharing bound under it is the proof (rc_bound).
            peaks[node] = max(LINEAR_ALLOWANCE * sum(max(v, 0.0) for v in found), bound.get("charge_sharing_v", 0.0))
        return peaks
    started, decided = time.monotonic(), 0
    steeper = [c for c in cases if c.get("liberty_edge_pass") == "bound" and eligible(c)]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for group, probes, values in pool.map(one, enumerate(groups)):
            if values is None:
                continue
            for c, case in enumerate(group):
                peaks = node_peaks(case["rc_bound"], probes[c], values)
                if peaks is None:
                    continue
                root = spef["nets"][case["net"]]["driver"]["node"]
                case["linear_bound"] = {"nodes": peaks, "driver_v": peaks.get(root)}
                for r in case["receivers"]:
                    r["bound_v"] = min(x for x in (r["bound_v"], peaks.get(r["node"])) if x is not None)
                case["bound_v"] = max(r["bound_v"] for r in case["receivers"])
                linear_driver = case["holding_basis"] == DECLARED_LABEL  # a declared resistance is linear
                if (linear_driver or peaks.get(root, math.inf) <= reach) and all(r["bound_v"] <= r["margin_v"] for r in case["receivers"]):
                    if any("measured_ramp_s" in a for a in case["aggressors"]):
                        case["liberty_edge_pass"] = "linear_bound"
                        steeper.append(case)
                        continue
                    _set(case, "PASS", "linear_bound", "linear RC bound below margin")
                    decided += 1
        measured_groups = [steeper[i:i + chunk] for i in range(0, len(steeper), chunk)]
        for group, probes, values in pool.map(lambda item: one(item, measured=True), enumerate(measured_groups)):
            for c, case in enumerate(group):
                bound = case["measured_edge_bound"]
                peaks = None if values is None else node_peaks(bound, probes[c], values)
                if peaks is not None:
                    root = spef["nets"][case["net"]]["driver"]["node"]
                    case["measured_edge_linear_bound"] = {"nodes": peaks, "driver_v": peaks.get(root)}
                    tight = {r["node"]: min(bound["nodes"].get(r["node"], math.inf), peaks.get(r["node"], math.inf))
                             for r in case["receivers"]}
                    if ((case["holding_basis"] == DECLARED_LABEL or peaks.get(root, math.inf) <= reach)
                            and all(tight[r["node"]] <= r["margin_v"] for r in case["receivers"])):
                        del case["liberty_edge_pass"]
                        _set(case, "PASS", "linear_bound", "linear RC bound below margin, also at the steeper measured "
                             "aggressor edges")
                        decided += 1
                        continue
                _set(case, "NOT_MEASURED", "pending", MEASURED_EDGE_HELD % case["liberty_edge_pass"])
    return {"pending": len(todo), "decks": len(groups), "passed": decided,
            "measured_edge_decks": len(measured_groups), "seconds": time.monotonic() - started}


def summary(cases, voltage):
    ranked = sorted(cases, key=lambda c: c["peak_v"], reverse=True)
    core = [c for c in cases if c["scope"] == "core"]
    failures = [c for c in core if c["verdict"] == "FAIL"]
    sequential = [c for c in failures if any(r["state_changing_input"] for r in c.get("failing_receivers", []))]
    unresolved = [c for c in core if c["verdict"] == "NOT_MEASURED"]
    simulated = [c for c in cases if (c.get("simulation") or {}).get("receiver_max_v") is not None]
    def level(c):
        return c["simulation"].get("receiver_level_max_v", c["simulation"]["receiver_max_v"])
    worst = max((c for c in simulated if c["margin_v"] is not None),
                key=lambda c: level(c) - c["margin_v"], default=None)
    bases = {}
    for case in core:
        for receiver in case.get("receivers", []):
            key = receiver.get("margin_basis") or "none"
            bases[key] = bases.get(key, 0) + 1
    reasons = {}
    for case in unresolved:
        reasons[case["reason"]] = reasons.get(case["reason"], 0) + 1
    observed = {}
    for case in cases:
        if case["verdict"] == "OBSERVED":
            observed[case["scope"]] = observed.get(case["scope"], 0) + 1
            if case["scope"] == "pad" and not case.get("only_pads_receive"):
                # A round prepared when any pad on a net left it unjudged: a core cell may receive this one.
                reasons["pad_net_not_judged"] = reasons.get("pad_net_not_judged", 0) + 1
    return {"victims": len({c["net"] for c in cases}), "cases": len(cases),
            "judged": sum(c["verdict"] != "NOT_APPLICABLE" for c in core),
            "not_applicable_list": [_brief(c) for c in core if c["verdict"] == "NOT_APPLICABLE"],
            "observed": sum(observed.values()), "observed_by_scope": observed,
            # The nets the row does not judge, each at its highest linear peak, and the judged nets a pad holds.
            "observed_nets": {c["net"]: {"driver": c["driver"], "state": c["state"], "peak_v": c["peak_v"],
                                         "receivers": sorted({f"{s['cell']}/{s['pin']}" for s in c["sinks"]})}
                              for c in reversed(ranked) if c["verdict"] == "OBSERVED"},
            "pad_driven_nets": sorted({c["net"] for c in core if c.get("pad_driven")}),
            # Judged cases with a deck that drove a neighbour by a model of its pad (simulate_case).
            "pad_model_list": [{"net": c["net"], "state": c["state"], "verdict": c["verdict"], "pad_models": pads}
                                 for c in core if (pads := modelled_pads(c.get("simulation")))],
            "uncoupled": sum(c["reason"] == "uncoupled" for c in core),
            "safe_by_bound": sum(c["reason"] in ("bound", "linear_bound") for c in core),
            "safe_by_linear_bound": sum(c["reason"] == "linear_bound" for c in core),
            "simulated": len(simulated),
            "passed_by_simulation": sum(c["verdict"] == "PASS" and c["reason"] == "simulated" for c in core),
            "not_measured": len(unresolved), "unresolved_by_reason": reasons,
            "unresolved_list": [_brief(c) for c in unresolved[:50]],
            # Every case standard B left inside its guard band (the unresolved list above is capped): the
            # near-margin victims the repair loop upsizes although they did not FAIL.
            "guard_band_list": [{k: c.get(k) for k in ("net", "state", "driver", "margin_v", "margin_basis")}
                                for c in unresolved if c["reason"] == "distributed_guard_band"],
            "worst_simulated": None if worst is None else {
                "net": worst["net"], "state": worst["state"], "bound_v": worst["bound_v"],
                "simulated_receiver_v": worst["simulation"]["receiver_max_v"],
                "simulated_receiver_level_v": level(worst), "margin_v": worst["margin_v"],
                "margin_basis": worst["margin_basis"], "verdict": worst["verdict"]},
            "margin_quantity": MARGIN_QUANTITY, "receiver_margin_bases": bases,
            "violations": len(failures),
            "state_changing_violations": len(sequential),
            "peak_max_v": ranked[0]["peak_v"] if ranked else 0.0,
            "peak_max_ratio": (ranked[0]["peak_v"] / voltage) if ranked and voltage else None,
            "macro_internal_receivers": [{"net": c["net"], "state": c["state"], **r}
                                         for c in core for r in c.get("receivers", []) if "internal_cell" in r],
            "worst": [_brief(c) for c in ranked[:20]],
            "violation_list": [{**_brief(c), "failing_receivers": c.get("failing_receivers"),
                                "aggressor_nets": [a["net"] for a in c["aggressors"]]}
                               for c in sequential + [c for c in failures if c not in sequential]],
            **_standard_b_summary(cases)}


def linear_peaks(corners):
    """Observation, never a verdict: every core net's linear peak (engine_tcl, summed over its aggressors)
    against its weakest receiver margin, at the worst state and corner. `corners` is [(corner, cases,
    annotation_gaps())]. It is complete once the extraction is analysed, before any transistor deck runs, so
    a route that brought nets beside new neighbours is seen first. A net with any case that lacks a driver,
    complete parasitics, a peak or a margin is named under `not_measured` with the reasons."""
    worst, missing, drivers = {}, {}, {}
    for corner, cases, annotation in corners:
        for case in cases:
            if case.get("scope") != "core" or case.get("verdict") == "NOT_APPLICABLE":
                continue
            peak, margins = case.get("peak_v"), [r.get("margin_v") for r in case.get("receivers") or []]
            reason = ("no driver" if not (case.get("driver") or case.get("declared_driver")) else
                      "SPEF block incomplete" if not case.get("spef_complete") else
                      "not annotated by the SPEF" if not case.get("annotated", True) else
                      "no linear peak" if peak is None or not math.isfinite(peak) else
                      "no receiver margin" if not margins or any(not m or m < 0 for m in margins) else None)
            if reason:
                missing.setdefault(case["net"], set()).add(reason)
                continue
            row = {"net": case["net"], "state": case["state"], "corner": corner, "peak_v": peak,
                   "margin_v": min(margins), "peak_over_margin": peak / min(margins), "driver": case["driver"]}
            if case["net"] not in worst or row["peak_over_margin"] > worst[case["net"]]["peak_over_margin"]:
                worst[case["net"]] = row
        annotation = annotation or {}
        if annotation.get("checked") is False or annotation.get("unannotated_core_drivers"):
            drivers[corner] = annotation
    rows = sorted(worst.values(), key=lambda row: (-row["peak_over_margin"], row["net"]))
    return {"basis": "linear peak / receiver margin; observation only, no net passes or fails on it",
            "nets": len(worst.keys() | missing.keys()), "nets_not_measured": len(missing),
            "nets_above_margin": sum(row["peak_over_margin"] > 1 for row in rows),
            "not_measured": {net: sorted(reasons) for net, reasons in sorted(missing.items())},
            # Drivers whose net the SPEF does not hold at all: no case, so no peak.
            "unannotated": drivers, "peaks": rows}


BOUND_PASSES = ("bound", "linear_bound")


def contradicted_nets(case_groups, correlation=None):
    """Nets whose bound a simulation contradicted: a tier-2 receiver above its bound (or window
    bound) while within its margin, or a spot-check deck above the bound."""
    nets = {c["net"] for cases in case_groups for c in cases if c.get("bound_exceeded")}
    nets |= {r["net"] for r in (correlation or {}).get("rows", []) if r.get("bounds") is False}
    return nets


def reopen_bound_passes(cases, nets):
    """Fail closed: a case of a net whose bound was contradicted is never passed on a bound
    alone. Its bound passes become pending for simulation; returns those cases."""
    reopened = [c for c in cases if c["net"] in nets and c.get("verdict") == "PASS" and c.get("reason") in BOUND_PASSES]
    for case in reopened:
        _set(case, "NOT_MEASURED", "pending", "the net's bound was contradicted by a simulation: decided by simulation")
        case["reopened_bound_pass"] = True
    return reopened


def _brief(case):
    return {k: case.get(k) for k in ("net", "state", "scope", "driver", "peak_v", "bound_v", "margin_v",
                                     "margin_basis", "verdict", "reason", "verdict_basis", "holding_ohm",
                                     "holding_basis", "wire_ohm", "total_f")} | {
        "aggressors": len(case["aggressors"]),
        "coupling_f": sum(a["cc_f"] for a in case["aggressors"]),
        "simulated_v": (case.get("simulation") or {}).get("receiver_max_v"),
        **({"aggressor_model": case["simulation"]["aggressor_model"]}
           if (case.get("simulation") or {}).get("aggressor_model") else {}),
        **({"pad_models": pads} if (pads := modelled_pads(case.get("simulation"))) else {}),
        **({"endpoint_gaps": case["endpoint_gaps"]} if case.get("endpoint_gaps") else {}),
        **({"standard_b": _standard_b_brief(case["standard_b"])} if case.get("standard_b") else {})}


def _standard_b_brief(record):
    return {**{k: record.get(k) for k in ("tier", "verdict", "decided_by", "screen_v", "max_level_v", "decks", "legality")},
            **({"screen_excluded": record["screen_excluded"]} if record.get("screen_excluded") else {}),
            **({"candidate": record["candidate"]} if record.get("candidate") else {})}


def _standard_b_summary(cases):
    """Standard B's per-corner account: the declared guards and their source, and per case the tier that
    decided it (a reader sees that each PASS rests on a calibrated method, not on a proof)."""
    decided = [c for c in cases if c.get("standard_b")]
    if not decided:
        return {}
    counts = {}
    for case in decided:
        key = f"{case['standard_b']['tier']}:{case['verdict']}"
        counts[key] = counts.get(key, 0) + 1
    return {"standard_b": {"guards": decided[0]["standard_b"]["guards"],
                           "statement": "PASS here rests on the owner's declared guard bands over a calibrated "
                                        "method (standard B), not on a proof; a decision-tier PASS names the numerics "
                                        "that decided it (REF-B, or the PDK's candidate with its band and clearance)",
                           "by_tier_and_verdict": dict(sorted(counts.items())),
                           "cases": [_brief(c) for c in decided]}}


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


def drive_plan(cell, pin_name, target, *, toggle, fixed=None, also=(), transient_hold=False):
    """Input levels so that `pin_name` reaches `target` (and, for a toggle, starts at the
    opposite value).  Returns {"static": {pin: v}, "before": {pin: v}, "after": {pin: v},
    "clock": (pin, inactive, active) or None} or None when the cell is not modelled.
    `fixed` {pin: 0/1}: inputs the netlist ties to a constant; a plan never sets them otherwise. A tied
    input is a constant, not a degree of freedom: only the free inputs are enumerated (at most 8), and
    the plan carries every tied input at its tie, so a cell with many tied control pins (an IO pad) is planned."""
    fixed = fixed or {}
    pin = cell["pins"][pin_name]
    inputs = sorted(p for p, a in cell["pins"].items() if a["direction"] in ("input", "inout")
                    and p != pin_name)
    tied = {p: v for p, v in fixed.items() if p in inputs}
    free_inputs = [p for p in inputs if p not in tied]
    if ((toggle or transient_hold) and not also and cell["state"] == {"_unsupported": "statetable"}
            and len(inputs) == 2 and not pin.get("function") and not pin.get("three_state")
            and pin["direction"] == "output"
            and all(cell["pins"][p]["direction"] == "input" for p in inputs)):
        # Try an enabled clock edge on the actual subcircuit. The timing arcs identify
        # the stimulus, not a Boolean function: require the requested output crossing.
        clocks = [p for p in inputs if cell["pins"][p].get("clock")]
        if len(clocks) == 1:
            clock, = clocks
            enable, = set(inputs) - {clock}
            arcs = {a.get("type") for a in cell["pins"][enable].get("arcs", ()) if a.get("related") == clock}
            if (clock not in tied and tied.get(enable, 1) and {"setup_rising", "hold_rising"} <= arcs
                    and any(a.get("related") == clock and a.get("type") == "combinational"
                            for a in pin.get("arcs", ()))):
                if not toggle:
                    # A high hold needs a real rising edge after the enable has settled.
                    return {"before": {clock: 0, enable: 1}, "after": {clock: target, enable: 1},
                            "clock": None, "preload": True}
                return {"before": {clock: 1 - target, enable: 1}, "after": {clock: target, enable: 1},
                        "clock": None, "precharge": None if target else clock}
    if cell["state"].get("_unsupported") or len(free_inputs) > 8 or not pin.get("function"):
        return None
    flops = [s for k, s in cell["state"].items() if k != "_names" and isinstance(s, dict)
             and s.get("kind") == "ff"]
    names = cell["state"].get("_names", [[]])
    if any(isinstance(s, dict) and s.get("kind") == "latch" for s in cell["state"].values()):
        # A single transparent D latch can hold either rail or launch a data
        # edge with its gate held open. Keep the actual transistor cell.
        if (also or flops or len(names) != 1 or len(names[0]) not in (1, 2) or len(inputs) != 2
                or pin["direction"] != "output" or pin.get("three_state") or pin["function"] not in names[0]
                or len(set(names[0])) != len(names[0]) or set(names[0]).intersection(inputs)
                or any(cell["pins"][p]["direction"] != "input" for p in inputs)):
            return None
        latch = cell["state"][names[0][0]]
        data = latch.get("data_in")
        if data not in inputs or set(latch) != {"kind", "data_in", "enable"}:
            return None
        gate, = set(inputs) - {data}
        if latch["enable"] not in (gate, "!" + gate):
            return None
        active = int(latch["enable"] == gate)
        level = target ^ (pin["function"] != names[0][0])
        if tied.get(gate, active) != active or (data in tied and (toggle or tied[data] != level)):
            return None
        return {"before": {data: level ^ toggle, gate: active}, "after": {data: level, gate: active},
                "clock": None, "sequential": True}
    if also:
        outputs = [cell["pins"][p] for p in (pin_name, *also)]
        if (not toggle or cell["state"] or any(p["direction"] != "output" or p.get("three_state")
                                                or not p.get("function") for p in outputs)):
            return None
        # One physical instance needs a common pair of input vectors. A single
        # input flip need not exist even when both output transitions are possible.
        levels = {}
        for vector in itertools.product((0, 1), repeat=len(free_inputs)):
            values = {**tied, **dict(zip(free_inputs, vector))}
            bits = {evaluate(p["function"], values) for p in outputs}
            if len(bits) == 1:
                levels.setdefault(bits.pop(), values)
            if len(levels) == 2:
                return {"before": levels[1 - target], "after": levels[target], "clock": None}
        return None
    if not flops:
        for vector in itertools.product((0, 1), repeat=len(free_inputs)):
            values = {**tied, **dict(zip(free_inputs, vector))}
            if evaluate(pin["function"], values) != target:
                continue
            if not toggle:
                return {"static": values, "clock": None}
            for flip in free_inputs:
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
    others = [p for p in free_inputs if p != clock]
    levels = {}
    for state in (0, 1):
        variables = {state_names[0]: state, **({state_names[1]: 1 - state} if len(state_names) > 1 else {})}
        # Load `state` from the opposite one: an enable flop's next_state reads its own state
        # (sky130 edfxtp: "(D&DE) | (IQ&!DE)").
        held = {state_names[0]: 1 - state, **({state_names[1]: state} if len(state_names) > 1 else {})}
        for vector in itertools.product((0, 1), repeat=len(others)):
            values = {**{p: v for p, v in tied.items() if p != clock}, **dict(zip(others, vector))}
            if any(flop.get(k) and evaluate(flop[k], {**held, **values, clock: 0}) for k in ("clear", "preset")):
                continue
            if evaluate(flop["next_state"], {**held, **values, clock: 0}) == state:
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

#: Source corners are written on this time grid (s). Two corners of different sources 0.05 fs
#: apart (one aggressor's ramp end, another's start, from the alignment arithmetic) stopped
#: ngspice with "timestep too small" under Gear, Trap and KLU alike; 1 fs apart, or coincident,
#: the same deck completes (PWM4 nom_ss captured_frame[3], review r2). A corner moves < 0.5 fs.
STIMULUS_GRID_S = 1e-15


def on_stimulus_grid(text):
    """Every PWL corner time and EXP delay in `text` rounded to STIMULUS_GRID_S (suffixed
    literals such as 0.5n are already on it)."""
    def grid(token):
        if not re.fullmatch(r"[-+]?[\d.]+(?:[eE][-+]?\d+)?", token):
            return token
        return f"{round(float(token) / STIMULUS_GRID_S) * STIMULUS_GRID_S:.9g}"

    def pwl(match):
        values = match[1].split()
        values[0::2] = [grid(v) for v in values[0::2]]
        return f"PWL({' '.join(values)})"

    def exp(match):
        values = match[1].split()
        for i in (2, 4):  # td1, td2
            if i < len(values):
                values[i] = grid(values[i])
        return f"EXP({' '.join(values)})"
    return re.sub(r"EXP\(([^)]*)\)", exp, re.sub(r"PWL\(([^)]*)\)", pwl, text))


#: Two sources that start a ramp at the same instant and end it within this fraction of the shorter
#: of the two ramps are one edge: the later end is written at the earlier one. The ramps come from
#: OpenSTA slews that differ by a few femtoseconds between two clock pins (71.952 and 71.973 ps), far
#: below the accuracy of the slew itself and of the 0.3 % retry tolerance. ngspice restarts at a tenth
#: of the gap after each breakpoint, and Subservient IC net987 and _core_port_3[7] pad decks (gaps
#: 3-38 fs) then stopped with "timestep too small" in the retry; `.option minbreak` did not help
#: because the kink is still there. A deck-construction setting, not a verdict limit.
RAMP_END_MERGE = 1e-3

_PWL_SOURCE = re.compile(r"(V\S*\s+\S+\s+\S+\s+PWL\()([^)]*)(\).*)", re.I)


def _spice_seconds(token):
    return float(token[:-1]) * 1e-9 if token[-1:] in "nN" else float(token)


def merge_close_ramp_ends(text):
    """`text` with the final ramp end of a PWL source moved onto the earlier end of another source that
    starts its final ramp at the same instant, when the two ends differ by at most RAMP_END_MERGE of the
    shorter ramp. Starts, levels, ramps further apart and every other line stay byte for byte."""
    lines = text.split("\n")
    groups = {}
    for index, line in enumerate(lines):
        match = _PWL_SOURCE.fullmatch(line)
        values = match[2].split() if match else []
        if len(values) < 4 or len(values) % 2:
            continue
        try:
            times = [_spice_seconds(v) for v in values[0::2]]
            levels = [float(v) for v in values[1::2]]
        except ValueError:
            continue
        if times[-1] > times[-2] and levels[-1] != levels[-2]:
            groups.setdefault(times[-2], []).append((times[-1], index, match, values))
    for start, ramps in groups.items():
        anchor = None
        for end, index, match, values in sorted(ramps, key=lambda ramp: ramp[:2]):
            if anchor is not None and end > anchor and end - anchor <= RAMP_END_MERGE * (anchor - start):
                values[-2] = f"{anchor:.9g}"
                lines[index] = match[1] + " ".join(values) + match[3]
            elif anchor is None or end > anchor:
                anchor = end
    return "\n".join(lines)


def _node(name):
    return "n_" + re.sub(r"[^A-Za-z0-9_]", "_", name)


def _victim_inputs(cell, drv, target_low, plan, pins):
    """(free, kept): the victim driver's other pins on nets of the deck, and those deck() keeps on their nets
    (they cannot change the held output under the plan's static inputs)."""
    free = sorted(p for p in pins if p != drv["pin"])
    return free, (holding_independent(cell, drv["pin"], 0 if target_low else 1, free, (plan or {}).get("static"))
                  if free else [])


def victim_kept_inputs(case, spef, libs, ports):
    """Only the pins wired in this scenario contribute to its screen capacitance."""
    if "hold_scenario" in case:
        return case["hold_scenario"]["kept"]
    scenarios = victim_hold_scenarios(case, spef, libs, ports)
    return scenarios[0][1] if scenarios else []


def victim_hold_scenarios(case, spef, libs, ports):
    """[(plan, kept)] of the victim driver (hold_scenarios) for a case with a full-load deck whose driver has inputs
    on the deck's wired nets; [] otherwise (a declared-drive victim, no such input)."""
    if not case.get("endpoint_gaps"):
        return []
    nets = spef["nets"]
    drv = (nets.get(case["net"]) or {}).get("driver")
    if not drv:
        return []  # deck_gap diagnoses a missing driver
    if drv.get("declared_ohm"):
        return []
    stepped = stepped_aggressors(case, spef, libs, ports)
    wired = [net for net in [case["net"]] + [a["net"] for a in case["aggressors"]] if net not in stepped]
    pins = {sink["pin"]: sink["node"] for net in wired for sink in (nets.get(net) or {}).get("sinks", ())
            if sink.get("inst") is not None and sink["inst"] == drv.get("inst")}
    if not pins:
        return []
    _, cell = _cell(libs, drv["cell"])
    return hold_scenarios(cell, drv, case["state"] == "low", netlist_ties(spef, libs, drv), case.get("holding_vectors"),
                          pins)


def hold_scenarios(cell, drv, target_low, ties, vectors, pins):
    """Every logically consistent way the victim driver holds its output while the deck's aggressors switch, as
    [(plan, kept)]: first the plan of _victim_plan with its kept inputs (the deck's default), then one scenario per
    prime implicant of "output = held level" over the untied inputs (_held_implicants) that leaves at least one
    in-deck input (`pins`) free: those inputs stay on their nets and switch with them (the gate path into the held
    output), the implicant's inputs are pinned, and every other input takes the levels of the weakest measured
    holding vector that agrees with the implicant (all 0 without measured vectors). An implicant that leaves no
    in-deck input free is a static hold, held at least as weakly by the weakest vector; of the scenarios with the
    same free inputs only the weakest hold is kept, and a scenario equal to an earlier one is not repeated.
    A sequential driver, a tie conflict, or a driver with no in-deck input has only the first scenario."""
    plan, conflict = _victim_plan(cell, drv, target_low, ties, vectors)
    free, kept = _victim_inputs(cell, drv, target_low, plan, pins)
    scenarios = [(plan, kept)]
    if conflict or not free or not plan or plan.get("sequential") or "static" not in plan:
        return scenarios
    known = [] if not vectors or any(ohm is None for _, ohm in vectors) else [
        (ohm, values) for values, ohm in vectors if all(values.get(p, v) == v for p, v in (ties or {}).items())]
    weakest = {}
    for implicant in _held_implicants(cell, drv["pin"], 0 if target_low else 1, ties):
        toggling = tuple(p for p in free if p not in implicant)
        if not toggling:
            continue
        matching = [(ohm, values) for ohm, values in known if all(values.get(p) == v for p, v in implicant.items())]
        ohm, values = max(matching, key=lambda item: item[0]) if matching else (None, {})
        static = {p: values.get(p, 0) for p in plan["static"]}
        static.update(ties or {})
        static.update(implicant)
        if toggling not in weakest or (ohm is not None and (weakest[toggling][0] is None or ohm > weakest[toggling][0])):
            weakest[toggling] = (ohm, static)
    for toggling, (_, static) in weakest.items():
        if not any(set(k) == set(toggling) and all(other["static"].get(p) == v for p, v in static.items()
                                                    if p not in toggling) for other, k in scenarios):
            scenarios.append(({"static": static, "clock": None}, list(toggling)))
    return scenarios


def _held_implicants(cell, pin_name, target, ties):
    """The prime implicants of "`pin_name` = `target`" (and the output enabled, for a three-state pin) over the
    cell's untied inputs, each as {pin: level}; [] for a sequential cell, more than 8 untied inputs, or a function
    that cannot be evaluated."""
    pin = cell["pins"].get(pin_name) or {}
    inputs = sorted(p for p, a in cell["pins"].items() if a["direction"] in ("input", "inout") and p != pin_name)
    fixed = tuple(sorted((p, v) for p, v in (ties or {}).items() if p in inputs))
    free = tuple(p for p in inputs if p not in dict(fixed))
    if (not pin.get("function") or len(free) > 8
            or any(isinstance(s, dict) for k, s in cell["state"].items() if k != "_names")):
        return []
    return [{p: v for p, v in zip(free, cube) if v is not None}
            for cube in _prime_cubes(pin["function"], pin.get("three_state"), free, fixed, target)]


@functools.lru_cache(maxsize=None)
def _prime_cubes(function, three_state, free, fixed, target):
    """Prime implicant cubes (one level or None per `free` input) of the held condition (see _held_implicants)."""
    try:
        holds = []
        for vector in itertools.product((0, 1), repeat=len(free)):
            values = {**dict(fixed), **dict(zip(free, vector))}
            holds.append(evaluate(function, values) == target
                         and (not three_state or evaluate(three_state, values) == 0))
    except (KeyError, IndexError, TypeError, ValueError):
        return ()
    n = len(free)

    def covered(cube):
        return all(holds[sum(bit << (n - 1 - i) for i, bit in enumerate(vector))]
                   for vector in itertools.product(*[(0, 1) if v is None else (v,) for v in cube]))
    implicants = {cube for cube in itertools.product((None, 0, 1), repeat=n) if covered(cube)}
    return tuple(cube for cube in itertools.product((None, 0, 1), repeat=n) if cube in implicants and not any(
        cube[:i] + (None,) + cube[i + 1:] in implicants for i in range(n) if cube[i] is not None))


def netlist_ties(spef, libs, driver):
    """{input pin: 0/1} of a deck cell's inputs that the routed netlist ties to a constant (tied_value)."""
    _, tcell = _cell(libs, driver.get("cell"))
    found = {p: tied_value(spef, libs, driver.get("inst"), p) for p, a in (tcell or {"pins": {}})["pins"].items()
             if a["direction"] in ("input", "inout")}
    return {p: v for p, v in found.items() if v is not None}


def _victim_plan(cell, drv, target_low, ties, vectors=None):
    """(plan, tie_conflict): the victim driver's holding plan with the netlist ties fixed (deck() and the screen
    share it); when the ties leave no holding assignment, the plan of the free cell and tie_conflict True.
    A combinational driver is held by its WEAKEST holding input vector among those the ties allow: the one with
    the largest holding chord in `vectors` ([[input levels, ohm], ...] of every holding vector, the case's
    holding_vectors from hold_resistance), the same basis as the screen's holding chord. Without measured vectors
    (or none the ties allow) the plan is the first holding vector, as before."""
    plan = drive_plan(cell, drv["pin"], 0 if target_low else 1, toggle=False, fixed=ties, transient_hold=True)
    conflict = plan is None
    if plan is None:
        plan = drive_plan(cell, drv["pin"], 0 if target_low else 1, toggle=False)
    if plan is not None and plan.get("sequential"):
        plan = {**plan, "before": plan["after"]}
    elif plan is not None and not conflict and not plan.get("preload"):
        weakest = weakest_holding_vector(vectors, ties)
        if weakest is not None:
            plan = {"static": weakest, "clock": None}
    return plan, conflict


def weakest_holding_vector(vectors, ties):
    """The input levels of the holding vector with the largest chord among those that keep every netlist tie, or
    None (no measured vector, or a vector the characterization could not measure: the weakest is then unknown)."""
    if not vectors or any(ohm is None for _, ohm in vectors):
        return None
    allowed = [(ohm, values) for values, ohm in vectors
               if all(values.get(pin, level) == level for pin, level in (ties or {}).items())]
    if not allowed:
        return None
    return dict(max(allowed, key=lambda item: item[0])[1])  # the first of equal chords (max keeps the first)


def holding_independent(cell, pin_name, target, free, plan_static):
    """The `free` inputs whose values cannot change `pin_name` from `target` under the plan's static inputs:
    each one may take either value with the others at the plan, and all of them together for every
    combination (combinational Liberty function, evaluated). [] for a sequential cell, no static plan, or a
    function that cannot be evaluated."""
    pin = cell["pins"].get(pin_name) or {}
    if (not plan_static or not pin.get("function")
            or any(isinstance(s, dict) for k, s in cell["state"].items() if k != "_names")):
        return []
    # A three-state output (Liberty three_state: high impedance while the expression is true) is held only while
    # enabled: an input that can disable it can change the held state.
    enabled = (lambda values: evaluate(pin["three_state"], values) == 0) if pin.get("three_state") else (lambda values: True)
    try:
        kept = [p for p in free if p in plan_static
                and evaluate(pin["function"], {**plan_static, p: 1 - plan_static[p]}) == target
                and enabled({**plan_static, p: 1 - plan_static[p]})]
        if all(evaluate(pin["function"], {**plan_static, **dict(zip(kept, values))}) == target
               and enabled({**plan_static, **dict(zip(kept, values))})
               for values in itertools.product((0, 1), repeat=len(kept))):
            return kept
    except (KeyError, IndexError, TypeError):
        pass
    return []


def tied_value(spef, libs, inst, port):
    """1 or 0 when the routed netlist ties this input of `inst` to a constant (its net's driver is a cell whose
    Liberty function is the constant, e.g. a tie-high / tie-low cell), else None."""
    net = spef["node_net"].get(f"{inst}{spef.get('divider', ':')}{port}") if inst else None
    driver = ((spef["nets"].get(net) or {}).get("driver") or {}) if net else {}
    _, cell = _cell(libs, driver.get("cell")) if driver.get("cell") else (None, None)
    pin = (cell or {"pins": {}})["pins"].get(driver.get("pin")) or {}
    function = (pin.get("function") or "").strip()
    return int(function) if function in ("0", "1") else None


def _shared_aggressors(case, spef):
    groups = {}
    if case.get("endpoint_gaps"):
        for agg in case["aggressors"]:
            driver = _switching(spef["nets"][agg["net"]]["driver"])
            if driver.get("inst"):
                groups.setdefault(driver["inst"], {})[agg["net"]] = driver
    return {inst: group for inst, group in groups.items() if len(group) > 1}


def _output_copies(case, spef, libs):
    """Independent real drivers for a held sibling or a tie preventing a joint edge.
    Loads remain keyed by the original instance. Only one copy drives each output."""
    nets = spef.get("nets") or {}
    if not case.get("endpoint_gaps") or any(n not in nets for n in [case["net"], *(a["net"] for a in case["aggressors"])]):
        return {}  # No deck exists for a net without an extracted block.
    victim = (nets[case["net"]].get("driver") or {}).get("inst")
    copies = {}
    for agg in case["aggressors"]:
        driver = _switching(nets[agg["net"]].get("driver")) or {}
        if victim and driver.get("inst") == victim:
            copies[agg["net"]] = victim
    for inst, group in _shared_aggressors(case, spef).items():
        first, *others = group.values()
        if not first.get("cell") or inst == victim:
            continue
        ties = _ties_of(spef, libs, first)
        if ties:
            _, cell = _cell(libs, first["cell"])
            if drive_plan(cell, first["pin"], int(case["state"] == "low"), toggle=True,
                          fixed=ties, also=[d["pin"] for d in others]) is None:
                copies.update(dict.fromkeys(group, inst))
    return copies


def deck(case, spef, libs, cells_path, models_path, power, ground, ports, *, t_switch, shifts,
         slews=None, ideal=False, offsets=None, near_step=frozenset()):
    """A transient deck: real cells for the victim driver and its receivers, the full SPEF RC
    of the victim and its coupling; every aggressor as its real driver cell with its wire RC
    when the cell has a PDK subcircuit and a drive plan (and not `ideal`), else as an ideal
    source with the aggressor's own edge (OpenSTA's transition as an exponential edge) applied
    straight to the coupling capacitors, its wire left out. Measured against real drivers, an
    ideal source at the driver node gave smaller bumps (review a11); at the coupling nodes,
    the construction of the linear bound, it was never below the real driver. `offsets`
    {aggressor net: s} moves an aggressor's aligned edge by that much (window_bound). `near_step`: aggressor
    nets that are a near step at the coupling capacitors (stepped_aggressors)."""
    nets = spef["nets"]
    lines = [f"* glitch correlation: victim {case['net']} held {case['state']}",
             f".include {models_path}", f".include {cells_path}", BINNING]
    vdd = core_supply(libs)
    lines += [f"VSUP vdd 0 {vdd}", ".option method=gear"]
    involved = [case["net"]] + [a["net"] for a in case["aggressors"]]
    target_low = case["state"] == "low"
    stepped = set() if ideal else stepped_aggressors(case, spef, libs, ports) | set(near_step)
    sourced = {a["net"]: f"asrc_{k}" for k, a in enumerate(case["aggressors"]) if ideal or a["net"] in stepped}
    wired = [net for net in involved if net not in sourced]
    edge = stimulus_edge_s(libs)
    sources = 0

    def source(node, value_before, value_after, at, ramp=None, rail=vdd):
        nonlocal sources
        sources += 1
        ramp = ramp or edge
        v0, v1 = value_before * rail, value_after * rail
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

        def rail(port):
            """Logic-high level of an input pin: the voltage of the supply its Liberty pin is related to (an IO
            cell's VDDIO-domain pins and PAD swing to VDDIO, not to the core supply), else the core supply."""
            related = (cell["pins"].get(port) or {}).get("related_power")
            if related in (None, power, ground):
                return vdd
            level = lib.get("supplies", {}).get(related)
            return level if level and level > 0 else vdd
        nodes = []
        # An unconnected output of this instance that drives a top-level port (an IO pad's PAD) carries the load
        # the constraints declare on that port (set_load); without one, the netlist's ties are not applied to the
        # instance (an enabled pad output would drive a floating node) and the deck says so.
        floating = {}
        for port in port_order:
            if port in connections or cell["pins"].get(port, {}).get("direction") not in ("output", "inout"):
                continue
            net = spef["node_net"].get(f"{inst}{spef.get('divider', ':')}{port}") if inst else None
            names = [_plain(n) for n in (spef["nets"].get(net) or {}).get("ports", [])] if net else []
            if inst and not names and _plain(f"{inst}/{port}") in (slews or {}).get("_port_pins", {}):
                names = [slews["_port_pins"][_plain(f"{inst}/{port}")]]  # a pad pin the core SPEF does not extract
            if inst and not names and net is None:
                if (slews or {}).get("_drivers", {}).get(_plain(f"{inst}/{port}"), (0, None))[0]:
                    floating[port] = None  # loads on a net that is neither extracted nor a port: unknown
                continue  # otherwise no load and no port on its net: nothing loads it
            if names:
                declared = [(slews or {}).get("_port_loads", {}).get(n) for n in names]
                floating[port] = max((d for d in declared if d is not None), default=None)
        tie_ok = all(v is not None for v in floating.values())
        # A load keeps its three-state outputs in high impedance (an IO pad's output stage disabled): what a deck net
        # sees of a load is its input loading, and an enabled output stage switching an off-deck node (the PAD) is
        # not a coupling path into the deck (it also stops ngspice). The other inputs keep their netlist ties.
        disabled = {}
        if plan is None:
            inputs = sorted(p for p, a in cell["pins"].items() if a["direction"] == "input")
            for port, attrs in sorted(cell["pins"].items()):
                expr = attrs.get("three_state")
                if not expr or port in connections or attrs.get("direction") not in ("output", "inout"):
                    continue
                used = [p for p in inputs if re.search(rf"(?<![\w]){re.escape(p)}(?![\w])", expr)]
                ties_now = {p: (tied_value(spef, libs, inst, p) if tie_ok else None) for p in used}
                for vector in sorted(itertools.product((0, 1), repeat=len(used)),
                                     key=lambda v: sum(t is not None and t != x for t, x in zip(ties_now.values(), v))):
                    with suppress(KeyError, IndexError, TypeError, ValueError):
                        if evaluate(expr, {**disabled, **dict(zip(used, vector))}) == 1:
                            disabled.update(zip(used, vector))
                            break
            if disabled:
                lines.append(f"* load_output_disabled {inst}: "
                             f"{','.join(f'{p}={v}' for p, v in sorted(disabled.items()))}: a load's three-state "
                             "outputs are held off; its input loading is what couples to the deck")
        if not tie_ok:
            lines.append(f"* tie_default {inst}: no declared load (set_load) on the port its "
                         f"{','.join(sorted(p for p, v in floating.items() if v is None))} drives")
        for port, load in floating.items():
            if load is not None:
                lines.append(f"CPORT_{name}_{port} {name}_{port} 0 {load * libs[0]['cap_f']:.9g}")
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
                if port not in cell["pins"] and port in lib.get("supplies", {}):
                    # A rail of the cell's own Liberty voltage map that the folding left (an IO cell's
                    # VDDIO, VDDA, VSSIO...): its declared level, reached by a 1 ns power-up ramp from 0. A
                    # DC start at full rail leaves the cell's level shifters without an operating point:
                    # ngspice failed DC and source stepping and the transient ran for tens of minutes.
                    level = lib["supplies"][port]
                    lines.append(f"VR_{name}_{port} {name}_{port} 0 " + (f"PWL(0 0 1n {level})" if level else "0"))
                    continue
                if port not in cell["pins"] and inst and (held := tied_value(spef, libs, inst, port)) is not None:
                    # A pin the Liberty reader does not parse (a bus such as an IO cell's DM[2:0]) that the
                    # routed netlist ties: held at its tie, not left to float.
                    lines.append(source(f"{name}_{port}", 0, held, None))
                    continue
                if plan is None:
                    if cell["pins"].get(port, {}).get("direction") == "input":
                        value = disabled[port] if port in disabled else (
                            tied_value(spef, libs, inst, port) if tie_ok else None) or 0
                        lines.append(source(f"{name}_{port}", 0, value, None, rail=rail(port)))
                    continue
                if port == plan.get("precharge"):
                    # Start low so the latch sees its enable before a falling test edge.
                    lines.append(f"VS_{name}_{port} {name}_{port} 0 PWL(0 0 0.5n 0 "
                                 f"{0.5e-9 + edge:.9g} {rail(port)} {at:.9g} {rail(port)} {at + ramp:.9g} 0)")
                elif plan.get("clock") and port == plan["clock"][0]:
                    _, inactive, active = plan["clock"]
                    lines.append(f"VS_{name}_{port} {name}_{port} 0 PWL(0 {inactive * vdd} 0.5n {inactive * vdd} "
                                 f"{0.5e-9 + edge:.9g} {active * vdd} 1.5n {active * vdd} {1.5e-9 + edge:.9g} {inactive * vdd} "
                                 f"{at:.9g} {inactive * vdd} {at + ramp:.9g} {active * vdd})" if at is not None else
                                 f"VS_{name}_{port} {name}_{port} 0 PWL(0 {inactive * vdd} 0.5n {inactive * vdd} "
                                 f"{0.5e-9 + edge:.9g} {active * vdd})")
                elif "static" in plan:
                    if inst and cell["pins"].get(port, {"direction": "input"})["direction"] != "input" and not any(
                            re.search(rf"\b{re.escape(port)}\b", cell["pins"][p].get("function") or "")
                            for p in connections):
                        continue  # the pad cell that holds the victim: its other outputs and bidirectional pins stay free
                    lines.append(source(f"{name}_{port}", 0, plan["static"].get(port, 0), None, rail=rail(port)))
                elif port in plan.get("before", {}):
                    # Only clocked plans preload data before the launch edge.
                    switch = 0.5e-9 if plan.get("preload") else 1.8e-9 if plan.get("clock") else at
                    lines.append(source(f"{name}_{port}", plan["before"][port], plan["after"][port], switch,
                                        None if plan.get("clock") else ramp, rail=rail(port)))
        lines.append(f"X{name} {' '.join(nodes)} {cell_name}")

    for net in wired:
        entry = nets.get(net)
        if entry is None:
            continue
        for i, (a, b, ohm) in enumerate(entry["res"]):
            lines.append(f"R_{_node(net)}_{i} {_node(a)} {_node(b)} {max(ohm, 1e-3):.9g}")
        for i, (node, cap) in enumerate(entry["caps"]):
            lines.append(f"C_{_node(net)}_{i} {_node(node)} 0 {cap:.9g}")
    seen = set()
    for net in wired:
        for own, other, other_net, cap in (nets.get(net) or {}).get("pairs", []):
            key = tuple(sorted((own, other)))
            if key in seen or cap <= 0:
                continue
            seen.add(key)
            far = sourced.get(other_net) or (_node(other) if other_net in wired else "0")
            lines.append(f"CC_{len(seen)} {_node(own)} {far} {cap:.9g}")
    # Use one instance for every set of extracted load pins in the native circuit.
    full_loads = case.get("endpoint_gaps") and not ideal
    loads = {}
    if full_loads:
        for net in wired:
            for sink in _deck_sinks(nets[net]):
                cell, connections = loads.setdefault(sink["inst"], (sink["cell"], {}))
                connections[sink["pin"]] = _node(sink["node"])

    def ties(driver):
        return netlist_ties(spef, libs, driver)

    def driver_connections(driver, keep=()):
        # A driver that is also a load of a net in this deck keeps those pins as a separate load copy
        # of its cell (inputs tied): wired into the driver they would let an aggressor edge re-clock,
        # reset or drive the held driver (logic, not coupling); the driver keeps its plan on every input.
        # Pins in `keep` (they cannot change the held output) stay on their nets.
        cell, pins = loads.pop(driver.get("inst"), (None, {})) if full_loads else (None, {})
        rest = {pin: node for pin, node in pins.items() if pin not in keep}
        if rest:
            loads[str(driver.get("inst")) + "__split_load"] = (cell, rest)
        return {**{pin: pins[pin] for pin in keep}, driver["pin"]: _node(driver["node"])}

    # victim driver held at its rail
    victim = nets[case["net"]]
    victim_nodes = {_node(s["node"]) for s in victim["sinks"]}
    drv = victim["driver"]
    if drv.get("declared_ohm"):  # the constraints' declared drive: a resistance to the held rail
        lines.append(f"RDECL {_node(drv['node'])} {'0' if target_low else 'vdd'} "
                     f"{drv['declared_ohm']['low' if target_low else 'high']:.9g}")
    else:
        lib, cell = _cell(libs, drv["cell"])
        plan, conflict = _victim_plan(cell, drv, target_low, ties(drv), case.get("holding_vectors"))
        if conflict:  # the netlist ties leave no holding assignment: the plan of the free cell, noted
            lines.append(f"* tie_conflict {drv.get('inst')}: {sorted(ties(drv))}")
        # The victim driver's other pins on nets of this deck stay connected when its Liberty function holds
        # the output at the held value whatever they do, under the plan's static inputs (checked jointly).
        free, kept = _victim_inputs(cell, drv, target_low, plan,
                                    (loads.get(drv.get("inst"), (None, {}))[1] if full_loads else {}))
        scenario = case.get("hold_scenario")  # another hold scenario of the driver (hold_scenarios, settle)
        if scenario is not None and full_loads:
            plan, kept = {"static": dict(scenario["static"]), "clock": None}, list(scenario["kept"])
            lines.append(f"* hold_scenario {drv.get('inst')}: "
                         f"{','.join(f'{p}={v}' for p, v in sorted(plan['static'].items()) if p not in kept)}")
        if free:
            split = [p for p in free if p not in kept]
            notes = ([f"real {','.join(kept)}: cannot change the held output (Liberty function)"] if kept else []) + (
                [f"split {','.join(split)}: " + ("sequential cell" if plan is None or plan.get("sequential")
                                                  else "can change the held output")] if split else [])
            lines.append(f"* driver_inputs {drv['inst']}: " + "; ".join(notes))
        # An IO pad cell that holds the victim keeps the ties of its own instance (its mode pins), as an aggressor does.
        instance("vdrv", drv["cell"], driver_connections(drv, kept), plan, None,
                 drv.get("inst") if case.get("pad_driven") else None)
    if not full_loads:
        for k, sink in enumerate(_deck_sinks(victim)):
            instance(f"vrcv{k}", sink["cell"], {sink["pin"]: _node(sink["node"])}, None, None, sink.get("inst"))
    shared = _shared_aggressors(case, spef) if full_loads else {}
    copies = _output_copies(case, spef, libs) if full_loads else {}
    for k, agg in enumerate(case["aggressors"]):
        entry = nets[agg["net"]]
        adrv = _switching(entry["driver"])
        at = t_switch - shifts.get(agg["net"], 0.0) + (offsets or {}).get(agg["net"], 0.0)
        if agg["net"] not in sourced:
            alib, acell = _cell(libs, adrv["cell"])
            group = {} if agg["net"] in copies else shared.get(adrv.get("inst"), {})
            if group and agg["net"] != next(iter(group)):
                continue
            others = [d for n, d in group.items() if n != agg["net"]]
            aplan = drive_plan(acell, adrv["pin"], int(target_low), toggle=True, fixed=ties(adrv),
                               also=[d["pin"] for d in others])
            if aplan is None and (group or acell["state"].get("_unsupported")):
                raise ValueError("no joint or clock stimulus")
            if aplan is None:
                aplan = drive_plan(acell, adrv["pin"], 1 if target_low else 0, toggle=True)
                lines.append(f"* tie_conflict {adrv.get('inst')}: {sorted(ties(adrv))}")
            # An input of this aggressor driver on the victim net sits at the held value: it stays wired (the
            # aggressor's edge then feeds back into the victim through it) when the aggressor's own plan already
            # holds it at that value before and after its edge; otherwise it is split off as every other in-deck input.
            apins = (loads.get(adrv.get("inst"), (None, {}))[1] if full_loads else {})
            on_victim = sorted(p for p, node in apins.items() if p != adrv["pin"] and node in victim_nodes)
            held = 0 if target_low else 1
            akept = (on_victim if aplan is not None and not aplan.get("sequential") and "before" in aplan and all(
                aplan["before"].get(p) == held and aplan["after"].get(p) == held for p in on_victim) else [])
            if on_victim:
                lines.append(f"* driver_inputs {adrv.get('inst')} (aggressor): {'real' if akept else 'split'} "
                             f"{','.join(on_victim)}: on the victim net, "
                             f"{'the plan holds it at the held value' if akept else 'the plan sets it otherwise'}")
            connections = driver_connections(adrv, akept)
            connections.update({d["pin"]: _node(d["node"]) for d in others})
            instance(f"adrv{k}", adrv["cell"], connections, aplan, at, adrv.get("inst"))
        else:
            v0, v1 = (0.0, vdd) if target_low else (vdd, 0.0)
            # An aggressor without a PDK cell (an IO pad) is a step: for a linear victim network
            # any monotone edge of the same swing is an average of delayed steps, so no edge gives
            # a larger peak (an exponential edge with OpenSTA's transition gave smaller bumps than
            # the real drivers in review). `ideal` (review only) keeps the OpenSTA edge.
            tau = (agg["ramp_s"] if agg["ramp_s"] > 0 else edge / 10) if ideal else edge / 10
            start = at - tau * math.log(2) if ideal else at  # ideal: 50 % points aligned at t_switch
            lines.append(f"VA{k} {sourced[agg['net']]} 0 EXP({v0} {v1} {start:.9g} {tau:.9g} 1 {tau:.9g})")
            continue
        if not full_loads:
            for j, sink in enumerate(entry["sinks"]):
                _, scell = _cell(libs, sink["cell"])
                pin = scell["pins"].get(sink["pin"]) if scell else None
                if pin:
                    lines.append(f"CP_a{k}_{j} {_node(sink['node'])} 0 {pin['capacitance_f']:.9g}")
    for k, (inst, (cell, connections)) in enumerate(loads.items()):
        instance(f"load{k}", cell, connections, None, None, inst.removesuffix("__split_load") if inst else inst)
    watch = sorted({_node(n) for n in [drv["node"], *(s["node"] for s in victim["sinks"]),
                                       *(n for n, _ in victim["caps"])]})
    drivers = [sourced.get(a["net"]) or _node(nets[a["net"]]["driver"]["node"]) for a in case["aggressors"]]
    return merge_close_ramp_ends(on_stimulus_grid("\n".join(lines))), watch, drivers


def pad_cdl_cells(cdls, spice_sources, netlist_text):
    """SPICE text of the IO cells a netlist places whose only transistor view is a PDK CDL.

    sky130's `sky130_ef_io__gpiov2_pad` subcircuit exists in sky130_ef_io.cdl and in no .spice file. Only the
    `.SUBCKT` blocks of cells the netlist instantiates and no SPICE source defines are copied (plus the CDL-only
    cells they instantiate), so nothing else of the CDL reaches ngspice. '' when there is none."""
    defined = subckt_names([p for p in spice_sources if Path(p).is_file()])
    blocks = {}
    for path in cdls:
        if not Path(path).is_file():
            continue
        text = Path(path).read_text(errors="replace")
        for match in re.finditer(r"(?ims)^\.SUBCKT[ \t]+(\S+).*?^\.ENDS\b[^\n]*\n?", text):
            blocks.setdefault(match.group(1).lower(), match.group(0))
    only = {name: block for name, block in blocks.items() if name not in defined}

    def uses(name, text):
        return re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", text, re.I) is not None
    wanted = [name for name in only if uses(name, netlist_text)]
    for name in wanted:
        wanted += [other for other in only if other not in wanted and uses(other, only[name])]
    return "\n".join(only[name].rstrip("\n") for name in sorted(wanted)) + ("\n" if wanted else "")


def subckt_names(paths):
    """Lower-case subcircuit names defined in the given SPICE files."""
    names = set()
    for path in paths:
        names.update(m.lower() for m in re.findall(r"^\s*\.subckt\s+(\S+)", Path(path).read_text(errors="replace"),
                                                   re.M | re.I))
    return names


def _modelled(driver, libs, ports, target, *, toggle, ties=None, endpoint_gaps=False):
    """The driver is a library cell with a drive plan and (when `ports` is given) a PDK subcircuit.
    `ties`: the netlist's constant inputs of the driver instance; the plan is looked for with them fixed, then
    without (the deck does the same and notes a tie conflict)."""
    if not driver or not driver.get("cell"):
        return False
    _, cell = _cell(libs, driver["cell"])
    if cell is None or driver.get("pin") not in cell["pins"]:
        return False
    if ports is not None and driver["cell"].lower() not in ports:
        return False
    if toggle and not endpoint_gaps and cell["state"].get("_unsupported") == "statetable":
        return False  # Keep the near step outside the full endpoint deck.
    return (drive_plan(cell, driver["pin"], target, toggle=toggle, fixed=ties, transient_hold=not toggle) is not None
            or (not cell["state"].get("_unsupported")
                and drive_plan(cell, driver["pin"], target, toggle=toggle) is not None))


def _ties_of(spef, libs, driver):
    """The netlist ties of a driver instance ({} for a port driver or an unknown cell)."""
    return netlist_ties(spef, libs, driver) if (driver or {}).get("cell") and driver.get("inst") else {}


def _switching(driver):
    """The driver as an aggressor: an input port declared with several driving cells switches by the strongest."""
    return {**driver, **driver["aggressor"]} if (driver or {}).get("aggressor") else driver


def stepped_aggressors(case, spef, libs, ports):
    """The aggressors deck() cannot drive by their PDK cell: it switches them as a near step."""
    target = 1 if case["state"] == "low" else 0
    return {a["net"] for a in case.get("aggressors", ())
            if not _modelled(_switching(spef["nets"][a["net"]]["driver"]), libs, ports, target, toggle=True,
                             endpoint_gaps=case.get("endpoint_gaps"),
                             ties=_ties_of(spef, libs, _switching(spef["nets"][a["net"]]["driver"])))}


def _instance(pin):
    """Use the extracted instance or the resolved input cell instantiated separately per port."""
    if pin.get("inst"):
        return pin["inst"]
    if pin.get("declared") in ("set_driving_cell", "design_config", "librelane_pdk_default") and pin.get("port"):
        return f"port {pin['port']}"
    return None


def _pad_pins_without_level(case, spef, libs, driver, ports):
    """Control inputs of a pad cell that no netlist constant sets and its output's Liberty function does not name (a
    bus pin such as DM[0] included): the deck would have to guess them. Supplies, outputs and the pad's bidirectional
    pins are no control inputs."""
    lib, cell = _cell(libs, driver["cell"])
    named = set(re.findall(r"\w+", cell["pins"][driver["pin"]].get("function") or ""))
    # The core supply and ground: what the netlists of the net's receivers have beyond their Liberty pins.
    rails = {port for sink in case["sinks"] if sink["receiver"] for port in ports.get(sink["cell"].lower(), ())
             if port not in ((_cell(libs, sink["cell"])[1] or {}).get("pins") or {})}
    return [port for port in ports[driver["cell"].lower()]
            if port not in lib.get("supplies", {}) and port not in rails | named
            and cell["pins"].get(port, {"direction": "input"})["direction"] == "input"
            and tied_value(spef, libs, driver.get("inst"), port) is None]


def deck_gap(case, spef, libs, ports=None):
    """Why this victim has no deck, or None: the victim driver must be a modelled cell holding
    its rail and every receiver a cell with a PDK subcircuit; an aggressor needs only a driver
    node (an unmodelled one switches as an ideal source)."""
    nets = spef["nets"]
    victim = nets[case["net"]]
    if not (victim["driver"] or {}).get("declared_ohm") and not _modelled(
            victim["driver"], libs, ports, 0 if case["state"] == "low" else 1, toggle=False,
            ties=_ties_of(spef, libs, victim["driver"])):
        drv = victim["driver"] or {}
        return f"victim driver {drv.get('cell')}/{drv.get('pin')} has no drive plan or PDK subcircuit"
    if case.get("pad_driven") and ports is not None and (unset := _pad_pins_without_level(
            case, spef, libs, victim["driver"], ports)):
        return (f"pad {victim['driver']['inst']} holds the net, and the netlist ties no constant to its control pin(s) "
                f"{', '.join(unset)}: its mode is unknown")
    for sink in _deck_sinks(victim):
        if _cell(libs, sink["cell"])[1] is None or (ports is not None and sink["cell"].lower() not in ports):
            return f"receiver {sink['cell']} has no library cell or PDK subcircuit"
        if ports is not None and not case.get("endpoint_gaps") and sink["pin"] not in ports[sink["cell"].lower()]:
            return f"receiver {sink['cell']}/{sink['pin']} at {sink['node']} has no transistor pin model"
    for agg in case["aggressors"]:
        net = agg["net"]
        entry = nets.get(net) or {}
        if not entry.get("driver"):
            return f"aggressor {net} has no driver node in the SPEF"
    if case.get("endpoint_gaps"):
        instances, drivers = {}, set()
        for net in (case["net"], *(agg["net"] for agg in case["aggressors"])):
            entry = nets[net]
            switching = net != case["net"]
            driver = _switching(entry["driver"]) if switching else entry["driver"]
            if not entry.get("complete"):
                return f"{net} has no complete extracted SPEF block"
            if switching and not _modelled(driver, libs, ports, int(case["state"] == "low"), toggle=True,
                                           endpoint_gaps=True, ties=_ties_of(spef, libs, driver)):
                return f"aggressor {net} has no transistor driver or drive plan"
            pins = list(_deck_sinks(entry))
            if not driver.get("declared_ohm"):
                pins.append(driver)
                inst = _instance(driver)
                if inst in drivers and not driver.get("inst"):
                    return f"instance {inst} has multiple driven outputs in the native circuit"
                drivers.add(inst)
                if ports is not None:
                    _, cell = _cell(libs, driver["cell"])
                    inputs = {name for name, pin in cell["pins"].items() if pin["direction"] in ("input", "inout")}
                    missing = inputs - set(ports.get(driver["cell"].lower(), ()))
                    if missing:
                        return f"driver {inst} has no transistor model pins: {', '.join(sorted(missing))}"
            for pin in pins:
                _, cell = _cell(libs, pin["cell"])
                subckt = ports.get(pin["cell"].lower(), ()) if ports is not None and pin["cell"] else ()
                if cell is None or pin["pin"] not in cell["pins"] or (ports is not None and pin["pin"] not in subckt):
                    return f"{pin['cell']}/{pin['pin']} at {pin['node']} has no transistor pin model"
                identity, connected = instances.setdefault(_instance(pin), (pin["cell"], {}))
                if not _instance(pin) or identity != pin["cell"] or connected.get(pin["pin"], net) != net:
                    return f"inconsistent extracted instance or connection at {pin['node']}"
                connected[pin["pin"]] = net
            required = {*(node for node, _ in entry["caps"]), *(sink["node"] for sink in entry["sinks"]),
                        *(own for own, _, _, cap in entry["pairs"] if cap > 0), *entry["ports"]}
            disconnected = required - _driver_component(entry)
            if disconnected:
                return f"{net} has disconnected nodes: {', '.join(sorted(disconnected))}"
        copies = _output_copies(case, spef, libs)
        for inst, group in _shared_aggressors(case, spef).items():
            if inst in copies.values():
                continue
            first, *others = group.values()
            _, cell = _cell(libs, first["cell"])
            if drive_plan(cell, first["pin"], int(case["state"] == "low"), toggle=True,
                          fixed=_ties_of(spef, libs, first), also=[d["pin"] for d in others]) is None:
                return f"instance {inst} has no common drive plan for its outputs"
    return None


def simulatable(case, spef, libs, ports=None):
    return deck_gap(case, spef, libs, ports) is None


def choose_samples(cases, spef, libs, count, ports=None):
    """Spot check of the bound where it decided: among core cases passed by bound, the `count`
    closest to their margin, plus the weakest-driver and the longest-wire victims. A case only the
    steeper measured aggressor edges kept from a bound pass (liberty_edge_pass) is one of them, so
    the measured edges never change which cases are checked."""
    usable = [c for c in cases if (c.get("reason") in ("bound", "linear_bound") or c.get("liberty_edge_pass"))
              and c["aggressors"] and simulatable(c, spef, libs, ports)]
    picks, reasons = [], {}
    for case in sorted(usable, key=lambda c: c["bound_v"] / c["margin_v"], reverse=True)[:count]:
        picks.append(case)
        reasons[id(case)] = "closest bound to margin"
    for pool, key, reason in ((usable, lambda c: c["holding_ohm"] - c["wire_ohm"], "weakest driver"),
                              (usable, lambda c: c["wire_ohm"], "longest wire")):
        if pool:
            best = max(pool, key=key)
            if id(best) not in reasons:
                picks.append(best)
            reasons[id(best)] = reasons.get(id(best), "") and reasons[id(best)] + ", " + reason or reason
    return [(case, reasons[id(case)]) for case in picks]


def _offset_headroom(workers, peaks):
    """Is there room for decks of these peak sizes at once (None: as large as the largest child so far)?"""
    group = Path("/sys/fs/cgroup")
    try:
        import resource
        quota, period = (group / "cpu.max").read_text().split()
        limit = int((group / "memory.max").read_text())
        used = int((group / "memory.current").read_text())
        child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        peak = max(child, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        return (int(quota) >= workers * int(period) > 0 and child > 0 and used > 0
                and limit - used >= sum(peak * 1024 if size is None else size for size in peaks))
    except (ImportError, OSError, ValueError):
        return False


#: ngspice threads of a deck that runs while workers of its range have nothing to do. The transistor models are
#: evaluated in parallel; the waveforms are byte for byte those of one thread.
LONE_DECK_THREADS = 4


def _threaded_run(run, threads):
    """`run` with its deck's `set num_threads` raised to `threads`."""
    def threaded(argv, cwd, **options):
        if threads > 1:
            path = Path(argv[-1])
            path.write_text(path.read_text().replace("\nset num_threads=1\n", f"\nset num_threads={threads}\n", 1))
        return run(argv, cwd, **options)
    return threaded


def simulation_records(pending, simulate, workers, *, share_pool=False):
    """Run each pending case once, in descending bound/margin priority."""
    from collections import deque
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    ordered = deque(sorted(enumerate(pending),
                           key=lambda entry: (entry[1][0]["bound_v"] or math.inf) / entry[1][0]["margin_v"],
                           reverse=True))
    queued = time.monotonic()
    # Reserve a slot for every outstanding victim, including those still queued.
    # Only a finished victim at the tail can free another slot for an offset.
    remaining = len(pending)
    idle = threading.Semaphore(max(0, workers - remaining))
    lent, lending = [], threading.Lock()  # the peak size of each deck now on an idle worker

    def submit_idle(fn, peak=None):
        """Start one more deck on an idle worker, or None. `peak`: the largest deck of this kind so far, in bytes."""
        if not idle.acquire(blocking=False):
            return None
        with lending:
            # Room for every other victim's deck, the lent decks, the caller's own next deck and this one.
            others = min(remaining, workers) - 1
            if not _offset_headroom(workers, [None] * others + lent + [peak, peak]):
                idle.release()
                return None
            lent.append(peak)

        def returned(_):
            with lending:
                lent.remove(peak)
            idle.release()
        future = pool.submit(fn)
        future.add_done_callback(returned)
        return future

    @contextmanager
    def threads(decks=1):
        """How many ngspice threads each of `decks` decks run side by side may take: idle workers beyond one per deck,
        held until they end. Never fewer decks at once for it."""
        held = 0
        while held + 1 < min(workers, LONE_DECK_THREADS * decks) and idle.acquire(blocking=False):
            held += 1
        each = (held + 1) // decks
        keep = (each - 1) * decks if each > 1 else 0
        for _ in range(held - keep):
            idle.release()
        try:
            yield max(1, each)
        finally:
            for _ in range(keep):
                idle.release()
    submit_idle.threads = threads

    def one(index, item):
        started = time.monotonic()
        result = simulate(*item, submit_idle=submit_idle) if share_pool else simulate(*item)
        return index, result, time.monotonic() - started, started - queued

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        running = set()
        while ordered or running:
            while ordered and len(running) < max(1, workers):
                running.add(pool.submit(one, *ordered.popleft()))
            done, running = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                remaining -= 1
                if share_pool and remaining < workers:
                    idle.release()
                yield future.result()


def resolve(pending, seconds, simulate, workers=1, *, on_settled=None, share_pool=False):
    """Simulate all pending cases and apply the same reducer used for a merged round."""
    return reduce_simulations(pending, simulation_records(pending, simulate, workers, share_pool=share_pool), seconds,
                              workers, on_settled=on_settled)


def _reference_retry(result):
    """Did a reference reading that decided the case use the retry with relaxed reltol?"""
    passes = result.get("passes", ())
    if not any(p["retry"] and p["attempt"].startswith("reference_") for p in passes):
        return False

    def relaxed(i):
        # A reused probe supplies the aligned levels. The second retry (IO aids) keeps REF-B reltol.
        if passes[i]["reused_probe"]:
            i -= 1
        return (i >= 0 and passes[i]["attempt"].startswith("reference_") and passes[i]["rows"]
                and passes[i]["retry"] and (i == 0 or not passes[i - 1]["retry"]))

    if (result.get("alignment") or {}).get("mode") == "timing_window":
        return relaxed(len(passes) - 1)
    aligned = [i for i, p in enumerate(passes) if p["attempt"] == "reference_aligned"]
    if not aligned:
        return False
    standard = result.get("standard_b")
    if not standard:
        return relaxed(aligned[-1])
    if "legal_search" in standard:
        return standard["legal_search"]["retried"] > 0

    # The final aligned reading precedes the window readings in sample order, even for parallel pairs.
    samples = [s for s in standard["samples"] if s["receivers_level_v"] is not None]
    windows = [i for i, p in enumerate(passes) if p["attempt"] == "reference_window" and p["rows"]]
    if len(windows) + 1 != len(samples):
        return False  # Partial reads cannot identify which window supplied a level.
    readings = list(zip(samples, [aligned[-1], *windows]))
    if "decided_by" in standard:
        return any(relaxed(i) for s, i in readings if s["sample"] == standard["decided_by"])
    for pin in standard["max_level_v"]:
        _, source = max(readings, key=lambda pair: pair[0]["receivers_level_v"][pin])
        if relaxed(source):
            return True
    return False


def reduce_simulations(pending, records, seconds, workers, *, on_settled=None):
    from collections import defaultdict

    timings = []
    stage_times = defaultdict(list)
    pass_times = defaultdict(list)
    pass_by_attempt = defaultdict(lambda: defaultdict(list))
    attempts = defaultdict(int)
    decided_by = defaultdict(int)
    retries = 0
    for index, result, spent, waiting in records:
        case, _ = pending[index]
        timings.append(spent)
        stage_times["pool_wait"].append(waiting)
        for name, value in result.pop("stage_seconds", {}).items():
            stage_times[name].append(value)
        for item in result.get("passes", ()):
            attempts[item["attempt"]] += 1
            retries += item["retry"]
            for field in ("ngspice_seconds", "parse_seconds", "rows", "columns", "waveform_bytes"):
                if item[field] is not None and not item["reused_probe"]:
                    pass_times[field].append(item[field])
                    name = item["attempt"] + ("_retry" if item["retry"] else "")
                    pass_by_attempt[name][field].append(item[field])
        _decide(case, result)
        if "numerics" in result:
            if result["numerics"] == "REF-B" and case["verdict"] != "NOT_MEASURED" and _reference_retry(result):
                result["numerics"] = "reference_retry"
            decided_by[result["numerics"]] += 1
        if on_settled is not None:
            on_settled(case, result)

    def statistics(values):
        values = sorted(values)
        count = len(values)
        return {"p50": values[math.ceil(count * 0.50) - 1], "p95": values[math.ceil(count * 0.95) - 1],
                "total": sum(values), "max": values[-1], "samples": count}

    return {"pending": len(pending), "simulated_decks": len(timings), "not_reached": 0,
            **({"decided_by_numerics": dict(sorted(decided_by.items()))} if decided_by else {}),
            "workers": max(1, workers), "victim_budget_s": seconds,
            "deck_seconds_mean": sum(timings) / len(timings) if timings else None,
            "deck_seconds_max": max(timings, default=None),
            "stage_seconds": {name: statistics(values) for name, values in sorted(stage_times.items())},
            "passes": {"attempts": dict(sorted(attempts.items())), "retries": retries,
                       **{name: statistics(values) for name, values in sorted(pass_times.items())},
                       "by_attempt": {attempt: {field: statistics(values) for field, values in sorted(fields.items())}
                                      for attempt, fields in sorted(pass_by_attempt.items())}}}


def _decide(case, result):
    case["simulation"] = result
    standard = result.get("standard_b")
    if standard is not None:  # only with the owner's declared guard bands (declared_guards)
        case["standard_b"] = standard
        if standard["tier"] == "screen":
            _set(case, "PASS", "standard_b_screen",
                 "full-network linear screen x (1 + declared g_screen) + declared a_screen within every receiver margin "
                 "(standard B: a calibrated method, not a proof)")
            return
        if standard["verdict"] == "NOT_MEASURED":
            _set(case, "NOT_MEASURED", "distributed_guard_band", f"standard B decision tier: {result.get('error')}")
            return
    if result.get("receiver_max_v") is None:
        _set(case, "NOT_MEASURED", result.get("reason", "deck_incomplete"),
             f"native transient unavailable: {result.get('error', 'no receiver measured')}")
        return
    measured = result["receivers_v"]
    missing = [r for r in case["receivers"] if f"{r['inst']}/{r['pin']}" not in measured]
    if missing:
        _set(case, "NOT_MEASURED", "deck_incomplete",
             f"the deck measured no bump at receiver {missing[0]['inst']}/{missing[0]['pin']}")
        return
    level = result.get("receivers_level_v")
    if level is None or any(f"{r['inst']}/{r['pin']}" not in level for r in case["receivers"]):
        _set(case, "NOT_MEASURED", "deck_incomplete", "the deck gave no absolute receiver level (quiet level plus bump)")
        return
    failing = [r for r in case["receivers"] if level[f"{r['inst']}/{r['pin']}"] > r["margin_v"]]
    model = (result.get("aggressor_model") or {}).get("model")
    if (not model and case.get("pad_aggressors") != [] and pad_circuit_given_up(result) and not modelled_pads(result)
            and not result.get("pads_marked")):
        # A record from before the marks: another of its samples may stand on the library pad model. (A round prepared
        # before pad_aggressors were noted cannot tell whether the case has such a neighbour.)
        model = "unmarked, of an earlier version"
    if model and (failing or model != PAD_STEP):
        # The near step can only clear a receiver. The library model of older records (its output slew at the net's
        # load, slowed again by a drive resistance into the same load) was up to 2.5 times slower than the library.
        _set(case, "NOT_MEASURED", "pad_model", f"the deciding deck drives a neighbour by a model of its pad ({model}), "
             + ("which cannot fail a receiver" if model == PAD_STEP else "which is not on the strict side"))
        if standard is not None:
            case["standard_b"] = {**standard, "verdict": "NOT_MEASURED"}
        return
    # The bound decides only receivers it keeps within their margin (input below its unity-gain
    # point, output quiet); a receiver the deck drives past its margin switches, and its own
    # Miller feedback, which the bound leaves out, adds to the bump. A contradiction is a
    # simulated bump above the bound at a receiver still within its margin.
    window = result.get("window_bound_v") or {}  # the window bound (window_resolve) is checked the same way
    case["bound_exceeded"] = [f"{r['inst']}/{r['pin']}" for r in case["receivers"]
                              if level[f"{r['inst']}/{r['pin']}"] <= r["margin_v"] and
                              any(b is not None and b * (1 + 1e-6) < measured[f"{r['inst']}/{r['pin']}"]
                                     for b in (None if case.get("endpoint_gaps") else r["bound_v"],
                                               window.get(f"{r['inst']}/{r['pin']}")))]
    case["bound_exceeded_detail"] = [
        {"receiver": key, "bound_v": r["bound_v"], "window_bound_v": window.get(key),
         "simulated_bump_v": measured[key], "simulated_level_v": level[key], "margin_v": r["margin_v"]}
        for r in case["receivers"] for key in [f"{r['inst']}/{r['pin']}"] if key in case["bound_exceeded"]]
    _set(case, "FAIL" if failing else "PASS", "simulated", MARGIN_QUANTITY)
    if standard is not None and not failing:
        if standard.get("legal_search"):
            _set(case, "PASS", "standard_b_decision",
                 "highest receiver level over a converged search of the alignments the arrival windows allow + declared "
                 "g_align + search residual within every receiver margin"
                 + (f" by at least the {standard['decided_by']} candidate band" if standard.get("candidate")
                    else " under REF-B numerics")
                 + "; samples outside the arrival windows do not count (standard B: a calibrated method, not a proof)")
        elif standard.get("candidate"):
            closest = min(standard["candidate"].items(), key=lambda item: item[1]["clearance_v"] - item[1]["band_v"])
            _set(case, "PASS", "standard_b_decision",
                 f"decided by the {standard['decided_by']} candidate numerics: highest receiver level over the "
                 "decision-tier native samples + declared g_align within every receiver margin by at least the "
                 f"candidate band (closest {closest[0]}: level {closest[1]['level_v']:.4g} V, band "
                 f"{closest[1]['band_v']:.4g} V, clearance {closest[1]['clearance_v']:.4g} V; standard B: a "
                 "calibrated method, not a proof)")
        else:
            _set(case, "PASS", "standard_b_decision",
                 "highest receiver level over the decision-tier native samples + declared g_align within every "
                 "receiver margin under REF-B numerics (standard B: a calibrated method, not a proof)")
    case["failing_receivers"] = [{"cell": r["cell"], "inst": r["inst"], "pin": r["pin"], "margin_v": r["margin_v"],
                                  "simulated_v": measured[f"{r['inst']}/{r['pin']}"],
                                  "simulated_level_v": level[f"{r['inst']}/{r['pin']}"],
                                  "state_changing_input": r["state_changing_input"]} for r in failing]


def rail_distance(series, state, vdd):
    """How far a receiver's simulated voltage gets from the rail its victim is held at: the highest
    voltage of a low victim, VDD minus the lowest of a high one (the quiet level plus the bump)."""
    return max([0.0, *((vdd - v) if state == "high" else v for v in series)])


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


def _stopped(process):
    """`timeout` stopped the deck at the run's deadline (exit status 124, or killed)."""
    return process is not None and process.returncode in (124, 137, -9)


def _transient_complete(process, wave):
    """ngspice's own completion: exit zero, no aborted transient, and a waveform written."""
    return (process is not None and not process.returncode and wave.is_file()
            and not re.search(r"^\s*tran simulation\(s\) aborted\s*$",
                              (process.stdout or "") + "\n" + (process.stderr or ""), re.I | re.M))


def _native_row_counts(process):
    return re.findall(r"^\s*No\. of Data Rows\s*:\s*([0-9]+)\s*$", process.stdout or "", re.M)


def _read_wrdata(wave, width, native_count, start, end, *, rows=None):
    """Read every indexed sample of the current native analysis, in sweep order."""
    if rows is None:
        rows = []
    direction = 1 if end > start else -1
    with wave.open() as data:
        for sample, line in enumerate(data):
            numbers = [float(x) for x in line.split()]
            if len(numbers) != width + 2 or not all(map(math.isfinite, numbers)):
                raise ValueError("wrong width or non-finite sample")
            if numbers[-1] != sample:
                raise ValueError("missing, duplicate, or out-of-order sample index")
            x = numbers[0]
            # wrdata rounds its scale, so distinct native samples can print the same value.
            if rows and direction * (x - rows[-1][0]) < 0:
                raise ValueError("out-of-order scale")
            rows.append((x, numbers[1:-1]))
    if len(rows) < 2 or len(rows) != int(native_count) or not math.isclose(rows[0][0], start, rel_tol=1e-6):
        raise ValueError(f"{len(rows)} rows, native count {native_count}, or wrong sweep start")
    # Account for wrdata's printed precision at the requested deck endpoint.
    if direction * (end - rows[-1][0]) > abs(end - start) * 1e-6:
        raise ValueError(f"analysis ended at {rows[-1][0]:.4g}, before {end:.4g}")
    return rows


_BATCH_PROBE_READY = "vibeic_candidate_probe_complete"
_BATCH_PWL = re.compile(r"(v\w* \S+ \S+) PWL\(([^)]+)\)", re.I)
_BATCH_ERROR = re.compile(r"^\s*(?:error|fatal)\b|\btran simulation\(s\) aborted\b", re.I | re.M)


def _alter_pwl(probe, aligned):
    probe_lines, aligned_lines = probe.splitlines(), aligned.splitlines()
    if len(probe_lines) != len(aligned_lines):
        return None
    commands = []
    for old, new in zip(probe_lines, aligned_lines):
        if old == new:
            continue
        before, after = _BATCH_PWL.fullmatch(old), _BATCH_PWL.fullmatch(new)
        if not before or not after or before[1] != after[1]:
            return None
        original, shifted = before[2].split(), after[2].split()
        if (len(original) != len(shifted) or original[:2] != shifted[:2]
                or original[1::2] != shifted[1::2]):
            return None
        commands.append(f"alter @{after[1].split()[0].lower()}[pwl] = [ {after[2]} ]")
    return commands


class _CandidateBatch:
    def __init__(self, run):
        self.run = run
        self.process = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.finish()

    def finish(self, commands=""):
        from _watchdog import _default_kill

        process = self.process
        if process is None:
            return None
        self.process = None
        try:
            if process.poll() is None:
                process.stdin.write("*ng_script\n" + commands)
                process.stdin.close()
            output = process.stdout.read()
            self.log.write(output)
            return subprocess.CompletedProcess(process.args, process.wait(), output, "")
        except OSError:
            return None
        finally:
            if process.poll() is None:
                _default_kill(process, "candidate batch cleanup")
            self.watcher.join()
            with suppress(BrokenPipeError):
                process.stdin.close()
            process.stdout.close()
            self.log.close()

    def start(self, path, header, control, cwd):
        import _progress_run
        from _watchdog import ProgressMeter, _default_kill, host_tree_progress, supervise

        script = path.with_name("probe_aligned.sp")
        script.write_text(f"{header}\n.control\n{control}echo {_BATCH_PROBE_READY}\n"
                          "source /dev/stdin\n.endc\n.end\n")
        self.log = path.with_name("candidate_batch.log").open("w")
        try:
            process = subprocess.Popen(["stdbuf", "-oL", "-eL", "ngspice", "-b", script],
                                       cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, text=True, start_new_session=True)
        except OSError:
            self.log.close()
            return None
        self.process = process
        self.header = header
        meter = ProgressMeter(size_fn=lambda: os.fstat(self.log.fileno()).st_size,
                              cpu_fn=lambda: host_tree_progress(process.pid))
        looks = _progress_run.DEFAULT_STALL_LOOKS
        poll = max(min(_progress_run._poll_interval(),
                       (_progress_run.outer_stall_window_s() or 0) * _progress_run._INNER_SHARE / looks
                       or _progress_run._poll_interval()),
                   _progress_run.spawn_floor_s() * 2)
        self.watcher = threading.Thread(target=supervise, args=(process, meter.sample, _default_kill),
                                        kwargs={"poll_s": poll, "stall_grace_s": looks * poll,
                                                "hard_ceiling_s": _progress_run.HARD_CEILING_S})
        self.watcher.start()
        lines = []
        for line in process.stdout:
            self.log.write(line)
            self.log.flush()
            if line.strip() == _BATCH_PROBE_READY:
                output = "".join(lines)
                if not _BATCH_ERROR.search(output):
                    return subprocess.CompletedProcess(process.args, 0, output, "")
                break
            lines.append(line)
        self.finish()
        return None

    def __call__(self, argv, cwd):
        path = Path(argv[-1])
        if path.name in ("probe.sp", "aligned.sp"):
            header, _, control = path.read_text().partition("\n.control\n")
            control, _, _ = control.partition(".endc")
            if path.name == "probe.sp":
                if result := self.start(path, header, control, cwd):
                    return result
            elif self.process is not None:
                if edits := _alter_pwl(self.header, header):
                    commands = "destroy $curplot\n" + "\n".join(edits) + "\n" + control
                    result = self.finish(commands)
                    if result and not result.returncode and not _BATCH_ERROR.search(result.stdout):
                        return result
        self.finish()
        path.with_suffix(".txt").unlink(missing_ok=True)
        return self.run(argv, cwd)


def _aggressor_crossings(rows, case, watch, vdd, earliest, *, interpolate, rising=None, strict=()):
    midpoint = vdd / 2
    crossing = {}
    # _read_wrdata checked time order. Only the right endpoint must be after earliest.
    first = max(1, bisect_right(rows, earliest, key=lambda row: row[0]))
    for column, agg in enumerate(case["aggressors"], len(watch)):
        net = agg["net"]
        if net in strict:
            # A midpoint touch is not an edge. Require one unambiguous transition
            # from the initial side to the requested side, including the final sample.
            sign = 1 if rising else -1
            if (first >= len(rows) or sign * (rows[first - 1][1][column] - midpoint) >= 0
                    or sign * (rows[-1][1][column] - midpoint) <= 0):
                continue
            hit = None
            for i in range(first, len(rows)):
                t0, previous = rows[i - 1]
                t, current = rows[i]
                a, b = previous[column], current[column]
                if sign * (b - midpoint) < 0:
                    if net in crossing:
                        del crossing[net]
                        break
                    hit = None
                elif hit is None:
                    hit = t0 + (t - t0) * (midpoint - a) / (b - a) if interpolate else t
                if sign * (b - midpoint) > 0:
                    crossing[net] = hit
            continue
        for i in range(first, len(rows)):
            t0, previous = rows[i - 1]
            t, current = rows[i]
            a, b = previous[column], current[column]
            if (a - midpoint) * (b - midpoint) <= 0 and a != b:
                # Check the first output crossing, not the slope of a possibly inverted input.
                if rising is not None and (b > a) != rising:
                    break
                crossing[agg["net"]] = t0 + (t - t0) * (midpoint - a) / (b - a) if interpolate else t
                break
    return crossing



#: What a receiver's level is compared with; no deck is built from it.
JUDGED_AGAINST = ("margin_v", "margin_basis", "bound_v")


def worst_hold_scenario(case, scenarios, simulate):
    """Run the complete screen and decision path per hold. Keep a definite failure even after a missing result."""
    records, natives, passes, times = [], [], [], {}
    selected = None
    for index, (plan, kept) in enumerate(scenarios):
        hold = {"static": plan["static"], "kept": kept}
        result = simulate(index, {**case, "hold_scenario": hold} if index else case)
        probe = dict(case)
        _decide(probe, result)
        verdict = probe["verdict"]
        standard = result.get("standard_b") or {}
        levels = result.get("receivers_level_v") or {}
        records.append({**hold, "verdict": verdict, "tier": standard.get("tier"),
                        "levels_v": levels, "decks": standard.get("decks")})
        natives.append({k: v for k, v in result.items() if k not in ("passes", "stage_seconds")})
        passes.extend(result.get("passes", []))
        for name, elapsed in result.get("stage_seconds", {}).items():
            times[name] = times.get(name, 0) + elapsed
        ratio = max((levels.get(f"{r['inst']}/{r['pin']}", 0) / r["margin_v"] for r in case["receivers"]
                     if r["margin_v"] > 0), default=0)
        rank = (verdict == "FAIL", verdict == "NOT_MEASURED", bool(probe.get("bound_exceeded")),
                standard.get("tier") != "screen", ratio)
        if selected is None or rank > selected[0]:
            selected = rank, index, result
        if verdict == "FAIL":
            break
    _, chosen, result = selected
    for index, record in enumerate(records):
        if index != chosen:  # the chosen one's is this result itself
            record["result"] = natives[index]
    return {**result, "passes": passes, "stage_seconds": times, "hold_scenarios": records,
            "hold_scenario_decided": chosen}


PAD_STEP = "near step at the coupling capacitors"


class PadCircuitIncomplete(Exception):
    """A deck whose switching IO pads can be a near step instead of their circuit did not complete."""

    def __init__(self, pads, result):
        super().__init__(result.get("error"))
        self.pads, self.result = pads, result


def io_pad_aggressors(case, spef, libs, power, ground):
    """The aggressor nets of a case that an IO cell drives."""
    return frozenset(a["net"] for a in case.get("aggressors", ())
                     if (cell := (((spef or {}).get("nets", {}).get(a["net"]) or {}).get("driver") or {}).get("cell"))
                     and io_rail_cell(_cell(libs, cell)[1] or {"pins": {}}, power, ground))


#: Extra settling time before the edges when a net of the deck has not reached its quiet level at the original instant:
#: a slow-corner IO cell takes more than the original 5.5 ns to drive its nets after its rails have ramped.
SETTLING_S = 20e-9
#: No edge of a deck is planned before t_switch. The quiet levels are read this long before it, and only a crossing after
#: that instant is an edge: an earlier one is the start-up of an IO cell (a sky130 pad crosses at 3.8 ns in tt).
SETTLED_BEFORE_S = 0.5e-9


class NotSettled(RuntimeError):
    """The quiet level just before the edges is not the held one, so the deck measures no glitch."""


def _check_settled(case, spef, libs, base, watch, vdd, power, ground):
    """Raise NotSettled when, before the edges, a receiver is outside its own margin or the output of an IO-cell
    aggressor is on the far side of the half-supply level its edge has to cross."""
    victim = spef["nets"][case["net"]]
    driver = victim.get("driver") or {}
    cell = _cell(libs, driver["cell"])[1] if driver.get("cell") else None
    if cell and cell.get("state", {}).get("_unsupported") == "statetable":
        margins = [r["margin_v"] for r in case.get("receivers", ()) if r.get("margin_v") is not None]
        node = _node(driver["node"])
        if (not margins or node not in watch or
                not rail_distance([base[watch.index(node)]], case["state"], vdd) <= min(margins)):
            raise NotSettled("state-table output did not reach its held rail before the aggressors")
    nodes = {f"{s['inst']}/{s['pin']}": _node(s["node"]) for s in victim["sinks"]}
    for receiver in case.get("receivers") or ():
        name = f"{receiver['inst']}/{receiver['pin']}"
        if receiver.get("margin_v") is None or nodes.get(name) not in watch:
            continue
        level = rail_distance([base[watch.index(nodes[name])]], case["state"], vdd)
        if level > receiver["margin_v"]:
            raise NotSettled(f"{name} is {level:.4g} V from its rail before any edge (margin {receiver['margin_v']:.4g} V)")
    for value, aggressor in zip(base[len(watch):], case["aggressors"]):
        if rail_distance([value], case["state"], vdd) <= vdd / 2:
            continue
        name = ((spef["nets"].get(aggressor["net"]) or {}).get("driver") or {}).get("cell")
        cell = _cell(libs, name)[1] if name else None
        if cell and io_rail_cell(cell, power, ground):
            raise NotSettled(f"the IO cell driving {aggressor['net']} is at {value:.4g} V before its edge")


def _start_hidden(case, libs, power, ground):
    """An IO cell drives a net of a deck held low: off and at its right level are both 0 V before the edge, so
    _check_settled cannot tell them apart."""
    if case["state"] != "low":
        return False
    names = [case.get("driver"), *(aggressor.get("driver") for aggressor in case.get("aggressors", ()))]
    return any(cell and io_rail_cell(cell, power, ground) for cell in (_cell(libs, name)[1] for name in names if name))


def settled(case, simulate, hidden=False):
    """simulate(), and when a net of its decks had not settled, all of it again with every edge of the case SETTLING_S
    later (case["settling_s"]). A net that has not settled then either is NOT_MEASURED. With `hidden` (_start_hidden)
    the first decks already have the later edges."""
    if hidden:
        case["settling_s"] = SETTLING_S
    if not case.get("settling_s"):
        try:
            return simulate()
        except NotSettled:
            case["settling_s"] = SETTLING_S
    try:
        return simulate()
    except NotSettled as exc:
        return {"error": f"did not settle in {case['settling_s'] * 1e9:g} ns more: {exc}", "reason": "not_settled",
                "settling_s": case["settling_s"]}


def simulate_case(case, spef, libs, cells_path, models_path, power, ground, ports, directory, run, cwd,
                  *args, one_pad_model=False, **options):
    """`_simulate_case`, and when its transistor deck of an IO-cell aggressor never completes (ngspice's own
    convergence aids are used first, inside it), the same case once more with each such aggressor as a near step at
    the coupling capacitors: no pad is faster. Such a deck can clear a receiver and never fail one (_decide). The
    library's edge is no substitute: sky130's gpiov2 circuit is steeper than its own Liberty at the smallest load.
    The near-step deck finds its own shifts: those of a circuit deck contain the pad's delay, which a step has not.
    `numerics` with a "noise_model" asks the cell noise model instead of a deck (glitch_noise_model).
    With `one_pad_model` this raises PadCircuitIncomplete instead, so that the caller puts every sample of the case on
    the step. `near_step` nets are steps from the start. The model is recorded on the result ("aggressor_model"), on
    its passes and in the deck."""
    if model := (options.get("numerics") or {}).get("noise_model"):
        import glitch_noise_model
        return glitch_noise_model.simulate(case, spef, libs, cells_path, models_path, power, ground, ports, directory,
                                           run, args[0] if args else options.get("slews"), options.get("offsets"), model)

    def deck_run(place, **chosen):
        return _simulate_case(case, spef, libs, cells_path, models_path, power, ground, ports, place, run, cwd, *args,
                              **chosen)

    def marked(result, pads, circuit=None):
        # On the passes too: they are kept for every sample of a case, the result only for the one that decides it.
        return {**result, "aggressor_model": {"model": PAD_STEP, "nets": sorted(pads), "transistor_deck": circuit},
                "passes": [{**item, "pad_models": sorted(pads)} for item in result.get("passes", [])]}
    if options.get("near_step"):
        return marked(deck_run(directory, **options), options["near_step"])
    result = deck_run(directory, **options)
    if result.get("reason") != "deck_incomplete":
        return result
    pads = io_pad_aggressors(case, spef, libs, power, ground)
    held = spef["nets"][case["net"]]
    cells = {pin.get("inst") for pin in (held.get("driver") or {}, *held["sinks"])} - {None}
    # A step at the capacitors leaves out a path through a cell that both nets touch: no strict side then.
    if not pads or any(pin.get("inst") in cells for net in pads
                       for pin in (spef["nets"][net]["driver"], *spef["nets"][net]["sinks"])):
        return result
    if one_pad_model:
        raise PadCircuitIncomplete(pads, result)
    second = marked(deck_run(Path(directory) / "pad_step", **{**options, "near_step": pads, "shifts": None}), pads,
                    result.get("error"))
    return {**second, "passes": [*result.get("passes", []), *second["passes"]]}


def modelled_pads(result):
    """The aggressor nets that any deck of a case drove by a model of the pad instead of its circuit."""
    return sorted({net for item in (result or {}).get("passes") or () for net in item.get("pad_models", ())})


def pad_circuit_given_up(result):
    """Whether a deck of this record was given up and repeated on something else: neither the stock run nor its retry
    nor the extra convergence aids of a deck with IO rails left a waveform, or a deck of the candidate numerics, which
    are not retried, left none."""
    passes = [item for item in (result or {}).get("passes") or () if not item.get("reused_probe")]
    empty = [item.get("rows") is None for item in passes]
    for k, item in enumerate(passes):
        if not empty[k]:
            continue
        follows = k + 1 < len(passes) and passes[k + 1].get("attempt") == item.get("attempt")
        if (item.get("attempt") or "").startswith("candidate_"):  # a stopped probe is followed by the complete one
            if not (item["attempt"].endswith("probe") and follows and not empty[k + 1]):
                return True
        elif item.get("retry") and k and passes[k - 1].get("retry") and empty[k - 1]:
            return True
    return False


def _simulate_case(case, spef, libs, cells_path, models_path, power, ground, ports, directory, run, cwd,
                   slews=None, ideal=False, offsets=None, shifts=None, timing=None, numerics=None, start_delay=0.0,
                   stop_probe=False, near_step=frozenset(), aggressor_rising=None):
    """With real aggressor drivers, two passes: the first finds each aggressor driver's 50 %
    output time, the second aligns every aggressor edge to the same instant (the formula's
    assumption). With `ideal` aggressors (every aggressor an ideal edge at its coupling
    capacitors) the edges are aligned by construction and one pass runs. The peak deviation of every victim node from its settled value is measured.
    `offsets` {aggressor net: s} moves aggressor edges off the common instant
    (window_bound): the aligned pass is lengthened so the earliest edge stays at the
    original switching time; `shifts` from an earlier probe of the same case skip the probe.
    `numerics` {"tmax", "options"} (TWO_STAGE) runs `tran 2p <end> 0 <tmax>` with those Gear
    options and interpolates the 50 % crossings; None is the original transient.

    `start_delay` adds settling time before the aligned edges for an injected input pulse."""
    directory.mkdir(parents=True, exist_ok=True)
    settling = case.get("settling_s", 0.0)  # settled(): every deck of the case, the edges and the read window together
    t_switch, stop = 6e-9 + settling, 20e-9 + settling
    # A candidate decision-tier deck (numerics "no_retry") that does not complete is not retried: the REF-B decks decide.
    retry_allowed = not (numerics or {}).get("no_retry")
    vdd = core_supply(libs)
    lead = -min([0.0, *(offsets or {}).values()])
    late = max([0.0, *(offsets or {}).values()])  # an edge after the instant keeps its full settling time
    reuse = shifts is not None
    shifts = dict(shifts or {})
    measured = None
    copies = {} if ideal else _output_copies(case, spef, libs)
    shared = {} if ideal else {i: g for i, g in _shared_aggressors(case, spef).items()
                               if i not in copies.values()}
    for group in shared.values():
        if (set(group).intersection(near_step) or len({(offsets or {}).get(n, 0) for n in group}) > 1
                or len({shifts.get(n, 0) for n in group}) > 1):
            return {"error": "shared driver outputs require one stimulus time", "reason": "no_deck", "passes": []}

    def state_table_driver(net):
        driver = _switching(spef["nets"].get(net, {}).get("driver"))
        cell = _cell(libs, driver["cell"])[1] if driver and driver.get("cell") else None
        return cell and cell["state"].get("_unsupported") == "statetable"

    strict = set(copies) | {net for group in shared.values() for net in group}
    if not ideal and case.get("endpoint_gaps"):
        strict.update(a["net"] for a in case["aggressors"] if state_table_driver(a["net"]))
    if strict:
        aggressor_rising = case["state"] == "low"

    def aligned_shifts(crossing):
        target = max(crossing.values())
        times = dict(crossing)
        for group in shared.values():
            # Align the last crossing of the instance. Its physical output skew stays in the waveform.
            times.update(dict.fromkeys(group, max(crossing[n] for n in group)))
        return {net: hit - target for net, hit in times.items()}

    simulated = {}  # (deck text, stop) -> parsed waveform from this case's own probe
    passes = []
    aligned_deck = None

    def run_pass(path, wave, attempt, retry):
        began = time.monotonic()
        process = run(["ngspice", "-b", path], cwd)
        elapsed = time.monotonic() - began
        try:
            size = wave.stat().st_size
        except OSError:
            size = None
        passes.append({"attempt": attempt, "retry": retry, "reused_probe": False,
                       "ngspice_seconds": elapsed, "parse_seconds": None,
                       "rows": None, "columns": None, "waveform_bytes": size})
        return process
    for attempt in (("aligned",) if ideal or reuse else ("probe", "aligned")):
        at, end = ((t_switch + lead + start_delay, stop + lead + late + start_delay)
                   if attempt == "aligned" else (t_switch, stop))
        began = time.monotonic()
        if attempt == "aligned" and aligned_deck is not None:
            text, watch, drivers = aligned_deck
        else:
            text, watch, drivers = deck(case, spef, libs, cells_path, models_path, power, ground, ports,
                                        t_switch=at, shifts=shifts, slews=slews, ideal=ideal,
                                        offsets=offsets if attempt == "aligned" else None, near_step=near_step)
            text = deck_includes(text, directory / "include")
        columns = watch + drivers
        if (text, end) in simulated:
            # The aligned deck is the probe deck itself (one aggressor, or no aggressor shifted):
            # the same circuit and stop time, so ngspice's waveform is the probe's.
            rows = simulated[(text, end)]
            passes.append({"attempt": attempt, "retry": False, "reused_probe": True,
                           "ngspice_seconds": None, "parse_seconds": None, "rows": len(rows),
                           "columns": len(columns) + 2, "waveform_bytes": None})
            if timing is not None:
                timing["deck_generation"] += time.monotonic() - began
        else:
            wave = directory / f"{attempt}.txt"
            transient = f"tran 2p {end:.9g}" + (f" 0 {numerics['tmax']}" if numerics else "")
            vectors = " ".join(f"v({column})" for column in columns)
            # The transient plot otherwise retains every internal node and branch, per deck.
            body = (f"{text}\n.save {vectors}\n.control\nset num_threads=1\nset wr_singlescale\nset numdgt=7\n"
                    f"{transient}\nlet vibeic_sample = vector(length(time))\n"
                    f"wrdata {wave} {vectors} vibeic_sample\n.endc\n.end\n")
            if numerics:
                body = body.replace(".option method=gear\n", f".option method=gear {numerics['options']}\n")
            rows = None
            can_stop_probe = stop_probe and attempt == "probe" and len(drivers) > 1 and not offsets and not start_delay
            if can_stop_probe:
                # Start with a voltage comparison to avoid scheduling a time breakpoint.
                # Use the prefix only to find shifts.
                prefix = directory / "probe_prefix.sp"
                sense = "gt" if case["state"] == "low" else "lt"
                condition = "stop" + "".join(
                    f" when v({driver}) {sense} {vdd / 2:.17g}" for driver in drivers)
                condition += f" when {t_switch:.9g} lt time"
                observe = f"{condition}\n{transient}\nlet vibeic_count = length(time)\n"
                observe += "echo vibeic_probe_rows $&vibeic_count\n"
                prefix.write_text(body.replace(f"{transient}\n", observe, 1))
                wave.unlink(missing_ok=True)
                if timing is not None:
                    timing["deck_generation"] += time.monotonic() - began
                process = run_pass(prefix, wave, attempt, False)
                if _stopped(process):
                    return {"passes": passes, "error": f"ngspice {attempt} stopped at the victim's wall-time budget", "reason": "deck_timeout"}
                if _transient_complete(process, wave):
                    parsed = time.monotonic()
                    counts = re.findall(r"^\s*vibeic_probe_rows\s+([0-9]+)\s*$", process.stdout or "", re.M)
                    if len(counts) == 1:
                        try:
                            probe_rows = _read_wrdata(wave, len(columns), counts[0], 0.0, t_switch)
                        except (OSError, ValueError):
                            probe_rows = []
                        crossing = _aggressor_crossings(probe_rows, case, watch, vdd, t_switch - SETTLED_BEFORE_S,
                                                        interpolate=bool(numerics), rising=aggressor_rising, strict=strict)
                        parse_seconds = time.monotonic() - parsed
                        passes[-1].update(parse_seconds=parse_seconds, rows=len(probe_rows),
                                          columns=len(columns) + 2 if probe_rows else None)
                        if timing is not None:
                            timing["waveform_read"] += parse_seconds
                        if (probe_rows and probe_rows[-1][0] >= end * (1 - 1e-6)
                                and _native_row_counts(process) == counts):
                            rows = probe_rows  # The condition never stopped the full transient.
                        elif len(crossing) == len(case["aggressors"]):
                            trial_shifts = aligned_shifts(crossing)
                            trial_deck = deck(case, spef, libs, cells_path, models_path, power, ground, ports,
                                              t_switch=t_switch, shifts=trial_shifts, slews=slews, ideal=ideal,
                                              near_step=near_step)
                            trial_deck = (deck_includes(trial_deck[0], directory / "include"), *trial_deck[1:])
                            if trial_deck[0] != text:
                                aligned_deck, shifts = trial_deck, trial_shifts
                                continue
            if rows is None:
                if can_stop_probe:
                    began = time.monotonic()
                deck_path = directory / f"{attempt}.sp"
                deck_path.write_text(body)
                wave.unlink(missing_ok=True)  # only this ngspice invocation can supply its waveform
                if timing is not None:
                    timing["deck_generation"] += time.monotonic() - began
                process = run_pass(deck_path, wave, attempt, False)
                if _stopped(process):
                    return {"passes": passes, "error": f"ngspice {attempt} stopped at the victim's wall-time budget", "reason": "deck_timeout"}
                if retry_allowed and not _transient_complete(process, wave):
                    # ngspice's own convergence aids, then one retry of the same circuit.
                    wave.unlink(missing_ok=True)
                    deck_path = directory / f"{attempt}_retry.sp"
                    began = time.monotonic()
                    deck_path.write_text(body.replace(".option method=gear",
                                                      ".option method=gear reltol=0.003 itl4=500 gminsteps=20"))
                    if timing is not None:
                        timing["deck_generation"] += time.monotonic() - began
                    process = run_pass(deck_path, wave, attempt, True)
                    if _stopped(process):
                        return {"passes": passes, "error": f"ngspice {attempt} stopped at the victim's wall-time budget", "reason": "deck_timeout"}
                if retry_allowed and not _transient_complete(process, wave) and re.search(r"(?m)^VR_", text):
                    # A deck with an IO cell's own rails: more of ngspice's convergence aids (node shunts, gmin and
                    # source stepping), decision tier only; no wall-clock limit is added.
                    wave.unlink(missing_ok=True)
                    deck_path = directory / f"{attempt}_aids.sp"
                    began = time.monotonic()
                    deck_path.write_text(body.replace(
                        ".option method=gear", ".option method=gear rshunt=1e12 gmin=1e-10 gminsteps=100 srcsteps=100 "
                                               "itl1=1000 itl4=1000"))
                    if timing is not None:
                        timing["deck_generation"] += time.monotonic() - began
                    process = run_pass(deck_path, wave, attempt, True)
                    if _stopped(process):
                        return {"passes": passes, "error": f"ngspice {attempt} stopped at the victim's wall-time budget", "reason": "deck_timeout"}
                if not _transient_complete(process, wave):
                    tail = " ".join(((process.stdout or "") + (process.stderr or "")).split()[-40:]) if process else ""
                    return {"passes": passes, "error": f"ngspice {attempt} did not complete: {tail}", "reason": "deck_incomplete"}
                began = time.monotonic()
                rows = []
                try:
                    counts = _native_row_counts(process)
                    if len(counts) != 1:
                        raise ValueError(f"expected one native row count, got {counts}")
                    _read_wrdata(wave, len(columns), counts[0], 0.0, end, rows=rows)
                except (OSError, ValueError) as exc:
                    return {"passes": passes, "error": f"ngspice {attempt} waveform is unreadable: {exc}",
                            "reason": "deck_incomplete"}
                finally:
                    elapsed = time.monotonic() - began
                    passes[-1].update(parse_seconds=elapsed, rows=len(rows), columns=len(columns) + 2 if rows else None)
                    if timing is not None:
                        timing["waveform_read"] += elapsed
            simulated[(text, end)] = rows
        settled_rows = [v for t, v in rows if t <= t_switch - SETTLED_BEFORE_S]
        if settled_rows:
            _check_settled(case, spef, libs, settled_rows[-1], watch, vdd, power, ground)
        crossing = _aggressor_crossings(rows, case, watch, vdd, t_switch - SETTLED_BEFORE_S,
                                        interpolate=bool(numerics), rising=aggressor_rising, strict=strict)
        if len(crossing) != len(case["aggressors"]):
            direction = "" if aggressor_rising is None else " in the requested direction"
            return {"passes": passes, "error": f"an aggressor driver did not switch{direction} in the {attempt} pass",
                    "reason": "deck_incomplete",
                    "switched": len(crossing), "aggressors": len(case["aggressors"])}
        if attempt == "probe":
            shifts = aligned_shifts(crossing)
            continue
        if not settled_rows:
            return {"passes": passes, "error": "no settled window"}
        base = settled_rows[-1][:len(watch)]
        peaks = [0.0] * len(watch)
        # The receiver's absolute voltage, as its distance from the held rail: the simulated quiet
        # level plus the bump (highest voltage of a low victim, VDD minus the lowest of a high one).
        # Margins (VIL, VDD - VIH) are distances from that rail, so they are judged on this; the
        # bump alone (`peaks`, from the node's own quiet level) is what the bounds are checked on.
        window_rows = [values for t, values in rows if t >= t_switch - 1e-9]
        for values in window_rows:
            peaks = [max(peaks[i], abs(values[i] - base[i])) for i in range(len(watch))]
        levels = [rail_distance([values[i] for values in window_rows], case["state"], vdd) for i in range(len(watch))]
        spread = (max(crossing.values()) - min(crossing.values())) if crossing else None
        victim = spef["nets"][case["net"]]
        receivers = {f"{s['inst']}/{s['pin']}": peaks[watch.index(_node(s["node"]))]
                     for s in victim["sinks"] if _node(s["node"]) in watch}
        receiver_levels = {f"{s['inst']}/{s['pin']}": levels[watch.index(_node(s["node"]))]
                           for s in victim["sinks"] if _node(s["node"]) in watch}
        measured = {"simulated_v": max(peaks), "receivers_v": receivers, "receivers_level_v": receiver_levels,
                    "receiver_level_max_v": max(receiver_levels.values(), default=None),
                    "receiver_max_v": max(receivers.values(), default=None),
                    "held_v": max(base) if case["state"] == "high" else min(base),
                    "aggressor_edge_spread_s": spread, "shifts": shifts, "aggressor_crossings_s": crossing}
        if copies:
            measured["pessimistic_output_copies"] = copies
        driver_inputs = [line[len("* driver_inputs "):] for line in text.splitlines() if line.startswith("* driver_inputs ")]
        if driver_inputs:
            measured["driver_inputs"] = driver_inputs
        if settling:
            measured["settling_s"] = settling
    return {**measured, "passes": passes}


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
    """(VIL, VIH) of a full-swing transfer curve, swept either way: the last sweep points outside the
    outermost inputs where |gain| reaches 1. The first point inside gives up to one step too much margin; a
    straight line between the two still passed the crossing at 62 of 1,196 gf180mcuD receiver margins. Never the
    end of the sweep itself: a margin of zero would read as no margin."""
    if len(xs) < 5 or abs(ys[0] - ys[-1]) < 0.8 * vdd:
        return None
    gains = [(ys[i + 1] - ys[i - 1]) / (xs[i + 1] - xs[i - 1]) for i in range(1, len(xs) - 1)]
    steep = [i for i, gain in enumerate(gains, 1) if abs(gain) >= 1]
    if not steep:
        return None
    ends = xs[max(steep[0] - 1, 1)], xs[min(steep[-1] + 1, len(xs) - 2)]
    return min(ends), max(ends)


def _names_pin(expr, pin_name):
    return bool(expr) and re.search(rf"(?<![\w\[\].]){re.escape(pin_name)}(?![\w\[\].])", expr) is not None


def sensitised(cell, pin_name, tie):
    """Whether the input combination `tie` {other input: 0/1} lets `pin_name` act on a sequential
    cell: under some stored state, flipping the pin changes the Liberty next_state (or
    data_in), clocked_on/enable, clear, preset, or an output function. A data-type pin (named in
    an ff's next_state or a latch's data_in, and in none of the cell's clocked_on, enable, clear
    or preset) acts on storage only in the clock phase where the storage it feeds takes data:
    the clocked_on of every ff whose next_state names it is false (the master is transparent;
    the receiver's capture aperture is not modelled here, it is judged by the same input stage
    probed in that phase) and the enable of every latch whose data_in names it is true. The
    phase rule is applied only where it is modelled: it is skipped (every combination is kept)
    when an output function names the pin (a combinational path to the output acts in every
    phase), or when a group the pin feeds is not a plain single-clock ff/latch (clocked_on_also,
    an attribute not listed below, another storage kind, or a statetable in the cell). A
    combinational cell is always sensitised (its curves are unchanged); an expression that
    cannot be evaluated counts as sensitised (the curve is kept)."""
    groups = [g for k, g in cell["state"].items() if k != "_names" and isinstance(g, dict)]
    if not groups:
        return True
    control = any(_names_pin(g.get(key), pin_name) for g in groups for key in ("clocked_on", "enable", "clear", "preset"))
    feeds = [g for g in groups if _names_pin(g.get("next_state"), pin_name) or _names_pin(g.get("data_in"), pin_name)]
    outputs = [p.get("function") for p in cell["pins"].values()
               if p.get("direction") in ("output", "inout") and p.get("function")]
    pairs = cell["state"].get("_names", [])
    modelled = {"ff": {"kind", "next_state", "clocked_on", "clear", "preset", "clear_preset_var1", "clear_preset_var2"},
                "latch": {"kind", "data_in", "enable", "clear", "preset", "clear_preset_var1", "clear_preset_var2"}}
    phase = (feeds and not control and not cell["state"].get("_unsupported")
             and not any(_names_pin(f, pin_name) for f in outputs)
             and all(set(g) <= modelled.get(g.get("kind"), set()) for g in feeds))
    if phase:
        try:
            for g in feeds:
                if g["kind"] == "ff" and g.get("clocked_on") and evaluate(g["clocked_on"], dict(tie)):
                    return False  # its clock at the active level: the master holds, the pin reaches no state node
                if g["kind"] == "latch" and g.get("enable") and not evaluate(g["enable"], dict(tie)):
                    return False  # latch closed
        except (KeyError, IndexError, TypeError):
            return True
    expressions = [g.get(key) for g in groups
                   for key in ("next_state", "data_in", "clocked_on", "enable", "clear", "preset") if g.get(key)]
    expressions += outputs
    for stored in itertools.product((0, 1), repeat=len(pairs)):
        state = {}
        for value, pair in zip(stored, pairs):
            state[pair[0]] = value
            if len(pair) > 1:
                state[pair[1]] = 1 - value
        for expr in expressions:
            try:
                low = evaluate(expr, {**tie, **state, pin_name: 0})
                high = evaluate(expr, {**tie, **state, pin_name: 1})
            except (KeyError, IndexError, TypeError):
                return True
            if low != high:
                return True
    return False if pairs else True


def first_step_jump(xs, ys):
    """The curve's transition happens at the first sweep step: the operating point selected a
    state of a storage loop, so the curve is not a transfer curve of the swept pin."""
    if len(xs) < 3 or xs[2] == xs[0]:
        return False
    return abs((ys[2] - ys[0]) / (xs[2] - xs[0])) >= 1


def characterize(libs, cells_path, models_path, devices, receivers, drivers, power, ground,
                 directory, run, cwd, *, points=4000, vector_limit=256, workers=1):
    """DC transfer curves of every receiver pin (all other-input vectors) and the DC output characteristic of
    every driver without a timing arc. One ngspice deck per input combination, `workers` side by side: in one
    shared deck a single combination that needs gmin stepping made every other one repeat it at that sweep point
    (sky130 mux4_2, 192 combinations: 2.3 h)."""
    from concurrent.futures import ThreadPoolExecutor
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    vdd = core_supply(libs)
    lines = [f"* PDK cell DC characteristics", f".include {models_path}", f".include {cells_path}", BINNING,
             f"VSUP vdd 0 {vdd}", "VIN vin 0 0"]
    instances, curves = [], []
    storage = {}
    insensitive, considered = {}, set()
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
        considered.add(f"{cell_name}/{pin}")
        for vector in itertools.product((0, 1), repeat=len(others)):
            name = f"xr{len(curves)}"
            tie = dict(zip(others, vector))
            # A sequential cell's input margin comes only from combinations where the pin acts
            # (Liberty): with the pin deselected, the probed node can be a held, bistable loop
            # whose DC "curve" is the solver's flip, not an input threshold.
            if not sensitised(cell, pin, tie):
                insensitive.setdefault(f"{cell_name}/{pin}", 0)
                insensitive[f"{cell_name}/{pin}"] += 1
                continue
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
            probes = []
            for node in nodes:
                external = mapped[ports.index(node)] if node in ports else f"{name}.{node}"
                curves.append((cell_name, pin, (len(instances), len(probes)), node, tie))
                probes.append(external)
            if cell["state"]:
                storage[len(instances)] = [(ports.index(p), value) for p, value in tie.items()]
            instances.append((f"{name} {' '.join(mapped)} {cell_name}", probes))
    try:
        holding, held = hold_resistance(libs, cells_path, models_path, devices, drivers, power, ground,
                                        directory, run, cwd)
    except RuntimeError as exc:
        holding, held = {}, {"error": repr(exc)}
    unsensitised = {key: {"vil": None, "vih": None, "curves": 0, "nodes": [], "insensitive_vectors": insensitive[key],
                          "reason": "no input combination sensitises the pin (Liberty next_state/function, clock phase)"}
                    for key in sorted(considered) if key in insensitive
                    and not any(f"{c[0]}/{c[1]}" == key for c in curves)}
    if not curves:
        return {}, holding, {"curves": 0, "holding": held, "pins": unsensitised}
    # Swept up and down: a state-holding stage (a flop's asynchronous set or reset) flips only
    # in the direction that leaves its held state.
    step = vdd / points  # half a step past the end: the summed steps may round past it, and ngspice then drops that point

    def sweep(index):
        instance, probes = instances[index]
        folder = directory / f"dc_{index}"
        folder.mkdir(exist_ok=True)
        waves = {"up": folder / "dc.txt", "down": folder / "dc_down.txt"}
        vectors = [f"v({p})" for p in probes]
        deck = folder / "dc.sp"
        deck.write_text("\n".join([*lines, instance]) + "\n.control\nset num_threads=1\nset wr_singlescale\nset numdgt=12\n"
                        f"dc VIN 0 {vdd + step / 2:.9g} {step:.9g}\n"
                        f"let vibeic_sample = vector(length({vectors[0]}))\n"
                        f"wrdata {waves['up']} " + " ".join(vectors) + " vibeic_sample\n"
                        f"dc VIN {vdd} {-step / 2:.9g} {-step:.9g}\n"
                        f"let vibeic_sample = vector(length({vectors[0]}))\n"
                        f"wrdata {waves['down']} " + " ".join(vectors) + " vibeic_sample\n.endc\n.end\n")
        for wave in waves.values():
            wave.unlink(missing_ok=True)
        process = run(["ngspice", "-b", deck], cwd)
        if process is None or process.returncode:
            raise RuntimeError(f"ngspice DC characterization did not complete ({deck})")
        counts = _native_row_counts(process)
        if len(counts) != 2:
            raise RuntimeError(f"ngspice DC characterization expected two native row counts, got {counts} ({deck})")
        rows = {}
        for (direction, wave), count in zip(waves.items(), counts):
            start, end = (0.0, vdd) if direction == "up" else (vdd, 0.0)
            try:
                rows[direction] = _read_wrdata(wave, len(vectors), count, start, end)
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"ngspice DC characterization {direction} sweep is unreadable: {exc}") from exc
        return rows

    def recrosses(ys):
        sides = [y >= vdd / 2 for y in ys]
        return sum(a != b for a, b in zip(sides, sides[1:])) > 1

    def ramp(args):
        # DC can repeatedly pick different equilibria of the same storage loop, even
        # when both endpoints agree. Follow one continuous trajectory instead. Exercise
        # each other input in turn before settling back to the specified vector, so a
        # clock or enable can load the stage regardless of its active polarity.
        index, direction, pulse = args
        instance, probes = instances[index]
        folder = directory / f"dc_{index}"
        deck = folder / f"ramp_{direction}_{pulse}.sp"
        wave = deck.with_suffix(".txt")
        start, end = (0, vdd) if direction == "up" else (vdd, 0)
        # Trapezoidal ringing after the preload can trigger the first-step guard at a settled rail.
        circuit = lines[:-1] + [".option method=gear", f"VIN vin 0 PWL(0 {start} 10n {start} 1010n {end})"]
        if pulse is not None:
            port, bit = storage[index][pulse]
            fields = instance.split()
            fields[port + 1] = "pre"
            instance = " ".join(fields)
            a, b = bit * vdd, (1 - bit) * vdd
            circuit.append(f"VPRE pre 0 PWL(0 {a} 2n {a} 2.1n {b} 5n {b} 5.1n {a})")
        vectors = " ".join(f"v({p})" for p in probes)
        # Keep the DC input resolution over a microsecond to limit propagation delay bias.
        dt = 1e-6 / points
        deck.write_text("\n".join([*circuit, instance, ".control", "set num_threads=1", "set wr_singlescale",
                                   "set numdgt=15", f"tran {dt} 1010n 0 {dt}",
                                   "let vibeic_sample = vector(length(v(vin)))",
                                   f"wrdata {wave} v(vin) {vectors} vibeic_sample", "quit", ".endc", ".end", ""]))
        wave.unlink(missing_ok=True)
        process = run(["ngspice", "-b", deck], cwd)
        counts = _native_row_counts(process) if process is not None and not process.returncode else []
        if len(counts) != 1:
            raise RuntimeError(f"ngspice storage ramp did not complete ({deck})")
        try:
            rows = _read_wrdata(wave, len(probes) + 1, counts[0], 0, 1010e-9)
            curve = [(v[0], v[1:]) for t, v in rows if t >= 10e-9]
            if (len(curve) < 5 or abs(curve[0][0] - start) > step or abs(curve[-1][0] - end) > step
                    or any((b[0] - a[0]) * (end - start) <= 0 for a, b in zip(curve, curve[1:]))):
                raise ValueError("incomplete or non-monotonic ramp")
            return curve
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"ngspice storage ramp is unreadable ({deck}): {exc}") from exc

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(instances)))) as pool:
        sweeps = list(pool.map(sweep, range(len(instances))))
        # Revisit the same stage across all vectors: a flat DC solution can hide
        # its transition in a different stored state. Keep clean DC measurements.
        unstable = {(cell, pin, node) for cell, pin, (i, col), node, _ in curves if i in storage
                    for rows in sweeps[i].values() if recrosses([v[col] for _, v in rows])}
        retry = sorted({i for cell, pin, (i, _), node, _ in curves if (cell, pin, node) in unstable})
        jobs = [(i, direction, pulse) for i in retry for direction in sweeps[i]
                for pulse in [None, *range(len(storage[i]))]]
        ramps = {}
        for (index, _, _), rows in zip(jobs, pool.map(ramp, jobs)):
            ramps.setdefault(index, []).append(rows)
    margins, detail = {}, {"curves": len(curves), "valid": 0, "pins": {}, "sweeps": sorted(sweeps[0])}

    def transfers():
        for cell_name, pin, (index, column), node, tie in curves:
            key = f"{cell_name}/{pin}"
            record = detail["pins"].setdefault(key, {"vil": None, "vih": None, "curves": 0, "nodes": set()})
            retry_node = (cell_name, pin, node) in unstable
            for rows in sweeps[index].values():
                ys = [v[column] for _, v in rows]
                if retry_node and recrosses(ys):
                    record["dc_recrossings"] = record.get("dc_recrossings", 0) + 1
                    continue
                yield record, node, [x for x, _ in rows], ys
            if retry_node:
                for rows in ramps[index]:
                    ys = [v[column] for _, v in rows]
                    if recrosses(ys):
                        raise RuntimeError(f"storage ramp still recrosses at {key} {node} {tie}")
                    record["storage_ramps"] = record.get("storage_ramps", 0) + 1
                    yield record, node, [x for x, _ in rows], ys

    for record, node, xs, ys in transfers():
        points_ = unity_gain_points(xs, ys, vdd)
        record["curves"] += 1
        if points_ is None:
            continue
        if first_step_jump(xs, ys):  # not a measurement: no margin from this combination
            record["first_step_jumps"] = record.get("first_step_jumps", 0) + 1
            continue
        detail["valid"] += 1
        record["nodes"].add(node)
        vil, vih = points_
        record["vil"] = vil if record["vil"] is None else min(record["vil"], vil)
        record["vih"] = vih if record["vih"] is None else max(record["vih"], vih)
    for key, record in detail["pins"].items():
        record["nodes"] = sorted(record["nodes"])
        if key in insensitive:
            record["insensitive_vectors"] = insensitive[key]
        cell_name, pin = key.rsplit("/", 1)
        if record["vil"] is not None:
            margins[(cell_name, pin, "low")] = record["vil"]
            margins[(cell_name, pin, "high")] = vdd - record["vih"]
        elif record.get("first_step_jumps"):
            record["reason"] = ("every sensitised curve jumps at the first sweep step (a storage state picked "
                                "by the operating point, not a transfer curve): no margin")
    detail["pins"].update(unsensitised)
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
    vdd = core_supply(libs)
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
            probes.append((cell_name, pin, state, f"vf{name}", None if plan.get("sequential") else plan.get("static")))
    if not probes:
        return {}, {}
    wave = directory / "hold.txt"
    deck = directory / "hold.sp"
    deck.write_text("\n".join(lines) + "\n.control\nset num_threads=1\nset wr_singlescale\nset numdgt=7\n"
                    "tran 10p 3n\nlet vibeic_sample = vector(length(time))\nwrdata " + str(wave) + " "
                    + " ".join(f"i({p[3]})" for p in probes) + " vibeic_sample\n.endc\n.end\n")
    wave.unlink(missing_ok=True)
    process = run(["ngspice", "-b", deck], cwd)
    if not _transient_complete(process, wave):
        raise RuntimeError("ngspice holding characterization did not complete")
    counts = _native_row_counts(process)
    if len(counts) != 1:
        raise RuntimeError(f"ngspice holding characterization expected one native row count, got {counts}")
    try:
        last = _read_wrdata(wave, len(probes), counts[0], 0.0, 3e-9)[-1][1]
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"ngspice holding characterization waveform is unreadable: {exc}") from exc
    holding, detail = {}, {}
    for k, (cell_name, pin, state, _, values) in enumerate(probes):
        current = last[k]
        # ngspice reports a source's current flowing into its + node: the cell sinks it when
        # holding low (source current negative) and sources it when holding high (positive).
        pulls_back = current < 0 if state == "low" else current > 0
        key = (cell_name, pin, state)
        record = detail.setdefault(f"{cell_name}/{pin}/{state}", {"sets": 0, "valid": 0, "ohm": None, "vectors": []})
        record["sets"] += 1
        valid = pulls_back and current != 0
        if values is not None:  # each combinational holding vector's own chord (the deck holds with the weakest)
            record["vectors"].append([values, level / abs(current) if valid else None])
        if not valid:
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


def attach_holding_vectors(cases, drivers):
    """Each case held by the PDK holding chord gets its driver's per-vector chords (hold_resistance detail), so the
    transistor deck holds the victim with the weakest vector the netlist ties allow (_victim_plan)."""
    for case in cases:
        vectors = (drivers.get(f"{case.get('driver')}/{case.get('driver_pin')}/{case['state']}") or {}).get("vectors")
        if case.get("holding_basis") == HOLDING_LABEL and vectors:
            case["holding_vectors"] = vectors


#: Receiver capacitance of an input pin (the CCS receiver_capacitance idea, measured with ngspice): a pad
#: cell's Liberty pin capacitance is not its transistor input loading (gf180mcuD bi_24t A: 38 fF), so a network
#: that takes it there slows the edge driving the pin and loads the net it is on. The pin is ramped across the full
#: swing and back, once with the libraries' stimulus edge and once quasi-statically (RECEIVER_CAP_SLOW_S), in every
#: static vector of the cell's other inputs that holds its three-state outputs off (as deck() holds an IO load). Each
#: native time step gives C(V) = dq / dV. The STA copy keeps the least magnitude on the two-ramp deck, clamped
#: to Liberty. The screen uses signed minima from each DC rail, including a separate high-start deck. (On gf180mcuD bi_24t
#: an output-off vector gave the least at tt, ff_n40 and ss only; output-on vectors are not measured.)
RECEIVER_CAP_SLOW_S = 2e-9
#: PWL corners per ramp: ngspice puts a time point at each, so no step straddles a ramp end.
RECEIVER_CAP_WINDOWS = 10
#: A pin that draws DC current (more than this fraction of its swing charge over a ramp) is not a capacitance.
RECEIVER_CAP_DC_FRACTION = 0.01
#: A flop's latch can start balanced and flip only after some time (sky130 edfxtp_1 at 25 C: 0.9 ns, just before the
#: 2 ns ramp); that transient looks like DC current. When a deck is refused for it, every deck that starts at the
#: same rail (the latch flips in the others too) runs again with its ramp starting here. The same check then refuses a
#: real DC path, whose current does not end. Decks of a rail without a refusal are never repeated.
RECEIVER_CAP_SETTLED_S = 20e-9
RECEIVER_CAP_VERSION = "receiver_capacitance v5 (a rail refused for DC current is measured again from a settled start)"


def receiver_capacitance(libs, cells_path, models_path, devices, pins, power, ground, directory, run, workers=1):
    """{(cell, pin): {"min_f", "max_f", "swing_min_f", "swing_max_f", "vectors", "key"}} for the requested input pins
    (see RECEIVER_CAP_SLOW_S); a pin whose cell has no transistor view, a port that is neither a Liberty signal pin
    nor the core rails (another supply domain), more than 8 other inputs, an incomplete deck or a DC current is left
    out (its Liberty value stays and the screen keeps excluding it). Cached under `directory` by the sha256 of the
    method, the corner, the ngspice identity, the models, the cell's subcircuit with every subcircuit it instantiates
    and the measured vector set; with no ngspice identity nothing is cached. The DC check
    counts after a settled start (RECEIVER_CAP_SETTLED_S)."""
    from concurrent.futures import ThreadPoolExecutor
    import glitch_deck_cache
    directory = Path(directory)
    try:
        simulator = glitch_deck_cache.simulator_id()
    except OSError:
        simulator = None
    vdd = core_supply(libs)
    fast = stimulus_edge_s(libs)
    models_text = Path(models_path).read_text(errors="replace")
    cells_text = Path(cells_path).read_text(errors="replace")

    def one(item):
        cell_name, pin_name = item
        lib, cell = _cell(libs, cell_name)
        entry = devices.get(cell_name.lower())
        if not cell or not entry or pin_name not in cell["pins"]:
            return None
        ports = entry[0]
        signal = {p for p, a in cell["pins"].items() if a["direction"] in ("input", "output", "inout")}
        if pin_name not in ports or any(p not in signal and p not in (power, ground) for p in ports):
            return None
        others = sorted(p for p in ports if p != pin_name and (cell["pins"].get(p) or {}).get("direction") == "input")
        if len(others) > 8:
            return None

        def job_folder(job, settled=False):
            ramp, k, _, high = job
            return directory / "receiver_cap" / (("settled_" if settled else "") + ("high" if high else "low")) / re.sub(
                r"[^\w]", "_", f"{cell_name}_{pin_name}_{ramp:.3g}_{k}")

        def measure(job, settled=False):
            """(loads, swing charges, rail table) of one deck; False for a DC current, None for an unusable run."""
            # One deck per (edge rate, static vector), so the decks run side by side and a slow one holds no other.
            ramp, k, vector, high = job
            hold = max(5e-10, ramp / 2)
            late = RECEIVER_CAP_SETTLED_S - hold if settled else 0.0
            t1, t3 = hold + late, 2 * hold + ramp + late
            stop = t3 + ramp + hold
            level = dict(zip(others, vector))
            mapped = ["vdd" if port == power or (port in level and level[port]) else
                      "0" if port == ground or port in level else "p" if port == pin_name else f"x_{port}"
                      for port in ports]
            if high:
                stop = t1 + ramp + hold
            ramps = ((t1, vdd, 0),) if high else ((t1, 0, vdd), (t3, vdd, 0))
            folder = job_folder(job, settled)
            folder.mkdir(parents=True, exist_ok=True)
            wave, deck = folder / "cap.txt", folder / "cap.sp"
            deck.write_text("\n".join([
                "* IO-cell receiver capacitance", f".include {models_path}", f".include {cells_path}", BINNING,
                f"VSUP vdd 0 {vdd}",
                # A corner at every window edge: ngspice puts a time point there, so each window's charge is a sum
                # over native points, not an interpolation.
                f"VIN in 0 PWL(0 {vdd if high else 0} " + " ".join(
                    f"{t0 + w * ramp / RECEIVER_CAP_WINDOWS:.9g} {v0 + (v1 - v0) * w / RECEIVER_CAP_WINDOWS:.9g}"
                    for t0, v0, v1 in ramps for w in range(RECEIVER_CAP_WINDOWS + 1))
                + f" {stop:.9g} 0)", "VM in p 0", f"X1 {' '.join(mapped)} {cell_name}"])
                + f"\n.option method=gear maxord=1\n.control\nset num_threads=1\nset wr_singlescale\nset numdgt=10"
                f"\ntran {ramp / 25:.6g} {stop:.6g} 0 {hold / 20:.6g}\nlet vibeic_sample = vector(length(time))\n"
                f"wrdata {wave} v(in) i(vm) vibeic_sample\n.endc\n.end\n")
            wave.unlink(missing_ok=True)
            process = run(["ngspice", "-b", deck], folder)
            counts = _native_row_counts(process) if _transient_complete(process, wave) else []
            try:
                rows = _read_wrdata(wave, 2, counts[0], 0.0, stop) if len(counts) == 1 else None
            except (OSError, ValueError):
                rows = None
            if not rows:
                return None
            times = [r[0] for r in rows]
            volts = [r[1][0] for r in rows]
            # Charge into the pin (ngspice's source current flows into the + node, here the pin side). The deck
            # integrates by backward Euler, so a step's charge is its end current times its length, exactly.
            current = [r[1][1] for r in rows]
            charge = [0.0]
            for j in range(1, len(rows)):
                charge.append(charge[-1] + current[j] * (times[j] - times[j - 1]))

            def at(t, series=charge):
                j = min(max(bisect_right(times, t), 1), len(times) - 1)
                t0, t1_ = times[j - 1], times[j]
                return series[j - 1] + (series[j] - series[j - 1]) * ((t - t0) / (t1_ - t0) if t1_ > t0 else 0.0)
            steps, swings = [], []
            for start, initial, final in ramps:
                swing = abs(at(start + ramp) - at(start))
                # Only the first ramp starts at a DC operating point. A post-ramp tail can be settling.
                leak = abs(at(t1 - hold * 0.01, current))
                if not swing:
                    return None
                if start == t1 and leak * ramp > RECEIVER_CAP_DC_FRACTION * swing:
                    return False
                swings.append(swing / vdd)
                # Every native step inside the ramp: C(V) = dq / dV over that step.
                inside = [j for j in range(1, len(rows)) if times[j - 1] >= start * (1 - 1e-12)
                          and times[j] <= (start + ramp) * (1 + 1e-12) and volts[j] != volts[j - 1]]
                if not inside:
                    return None
                signed = [(charge[j] - charge[j - 1]) / (volts[j] - volts[j - 1]) for j in inside]
                steps.extend(map(abs, signed))
                if start == t1:
                    # Include every step intersecting the excursion, including a partial last step.
                    if (abs(volts[inside[0] - 1] - initial) > 1e-6 * vdd
                            or abs(volts[inside[-1]] - final) > 1e-6 * vdd):
                        return None
                    table = [min(c for j, c in zip(inside, signed)
                                 if abs(volts[j - 1] - initial) < vdd * i / 20) for i in range(1, 21)]
            return steps, swings, table

        # The static vectors with the cell's three-state outputs held off, as deck() holds an IO load (its input
        # loading is what couples): on gf180mcuD bi_24t an enabled output stage gave a larger A loading (ss_125C,
        # fast edge: 8.8 fF least against 6.8 fF) and a 2 ns ramp into its open PAD ran for tens of minutes.
        three = [a["three_state"] for p, a in cell["pins"].items()
                 if a.get("three_state") and a.get("direction") in ("output", "inout")]

        def held_off(vector):
            try:
                return all(evaluate(expr, dict(zip(others, vector))) == 1 for expr in three)
            except (KeyError, IndexError, TypeError, ValueError):
                return False
        vectors = list(itertools.product((0, 1), repeat=len(others)))
        vectors = [v for v in vectors if held_off(v)] or vectors
        jobs = [(ramp, k, vector, high) for high in (False, True)
                for ramp in (fast, RECEIVER_CAP_SLOW_S) for k, vector in enumerate(vectors)]
        parts = [RECEIVER_CAP_VERSION, repr((vdd, lib.get("temperature"), fast)), pin_name,
                 repr(others), repr(vectors), simulator or "", models_text, _subckt_closure(cells_text, cell_name)]
        # A shared store always goes through its checked native deck outputs.
        # Local summary reuse must likewise bind nested model contents and the
        # startup/search context of every possible deck, including settled retries.
        shared = bool(os.environ.get(glitch_deck_cache.CELL_DECKS_ENV))
        local = simulator is not None and not shared
        if local:
            folders = tuple(job_folder(job, settled) for job in jobs for settled in (False, True))
            try:
                if not all(Path(path).is_absolute() for path in (models_path, cells_path)):
                    raise ValueError("receiver capacitance include path is not absolute")
                model_expansion = glitch_deck_cache.expanded(models_path, folders=folders)
                # Keep the old subcircuit-specific closure for the usual flat
                # cell file. If it includes other files, bind that expansion too.
                cell_expansion = (glitch_deck_cache.expanded(cells_path, folders=folders)
                                  if re.search(r"(?im)^\s*\.(?:inc|include|lib)\b", cells_text) else "")
                startup = [glitch_deck_cache._startup_content(folder, folder) for folder in folders]
                parts.extend([glitch_deck_cache.FORMAT, model_expansion, cell_expansion, *startup])
            except (OSError, ValueError):
                local = False  # unresolved dependency: measure, don't reuse a summary
        key = hashlib.sha256("\0".join(parts).encode()).hexdigest()
        cached = directory / "receiver_cap" / f"{key}.json"
        if local:
            try:
                return json.loads(cached.read_text())
            except (OSError, ValueError):
                pass
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            measured = list(pool.map(measure, jobs))
            # Keep the original two-ramp deck for STA, even if the extra rail measurement failed.
            half = len(jobs) // 2
            measured, falling = (
                list(pool.map(lambda job: measure(job, settled=True), rail)) if False in results else results
                for rail, results in ((jobs[:half], measured[:half]), (jobs[half:], measured[half:])))
        valid = all(measured)
        steps = [w for m in measured if m for w in m[0]]
        swings = [w for m in measured if m for w in m[1]]
        if not valid or not steps:
            return None
        liberty = cell["pins"][pin_name]["capacitance_f"]
        record = {"min_f": min(min(steps), liberty), "step_min_f": min(steps), "max_f": max(steps),
                  "swing_min_f": min(swings), "swing_max_f": max(swings), "vectors": len(vectors),
                  "ramps_s": [fast, RECEIVER_CAP_SLOW_S], "liberty_f": liberty, "key": key}
        if all(falling):
            record["vdd"] = vdd
            record["excursion_f"] = {rail: list(map(min, zip(*(m[2] for m in runs))))
                                     for rail, runs in (("low", measured), ("high", falling))}
        if local or (shared and simulator is not None):
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_text(json.dumps(record))
        return record

    found = {item: one(item) for item in sorted(pins)}
    return {item: record for item, record in found.items() if record is not None}


def _subckt_closure(text, name):
    """The .subckt body of `name` and of every subcircuit it instantiates (recursively), in a fixed order."""
    bodies, todo, seen = [], [name.lower()], set()
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        seen.add(current)
        body = re.search(rf"(?ims)^\.subckt\s+{re.escape(current)}\s.*?^\.ends\b", text)
        if not body:
            continue
        bodies.append(body[0])
        for statement in _spice_statements(body[0]):
            words = " ".join(line.lstrip("+") for line in statement).split()
            if words and words[0][:1].lower() == "x":
                todo += [w.lower() for w in words[1:] if "=" not in w][-1:]
    return "\n".join(sorted(bodies))


def switching_receiver_pins(spef, libs):
    """{(cell, input pin)} on switching nets: the pins a screen network or an aggressor edge
    can see (a pin on a tie or constant net never switches and never sits on a screened net)."""
    found = set()
    for entry in spef["nets"].values():
        _, dcell = _cell(libs, (entry.get("driver") or {}).get("cell"))
        dpin = dcell["pins"].get(entry["driver"].get("pin")) if dcell else None
        if dpin is None or held_states(dpin) != HOLD_STATES:
            continue
        for sink in entry["sinks"]:
            _, cell = _cell(libs, sink.get("cell"))
            pin = (cell["pins"].get(sink.get("pin")) or {}) if cell else {}
            if pin.get("direction") == "input":
                found.add((sink["cell"], sink["pin"]))
    return found


def receiver_libraries(libs, lib_paths, caps, directory):
    """(paths, problem): Liberty paths for the second OpenSTA run, in which every pin of `caps` {(cell, pin): F}
    states that capacitance (receiver_capacitance's measured minimum); `libs` (the parsed `lib_paths`, same order)
    only say which file holds which cell and are never changed. All or nothing: when a pin cannot be written,
    paths is None and `problem` names the pins and the file."""
    paths = list(map(str, lib_paths))
    placed = set()
    for k, lib in enumerate(libs):
        mine = {key: value for key, value in caps.items() if key[0] in lib["cells"] and key not in placed}
        if not mine:
            continue
        placed |= mine.keys()
        copy = liberty_receiver_copy(paths[k], mine, lib["cap_f"], Path(directory) / f"{k}_{Path(paths[k]).name}")
        if copy is None:
            return None, (f"the Liberty copy could not state {', '.join(f'{c}/{p}' for c, p in sorted(mine))} "
                          f"in {Path(paths[k]).name}")
        paths[k] = str(copy)
    if placed != set(caps):
        return None, f"no Liberty file holds {', '.join(f'{c}/{p}' for c, p in sorted(set(caps) - placed))}"
    return paths, None


def union_windows(measured, liberty):
    """`measured` slews (OpenSTA with measured IO receiver capacitances, receiver_libraries()) with every arrival
    window widened to [earliest, latest] over both runs: the measured (least) capacitance gives the earliest late
    arrival, the Liberty run a later one, and the real arrival lies between them. A pin or edge one run leaves
    unbounded stays unbounded. Without the Liberty run's windows no window is used (every placement is legal and
    the screen has no window-limited sum)."""
    if measured is None:
        return None
    out = dict(measured)
    ours, theirs = measured.get("_windows"), (liberty or {}).get("_windows")
    if ours is None:
        return out
    if not isinstance(ours, dict) or not isinstance(theirs, dict):
        out["_windows"] = None
        return out
    merged = {}
    for pin in ours.keys() | theirs.keys():
        a, b = ours.get(pin) or {}, theirs.get(pin) or {}
        merged[pin] = {edge: (min(a[edge][0], b[edge][0]), max(a[edge][1], b[edge][1]))
                       if a.get(edge) and b.get(edge) else None for edge in ("rise", "fall")}
    out["_windows"] = merged
    out["_unbounded_arrival_pins"] = (set(measured.get("_unbounded_arrival_pins") or ())
                                      | set(liberty.get("_unbounded_arrival_pins") or ()))
    return out


def liberty_receiver_copy(path, caps, cap_f, destination):
    """A copy of the Liberty file at `path` whose pins in `caps` {(cell, pin): F} state that capacitance (capacitance,
    rise/fall_capacitance and their ranges), for OpenSTA's slews of the nets those pins load. None when a requested
    pin is not found exactly once, or when no capacitance attribute of it was rewritten (for example a pin group
    written on one line): a pin is never marked measured while OpenSTA keeps its Liberty value."""
    text = Path(path).read_text(errors="replace") if not str(path).endswith(".gz") else gzip.open(path, "rt").read()
    wanted = {cell: {p for c, p in caps if c == cell} for cell, _ in caps}
    out, stack, found, rewritten = [], [], set(), set()
    value, owner = {}, {}
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        group = re.match(r'(\w+)\s*\(\s*"?([^")]*)"?\s*\)\s*\{', stripped)
        opens = stripped.count("{") - (1 if group else 0)
        if group:
            stack.append((group[1], group[2]))
            if (len(stack) >= 2 and group[1] == "pin" and stack[-2][0] == "cell" and stack[-2][1] in wanted):
                names = {n.strip().strip('"') for n in group[2].split(",")}
                hits = names & wanted[stack[-2][1]]
                if len(hits) == 1:
                    (pin,) = hits
                    if (stack[-2][1], pin) in found:
                        return None
                    found.add((stack[-2][1], pin))
                    value[len(stack)] = caps[(stack[-2][1], pin)] / cap_f
                    owner[len(stack)] = (stack[-2][1], pin)
        elif len(stack) in value and stack[-1][0] == "pin":
            v = value[len(stack)]
            line, a = re.subn(r"^(\s*(?:rise_|fall_)?capacitance\s*:\s*)[-+\d.eE]+", rf"\g<1>{v:.6f}", line)
            line, b = re.subn(r"^(\s*(?:rise|fall)_capacitance_range\s*\(\s*)[^)]*", rf"\g<1>{v:.6f},{v:.6f}", line)
            if a or b:
                rewritten.add(owner[len(stack)])
        out.append(line)
        stack += [("", "")] * opens
        for _ in range(stripped.count("}")):
            if stack:
                value.pop(len(stack), None)
                owner.pop(len(stack), None)
                stack.pop()
    if found != set(caps) or rewritten != set(caps):
        return None
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("".join(out))
    return destination


# ------------------------------------------------------------- orchestration
def needs(spef, libs, pads=frozenset(), connections=None):
    """Core receiver pins whose library states no margin, and every core victim driver's held state."""
    receivers, drivers, supply = set(), set(), core_supply(libs)
    for case in victims(spef, libs, pads=pads, connections=connections):
        if case["scope"] != "core" or not case["aggressors"]:
            continue
        dlib, dcell = _cell(libs, case["driver"])
        dpin = dcell["pins"].get(case["driver_pin"]) if dcell else None
        # A pad's holding chord is not measured: hold_resistance() puts every input at the core supply and knows no
        # netlist ties. On its library value no bound and no screen passes a case, so the deck decides it.
        if dpin is not None and not case.get("pad_driven"):
            drivers.add((case["driver"], case["driver_pin"], case["state"]))
        for sink in (s for s in case["sinks"] if s.get("receiver", True)):
            lib, cell = _cell(libs, sink["cell"])
            pin = cell["pins"].get(sink["pin"]) if cell else None
            if pin is not None and library_margin(lib, pin, case["state"], supply) is None:
                receivers.add((sink["cell"], sink["pin"]))
            for name, port, inner_lib, _, inner_pin in _internal_receivers(sink, connections, libs):
                if inner_pin and library_margin(inner_lib, inner_pin, case["state"], supply) is None:
                    receivers.add((name, port))
    return receivers, drivers


def unannotated_drivers(text):
    """Driver pins OpenSTA's report_parasitic_annotation lists as (partially) unannotated, or
    None when the report is absent."""
    if not re.search(r"^Found \d+ unannotated drivers\.", text, re.M):
        return None
    found, section = set(), None
    for line in text.splitlines():
        if re.match(r"^Found \d+ (partially )?unannotated drivers\.", line):
            section = True
            continue
        if section and line.startswith(" ") and not line.startswith("  "):
            found.add(_plain(line.strip()))
        elif section and not line.startswith(" "):
            section = None
    return found


def sta_slews(lib_paths, netlist, sdc, spef_path, top, time_s, run, directory):
    """{instance/pin: (fastest rise s, fastest fall s)} as OpenSTA reports them for this corner,
    with "_windows" {driver pin or input port: {"rise"|"fall": (earliest s, latest s) or None}}
    (OpenSTA's arrival_min/arrival_max) and "_clocks" {clock: period s}."""
    directory = Path(directory)
    tcl = directory / "glitch_slews.tcl"
    lines = [f"read_liberty {{{path}}}" for path in lib_paths]
    lines += [f"read_verilog {{{netlist}}}", f"link_design {top}"]
    if sdc:
        lines.append(f"read_sdc {{{sdc}}}")
    resolved = directory / "glitch_resolved.sdc"
    # Keep the unrounded property values. Only a single report row proves a unique
    # launch clock here. Never pick the first path of a multi-clock fan-in.
    domain = r"""
set clock_count [llength [all_clocks]]
puts "CLK_COUNT $clock_count"
set multiple_clocks [expr {$clock_count > 1}]
proc arrival_domain {obj} {
    if {!$::multiple_clocks} {return}
    sta::redirect_string_begin
    set failed [catch {report_arrival $obj}]
    set rows [string trim [sta::redirect_string_end]]
    set clock {}
    if {!$failed && [regexp {^\((\S+) [\^v]\) r \S+:\S+ f \S+:\S+$} $rows -> name]} {
        set clock $name
    }
    puts "DOMAIN [get_full_name $obj] $clock"
}
"""
    window = ("set v {}; foreach k {arrival_min_rise arrival_max_rise arrival_min_fall arrival_max_fall} "
              "{ if {[catch {get_property %s $k} x]} {set x NA}; lappend v $x }; "
              "puts \"ARR [get_full_name $%s] $v\"; arrival_domain %s")
    lines += [f"read_spef {{{spef_path}}}",
              "catch {report_checks -path_delay max}",
              "foreach clk [all_clocks] { puts \"CLK [get_name $clk] [get_property $clk period]\" }",
              domain, "foreach port [all_inputs] { " + window % (
                  "[sta::get_port_pin $port]", "port", "[sta::get_port_pin $port]") + " }",
              "foreach pin [get_pins -hierarchical *] {",
              "  if {[catch {get_property $pin slew_min_rise} rise]} {set rise NA}",
              "  if {[catch {get_property $pin slew_min_fall} fall]} {set fall NA}",
              "  puts \"SLEW [get_full_name $pin] $rise $fall\"",
              "  if {![catch {get_property $pin direction} dir] && $dir != \"input\"} {",
              "    if {![catch {get_nets -of_objects $pin} net] && $net != \"\"} {",
              "      set loads 0",
              "      foreach other [get_pins -of_objects $net] {",
              "        if {![catch {get_property $other direction} d] && $d == \"input\"} {incr loads}",
              "      }",
              "      if {[catch {get_property [get_cells -of_objects $pin] ref_name} ref]} {set ref NA}",
              "      puts \"DRV [get_full_name $pin] $loads $ref\"",
              "      if {![catch {get_ports -of_objects $net} ps]} { foreach p $ps "
              "{ puts \"PORTPIN [get_full_name $p] [get_full_name $pin]\" } }",
              "      " + window % ("$pin", "pin", "$pin"),
              "    }",
              "  }",
              "}", "report_parasitic_annotation -report_unannotated",
              f"catch {{write_sdc {{{resolved}}}}}", "exit"]
    tcl.write_text("\n".join(lines) + "\n")
    process = run(["sta", "-no_init", "-no_splash", "-exit", tcl], directory)
    if process is None or process.returncode:
        return {}
    readback = resolved.read_text().strip() if resolved.is_file() else ""
    slews = {"_unannotated": unannotated_drivers(process.stdout),
             "_drivers": {_plain(pin): (int(loads), cell) for pin, loads, cell
                          in re.findall(r"^DRV (\S+) (\d+) (\S+)$", process.stdout, re.M)},
             "_ports": resolved_sdc_drivers(readback) if readback else None,
             "_port_loads": resolved_sdc_loads(readback) if readback else {},
             "_port_pins": {_plain(pin): _plain(port) for port, pin
                            in re.findall(r"^PORTPIN (\S+) (\S+)$", process.stdout, re.M)}}
    # A missed clock must never turn a multiclock run into a single-clock run.
    clocks = {}
    for name, period in re.findall(r"^CLK (.+) (\S+)$", process.stdout, re.M):
        try:
            value = float(period) * time_s
        except ValueError:
            continue
        if math.isfinite(value):
            clocks[name] = value
    counts = re.findall(r"^CLK_COUNT (.*)$", process.stdout, re.M)
    slews["_clocks"] = clocks if counts == [str(len(clocks))] else {}
    domains = {}
    for pin, clock in re.findall(r"^DOMAIN (\S+) ([^\n]*)$", process.stdout, re.M):
        key = _plain(pin)
        domains[key] = clock if key not in domains and clock in slews["_clocks"] else None
    slews["_arrival_clocks"] = domains
    slews["_propagated"] = propagated_clocks(readback, slews["_clocks"]) if readback else None
    slews["_clock_uncertainty_s"] = resolved_sdc_uncertainty(readback) * time_s if readback else None
    slews["_windows"], slews["_unbounded_arrival_pins"] = _sta_arrivals(process.stdout, time_s)
    for name, rise, fall in re.findall(r"^SLEW (\S+) (\S+) (\S+)$", process.stdout, re.M):
        try:
            values = (float(rise) * time_s, float(fall) * time_s)
        except ValueError:
            continue
        slews[_plain(name)] = tuple(v if v > 0 else None for v in values)
    return slews


def propagated_clocks(sdc, clocks):
    """Clock names the constraints propagate through their tree (set_propagated_clock), so that
    OpenSTA's arrivals include the clock tree; [all_clocks] names every clock."""
    found = set()
    for target in re.findall(r"^[ \t]*set_propagated_clock[ \t]+(.+)$", sdc, re.M):
        target = target.strip()
        if target == "[all_clocks]":
            return set(clocks)
        match = re.fullmatch(r"\[get_clocks\s+(?:\{([^{}]+)\}|([\w./:-]+))\]", target)
        if match:
            name = match[1] or match[2]
            if name in clocks:
                found.add(name)
    return found


def arrival_window(early, late, time_s):
    """(earliest s, latest s) from OpenSTA's arrival_min / arrival_max, or None when either is
    absent or unconstrained (OpenSTA's +/-INF arrival)."""
    try:
        lo, hi = float(early), float(late)
    except ValueError:
        return None
    if not (math.isfinite(lo) and math.isfinite(hi)) or max(abs(lo), abs(hi)) > 1e20:
        return None
    return (min(lo, hi) * time_s, max(lo, hi) * time_s)


_NO_STA_ARRIVAL = ["INF", "-INF", "INF", "-INF"]


def _sta_arrivals(transcript, time_s):
    """Collect bounded windows per edge and recognize the stock sentinel per record."""
    records = {}
    unbounded = set()
    for line in re.findall(r"^ARR(?:[ \t]+(.*))?\r?$", transcript, re.M):
        fields = line.split()
        values = fields[1:]
        if len(values) > len(_NO_STA_ARRIVAL):
            continue
        pin = _plain(fields[0]) if fields else ""
        edges = records.setdefault(pin, {"rise": set(), "fall": set()})
        if values == _NO_STA_ARRIVAL:
            unbounded.add(pin)
        for seen, early, late in zip(edges.values(), values[::2], values[1::2]):
            span = arrival_window(early, late, time_s)
            if span is not None and float(early) <= float(late):
                seen.add(span)

    windows = {}
    for pin, edges in records.items():
        windows[pin] = {edge: next(iter(seen)) if len(seen) == 1 else None for edge, seen in edges.items()}
        if any(edges.values()):
            unbounded.discard(pin)
    return windows, unbounded


def _window_driver_pin(net, spef):
    driver = (spef["nets"].get(net) or {}).get("driver") or {}
    if driver.get("sta_pin"):
        return _plain(driver["sta_pin"])
    return _plain(f"{driver['inst']}/{driver['pin']}" if driver.get("inst") else driver.get("node"))


def _window_spans(case, spef, slews):
    """({aggressor net: (earliest s, latest s) or None}, period s) of each aggressor's OpenSTA
    arrival window for the edge that pushes the victim off its rail, at its driver pin (an input
    port: the port); None for one without a bounded window (absent, unconstrained or as wide as
    the period). Returns (None, why) when the windows cannot be used."""
    windows, clocks = (slews or {}).get("_windows"), (slews or {}).get("_clocks") or {}
    if not windows:
        return None, "no OpenSTA arrival windows"
    runs = [sta for sta in (slews, slews.get("_measured"), slews.get("_io_measured")) if sta]
    clock = next(iter(clocks), None)
    if len(clocks) != 1:
        pins = {_window_driver_pin(a["net"], spef) for a in case["aggressors"]}
        sources = {sta.get("_arrival_clocks", {}).get(pin) for sta in runs for pin in pins}
        if len(sources) != 1 or not sources <= clocks.keys():
            return None, f"{len(clocks)} clocks: arrival windows are not on one time base"
        clock = sources.pop()
    if any(sta.get("_clocks") != clocks or clock not in (sta.get("_propagated") or ())
           for sta in runs[1:]):
        return None, "inconsistent arrival clock across capacitance runs"
    period = clocks[clock]
    if not period or period <= 0:
        return None, "the clock has no period"
    if clock not in ((slews or {}).get("_propagated") or set()):
        return None, "the clock is not propagated (no set_propagated_clock): arrivals would omit its tree"
    edge = "rise" if case["state"] == "low" else "fall"
    spans = {}
    for agg in case["aggressors"]:
        pin = _window_driver_pin(agg["net"], spef)
        span = (windows.get(pin) or {}).get(edge)
        spans[agg["net"]] = span if span and span[1] - span[0] < period else None
    if not any(spans.values()):
        return None, "no aggressor has a bounded switching window"
    return (spans, period), None


def _port_aggressors(case, spef):
    """Aggressors driven from an input port: their window is the constraints' set_input_delay."""
    return sorted(a["net"] for a in case["aggressors"]
                  if not ((spef["nets"].get(a["net"]) or {}).get("driver") or {}).get("inst"))


def linear_waveforms(case, spef, folder, run, period, *, start=1e-9, timing=None):
    """Each aggressor's own response at the victim's driver node and every receiver, over one
    clock period from its edge: linear_deck()'s network (the victim's exact SPEF RC, the driver
    held by its holding resistance, the aggressor an ideal exponential edge at its coupling
    capacitors), on a uniform grid of the linear tier's own step. Returns {"dt", "h": {net:
    {node: [V at u = i*dt after the edge's start]}}} or {"error": reason}."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    text, probes, stop = linear_deck([case], spef, start=start)
    dt = stop / LINEAR_STEPS
    count = int(math.ceil(period / dt)) + 1
    entry = spef["nets"][case["net"]]
    root = entry["driver"]["node"]
    nodes = list(dict.fromkeys([root, *(s["node"] for s in case["sinks"])]))
    columns = [(agg["net"], node, f"c0a{k}_" + _node(root if not entry["res"] else node))
               for k, agg in enumerate(case["aggressors"]) for node in nodes]
    wave = folder / "window_linear.txt"
    deck = folder / "window_linear.sp"
    end = start + count * dt
    deck.write_text(text + "\n.option method=gear\n.control\nset wr_singlescale\nset numdgt=7\n"
                    f"tran {dt:.6g} {end:.9g} 0 {dt:.6g}\n"
                    "let vibeic_sample = vector(length(time))\n"
                    f"wrdata {wave} " + " ".join(f"v({c})" for _, _, c in columns) + " vibeic_sample\n.endc\n.end\n")
    wave.unlink(missing_ok=True)
    if timing is not None:
        timing["deck_generation"] += time.monotonic() - began
    began = time.monotonic()
    try:
        process = run(["ngspice", "-b", deck], folder)
    finally:
        if timing is not None:
            timing["window_linear_ngspice"] = time.monotonic() - began
    if not _transient_complete(process, wave):
        return {"error": "the window linear deck did not complete"}
    began = time.monotonic()
    cpu_started = time.thread_time()
    try:
        counts = _native_row_counts(process)
        if len(counts) != 1:
            raise ValueError(f"expected one native row count, got {counts}")
        rows = _read_wrdata(wave, len(columns), counts[0], 0.0, end)
    except (OSError, ValueError) as exc:
        if timing is not None:
            timing["window_read_interpolate"] = time.monotonic() - began
            timing["window_read_interpolate_cpu"] = time.thread_time() - cpu_started
        return {"error": f"the window linear deck's waveform is unreadable: {exc}"}
    finally:
        if timing is not None:
            timing["waveform_read"] += time.monotonic() - began
    h = {}
    for c, (net, node, _) in enumerate(columns):
        series, j = [], 0
        for i in range(count):  # linear interpolation onto u = i*dt
            t = start + i * dt
            while j + 1 < len(rows) - 1 and rows[j + 1][0] <= t:
                j += 1
            (t0, v0), (t1, v1) = (rows[j][0], rows[j][1][c]), (rows[j + 1][0], rows[j + 1][1][c])
            series.append(v0 if t1 <= t0 else v0 + (v1 - v0) * (min(max(t, t0), t1) - t0) / (t1 - t0))
        h.setdefault(net, {})[node] = series
    if timing is not None:
        timing["window_read_interpolate"] = time.monotonic() - began
        timing["window_read_interpolate_cpu"] = time.thread_time() - cpu_started
    return {"dt": dt, "h": h}


def _circular_window_max(values, low, high):
    """out[i] = max(values[(i - high) .. (i - low)] circularly), 0 <= low <= high < len(values)."""
    from collections import deque
    n = len(values)
    out, window = [0.0] * n, deque()
    doubled = values + values
    # index j in doubled covers circular j mod n; for i, the window is j in [i - high + n, i - low + n]
    for j in range(2 * n):
        while window and doubled[window[-1]] <= doubled[j]:
            window.pop()
        window.append(j)
        i = j - n + low
        if 0 <= i < n:
            while window[0] < j - (high - low):
                window.popleft()
            out[i] = doubled[window[0]]
    return out


def window_bound(case, spef, slews, waves, reach, stepped=frozenset()):
    """The bump bound over every alignment OpenSTA's arrival windows allow, and its worst instant.

    By superposition on the linear network (the linear tier's model, exact for it), the bump at a
    node at time tau is the sum of each aggressor's own response h_a(tau - s_a) to its edge at
    s_a. With s_a anywhere in its window (recurring every period), each term is at most the
    largest h_a over the response ages that window allows at tau; the sum of those maxima,
    times the linear tier's discretisation allowance, bounds every staggered or aligned
    placement at tau, and the bound is its maximum over tau. An aggressor without a bounded
    window may be at any age (its peak). An earlier occurrence (one period older or more)
    adds at most |h_a| at the end of the period. Returns the plan: per-receiver bounds, the
    worst instant and receiver, and for the native deck each aggressor's arrival offset that
    realises that maximum (its edge's 50 % point relative to the instant). An aggressor in
    `stepped` is one the deck switches as a near step (no PDK cell to drive it), not by the
    OpenSTA edge of the linear network: the bound adds its charge-sharing term (charge_sharing_terms),
    which on the linear network holds for any edge and time, at every instant (never below its linear
    peak). The deck's receiver, instant and offsets are still chosen from every aggressor's own
    windowed linear response (the stepped set does not move the deck that decides)."""
    found, why = _window_spans(case, spef, slews)
    if found is None:
        return None, why
    spans, period = found
    if waves.get("error"):
        return None, waves["error"]
    dt, h = waves["dt"], waves["h"]
    n = int(round(period / dt))
    root = spef["nets"][case["net"]]["driver"]["node"]
    lag = {}
    for agg in case["aggressors"]:
        tau = agg["ramp_s"] if agg["ramp_s"] > 0 else 1e-13
        lag[agg["net"]] = tau * math.log(2)  # the deck's edge reaches 50 % this long after it starts
    nodes = list(dict.fromkeys([root, *(r["node"] for r in case["receivers"])]))
    shared = charge_sharing_terms(case, spef["nets"][case["net"]]) if stepped else {}
    totals, place = {}, {}  # place: main's linear totals, which pick the deck's instant and receiver
    for node in nodes:
        total, rest, older, lift = [0.0] * n, [0.0] * n, 0.0, 0.0
        for agg in case["aggressors"]:
            series = [max(v, 0.0) for v in h[agg["net"]][node][:n]]
            series += [series[-1]] * (n - len(series))
            older += abs(h[agg["net"]][node][-1])
            if agg["net"] in stepped:  # at every instant, never below its linear peak
                lift += max(shared.get(agg["net"], 0.0), LINEAR_ALLOWANCE * max(series))
            span = spans[agg["net"]]
            if span is None:
                term = [max(series)] * n
            else:
                # edge start times allowed: [lo - lag, hi - lag] mod period; age u = tau - start
                low = int(math.floor(((span[0] - lag[agg["net"]]) % period) / dt))
                width = int(math.ceil((span[1] - span[0]) / dt)) + 1
                best = _circular_window_max(series, 0, min(width, n - 1))
                # best[i] = max(series[i - width .. i]); shift so tau index t uses ages t - start
                term = [best[(i - low) % n] for i in range(n)]
            total = [x + y for x, y in zip(total, term)]
            if agg["net"] not in stepped:
                rest = [x + y for x, y in zip(rest, term)]
        place[node] = [LINEAR_ALLOWANCE * x + older for x in total]
        totals[node] = [LINEAR_ALLOWANCE * x + older + lift for x in rest]
    receivers = [r for r in case["receivers"] if r.get("margin_v")]
    if not receivers:
        return None, "no receiver margin"
    worst = max(receivers, key=lambda r: max(place[r["node"]]) / r["margin_v"])
    ratio = max(totals[worst["node"]]) / worst["margin_v"]
    index = place[worst["node"]].index(max(place[worst["node"]]))
    instant = index * dt
    offsets, ages = {}, {}
    for agg in case["aggressors"]:
        series = [max(v, 0.0) for v in h[agg["net"]][worst["node"]][:n]]
        series += [series[-1]] * (n - len(series))  # as the bound: an age past the response meets its last value
        span = spans[agg["net"]]
        if span is None:
            allowed = range(n)
        else:
            first = int(math.floor(((span[0] - lag[agg["net"]]) % period) / dt))
            width = int(math.ceil((span[1] - span[0]) / dt)) + 1
            allowed = [(index - first - k) % n for k in range(width + 1)]
        age = max(allowed, key=lambda u: series[u])
        ages[agg["net"]] = age * dt
        # The placement is the argmax over the grid-padded window, so it is never short of the
        # exact-window worst (it may sit up to ~2 grid steps outside the window, conservatively).
        offsets[agg["net"]] = lag[agg["net"]] - age * dt  # 50 % point relative to the instant
    bounds = {f"{r['inst']}/{r['pin']}": max(totals[r["node"]]) for r in case["receivers"]}
    peak_ages = {agg["net"]: max(range(n), key=lambda u: max(h[agg["net"]][worst["node"]][u], 0.0)) * dt
                 for agg in case["aggressors"]}
    return {"period_s": period, "instant_s": instant, "worst_receiver": f"{worst['inst']}/{worst['pin']}",
            "bound_ratio": ratio, "receivers_bound_v": bounds, "driver_bound_v": max(totals[root]),
            "within_reach": max(totals[root]) <= reach,
            "unbounded": sorted(net for net, span in spans.items() if span is None),
            "port_windows_from_set_input_delay": _port_aggressors(case, spef),
            "at_own_peak": sum(abs(ages[a] - peak_ages[a]) <= dt for a in ages),
            "aggressors": len(case["aggressors"]), "offsets_s": offsets}, None


def _launches(case, spef, aligned, offsets, spans=None):
    """A shared cell has one stimulus. Aim each output in turn, keeping the other
    outputs at their measured skew. Also try the centre of the common launch
    window when it exists. Legality still uses each new waveform's crossings."""
    plans = [offsets]
    crossings = aligned.get("aggressor_crossings_s") or {}
    for group in _shared_aggressors(case, spef).values():
        if set(group).intersection(aligned.get("pessimistic_output_copies", {})):
            continue
        if not all(n in crossings and math.isfinite(crossings[n]) for n in group):
            return [offsets]  # simulate_case refuses conflicting times
        last = max(crossings[n] for n in group)
        aims = {n: offsets.get(n, 0) + (last - crossings[n]) for n in group}
        times = []
        if spans is not None:
            widths = {n: (spans[n][1] - spans[n][0]) / 2 for n in group}
            lo = max(aims[n] - widths[n] for n in group)
            hi = min(aims[n] + widths[n] for n in group)
            if lo <= hi:
                times.append((lo + hi) / 2)
        times.extend(aims.values())
        plans = [{**plan, **dict.fromkeys(group, t)} for plan in plans for t in dict.fromkeys(times)]
    return plans


def _distributed_window(case, aligned, simulate, spef, slews):
    """Use the native aligned failure without timing constraints, or a legal timed witness."""

    def unresolved(reason, sample=None):
        return {"reason": "distributed_window_unresolved", "error": reason,
                "alignment": {"mode": "distributed_window", "all_aligned": aligned, "timed_sample": sample},
                "passes": [*aligned.get("passes", ()),
                           *({**item, "attempt": "window"} for item in (sample or {}).get("passes", ()))]}

    def fails(result):
        levels = result.get("receivers_level_v") or {}
        return any(levels.get(f"{r['inst']}/{r['pin']}", -math.inf) > r["margin_v"] for r in case["receivers"])

    windows = (slews or {}).get("_windows")
    if windows is not None and not isinstance(windows, dict):
        return unresolved("malformed OpenSTA arrival windows")
    pins = {_window_driver_pin(agg["net"], spef) for agg in case["aggressors"]} if windows else set()
    unbounded = (slews or {}).get("_unbounded_arrival_pins", ())
    if not windows or ("" not in pins and "" not in windows
                       and (windows.keys().isdisjoint(pins) or pins.issubset(unbounded))):
        why = "no applicable OpenSTA arrival windows"
        if fails(aligned):
            return {**aligned, "alignment": {"mode": "all_aligned", "reason": why}}
        return unresolved(why + "; the aligned sample cannot establish clearance")

    try:
        found, why = _window_spans(case, spef, slews)
        if found is None:
            return unresolved(why)
        spans, period = found
        if any(span is None for span in spans.values()):
            return unresolved("missing an aggressor's arrival window")
        if not math.isfinite(period) or any(
                not (math.isfinite(lo) and math.isfinite(hi) and lo <= hi) for lo, hi in spans.values()):
            return unresolved("malformed OpenSTA arrival windows")
    except (TypeError, ValueError, AttributeError, IndexError, KeyError):
        return unresolved("malformed OpenSTA arrival windows")

    def legal(result):
        crossings = result.get("aggressor_crossings_s") or {}
        if not spans.keys() <= crossings.keys():
            return False
        return _windows_admit(spans, period, crossings)

    if legal(aligned) and fails(aligned):
        return {**aligned, "alignment": {"mode": "all_aligned", "arrival_spans_s": spans}}
    centers = {net: (lo + hi) / 2 for net, (lo, hi) in spans.items()}
    first = min(centers.values())
    offsets = {net: center - first for net, center in centers.items()}
    offsets = _launches(case, spef, aligned, offsets, spans)[0]
    result = simulate(offsets, aligned.get("shifts"))
    if not legal(result):
        return unresolved("no complete native sample with crossings inside the arrival windows", result)
    if not fails(result):
        return unresolved("the native sample meets the margin but does not bound other legal alignments", result)
    return {**result, "passes": [*aligned.get("passes", ()),
                                 *({**item, "attempt": "window"} for item in result.get("passes", ()))],
            "alignment": {"mode": "timing_window", "arrival_spans_s": spans, "offsets_s": offsets}}


def window_resolve(case, aligned, simulate, spef, slews, waveforms=None, reach=math.inf, stepped=frozenset(),
                   *, stage_seconds=None):
    """The all-aligned deck's result, or, where it fails a receiver's margin, the deck at the worst
    instant of window_bound(), which then decides; the window bound is attached to every receiver
    (a simulated bump above it within the margin contradicts it, as for the linear tier).
    Without a usable plan, or when that deck does not complete, the all-aligned result stands
    (with the reason). `waveforms` () runs linear_waveforms; `simulate` (offsets, shifts) runs the
    window deck, reusing the all-aligned probe's shifts; `stepped` (window_bound) are the
    aggressors the deck switches as a near step."""
    if aligned.get("receiver_max_v") is None:
        return aligned
    if case.get("endpoint_gaps") and len(case["aggressors"]) > 1:
        return _distributed_window(case, aligned, simulate, spef, slews)
    measured = aligned.get("receivers_level_v")
    if measured is None:  # _decide leaves the case NOT_MEASURED
        return aligned
    if not any(measured.get(f"{r['inst']}/{r['pin']}", 0.0) > r["margin_v"]
               for r in case["receivers"] if r.get("margin_v") is not None):
        return aligned
    found, why = _window_spans(case, spef, slews)
    plan = None
    window_status = {}
    if found is not None and (waveforms is None or not case.get("holding_ohm")
                              or case.get("holding_basis") not in (HOLDING_LABEL, DECLARED_LABEL)):
        why = "no linear network (holding resistance from the PDK cell or the constraints)"
    elif found is not None:
        try:  # any failure of the window plan leaves this case on its all-aligned result
            waves = waveforms(found[1])
            began = time.monotonic()
            cpu_started = time.thread_time()
            try:
                plan, why = window_bound(case, spef, slews, waves, reach, stepped)
            finally:
                if stage_seconds is not None:
                    stage_seconds["window_offset_choice"] = time.monotonic() - began
                    stage_seconds["window_offset_choice_cpu"] = time.thread_time() - cpu_started
            if waves.get("error"):
                window_status["window_status"] = "NOT_MEASURED"
        except Exception as exc:
            plan, why = None, f"window plan: {exc!r}"
            window_status["window_status"] = "NOT_MEASURED"
    if plan is None:
        return {**aligned, "alignment": {"mode": "all_aligned", "reason": why, **window_status}}
    result = simulate(plan["offsets_s"], aligned.get("shifts"))
    timing = {}
    if "passes" in aligned or "passes" in result:
        timing["passes"] = [*aligned.get("passes", ()),
                            *({**item, "attempt": "window"} for item in result.get("passes", ()))]
    if result.get("receiver_max_v") is None:
        return {**aligned, **timing, "alignment": {"mode": "all_aligned", **plan, "window_status": "NOT_MEASURED",
                                         "reason": f"window deck did not complete: {result.get('error')}"}}
    return {**result, **timing, "window_bound_v": plan["receivers_bound_v"],
            "alignment": {"mode": "timing_window", **plan,
                          "all_aligned": {k: aligned.get(k) for k in ("receivers_v", "receiver_max_v")}}}


# ------------------------------------------- distributed multi-aggressor victims: standard B
# A core victim with distributed endpoints (`endpoint_gaps`) and more than one aggressor has no
# provable all-alignment bound on its native circuit, so _distributed_window() can only FAIL it or
# leave it unresolved. The owner's standard B lets such a case PASS on a validated method plus a
# MEASURED one-sided guard band that the owner DECLARES; it is not a proof. The two guard bands are
# read from one entry of the plugin's conventions table and never supplied here: without that entry
# nothing below runs and every verdict is main's.
#   screen tier:   the full-network linear worst case x (1 + g_screen) + a_screen within every
#                  receiver's margin -> PASS without a transistor deck;
#   decision tier: native REF-B decks (simulate_case unchanged) at the all-aligned placement, the
#                  arrival-window centres and the linear model's worst offsets (all-alignment and
#                  window versions); the highest receiver level + g_align within every margin -> PASS;
#                  a legal sample above a margin -> FAIL; otherwise NOT_MEASURED (inside a guard).
#                  Where every sample completed, every legal one clears every margin with g_align and only samples
#                  outside the arrival windows do not, glitch_legal_search simulates its way to the highest legal
#                  alignment: that level + g_align + the search's residual within every margin -> PASS, a legal deck
#                  above a margin -> FAIL, otherwise NOT_MEASURED.
#                  Where the PDK's TWO_STAGE entry sets "decision_tier", the same samples run first under
#                  its candidate numerics, which decide only a PASS clear of every margin by g_align plus
#                  the candidate band max(2 x candidate_error_v, 1 % of the margin)
#                  (candidate_standard_b_decides). A candidate PASS inside the band, any candidate FAIL or
#                  NOT_MEASURED, and an incomplete candidate deck (never retried) are decided by the REF-B
#                  decks exactly as above. Before both, where the PDK has a calibrated MARGIN_FRACTION, the same
#                  samples run on the cell noise model (glitch_noise_model) under the same rule, its band being that
#                  fraction of the margin; samples inside the band leave the decision to the legal search. A candidate
#                  decision names the candidate as decided_by, with each receiver's level, band and clearance.
# Limits are unchanged: the receiver INPUT level (quiet level plus bump) against its margin.
GUARD_CONVENTION = "distributed_glitch_guard_bands"
_CONVENTIONS = Path(__file__).resolve().parent.parent / "flow" / "rtl_conventions.json"
#: Grid of the screen's responses: samples over its window (the calibration's own grid).
SCREEN_STEPS = 3000
#: The screen's N copies (one per aggressor) are independent circuits. One deck with all of them costs far more than
#: its copies one by one: ngspice CPU on Step 70 SHA256 cases with 12 to 41 copies fell 6x to 13x (14 cases: 1,650 s
#: to 136 s), every U and offset equal to 1e-14 relative; on SPM IC and Subservient cases with 10 or more copies
#: 1.3x to 9x. Below SCREEN_SPLIT_COPIES copies the process start costs as much as it saves.
SCREEN_DECK_COPIES = 1
SCREEN_SPLIT_COPIES = 10
#: Large combined KLU is an explicit engineering option, not a portable speed claim.
SCREEN_LARGE_NODES = 38000
#: On measured receiver loads the process overhead still dominates at ten copies.
MEASURED_SPLIT_COPIES = 15
#: A split screen stands in for the one-deck screen only where it clears every receiver with this relative distance to
#: spare (every U raised by it still clears the declared guards): the two integrate the same circuit, and ngspice
#: chooses its steps per deck, so their values differ in the last digits to a few parts per thousand (parity
#: record). Everything else, and every case with an error, takes the one-deck screen exactly as before.
SCREEN_SPLIT_BAND = 0.05


def declared_guards(path=_CONVENTIONS):
    """The owner's declared guard bands, or None (no declaration, or one that is not usable).

    flow/rtl_conventions.json#distributed_glitch_guard_bands:
      {"authority": "<who declared it, when, from which calibration>",
       "g_screen": <relative, >= 0>,
       optional "a_screen_v": <volts, >= 0>  or  "a_screen_margin_fraction": <of each receiver's margin, >= 0>,
       "g_align_v": <volts, >= 0>  or  "g_align_margin_fraction": <of each receiver's margin, >= 0>}"""
    try:
        table = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    entry = table.get(GUARD_CONVENTION) if isinstance(table, dict) else None
    if not isinstance(entry, dict) or not str(entry.get("authority") or "").strip():
        return None

    def number(value):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
        return value if ok else None
    align = [name for name in ("g_align_v", "g_align_margin_fraction") if name in entry]
    offset = [name for name in ("a_screen_v", "a_screen_margin_fraction") if name in entry]
    if (number(entry.get("g_screen")) is None or len(align) != 1 or number(entry[align[0]]) is None
            or len(offset) > 1 or any(number(entry[name]) is None for name in offset)):
        return None
    return {"g_screen": entry["g_screen"], **{name: entry[name] for name in (*offset, align[0])},
            "authority": entry["authority"], "declaration": f"flow/rtl_conventions.json#{GUARD_CONVENTION}"}


def _align_guard(guards, margin):
    return guards["g_align_v"] if "g_align_v" in guards else guards["g_align_margin_fraction"] * margin


def _screen_offset(guards, margin):
    return guards.get("a_screen_v", guards.get("a_screen_margin_fraction", 0.0) * margin)


def holding_chords(cases):
    """{net: {held state: holding chord ohm}} of one corner's analysed cases (the screen holds a quiet
    aggressor through its own victim case's chord)."""
    chords = {}
    for case in cases:
        if case.get("holding_ohm") is not None:
            chords.setdefault(case["net"], {})[case["state"]] = case["holding_ohm"] - case["wire_ohm"]
    return chords


def _pin_capacitance(libs, sink):
    _, cell = _cell(libs, sink["cell"])
    pin = cell["pins"].get(sink["pin"]) if cell else None
    return pin["capacitance_f"] if pin else 0.0


def full_network_screen(case, spef, libs, ports, chords, folder, run, slews, timing=None, *, split=False,
                        responses=None, large_combined_solver="sparse", shared=False):
    """The screen tier's linear worst case (see _full_network_screen). Missing or malformed network data is a screen
    error (the case then takes the decision tier), never an exception that stops the step. `split` runs the copies
    one per ngspice deck (see SCREEN_DECK_COPIES) instead of all in one deck; `shared` solves the same network once for
    all copies without a deck (glitch_linear_screen). A `responses` list receives the linear
    responses themselves, (h {aggressor: {node: samples}}, dt, lag), for glitch_legal_search.starts()."""
    try:
        if large_combined_solver not in ("sparse", "klu"):
            raise ValueError("unknown large combined screen solver")
        return _full_network_screen(case, spef, libs, ports, chords, folder, run, slews, timing, split, responses,
                                    large_combined_solver, shared)
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError, ImportError, MemoryError) as exc:
        return {"error": f"screen: {type(exc).__name__}: {exc}"}


def _screen_setup(case, spef, libs, ports, chords):
    """The screen's network and edge data, shared by the ngspice deck and the linear solver (see
    _full_network_screen for the definition), or {"error"}."""
    nets = spef["nets"]
    victim = nets[case["net"]]
    stepped = stepped_aggressors(case, spef, libs, ports)
    edge = stimulus_edge_s(libs)
    aggs = case["aggressors"]
    wired = [case["net"]] + [a["net"] for a in aggs if a["net"] not in stepped]
    if any(not (nets.get(net) or {}).get("driver") for net in wired):
        return {"error": "a wired net has no driver in the SPEF"}
    root = victim["driver"]["node"]
    watch = list(dict.fromkeys([root] + [s["node"] for s in victim["sinks"]]))
    tau = {a["net"]: (edge / 10 if a["net"] in stepped else (a["ramp_s"] if a["ramp_s"] > 0 else edge / 10))
           for a in aggs}
    swing = {a["net"]: a["swing_v"] for a in aggs}

    def chord(net):
        values = [x for x in (chords.get(net) or {}).values() if x is not None]
        if values:
            return max(max(values), 1e-3), "case"
        driver = nets[net].get("driver") or {}
        lib, cell = _cell(libs, driver.get("cell"))
        pin = cell["pins"].get(driver.get("pin")) if cell else None
        if pin:
            values = [x for x in (holding_ohm(lib, pin, s) for s in ("low", "high")) if x]
            if values:
                return max(values), "liberty"
        return 1e-3, "stiff"
    quiet = {net: chord(net) for net in wired[1:]}
    hold = max(case["holding_ohm"] - case["wire_ohm"], 1e-3)
    # A pad cell's Liberty pin capacitance is far above its transistor input loading (bi_24t A: 38 fF vs 8-13 fF):
    # on a screened net it would shrink the linear bump, so such a case is never cleared by the screen.
    io_nets = [net for net in wired if net in set(case.get("pad_sink_nets", ()))]
    # A victim-driver input the native deck keeps on its (aggressor) net couples that net into the held output
    # through the cell's gate: bounded by the pin's whole Liberty capacitance, from the pin's node to the driver
    # output. (The holding chord already is the weakest over every input set that holds the rail.)
    kept_pins = set(victim_kept_inputs(case, spef, libs, ports))
    _, driver_cell = _cell(libs, victim["driver"].get("cell"))
    kept = [(net, sink["node"], driver_cell["pins"][sink["pin"]]["capacitance_f"]) for net in wired
            for sink in nets[net]["sinks"] if kept_pins and sink.get("inst") is not None
            and sink["inst"] == victim["driver"].get("inst") and sink["pin"] in kept_pins]

    caps = case.get("_screen_caps")

    def total(net):
        e = nets[net]
        return e["ground_f"] + sum(e["coupling_f"].values()) + sum(
            caps[net, j] if caps is not None else _pin_capacitance(libs, s) for j, s in enumerate(e["sinks"]))
    window = max(30 * max(tau.values()), 15 * (hold * total(case["net"]) + max(
        [(nets[n]["wire_ohm"] + quiet[n][0]) * total(n) for n in wired[1:]] + [0.0])), 2e-9)
    start, dt = 1e-9, window / SCREEN_STEPS
    return {"nets": nets, "libs": libs, "case": case, "stepped": stepped, "aggs": aggs, "wired": wired, "root": root,
            "watch": watch, "tau": tau, "swing": swing, "quiet": quiet, "hold": hold, "io_nets": io_nets,
            "kept": kept, "start": start, "dt": dt, "end": start + window + dt}


def _screen_elements(setup):
    """The screen network of ONE copy, node names unprefixed and in deck order: per wired net (index w) its
    resistors, ground capacitors and Liberty pin capacitors; then the coupling capacitors (net, other net,
    other node of a wired net, else None); the holding resistor, the kept-input capacitors, and the node of each
    wired aggressor's driver."""
    nets, wired, libs = setup["nets"], setup["wired"], setup["libs"]

    def node(net, name):
        e = nets[net]
        return _node(e["driver"]["node"] if not e["res"] else name)
    nodes_by_net = []
    for w, net in enumerate(wired):
        e = nets[net]
        nodes_by_net.append((
            [(i, node(net, a), node(net, b), max(ohm, 1e-3)) for i, (a, b, ohm) in enumerate(e["res"])],
            [(i, node(net, nd), cap) for i, (nd, cap) in enumerate(e["caps"]) if cap > 0],
            [(j, node(net, sink["node"]), cap) for j, sink in enumerate(e["sinks"])
             for cap in (setup["case"].get("_screen_caps", {}).get((net, j), _pin_capacitance(libs, sink)),)
             if cap > 0]))
    pairs, seen = [], set()
    for net in wired:
        for own, other, other_net, cap in nets[net]["pairs"]:
            pair = tuple(sorted((own, other)))
            if pair in seen or cap <= 0:
                continue
            seen.add(pair)
            pairs.append((len(seen), node(net, own), other_net, node(other_net, other) if other_net in wired else None,
                          cap))
    root = _node(setup["root"])
    return {"nets": nodes_by_net, "pairs": pairs, "root": root,
            "kept": [(q, node(knet, knode), kcap) for q, (knet, knode, kcap) in enumerate(setup["kept"])],
            "drivers": [node(net, nets[net]["driver"]["node"]) for net in wired[1:]],
            "watch": [node(setup["case"]["net"], w) for w in setup["watch"]]}


def _screen_element_count(setup, elements):
    """Lines of the deck without its header: the elements of every copy."""
    per_copy = (sum(len(r) + len(c) + len(p) for r, c, p in elements["nets"]) + len(elements["pairs"]) + 1
                + len(elements["kept"]) + len(elements["drivers"]))
    return sum(per_copy + (1 if a["net"] in setup["stepped"] else 0) for a in setup["aggs"])


def _screen_deck_lines(setup, elements, copies=None):
    """The ngspice deck's element lines and its watched columns (aggressor net, raw node, deck node), for the
    given copies (indices into the aggressors; default all)."""
    lines, columns = ["* standard B full-network linear screen"], []
    wired, stepped, quiet = setup["wired"], setup["stepped"], setup["quiet"]
    tau, swing, start = setup["tau"], setup["swing"], setup["start"]
    for k, agg in enumerate(setup["aggs"]):
        if copies is not None and k not in copies:
            continue
        prefix = f"a{k}_"
        for w, (res, caps, pins) in enumerate(elements["nets"]):
            for i, a, b, ohm in res:
                lines.append(f"R{prefix}{w}_{i} {prefix}{a} {prefix}{b} {ohm:.9g}")
            for i, nd, cap in caps:
                lines.append(f"C{prefix}{w}_{i} {prefix}{nd} 0 {cap:.9g}")
            for j, nd, cap in pins:
                lines.append(f"CP{prefix}{w}_{j} {prefix}{nd} 0 {cap:.9g}")
        for index, own, other_net, other, cap in elements["pairs"]:
            if other is not None:
                far = prefix + other
            elif other_net == agg["net"] and other_net in stepped:
                far = prefix + "src"
            else:
                far = "0"
            lines.append(f"CC{prefix}{index} {prefix}{own} {far} {cap:.9g}")
        lines.append(f"RH{prefix} {prefix}{elements['root']} 0 {setup['hold']:.9g}")
        for q, nd, kcap in elements["kept"]:
            lines.append(f"CK{prefix}{q} {prefix}{nd} {prefix}{elements['root']} {kcap:.9g}")
        source = f"0 {swing[agg['net']]:.9g} {start:.9g} {tau[agg['net']]:.9g} 1 {tau[agg['net']]:.9g}"
        for w, (net, nd) in enumerate(zip(wired[1:], elements["drivers"]), 1):
            lines.append(f"V{prefix} {prefix}{nd} 0 EXP({source})" if net == agg["net"]
                         else f"RQ{prefix}{w} {prefix}{nd} 0 {quiet[net][0]:.9g}")
        if agg["net"] in stepped:
            lines.append(f"V{prefix} {prefix}src 0 EXP({source})")
        columns += [(agg["net"], raw, f"{prefix}{nd}") for raw, nd in zip(setup["watch"], elements["watch"])]
    return lines, columns


def _full_network_screen(case, spef, libs, ports, chords, folder, run, slews, timing=None, split=False,
                         responses=None, large_combined_solver="sparse", shared=False):
    """The screen tier's linear worst case (calibration lane definition U_lin, v1 2026-12-09).

    One linear ngspice deck with one copy per aggressor j: the victim and every non-stepped
    aggressor net with its full SPEF resistance and ground capacitance, the couplings among these
    nets kept, every other coupling grounded, Liberty pin capacitance at every sink of these nets;
    the victim driver node to ground through its holding chord (holding_ohm - wire_ohm, as
    linear_deck); aggressor j an ideal EXP edge of its swing (tau = its OpenSTA ramp) at its driver
    node; a quiet aggressor's driver node to ground through the larger of its two held-state chords
    (its own cases; else the Liberty holding slope; else stiff); a stepped aggressor (no PDK cell
    in the native deck) an ideal EXP edge, tau = stimulus edge / 10, on its coupling capacitors.
    The copies are sampled on a uniform grid; by superposition, U_all at a node is the sum of each
    aggressor's own positive peak there (every alignment) and U_win is window_bound()'s
    construction over OpenSTA's arrival windows (circular period, an older switch counted at the
    period's end), both without allowance. Returns per node U_all / U_win and the linear model's
    worst offsets (all-alignment and window versions), or {"error"}."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    setup = _screen_setup(case, spef, libs, ports, chords)
    if "error" in setup:
        return setup
    elements = _screen_elements(setup)
    start, dt, end = setup["start"], setup["dt"], setup["end"]
    count = int(round((end - start) / dt))
    copies = len(setup["aggs"])
    size = SCREEN_DECK_COPIES if split and copies >= SCREEN_SPLIT_COPIES else copies
    # Node count alone does not establish KLU speedup. Preserve original
    # default path and its cost. Opt-in keeps the shared combined time grid.
    solver = ""
    if large_combined_solver == "klu" and size == copies:
        resistive = {n for res, _, _ in elements["nets"] for _, a, b, _ in res for n in (a, b)}
        if copies * len(resistive) >= SCREEN_LARGE_NODES:
            solver = " klu"
    tables = []
    if shared:
        import glitch_linear_screen
        table, apart = glitch_linear_screen.responses(setup, elements, count)
        tables.append(table)
        if timing is not None:
            timing["screen_shared"] = timing.get("screen_shared", 0.0) + time.monotonic() - began
    for first in () if shared else range(0, copies, size):
        lines, columns = _screen_deck_lines(setup, elements, None if size >= copies else range(first, first + size))
        name = "screen" if size >= copies else f"screen_{first}"
        wave, deck_path = folder / f"{name}.txt", folder / f"{name}.sp"
        wave.unlink(missing_ok=True)
        vectors = [f"v({c})" for _, _, c in columns]
        # ngspice rejects oversized save commands and then retains the entire network.
        # Successive saves accumulate. Only wrdata needs repeated columns.
        unique = list(dict.fromkeys(vectors))
        saves = "".join("save " + " ".join(unique[i:i + 128]) + "\n" for i in range(0, len(unique), 128))
        deck_path.write_text("\n".join(lines) + f"\n.option method=gear{solver}\n.control\nset wr_singlescale\nset numdgt=8\n"
                             f"{saves}tran {dt:.6g} {end:.9g} 0 {dt:.6g}\n"
                             f"wrdata {wave} " + " ".join(vectors) + "\n.endc\n.end\n")
        if timing is not None:
            timing["deck_generation"] += time.monotonic() - began
        began = time.monotonic()
        try:
            process = run(["ngspice", "-b", deck_path], folder)
        finally:
            if timing is not None:
                timing["screen_ngspice"] = timing.get("screen_ngspice", 0.0) * (first > 0) + time.monotonic() - began
        began = time.monotonic()
        try:
            if process is None or process.returncode or _stopped(process):
                raise ValueError("the screen deck did not complete")
            tables.append(_read_screen_wave(wave, len(columns), start, dt, count, end))
        except (OSError, ValueError) as exc:
            return {"error": f"screen: {exc}"}
        if size < copies:
            wave.unlink(missing_ok=True)
        if timing is not None:
            timing["screen_read"] = timing.get("screen_read", 0.0) * (first > 0) + time.monotonic() - began
        began = time.monotonic()
    import numpy as np
    table = np.concatenate(tables)
    h, nodes = {}, len(setup["watch"])
    for k, agg in enumerate(setup["aggs"]):
        h[agg["net"]] = {node: table[k * nodes + w] for w, node in enumerate(setup["watch"])}
    lag = {net: setup["tau"][net] * math.log(2) for net in setup["tau"]}
    if responses is not None:
        responses.append((h, dt, lag))
    facts = _screen_facts(setup, _screen_element_count(setup, elements), copies * nodes)
    if solver:
        facts["screen_solver_requested"] = "KLU"  # not a solver attestation
    if shared:
        facts["screen_decks"], facts["contours_apart"] = "none: one shared factorisation", apart
    return _screen_values(case, spef, slews, h, dt, lag, setup["root"], facts)


def _read_screen_wave(path, columns, start, dt, count, end):
    """The deck's wrdata file onto the screen's grid u = i * dt: array (columns, count), each the highest value
    until the next grid time. A slow neighbour widens the grid, and a fast one can peak between two of its times;
    ngspice's own rows there carry that peak. The values at the grid times are interpolated."""
    import numpy as np
    rows = np.loadtxt(path, ndmin=2)
    if rows.shape[1] != columns + 1 or not np.isfinite(rows).all():
        raise ValueError("wrong width or non-finite sample")
    if len(rows) < 2 or rows[-1, 0] < end * (1 - 1e-6):
        raise ValueError("the screen deck ended early")
    grid = np.array([start + i * dt for i in range(count + 1)])
    j = np.clip(np.searchsorted(rows[:, 0], grid, side="right") - 1, 0, len(rows) - 2)
    t0, t1 = rows[j, 0], rows[j + 1, 0]
    live = (grid > t0) & (t1 > t0)
    x = np.where(live, np.minimum(1.0, (grid - t0) / np.where(live, t1 - t0, 1.0)), 0.0)
    at = rows[j, 1:].T + (rows[j + 1, 1:].T - rows[j, 1:].T) * x
    table = np.maximum(at[:, :-1], at[:, 1:])
    interval = np.searchsorted(grid, rows[:, 0], side="right") - 1
    inside = (interval >= 0) & (interval < count)
    np.maximum.at(table.T, interval[inside], rows[inside, 1:])
    return table


def _screen_facts(setup, elements, columns):
    kept = setup["kept"]
    return {"stepped": sorted(setup["stepped"]), "quiet_basis": {k: v[1] for k, v in setup["quiet"].items()},
            "elements": elements, "columns": columns,
            **({"io_sink_nets": setup["io_nets"]} if setup["io_nets"] else {}),
            **({"kept_coupling_f": {f"{net}:{node}": cap for net, node, cap in kept}} if kept else {})}


def _sliding_window_max(values, high):
    """out[i] = max(values[(i - high) .. i] circularly): _circular_window_max(values, 0, high) on an array."""
    import numpy as np
    out, span = values, 1
    while span * 2 <= high + 1:
        out, span = np.maximum(out, np.roll(out, span)), span * 2
    return out if span == high + 1 else np.maximum(out, np.roll(out, high + 1 - span))


def _screen_values(case, spef, slews, h, dt, lag, root, facts):
    import numpy as np
    aggs = [a["net"] for a in case["aggressors"]]
    receivers = [r for r in case["receivers"] if r.get("margin_v")]
    nodes = list(dict.fromkeys([root] + [r["node"] for r in case["receivers"]]))
    h = {a: {node: np.asarray(h[a][node], dtype=float) for node in nodes} for a in aggs}
    u_all = {node: sum(max(float(h[a][node].max()), 0.0) for a in aggs) for node in nodes}
    out = {**facts, "dt_s": dt, "U_all_v": u_all, "U_win_v": None}
    worst = max(receivers, key=lambda r: u_all[r["node"]] / r["margin_v"])
    peak = {a: int(np.argmax(h[a][worst["node"]])) * dt for a in aggs}
    offsets = {a: lag[a] - peak[a] for a in aggs}
    base = min(offsets.values())
    out["offsets_all_s"] = {a: offsets[a] - base for a in aggs}
    out["worst_all"] = f"{worst['inst']}/{worst['pin']}"
    found, why = _window_spans(case, spef, slews)
    out["window_reason"] = why
    if found is None:
        return out
    spans, period = found
    n = int(round(period / dt))

    def positive(series):
        series = np.maximum(series, 0.0)
        return series[:n] if len(series) >= n else np.concatenate([series, np.full(n - len(series), series[-1])])
    out["U_win_v"] = {}
    for node in nodes:
        total, older = np.zeros(n), 0.0
        for a in aggs:
            series = h[a][node]
            older += abs(float(series[min(n, len(series)) - 1]))
            cut, span = positive(series), spans[a]
            if span is None:
                term = np.full(n, cut.max())
            else:
                low = int(math.floor(((span[0] - lag[a]) % period) / dt))
                width = int(math.ceil((span[1] - span[0]) / dt)) + 1
                term = np.roll(_sliding_window_max(cut, min(width, n - 1)), low)
            total = total + term
        out["U_win_v"][node] = float(total.max()) + older
    worst = max(receivers, key=lambda r: out["U_win_v"][r["node"]] / r["margin_v"])
    offsets = _window_offsets({a: h[a][worst["node"]] for a in aggs}, spans, period, dt, lag)
    base = min(offsets.values())
    out["offsets_win_s"] = {a: offsets[a] - base for a in aggs}
    out["worst_win"] = f"{worst['inst']}/{worst['pin']}"
    return out


def _window_offsets(h, spans, period, dt, lag):
    """{aggressor: its edge's 50 % point relative to the instant} of the linear model's worst LEGAL placement at one
    receiver (the decision tier's linear_worst_window sample); h {aggressor: its response there on the grid dt}.
    An aggressor with a bounded window crosses inside it, modulo the period: on the grid, or at the window's centre
    where no grid point falls inside. The instant is where the sum of each aggressor's highest response over the
    positions its window allows is largest (U_win's construction without its grid padding, so the instant is never
    chosen from an outside position); there each aggressor takes the allowed position of highest response. Where that
    highest value is only the response's tail (the window lies further from the instant than the response is long),
    every tail position is legal and none is higher, and it takes the one nearest the other aggressors' edges, a
    whole period later where that is nearer, so the deck stays short (legal because windows repeat every period,
    though its edge then follows the instant). A placement is a whole number of periods from its grid step, so it
    stays inside its window when the period is not a whole number of steps. An aggressor without a bounded window
    sits at its own peak. The sample can fall one grid step short of the exact-window optimum on a coarse grid."""
    import numpy as np
    n = int(round(period / dt))
    padded, total = {}, np.zeros(n)
    for a, series in h.items():
        series = np.maximum(np.asarray(series, dtype=float), 0.0)
        padded[a] = (series[:n] if len(series) >= n else
                     np.concatenate([series, np.full(n - len(series), series[-1])]), len(series))
        if spans[a] is not None:  # term[i] = max over the grid ages i - k, k in [first, last], the window allows
            lo, hi = spans[a]
            start = ((lo - lag[a]) % period) / dt
            first, last = math.ceil(start), math.floor(start + (hi - lo) / dt)
            if last < first:
                term = np.roll(padded[a][0], math.ceil(start + (hi - lo) / dt / 2))
            else:
                term = np.roll(_sliding_window_max(padded[a][0], last - first), first)
            total = total + term
    instant = int(np.argmax(total)) * dt
    fixed, free = {}, {}
    for a, (values, length) in padded.items():
        if spans[a] is None:
            fixed[a] = lag[a] - int(np.argmax(values)) * dt
            continue
        lo, hi = spans[a]
        oldest = (instant + lag[a] - lo) % period  # the age at which its edge crosses at lo
        steps = np.arange(math.ceil((oldest - (hi - lo)) / dt), math.floor(oldest / dt) + 1)
        if len(steps):  # read at grid age index; placed a whole number of periods from step x dt, so inside exactly
            index = steps % n
            ages = steps * dt - (steps - index) // n * period
        else:
            ages = np.array([(oldest - (hi - lo) / 2) % period])
            index = np.array([int(ages[0] // dt) % n])
        best = values[index].max()
        if ((index >= length) & (values[index] == best)).any():
            free[a] = lag[a] - ages[index >= length]
        else:
            fixed[a] = lag[a] - ages[values[index] == best].min()
    low, high = (min(fixed.values()), max(fixed.values())) if fixed else (0.0, 0.0)
    for a, candidates in free.items():
        candidates = np.concatenate([candidates, candidates + period])
        distance = np.maximum(np.maximum(low - candidates, candidates - high), 0.0)
        fixed[a] = candidates[np.lexsort((np.abs(candidates), distance))[0]]
    return {a: float(fixed[a]) for a in h}


def screen_value(screen, node):
    """The screen tier's linear worst case at a node: the tighter of its two bounds of the linear model."""
    values = [v[node] for v in (screen.get("U_all_v"), screen.get("U_win_v")) if v and node in v]
    return min(values) if values else None


def screen_clears(case, screen, guards, reach):
    """True when U x (1 + g_screen) + a_screen is within every receiver's margin, on a valid holding model
    (PDK chord or declared resistance; the chord also needs the driver node within reach)."""
    return not screen.get("io_sink_nets") and _screen_within_limits(case, screen, guards, reach)


def _screen_within_limits(case, screen, guards, reach):
    if screen.get("error") or case.get("holding_basis") not in (HOLDING_LABEL, DECLARED_LABEL):
        return False
    scale = 1 + guards["g_screen"]
    root = next(iter(screen["U_all_v"]))
    if case["holding_basis"] != DECLARED_LABEL and screen_value(screen, root) * scale > reach:
        return False
    return all(r.get("margin_v") is not None
               and screen_value(screen, r["node"]) * scale + _screen_offset(guards, r["margin_v"]) <= r["margin_v"]
               for r in case["receivers"])


def _receiver_screen_caps(case, spef, libs, ports, guards):
    records = libs[0]["receiver_capacitance"]
    if not case.get("receivers"):
        return None
    limit = max(r["margin_v"] * (1 + guards["g_screen"]) + _screen_offset(guards, r["margin_v"])
                for r in case["receivers"])
    stepped = stepped_aggressors(case, spef, libs, ports)
    caps = {}
    for net in [case["net"]] + [a["net"] for a in case["aggressors"] if a["net"] not in stepped]:
        for j, sink in enumerate(spef["nets"][net]["sinks"]):
            record = records.get((sink.get("cell"), sink.get("pin")))
            if not record or not record.get("excursion_f"):
                return None
            if net == case["net"]:
                table = record["excursion_f"][case["state"]]
                i = math.ceil(len(table) * limit / record["vdd"])
                if not 1 <= i <= len(table):
                    return None
                cap = min(table[i - 1], record["liberty_f"])
            else:
                cap = record.get("min_f")  # the same least-step load used by OpenSTA on this switching net
            if cap is None or not math.isfinite(cap) or cap <= 0:
                return None
            caps[net, j] = cap
    return caps


def _complete_io_loads(case, spef, libs, screen):
    """The supplemental screen needs a passive load throughout both victim excursions.

    For a switching aggressor it uses the measured minimum step load instead. Missing
    curves on either side and non-passive victim curves stay on the native decision path.
    Check the entire pin class, even bins outside the excursion tested by this case.
    """
    records = libs[0].get("receiver_capacitance") or {}
    victim = case["net"]
    wired = [a["net"] for a in case["aggressors"] if a["net"] not in screen.get("stepped", ())]
    for net in [victim, *wired]:
        for sink in spef["nets"][net]["sinks"]:
            record = records.get((sink.get("cell"), sink.get("pin"))) or {}
            if record.get("vdd") != libs[0]["voltage"]:
                return False
            curves = record.get("excursion_f") or {}
            for state in ("low", "high"):
                table = curves.get(state)
                if not table or len(table) != 20 or any(
                        not isinstance(v, (float, int)) or not math.isfinite(v)
                        or (net == victim and v <= 0) for v in table):
                    return False
    return True


def _qualified_io_aggressors(case, spef, libs, slews, screen):
    """Only the characterized IO data input as a wired aggressor in a validated library pair.

    The slow group was tested for the original excursion-specific loads. The additional
    groups are limited to complete curves with positive loads over both full victim swings.
    Neither group can use window alignment to clear a receiver.
    """
    if not libs or len(libs) != 2:
        return False
    condition = (libs[0].get("voltage"), libs[0].get("temperature"))
    suffix = {(4.5, 125): "ss_125C_4v50", (5.0, 25): "tt_025C_5v00",
              (5.5, -40): "ff_n40C_5v50", (5.5, 125): "ff_125C_5v50"}.get(condition)
    if not suffix or any("gf180mcuD" not in Path(lib.get("path") or "").parts
                         or (lib.get("voltage"), lib.get("temperature")) != condition for lib in libs):
        return False
    names = {f"gf180mcu_fd_sc_mcu7t5v0__{suffix}.lib", f"gf180mcu_fd_io__{suffix}.lib"}
    if {Path(lib["path"]).name for lib in libs} != names:
        return False
    if suffix != "ss_125C_4v50" and not _complete_io_loads(case, spef, libs, screen):
        return False
    io_cells = next(lib["cells"] for lib in libs if Path(lib["path"]).name.startswith("gf180mcu_fd_io__"))
    nets = screen["io_sink_nets"]
    if case["net"] in nets or any(s.get("cell") in io_cells for s in spef["nets"][case["net"]]["sinks"]):
        return False
    if not set(nets) <= {a["net"] for a in case["aggressors"]} - set(screen.get("stepped", ())):
        return False
    for net in nets:
        pins = {(s["cell"], s["pin"]) for s in spef["nets"][net]["sinks"] if s.get("cell") in io_cells}
        if pins != {("gf180mcu_fd_io__bi_24t", "A")}:
            return False
        driver = _window_driver_pin(net, spef)
        for sta in (slews, slews.get("_io_measured"), slews.get("_measured")):
            edge = (sta or {}).get(driver)
            if not edge or len(edge) != 2 or not all(v and math.isfinite(v) and v > 0 for v in edge):
                return False
    return True


def _all_within_limits(case, screen, spef, guards, reach):
    values = screen.get("U_all_v")
    root = spef["nets"][case["net"]]["driver"]["node"]
    return bool(values and next(iter(values)) == root
                and all(v is not None and math.isfinite(v) for v in values.values())
                and all(r["node"] in values for r in case["receivers"])
                and _screen_within_limits(case, {**screen, "U_win_v": None}, guards, reach))


# Below 24 copies the paired pad runs saved little or had to repeat the stock solution.
IO_SPLIT_COPIES = 24


def _split_io_screen(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach):
    """Solve the same independent linear copies separately for both IO load models.

    Only a clearance on both widened all-alignment bounds can be returned. On any
    doubt the caller runs both original decks as needed, including the original
    Liberty offsets for any subsequent transistor decisions.
    """
    if not libs or not libs[0].get("receiver_capacitance") or not (slews or {}).get("_measured"):
        return None
    setup = _screen_setup(case, spef, libs, ports, chords)
    io = setup.get("io_nets")
    if not io or not _qualified_io_aggressors(case, spef, libs, slews,
                                              {"io_sink_nets": io, "stepped": setup["stepped"]}):
        return None
    caps = _receiver_screen_caps(case, spef, libs, ports, guards)
    if caps is None:
        return None
    measured = {**_measured_edges(case, screen=True), "_screen_caps": caps}
    results = []
    for model, name in ((case, "liberty"), (measured, "measured")):
        result = full_network_screen(model, spef, libs, ports, chords, Path(folder) / "io_split" / name,
                                     run, slews, timing, split=True)
        values = result.get("U_all_v") or {}
        if (result.get("error") or result.get("io_sink_nets") != io
                or result.get("stepped") != sorted(setup["stepped"])
                or list(values) != setup["watch"]
                or any(v is None or not math.isfinite(v) or v < 0 for v in values.values())):
            return None
        raised = {node: v * (1 + SCREEN_SPLIT_BAND) for node, v in values.items()}
        if not _all_within_limits(case, {**result, "U_all_v": raised}, spef, guards, reach):
            return None
        results.append({**result, "screen_decks": "one per aggressor", "split_band": SCREEN_SPLIT_BAND})
    stock, measured_screen = results
    effective = {n: max(v, measured_screen["U_all_v"][n]) for n, v in stock["U_all_v"].items()}
    return {**stock, "U_all_v": effective, "U_win_v": None, "io_all_only": True,
            "measured_screen": measured_screen}


def shared_screen_tier(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach, responses=None, *,
                       large_combined_solver="sparse"):
    """screen_tier() on the linear network solved once for all aggressors (glitch_linear_screen). The ngspice decks
    decide, as before, where that solution fails. A value over a limit, or under it by less than SCREEN_SPLIT_BAND of
    its values, refuses at once: that only sends the case to the transistor decks."""
    context, found = (case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach), []
    screen, cleared = _screen_tier(*context, found, shared=True)
    models = [screen, *([screen["measured_screen"]] if screen.get("measured_screen") else [])]
    # The measured loads move the peaks: only the aligned sum counts there, as in screen_tier().
    judged = [screen, *({**model, "U_win_v": None} for model in models[1:])]
    spare = cleared and all(_within_split_band(case, model, spef, guards, reach) for model in judged)
    # A pad cell has no transistor decision here, so only its near case still asks the ngspice screen.
    if not any(model.get("error") for model in models) and (not cleared or spare or not screen.get("io_sink_nets")):
        if cleared and not spare:
            screen["near_limit"] = True
        cleared = spare
        for model in models:
            model["split_band"] = SCREEN_SPLIT_BAND
        if responses is not None:
            responses += found
        return screen, cleared
    return screen_tier(*context, responses, large_combined_solver=large_combined_solver)


def _within_split_band(case, screen, spef, guards, reach):
    """True when the screen still clears every receiver with each of its values raised by SCREEN_SPLIT_BAND."""
    raised = {**screen, **{key: {node: value * (1 + SCREEN_SPLIT_BAND) for node, value in screen[key].items()}
                           for key in ("U_all_v", "U_win_v") if screen.get(key)}}
    if screen.get("io_sink_nets"):
        return _all_within_limits(case, raised, spef, guards, reach)
    return screen_clears(case, raised, guards, reach)


def screen_tier(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach, responses=None, *,
                large_combined_solver="sparse"):
    """The screen tier on ngspice decks."""
    return _screen_tier(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach, responses,
                        large_combined_solver=large_combined_solver)


def _screen_tier(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach, responses=None, *,
                 large_combined_solver="sparse", shared=False):
    """Keep the Liberty screen and its decision offsets. Measured receivers add a second necessary test. A `responses`
    list receives the linear responses of the one-deck Liberty screen where that ran."""
    if large_combined_solver not in ("sparse", "klu"):
        raise ValueError("unknown large combined screen solver")
    solver_options = {"large_combined_solver": large_combined_solver} if large_combined_solver != "sparse" else {}
    if shared:
        solver_options = {"shared": True}
    elif case.get("pad_sink_nets") and len(case["aggressors"]) >= IO_SPLIT_COPIES:
        with suppress(KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
            quick = _split_io_screen(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach)
            if quick is not None:
                return quick, True
    if shared:
        screen = full_network_screen(case, spef, libs, ports, chords, folder, run, slews, timing, responses=responses,
                                     **solver_options)
        cleared = screen_clears(case, screen, guards, reach)
    else:
        screen, cleared = _liberty_screen(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach,
                                          *([responses] if responses is not None else []), **solver_options)
    io = screen.get("io_sink_nets")
    if io:
        if (not _qualified_io_aggressors(case, spef, libs, slews or {}, screen)
                or not _all_within_limits(case, screen, spef, guards, reach)):
            return screen, False
    elif not cleared:
        return screen, False
    # Older prepared rounds carry only Liberty loads. Keep their offsets but require a native decision.
    if not libs or not libs[0].get("receiver_capacitance"):
        return {**screen, "unmeasured_receivers": True}, False
    caps = _receiver_screen_caps(case, spef, libs, ports, guards)
    if caps is None or not (slews or {}).get("_measured"):
        return {**screen, "unmeasured_receivers": True}, False
    measured_case = {**_measured_edges(case, screen=True), "_screen_caps": caps}
    measured_dir = Path(folder) / "measured"
    # The measured pass has independent copies too. Only core loads can use the split
    # screen. Always test U_all, even when U_win would be cheaper to clear. A close
    # result or a failed split must still run the original one-deck measurement.
    # The existing split band authorizes only a widened clearance, not a
    # reverse numerical bound proving that a split refusal remains a refusal.
    if not shared and not io and len(case["aggressors"]) >= MEASURED_SPLIT_COPIES:
        quick = full_network_screen(measured_case, spef, libs, ports, chords, measured_dir / "split",
                                    run, slews, timing, split=True)
        values = quick.get("U_all_v")
        if (values and not quick.get("error") and not quick.get("io_sink_nets")
                and all(v is not None and math.isfinite(v) and v >= 0 for v in values.values())):
            raised = {n: v * (1 + SCREEN_SPLIT_BAND) for n, v in values.items()}
            if _all_within_limits(case, {**quick, "U_all_v": raised}, spef, guards, reach):
                measured = {**quick, "screen_decks": "one per aggressor", "split_band": SCREEN_SPLIT_BAND}
                return {**screen, "measured_screen": measured}, True
    measured = full_network_screen(measured_case, spef, libs, ports, chords, measured_dir, run, slews, timing,
                                   **solver_options)
    # Changing RC also moves peaks, so window alignment is diagnostic only for this second test.
    if io:
        if (measured.get("io_sink_nets") != io or not _all_within_limits(case, measured, spef, guards, reach)
                or measured["U_all_v"].keys() != screen["U_all_v"].keys()):
            return {**screen, "measured_screen": measured}, False
        # Report the governing all-alignment value. A refusal always keeps the Liberty offsets intact.
        effective = {node: max(v, measured["U_all_v"][node]) for node, v in screen["U_all_v"].items()}
        return {**screen, "U_all_v": effective, "U_win_v": None, "io_all_only": True,
                "measured_screen": measured}, True
    cleared = bool(measured.get("U_all_v")) and screen_clears(case, {**measured, "U_win_v": None}, guards, reach)
    return {**screen, "measured_screen": measured}, cleared


def _liberty_screen(case, spef, libs, ports, chords, folder, run, slews, timing, guards, reach, responses=None, *,
                    large_combined_solver="sparse"):
    """(screen, cleared) of the screen tier: a case with many aggressors first runs its copies one per ngspice deck
    (SCREEN_DECK_COPIES), which costs a fraction of the one-deck screen; where that clears the guarded limit by
    SCREEN_SPLIT_BAND it is the screen. Otherwise the one-deck screen decides and feeds the decision tier, as before."""
    split = len(case["aggressors"]) >= SCREEN_SPLIT_COPIES
    if split and case.get("pad_sink_nets"):
        # Only a wired pad sink rules out the split screen. Keep the full screen for its offsets.
        with suppress(KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
            split = not _screen_setup(case, spef, libs, ports, chords).get("io_nets")
    if split:
        quick = full_network_screen(case, spef, libs, ports, chords, folder, run, slews, timing, split=True)
        if not quick.get("error"):
            widened = {key: {node: value * (1 + SCREEN_SPLIT_BAND) for node, value in quick[key].items()}
                       for key in ("U_all_v", "U_win_v") if quick.get(key)}
            if screen_clears(case, {**quick, **widened}, guards, reach):
                return {**quick, "screen_decks": "one per aggressor", "split_band": SCREEN_SPLIT_BAND}, True
    screen = full_network_screen(case, spef, libs, ports, chords, folder, run, slews, timing,
                                 **({"responses": responses} if responses is not None else {}),
                                 **({"large_combined_solver": large_combined_solver}
                                    if large_combined_solver != "sparse" else {}))
    return screen, screen_clears(case, screen, guards, reach)


def _windows_admit(spans, period, crossings):
    """True when one common shift T puts every crossing inside its own window in some cycle (arrival windows
    repeat every clock period): (crossing + T - lo) mod period <= hi - lo for every aggressor. Each window is
    shorter than the period (_window_spans), so the shifts a window allows form one arc of the circle, and a
    non-empty intersection of arcs contains the start of one of them: those starts are the only shifts tried.
    One shift without the period (main's test) is kept as it was, so nothing it admits is lost to rounding."""
    if max(lo - crossings[net] for net, (lo, _) in spans.items()) <= min(
            hi - crossings[net] for net, (_, hi) in spans.items()):
        return True
    for anchor, (start, _) in spans.items():
        shift = start - crossings[anchor]
        if all(net == anchor or (crossings[net] + shift - lo) % period <= hi - lo for net, (lo, hi) in spans.items()):
            return True
    return False


def _legality(case, spef, slews):
    """(legal(result) -> True / False / None, mode) for standard B's samples: the arrival-window test, periodic in
    the clock period (_windows_admit), where every aggressor has a bounded window on one propagated clock; every
    placement where _distributed_window() finds no applicable window; otherwise unknown (None)."""
    windows = (slews or {}).get("_windows")
    pins = {_window_driver_pin(agg["net"], spef) for agg in case["aggressors"]} if windows else set()
    unbounded = (slews or {}).get("_unbounded_arrival_pins", ())
    if windows is not None and not isinstance(windows, dict):
        return (lambda result: None), "malformed windows"
    if not windows or ("" not in pins and "" not in windows
                       and (windows.keys().isdisjoint(pins) or pins.issubset(unbounded))):
        return (lambda result: True), "no applicable arrival windows: every placement"
    try:
        found, _ = _window_spans(case, spef, slews)
        spans, period = found or (None, None)
        if not spans or any(span is None for span in spans.values()) or any(
                not (math.isfinite(lo) and math.isfinite(hi) and lo <= hi) for lo, hi in spans.values()):
            return (lambda result: None), "arrival windows incomplete: legality unknown"
    except (TypeError, ValueError, AttributeError, IndexError, KeyError):
        return (lambda result: None), "malformed windows"

    def legal(result):
        crossings = result.get("aggressor_crossings_s") or {}
        if not spans.keys() <= crossings.keys():
            return False
        return _windows_admit(spans, period, crossings)
    return legal, "OpenSTA arrival windows, periodic in the clock period"


def _measured_legality(case, spef, slews):
    """legal(result) under the arrival windows widened to span the OpenSTA run with measured IO receiver
    capacitances (slews["_measured"], union_windows()), or None without that run. standard_b_decision() takes a
    sample as legal where either test says so: it adds legal samples, never removes one, and every sample, offset
    and window centre stays the Liberty run's."""
    # Test the two unions independently. An incomplete full run cannot mask an IO-legal sample.
    tests = [_union_legality(case, spef, slews, (slews or {}).get(key)) for key in ("_measured", "_io_measured")]
    checks = [test for test in tests if test is not None]
    if len(checks) == 2:
        return lambda result: any(check(result) is True for check in checks)
    return checks[0] if checks else None


def _union_legality(case, spef, slews, measured):
    ours, theirs = (measured or {}).get("_windows"), (slews or {}).get("_windows")
    if not (isinstance(ours, dict) and ours and isinstance(theirs, dict) and theirs):
        return None
    union = union_windows(measured, slews)
    legal, _ = _legality(case, spef, {**slews, "_windows": union["_windows"],
                                      "_unbounded_arrival_pins": union["_unbounded_arrival_pins"]})
    return legal


def _linear_offsets(screen, centres):
    """Distinct native decision offsets, in the same order for scheduling and judgement."""
    seen = [{}]
    if centres is not None:
        seen.append({k: round(v, 15) for k, v in centres.items()})
    plans = []
    for name, field in (("linear_worst_all", "offsets_all_s"), ("linear_worst_window", "offsets_win_s")):
        offsets = {k: round(v, 15) for k, v in (screen.get(field) or {}).items()}
        if field not in screen or offsets in seen:
            continue
        seen.append(offsets)
        plans.append((name, offsets))
    return plans


def standard_b_decision(case, aligned, unresolved, simulate, spef, slews, screen, guards, *, simulate_pair=None,
                        search=None, must_search=False, band=None):
    """Decision tier for a case _distributed_window() left unresolved (see the block comment). search(legal, shifts,
    samples) runs glitch_legal_search for a case that only samples outside the arrival windows keep from passing, and
    (`must_search`) for one the candidate numerics searched without deciding: their highest alignments count here.
    band(margin): the room a PASS by these samples alone needs beyond the guard; with less, the search decides."""
    legal, legality = _legality(case, spef, slews)
    wider = _measured_legality(case, spef, slews)
    if wider is not None:
        legal = (lambda result, stock=legal: True if wider(result) is True else stock(result))
        legality += "; also legal within the union with the measured-capacitance run's windows"
    keys = {f"{r['inst']}/{r['pin']}": r for r in case["receivers"]}
    samples = [("all_aligned", {}, aligned)]
    timed = (unresolved.get("alignment") or {}).get("timed_sample")
    if timed is not None:
        found, _ = _window_spans(case, spef, slews)
        centres = {net: (lo + hi) / 2 for net, (lo, hi) in found[0].items()}
        centre_offsets = {net: c - min(centres.values()) for net, c in centres.items()}
        launches = _launches(case, spef, aligned, centre_offsets, found[0])
        samples.append(("window_centres", launches[0], timed))
    passes = list(unresolved.get("passes", ()))
    plans = [("window_centres", offsets) for offsets in launches[1:]] if timed is not None else []
    for name, offsets in _linear_offsets(screen, centre_offsets if timed is not None else None):
        plans.extend((name, plan) for plan in _launches(case, spef, aligned, offsets))
    shifts = aligned.get("shifts")
    results = None
    if len(plans) == 2 and simulate_pair is not None and shifts is not None:
        results = simulate_pair(plans[0][1], plans[1][1], shifts)
    for i, (name, offsets) in enumerate(plans):
        result = simulate(offsets, shifts) if results is None else results[i]
        passes += [{**item, "attempt": "window"} for item in result.get("passes", ())]
        samples.append((name, offsets, result))
    record = {"tier": "decision", "guards": {k: v for k, v in guards.items()}, "legality": legality,
              **({"screen_excluded": f"IO pad cell sink on screened net(s) {', '.join(screen['io_sink_nets'])}: "
                                     "its Liberty pin capacitance is not an upper bound for the linear screen"}
                 if screen.get("io_sink_nets") else {}),
              "screen_v": {key: screen_value(screen, r["node"]) for key, r in keys.items()},
              # The two values whose largest share of a margin placed the linear samples (_screen_values()).
              "placed_v": [{key: screen[u][r["node"]] for key, r in keys.items()}
                           for u in ("U_all_v", "U_win_v") if screen.get(u)],
              "samples": [{"sample": name, "offsets_s": offsets, "legal": legal(result)
                           if result.get("receivers_level_v") is not None else None,
                           "receivers_level_v": result.get("receivers_level_v"),
                           "error": result.get("error")} for name, offsets, result in samples],
              "decks": sum(1 for item in passes if not item.get("reused_probe"))}
    for name, offsets, result in samples:
        levels = result.get("receivers_level_v") or {}
        if legal(result) and any(levels.get(key, -math.inf) > r["margin_v"] for key, r in keys.items()):
            return {**result, "passes": passes, "standard_b": {**record, "verdict": "FAIL", "decided_by": name},
                    "alignment": {"mode": "standard_b", "sample": name, "offsets_s": offsets}}
    complete = all(s[2].get("receivers_level_v") is not None and keys.keys() <= s[2]["receivers_level_v"].keys()
                   and keys.keys() <= (s[2].get("receivers_v") or {}).keys() for s in samples)
    if complete:
        level = {key: max(s[2]["receivers_level_v"][key] for s in samples) for key in keys}
        bump = {key: max(s[2]["receivers_v"][key] for s in samples) for key in keys}
        record["max_level_v"] = level
        if not must_search and all(
                level[key] + _align_guard(guards, r["margin_v"]) + (band(r["margin_v"]) if band else 0.0)
                <= r["margin_v"] for key, r in keys.items()):
            worst = max(samples, key=lambda s: max(s[2]["receivers_level_v"][k] / keys[k]["margin_v"] for k in keys))
            return {**worst[2], "receivers_level_v": level, "receivers_v": bump,
                    "receiver_level_max_v": max(level.values()), "receiver_max_v": max(bump.values()),
                    "passes": passes, "standard_b": {**record, "verdict": "PASS"},
                    "alignment": {"mode": "standard_b", "samples": [s[0] for s in samples]}}
    inside = [s for s in samples if legal(s[2])]
    if complete and search is not None and all(
            s[2]["receivers_level_v"][key] + _align_guard(guards, r["margin_v"]) <= r["margin_v"]
            for s in inside for key, r in keys.items()):
        found = search(legal, shifts, [(offsets, result) for _, offsets, result in samples])
        result, more = found.pop("result", None), found.pop("passes", [])
        passes += [{**item, "attempt": "legal_search"} for item in more]
        record = {**record, "decks": sum(1 for item in passes if not item.get("reused_probe")), "legal_search": found}
        if found["verdict"] == "FAIL":
            return {**result, "passes": passes,
                    "standard_b": {**record, "verdict": "FAIL", "decided_by": "legal_search"},
                    "alignment": {"mode": "standard_b", "sample": "legal_search", "offsets_s": found["offsets_s"]}}
        if found["verdict"] == "PASS":
            level = found["level_v"]
            bump = {key: max(r["receivers_v"][key] for r in (result, *(s[2] for s in inside))) for key in keys}
            return {**result, "receivers_level_v": level, "receivers_v": bump,
                    "receiver_level_max_v": max(level.values()), "receiver_max_v": max(bump.values()),
                    "passes": passes, "standard_b": {**record, "max_level_v": level, "verdict": "PASS"},
                    "alignment": {"mode": "standard_b", "sample": "legal_search", "offsets_s": found["offsets_s"]}}
        return {**unresolved, "passes": passes, "reason": "distributed_guard_band",
                "error": f"search of the legal alignments: {found['why']}",
                "standard_b": {**record, "verdict": "NOT_MEASURED"}}
    why = ("a decision sample did not complete" if not complete
           else "the highest sampled receiver level is inside the declared alignment guard band")
    return {**unresolved, "passes": passes, "reason": "distributed_guard_band", "error": why,
            "standard_b": {**record, "verdict": "NOT_MEASURED"}}


def analyze_corner(spef_path, libs, run, directory, characterization=None, slews=None, *,
                   pads=frozenset(), design=None, workers=1, deck_run=None, connections=None):
    """SI2 engine over every victim of one corner; returns (spef, cases, summary). Scope is
    decided first from the cells on each net (`pads`: IO pad cell names). `characterization
    (receivers, drivers)` supplies the PDK-cell DC margins and holding resistances (the
    convention) for what the design and the library do not state; `design` {state: V} is the
    design's stated receiver noise margin."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    spef = read_spef(spef_path)
    declare_port_drivers(spef, libs, (slews or {}).get("_ports"), libs[0]["time_s"], libs[0]["cap_f"],
                         fallback=(slews or {}).get("_input_driver"))
    margins = holding = None
    detail = None
    if characterization is not None:
        margins, holding, detail = characterization(*needs(spef, libs, pads, connections))
    unannotated = (slews or {}).get("_unannotated")
    cases = victims(spef, libs, holding, slews, pads, unannotated or frozenset(), connections=connections)
    attach_holding_vectors(cases, ((detail or {}).get("holding") or {}).get("drivers") or {})
    tcl = directory / "glitch_engine.tcl"
    engine_tcl(cases, tcl)
    began = time.monotonic()
    process = run(["openroad", "-no_init", "-no_splash", "-exit", tcl], directory)
    engine_seconds = time.monotonic() - began
    if process is None or process.returncode:
        raise RuntimeError("OpenSTA noise_glitch_peak (openroad) did not complete")
    collect(cases, process.stdout)
    judge(cases, libs, margins, design, connections)
    if connections:
        _macro_deck_loads(spef, connections, libs)
    voltage = core_supply(libs)
    linear = tighten(cases, spef, directory / "linear", deck_run or run, reach=HOLD_DEVIATION * voltage,
                     workers=workers)
    result = summary(cases, voltage)
    result["linear"] = linear
    result["stage_seconds"] = {"openroad": engine_seconds}
    result["input_drivers"] = {
        d["port"]: {"source": d["declared"], "cell": d["cell"], "pin": d["pin"]}
        for net in spef["nets"].values() if (d := net["driver"])
        and d.get("port") and d.get("cell")
    }
    result["annotation"] = annotation_gaps(spef, slews)
    result["non_receiver_loads"] = non_receiver_loads(spef, libs, pads)
    if detail is not None:
        result["characterization"] = detail
    result["aggressor_edges"] = {basis: sum(a["ramp_basis"] == basis for c in cases for a in c["aggressors"])
                                 for basis in ("sta", "liberty", "step (no driver arc)")}
    if (slews or {}).get("_measured") or (slews or {}).get("_io_measured"):
        # The OpenSTA run with measured IO receiver capacitances: steeper aggressor edges, the cases whose tier-1 or
        # tier-1.5 bound had to hold at them too, and those it kept pending (their Liberty-edge bound passed).
        result["measured_edges"] = {
            "steeper_aggressor_edges": sum("measured_ramp_s" in a for c in cases for a in c["aggressors"]),
            "cases": sum("measured_edge_bound" in c for c in cases),
            "held_pending": {basis: sum(c.get("liberty_edge_pass") == basis for c in cases)
                             for basis in ("bound", "linear_bound")}}
    result["zero_couplings"] = sum(e["zero_couplings"] for e in spef["nets"].values())
    return spef, cases, result


def annotation_gaps(spef, slews):
    """Core drivers with loads whose net OpenSTA finds no parasitics for in the SPEF (they are
    not victims of any case, so each is an unresolved core net). None when not checked."""
    if slews is None:
        return {"checked": False, "reason": "no netlist: OpenSTA annotation not checked"}
    unannotated, drivers = slews.get("_unannotated"), slews.get("_drivers") or {}
    if unannotated is None:
        return {"checked": False, "reason": "OpenSTA printed no parasitic annotation report"}
    in_spef = {_plain(f"{e['driver']['inst']}/{e['driver']['pin']}") for e in spef["nets"].values()
               if e["driver"] and e["driver"].get("inst")}
    missing = []
    for pin in sorted(unannotated):
        if "/" not in pin or pin in in_spef:
            continue  # a port (outside the design) or a partly annotated net (its cases say so)
        loads, cell = drivers.get(pin, (None, None))
        if loads == 0:
            continue
        missing.append({"driver": pin, "cell": cell, "loads": loads})
    return {"checked": True, "unannotated_core_drivers": len(missing), "list": missing[:50]}


def _spice_statements(text):
    """SPICE statements of `text`, each a list of its physical lines ('+' continues one)."""
    out = []
    for raw in text.splitlines():
        if raw.startswith("+") and out:
            out[-1].append(raw)
        else:
            out.append([raw])
    return out


def _expanded_models(path):
    """The model file as ngspice reads it: every `.include` and `.lib <file> <section>`
    replaced by that text, relative paths from the including file's folder. None when a
    `.lib`/`.include` form is not one of these (the model file is then used as it is)."""
    def section(file, name):
        lines, inside = [], False
        for raw in file.read_text(errors="replace").splitlines():
            words = raw.split()
            head = [w.strip('"').lower() for w in words[:2]]
            if not inside and len(head) == 2 and head[0] == ".lib" and head[1] == name.lower() and len(words) == 2:
                inside = True
            elif inside and head[:1] == [".endl"]:
                return "\n".join(lines)
            elif inside:
                lines.append(raw)
        return None

    def expand(text, base, depth):
        out = []
        for raw in text.splitlines():
            words = raw.split()
            head = words[0].lower() if words else ""
            if head in (".include", ".inc", ".lib", ".endl"):
                if depth > 32 or head == ".endl":
                    return None
                target = Path(words[1].strip('"\'')) if len(words) > 1 else None
                if target is None or (head == ".lib") != (len(words) == 3) or (head != ".lib" and len(words) != 2):
                    return None
                target = target if target.is_absolute() else base / target
                body = target.read_text(errors="replace") if head != ".lib" else section(target, words[2])
                body = None if body is None else expand(body, target.parent, depth + 1)
                if body is None:
                    return None
                out.append(body)
            else:
                out.append(raw)
        return "\n".join(out)
    return expand(Path(path).read_text(errors="replace"), Path(path).parent, 0)


def trimmed_models(models_path, cells_text, out):
    """The corner's model file with only the `.model` and `.subckt` definitions the cells use,
    directly or through another kept definition; every other statement (`.param`, `.option`,
    `.temp`, comments) is kept, in order. A definition no instance can reach takes no part in
    the circuit, so every deck gives the same waveform, while ngspice no longer parses the PDK's
    unused devices for every deck (sky130: 12 s of each run). Returns `out`, or `models_path`
    when the file cannot be expanded or has a nested subcircuit."""
    text = _expanded_models(models_path)
    if text is None:
        return models_path
    blocks, current = [], None  # (kind, name, statements)
    for statement in _spice_statements(text):
        words = statement[0].split()
        head = words[0].lower() if words else ""
        if current is not None:
            current[2].append(statement)
            if head == ".subckt":
                return models_path
            if head == ".ends":
                blocks.append(current)
                current = None
        elif head == ".subckt" and len(words) > 1:
            current = ("subckt", words[1].lower(), [statement])
        elif head == ".model" and len(words) > 1:
            blocks.append(("model", words[1].lower(), [statement]))
        else:
            blocks.append(("other", None, [statement]))
    if current is not None:
        return models_path

    def names(statements):
        return {w.lower() for statement in statements for line in statement
                for w in re.findall(r"[A-Za-z_][\w.]*", line)}

    def used(name):
        return name in need or name.split(".")[0] in need  # a binned model: <name>.<bin>
    need = names(_spice_statements(cells_text))
    while True:
        more = set().union(*(names(body) for kind, name, body in blocks if kind != "other" and used(name))) - need
        if not more:
            break
        need |= more
    kept = [line for kind, name, body in blocks if kind == "other" or used(name) for statement in body
            for line in statement]
    Path(out).write_text("\n".join(kept) + "\n")
    return str(out)


_INCLUDED = {}
_INCLUDED_LOCK = threading.Lock()
_NAME = re.compile(r"[A-Za-z_][\w.]*")
_NAME_ASSIGNED = re.compile(r"([A-Za-z_][\w.]*)\s*=")


def _included_blocks(path):
    """The statements of a SPICE file the decks include, as (kind, name, lines, names, assigned) blocks in file order:
    a `.subckt` with everything up to its `.ends`, a `.model`, a `.param`, or any other statement. Comments and blank
    lines are dropped; a '+' line continues the statement before it, across comments. Parsed once per process.
    None when the file holds a form this does not model (`.include`, `.lib`, a nested `.subckt`, a conditional)."""
    path = Path(path)
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _INCLUDED_LOCK:
        if key not in _INCLUDED:
            _INCLUDED[key] = _parse_included(path.read_text(errors="replace"))
        return _INCLUDED[key]


def _parse_included(text):
    statements = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("*"):
            continue
        if raw.startswith("+"):
            if not statements:
                return None
            statements[-1].append(raw)
        else:
            statements.append([raw])
    blocks, current = [], None
    for statement in statements:
        words = statement[0].split()
        head = words[0].lower()
        if head in (".include", ".inc", ".lib", ".endl", ".if", ".elseif", ".else", ".endif"):
            return None
        if current is not None:
            if head == ".subckt":
                return None
            current[2].append(statement)
            if head == ".ends":
                blocks.append(current)
                current = None
        elif head == ".subckt" and len(words) > 1:
            current = ["subckt", words[1].lower(), [statement]]
        elif head == ".model" and len(words) > 1:
            blocks.append(["model", words[1].lower(), [statement]])
        elif head == ".param":
            blocks.append(["param", None, [statement]])
        else:
            blocks.append(["other", None, [statement]])
    if current is not None:
        return None
    out = []
    for kind, name, body in blocks:
        lines = [line for statement in body for line in statement]
        out.append((kind, name, lines, {n.lower() for line in lines for n in _NAME.findall(line)},
                    {n.lower() for line in lines for n in _NAME_ASSIGNED.findall(line)}))
    return out


def _reachable_text(blocks, names):
    """The text of the `blocks` that `names` reach: a `.subckt`/`.model` the deck (or a kept block) names, a bin
    `<model>.<n>` of a named model, a `.param` that assigns a name a kept block uses, and every other statement.
    An unreached definition takes no part in the circuit, so every deck gives the same waveform."""
    need, keep = set(names), set()
    while True:
        grew = False
        for index, (kind, name, lines, used, assigned) in enumerate(blocks):
            if index in keep:
                continue
            if kind == "param":
                reached = bool(assigned & need)
            elif kind == "other":
                reached = True
            else:
                reached = name in need or name.split(".")[0] in need
            if reached:
                keep.add(index)
                need |= used
                grew = True
        if not grew:
            break
    return "\n".join(line for index, block in enumerate(blocks) if index in keep for line in block[2]) + "\n", need


_DECK_INCLUDES = re.compile(r"\A(\*[^\n]*\n)\.include (\S+)\n\.include (\S+)\n")


def deck_includes(text, directory):
    """`text` (a deck from deck(): title, the model file, the cell file) with the two `.include` files cut to what
    this deck's cells reach, written under `directory`. ngspice parses every definition in an included file for
    every process: the folded PDK cell library and the device models cost seconds per deck, the deck's few cells
    a fraction. Same circuit, same waveform. The deck is returned as it is when a file is not one this models."""
    found = _DECK_INCLUDES.match(text)
    if found is None:
        return text
    try:
        models, cells = _included_blocks(found[2]), _included_blocks(found[3])
        if models is None or cells is None:
            return text
        rest = text[found.end():]
        deck_names = {n.lower() for line in rest.splitlines() if not line.startswith("*") for n in _NAME.findall(line)}
        cells_text, need = _reachable_text(cells, deck_names)
        models_text, _ = _reachable_text(models, need)
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        files = []
        for name, body in (("models_deck.sp", models_text), ("cells_deck.sp", cells_text)):
            path = directory / name
            if not path.is_file() or path.read_text() != body:
                path.write_text(body)
            files.append(path)
    except OSError:
        return text
    return f"{found[1]}.include {files[0]}\n.include {files[1]}\n{rest}"


def ordered_cell_sources(sources):
    """The cell SPICE files in an order set by their content. A PDK lists them in file-system order, which differs
    between hosts, and one circuit then gives another deck text. Kept as listed when the order can matter: a cell
    defined twice (the first one counts), or anything but comments outside the cells."""
    order, seen = [], set()
    for source in sources:
        cells, inside = [], False
        for statement in _spice_statements(Path(source).read_text(errors="replace")):
            words = statement[0].split()
            head = words[0].lower() if words else ""
            if head == ".subckt" and len(words) > 1 and not inside:
                cells.append(words[1].lower())
                inside = True
            elif head == ".ends":
                inside = False
            elif not inside and head and not head.startswith("*"):
                return list(sources)
        if not cells or inside or len(set(cells)) != len(cells) or seen & set(cells):
            return list(sources)
        seen |= set(cells)
        order.append((min(cells), source))
    return [source for _, source in sorted(order, key=lambda item: item[0])]


def spice_views(libs, cell_sources, tech_dir, power, ground, directory):
    """Folded PDK cell subcircuits and the corner's device models (the step-30 helpers)."""
    from path_spice_tool import device_names, fold_subckts, model_file, subckt_ports
    voltages = {}
    for lib in libs:
        for name, volts in lib["supplies"].items():
            voltages.setdefault(name, volts)
    cells = fold_subckts([Path(p) for p in ordered_cell_sources(cell_sources)], voltages, power, ground,
                         Path(directory) / "cells_folded.spice")
    text = Path(cells["path"]).read_text()
    models = model_file(Path(tech_dir), str(tech_dir), "ngspice", Path(libs[0]["path"]).name,
                        device_names(text), libs[0]["temperature"], Path(directory) / "models_ngspice.sp")
    startup = Path(directory) / ".spiceinit"
    if startup.is_file():  # leave home startup settings visible when no local startup exists
        threads = re.compile(r"(?im)^([ \t]*set[ \t]+num_threads[ \t]*=[ \t]*)[0-9]+")
        original = startup.read_text()
        pinned, count = threads.subn(r"\g<1>1", original)
        if not count:
            pinned = (pinned + "\n" if pinned and not pinned.endswith("\n") else pinned) + "set num_threads=1\n"
        if pinned != original:
            startup.write_text(pinned)
    models_path = trimmed_models(models["path"], text, Path(directory) / "models_used.sp")
    return cells["path"], models_path, {k.lower(): v for k, v in subckt_ports(text).items()}


def prepare_candidate_models(place, cells, models, ports, spefs, libs, power, ground, run):
    """Keep the original MOS bins ngspice binds to the corner's folded cells.

    Every Tier 2 deck instantiates those cells with their default parameters.
    The inventory instantiates each cell type once, with the same model file,
    startup, and binning option. No operating-point or transient analysis runs.
    """
    from _progress_run import Stalled

    used_cells = set()
    for spef in spefs:
        for net in spef["nets"].values():
            for device in (net["driver"], *_deck_sinks(net)):
                if device and device.get("cell"):
                    used_cells.add(device["cell"].lower())
    used_cells.intersection_update(ports)
    if not used_cells:
        return

    bin_card = re.compile(rb"^[ \t]*\.model[ \t]+([a-z0-9_.]+\.\d+)[ \t]+(?:nmos|pmos)\b", re.I)
    try:
        lines = Path(models).read_bytes().splitlines(keepends=True)
        bins = {match[1].lower() for line in lines if (match := bin_card.match(line))}
        if not bins:
            return
        vdd = core_supply(libs)
        deck = ["* Step 70 candidate model inventory", f".include {models}", f".include {cells}",
                BINNING, f"VSUP vdd 0 {vdd}"]
        for i, cell in enumerate(sorted(used_cells)):
            nodes = ["vdd" if pin == power else "0" if pin == ground else f"n{i}_{j}"
                     for j, pin in enumerate(ports[cell])]
            deck.append(f"Xinventory_{i} {' '.join(nodes)} {cell}")
        deck.extend((".control", "set altshow", "show m : l", "quit", ".endc", ".end"))
        inventory = Path(place) / "candidate_inventory.sp"
        inventory.write_text("\n".join(deck) + "\n")
        native = run(["ngspice", "-b", inventory], place)
        if native is None or native.returncode or re.search(
                r"(?im)^\s*(?:error|fatal)\b", (native.stdout or "") + "\n" + (native.stderr or "")):
            return
        selected = {name.rsplit(":", 1)[-1].lower().encode() for name in
                    re.findall(r"(?m)^[ \t]+model[ \t]*=[ \t]*(\S+)[ \t]*$", native.stdout or "")}
        if not bins & selected or bins <= selected:
            return

        # A continuation still belongs to its card across intervening comments
        # or blank lines. Keep the complete original bytes of retained cards.
        kept, keep = [], True
        for line in lines:
            card = line.lstrip()
            if card and not card.startswith((b"+", b"*", b"$", b"#")):
                match = bin_card.match(line)
                keep = not match or match[1].lower() in selected
            if keep:
                kept.append(line)
        reduced = Path(place) / "candidate_models.sp"
        temporary = reduced.with_suffix(".tmp")
        temporary.write_bytes(b"".join(kept))
        temporary.replace(reduced)
    except (Stalled, InterruptedError):
        raise  # Native findings and cancellation must never become optimization fallback.
    except OSError:
        # The ordinary view is still available if the optional optimization fails.
        return


def bounded(run, deadline):
    """`run` with every command stopped at `deadline` (time.monotonic()) by coreutils timeout.

    `deadline=None` (no declared budget) returns `run` unchanged: no clock."""
    import time
    from types import SimpleNamespace
    if deadline is None:
        return run

    def call(argv, cwd):
        left = deadline - time.monotonic()
        if left <= 0:
            return SimpleNamespace(returncode=124, stdout="", stderr="the run's wall time had passed")
        return run(["timeout", "-k", "10", f"{max(1, int(left))}", *argv], cwd)
    return call


def candidate_decides(case, result, two_stage):
    """A candidate-numerics result decides only a clear PASS (TWO_STAGE): no retry, and every receiver
    measured, farther than the guard band below its margin, its bump within its bound."""
    if case.get("endpoint_gaps") or result.get("receiver_max_v") is None or not case["receivers"]:
        return False
    if any(item["retry"] for item in result.get("passes", ())):
        return False
    level, bump = result.get("receivers_level_v") or {}, result.get("receivers_v") or {}
    for r in case["receivers"]:
        key = f"{r['inst']}/{r['pin']}"
        if key not in level or key not in bump or r.get("margin_v") is None:
            return False
        if level[key] >= r["margin_v"] - max(2 * two_stage["candidate_error_v"], 0.01 * r["margin_v"]):
            return False
        # The candidate's bump, raised by its own error, must stay within the bound: otherwise tran 2p could
        # contradict the bound, and that net's bound passes in every corner must be re-opened (fail closed).
        if r.get("bound_v") is not None and r["bound_v"] * (1 + 1e-6) < bump[key] + 2 * two_stage["candidate_error_v"]:
            return False
    return True


def _candidate_band(two_stage, margin):
    """The room a cheaper judgement must leave a receiver: the noise model's calibrated fraction of the margin, or for
    the candidate numerics max(2 x candidate_error_v, 1 % of the margin)."""
    if "margin_fraction" in two_stage:
        return two_stage["margin_fraction"] * margin
    return max(2 * two_stage["candidate_error_v"], 0.01 * margin)


def candidate_standard_b_clearance(case, result, two_stage, guards):
    """{receiver: {level_v, guard_v, band_v, clearance_v}} of a candidate-numerics standard B decision that may decide
    (TWO_STAGE "decision_tier"), else None. It may decide only a PASS with every sample complete and no retry;
    clearance_v = margin - (highest sampled level + declared alignment guard + residual of the legal search, if one
    decided), band_v = _candidate_band()."""
    record = result.get("standard_b") or {}
    if record.get("tier") != "decision" or record.get("verdict") != "PASS" or not case["receivers"]:
        return None
    if any(item["retry"] for item in result.get("passes", ())):
        return None
    level = record.get("max_level_v") or {}
    residual = (record.get("legal_search") or {}).get("residual_v") or {}
    out = {}
    for r in case["receivers"]:
        key = f"{r['inst']}/{r['pin']}"
        margin = r.get("margin_v")
        if key not in level or margin is None:
            return None
        guard = _align_guard(guards, margin)
        out[key] = {"level_v": level[key], "guard_v": guard,
                    "band_v": _candidate_band(two_stage, margin),
                    "clearance_v": margin - (level[key] + guard + residual.get(key, 0.0))}
    return out


def candidate_standard_b_decides(case, result, two_stage, guards):
    """A candidate-numerics standard B decision decides only a clear PASS: every receiver's clearance at least its
    candidate band (candidate_standard_b_clearance). A FAIL, NOT_MEASURED, an incomplete or retried sample, or any
    closer case is decided by the REF-B decision tier."""
    clearance = candidate_standard_b_clearance(case, result, two_stage, guards)
    return clearance is not None and all(c["clearance_v"] >= c["band_v"] for c in clearance.values())


def simple_deck_lacks_room(case, result, guards, error_v=0.0):
    """The receivers of a simple-deck PASS whose level leaves less than the declared screen allowance (a_screen) below
    the margin. The simple deck replaces real loads by Liberty capacitances, as the screen does, so it needs the same
    room; without it the full-load deck decides (settle). [] for every other result, without a declaration, and
    without a switching neighbour (the level is then static and the loads do not matter). `error_v`: how much higher other
    numerics may read the level."""
    level = result.get("receivers_level_v") or {}
    pairs = [(f"{r['inst']}/{r['pin']}", r.get("margin_v")) for r in case["receivers"]]
    if (guards is None or not case.get("aggressors") or case.get("endpoint_gaps") or result.get("receiver_max_v") is None
            or any(key not in level or margin is None or level[key] > margin for key, margin in pairs)):
        return []
    return [key for key, margin in pairs if level[key] + error_v + _screen_offset(guards, margin) > margin]


def full_load_case(case, close=()):
    """`case` for its full-load deck, where the simple deck leaves the receivers `close` too little room."""
    return {**case, "endpoint_gaps": {a["net"]: {"reason": "the simple deck leaves less than the declared screen "
                                                 "allowance", "terminals": close} for a in case["aggressors"]}}


def simulated_as(case, result):
    """`case` as the deck of its `result` had it: settle() ran the full-load deck where the simple one lacked room."""
    return full_load_case(case) if "simple_deck_level_v" in result and not case.get("endpoint_gaps") else case


def reference_decides(case, result, base_error_v):
    """An original PASS closer to a receiver's margin than the original numerics' own error, where that
    error exceeds 1 % of the margin, is decided by REF-B (TWO_STAGE, WP5.7)."""
    level = result.get("receivers_level_v") or {}
    if result.get("receiver_max_v") is None:
        return False
    pairs = [(r, level.get(f"{r['inst']}/{r['pin']}")) for r in case["receivers"]]
    if any(v is None or r.get("margin_v") is None or v > r["margin_v"] for r, v in pairs):
        return False
    return any(base_error_v > 0.01 * r["margin_v"] and r["margin_v"] - v < base_error_v for r, v in pairs)


def holds_simulated(result, scenarios, failed):
    """Whether a native record ran the `scenarios` its case has today (victim_hold_scenarios()), in order: all of them, or
    in a record that still `failed` the first ones, where the run stops. With fewer than two the deck has its default
    hold and the record lists none."""
    ran = [(h["static"], list(h["kept"])) for h in result.get("hold_scenarios", ())]
    today = [(plan["static"], list(kept)) for plan, kept in scenarios] if len(scenarios) > 1 else []
    return ran == today or failed and bool(ran) and ran == today[:len(ran)]


def decided_again(case, before, result, two_stage, guards, same_loads):
    """(the finished Tier 2 `result` of `before` as a decision of `case`, "") where its own measured levels decide it
    under the receiver margins of `case` and today's guard bands, else (None, why it must be simulated). `case` and
    `before` are the same circuit; only what a level is compared with differs. The sums are the ones settle() decides
    with. A stored FAIL is taken only while a level is above a margin, never as a PASS: its run stopped at the violation
    and left out what a PASS needs. An unresolved case is always simulated.
    same_loads(guards): the measured screen's receiver loads, chosen by the margin and the guard bands, are today's
    for `before` under the `guards` its screen ran with."""
    margins, old = ({f"{r['inst']}/{r['pin']}": r["margin_v"] for r in c["receivers"]} for c in (case, before))
    if None in margins.values() or None in old.values():
        return None, "a receiver has no margin"
    level = result.get("receivers_level_v") or {}
    above = any(level.get(k, -math.inf) > m for k, m in margins.items())
    errors = (2 * two_stage["candidate_error_v"], two_stage["base_error_v"]) if two_stage else (0.0,)
    simple = result.get("simple_deck_level_v")
    if simple and not case.get("endpoint_gaps"):
        # Today's simple deck must again leave too little room, and pass outside the error of every numerics it can have.
        if (not simple_deck_lacks_room(case, {"receivers_level_v": simple, "receiver_max_v": max(simple.values())}, guards)
                or any(simple[k] + max(0.01 * m, *errors) >= m for k, m in margins.items())):
            return None, "the simple deck may decide it now"
        case, before = simulated_as(case, result), simulated_as(before, result)
    stored = {**before, "pad_aggressors": case.get("pad_aggressors")}
    _decide(stored, result)
    if stored["verdict"] == "FAIL":
        return (result, "") if above else (None, "a stored FAIL is no longer above a margin")
    if stored["verdict"] != "PASS":
        return None, "no decision"
    if result.get("hold_scenarios"):
        records, decided = [], None
        for index, record in enumerate(result["hold_scenarios"]):
            chosen = index == result["hold_scenario_decided"]
            native = {k: v for k, v in result.items() if k != "hold_scenarios"} if chosen else record.get("result")
            if native is None:
                return None, "the levels of a hold scenario are not in the record"
            again, why = decided_again(case, before, native, two_stage, guards, same_loads)
            if again is None:
                return None, why
            records.append(record if chosen else {**record, "result": again})
            decided = again if chosen else decided
        return {**decided, "hold_scenarios": records}, ""
    standard = result.get("standard_b")
    screened = standard is not None and standard["tier"] == "screen"
    if standard is None or guards is None:
        if standard is not None:
            return None, "no declared guard bands"
        if result.get("reason"):
            return None, "no complete native result"
        if above:
            return None, "above the margin"
        if (result.get("alignment") or {}).get("mode") == "timing_window":
            return None, "decided at one alignment of its arrival windows"
        if two_stage and result.get("numerics") == two_stage["candidate"]:
            if not candidate_decides(case, result, two_stage):
                return None, "inside the candidate numerics' band"
        elif two_stage and result.get("numerics") == "original" and reference_decides(
                case, result, two_stage["base_error_v"]):
            return None, "inside the original numerics' band"
        # The candidate numerics run first today, and may read a level of the original or REF-B ones higher.
        first = not two_stage or result.get("numerics") == two_stage["candidate"]
        if simple_deck_lacks_room(case, result, guards, 0.0 if first else max(errors)):
            return None, "the simple deck leaves less than the declared screen allowance"
        return result, ""
    if screened:
        screen = standard["screen"]
        measured = screen.get("measured_screen") or {}
        within = lambda u, band: all(u.get(k) is not None and u[k] * (1 + (band or 0)) * (1 + guards["g_screen"])
                                     + _screen_offset(guards, m) <= m for k, m in margins.items())
        loads = {f"{r['inst']}/{r['pin']}": (measured.get("U_all_v") or {}).get(r["node"]) for r in case["receivers"]}
        # The screen's limit on the driver's own deviation also scales with g_screen.
        ran = standard.get("screen_guards", standard["guards"])  # `guards` decided it last
        if guards["g_screen"] > ran["g_screen"] or not same_loads(standard["guards"]):
            return None, "the screen's own inputs differ"
        if not within(standard["screen_v"], screen.get("split_band")) or not within(loads, measured.get("split_band")):
            return None, "above the screen's limit"
        return {**result, "standard_b": {**standard, "guards": guards, "screen_guards": ran}}, ""
    judged_by = two_stage
    if result.get("numerics") == "noise_model":
        if margins != old:
            return None, "the noise model's receiver loads follow the margins"
        judged_by = {"margin_fraction": standard["model_margin_fraction"]}
    candidate = judged_by is not two_stage or (
        two_stage is not None and result.get("numerics") == two_stage["candidate"])
    if standard.get("legal_search"):
        import glitch_legal_search
        band = lambda m: _candidate_band(judged_by, m) if judged_by else 0.0
        residual, why = glitch_legal_search.holds_again(standard["legal_search"], old, margins, guards, band)
        if residual is None:
            return None, why
        standard = {**standard, "legal_search": {**standard["legal_search"], "residual_v": residual}}
    else:
        # The samples sit where the linear model is worst for the receiver nearest its margin.
        worst = lambda u, limits: max(limits, key=lambda k: u[k] / limits[k])
        if len(margins) > 1 and ("placed_v" not in standard or any(
                worst(u, old) != worst(u, margins) for u in standard["placed_v"])):
            return None, "the samples were not placed for the receiver now nearest its margin"
        if any(standard["max_level_v"][k] + _align_guard(guards, m) > m for k, m in margins.items()):
            return None, "highest sampled level + alignment guard is above the margin"
    result = {**result, "standard_b": {**standard, "guards": guards}}
    if candidate:
        if not candidate_standard_b_decides(case, result, judged_by, guards):
            return None, "inside the candidate numerics' band"
        result["standard_b"]["candidate"] = candidate_standard_b_clearance(case, result, judged_by, guards)
    return result, ""


def settle(pending, *, cell_sources, tech_dir, power, ground, folder, run, seconds, workers,
           two_stage=None, on_settled=None, prepared_views=None, collect_records=None,
           batch_candidates=False, judgement_shadow=None, near_step_error_fraction=None, shadow_run=None,
           shadow_folder=None, holding_chords=None, legal_journal=None, large_combined_solver="sparse"):
    """Tier 2 over (case, (key, spef, libs, slews)) pairs: decks on the corner's own cell
    views, `workers` side by side; every victim's decks (all-aligned, window linear, window)
    are stopped `seconds` after that victim starts (its own budget, never a shared deadline).
    Only the parsed result survives a victim's scratch directory.
    `two_stage` (a TWO_STAGE entry) first runs the candidate numerics; each simulated case records
    in `numerics` which setting decided it. With the owner's declared guard bands (declared_guards),
    a distributed multi-aggressor case takes standard B (screen tier, then decision tier);
    `holding_chords` {id(spef): holding_chords(corner cases)} holds its quiet aggressors; `legal_journal` is the
    directory where the search of its legal alignments keeps and finds its finished decks (glitch_legal_search)."""
    import threading
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if large_combined_solver not in ("sparse", "klu"):
        raise ValueError("unknown large combined screen solver")
    solver_options = {"large_combined_solver": large_combined_solver} if large_combined_solver != "sparse" else {}
    unbounded_run = run
    guards = declared_guards()
    views, lock, numbers = {}, threading.Lock(), itertools.count()
    candidate_spefs = {}
    if two_stage and prepared_views is None and Path(tech_dir).parent.parent.name == "sky130A":
        for _, (key, spef, _, _) in pending:
            candidate_spefs.setdefault(key, {})[id(spef)] = spef

    def view(key, libs):
        if prepared_views is not None:
            return prepared_views[key]
        with lock:
            if key not in views:
                place = folder / f"views_{len(views)}"
                try:
                    views[key] = (place, *spice_views(libs, cell_sources, tech_dir, power, ground, place))
                except Exception as exc:
                    views[key] = (None, repr(exc))
                else:
                    if key in candidate_spefs:
                        prepare_candidate_models(*views[key], candidate_spefs[key].values(),
                                                 libs, power, ground, unbounded_run)
            return views[key]

    def simulate(case, context, submit_idle=None):
        return settled(case, lambda: simulate_all(case, context, submit_idle),
                       _start_hidden(case, context[2], power, ground))

    def simulate_all(case, context, submit_idle):
        number = next(numbers)
        with TemporaryDirectory(prefix=".tier2-", dir=folder) as scratch:
            return simulate_deck(case, context, number, Path(scratch) / f"deck_{number:04d}", submit_idle)

    def simulate_deck(case, context, number, deck_dir, submit_idle):
        key, spef, libs, slews = context
        began = time.monotonic()
        found = view(key, libs)
        view_seconds = time.monotonic() - began
        if found[0] is None:
            return {"error": found[1]}
        place, cells_path, models_path, ports = found
        gap = deck_gap(case, spef, libs, ports)
        if gap:
            return {"error": gap, "reason": "no_deck"}
        scenarios = victim_hold_scenarios(case, spef, libs, ports)
        deadline = None if seconds is None else time.monotonic() + seconds

        def simulate_scenario(index, variant):
            directory = deck_dir / f"hold_scenario_{index}" if index else deck_dir
            measure = lambda: run_scenario(variant, context, number, directory, submit_idle, deadline,
                                           found, view_seconds if index == 0 else 0.0, index == 0)
            # On the later edges a hold that has still not settled is one missing hold; the others still count.
            result = settled(variant, measure) if case.get("settling_s") else measure()
            return {**result, "pads_marked": True} if pad_circuit_given_up(result) else result

        if len(scenarios) < 2:
            result = simulate_scenario(0, case)
        else:
            result = worst_hold_scenario(case, scenarios, simulate_scenario)
        copies = _output_copies(case, spef, libs)
        if copies:
            result["pessimistic_output_copies"] = copies
        close = simple_deck_lacks_room(case, result, guards)
        if not close:
            return result
        return {**simulate_deck(full_load_case(case, close), context, number, deck_dir / "full_load", submit_idle),
                "simple_deck_level_v": result["receivers_level_v"]}

    def run_scenario(*args):
        """The verdict of one scenario. A case the shared screen clears only narrowly is decided by its transistor
        decks; where those measure no level at all the ngspice screen is asked, as it was before the shared one."""
        ask_screen = []
        try:
            result = decide_scenario(*args, ask_screen)
        except NotSettled:  # raised on a level a deck did measure
            raise
        except Exception:
            cleared = ask_screen and ask_screen[0]()
            if not cleared:
                raise
            return cleared
        if ask_screen and result.get("receiver_max_v") is None and not result.get("standard_b"):
            return ask_screen[0]() or result
        return result

    def decide_scenario(case, context, number, deck_dir, submit_idle, deadline, found, view_seconds, shadow_enabled,
                        ask_screen):
        key, spef, libs, slews = context
        place, cells_path, models_path, ports = found
        execute = bounded(unbounded_run, deadline)
        timing = {"spice_views": view_seconds, "deck_generation": 0.0, "ngspice": 0.0, "waveform_read": 0.0}

        def run(argv, cwd, account=timing):
            began = time.monotonic()
            try:
                return execute(argv, cwd)
            finally:
                account["ngspice"] += time.monotonic() - began
        place_w = deck_dir / "window"
        # The corner's reduced model file keeps the MOS bins ngspice binds to its cells (prepare_candidate_models): the
        # same circuit in every numerics, a fraction of the parse. Where one deck does not complete on it, that case
        # runs on the corner's full model file, as the candidate numerics always did.
        reduced_models = Path(place) / "candidate_models.sp"
        has_reduced_models = reduced_models.is_file()
        deck_models = reduced_models if has_reduced_models else models_path

        def replay(directory, run, offsets, shifts, timing=None, start_delay=0.0, numerics=None,
                   model_path=models_path, **pads):
            return simulate_case(case, spef, libs, cells_path, model_path, power, ground, ports,
                                 directory, run, place, slews, offsets=offsets, shifts=shifts, timing=timing,
                                 start_delay=start_delay, numerics=numerics, **pads)

        def record_shadow(*args, **options):
            if not shadow_enabled:
                return
            # A shadow diagnostic never changes the row: any failure inside it is the shadow's NOT_MEASURED.
            try:
                shadow_diagnostics(*args, **options)
            except Exception as exc:
                case["alignment_shadow"] = {"status": "NOT_MEASURED", "reason": f"shadow error: {exc!r}"}
                judgement_shadow.pop(id(case), None)

        def shadow_diagnostics(aligned, result, stepped, numerics=None, model_path=models_path,
                               reference_levels=None):
            import glitch_judgement_shadow as shadow

            diagnostic = (Path(shadow_folder) / f"deck_{number:04d}" if shadow_folder is not None
                          else folder / deck_dir.name / "judgement_shadow")
            replay_numbers = itertools.count()
            execute_shadow = shadow_run or unbounded_run

            def judged(directory, instrument, offsets, shifts, start_delay=0.0):
                # The same D4 rule as the native decision: the candidate numerics decide only a clear PASS
                # outside the guard band, the original transient decides the rest, and REF-B decides an
                # original PASS within the original numerics' own error of the margin.
                def stage(name, **options):
                    return replay(directory / name, instrument(execute_shadow), offsets, shifts,
                                  start_delay=start_delay, **options)
                if numerics is not None:
                    trial = stage("candidate", numerics=numerics, model_path=model_path)
                    if candidate_decides(case, trial, two_stage):
                        return {**trial, "shadow_numerics": "candidate"}
                if precision is not None:
                    return {**stage("reference", numerics=precision), "shadow_numerics": "reference"}
                original = stage("original")
                if two_stage and reference_decides(case, original, two_stage["base_error_v"]):
                    return {**stage("reference", numerics={"tmax": "2p", "options": REFERENCE_OPTIONS}),
                            "shadow_numerics": "reference"}
                return {**original, "shadow_numerics": "original"}

            # The replay line is lowered by the error of the numerics that measured the levels, where the
            # native judgement re-decides there: the candidate guard band (candidate_decides), or on the
            # original path base_error_v where it exceeds 1 % of the margin (reference_decides -> REF-B).
            if numerics is not None:
                band = lambda margin: max(2 * two_stage["candidate_error_v"], 0.01 * margin)
            elif two_stage:
                band = lambda margin: (two_stage["base_error_v"]
                                       if two_stage["base_error_v"] > 0.01 * margin else 0.0)
            else:
                band = None
            case["alignment_shadow"] = shadow.alignment(
                case, aligned, spef, slews,
                lambda period: shadow.linear_waveforms(case, spef, diagnostic / "linear", execute_shadow, period),
                lambda offsets, shifts: judged(diagnostic / f"receiver_{next(replay_numbers)}",
                                               lambda run: run, offsets, shifts),
                trigger_band=band, reference_levels=reference_levels)
            if stepped and numerics is None:
                native_alignment = result.get("alignment") or {}
                offsets = native_alignment["offsets_s"] if native_alignment.get("mode") == "timing_window" else None
                case["near_step_numerics_shadow"] = shadow.near_step_numerics(
                    case, result, stepped, near_step_error_fraction,
                    lambda: replay(diagnostic / "ref_b", shadow.ref_b_runner(execute_shadow),
                                   offsets, result["shifts"]))
            if aligned.get("receiver_max_v") is not None:
                def replay_shadow(offsets, instrument, start_delay=0.0):
                    return judged(diagnostic / f"replay_{next(replay_numbers)}", instrument,
                                  offsets, aligned["shifts"], start_delay=start_delay)

                judgement_shadow[id(case)] = replay_shadow

        spent, earlier = [], []  # earlier: this scenario's finished legal searches, candidate numerics first
        distributed = bool(case.get("endpoint_gaps"))
        io_pads = io_pad_aggressors(case, spef, libs, power, ground)
        precision = {"tmax": "2p", "options": REFERENCE_OPTIONS} if distributed else None
        reach = HOLD_DEVIATION * core_supply(libs)
        screen, screen_responses = None, []
        if guards is not None and distributed and len(case["aggressors"]) > 1:
            chords = (holding_chords or {}).get(id(spef), {})

            def screen_pass(screen):
                return {"standard_b": {"tier": "screen", "verdict": "PASS", "guards": guards,
                                       "screen_v": {f"{r['inst']}/{r['pin']}": screen_value(screen, r["node"])
                                                    for r in case["receivers"]},
                                       "screen": {k: v for k, v in screen.items() if k not in ("U_all_v", "U_win_v")},
                                       "decks": 0},
                        "passes": [], "stage_seconds": timing}

            def ngspice_screen():
                if any(search["violation"] for search in earlier):
                    return None
                native, cleared = screen_tier(case, spef, libs, ports, chords, deck_dir / "near_limit_screen", run,
                                              slews, timing, guards, reach, **solver_options)
                return screen_pass(native) if cleared else None

            screen, cleared = shared_screen_tier(
                case, spef, libs, ports, chords, deck_dir / "screen", run, slews,
                timing, guards, reach, screen_responses, **solver_options)
            # The linear network cannot establish a state-table driver's initial level.
            cell = _cell(libs, case["driver"])[1] if case.get("driver") else None
            preload = cell and cell.get("state", {}).get("_unsupported") == "statetable"
            if cleared and not preload:
                return screen_pass(screen)
            if screen.get("near_limit") and not preload:
                ask_screen.append(ngspice_screen)
        if two_stage and not distributed:
            def candidate(model_path, candidate_run=run):
                return simulate_case(case, spef, libs, cells_path, model_path, power, ground, ports,
                                     deck_dir / "candidate", candidate_run, place, slews,
                                     timing=timing, numerics=two_stage)

            candidate_models = deck_models
            if (batch_candidates and seconds is None
                    and (has_reduced_models or Path(tech_dir).parent.parent.name == "gf180mcuD")):
                with _CandidateBatch(execute) as batch:
                    def run_batch(argv, cwd):
                        began = time.monotonic()
                        try:
                            return batch(argv, cwd)
                        finally:
                            timing["ngspice"] += time.monotonic() - began

                    trial = candidate(candidate_models, run_batch)
                if trial.get("error") or any(attempt["retry"] for attempt in trial.get("passes", ())):
                    trial = candidate(candidate_models)
            else:
                trial = candidate(candidate_models)
            if has_reduced_models and (trial.get("error") or any(
                    attempt["retry"] for attempt in trial.get("passes", ()))):
                candidate_models = models_path
                trial = candidate(candidate_models)
            spent = [{**item, "attempt": "candidate_" + item["attempt"]} for item in trial.get("passes", ())]
            if candidate_decides(case, trial, two_stage):
                if judgement_shadow is not None:
                    record_shadow(trial, trial, (), numerics=two_stage, model_path=candidate_models)
                return {**trial, "passes": spent, "numerics": two_stage["candidate"], "stage_seconds": timing}
        def one_pad_model(numerics, root, retry=True):
            """aligned_and_decision() with every sample on the same model of the switching pads. A shift between edges
            contains the pad's own delay, so samples on the circuit and on the near step cannot share theirs: once a
            circuit does not complete, all samples run again on the step, with shifts of their own."""
            try:
                return aligned_and_decision(numerics, root, retry)
            except PadCircuitIncomplete as incomplete:
                aligned, result, stepped, models = aligned_and_decision(numerics, root / "pad_step", retry,
                                                                        incomplete.pads)
                return aligned, {**result, "passes": [*incomplete.result.get("passes", ()), *result.get("passes", ())],
                                 "aggressor_model": {"model": PAD_STEP, "nets": sorted(incomplete.pads),
                                                     "transistor_deck": str(incomplete)}}, stepped, models

        def aligned_and_decision(numerics, root, retry=True, pads=frozenset()):
            """The all-aligned deck, the window stage and standard B's decision tier, all under `numerics`, in
            `root`: (aligned, result, stepped, the model file the decks used). Each call starts from the corner's
            reduced model file, so a candidate deck that needs the full file never moves the REF-B decks to it.
            Without `retry` an incomplete deck is neither retried with convergence aids nor with the full model file.
            `pads` are near steps in every deck; without them an incomplete pad circuit raises PadCircuitIncomplete."""
            models = deck_models
            pad_model = {"near_step": pads} if pads else {"one_pad_model": True} if io_pads else {}
            if not retry:
                numerics = {**numerics, "no_retry": True}
            place_w = root / "window"
            def side_by_side(decks=1):
                return submit_idle.threads(decks) if submit_idle else nullcontext(1)

            def original_aligned():
                with side_by_side() as threads:
                    return simulate_case(case, spef, libs, cells_path, models, power, ground, ports,
                                         root, _threaded_run(run, threads), place, slews, timing=timing,
                                         numerics=numerics, **pad_model,
                                         **({"stop_probe": True} if distributed
                                            and len(case["aggressors"]) > 1 else {}))
            full_models = retry and has_reduced_models and models != models_path
            try:
                aligned = original_aligned()
            except PadCircuitIncomplete:
                if not full_models:
                    raise
                aligned = {"error": "pad circuit incomplete on the reduced model file"}
            if full_models and aligned.get("error"):
                models = models_path
                aligned = original_aligned()
            stepped = stepped_aggressors(case, spef, libs, ports)
            if pads:
                stepped = {*stepped, *pads}

            # A simplified pad load can converge even when the full deck needs a retry.
            # Overlap the independent full decks instead, using only idle shard workers.
            scheduled = []

            def start_offset(offsets, shifts, name, threads=1):
                from functools import partial
                extra = dict(deck_generation=0.0, ngspice=0.0, waveform_read=0.0)
                future = submit_idle(partial(replay, root / name, _threaded_run(partial(run, account=extra), threads),
                                             offsets, shifts, extra, numerics=numerics, model_path=models,
                                             **pad_model))
                if future is not None:
                    scheduled.append((offsets, future, extra))
                return future

            def window(offsets, shifts):
                if (submit_idle and shifts is not None and screen and not screen.get("error")
                        and screen.get("io_sink_nets")):
                    for name, plan in _linear_offsets(screen, offsets):
                        if start_offset(plan, shifts, name) is None:
                            break
                with side_by_side() as threads:
                    return replay(place_w, _threaded_run(run, threads), offsets, shifts, timing, numerics=numerics,
                                  model_path=models, **pad_model)

            def final(offsets, shifts, threads=None):
                for plan, future, _ in scheduled:
                    if plan == offsets:
                        return future.result()
                with nullcontext(threads) if threads else side_by_side() as threads:
                    return replay(place_w, _threaded_run(run, threads), offsets, shifts, timing, numerics=numerics,
                                  model_path=models, **pad_model)

            def pair(first, last, shifts):
                with side_by_side(2) as threads:
                    future = start_offset(first, shifts, "window_all", threads)
                    if future is None:
                        return None
                    try:
                        last_result = final(last, shifts, threads)
                    finally:
                        # If both raise, the first sample determines the fallback, as in serial execution.
                        first_result = future.result()
                    return first_result, last_result

            def search(legal, shifts, samples):
                """glitch_legal_search on this tier's own decks, idle shard workers taking what they can."""
                from concurrent.futures import wait
                import glitch_legal_search as legal_search
                spans, why = legal_search.box(case, spef, slews)
                responses, linear = screen_responses, screen
                if spans is not None and not responses:  # the one-deck screen is this very deck: run it once
                    linear = full_network_screen(case, spef, libs, ports, (holding_chords or {}).get(id(spef), {}),
                                                 root / "legal_screen", run, slews, timing, responses=responses,
                                                 **solver_options)
                    why = linear.get("error")
                if why:
                    return {"verdict": "NOT_MEASURED", "why": why, "retried": 0, "violation": False}
                numbers, added = itertools.count(), threading.Lock()
                batch = []  # ngspice threads per deck of the calls each() is running
                largest = [None]  # peak memory of this search's own decks: a screen can take twenty times as much
                root.mkdir(parents=True, exist_ok=True)

                def legal_deck(offsets, shifts):
                    extra = dict(deck_generation=0.0, ngspice=0.0, waveform_read=0.0)

                    def measured(argv, cwd):
                        process = run(argv, cwd, account=extra)
                        if peak := getattr(process, "peak_rss_bytes", None):
                            with added:
                                largest[0] = max(peak, largest[0] or 0)
                        return process
                    with (TemporaryDirectory(prefix=f"legal_{next(numbers):04d}_", dir=root) as place,
                          nullcontext(batch[0]) if batch else side_by_side() as threads):
                        result = replay(Path(place), _threaded_run(measured, threads), offsets, shifts,
                                        extra, numerics=numerics, model_path=models, **pad_model)
                    with added:
                        for key, elapsed in extra.items():
                            timing[key] += elapsed
                    return result

                def each(calls):
                    if not calls:
                        return []
                    with side_by_side(len(calls)) as threads:
                        batch[:] = [threads]
                        try:
                            return run_each(calls)
                        finally:
                            batch.clear()

                def run_each(calls):
                    waiting, results = list(enumerate(calls)), {}
                    futures = {}
                    try:
                        while waiting:
                            while submit_idle and len(waiting) > 1:
                                future = submit_idle(waiting[-1][1], largest[0])
                                if future is None:
                                    break
                                futures[waiting.pop()[0]] = future
                            index, call = waiting.pop(0)
                            results[index] = call()
                    finally:
                        wait(futures.values())  # no deck outlives its scratch directory
                    # Idle workers took calls from the back. Raise errors in the original search order.
                    for index in sorted(futures):
                        results[index] = futures[index].result()
                    return [results[index] for index in range(len(calls))]

                begin, left_out = legal_search.starts(case, spef, *spans, responses[0], guards,
                                                      may_clear=not linear.get("io_sink_nets"))
                begin += [start for found in earlier for start in found["best"]]
                journal = (legal_search.Journal(Path(legal_journal), case, libs, numerics, f"{number:04d}", (
                    PAD_STEP if pads else "circuit") if io_pads else None)
                           if legal_journal is not None and "noise_model" not in (numerics or {}) else None)
                judged_by = numerics if "noise_model" in (numerics or {}) else two_stage
                band = (lambda margin: _candidate_band(judged_by, margin)) if judged_by else None
                found = legal_search.decide(case, *spans, begin, legal_deck, shifts, legal, guards, samples, journal,
                                            each, band, lambda start, targets: legal_search.droops(
                                                start, targets, responses[0], case["receivers"],
                                                case.get("pad_sink_nets", ())))
                earlier.append({"best": found.pop("best"), "violation": found["violation"]})
                return {**found, "clock_uncertainty_s": slews["_clock_uncertainty_s"], "peaks_left_out": left_out}

            try:
                result = window_resolve(case, aligned, window, spef, slews, waveforms=lambda period: linear_waveforms(
                                            case, spef, place_w, run, period, timing=timing),
                                        reach=HOLD_DEVIATION * core_supply(libs),
                                        stage_seconds=timing, stepped=stepped)
                if screen is not None and not screen.get("error") and result.get("reason") == "distributed_window_unresolved":
                    result = standard_b_decision(case, aligned, result, final, spef, slews, screen, guards,
                                                 simulate_pair=pair if submit_idle and not scheduled else None,
                                                 search=search, must_search=bool(earlier),
                                                 band=(lambda margin: _candidate_band(numerics, margin))
                                                 if "noise_model" in (numerics or {}) else None)
            finally:
                if scheduled:
                    # A legal centre violation decides immediately. Drain unused work before
                    # scratch cleanup without substituting it for that native failure.
                    from concurrent.futures import wait
                    wait([future for _, future, _ in scheduled])
                    for _, _, extra in scheduled:
                        for key, elapsed in extra.items():
                            timing[key] += elapsed
            return aligned, result, stepped, models

        if distributed and screen is not None and not screen.get("error") and not io_pads \
                and not screen.get("io_sink_nets") and case.get("driver"):
            # The cell noise model first: like the candidate numerics below it decides only a standard B PASS, one that
            # clears every margin by the alignment guard plus the model's calibrated error. Everything else, and every
            # position it cannot describe, is decided by the transistor decks as before.
            import glitch_noise_model
            fraction = glitch_noise_model.MARGIN_FRACTION.get(Path(tech_dir).parent.parent.name)
            if fraction is not None:
                model = {"noise_model": glitch_noise_model.Model(), "margin_fraction": fraction}
                try:
                    _, trial, _, _ = aligned_and_decision(model, deck_dir / "noise_model", retry=False)
                    if not candidate_standard_b_decides(case, trial, model, guards):
                        trial = None
                except NotSettled:
                    raise
                except Exception:  # the decks below measure what the model could not
                    trial = None
                if trial is not None:
                    disclosed = {**trial["standard_b"], "decided_by": "noise_model", "decks": 0,
                                 "model_margin_fraction": fraction,
                                 "candidate": candidate_standard_b_clearance(case, trial, model, guards)}
                    return {**trial, "standard_b": disclosed, "numerics": "noise_model", "stage_seconds": timing,
                            "passes": [{**item, "attempt": "noise_model_" + item["attempt"]}
                                       for item in trial.get("passes", ())]}
                earlier.clear()  # its alignments and violations are no measurement
        if distributed and two_stage and two_stage.get("decision_tier") and screen is not None \
                and not screen.get("error"):
            # The candidate numerics first (TWO_STAGE "decision_tier"): they decide only a standard B PASS that clears
            # every margin by the alignment guard plus the candidate band; everything else is decided by the unchanged
            # REF-B decision tier below, as before.
            trial_aligned, trial, trial_stepped, trial_models = one_pad_model(two_stage, deck_dir / "candidate",
                                                                              retry=False)
            if trial.get("aggressor_model"):
                earlier.clear()  # a violation on the step is none: the REF-B decks start on the circuit
            spent = [{**item, "attempt": "candidate_" + item["attempt"]} for item in trial.get("passes", ())]
            if candidate_standard_b_decides(case, trial, two_stage, guards):
                if judgement_shadow is not None:
                    record_shadow(trial_aligned, trial, trial_stepped, numerics=two_stage, model_path=trial_models)
                disclosed = {**trial["standard_b"], "decided_by": two_stage["candidate"],
                             "candidate": candidate_standard_b_clearance(case, trial, two_stage, guards)}
                return {**trial, "standard_b": disclosed, "passes": spent, "numerics": two_stage["candidate"],
                        "stage_seconds": timing}
        aligned, result, stepped, deck_models = one_pad_model(precision, deck_dir)
        if any(found["violation"] for found in earlier) and (result.get("standard_b") or {}).get("verdict") == "PASS":
            result = {**result, "reason": "distributed_guard_band",
                      "error": "a legal alignment above a margin under one numerics is not above it under the other",
                      "standard_b": {**result["standard_b"], "verdict": "NOT_MEASURED"}}
        if distributed or not two_stage:
            if judgement_shadow is not None:
                record_shadow(aligned, result, stepped)
            if distributed:
                result = {**result, "numerics": "REF-B",
                          "passes": [{**item, "attempt": "reference_" + item["attempt"]}
                                     for item in result.get("passes", ())],
                          **({"candidate_passes": spent} if spent else {})}
            return {**result, "stage_seconds": timing}
        passes = [*spent, *result.get("passes", ())]
        if not reference_decides(case, result, two_stage["base_error_v"]):
            if judgement_shadow is not None:
                record_shadow(aligned, result, stepped)
            return {**result, "passes": passes, "numerics": "original", "stage_seconds": timing}
        offsets = (result.get("alignment") or {}).get("offsets_s") if (
            result.get("alignment") or {}).get("mode") == "timing_window" else None
        reference = simulate_case(case, spef, libs, cells_path, deck_models, power, ground, ports,
                                  deck_dir / "reference", run, place, slews,
                                  offsets=offsets, shifts=result.get("shifts"), timing=timing,
                                  numerics={"tmax": "2p", "options": REFERENCE_OPTIONS},
                                  **({"near_step": frozenset(result["aggressor_model"]["nets"])}
                                     if result.get("aggressor_model") else {}))
        passes += [{**item, "attempt": "reference_" + item["attempt"]} for item in reference.get("passes", ())]
        decided = {**result, **reference} if reference.get("receiver_max_v") is not None else reference
        if judgement_shadow is not None:
            # The shadow starts from the levels the native judgement decided with: REF-B's, never lower.
            record_shadow(aligned, result, stepped, reference_levels=reference.get("receivers_level_v") or {})
        return {**decided, "passes": passes, "numerics": "REF-B", "stage_seconds": timing,
                "original_receivers_level_v": result.get("receivers_level_v")}

    share = workers > 1 and seconds is None
    if collect_records is not None:
        return collect_records(simulation_records(pending, simulate, workers, share_pool=share))
    return resolve(pending, seconds, simulate, workers, on_settled=on_settled, share_pool=share)


def characterizer(libs, cell_sources, tech_dir, power, ground, directory, run, workers=1):
    """The `characterization` callable of analyze_corner for one library corner: `workers` decks side by
    side over all cell types; a cell with a failed deck keeps its nets on the library values."""
    from concurrent.futures import ThreadPoolExecutor
    decks = threading.Semaphore(max(1, workers))

    def limited(argv, cwd):
        with decks:
            return run(argv, cwd)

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
                    power, ground, Path(directory) / "dc" / re.sub(r"[^\w]", "_", cell_name), limited, directory,
                    workers=workers)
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
              count=10, extra=(), slews=None, workers=1, seconds=SIMULATION_SECONDS, sharded=False):
    """Spot check of the bound where it passed victims: ngspice decks of the PDK cells and the
    SPEF RC, `workers` side by side, stopped at `seconds`; at every receiver the RC bound must
    be at least the simulated bump. Any deck that contradicts it is reported, and the row then
    cannot pass on bounds."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    directory = Path(directory)
    run = bounded(run, None if seconds is None else time.monotonic() + seconds)
    cells_path, models_path, ports = spice_views(libs, cell_sources, tech_dir, power, ground, directory)
    # SPEF and Liberty select the same victims with or without sharding.
    # A missing subcircuit leaves its sample unmeasured, never replaced.
    samples = choose_samples(cases, spef, libs, count)
    chosen = {id(c) for c, _ in samples}
    for net in extra:
        for case in cases:
            if case["net"] == net and id(case) not in chosen and simulatable(case, spef, libs, ports):
                samples.append((case, "requested"))
                chosen.add(id(case))

    def deck(indexed):
        index, (case, _) = indexed
        gap = deck_gap(case, spef, libs, ports)
        if gap:
            return {"error": gap}
        # instance() wires only exact SPICE formals. A missing plan input can
        # leave the wire measurable even when the driver holds the wrong state.
        driver = spef["nets"][case["net"]]["driver"]
        if not sharded and not driver.get("declared_ohm"):
            _, cell = _cell(libs, driver["cell"])
            plan, _ = _victim_plan(cell, driver, case["state"] == "low", _ties_of(spef, libs, driver),
                                   case.get("holding_vectors"))
            inputs = plan.get("static") or plan.get("before") or {}
            pins = [driver["pin"], *inputs]
            if plan.get("clock"):
                pins.append(plan["clock"][0])
            for pin in pins:
                if pin not in ports[driver["cell"].lower()]:
                    return {"error": f"victim driver {driver['cell']}/{pin} has no transistor pin model"}
        edge = {"aggressor_rising": case["state"] == "low"} if not sharded and case["aggressors"] else {}
        if edge:
            stepped = stepped_aggressors(case, spef, libs, ports)
            for agg in case["aggressors"]:
                if agg["net"] in stepped:
                    continue
                # A floating side input can still give the requested output edge.
                # Only require inputs used by this output, not unrelated cell pins.
                adrv = _switching(spef["nets"][agg["net"]]["driver"])
                _, cell = _cell(libs, adrv["cell"])
                function = cell["pins"][adrv["pin"]]["function"]
                formals = ports[adrv["cell"].lower()]
                for pin, attrs in cell["pins"].items():
                    if (pin not in formals and pin != adrv["pin"] and attrs["direction"] in ("input", "inout")
                            and _names_pin(function, pin)):
                        return {"error": f"aggressor driver {adrv['cell']}/{pin} has no transistor pin model"}
        return settled(case, lambda: simulate_case(case, spef, libs, cells_path, models_path, power, ground, ports,
                                                   directory / f"deck_{index:02d}", run, directory, slews, **edge),
                       _start_hidden(case, libs, power, ground))
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(deck, enumerate(samples)))
    rows = []
    for (case, reason), result in zip(samples, results):
        row = {"net": case["net"], "state": case["state"], "reason": reason, "driver": case["driver"],
               "aggressors": len(case["aggressors"]), "estimate_v": case["peak_v"], "bound_v": case["bound_v"],
               "holding_ohm": case["holding_ohm"], "wire_ohm": case["wire_ohm"], **result}
        if result.get("receivers_v") is not None:
            pairs = [(r["bound_v"], result["receivers_v"].get(f"{r['inst']}/{r['pin']}")) for r in case["receivers"]]
            row["bounds"] = all(b is not None and v is not None and b * (1 + 1e-6) >= v for b, v in pairs)
            ratios = [b / v for b, v in pairs if b is not None and v]
            row["bound_over_simulated"] = min(ratios) if ratios else None
        rows.append(row)
    done = [r for r in rows if "bounds" in r]
    return {"decks": len(rows), "simulated": len(done), "not_measured": len(rows) - len(done),
            "bound_violations": sum(not r["bounds"] for r in done),
            "min_ratio": min((r["bound_over_simulated"] for r in done if r["bound_over_simulated"] is not None),
                             default=None),
            "max_ratio": max((r["bound_over_simulated"] for r in done if r["bound_over_simulated"] is not None),
                             default=None),
            "rows": rows}


def subprocess_runner(argv, cwd):
    import subprocess
    return subprocess.run([str(a) for a in argv], cwd=str(cwd), capture_output=True, text=True)


def row_verdict(corners, correlation=None, extra_unresolved=None):
    """The check's value, in this order: any confirmed core FAIL gives the failure count; else
    any unresolved core case (or core net, or a spot check that contradicts the bound) leaves
    the value absent (NOT_MEASURED) with counts by reason; else, with every core case
    resolved, 0. Returns (count or None, {reason: count})."""
    failing = sum(c["violations"] for c in corners)
    reasons = dict(extra_unresolved or {})
    for corner in corners:
        for reason, number in corner.get("unresolved_by_reason", {}).items():
            reasons[reason] = reasons.get(reason, 0) + number
        annotation = corner.get("annotation") or {}
        if annotation.get("checked") is False and annotation.get("reason", "").startswith("OpenSTA"):
            reasons["annotation_unchecked"] = reasons.get("annotation_unchecked", 0) + 1
        if annotation.get("unannotated_core_drivers"):
            reasons["unannotated"] = reasons.get("unannotated", 0) + annotation["unannotated_core_drivers"]
        contradicted = sum(1 for c in corner.get("bound_exceeded_list", []))
        if contradicted:
            reasons["bound_contradicted"] = reasons.get("bound_contradicted", 0) + contradicted
    if correlation and correlation.get("bound_violations"):
        reasons["bound_contradicted"] = reasons.get("bound_contradicted", 0) + correlation["bound_violations"]
    if correlation and correlation.get("not_measured"):
        reasons["spot_check_incomplete"] = reasons.get("spot_check_incomplete", 0) + correlation["not_measured"]
    if not any(c["judged"] for c in corners):
        reasons["no_core_cases"] = 1
    if failing:
        return failing, reasons
    return (None if reasons else 0), reasons


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spef", required=True)
    parser.add_argument("--lib", action="append", required=True)
    parser.add_argument("--pad-lib", action="append", default=[],
                        help="an IO pad library: its cells are pad cells (the nets they receive are observed)")
    parser.add_argument("--design-margin", type=float, help="the design's stated receiver noise margin (V)")
    parser.add_argument("--cell-spice", action="append", default=[])
    parser.add_argument("--tech-dir")
    parser.add_argument("--power", default="VDD")
    parser.add_argument("--ground", default="VSS")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--extra-net", action="append", default=[])
    parser.add_argument("--seconds", type=float, default=SIMULATION_SECONDS)
    parser.add_argument("--workers", type=int)
    parser.add_argument("--netlist")
    parser.add_argument("--sdc")
    parser.add_argument("--top")
    parser.add_argument("--pdk-margins", action="store_true",
                        help="receiver margins / holding resistance from the PDK cells (convention)")
    parser.add_argument("--judgement-shadow", action="store_true",
                        help="record next-baseline diagnostics without changing the verdict")
    parser.add_argument("--shadow-near-step-base-error-fraction", type=float,
                        help="measured BASE/REF-B maximum relative error for the input PDK")
    parser.add_argument("--large-combined-screen-solver", choices=("sparse", "klu"), default="sparse",
                        help="explicit large combined linear screen backend (default: original solver; KLU is opt-in, not a speed guarantee)")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if args.shadow_near_step_base_error_fraction is not None and not args.judgement_shadow:
        parser.error("--shadow-near-step-base-error-fraction requires --judgement-shadow")
    if args.workers is None:
        from flow_native_adapters import container_cpus
        args.workers = container_cpus(thread_budget=False)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    paths = [*args.lib, *[p for p in args.pad_lib if p not in args.lib]]
    libs = [read_liberty(path) for path in paths]
    pads = frozenset(name for lib in libs if lib["path"] in set(map(str, args.pad_lib)) for name in lib["cells"])
    design = {"low": args.design_margin, "high": args.design_margin} if args.design_margin is not None else None
    slews = (sta_slews(paths, args.netlist, args.sdc, args.spef, args.top, libs[0]["time_s"],
                       subprocess_runner, out) if args.netlist and args.top else None)
    characterization = (characterizer(libs, args.cell_spice, args.tech_dir, args.power, args.ground,
                                      out / "pdk_dc", subprocess_runner, args.workers)
                        if args.pdk_margins and args.cell_spice and args.tech_dir else None)
    spef, cases, result = analyze_corner(args.spef, libs, subprocess_runner, out, characterization, slews,
                                         pads=pads, design=design, workers=args.workers)
    shadow_replays = {} if args.judgement_shadow else None
    pending = [(c, ("corner", spef, libs, slews)) for c in cases if c.get("reason") == "pending"]
    if pending and args.cell_spice and args.tech_dir:
        first = result
        tier2 = settle(pending, cell_sources=args.cell_spice, tech_dir=args.tech_dir, power=args.power,
                       ground=args.ground, folder=out / "tier2", run=subprocess_runner,
                       seconds=args.seconds, workers=args.workers, judgement_shadow=shadow_replays,
                       near_step_error_fraction=args.shadow_near_step_base_error_fraction,
                       holding_chords={id(spef): holding_chords(cases)},
                       large_combined_solver=args.large_combined_screen_solver)
        result = {**summary(cases, core_supply(libs)), "tier2": tier2}
        for key in ("characterization", "aggressor_edges", "annotation", "non_receiver_loads",
                           "zero_couplings", "linear"):
            if key in first:
                result[key] = first[key]
    result["bound_exceeded_list"] = [{**_brief(c), "bound_exceeded": c.get("bound_exceeded_detail")}
                                     for c in cases if c.get("bound_exceeded")]
    report = {"assumptions": ASSUMPTIONS, "spef": args.spef, "libraries": paths, **result}
    if args.cell_spice and args.tech_dir:
        report["spice_correlation"] = correlate(spef, cases, libs, args.cell_spice, args.tech_dir,
                                                args.power, args.ground, out / "spice", subprocess_runner,
                                                count=args.samples, extra=args.extra_net, slews=slews,
                                                workers=args.workers, seconds=args.seconds)
    done = set()
    while args.cell_spice and args.tech_dir:
        nets = contradicted_nets([cases], report.get("spice_correlation")) - done
        reopened = reopen_bound_passes(cases, nets)
        done |= nets
        if not reopened:
            break
        settle([(c, ("corner", spef, libs, slews)) for c in reopened], cell_sources=args.cell_spice,
               tech_dir=args.tech_dir, power=args.power, ground=args.ground, folder=out / f"tier2_reopen_{len(done)}",
               run=subprocess_runner, seconds=args.seconds, workers=args.workers, judgement_shadow=shadow_replays,
               near_step_error_fraction=args.shadow_near_step_base_error_fraction,
               holding_chords={id(spef): holding_chords(cases)},
               large_combined_solver=args.large_combined_screen_solver)
        first = result
        result = {**summary(cases, core_supply(libs)), "tier2": first.get("tier2")}
        for key in ("characterization", "aggressor_edges", "annotation", "non_receiver_loads", "zero_couplings", "linear"):
            if key in first:
                result[key] = first[key]
        result["bound_exceeded_list"] = [{**_brief(c), "bound_exceeded": c.get("bound_exceeded_detail")}
                                         for c in cases if c.get("bound_exceeded")]
        report.update(result)
    if args.judgement_shadow:
        import glitch_judgement_shadow as shadow
        report["judgement_shadow"] = shadow.guarded_report(cases, spef, libs, shadow_replays)
    report["reopened_bound_passes"] = sum(bool(c.get("reopened_bound_pass")) for c in cases)
    count, reasons = row_verdict([result], report.get("spice_correlation"))
    report["verdict"] = {"margin_violation_count": count, "unresolved_by_reason": reasons,
                         "status": "FAIL" if count else "PASS" if count == 0 else "NOT_MEASURED"}
    if args.large_combined_screen_solver != "sparse":
        report["large_combined_screen_solver_requested"] = args.large_combined_screen_solver
    (out / "glitch_noise.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    (out / "glitch_cases.json").write_text(json.dumps(cases, indent=1, default=str) + "\n")
    print(json.dumps({**{k: report.get(k) for k in ("victims", "judged", "observed", "safe_by_bound", "simulated",
                                                    "not_measured", "violations", "peak_max_v")},
                      "verdict": report["verdict"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
