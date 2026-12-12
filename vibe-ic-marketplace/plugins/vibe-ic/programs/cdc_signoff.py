#!/usr/bin/env python3
"""Clock-domain crossings after routing: OpenSTA cross-check and synchroniser MTBF.

Step 67 (implemented netlist CDC) reads the structural crossings that
`_cdc_netlist` decodes from the routed netlist and asks OpenSTA, on the routed
netlist with the design's SDC and SPEF at the worst setup corner, about each:

  * an unsynchronised crossing must be TIMED by the SDC (synchronous clocks);
    one the SDC leaves untimed (asynchronous clock groups, false path) is
    CDC_UNSYNC_UNTIMED;
  * a crossing into a recognised synchroniser that the SDC TIMES is
    CDC_SDC_TIMES_SYNCHRONISED: the structure says the clocks are asynchronous
    and the constraints say they are not;
  * every synchroniser's MTBF = exp(t_res / tau) / (T_W * f_clk * f_data), with
    t_res the OpenSTA setup slack of its first-to-second flop path, f_clk the
    destination clock and f_data the source clock frequency (one data
    transition per source cycle at most, a labelled convention). tau and T_W of
    the first-stage flop are characterised with ngspice on the PDK's own cell
    subcircuit and device models at that corner (flow/rtl_conventions.json
    #synchroniser_metastability): the PDK publishes no metastability data.

The MTBF limit is the lifetime the design documents declare; without one the
MTBF is observed, not judged. A design with one clock domain has no crossing
and nothing here runs.
"""
from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HOURS = 3600.0
CONVENTION = "flow/rtl_conventions.json#synchroniser_metastability"


# ------------------------------------------------------------------ liberty
def _text(value) -> str:
    return str(value if value is not None else "").strip().strip('"').strip()


def _attr(node, name):
    return next((_text(child.value) for child in node.children if child.id == name), None)


def _groups(node, name):
    return [child for child in node.children if child.id == name]


def _tokens(expr: str) -> List[str]:
    return re.findall(r"[A-Za-z_][\w\[\]\.]*|[!'()*&+|^]|[01]", expr)


def evaluate(expr: str, values: Dict[str, int]) -> int:
    """A Liberty boolean function (! ' * & space + | ^ parentheses) at `values`."""
    tokens = _tokens(expr)
    position = 0

    def primary():
        nonlocal position
        token = tokens[position]
        position += 1
        if token == "!":
            value = 1 - primary()
        elif token == "(":
            value = disjunction()
            position += 1
        elif token in ("0", "1"):
            value = int(token)
        else:
            value = values[token]
        while position < len(tokens) and tokens[position] == "'":
            position += 1
            value = 1 - value
        return value

    def conjunction():
        nonlocal position
        value = primary()
        while position < len(tokens) and (tokens[position] in ("*", "&")
                                          or tokens[position] not in ("+", "|", "^", ")")):
            if tokens[position] in ("*", "&"):
                position += 1
            value &= primary()
        return value

    def disjunction():
        nonlocal position
        value = conjunction()
        while position < len(tokens) and tokens[position] in ("+", "|", "^"):
            operator = tokens[position]
            position += 1
            other = conjunction()
            value = value | other if operator != "^" else value ^ other
        return value

    return disjunction()


def _variables(expr: Optional[str]) -> List[str]:
    return sorted({t for t in _tokens(expr or "") if re.match(r"[A-Za-z_]", t)})


def flop_view(library, cell_name: str) -> dict:
    """Clock, data and output pins of a Liberty flip-flop and the static levels
    of its other inputs under which it samples the data pin."""
    cell = next((c for c in _groups(library, "cell") if _text(c.args[0]) == cell_name), None)
    if cell is None:
        raise ValueError(f"{cell_name}: not in the corner Liberty")
    ff = next(iter(_groups(cell, "ff")), None)
    if ff is None:
        raise ValueError(f"{cell_name}: no ff group")
    state, inverted = (_text(arg) for arg in ff.args[:2])
    clocked_on, next_state = _attr(ff, "clocked_on"), _attr(ff, "next_state")
    pins = {_text(p.args[0]): p for p in _groups(cell, "pin")}
    inputs = sorted(name for name, pin in pins.items() if _attr(pin, "direction") == "input")
    clock = _variables(clocked_on)
    if len(clock) != 1:
        raise ValueError(f"{cell_name}: clocked_on {clocked_on!r}")
    clock = clock[0]
    rising = evaluate(clocked_on, {clock: 1}) == 1
    q = next(((name, 0) for name, pin in pins.items()
              if _attr(pin, "direction") == "output" and _attr(pin, "function") == state), None) or \
        next(((name, 1) for name, pin in pins.items()
              if _attr(pin, "direction") == "output" and _attr(pin, "function") == inverted), None)
    if q is None:
        raise ValueError(f"{cell_name}: no output follows {state}")
    asynchronous = [_attr(ff, key) for key in ("clear", "preset") if _attr(ff, key)]
    others = [name for name in inputs if name != clock]
    for data in _variables(next_state):
        rest = [name for name in others if name != data]
        for code in range(2 ** len(rest)):
            levels = {name: (code >> i) & 1 for i, name in enumerate(rest)}
            if all(evaluate(next_state, {**levels, data: value}) == value
                   and not any(evaluate(expr, {**levels, data: value}) for expr in asynchronous)
                   for value in (0, 1)):
                return {"cell": cell_name, "clock": clock, "rising": rising, "data": data,
                        "q": q[0], "q_inverted": bool(q[1]), "static": levels,
                        "data_capacitance": float(_attr(pins[data], "capacitance") or 0.0),
                        "outputs": sorted(n for n, p in pins.items() if _attr(p, "direction") == "output")}
    raise ValueError(f"{cell_name}: no input levels make {next_state!r} sample one pin")


def clock_transition(library, cell_name: str, view: dict) -> Optional[float]:
    """The smallest clock transition the cell's own clock-to-Q table is characterised at."""
    cell = next(c for c in _groups(library, "cell") if _text(c.args[0]) == cell_name)
    templates = {_text(t.args[0]): t for t in _groups(library, "lu_table_template")}
    pin = next(p for p in _groups(cell, "pin") if _text(p.args[0]) == view["q"])
    for timing in _groups(pin, "timing"):
        if _attr(timing, "related_pin") != view["clock"]:
            continue
        for table in _groups(timing, "cell_rise") + _groups(timing, "cell_fall"):
            template = templates.get(_text(table.args[0])) if table.args else None
            variables = {_attr(template, f"variable_{n}"): n for n in (1, 2)} if template else {}
            axis = variables.get("input_net_transition", 1)
            index = next((child for child in table.children if child.id == f"index_{axis}"), None) \
                or (next((child for child in template.children if child.id == f"index_{axis}"), None)
                    if template else None)
            if index is not None:
                values = [float(v) for v in re.findall(r"[-+0-9.eE]+", " ".join(map(str, index.args)))]
                values = [v for v in values if v > 0]
                if values:
                    return min(values)
    return None


def _unit(library, name: str, default: float) -> float:
    text = _attr(library, name)
    if name == "capacitive_load_unit":
        node = next((c for c in library.children if c.id == name), None)
        if node is not None and len(node.args) >= 2:
            scale = {"pf": 1e-12, "ff": 1e-15, "nf": 1e-9}.get(_text(node.args[1]).lower())
            return float(node.args[0]) * scale if scale else default
        return default
    match = re.fullmatch(r"\s*([0-9.]*)\s*([a-z]+)\s*", (text or "").lower())
    if not match:
        return default
    scale = {"ns": 1e-9, "ps": 1e-12, "us": 1e-6}.get(match[2])
    return (float(match[1] or 1) * scale) if scale else default


# ------------------------------------------------------------- ngspice decks
T_FIRST, T_LAST, WINDOW = 1e-9, 11e-9, 20e-9


def _deck(view, ports, models, cells, power, ground, voltage, transition, load, offset, rising_data):
    low, high = (0.0, voltage) if view["rising"] else (voltage, 0.0)
    edge = transition
    clock = [(0, low), (T_FIRST, low), (T_FIRST + edge, high), (T_FIRST + 5e-9, high),
             (T_FIRST + 5e-9 + edge, low), (T_LAST, low), (T_LAST + edge, high)]
    d0, d1 = (0.0, voltage) if rising_data else (voltage, 0.0)
    start = T_LAST - offset
    data = [(0, d0), (start, d0), (start + edge, d1)]
    pwl = lambda points: " ".join(f"{t:.17g} {v:.6g}" for t, v in points)  # noqa: E731
    nets = {view["clock"]: "clk", view["data"]: "d", view["q"]: "q", power: "vpwr", ground: "vgnd"}
    lines = ["* synchroniser metastability characterisation (cdc_signoff)",
             f".include {models}", f".include {cells}",
             ".option wnflag=1",
             ".options reltol=1e-6 abstol=1e-15 vntol=1e-9 chgtol=1e-18",
             f"VPWR vpwr 0 {voltage:.6g}", "VGND vgnd 0 0",
             f"VCLK clk 0 PWL({pwl(clock)})", f"VDATA d 0 PWL({pwl(data)})"]
    for pin, level in sorted(view["static"].items()):
        nets[pin] = f"s_{pin.lower()}"
        lines.append(f"VS_{pin} s_{pin.lower()} 0 {voltage * level:.6g}")
    connections = [nets.get(port, f"n_{port.lower()}") for port in ports]
    lines += [f"XDUT {' '.join(connections)} {view['cell']}", f"CLOAD q 0 {load:.6g}",
              f".tran 1e-12 {T_LAST + WINDOW:.6g} 0 1e-12"]
    new_high = rising_data != view["q_inverted"]
    lines += [f".meas tran tq WHEN v(q)={voltage / 2:.6g} {'RISE' if new_high else 'FALL'}=1 TD={T_LAST:.6g}",
              ".end", ""]
    return "\n".join(lines)


def _simulate(deck_text, directory, name, timeout):
    path = Path(directory) / f"{name}.sp"
    path.write_text(deck_text)
    # No clock (vibe-ic#2051): ngspice runs until it answers; only a stall
    # (no CPU, I/O or output across the supervisor's looks) stops it.
    # `timeout` is a declared budget and is recorded, never a kill.
    import _progress_run as _pr
    try:
        process = _pr.run(["ngspice", "-b", str(path)], cwd=directory, capture_output=True,
                          text=True, **({"hard_ceiling_s": float(timeout)} if timeout else {}))
    except (OSError, _pr.Stalled):
        return None
    match = re.search(r"^\s*tq\s*=\s*([-+0-9.eE]+)", process.stdout, re.M)
    return float(match[1]) if match else None


def characterize(view, ports, models, cells, power, ground, voltage, transition, load, directory,
                 *, timeout=None) -> dict:
    """tau and T_W of one flop at one corner by the standard bisection.

    For each data direction: bisect the data-to-clock offset to the balance
    point Delta0 (the last offset that still captures the new value), measure
    the clock-to-Q delay t_d at Delta0 + delta for delta from 1e-11 s to 1e-17
    s, and fit t_d = a - tau * ln(delta) over the monotone region at and below
    1e-12 s. The one-sided window at extra resolution time t beyond the nominal
    clock-to-Q delay t_cq is exp((a - t_cq) / tau) * exp(-t / tau); the
    two-sided window of one data direction is twice that, and over both
    directions (equally likely) T_W = w_rise + w_fall.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    runs = [0]
    clock_mid = T_LAST + transition / 2

    def delay(offset, rising, tag):
        runs[0] += 1
        value = _simulate(_deck(view, ports, models, cells, power, ground, voltage, transition, load,
                                offset, rising), directory, f"{tag}_{runs[0]}", timeout)
        return None if value is None else value - clock_mid

    directions = {}
    for rising in (True, False):
        tag = "rise" if rising else "fall"
        early, late = 3e-9, -2e-9
        nominal = delay(early, rising, tag)
        if nominal is None or delay(late, rising, tag) is not None:
            return {"status": "NOT_MEASURED",
                    "reason": f"{tag}: capture at -2 ns / +3 ns offsets is not a clean fail / pass"}
        for _ in range(80):
            if early - late < 1e-19:
                break
            middle = (early + late) / 2
            if delay(middle, rising, tag) is None:
                late = middle
            else:
                early = middle
        points = []
        for exponent in [x / 2 for x in range(-22, -35, -1)]:
            delta = 10 ** exponent
            value = delay(early + delta, rising, tag)
            if value is not None:
                points.append((delta, value))
        fit = [(d, t) for d, t in points if d <= 1e-12]
        monotone = []
        for d, t in fit:
            if monotone and t <= monotone[-1][1]:
                break
            monotone.append((d, t))
        if len(monotone) < 4:
            return {"status": "NOT_MEASURED", "reason": f"{tag}: {len(monotone)} monotone points below 1e-12 s",
                    "points": points}
        xs = [math.log(d) for d, _ in monotone]
        ys = [t for _, t in monotone]
        mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
        sxx = sum((x - mean_x) ** 2 for x in xs)
        slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / sxx
        intercept = mean_y - slope * mean_x
        residual = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
        total = sum((y - mean_y) ** 2 for y in ys)
        tau = -slope
        directions[tag] = {"balance_offset_s": early, "nominal_clock_to_q_s": nominal, "tau_s": tau,
                           "intercept_s": intercept, "r_squared": 1 - residual / total if total else None,
                           "fit_points": len(monotone), "points": points,
                           "window_s": math.exp((intercept - nominal) / tau) if tau > 0 else None}
    if any(d["tau_s"] <= 0 or d["window_s"] is None for d in directions.values()):
        return {"status": "NOT_MEASURED", "reason": "non-positive resolution slope", "directions": directions}
    tau = max(d["tau_s"] for d in directions.values())
    return {"status": "MEASURED", "tau_s": tau,
            "t_w_s": sum(d["window_s"] for d in directions.values()),
            "transition_s": transition, "load_f": load, "voltage_v": voltage,
            "simulations": runs[0], "directions": directions,
            "method": "ngspice bisection of the data-to-clock offset and log-linear fit of clock-to-Q delay "
                      "(Ginosar 2011); tau is the larger of the two data directions",
            "convention": CONVENTION}


def log10_mtbf_hours(slack_s: float, tau_s: float, t_w_s: float, f_clk: float, f_data: float) -> float:
    """log10 of MTBF = exp(t_res / tau) / (T_W * f_clk * f_data), in hours (never overflows)."""
    return slack_s / tau_s / math.log(10) - math.log10(t_w_s * f_clk * f_data * HOURS)


# ------------------------------------------------------------------ OpenSTA
def instance_candidates(cell: str) -> List[str]:
    """Netlist instance names a flattened Yosys flop cell may come from, longest first."""
    name = re.sub(r"^\$flatten", "", cell).lstrip("\\")
    parts = name.split(".")
    found = [".".join(parts[:k]) for k in range(len(parts) - 1, 0, -1)] + ([name] if len(parts) == 1 else [])
    return [candidate for candidate in found if "$" not in candidate]


def _tcl_list(names: List[str]) -> str:
    return "{" + " ".join("{" + re.sub(r"([\[\]])", r"\\\1", n) + "}" for n in names) + "}"


def sta_script(inputs: dict, top: str, queries: List[Tuple[str, str, str]]) -> str:
    lines = ["set_cmd_units -time ns -capacitance pF -current mA -voltage V -resistance kOhm -distance um"]
    lines += [f"read_liberty {{{path}}}" for path in inputs["liberties"]]
    lines += [f"read_verilog {{{inputs['sta_netlist']}}}", f"link_design {top}",
              f"read_sdc {{{inputs['sdc']}}}", "set_propagated_clock [all_clocks]",
              f"read_spef {{{inputs['spef']}}}",
              "proc vibeic_cell {names} {",
              "  foreach n $names { set c [get_cells -quiet $n]; if {[llength $c] == 1} { return $c } }",
              "  return {}", "}",
              "proc vibeic_paths {s d} {",
              "  if {[catch {set r [find_timing_paths -from $s -to $d -path_delay max -group_path_count 1]}]} {",
              "    set r [find_timing_paths -from $s -to $d -path_delay max -group_count 1] }",
              "  return $r", "}",
              "puts \"VIBEIC_UNIT 1e-9\"",
              "foreach clk [all_clocks] {",
              "  set sources {}",
              "  foreach p [get_property $clk sources] { lappend sources [get_full_name $p] }",
              "  puts \"VIBEIC_CLOCK [get_property $clk name] [get_property $clk period] $sources\"",
              "}"]
    for key, source, destination in queries:
        lines += [f"set s [vibeic_cell {_tcl_list(instance_candidates(source))}]",
                  f"set d [vibeic_cell {_tcl_list(instance_candidates(destination))}]",
                  "if {$s eq {} || $d eq {}} {",
                  f"  puts \"VIBEIC_PATH {key} MISSING\"",
                  "} else {",
                  "  set ends [vibeic_paths $s $d]",
                  "  if {[llength $ends]} {",
                  "    set e [lindex $ends 0]",
                  f"    puts \"VIBEIC_PATH {key} TIMED [get_property $e slack] "
                  "[get_property [get_property $e startpoint_clock] name] "
                  "[get_property [get_property $e endpoint_clock] name]\"",
                  f"  }} else {{ puts \"VIBEIC_PATH {key} UNTIMED\" }}",
                  f"  puts \"VIBEIC_CELLS {key} [get_full_name $s] [get_property $s ref_name] "
                  "[get_full_name $d] [get_property $d ref_name]\"",
                  "}"]
    lines.append("exit")
    return "\n".join(lines) + "\n"


def parse_sta(stdout: str) -> dict:
    unit = re.search(r"^VIBEIC_UNIT (\S+)", stdout, re.M)
    clocks = {}
    for name, period, sources in re.findall(r"^VIBEIC_CLOCK (\S+) (\S+) ?(.*)$", stdout, re.M):
        clocks[name] = {"period": float(period), "sources": sources.split()}
    paths, cells = {}, {}
    for key, kind, rest in re.findall(r"^VIBEIC_PATH (\S+) (TIMED|UNTIMED|MISSING) ?(.*)$", stdout, re.M):
        row = {"kind": kind}
        if kind == "TIMED":
            slack, start, end = rest.split()
            row.update({"slack": float(slack), "start_clock": start, "end_clock": end})
        paths[key] = row
    for key, source, source_ref, destination, destination_ref in re.findall(
            r"^VIBEIC_CELLS (\S+) (\S+) (\S+) (\S+) (\S+)$", stdout, re.M):
        cells[key] = {"source": source, "source_ref": source_ref,
                      "destination": destination, "destination_ref": destination_ref}
    return {"time_unit_s": float(unit[1]) if unit else 1e-9, "clocks": clocks, "paths": paths, "cells": cells}


# --------------------------------------------------------------- lifetime
def lifetime_hours(project: Path, route: str = "ic") -> Tuple[Optional[float], Optional[dict]]:
    """The lifetime the design documents declare, in hours (None when not declared)."""
    try:
        from signoff_inputs import DECLARED, resolve
        record = (resolve(project, route).get("inputs") or {}).get("lifetime_target") or {}
    except Exception:  # noqa: BLE001 - no signoff inputs means no declared lifetime
        return None, None
    if record.get("status") not in DECLARED:
        return None, record
    values = record.get("value")
    for text in (values if isinstance(values, list) else [values]):
        match = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(hours?|h\b|years?|yrs?|年)", str(text or ""), re.I)
        if match:
            number = float(match[1].replace(",", ""))
            hours = number if match[2].lower().startswith("h") else number * 8766.0
            return hours, record
    return None, record


# ----------------------------------------------------------------- the step
def _clock_of_domain(domain: str, clocks: dict) -> Optional[str]:
    port = domain.split(":")[0]
    names = [name for name, clock in clocks.items() if port in clock["sources"]]
    return names[0] if len(names) == 1 else None


def run(project: Path, directory: Path, crossings: dict, findings: List[dict], config: dict,
        commands, *, route: str = "ic") -> dict:
    """Cross-check the decoded crossings with OpenSTA and compute each synchroniser's MTBF."""
    from path_spice_tool import (device_names, fold_subckts, model_file, native_sta_folder,
                                 subckt_ports, supply_voltages, worst_setup_corner)
    from librelane_contract import Refusal, post_pnr_timing_inputs
    directory = Path(directory)
    report = {"scope": "OpenSTA on the routed netlist, SDC and SPEF at the worst setup corner"}
    unsynchronised = {(r["source_cell"], r["destination_cell"]) for r in crossings.get("crossings") or []
                      if not r["synchronised"]}
    synchronisers = crossings.get("synchronisers") or []
    queries, keys = [], {}
    for source, destination in sorted(unsynchronised):
        keys[(source, destination)] = f"x{len(queries)}"
        queries.append((f"x{len(queries)}", source, destination))
    for sync in synchronisers:
        for pair in [(sync["source_cell"], sync["stage1_cell"])] + \
                [(sync["stage1_cell"], cell) for cell in sync["stage2_cells"]]:
            if pair not in keys:
                keys[pair] = f"x{len(queries)}"
                queries.append((keys[pair], *pair))
    try:
        routed_sta = project / "steps/post_route_timing_repair/openroad_stapostpnr"
        if routed_sta.is_dir():
            folder = native_sta_folder(project, routed_sta)
        else:
            try:
                folder = native_sta_folder(project)
            except Refusal as exc:
                if exc.code != "LL_STAPOSTPNR_STATE_ABSENT":
                    raise
                final_sta = project / "steps/final_electrical_analysis/openroad_stapostpnr"
                folder = native_sta_folder(project, final_sta if final_sta.is_dir() else None)
        corner = worst_setup_corner(folder)
        inputs = post_pnr_timing_inputs(project, folder / "state_out.json", corner)
    except Exception as exc:  # noqa: BLE001 - every refusal is reported by name
        return {"status": "NOT_MEASURED", "reason": f"No routed STA view for the cross-check: {exc}",
                "report": report}
    inputs = {key: (str(project / value) if key in ("sta_netlist", "sdc", "spef") else value)
              for key, value in inputs.items()}
    script = directory / "cdc_crosscheck.tcl"
    script.write_text(sta_script(inputs, config.get("DESIGN_NAME") or "", queries))
    process = commands.run(["sta", "-no_init", "-no_splash", "-exit", script])
    if process is None or process.returncode:
        return {"status": "NOT_MEASURED", "reason": "OpenSTA cross-check did not complete", "report": report}
    sta = parse_sta(process.stdout)
    report.update({"corner": corner, "inputs": inputs, "clocks": sta["clocks"]})
    unit = sta["time_unit_s"]
    path = lambda pair: sta["paths"].get(keys[pair], {"kind": "MISSING"})  # noqa: E731
    missing = sorted({p for p in keys if path(p)["kind"] == "MISSING"})
    rows, disagreements = [], []
    for finding in findings:
        if finding["rule"] != "CDC_REG_NO_SYNC":
            continue
        evidence = finding["evidence"]
        pairs = [p for p in unsynchronised if p[0] == evidence["cell"]]
        kinds = {path(p)["kind"] for p in pairs}
        explained = kinds == {"TIMED"}
        rows.append({"register": evidence["register"], "from_domain": evidence["from_domain"],
                     "to_domain": evidence["to_domain"], "sta": sorted(kinds), "explained_by_timing": explained})
        if not explained and "MISSING" not in kinds:
            disagreements.append({"rule": "CDC_UNSYNC_UNTIMED", "register": evidence["register"],
                                  "from_domain": evidence["from_domain"], "to_domain": evidence["to_domain"],
                                  "message": "unsynchronised crossing that the SDC does not time"})
    mtbf_rows, characterised = [], {}
    lifetime, lifetime_record = lifetime_hours(project, route)
    libraries = None
    for sync in synchronisers:
        entry = path((sync["source_cell"], sync["stage1_cell"]))
        row = {k: sync[k] for k in ("source_label", "from_domain", "to_domain", "stage1_label")}
        if entry["kind"] == "TIMED":
            disagreements.append({"rule": "CDC_SDC_TIMES_SYNCHRONISED", "register": sync["source_label"],
                                  "from_domain": sync["from_domain"], "to_domain": sync["to_domain"],
                                  "message": "crossing into a synchroniser that the SDC times as synchronous"})
        stages = [path((sync["stage1_cell"], cell)) for cell in sync["stage2_cells"]]
        slacks = [s["slack"] for s in stages if s["kind"] == "TIMED"]
        cells = sta["cells"].get(keys[(sync["stage1_cell"], sync["stage2_cells"][0])]) if sync["stage2_cells"] else None
        destination = _clock_of_domain(sync["to_domain"], sta["clocks"])
        source = _clock_of_domain(sync["from_domain"], sta["clocks"])
        if not slacks or cells is None or destination is None or source is None:
            row.update({"status": "NOT_MEASURED",
                        "reason": "first-to-second flop path, cell or clock not found in OpenSTA"})
            mtbf_rows.append(row)
            continue
        flop = cells["source_ref"]
        if flop not in characterised:
            try:
                from libparse import LibertyParser
                if libraries is None:
                    libraries = []
                    for lib_path in inputs["liberties"]:
                        with open(lib_path, encoding="utf8") as stream:
                            libraries.append((lib_path, LibertyParser(stream).ast))
                lib_path, library = next((p, lib) for p, lib in libraries
                                         if any(_text(c.args[0]) == flop for c in _groups(lib, "cell")))
                view = flop_view(library, flop)
                time_unit = _unit(library, "time_unit", 1e-9)
                transition = clock_transition(library, flop, view)
                voltage = float(_attr(library, "nom_voltage"))
                temperature = float(_attr(library, "nom_temperature"))
                power, ground = config.get("VDD_PIN") or "VDD", config.get("GND_PIN") or "VSS"
                place = directory / "metastability" / f"{flop}"
                cells_spice = fold_subckts([Path(p) for p in config.get("CELL_SPICE_MODELS") or []],
                                           supply_voltages([library]), power, ground,
                                           place / "cells_folded.spice")
                text = Path(cells_spice["path"]).read_text()
                ports = {k.lower(): v for k, v in subckt_ports(text).items()}[flop.lower()]
                tech = Path(config["PDK_ROOT"]) / config["PDK"] / "libs.tech" / "ngspice"
                models = model_file(tech, str(tech), "ngspice", Path(lib_path).name, device_names(text),
                                    temperature, place / "models_ngspice.sp")
                load = view["data_capacitance"] * _unit(library, "capacitive_load_unit", 1e-12)
                characterised[flop] = {**characterize(view, ports, models["path"], cells_spice["path"], power,
                                                      ground, voltage, transition * time_unit, load, place),
                                       "liberty": lib_path, "temperature_c": temperature, "view": view}
            except Exception as exc:  # noqa: BLE001 - reported by name, never defaulted
                characterised[flop] = {"status": "NOT_MEASURED", "reason": f"{type(exc).__name__}: {exc}"}
        flop_data = characterised[flop]
        if flop_data.get("status") != "MEASURED":
            row.update({"status": "NOT_MEASURED", "flop": flop, "reason": flop_data.get("reason")})
            mtbf_rows.append(row)
            continue
        slack = min(slacks) * unit
        f_clk = 1 / (sta["clocks"][destination]["period"] * unit)
        f_data = 1 / (sta["clocks"][source]["period"] * unit)
        log_hours = log10_mtbf_hours(slack, flop_data["tau_s"], flop_data["t_w_s"], f_clk, f_data)
        row.update({"status": "MEASURED", "flop": flop, "stage1_instance": cells["source"],
                    "resolution_slack_s": slack, "f_clk_hz": f_clk, "f_data_hz": f_data,
                    "f_data_basis": "source clock frequency (convention)",
                    "tau_s": flop_data["tau_s"], "t_w_s": flop_data["t_w_s"], "log10_mtbf_hours": log_hours})
        mtbf_rows.append(row)
    report.update({"unsynchronised_crossings": rows, "disagreements": disagreements,
                   "missing_instances": [list(p) for p in missing],
                   "synchronisers": mtbf_rows, "characterisation": characterised,
                   "lifetime_hours": lifetime, "lifetime_record": lifetime_record})
    measured = [r["log10_mtbf_hours"] for r in mtbf_rows if r["status"] == "MEASURED"]
    metrics = {"sdc_structure_disagreements": len(disagreements)}
    if measured and len(measured) == len(mtbf_rows):
        metrics["min_synchroniser_log10_mtbf_hours"] = min(measured)
    return {"status": "NOT_MEASURED" if missing else "MEASURED", "report": report, "metrics": metrics,
            "explained": [r["register"] for r in rows if r["explained_by_timing"]],
            "reason": (f"{len(missing)} crossing endpoints not found in the routed netlist" if missing else "")}


def declared_mtbf_checks(project, *, config=None, metrics=None):
    """The declared lifetime as the limit of the smallest synchroniser MTBF."""
    metrics = metrics or {}
    if "min_synchroniser_log10_mtbf_hours" not in metrics:
        return []
    hours, record = lifetime_hours(Path(project))
    base = {"metric": "min_synchroniser_log10_mtbf_hours", "operator": ">=", "unit": "log10(hours)"}
    if hours is None:
        return [{**base, "limit": None, "applicable": False, "value": metrics["min_synchroniser_log10_mtbf_hours"],
                 "reason": "The design documents declare no lifetime: the MTBF is observed, not judged."}]
    return [{**base, "limit": math.log10(hours), "lifetime_hours": hours,
             "source": {"signoff_input": "lifetime_target", "record": record}}]


# ------------------------------------------------- protocol properties (step 22)
PROTOCOL_DECK = "cdc_protocol.sby"
PROTOCOL_HARNESS = "cdc_protocol.sv"
PROTOCOL_OBLIGATIONS = "cdc_protocol_obligations.json"
_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


def _net_index(graph: dict, top: str) -> Dict[int, Tuple[str, int, int]]:
    """{bit: (public net name, position, width)}, preferring visible names."""
    nets = graph["modules"][top].get("netnames", {})
    index = {}
    for name, net in sorted(nets.items(), key=lambda kv: (int(kv[1].get("hide_name", 0)), kv[0])):
        if name.startswith("$"):
            continue
        for position, bit in enumerate(net.get("bits", [])):
            if isinstance(bit, int) and bit not in index:
                index[bit] = (name, position, len(net["bits"]))
    return index


def _reset_guard(nl, flop) -> Optional[Tuple[object, int]]:
    """(reset bit, active level) of a flop, or None without a reset."""
    if flop.arst is not None:
        return flop.arst, int(flop.arst_pol if flop.arst_pol is not None else 1)
    if flop.srst is not None:
        for name, cell in nl.cells.items():
            if cell["type"] in ("$mux", "$_MUX_") and cell["connections"].get("S") == [flop.srst]:
                a, b = cell["connections"]["A"], cell["connections"]["B"]
                if all(isinstance(x, str) for x in b):
                    return flop.srst, 1
                if all(isinstance(x, str) for x in a):
                    return flop.srst, 0
        return flop.srst, None
    return None


def protocol_properties(nl, metadata: dict, graph: dict) -> Tuple[List[dict], List[str], List[str]]:
    """Obligations, observer declarations and assertion lines for the crossings.

    gray       a multi-bit register crossing through per-bit synchronisers: at
               most one bit changes per global step outside its reset;
    handshake  a source bit whose next state reads a synchroniser from its
               destination domain (req/ack): it changes only after the
               destination's last synchroniser stage holds its previous value;
    stable     a payload captured under a synchronised qualifier: it changes
               only while no change of that qualifier is in flight.
    """
    from _cdc_netlist import _LookupSnapshot
    lookup = _LookupSnapshot(nl)
    nets = _net_index(graph, nl.top)
    flops = {f.name: f for f in nl.flops}
    observers: Dict[str, Tuple[str, int]] = {}
    lines: List[str] = []
    obligations: List[dict] = []

    def term(bit) -> Optional[str]:
        if bit not in nets:
            return None
        name, position, width = nets[bit]
        port = name in nl.ports
        if not port and not _PLAIN.match(name):
            return None
        wire = name if port else observers.setdefault(name, (f"cdc_obs_{len(observers)}", width))[0]
        return f"{wire}[{position}]" if width > 1 else wire

    joints: Dict[Tuple[str, ...], str] = {}

    def active(flop) -> Optional[str]:
        guard = _reset_guard(nl, flop)
        if guard is None:
            return ""
        bit, level = guard
        signal = term(bit) if not isinstance(bit, str) else None
        if signal is None or level is None:
            return None
        return signal if level else f"!{signal}"

    def quiet(flops) -> Optional[str]:
        """After a joint reset of every domain involved (the formal model starts from
        an arbitrary state, the design from its reset), with no partial reset since,
        and out of reset now and one step ago."""
        actives = [active(f) for f in flops if f is not None]
        if None in actives or not actives:
            return None
        actives = tuple(sorted({a for a in actives if a}))
        if not actives:
            return "1'b1"
        if actives not in joints:
            joints[actives] = f"cdc_joint_reset_{len(joints)}"
        return " && ".join([joints[actives], *(f"!({a}) && !$past({a})" for a in actives)])

    sync_by_source = {}
    for sync in metadata.get("synchronisers") or []:
        sync_by_source.setdefault((sync["source_cell"], sync["source_q_index"]), []).append(sync)

    def last_stage(sync) -> Optional[object]:
        cell = flops.get(sync["stage2_cells"][0]) if sync["stage2_cells"] else None
        if cell is None:
            return None
        stage1 = flops[sync["stage1_cell"]]
        source = stage1.q[sync["stage1_d_index"]]
        lane = next((i for i in range(len(cell.d)) if lookup.direct_source(cell, i) == source), None)
        return cell.q[lane] if lane is not None else None

    def q_owner(bit):
        return next((f for f in nl.flops if bit in f.q), None) if bit is not None else None

    def add(kind, subject, expression, guard_flops, detail):
        number = len(obligations) + 1
        name = f"a_cdc_{kind}_{number}"
        guard = quiet(guard_flops)
        row = {"id": f"CDC:{kind}:{subject}", "kind": kind, "register": subject, "property": name,
               "line": number, "text": detail, "must_prove": True}
        if expression is None or guard is None:
            row["refused"] = "a net of this structure has no observable name in the formal model"
        else:
            lines.append(f"    always @($global_clock) if (cdc_past_valid && {guard})")
            lines.append(f"        {name}: assert ({expression});")
        obligations.append(row)

    for item in metadata.get("proof_obligations") or []:
        cells = [flops[c] for c in item["cells"] if c in flops]
        bits = [b for f in cells for b in f.q]
        terms = [term(b) for b in bits]
        expression = None
        if all(terms):
            now = "{" + ", ".join(terms) + "}"
            expression = f"$countones({now} ^ $past({now})) <= 1"
        add("gray", item["register"], expression, cells[:1],
            f"'{item['register']}' ({item['width']} bits, {item['from_domain']} -> {item['to_domain']}) "
            "changes at most one bit per source clock edge")
    multibit = {c for item in metadata.get("proof_obligations") or [] for c in item["cells"]}
    for (cell, index), syncs in sorted(sync_by_source.items()):
        source = flops[cell]
        if cell in multibit:
            continue
        back = [s for s in metadata.get("synchronisers") or []
                if s["from_domain"] == syncs[0]["to_domain"] and s["to_domain"] == syncs[0]["from_domain"]]
        # The whole next-state cone: a constant-arm select (which the crossing
        # rules read as a synchronous set/reset) is part of a handshake's logic.
        cone = lookup.cone([source.d[index]])[0]
        feedback = [s for s in back if last_stage(s) in (cone or set())]
        if not feedback:
            continue
        stage = last_stage(syncs[0])
        src, dst = term(source.q[index]), term(stage) if stage is not None else None
        expression = f"({src} == $past({src})) || ($past({dst}) == $past({src}))" if src and dst else None
        add("handshake", syncs[0]["source_label"], expression, [source, q_owner(stage)],
            f"'{syncs[0]['source_label']}' ({syncs[0]['from_domain']} -> {syncs[0]['to_domain']}) changes only "
            "after the destination synchroniser holds its previous value")
    stable_seen = set()
    for row in metadata.get("crossings") or []:
        qualification = row.get("qualification")
        if not qualification or (row["source_cell"], row["source_q_index"]) in stable_seen:
            continue
        stable_seen.add((row["source_cell"], row["source_q_index"]))
        control = flops.get(qualification["qualifier_source_cell"])
        syncs = [s for c in ([control] if control else []) for i in range(len(c.q))
                 for s in sync_by_source.get((c.name, i), []) if s["to_domain"] == row["to_domain"]]
        payload = flops[row["source_cell"]]
        if not syncs:
            continue
        sync = syncs[0]
        stage = last_stage(sync)
        ctl = term(control.q[sync["source_q_index"]])
        dst = term(stage) if stage is not None else None
        data = term(payload.q[row["source_q_index"]])
        expression = (f"({data} == $past({data})) || ($past({ctl}) == $past({dst}))"
                      if data and ctl and dst else None)
        add("stable", f"{payload.label or payload.name}[{row['source_q_index']}]", expression,
            [payload, control, q_owner(stage)],
            f"payload bit held while a change of '{sync['source_label']}' is in flight to {row['to_domain']}")
    for actives, register in joints.items():
        rising = " || ".join(f"(({a}) && !$past({a}))" for a in actives)
        lines.insert(0, f"    always @($global_clock) if ({' && '.join(f'({a})' for a in actives)}) "
                        f"{register} <= 1'b1; else if ({rising}) {register} <= 1'b0;")
        lines.insert(0, f"    reg {register} = 1'b0;")
    declarations = []
    for name, (wire, width) in observers.items():
        declarations.append(f"    // @observe {wire} = dut.{name}")
        declarations.append(f"    (* keep *) wire {f'[{width - 1}:0] ' if width > 1 else ''}{wire};")
    return obligations, declarations, lines


def protocol_deck(project: Path, formal_dir: Path, files, top: str, parameters: dict,
                  directory: Path, route_target: Optional[str] = None) -> Optional[Path]:
    """Write the CDC protocol deck (multiclock) for step 22; None for one clock domain."""
    import _cdc_netlist as native
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    raw, graph_path = directory / "cdc_graph_raw.json", directory / "cdc_graph.json"
    script = directory / "cdc_elaborate.ys"
    script.write_text(native.yosys_script(list(map(Path, files)), top, raw, parameters=parameters) + "\n")
    normalize = directory / "cdc_normalize.ys"
    normalize.write_text(native.normalization_script(raw, graph_path) + "\n")
    # Its own runs: the formal step's command record (and verdict) stays the
    # harness's; a design whose crossings cannot be decoded gets no deck here
    # and step 20 reports that design's CDC result.
    import _progress_run as _pr
    for ys, out in ((script, raw), (normalize, graph_path)):
        # No clock (vibe-ic#2051): elaboration of a large design legitimately
        # takes longer on a slower host; only a stall stops it.
        try:
            done = _pr.run(["yosys", "-s", str(ys)], cwd=directory, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, errors="replace")
        except (OSError, _pr.Stalled) as exc:
            (directory / (ys.stem + ".log")).write_text(str(exc) + "\n")
            return None
        (directory / (ys.stem + ".log")).write_text(done.stdout or "")
        code = done.returncode
        if code or not out.is_file():
            return None
    try:
        nl = native.load(graph_path, top)
    except native.Refusal:
        return None
    metadata = {}
    native.judge(nl, "reg_crossing", metadata=metadata, calibrate=False)
    if len(metadata.get("clock_domains") or []) < 2 or not (metadata.get("crossings") or []):
        return None
    graph = json.loads(graph_path.read_text())
    obligations, declarations, lines = protocol_properties(nl, metadata, graph)
    formal_dir = Path(formal_dir)
    deck = formal_dir / PROTOCOL_DECK
    ports = graph["modules"][top]["ports"]
    # Declared environment contracts (design input): each valid one is one cited
    # assume of this harness; a refused declaration leaves every obligation unproved.
    import environment_contracts
    refusal, contracts = None, []
    try:
        contracts = environment_contracts.load(project, ports, route_target)
    except environment_contracts.Refusal as exc:
        refusal = f"declared environment contract refused: {exc}"
    for item in obligations:
        if refusal:
            item["refused"] = refusal
        if not item.get("refused"):
            item["native_assertion"] = {"deck": deck.relative_to(project).as_posix(), "task": "cdc_prove",
                                        "name": "cdc_protocol." + item["property"]}
    (formal_dir / PROTOCOL_OBLIGATIONS).write_text(json.dumps(
        {"source": "structural crossings decoded by _cdc_netlist on the RTL", "obligations": obligations,
         "environment_contracts": contracts, **({"environment_contract_refusal": refusal} if refusal else {})},
        indent=2) + "\n")
    if not lines or refusal:
        return None
    # The DUT is read exactly as step 20 read it (same frontend, parameters and
    # read order), so the observed net names are the decoded crossing's names.
    reads = []
    for command in native.yosys_script(list(map(Path, files)), top, raw, parameters=parameters).split("; "):
        if command.startswith("hierarchy -check"):
            break
        reads.append(command)
    slang = any(command.startswith("read_slang") for command in reads)
    body = ["`default_nettype none", "module cdc_protocol;"]
    for name, port in ports.items():
        width = len(port["bits"])
        vector = f"[{width - 1}:0] " if width > 1 else ""
        body.append(f"    {'(* anyseq *) ' if port['direction'] == 'input' else ''}wire {vector}{name};")
    overrides = "" if slang else ", ".join(f".{k}({v})" for k, v in (parameters or {}).items())
    body.append(f"    {top} {'#(' + overrides + ') ' if overrides else ''}dut ("
                + ", ".join(f".{name}({name})" for name in ports) + ");")
    body += declarations
    body += ["    reg cdc_past_valid = 1'b0;", "    always @($global_clock) cdc_past_valid <= 1'b1;"]
    for contract in contracts:
        body += environment_contracts.assume_lines(contract)
    body += lines
    body += ["endmodule", "`default_nettype wire", ""]
    harness = formal_dir / PROTOCOL_HARNESS
    harness.write_text("// CDC protocol properties generated by cdc_signoff.py from the decoded crossings.\n"
                       + "\n".join(body))
    connects = [(wire, f"dut.{name}") for line in declarations
                for wire, name in re.findall(r"@observe (\S+) = dut\.(\S+)", line)]
    script = reads + [f"read_verilog -formal {harness.name}", "hierarchy -top cdc_protocol", "proc", "flatten"]
    script += [f"connect -nomap -set {lhs} {rhs}" for lhs, rhs in connects]
    script += ["opt -fast", "prep -top cdc_protocol"]
    # Every property is decided on its own (--keep-going) and a refuted one
    # leaves its counterexample trace (the default aigsmt replay).
    deck.write_text("[tasks]\ncdc_prove\n\n[options]\nmode prove\ndepth 40\nmulticlock on\n\n"
                    "[engines]\nabc --keep-going pdr\n\n[script]\n" + "\n".join(script)
                    + f"\n\n[files]\n{harness}\n")
    return deck
