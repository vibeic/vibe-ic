#!/usr/bin/env python3
"""Fault-grade a complete production pattern set at the chip pins.

The pattern set is the tester program itself: the native STIL as expanded by
`openstil-read --expand` (every cycle, every pin's force or compare event and
its time). The chain (flush) test, the capture patterns and any other vectors
in it are applied together, exactly as written, to the gate netlist in Icarus.
Without scan, the tester program is the functional suite itself: its fault-free
gate-level trace at the chip pins in the same form (`functional_program`).

Fault universe: the stuck-at-0 and stuck-at-1 faults of every explicit pin
connection of the netlist plus every chip port, the same site convention as
Fault (`instance.pin`, forced through the instance port). For each fault the
whole program is replayed from its first cycle with the fault forced; a fault
is DETECTED when an expected compare (L/H) sees the opposite value, POSSIBLY
DETECTED when it only ever sees X/Z where a value was expected, and otherwise
UNDETECTED. A fault-free replay must match every compare first, or nothing is
graded. Nothing is classified by rule here; untestable faults need a proof
from another tool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from array import array
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from native_stil_readback import read_expanded
from sdf_gate_sim import fill_sdf_triples  # the one SDF triple filler (GLS, STIL replay, this grader)

_PORT_DECL_RE = re.compile(r"^\s*(input|output|inout)\s*(?:wire\s*)?(\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\])?\s*([^;]+);",
                           re.MULTILINE)


def _name(quoted):
    return json.loads(quoted) if quoted.startswith('"') else quoted


def _ident(name):
    """A Verilog reference to one pin or port bit: `x[3]` stays a bit-select."""
    match = re.fullmatch(r"(.+)\[(\d+)\]", name)
    base, bit = (match[1], match[2]) if match else (name, None)
    if not re.fullmatch(r"[A-Za-z_][\w$]*", base):
        base = "\\" + base + " "
    return base if bit is None else f"{base}[{bit}]"


def top_ports(netlist_text, top):
    match = re.search(r"\bmodule\s+" + re.escape(top) + r"\b[^;]*;(.*?)\bendmodule\b", netlist_text, re.S)
    if not match:
        raise ValueError(f"Top module {top} not found in the netlist")
    ports = []
    for kind, _rng, left, right, names in _PORT_DECL_RE.findall(match[1]):
        for name in (item.strip() for item in names.split(",")):
            ports.append({"name": name.lstrip("\\").strip(), "direction": kind,
                          "left": int(left) if left else None, "right": int(right) if right else None})
    return ports, match[1]


def fault_sites(netlist_text, top):
    """Every explicit pin connection of the top module, plus every port bit."""
    import sdf_gate_sim as native

    ports, body = top_ports(netlist_text, top)
    sites = []
    for port in ports:
        if port["left"] is None:
            sites.append(port["name"])
        else:
            low, high = sorted((port["left"], port["right"]))
            sites += [f"{port['name']}[{bit}]" for bit in range(low, high + 1)]
    for statement in native._INSTANCE_STMT_RE.finditer(body):
        if statement[1] in ("module", "input", "output", "inout", "wire", "assign", "reg"):
            continue
        instance = statement[2].lstrip("\\").strip()
        for pin, net in native._CONN_RE.findall(statement[3]):
            if net.strip():   # an unconnected pin is not a connection
                sites.append(f"{instance}.{pin.lstrip(chr(92))}")
    return ports, list(dict.fromkeys(sites))


def branch_netlist(netlist_text, top, logic):
    """The netlist with every instance input pin on its own branch wire.

    Icarus collapses a module port into the net it connects to, so forcing an
    input pin forces the whole net (the stem). Driving each input pin from its
    own wire, assigned from the net, makes a pin fault a fault on that pin
    alone. Output and inout pins keep their nets: a fault there is the stem.
    Returns the new text and {site: branch wire name}.
    """
    import sdf_gate_sim as native

    match = re.search(r"\bmodule\s+" + re.escape(top) + r"\b[^;]*;(.*?)\bendmodule\b", netlist_text, re.S)
    if not match:
        raise ValueError(f"Top module {top} not found in the netlist")
    body, branches, wires = match[1], {}, []

    def rewire(statement):
        cell, instance = statement[1], statement[2].lstrip("\\").strip()
        info = logic.get(cell)
        if info is None or cell in ("module", "input", "output", "inout", "wire", "assign", "reg"):
            return statement[0]

        def one(connection):
            pin, net = connection[1].lstrip("\\"), connection[2].strip()
            if pin in info.get("outputs", ()) or not net or "{" in net or "," in net:
                return connection[0]
            wire = f"__pin_{len(branches)}"
            branches[f"{instance}.{pin}"] = wire
            wires.append((f"wire {wire};", f"assign {wire} = {net + ' ' if net.startswith(chr(92)) else net};"))
            return f".{connection[1]}({wire})"
        return statement[0][:statement.start(3) - statement.start(0)] + native._CONN_RE.sub(
            one, statement[3]) + statement[0][statement.end(3) - statement.start(0):]

    body = native._INSTANCE_STMT_RE.sub(rewire, body)
    # Icarus binds a name only after its declaration: declare the branch wires
    # at the top of the module body, drive them at the end.
    text = (netlist_text[:match.start(1)] + "\n" + "\n".join(declaration for declaration, _ in wires) + "\n"
            + body + "\n".join(assign for _, assign in wires) + "\n" + netlist_text[match.end(1):])
    return text, branches


_INTERCONNECT_RE = re.compile(r"\(\s*INTERCONNECT\s+(\S+)\s+(\S+)\s+((?:\([^()]*\)\s*){1,3})\)")


def interconnect_delays(sdf_text, mtm):
    """The SDF's INTERCONNECT records as {load pin: (rise ps, fall ps)} at `mtm`. A record whose
    triple has no value at `mtm` (OpenSTA writes `(min::max)`) takes the other values only when
    they agree; otherwise it is left out (and stays for the simulator to decide). Load names use
    the SDF's `.` divider, unescaped. Values are scaled by the header's TIMESCALE (1 ns when
    absent, as the SDF standard says); a TIMESCALE that cannot be read raises ValueError."""
    pick = {"MINIMUM": 0, "TYPICAL": 1, "MAXIMUM": 2}[mtm]
    delays = {}
    header = re.search(r"\(\s*TIMESCALE\s+([^()]*)\)", sdf_text)
    unit = re.fullmatch(r"\s*(1|10|100)(?:\.0*)?\s*(s|ms|us|ns|ps|fs)\s*", header[1]) if header else None
    if header and not unit:
        raise ValueError(f"SDF TIMESCALE {header[1].strip()!r} is not understood")
    scale_ps = (int(unit[1]) * {"s": 1e12, "ms": 1e9, "us": 1e6, "ns": 1e3, "ps": 1.0, "fs": 1e-3}[unit[2]]
                if unit else 1e3)

    def value(triple):
        parts = [part.strip() for part in triple.strip()[1:-1].split(":")]
        if len(parts) == 1:
            parts *= 3
        if len(parts) != 3:
            raise ValueError(triple)
        if parts[pick]:
            return float(parts[pick])
        given = {float(part) for part in parts if part}
        if len(given) != 1:
            raise ValueError(triple)
        return given.pop()

    def fold(match):
        try:
            triples = re.findall(r"\([^()]*\)", match[3])
            rise = value(triples[0])
            fall = value(triples[1]) if len(triples) > 1 else rise
        except (ValueError, IndexError):
            return match[0]
        delays[match[2].replace("\\", "")] = (round(rise * scale_ps), round(fall * scale_ps))
        return ""
    _INTERCONNECT_RE.sub(fold, sdf_text)
    return delays


def gross_delay_ps(native):
    """The gross transition delay of an expanded program: one and a half of its longest tester period, in ps."""
    from native_stil_readback import _time
    return int(max(_time(cycle["period"]) for cycle in native["cycles"] if "period" in cycle) * 1500)


def transition_netlist(netlist_text, top, logic, sites, delay_ps, wire_delays=None, consumed=None,
                       fault_range=None, selections=None):
    """The netlist with a gross-delay element at every transition fault site.

    Transition fault 2k is slow-to-rise at sites[k], 2k+1 slow-to-fall. Every
    instance input pin is on its own branch wire, as in `branch_netlist`, driven
    by a continuous assignment whose rise and fall delays are zero unless the
    bench selects (`__tf_fault`) a fault there: then that edge arrives
    `delay_ps` later (inertial, as a slow node filters a shorter pulse). A stem
    (an output pin or a port bit) delays every branch of its net. An output
    port bit is driven from its single driving pin through one more such
    assignment, so the tester pin sees the delay. A site is modeled only when
    every reader of its net goes through these assignments; every other site is
    returned as unmodeled and must not be credited either way.
    `wire_delays` {load pin or output port: (rise ps, fall ps)} (the SDF's INTERCONNECT, which
    Icarus cannot attach once the pin is on its own wire) become the base delays of the
    assignment feeding that pin or port; each one used is added to `consumed`.
    If supplied, fault_range must cover every fault the bench can inject.
    `selections`, if given, receives (assigned net, site numbers) for every assignment a fault selects.
    Returns (text, unmodeled sites).
    """
    import sdf_gate_sim as native

    match = re.search(r"\bmodule\s+" + re.escape(top) + r"\b[^;]*;(.*?)\bendmodule\b", netlist_text, re.S)
    if not match:
        raise ValueError(f"Top module {top} not found in the netlist")
    ports, body = top_ports(netlist_text, top)
    bits = {}
    for port in ports:
        names = ([port["name"]] if port["left"] is None else
                 [f"{port['name']}[{bit}]" for bit in range(min(port["left"], port["right"]),
                                                            max(port["left"], port["right"]) + 1)])
        bits.update((name, port["direction"]) for name in names)
    keywords = ("module", "input", "output", "inout", "wire", "assign", "reg")
    drivers, opaque = {}, []   # net -> driving output pins; connection texts not read through a branch
    for statement in native._INSTANCE_STMT_RE.finditer(body):
        if statement[1] in keywords:
            continue
        info, instance = logic.get(statement[1]), statement[2].lstrip("\\").strip()
        for pin, net in native._CONN_RE.findall(statement[3]):
            pin, net = pin.lstrip("\\"), net.strip()
            if not net:
                continue
            if info is not None and pin in info.get("outputs", ()) and "{" not in net and "," not in net:
                drivers.setdefault(net, []).append(f"{instance}.{pin}")
            elif info is None or pin in info.get("outputs", ()) or "{" in net or "," in net:
                opaque.append(net)
    opaque += re.findall(r"\bassign\b([^;]*);", body)

    # Every name an opaque connection or an assignment mentions (a whole bus covers its bits).
    mentioned = {re.sub(r"\s+", "", token).lstrip("\\") for text in opaque
                 for token in re.findall(r"\\\S+|[A-Za-z_][\w$]*(?:\s*\[\s*\d+\s*\])?", text)}

    def read_elsewhere(net):
        net = re.sub(r"\s+", "", net).lstrip("\\")
        return net in mentioned or re.sub(r"\[\d+\]$", "", net) in mentioned

    ported = {net for net, direction in bits.items() if direction == "output" and len(drivers.get(net, [])) == 1}
    modeled = set()
    for net, direction in bits.items():
        if net in ported or (direction == "input" and net not in drivers and not read_elsewhere(net)):
            modeled.add(net)
    for net, pins in drivers.items():
        if net in ported or (len(pins) == 1 and bits.get(net) is None and not read_elsewhere(net)):
            modeled.update(pins)
    index = {site: number for number, site in enumerate(sites)}
    assigns = []

    wire_delays = wire_delays or {}

    def delayed(target, source, faulted, load):
        numbers = [index[site] for site in faulted if site in index and site in modeled]
        if selections is not None and numbers:
            selections.append((target, numbers))
        source = source + " " if source.startswith("\\") else source
        key = load.replace("\\", "").replace(" ", "")
        base_rise, base_fall = wire_delays.get(key, (0, 0))
        if key in wire_delays and consumed is not None:
            consumed.add(key)
        if not numbers and not (base_rise or base_fall):
            return f"assign {target} = {source};"
        # A shared assignment stays selectable if either edge of any stem or
        # branch can be injected. Keep even a zero base delay explicit here.
        if not numbers or (fault_range is not None and not any(
                2 * n in fault_range or 2 * n + 1 in fault_range for n in numbers)):
            return f"assign #({base_rise}, {base_fall}) {target} = {source};"
        rise = " || ".join(f"__tf_fault == {2 * number}" for number in numbers)
        fall = " || ".join(f"__tf_fault == {2 * number + 1}" for number in numbers)
        return (f"assign #(({rise}) ? {base_rise + delay_ps} : {base_rise}, "
                f"({fall}) ? {base_fall + delay_ps} : {base_fall}) {target} = {source};")

    def stems(net):
        if net in ported:
            return []   # already delayed where the port is driven
        return [*drivers.get(net, [])[:1], *([net] if bits.get(net) == "input" else [])]

    def rewire(statement):
        cell, instance = statement[1], statement[2].lstrip("\\").strip()
        info = logic.get(cell)
        if info is None or cell in keywords:
            return statement[0]

        def one(connection):
            pin, net = connection[1].lstrip("\\"), connection[2].strip()
            if not net or "{" in net or "," in net:
                return connection[0]
            site = f"{instance}.{pin}"
            if pin in info.get("outputs", ()):
                if net not in ported:
                    return connection[0]
                wire = f"__drv_{len(assigns)}"
                assigns.append((wire, delayed(net, wire, [site, net], net)))
            else:
                wire = f"__pin_{len(assigns)}"
                modeled.add(site)
                assigns.append((wire, delayed(wire, net, [site, *stems(net)], site)))
            return f".{connection[1]}({wire})"
        return statement[0][:statement.start(3) - statement.start(0)] + native._CONN_RE.sub(
            one, statement[3]) + statement[0][statement.end(3) - statement.start(0):]

    body = native._INSTANCE_STMT_RE.sub(rewire, body)
    declarations = ["integer __tf_fault = -1;", *(f"wire {wire};" for wire, _ in assigns)]
    # The delays are in picoseconds; the files compiled after this one keep the bench's units.
    text = ("`timescale 1ps/1ps\n" + netlist_text[:match.start(1)] + "\n" + "\n".join(declarations) + "\n"
            + body + "\n".join(assign for _, assign in assigns) + "\n" + netlist_text[match.end(1):]
            + "\n`timescale 1ns/1ps\n")
    return text, [site for site in sites if site not in modeled]


def fault_equivalence(netlist_text, top, logic, sites, *, through_cells, stuck_at=False):
    """Exact equivalence classes of the pin fault universe: simulate one fault of each class and copy
    its verdict to the others, so coverage is still reported on the full fault list.

    R1: a stem and its only branch (a net with one reader, not read through any other connection)
    select the same assignment of `transition_netlist`; their faulty circuits are the same circuit,
    for stuck-at and transition faults, with or without SDF. For `stuck_at` faults the stem is
    forced on its cell's output port, which a cell model with another output may read; R1 then
    joins only stems on cells with one output (or top-level ports).
    R2 (`through_cells`: stuck-at faults without SDF): the input fault of a single-output buffer or
    inverter equals its output fault, the polarity flipped through an inverter. Not for a
    three-state cell (disabled, an output fault drives the net and an input fault leaves it
    floating), and not for transition faults: Icarus replays of an inverter's input and output delay
    faults differ.
    Returns (the smallest fault of each fault's class, [(assigned net, site numbers)] of
    every assignment a fault selects)."""
    import sdf_gate_sim as native

    selections = []
    transition_netlist(netlist_text, top, logic, sites, 1, selections=selections)
    parent = list(range(2 * len(sites)))

    def find(fault):
        while parent[fault] != fault:
            parent[fault] = parent[parent[fault]]
            fault = parent[fault]
        return fault

    def union(one, other):
        one, other = find(one), find(other)
        parent[max(one, other)] = min(one, other)

    chosen = {}
    for number, (_, numbers) in enumerate(selections):
        for site in numbers:
            chosen.setdefault(site, set()).add(number)
    same = {}
    for site, picked in chosen.items():
        same.setdefault(frozenset(picked), []).append(site)
    statements = list(native._INSTANCE_STMT_RE.finditer(top_ports(netlist_text, top)[1]))
    cell_of = {statement[2].lstrip("\\").strip(): statement[1] for statement in statements}

    def single_output_stem(group):
        for site in map(sites.__getitem__, group):
            if "." not in site or (instance := site.rsplit(".", 1)[0]) not in cell_of:
                continue
            info = logic.get(cell_of[instance])
            if info is None or (site.rsplit(".", 1)[1] in info.get("outputs", ()) and len(info["outputs"]) != 1):
                return False
        return True

    for group in same.values():
        if stuck_at and not single_output_stem(group):
            continue
        for site in group[1:]:
            for edge in (0, 1):
                union(2 * group[0] + edge, 2 * site + edge)
    if through_cells:
        index = {site: number for number, site in enumerate(sites)}
        for statement in statements:
            info = logic.get(statement[1])
            if info is None or len(info.get("outputs", ())) != 1 or info.get("three_state_inputs"):
                continue
            output, = info["outputs"]
            source, flip = info.get("buffer_outputs", {}).get(output), 0
            if source is None:
                source, flip = info.get("inverter_outputs", {}).get(output), 1
            instance = statement[2].lstrip("\\").strip()
            one, other = index.get(f"{instance}.{source}"), index.get(f"{instance}.{output}")
            if source is not None and one in chosen and other in chosen:
                for edge in (0, 1):
                    union(2 * one + edge, 2 * other + (edge ^ flip))
    return [find(fault) for fault in range(2 * len(sites))], selections


def _excitation_window(native, controls, shift_value, times):
    """Rows (start, end) of the program: `start` is the capture after the first scan load that sets
    every scan cell, by which every tester input has been driven; `end` is the next load's start
    (None: the program's end). From `start` on, a replay from power-up and one after either scan
    preload of a fault's replay hold the same state."""
    from bisect import bisect_left

    import serial_scan_stil

    chains = native.get("scan_chains", ())
    if len(chains) != 1 or not chains[0]["cells"] or list(map(_name, chains[0]["clocks"])) != [controls["clock"]]:
        raise ValueError("needs one scan chain clocked by the documented scan clock")
    roles = {_name(signal["name"]): signal["role"] for signal in native["signals"]}
    clock, enable, scan_in = controls["clock"], controls["scan_enable"], controls["scan_in"]
    active = "U" if shift_value else "D"
    inputs = {pin for pin, role in roles.items() if role == "In"}
    level, driven, shifting, shifts, start = {}, set(), False, 0, None
    for begin, _, events, _, _ in serial_scan_stil._cycle_events(native, roles):
        for _, pin, action, _ in events:
            if pin == clock and action == "U":
                shift = level.get(enable) == active
                row = bisect_left(times, int(begin * 1000))
                if start is None and shifting and not shift and shifts >= len(chains[0]["cells"]) and driven == inputs:
                    start = row
                elif start is not None and shift and not shifting:
                    return start, row
                if shift and not shifting:
                    shifts = 0
                if shift and scan_in in level:
                    shifts += 1
                shifting = shift
            if pin in inputs and action in ("D", "U"):
                level[pin] = action
                driven.add(pin)
    if start is None:
        raise ValueError("no scan load sets every scan cell after every tester input is driven")
    return start, None


def _excitation_bench(source, facts, signals, start, end):
    """The serial control bench that also records the values and changes of each monitored net,
    without changing the simulation: in the fault-free program's rows from `start` (in a chunk,
    the rows it owns), and with +EXCITE_ONLY in rows [0, end) after each of the two scan preloads
    a fault's replay starts from. EXCITATION <net> <bits>: changed to 1, changed to 0, held X or
    Z, held 1, held 0."""
    rows, (r0, r1, r2) = facts["rows"], facts["walk_rows"]
    lines = source.split("\n")

    def at(old):
        if lines.count(old) != 1:
            raise ValueError(f"The STIL replay bench changed shape near {old!r}")
        return lines.index(old)

    count = len(signals)
    held = "({0} === 1'b1 ? 5'b{1}10 : {0} === 1'b0 ? 5'b{2}01 : 5'b00100)"
    monitors = [f"reg [4:0] excitation [0:{count - 1}];", "reg excite = 0;",
                f"integer excite_lo = {start}, excite_hi = {rows}, excite_net;", "task excite_sample; begin"]
    monitors += [f"excitation[{j}] = excitation[{j}] | {held.format(signal, '000', '000')};"
                 for j, signal in enumerate(signals)]
    monitors += ["end endtask", "always @(row) if (excite && row == excite_lo) excite_sample;"]
    monitors += [f"always @({signal}) if (excite && row >= excite_lo && row < excite_hi) "
                 f"excitation[{j}] = excitation[{j}] | {held.format(signal, '100', '010')};"
                 for j, signal in enumerate(signals)]
    monitors += ["task excite_report; begin",
                 f"for (excite_net = 0; excite_net < {count}; excite_net = excite_net + 1)",
                 '$display("EXCITATION %0d %b", excite_net, excitation[excite_net]);',
                 '$display("EXCITATION_DONE %0d %0d", excite_lo, excite_hi);', "end endtask"]
    begin = at("initial begin")
    lines[begin:begin + 1] = [*monitors, "initial begin",
                              f"for (excite_net = 0; excite_net < {count}; excite_net = excite_net + 1) "
                              "excitation[excite_net] = 0;"]
    first = at('if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;')
    lines[first:first] = [
        'if ($test$plusargs("EXCITE_ONLY")) begin',
        f"fault = -2; excite_hi = {rows if end is None else end};",
        "for (state = 0; state < 2; state = state + 1) begin",
        f"quiet = 1; {facts['warm']}walk(state ? {r1} : {r0}, state ? {r2} : {r1}, 0);",
        "excite_lo = 0; excite = 1; excite_sample; walk(0, excite_hi, 0); excite = 0;",
        "end",
        'excite_report; $display("EXCITE_ONLY_DONE"); $finish(0); end']
    scored = at("quiet = 0; checks = 0; errors = 0; hit_hard = 0; hit_soft = 0;")
    lines[scored] += " excite = fault < 0;"
    after = at("if (state) hard1 = hit_hard; else begin hard0 = hit_hard; first = row; end")
    lines[after] = "excite = 0; " + lines[after]
    report = at('$display("FAULT_GRADE %0d %0d %0d %0d %0d %0d %0d", fault, hard0, hard1, soft_any, first, checks, errors);')
    lines[report + 1:report + 1] = ["if (fault < 0) excite_report;"]
    return "\n".join(lines)


def _monitored_control(report, facts, directory, source, bench, ranges, golden_checks, run_whole, flags, netlist,
                       models, iverilog, vvp, plusargs):
    """([monitored control logs], None) when the monitored build replays the fault-free program with
    no mismatch and as many compares as the grading build's control, chunked as that control was;
    otherwise (None, why). Its logs never stand in for the grading build's control."""
    if report.get("serial_control_chunks"):
        own = {**facts, "chunk_controls": []}
        try:
            record, issue = _chunked_serial_control(source, own, ranges, directory, flags, netlist, models, iverilog,
                                                    vvp, plusargs, tag="_excite")
        except (OSError, ValueError) as exc:
            record, issue = None, str(exc)
        logs = [directory / f"serial_control_excite_{index}.log" for index in range(len(ranges))]
        errors = sum(count for count, _ in own["chunk_controls"])
        short = any(incomplete for _, incomplete in own["chunk_controls"])
    else:
        _, records = run_whole()
        record, issue = (records[0] if records else None), "no complete transcript"
        logs = [directory / "excite_-1_-1.log"]
        errors, short = 0, False
        if record and facts.get("row_checks") is not None:
            errors, short = _scan_control(logs[0].read_text(errors="replace"), facts["rows"],
                                          facts["row_checks"][-1], len(facts["times_ps"]))
    if record is None:
        return None, f"the monitored control build did not complete: {issue}"
    if int(record[6]) or errors or short or int(record[5]) != golden_checks:
        return None, (f"the monitored control build does not match the grading build's control ({record[5]} compares, "
                      f"{max(int(record[6]), errors)} mismatches, against {golden_checks} compares)")
    return logs, None


def _excitation_reduction(excitation, facts, binary, directory, logs, vvp, plusargs, model, sites, selections):
    """(faults never excited, None) from the monitored control runs that just passed, or ([], why)."""
    count = len(excitation["signals"])
    process = subprocess.run([vvp, "-n", str(binary), *plusargs[:1], "+FIRST=-1", "+LAST=-1", *plusargs[1:],
                              "+EXCITE_ONLY"], capture_output=True, text=True)
    (directory / "excitation_preload.log").write_text(process.stdout + process.stderr)
    end = facts["rows"] if excitation["end"] is None else excitation["end"]
    preload = None
    if (not process.returncode and "EXCITE_ONLY_DONE" in process.stdout.splitlines()
            and not any(_VVP_ERROR_RE.search(text) for text in (process.stdout, process.stderr))):
        preload = _excitation_flags(process.stdout, count)
    runs = [_excitation_flags(path.read_text(errors="replace"), count) for path in logs]
    covered = excitation["start"]
    for low, high in sorted(run[1] for run in runs if run):
        if low < high and low <= covered:
            covered = max(covered, high)
    if None in runs or preload is None or preload[1] != (0, end) or covered < facts["rows"]:
        return [], "the monitored control runs did not record every row"
    bits = [0] * count
    for flags, _ in [*runs, preload]:
        bits = [one | other for one, other in zip(bits, flags)]
    return not_excited_faults(model, sites, selections, bits), None


def _excitation_flags(log, count):
    """[bits of each monitored net] and the (first, end) rows one monitored run recorded, or None."""
    flags, window = {}, None
    for line in log.splitlines():
        if match := re.fullmatch(r"EXCITATION (\d+) ([01]{5})", line):
            flags[int(match[1])] = int(match[2], 2)
        elif match := re.fullmatch(r"EXCITATION_DONE (\d+) (\d+)", line):
            window = (int(match[1]), int(match[2]))
    if window is None or sorted(flags) != list(range(count)):
        return None
    return [flags[net] for net in range(count)], window


def not_excited_faults(model, sites, selections, flags):
    """The faults whose faulty circuit is the fault-free circuit in every monitored replay: a
    slow-to-rise (slow-to-fall) fault whose every assignment never changes to 1 (to 0) nor to X/Z;
    a stuck-at-v fault whose net only ever holds v. `flags` are `_excitation_bench`'s bits, one per
    entry of `selections` for transition faults, one per site for stuck-at faults."""
    if model == "transition":
        seen = {}
        for (_, numbers), bits in zip(selections, flags, strict=True):
            for site in numbers:
                seen[site] = seen.get(site, 0) | bits
        return sorted(2 * site + edge for site, bits in seen.items() for edge, mask in ((0, 0b10100), (1, 0b01100))
                      if not bits & mask)
    return sorted(2 * site + value for site, bits in enumerate(flags) for value, mask in ((0, 0b00110), (1, 0b00101))
                  if not bits & mask)


NOT_EXCITED_LABEL = "undetected, not excited by the program"
# The not-excited source the static screen books (small_delay_screen); the monitored control is another.
HELD_SOURCE = "held by the program"


def screen_kept(report):
    """Whether the static screen kept faults of this grade from simulation: slack-screened ones, or
    ones booked as held by the program. The monitored not-excited control is not the screen."""
    return bool(report.get("sta_screened_fault_ids")) or any(
        item.get("source") == HELD_SOURCE and item.get("applied") and item.get("faults")
        for item in (report.get("not_excited") or {}).get("sources", ()))


def book_not_excited(report, faults, *, source, rule=None, why=None):
    """Record faults the program never excites, the one field every source writes: their IDs join
    `report["not_excited_fault_ids"]` (not simulated, graded undetected, kept in the population and
    the denominator) and `report["not_excited"]` lists each source with its count and rule. With
    `why` the source did not apply and adds no fault."""
    entry = ({"source": source, "applied": True, "faults": len(faults), **({"rule": rule} if rule else {})}
             if why is None else {"source": source, "applied": False, "why": why})
    booked = report.setdefault("not_excited", {"label": NOT_EXCITED_LABEL, "sources": []})
    booked["sources"].append(entry)
    ids = set(report.get("not_excited_fault_ids", ())) | (set(faults) if why is None else set())
    report["not_excited_fault_ids"] = sorted(ids)
    booked["faults"] = len(ids)
    return report


def _reference(site, ports, branches=None):
    if branches and site in branches:
        return "dut." + branches[site]
    names = {port["name"] for port in ports}
    base = re.sub(r"\[\d+\]$", "", site)
    if base in names:
        return "dut." + _ident(site)
    instance, pin = site.rsplit(".", 1)
    return f"dut.{_ident(instance)}.{_ident(pin)}"


def scan_preload_cycles(native, value, compare=False):
    """Tester cycles that load every scan chain with `value`, built from the
    program's own first complete shift: the clock-pulse cycle, preceded by the
    cycle that applies the scan-in data when the pulse cycle does not apply it
    before its clock rise. Each scan-in is forced to `value`; the unit repeats
    once per cell of the longest chain. With `compare`, each scan-out strobe
    of the unit expects `value` (a read-back of a chain already loaded with it);
    otherwise the unit has no compares."""
    from native_stil_readback import _time

    chains = native.get("scan_chains") or []
    if not chains:
        return []
    clocks = {clock for chain in chains for clock in chain.get("clocks", [])}
    scan_ins = {chain["scan_in"] for chain in chains}
    scan_outs = {chain["scan_out"] for chain in chains}
    cycles = [cycle for cycle in native["cycles"] if not cycle.get("iddq") and "pins" in cycle]

    def events(cycle, names, kinds):
        return [(pin["name"], event) for pin in cycle["pins"] if pin["name"] in names
                for event in pin.get("events") or [] if event["event"] in kinds]

    pulse = next((index for index, cycle in enumerate(cycles) if events(cycle, clocks, ("U",))), None)
    if pulse is None:
        return []
    rise = min(_time(event["time"]) for _, event in events(cycles[pulse], clocks, ("U",)))
    data = events(cycles[pulse], scan_ins, ("U", "D"))
    if data and all(_time(event["time"]) < rise for _, event in data):
        unit = [cycles[pulse]]
    elif pulse > 0 and events(cycles[pulse - 1], scan_ins, ("U", "D")):
        unit = [cycles[pulse - 1], cycles[pulse]]
    else:
        return []
    force, strobe = ("U", "H") if value else ("D", "L")
    built = []
    for cycle in unit:
        pins = []
        for pin in cycle["pins"]:
            kept = [event for event in pin.get("events") or [] if event["event"] in ("U", "D")]
            if pin["name"] in scan_ins:
                kept = [{**event, "event": force} for event in kept]
            if compare and pin["name"] in scan_outs:
                kept = [{**event, "event": strobe} for event in pin.get("events") or []
                        if event["event"] in ("H", "L", "X")]
            pins.append({**pin, "events": kept})
        built.append({**cycle, "pins": pins})
    return built * max(chain["length"] for chain in chains)


def bench(native, top, ports, sites, table_path, branches=None, *, pad_inputs=None, netlist_text=None,
          fresh=False, model="stuck_at", warm_up=True):
    """The STIL timed-replay bench of serial_scan_stil, with a fault loop around it.

    The pin events, their times and the compares are exactly those of the flow's
    STIL replay. Per fault, the program is graded twice: once after a fault-free
    run of the program that ends with every scan cell loaded with 0, once with 1
    (state a tester can establish through the chain). Each pass records whether
    a compare saw the opposite value (hard) or only X/Z (soft). With `fresh`
    (and for bridged pads) each fault is one simulation from time zero instead.
    A `transition` fault is selected in the netlist of `transition_netlist`
    instead of forced.

    `warm_up=False` (only when the scan load sets every state element,
    scan_load_sets_all_state) replaces each fault's fault-free run of the
    program by setting every tester input to its value at the program's end:
    the scan load that follows then reaches the same state.
    """
    from bisect import bisect_left
    from decimal import Decimal
    from types import SimpleNamespace
    import serial_scan_stil

    program = [cycle for cycle in native["cycles"]]
    load0, load1 = scan_preload_cycles(native, 0), scan_preload_cycles(native, 1)
    verify0, verify1 = scan_preload_cycles(native, 0, compare=True), scan_preload_cycles(native, 1, compare=True)
    combined = {**native, "cycles": program + load0 + load1 + verify0 + verify1}
    pins = [SimpleNamespace(name=port["name"], direction=port["direction"], left=port["left"],
                            right=port["right"], ranged=port["left"] is not None) for port in ports]
    times = []
    # Index by the bench's one-past-the-event row, including both readbacks.
    row_checks = array("I", [0]) if native.get("scan_chains") and not fresh else None
    source, facts = serial_scan_stil.timed_bench(combined, top, pins, {}, table_path,
                                                 module="production_fault_grade_tb",
                                                 pad_inputs=pad_inputs, netlist_text=netlist_text,
                                                 row_times_ps=times, row_checks=row_checks)
    fresh = fresh or bool(facts.get("bridged_pads"))
    if fresh and (load0 or load1 or verify0 or verify1):
        combined = native
        load0 = verify0 = []
        times.clear()
        source, facts = serial_scan_stil.timed_bench(native, top, pins, {}, table_path,
                                                     module="production_fault_grade_tb",
                                                     pad_inputs=pad_inputs, netlist_text=netlist_text,
                                                     row_times_ps=times)
    from native_stil_readback import _time
    preload = len(load0)
    boundaries = {len(program) + n * preload for n in range(4)}
    edges, start = {}, Decimal(0)
    for index, cycle in enumerate(combined["cycles"]):
        if index in boundaries:
            edges[index] = bisect_left(times, start * 1000)
        if not cycle.get("iddq") and "pins" in cycle:   # statements between cycles take no time
            start += _time(cycle["period"])
    r0, r1, r2, r3 = (edges.get(len(program) + n * preload, len(times)) for n in range(4))
    r4 = len(times)
    lines = source.split("\n")

    def replace(old, new):
        if lines.count(old) != 1:
            raise ValueError(f"The STIL replay bench changed shape near {old!r}")
        index = lines.index(old)
        lines[index:index + 1] = new

    replace("integer checks=0, errors=0, row;",
            ["integer checks=0, errors=0, row, fault, fault_first, fault_last, hit_hard, hit_soft, quiet=0,",
             "  state, hard0, hard1, soft_any, first, last;"])
    replace("begin checks=checks+1; if (actual !== expected) begin errors=errors+1;",
            ["begin if (!quiet) begin checks=checks+1;",
             "if (actual === ~expected) hit_hard=1; else if (actual !== expected) hit_soft=1;",
             "if (actual !== expected) begin errors=errors+1; if (fault < 0)"])
    replace("end end endtask", ["end end end endtask"])
    loop = f"for (row=0; row<{facts['rows']}; row=row+1) begin"
    head = lines.index(loop)
    tail = lines.index('$display("STIL_TIMED_REPLAY rows=%0d checks=%0d errors=%0d", row, checks, errors);')
    body = lines[head + 1:tail - 1]
    task = ["task walk(input integer from, input integer to, input integer stop_on_hit);",
            "begin for (row=from; row<to && !(stop_on_hit && hit_hard); row=row+1) begin", *body, "end end endtask"]
    warm = "walk(0, %d, 0); " % r0 if warm_up else _program_end_inputs(body, table_path, r0)
    lines[head:tail] = [
        'if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;',
        'if (!$value$plusargs("LAST=%d", fault_last)) fault_last = -1;',
        "for (fault = fault_first; fault <= fault_last; fault = fault + 1) begin",
        "hard0 = 0; hard1 = 0; soft_any = 0;",
        "for (state = 0; state < ((fault < 0) ? 1 : 2); state = state + 1) begin",
        "if (fault >= 0) begin quiet = 1; %swalk(state ? %d : %d, state ? %d : %d, 0); inject(fault); end"
        % (warm, r1, r0, r2, r1),
        "quiet = 0; checks = 0; errors = 0; hit_hard = 0; hit_soft = 0;",
        "walk(0, %d, fault >= 0);" % r0,
        "if (state) hard1 = hit_hard; else begin hard0 = hit_hard; first = row; end",
        "soft_any = soft_any | hit_soft;",
        "if (fault >= 0) remove(fault);",
        "end",
        "if (fault < 0) begin",
        # The fault-free scan loads read back: load 0 then shift 0 expecting 0, same for 1.
        "quiet = 1; walk(%d, %d, 0); quiet = 0; walk(%d, %d, 0);" % (r0, r1, r2, r3),
        "quiet = 1; walk(%d, %d, 0); quiet = 0; walk(%d, %d, 0);" % (r1, r2, r3, r4),
        "hard1 = hard0; end",
        '$display("FAULT_GRADE %0d %0d %0d %0d %0d %0d %0d", fault, hard0, hard1, soft_any, first, checks, errors);',
        "end"]
    if fresh:
        # Only one scored program per simulator process. Never warm up, restore
        # tester pins, or re-use DUT state from an earlier replay.
        replace("if (actual === ~expected) hit_hard=1; else if (actual !== expected) hit_soft=1;",
                ["if (actual === ~expected) begin if (!hit_hard) first = at + 1; hit_hard = 1; end",
                 "else if (actual !== expected) hit_soft=1;"])
        start = lines.index('if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;')
        end = lines.index("$finish;", start)
        lines[start:end] = [
            'if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;',
            'if (!$value$plusargs("LAST=%d", fault_last)) fault_last = -1;',
            'if (fault_first != fault_last) $fatal(1, "Bridged replay requires one fault per simulator");',
            'fault = fault_first; hit_hard = 0; hit_soft = 0; first = 0;',
            'if (fault >= 0) inject(fault);',
            f'walk(0, {r0}, fault >= 0);',
            '$display("FAULT_GRADE %0d %0d %0d %0d %0d %0d %0d", fault, hit_hard, hit_hard, hit_soft, first, checks, errors);',
        ]
    if model == "transition":
        tasks = ["task inject(input integer f); dut.__tf_fault = f; endtask",
                 "task remove(input integer f); dut.__tf_fault = -1; endtask", *task]
    else:
        tasks = ["task inject(input integer f); case (f)"]
        for number, site in enumerate(sites):
            for polarity in (0, 1):
                tasks.append(f"{2 * number + polarity}: force {_reference(site, ports, branches)} = 1'b{polarity};")
        tasks += ["default: ; endcase endtask", "task remove(input integer f); case (f)"]
        tasks += [f"{2 * number}, {2 * number + 1}: release {_reference(site, ports, branches)};"
                  for number, site in enumerate(sites)]
        tasks += ["default: ; endcase endtask", *task]
    begin = lines.index("initial begin")
    lines[begin:begin] = tasks
    pin_names = sorted(json.loads(item["name"]) for item in native["signals"])
    return "\n".join(lines), {"rows": r0, "times_ps": times, "pin_names": pin_names,
                               "row_checks": None if fresh else row_checks,
                               "walk_rows": (r0, r1, r2), "warm": warm,
                               **({"fresh_replay": True} if fresh else {}),
                               "preload_cycles": preload, "readback_strobes": sum(
                                   1 for cycle in verify0 for pin in cycle["pins"] for event in pin["events"]
                                   if event["event"] in ("H", "L"))}


def _program_end_inputs(walk_body, table_path, rows):
    """Verilog that sets every tester input to its last driven value in rows [0, rows) of the
    replay table: the input state the fault-free program leaves (an input it never drives keeps
    its value, as after that program)."""
    drives = re.findall(r"case \(events\[row\]\[(\d+):(\d+)\]\) 4'd1: (.+?)=1'b0; 4'd2: \3=1'b1;",
                        "\n".join(walk_body))
    with Path(table_path).open() as stream:
        words = [line.strip() for _, line in zip(range(rows), stream)]
    if len(words) != rows:
        raise ValueError("The replay table is shorter than the program")
    statements = []
    for _high, low, pin in drives:
        digit = int(low) // 4
        last = next((code for code in (int(word[len(word) - 1 - digit], 16) for word in reversed(words))
                     if code in (1, 2)), None)
        if last is not None:
            statements.append(f"{pin}=1'b{last - 1}; ")
    return "".join(statements)


def _serial_control_ranges(native, controls, shift_value, times, rows, jobs):
    """Plan owned serial row ranges with two full loads before each restart.

    The preceding chunk also plays the first owned load of the next chunk:
    that load shifts out the second warm-up capture.
    """
    from bisect import bisect_left

    import serial_scan_stil

    if len(native.get("scan_chains", ())) != 1:
        return []
    chain = native["scan_chains"][0]
    if not chain["cells"] or list(map(_name, chain["clocks"])) != [controls["clock"]]:
        return []
    roles = {_name(signal["name"]): signal["role"] for signal in native["signals"]}
    clock, enable = controls["clock"], controls["scan_enable"]
    scan_in, scan_out = controls["scan_in"], controls["scan_out"]
    if (roles.get(scan_in) != "In" or roles.get(scan_out) != "Out"
            or _name(chain["scan_in"]) != scan_in or _name(chain["scan_out"]) != scan_out):
        return []
    active = "U" if shift_value else "D"
    inputs = {pin for pin, role in roles.items() if role == "In"}
    level, driven = {}, set()
    starts, unload_ends, full_loads, unload_checks = [0], {}, {}, {}
    warm_starts, scan_drive = [0], None
    shifting, shifts, checks = None, 0, 0
    group = 0
    for start, _, events, _, _ in serial_scan_stil._cycle_events(native, roles):
        for _, pin, action, _ in events:
            if pin == clock and action == "U":
                shift = level.get(enable) == active
                if shift and shifting is False:
                    starts.append(bisect_left(times, int(start * 1000)))
                    # A pulse can sample scan-in from a preceding drive cycle.
                    # Replay that cycle for warm-up only, without moving ownership.
                    warm_starts.append(bisect_left(times, int(scan_drive * 1000))
                                       if scan_drive is not None else starts[-1])
                    group += 1
                    shifts, checks, driven = 0, 0, set()
                elif not shift and shifting:
                    unload_ends[group] = bisect_left(times, int(start * 1000))
                    full_loads[group] = shifts >= len(chain["cells"]) and driven == inputs
                    unload_checks[group] = checks
                if shift and scan_in in level:
                    shifts += 1
                shifting = shift
            if pin in inputs and action in ("D", "U"):
                if pin == scan_in:
                    scan_drive = start
                level[pin] = action
                driven.add(pin)
            elif pin == scan_out and action in ("L", "H"):
                checks += 1
    # The final group only unloads, without launching another capture.
    patterns = len(starts) - 1
    if not shifting or patterns < 4 or starts[-1] >= rows:
        return []
    jobs = min(jobs, patterns // 2)
    cuts = [index * patterns // jobs for index in range(jobs + 1)]
    result = []
    for left, right in zip(cuts, cuts[1:]):
        if left and not (full_loads.get(left - 2) and full_loads.get(left - 1)
                         and unload_checks.get(left, 0) >= len(chain["cells"])):
            return []
        tail = right == patterns
        end = rows if tail else starts[right]
        stop = rows if tail else unload_ends[right]
        begin, compare = warm_starts[max(0, left - 2)], starts[max(0, left - 1)]
        if not begin <= compare <= starts[left] < end <= stop:
            return []
        result.append((begin, compare, starts[left], end, stop))
    return result


def _serial_chunk_bench(source, rows, table_rows, capacity, directory, tables):
    """Use the original serial walk and readback with local replay tables."""
    original = directory / "events.hex"
    source = re.sub(r"(reg \[\d+:0\] (?:events|waits) \[0:)\d+(\];)",
                    rf"\g<1>{capacity - 1}\2", source)
    source = source.replace("integer checks=0", """integer control_id, lo, hi, owned_lo, owned_hi;
integer head_lo, head_hi, tail_lo;
reg [63:0] control_epoch;
reg [8*1024-1:0] event_path, wait_path;
integer checks=0""", 1)
    source = source.replace("events[row]", "events[row-lo]").replace("waits[row]", "waits[row-lo]")
    source = source.replace(f'$readmemh("{original}", events);\n$readmemh("{original.with_suffix(".waits")}", waits);',
        f'''if (!$value$plusargs("CONTROL_ID=%d", control_id)
             || !$value$plusargs("CONTROL_LO=%d", lo) || !$value$plusargs("CONTROL_HI=%d", hi)
             || !$value$plusargs("OWNED_LO=%d", owned_lo) || !$value$plusargs("OWNED_HI=%d", owned_hi)
             || !$value$plusargs("HEAD_LO=%d", head_lo) || !$value$plusargs("HEAD_HI=%d", head_hi)
             || !$value$plusargs("TAIL_LO=%d", tail_lo) || !$value$plusargs("CONTROL_EPOCH=%d", control_epoch))
             $fatal(1, "Missing serial control range");
        $sformat(event_path, "{tables}/%0d.hex", control_id);
        $sformat(wait_path, "{tables}/%0d.waits", control_id);
        $readmemh(event_path, events, 0, (owned_hi == {rows} ? {table_rows} : hi)-lo-1);
        $readmemh(wait_path, waits, 0, (owned_hi == {rows} ? {table_rows} : hi)-lo-1);
        if (control_epoch) #(control_epoch / 1000.0);'''
        + (f"\nif (excite_lo < owned_lo) excite_lo = owned_lo; if (owned_hi != {rows}) excite_hi = owned_hi;"
           if "integer excite_lo" in source else ""), 1)
    source = source.replace(f"walk(0, {rows}, fault >= 0);", "walk(lo, hi, 0);", 1)
    source = source.replace("if (fault < 0) begin\n", f"if (fault < 0 && owned_hi == {rows}) begin\n", 1)
    return source.replace("begin if (!quiet) begin checks=checks+1;", f'''begin
    if (!quiet && ((at >= head_lo && at < head_hi) || (at >= tail_lo && at < hi)))
        $display("SERIAL_OVERLAP %0d %0d %b %b", at, pin, expected, actual);
    if (!quiet && at >= owned_lo && (at < owned_hi || owned_hi == {rows})) begin checks=checks+1;''', 1)


def _serial_chunk_tables(directory, tables, index, begin, end):
    for extension in ("hex", "waits"):
        table = directory / f"events.{extension}"
        with table.open("rb") as original:
            width = len(original.readline())
            original.seek(begin * width)
            with (tables / f"{index}.{extension}").open("wb") as local:
                remaining = (end - begin) * width
                while remaining:
                    block = original.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise ValueError(f"Short serial control table: {table.name}")
                    local.write(block)
                    remaining -= len(block)


def _merge_serial_controls(parts, ranges):
    """Reduce native owned counts only after both sides of each overlap agree."""
    if (ranges[0][2] != 0 or any(left[3] != right[2] for left, right in zip(ranges, ranges[1:]))):
        return None, "owned serial row ranges are not contiguous"
    checks = 0
    preceding = None
    for index, ((record, overlap), (_, compare, _, _, stop)) in enumerate(zip(parts, ranges, strict=True)):
        if record[1:4] != ("0", "0", "0") or int(record[4]) != stop or int(record[6]):
            return None, f"chunk {index} reported a mismatch or an incomplete walk"
        if index:
            head = [strobe for row, strobe in overlap if compare <= row < ranges[index - 1][4]]
            if not head or head != preceding:
                return None, f"chunk {index} differs in the second warm-up or its unload"
        if index + 1 < len(ranges):
            preceding = [strobe for row, strobe in overlap if ranges[index + 1][1] <= row < stop]
        checks += int(record[5])
    return ("-1", "0", "0", "0", str(ranges[-1][3]), str(checks), "0"), ""


def _chunked_serial_control(source, facts, ranges, directory, flags, netlist, models, iverilog, vvp, plusargs, tag=""):
    with tempfile.TemporaryDirectory(prefix=f"serial_control{tag}_", dir=directory) as tables:
        return _run_serial_controls(source, facts, ranges, directory, Path(tables), flags, netlist, models,
                                    iverilog, vvp, plusargs, tag)


def _run_serial_controls(source, facts, ranges, directory, tables, flags, netlist, models, iverilog, vvp, plusargs,
                         tag=""):
    rows, table_rows = facts["rows"], len(facts["times_ps"])
    capacity = max((table_rows if end == rows else stop) - start for start, _, _, end, stop in ranges)
    source = _serial_chunk_bench(source, rows, table_rows, capacity, directory, tables)
    tb = directory / f"serial_control{tag}_tb.v"
    binary = tables / "serial_control.vvp"
    tb.write_text(source)
    built = subprocess.run([iverilog, *flags, "-o", str(binary), "-s", "production_fault_grade_tb",
                            str(tb), str(netlist), *map(str, models)], capture_output=True, text=True)
    (directory / f"compile_serial_control{tag}.log").write_text(built.stdout + built.stderr)
    if built.returncode:
        return None, "chunked serial control did not compile"
    finish = re.compile(re.escape(f"{tb}:{source.splitlines().index('$finish;') + 1}")
                        + r": \$finish called at [0-9]+ \([^()]+\)")

    def run(item):
        index, (start, compare, owned, end, stop) = item
        _serial_chunk_tables(directory, tables, index, start, table_rows if end == rows else stop)
        head_end = ranges[index - 1][4] if index else 0
        tail = ranges[index + 1][1] if index + 1 < len(ranges) else stop
        epoch = facts["times_ps"][start - 1] if start else 0
        command = [vvp, "-n", str(binary), *plusargs, "+FIRST=-1", "+LAST=-1", f"+CONTROL_EPOCH={epoch}",
                   f"+CONTROL_ID={index}", f"+CONTROL_LO={start}", f"+CONTROL_HI={stop}",
                   f"+OWNED_LO={owned}", f"+OWNED_HI={end}", f"+HEAD_LO={compare}",
                   f"+HEAD_HI={head_end}", f"+TAIL_LO={tail}"]
        process = subprocess.run(command, capture_output=True, text=True)
        transcript = process.stdout + process.stderr
        (directory / f"serial_control{tag}_{index}.log").write_text(transcript)
        if "FAULT_GRADE" in transcript or "STIL_" in transcript:
            last = table_rows if end == rows else end
            checks = facts["row_checks"][last] - facts["row_checks"][owned]
            facts.setdefault("chunk_controls", []).append(
                _scan_control(transcript, stop, checks, table_rows if end == rows else stop))
        records = _completed_vvp_records(process, (-1, -1), finish)
        if not records or any(line.startswith("Timing violation:") for line in transcript.splitlines()):
            return None
        overlap = [(int(match[1]), match[0]) for match in re.finditer(
            r"^SERIAL_OVERLAP (\d+) \d+ [01] [01xz]$", transcript, re.M)]
        return records[0], overlap

    with ThreadPoolExecutor(max_workers=len(ranges)) as pool:
        parts = list(pool.map(run, enumerate(ranges)))
    if any(part is None for part in parts):
        return None, "a chunk had an incomplete Icarus transcript or a timing violation"
    record, issue = _merge_serial_controls(parts, ranges)
    if record and int(record[5]):
        # The canonical log keeps the native annotation diagnostics. The
        # original golden record fields are reduced from the owned portions.
        log = (directory / f"serial_control{tag}_0.log").read_text()
        log = re.sub(r"^SERIAL_OVERLAP .*\n", "", log, flags=re.M)
        log = re.sub(r"^FAULT_GRADE .*", "FAULT_GRADE " + " ".join(record), log, flags=re.M)
        log = re.sub(r"^STIL_TIMED_REPLAY .*", f"STIL_TIMED_REPLAY rows={table_rows} checks={record[5]} errors=0",
                     log, flags=re.M)
        log = re.sub(r"^ORACLE_TB_DONE .*", f"ORACLE_TB_DONE pass={record[5]}/{record[5]}", log, flags=re.M)
        (directory / f"vvp{tag}_-1_-1.log").write_text(log)
        return record, ""
    return None, issue or "the chunks reported no owned compares"


def scan_load_sets_all_state(netlist_text, top, logic, native, model_texts=()):
    """(True, why) when the program's scan load sets every state element of the graded netlist:
    each instance whose Liberty cell is sequential (flip-flop, latch, clock-gate latch, statetable)
    is a cell of the program's scan chains, and each instance of a cell the Liberty does not
    describe has a simulation model with no behaviour (no statement, so no effect on any net).
    Anything else (a non-scan state element, a submodule, a model with statements) keeps the
    fault-free warm-up: (False, why)."""
    scanned = {_name(cell) for chain in native.get("scan_chains") or [] for cell in chain.get("cells", [])}
    if not scanned:
        return False, "the program has no scan chain"
    behaviourless = _behaviourless_modules(model_texts)
    _, cells, *_ = _cell_graph(netlist_text, top, logic)
    for name, (cell, _pins) in sorted(cells.items()):
        info = logic.get(cell)
        if info is None:
            if cell not in behaviourless:
                return False, f"{name} ({cell}) has no Liberty description and a model with behaviour"
        elif info.get("sequential") and name not in scanned:
            return False, f"{name} ({cell}) holds state outside the scan chains"
    return True, f"every state element is one of the {len(scanned)} scan cells"


def _behaviourless_modules(model_texts):
    """Module names whose body declares ports, nets or timing only (no assignment, process,
    primitive or instance)."""
    names = set()
    for text in model_texts:
        text = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
        for name, body in re.findall(r"\bmodule\s+(\w+)\b(.*?)\bendmodule\b", text, flags=re.S):
            body = re.sub(r"\bspecify\b.*?\bendspecify\b", "", body, flags=re.S)
            body = body.split(";", 1)[1] if ";" in body else ""   # past the module header
            rest = [statement.strip() for statement in body.split(";")]
            if all(not statement or ("=" not in statement and
                                     re.match(r"(input|output|inout|wire|supply0|supply1|tri|wand|wor)\b", statement))
                   for statement in rest):
                names.add(name)
    return names


def _parallel_scan_bench(parallel_scan, native, text, top, logic, models, source, facts, directory, flags,
                         netlist, iverilog, run, bench_run, *, timed=False, range_header=False, all_hits=False,
                         keep_timing=False):
    """Switch `bench_run` to the parallel scan-load bench when it applies and its fault-free run
    matches every compare it makes; the fault_simulation record either way. `keep_timing`: a
    native timing violation or SDF error in the timed control is reported by the caller instead
    of refusing the bench."""
    controls, shift_value = parallel_scan["controls"], parallel_scan["shift_value"]
    try:
        if not logic:
            raise ValueError("no Liberty logic to identify the state elements")
        full, why = scan_load_sets_all_state(text, top, logic, native,
                                             [Path(path).read_text(errors="replace") for path in models])
        if not full:
            raise ValueError(why)
        cells = [_name(cell) for chain in native.get("scan_chains") or [] for cell in chain.get("cells", [])]
        nets = scan_chain_nets(text, top, logic, controls["scan_in"], controls["scan_out"], cells)
        plan = parallel_scan_plan(native, controls, shift_value, nets, facts["times_ps"], facts["rows"])
        parallel = parallel_bench(source, plan, nets, directory / "events.hex")
    except (ValueError, KeyError) as exc:
        return {"mode": "serial", "why": f"parallel scan load not applicable: {exc}"}
    if all_hits:
        parallel = _matrix_bench(parallel, parallel=True)
    if range_header:
        parallel = _with_fault_range_header(parallel, '$size(p_load)')
    tb = directory / "parallel_fault_grade_tb.v"
    tb.write_text(parallel)
    finish_site = f"{tb}:{parallel.splitlines().index('$finish;') + 1}"
    binary = directory / "grade_parallel.vvp"
    built = subprocess.run([iverilog, *flags, "-o", str(binary), "-s", "production_fault_grade_tb",
                            str(tb), str(netlist), *map(str, models)], capture_output=True, text=True)
    compile_transcript = built.stdout + built.stderr
    (directory / "compile_parallel.log").write_text(compile_transcript)
    record = {"mode": "serial", "patterns": len(plan["patterns"]), "scan_cells": len(nets),
              "launch_capture_ps": plan["launch_capture_ps"],
              "launch_capture_source": "the serial program's own capture cycles (expanded STIL), replayed unchanged"}
    if built.returncode:
        return {**record, "why": "the parallel scan-load bench did not compile; see compile_parallel.log"}
    previous = dict(bench_run)
    # Only the live capture windows and the unmasked unload cells compare.
    checks, stops = 0, set()
    counts = facts["row_checks"]
    for pattern in plan["patterns"]:
        _, start, end = pattern["rows"]
        for row in range(start + 1, end + 1):
            if counts[row] > counts[row - 1]:
                checks += counts[row] - counts[row - 1]
                stops.add((row, checks))
        unload = sum(value is not None for value in pattern["expect"])
        if unload:
            checks += unload
            stops.add((end, checks))
    bench_run.update(binary=binary, finish=re.compile(re.escape(finish_site) + r": \$finish called at [0-9]+ \([^()]+\)"),
                     prefix="parallel", stops=stops, checks=checks)
    if "skipped" in bench_run:
        from flow_native_verification import skipped_conditioned_timing_checks

        bench_run["skipped"] = skipped_conditioned_timing_checks(compile_transcript)
        if bench_run["skipped"]:
            record["skipped_conditioned_timing_checks"] = bench_run["skipped"]
    code, golden = run((-1, -1))
    log = (directory / "parallel_-1_-1.log").read_text()
    errors, incomplete = _scan_control(log, 0, checks, None)
    if timed and not keep_timing and any(line.startswith(("Timing violation:", "SDF ERROR:"))
                                        for line in log.splitlines()):
        bench_run.update(previous)
        return {**record, "why": "the parallel control had a native SDF error or timing violation"}
    if code or not golden or errors or incomplete or not checks:
        bench_run.update(previous)
        if errors or incomplete:
            record.update(control_errors=errors, incomplete_control=incomplete)
        return {**record, "why": "the parallel scan-load fault-free run does not match every compare it makes "
                                 f"(exit {code}, {golden[0][5] if golden else 'unknown'}/{checks} checks, "
                                 f"{errors} observed mismatches)"}
    return {**record, "mode": "parallel_scan_load", "fault_free_checks": int(golden[0][5]),
            "why": "every state element is a scan cell on a traced chain, and the parallel fault-free run "
                   "matches every compare it makes; the serial program's fault-free replay proves the tester file"}


def scan_chain_nets(netlist_text, top, logic, scan_in, scan_out, cells):
    """[(scan-input net, output net)] of each chain cell, scan-in to scan-out, traced through
    cells whose output depends on one input (buffers, an input pad's receiver): the net at the pin the chain reaches each cell on, and the cell output
    net the chain leaves it on. ValueError when the chain is not such a path (an inverter, logic,
    an assign, a pin reached on two nets, a forced net shared by two cells)."""
    _, instances, _, _, _ = _cell_graph(netlist_text, top, logic)
    readers = {}
    for name, (cell, pins) in instances.items():
        outputs = logic.get(cell, {}).get("outputs", ())
        for pin, net in pins.items():
            if pin not in outputs:
                readers.setdefault(net, []).append((name, pin))

    def reach(nets, target):
        """{net at a pin of `target`} reached from `nets` through buffers."""
        found, seen, todo = set(), set(), list(nets)
        while todo:
            net = todo.pop()
            if net in seen:
                continue
            seen.add(net)
            if target is None and net == scan_out:
                found.add(net)
            for name, pin in readers.get(net, ()):
                cell, pins = instances[name]
                if name == target:
                    found.add(net)
                    continue
                info = logic.get(cell, {})
                # an output that depends on this pin alone (a buffer, an input pad's receiver)
                todo += [pins[out] for out in info.get("outputs", ()) if out in pins and
                         (info.get("buffer_outputs", {}).get(out) == pin or set((info.get("reads") or {}).get(out) or ()) == {pin})]
        return found

    chain, source = [], [scan_in]
    for index, name in enumerate(cells):
        if name not in instances:
            raise ValueError(f"scan cell {name} is not an instance of the graded netlist")
        found = reach(source, name)
        if len(found) != 1:
            raise ValueError(f"scan cell {name} is reached on {len(found)} nets from the previous chain element")
        cell, pins = instances[name]
        outputs = [pins[out] for out in sorted(logic.get(cell, {}).get("outputs", ())) if out in pins]
        nxt = cells[index + 1] if index + 1 < len(cells) else None
        # the last cell's one output is what the unload reads (through the output pad); the
        # parallel fault-free run checks it against every unload strobe
        leaving = outputs if nxt is None and len(outputs) == 1 else [net for net in outputs if reach([net], nxt)]
        if len(leaving) != 1:
            raise ValueError(f"scan cell {name} leaves the chain on {len(leaving)} outputs")
        chain.append((found.pop(), leaving[0]))
        source = [leaving[0]]
    if len({net for net, _ in chain}) != len(chain):
        raise ValueError("two scan cells share their scan-input net")
    return chain


def parallel_scan_plan(native, controls, shift_value, chain_nets, times_ps, rows):
    """Per pattern of the serial program (serial_scan_stil.rebuild, the tester's own view): the
    scan state its load leaves, the replay rows of its last two shift cycles (rd..rf, through the
    clock fall after the load edge, where the forced state is released), of its launch/capture
    window (rf..re, up to the next shift edge) and the cell values its unload compares (all but the cell next to scan-out,
    whose first unload strobe lies in the window), with those unload strobes' times
    (`observed_ps`). ValueError when a pattern does not fit.
    The window starts after the clock has returned to rest, so setting the tester inputs there
    makes no clock edge."""
    from bisect import bisect_left, bisect_right
    import serial_scan_stil
    from native_stil_readback import _name

    rebuilt = serial_scan_stil.rebuild(native, controls, shift_value)
    cells = rebuilt["cells"]
    if len(cells) != len(chain_nets):
        raise ValueError("the chain trace and the native ScanCells differ")
    if rebuilt["duplicate_pin_records_or_events"]:
        raise ValueError("Duplicate native pin records or same-time events")
    roles = {_name(item["name"]): item["role"] for item in native["signals"]}
    clock, enable = controls["clock"], controls["scan_enable"]
    active = "U" if shift_value else "D"
    level, shifts, captures, falls = {}, [], [], []
    for _, _, events, _, _ in serial_scan_stil._cycle_events(native, roles):
        for time, name, event, _ in events:
            if roles[name] != "In" or event not in ("D", "U"):
                continue
            if name == clock and event == "U":
                edges = shifts if level.get(enable) == active else captures
                edges.append(int(time * 1000))
            elif name == clock:
                falls.append(int(time * 1000))
            level[name] = event
    patterns = []
    for pattern in rebuilt["patterns"]:
        launch = int(pattern["edge"] * 1000)
        before = bisect_left(shifts, launch)
        after = bisect_right(shifts, launch)
        next_shift = shifts[after] if after < len(shifts) else None
        capture_start = bisect_left(captures, launch)
        capture_end = bisect_left(captures, next_shift if next_shift is not None else 1 << 62)
        if before < 2 or None in pattern["load"].values():
            raise ValueError("a pattern has no complete scan load")
        last_shift = shifts[before - 1]
        last = bisect_left(times_ps, last_shift)
        if last >= len(times_ps) or times_ps[last] != last_shift:
            raise ValueError("a load edge is not a replay row")
        # The load window starts once the clock is back at rest after the previous shift edge.
        fall = bisect_right(falls, shifts[before - 2])
        rest = falls[fall] if fall < len(falls) else None
        if rest is None or rest >= last_shift:
            raise ValueError("the clock does not return to rest between the last two shift edges")
        # The forced scan state is released only after the tester's own clock fall that follows the load
        # edge: by then the edge has reached every cell through its clock path (the tester timing, not
        # the next replay row, decides it; a data change between rise and fall is not the release).
        after = bisect_right(falls, last_shift)
        fell = bisect_left(times_ps, falls[after]) if after < len(falls) else len(times_ps)
        if fell >= len(times_ps) or times_ps[fell] != falls[after]:
            raise ValueError("the clock fall after a load edge is not a replay row")
        rd, rf = bisect_right(times_ps, rest), fell + 1
        re_ = bisect_left(times_ps, next_shift) if next_shift is not None else rows
        if not rd <= last < rf <= bisect_left(times_ps, launch) < re_ <= rows:
            raise ValueError("a load or launch/capture window does not fit the replay rows")
        expect, observed = {}, []
        for cell, events in pattern["unload"].items():
            if len(events) != 1:
                raise ValueError(f"unload of {cell} has conflicting strobes")
            if cell != cells[-1]:
                expect[cell] = next(iter(events)) == "H"
                observed += pattern["unload_ps"][cell]
        patterns.append({"rows": (rd, rf, re_), "load": [pattern["load"][cell] == "1" for cell in cells],
                         "expect": [expect.get(cell) for cell in cells], "observed_ps": observed,
                         "captures": captures[capture_start:capture_end]})
    if not patterns:
        raise ValueError("the program has no capture pattern")
    spans = {b - a for pattern in patterns for a, b in zip(pattern["captures"], pattern["captures"][1:])}
    return {"cells": cells, "patterns": patterns, "launch_capture_ps": sorted(spans)}


def parallel_plan_unchecked_compares(native, controls, shift_value, start_cycle):
    """The output compares from cycle `start_cycle` on that the parallel scan-load bench of
    parallel_scan_plan makes no check of, as (time in ps, pin): every compare that is neither in a
    pattern's timed window (replay rows rf..re) nor an unload strobe whose cell value the plan
    compares at the scan cell. The rows are the serial replay's (one per distinct event time).
    ValueError when the plan does not apply."""
    from array import array
    from bisect import bisect_right
    import serial_scan_stil
    from native_stil_readback import _name

    roles = {_name(item["name"]): item["role"] for item in native["signals"]}
    times, compares = array("q"), []
    for _, _, events, _, _ in serial_scan_stil._cycle_events(native, roles):
        for time, name, event, index in events:
            ps = int(time * 1000)
            if not times or times[-1] != ps:
                times.append(ps)
            if index >= start_cycle and roles[name] == "Out" and event in ("L", "H"):
                compares.append((ps, name))
    cells = [_name(cell) for chain in native.get("scan_chains") or [] for cell in chain.get("cells", [])]
    plan = parallel_scan_plan(native, controls, shift_value, cells, times, len(times))
    windows = sorted((times[rf], times[re_] if re_ < len(times) else 1 << 62)
                     for _, rf, re_ in (pattern["rows"] for pattern in plan["patterns"]))
    starts = [start for start, _ in windows]
    observed = {ps for pattern in plan["patterns"] for ps in pattern["observed_ps"]}
    scan_out = controls["scan_out"]
    unchecked = []
    for ps, name in compares:
        at = bisect_right(starts, ps) - 1
        if at >= 0 and ps < windows[at][1]:
            continue
        if name == scan_out and ps in observed:
            continue
        unchecked.append((ps, name))
    return unchecked


def parallel_bench(serial_source, plan, chain_nets, table_path):
    """The bench that grades each fault pattern by pattern with the scan state set directly: the
    scan-input nets are forced to the pattern's load across its last shift edge (the cells
    capture it through their own clock-to-output), released at the clock fall, then the fault is
    selected and the serial program's own rows from there to the next shift edge run unchanged
    (launch, capture and their strobes at the program's timing). The cells the unload compares
    are compared directly; a hard mismatch ends that fault. Returns (source, finish line)."""
    lines = serial_source.split("\n")
    walk = lines[lines.index("task walk(input integer from, input integer to, input integer stop_on_hit);"):]
    drives = re.findall(r"case \(events\[row\]\[(\d+):(\d+)\]\) 4'd1: (.+?)=1'b0; 4'd2: \3=1'b1;",
                        "\n".join(walk[:walk.index("end end endtask") + 1]))
    patterns, width = plan["patterns"], len(chain_nets)
    marks = {pattern["rows"][0] for pattern in patterns}
    state, snapshot = {}, {}
    windows, offsets, packed_rows = [], {}, 0
    for start, _, end in sorted(pattern["rows"] for pattern in patterns):
        if windows and start <= windows[-1][1]:
            first, last = windows[-1]
            packed_rows += max(0, end - last)
            windows[-1] = (first, max(end, last))
            offsets[start] = offsets[first]
        else:
            offsets[start] = start - packed_rows
            packed_rows += end - start
            windows.append((start, end))

    table_path = Path(table_path)
    delay_path = table_path.with_suffix(".waits")
    packed_table = table_path.with_name("parallel_events.hex")
    packed_waits = packed_table.with_suffix(".waits")
    # Keep the original row number and wait for every executed event.
    # Only the parallel bench's array addresses change.
    fields = [(int(low) // 4 + 1, pin) for _, low, pin in drives]
    window = iter(windows)
    start, end = next(window)
    with (table_path.open("rb") as events, delay_path.open("rb") as waits,
          packed_table.open("wb") as event_out, packed_waits.open("wb") as wait_out):
        for index, (line, wait) in enumerate(zip(events, waits)):
            if index == end:
                following = next(window, None)
                if following is None:
                    break
                start, end = following
            if index >= start:
                event_out.write(line)
                wait_out.write(wait)
            if index in marks:
                snapshot[index] = dict(state)
            word = line.strip()
            for offset, pin in fields:
                code = word[-offset]
                if code in (ord("1"), ord("2")):
                    state[pin] = code - ord("1")

    directory = table_path.parent

    def words(bits):
        return format(sum(1 << i for i, bit in enumerate(bits) if bit), f"0{max(1, -(-len(bits) // 4))}x")

    pins = [pin for _h, _l, pin in drives]
    tables = {
        "p_load": [words(pattern["load"]) for pattern in patterns],
        "p_exp": [words([bool(value) for value in pattern["expect"]]) for pattern in patterns],
        "p_mask": [words([value is not None for value in pattern["expect"]]) for pattern in patterns],
        "p_in": [words([snapshot[pattern["rows"][0]].get(pin) == 1 for pin in pins]) for pattern in patterns],
        "p_known": [words([pin in snapshot[pattern["rows"][0]] for pin in pins]) for pattern in patterns],
        "p_rows": [format(row, "08x") for pattern in patterns
                   for row in (*pattern["rows"], offsets[pattern["rows"][0]])],
    }
    for name, values in tables.items():
        (directory / f"{name}.hex").write_text("\n".join(values) + "\n")
    ref = lambda net: "dut." + (net + " " if net.startswith("\\") else net)
    count, inputs = len(patterns), max(1, len(pins))
    tasks = [f"reg [{width - 1}:0] p_load [0:{count - 1}]; reg [{width - 1}:0] p_exp [0:{count - 1}];",
             f"reg [{width - 1}:0] p_mask [0:{count - 1}]; reg [31:0] p_rows [0:{4 * count - 1}];",
             f"reg [{inputs - 1}:0] p_in [0:{count - 1}]; reg [{inputs - 1}:0] p_known [0:{count - 1}];",
             "integer pk;",
             "task p_deposit(input integer k); begin",
             *[f"if (p_known[k][{j}]) {pin}=p_in[k][{j}];" for j, pin in enumerate(pins)],
             *[f"force {ref(si)}=p_load[k][{i}];" for i, (si, _q) in enumerate(chain_nets)],
             "end endtask", "task p_release; begin",
             *[f"release {ref(si)};" for si, _q in chain_nets],
             "end endtask", "task p_observe(input integer k, input integer at); begin",
             *[f"if (p_mask[k][{i}]) check({ref(q)},p_exp[k][{i}],at,{100000 + i});"
               for i, (_si, q) in enumerate(chain_nets)],
             "end endtask"]
    lines.insert(lines.index(walk[0]), "integer p_offset;")
    # Read the immutable packed event once after its wait, then dispatch its pin fields in order.
    word = "p_event"
    while word in serial_source:  # A task local must not shadow a tester pin.
        word += "_"
    lines.insert(lines.index(walk[0]) + 1, f"reg [$bits(events[0])-1:0] {word};")
    lines.insert(lines.index("#(waits[row] / 1000.0);") + 1, f"{word} = events[row - p_offset];")
    begin = lines.index("initial begin")
    lines[begin:begin] = tasks
    start = lines.index('if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;')
    end = lines.index("$finish;", start)
    lines[start:end] = [
        *[f'$readmemh("{directory / name}.hex", {name});' for name in tables],
        'if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;',
        'if (!$value$plusargs("LAST=%d", fault_last)) fault_last = -1;',
        "for (fault = fault_first; fault <= fault_last; fault = fault + 1) begin",
        "checks = 0; errors = 0; hit_hard = 0; hit_soft = 0; first = 0;",
        f"for (pk = 0; pk < {count} && !(fault >= 0 && hit_hard); pk = pk + 1) begin",
        "p_offset = p_rows[4*pk+3];",
        "quiet = 1; p_deposit(pk); walk(p_rows[4*pk], p_rows[4*pk+1], 0); p_release;",
        "if (fault >= 0) inject(fault);",
        "quiet = 0; walk(p_rows[4*pk+1], p_rows[4*pk+2], fault >= 0);",
        "if (!(fault >= 0 && hit_hard)) p_observe(pk, p_rows[4*pk+2]);",
        "if (hit_hard && first == 0) first = (row > p_rows[4*pk+2]) ? p_rows[4*pk+2] : row;",
        "if (fault >= 0) remove(fault);",
        "end",
        '$display("FAULT_GRADE %0d %0d %0d %0d %0d %0d %0d", fault, hit_hard, hit_hard, hit_soft, first, checks, errors);',
        "end"]
    source = "\n".join(lines)
    for array_name, original, packed in (("events", table_path, packed_table), ("waits", delay_path, packed_waits)):
        source = re.sub(rf'(^reg .* {array_name} )\[0:\d+\];$',
                        rf'\g<1>[0:{packed_rows - 1}];', source, flags=re.M)
        source = source.replace(f'$readmemh("{original}", {array_name});', f'$readmemh("{packed}", {array_name});')
    source = source.replace("events[row]", word).replace("waits[row]", "waits[row - p_offset]")
    return source


def _matrix_bench(source, *, parallel=False):
    """Emit one hard hit per compare row and initialization state."""
    source = source.replace("integer checks=0", "integer first_hard, hit_row, hit_count;\ninteger checks=0", 1)
    old = "if (actual === ~expected)"
    record = """if (fault >= 0 && actual === ~expected && at != hit_row) begin
    hit_row = at; hit_count = hit_count + 1;
    $display("FAULT_HIT %0d %0d %0d %0d %0d", fault, MATRIX_STATE, MATRIX_PATTERN, MATRIX_FIRST, MATRIX_UNLOAD);
    if (first_hard == 0) first_hard = MATRIX_FIRST;
end
"""
    state = "0" if parallel or "requires one fault per simulator" in source else "state"
    record = record.replace("MATRIX_STATE", state).replace("MATRIX_PATTERN", "pk + 1" if parallel else "0")
    record = record.replace("MATRIX_UNLOAD", "(at >= matrix_unload_row)" if parallel else "0")
    record = record.replace("MATRIX_FIRST", "((at >= matrix_unload_row) ? at : at + 1)" if parallel else "at + 1")
    if parallel:
        source = source.replace("integer pk;\n", "")
        source = source.replace("integer checks=0", "integer pk, matrix_unload_row;\ninteger checks=0", 1)
        source = source.replace("p_offset = p_rows[4*pk+3];",
                                "p_offset = p_rows[4*pk+3]; matrix_unload_row = p_rows[4*pk+2];")
    source = source.replace(old, record + old, 1)
    source = source.replace("hit_hard = 0; hit_soft = 0;",
                            "hit_hard = 0; hit_soft = 0; hit_row = -1; first_hard = 0;")
    if parallel:
        source = source.replace("checks = 0; errors = 0; hit_hard",
                                "hit_count = 0; checks = 0; errors = 0; hit_hard", 1)
        source = source.replace(" && !(fault >= 0 && hit_hard)", "")
        source = source.replace("if (!(fault >= 0 && hit_hard)) p_observe", "p_observe")
        source = source.replace("if (hit_hard && first == 0) first = (row > p_rows[4*pk+2]) ? p_rows[4*pk+2] : row;",
                                "first = first_hard;")
        source = source.replace("p_rows[4*pk+2], fault >= 0);", "p_rows[4*pk+2], 0);")
    else:
        source = source.replace("hard0 = 0; hard1 = 0; soft_any = 0;",
                                "hard0 = 0; hard1 = 0; soft_any = 0; hit_count = 0;")
        source = source.replace("fault = fault_first; hit_hard", "fault = fault_first; hit_count = 0; hit_hard")
        source = source.replace("first = row; end", "first = first_hard ? first_hard : row; end")
        # Keep the literal serial walk call used to build the fault-free chunk bench.
        source = source.replace("!(stop_on_hit && hit_hard)", "!(stop_on_hit && hit_hard && fault < 0)")
    return source.replace('$display("FAULT_GRADE', 'if (fault >= 0) $display("FAULT_HITS_END %0d %0d", fault, hit_count);\n'
                          '$display("FAULT_GRADE')


_PS = {"fs": "0.001", "ps": "1", "ns": "1000", "us": "1000000", "ms": "1000000000", "s": "1000000000000"}


def _trace(path, scope):
    """(picoseconds per tick, {name: (id, width)}, [(tick, {id: value})], last tick) of one gzip VCD scope."""
    import gzip
    from decimal import Decimal

    want, stack, names, timescale, changes, now, current = scope.split("/"), [], {}, "", [], None, {}
    with gzip.open(path, "rt", errors="replace") as stream:
        header = True
        for line in stream:
            words = line.split()
            if not words:
                continue
            if header:
                if words[0] == "$timescale" or (timescale == "$" and words[0] != "$end"):
                    timescale = "$" if words == ["$timescale"] else " ".join(w for w in words if w not in ("$timescale", "$end"))
                elif words[0] == "$scope" and len(words) >= 3:
                    stack.append(words[2])
                elif words[0] == "$upscope" and stack:
                    stack.pop()
                elif words[0] == "$var" and len(words) >= 5 and stack == want:
                    names[words[4].lstrip("\\")] = (words[3], int(words[2]))
                elif words[0] == "$enddefinitions":
                    header = False
                continue
            head = words[0]
            if head[0] == "#":
                if current:
                    changes.append((now, current))
                now, current = int(head[1:]), {}
            elif head[0] in "01xzXZ" and len(words) == 1:
                current[head[1:]] = head[0].lower()
            elif head[0] in "bB" and len(words) == 2:
                current[words[1]] = head[1:].lower()
    if current:
        changes.append((now, current))
    match = re.fullmatch(r"\s*(\d+)\s*(fs|ps|ns|us|ms|s)\s*", timescale)
    if not match:
        raise ValueError(f"The suite trace has no readable timescale: {timescale!r}")
    return Decimal(match[1]) * Decimal(_PS[match[2]]), names, changes, now or 0


def logical_ports(ports, inputs):
    """The chip pins as the tester sees them: an inout pin that the declared DUT binding
    names as a logical input (a receiver pad whose model is bidirectional; the grading
    bench drives it the same way) is an input pin. Every other pin is unchanged."""
    return [{**port, "direction": "input"} if port["direction"] == "inout" and port["name"] in inputs else port
            for port in ports]


def functional_program(traces, ports, sdc_text, clocks_s):
    """The functional production pattern set as a tester program at the chip pins.

    Each traced bench of the suite (the fault-free gate-level replay at one
    corner, dumped at the chip ports) becomes one segment, in suite order: every
    input change is a drive event at its traced time; every output is strobed
    once per rising edge of the one declared tester clock, at its SDC deadline
    (`sdc_constraints.bench_output_deadline`, the deadline the GLS bench samples
    at), expecting the traced value. An output the trace leaves X/Z at a strobe,
    or that changes exactly at it, is not compared. Returns (program, facts) in
    the `openstil-read --expand` form the grading bench reads.
    """
    from bisect import bisect_left, bisect_right
    from decimal import Decimal
    import sdc_constraints

    if len(clocks_s) != 1:
        raise ValueError(f"The functional tester program needs one declared port clock; the SDC declares {sorted(clocks_s)}.")
    (clock, period_s), = clocks_s.items()
    if any(port["direction"] not in ("input", "output") for port in ports):
        raise ValueError("The functional tester program has no bidirectional-pin model.")

    def scalars(port):
        if port["left"] is None:
            return [(port["name"], None)]
        step = -1 if port["left"] >= port["right"] else 1
        return [(f"{port['name']}[{bit}]", index) for index, bit in
                enumerate(range(port["left"], port["right"] + step, step))]
    pins = {name: (port, index) for port in ports for name, index in scalars(port)}
    ps = lambda value: format(value.normalize(), "f") + "ps"
    if clock not in pins or pins[clock][0]["direction"] != "input":
        raise ValueError(f"The declared clock {clock!r} is not a chip input pin.")
    period_ns = Decimal(str(period_s)) / Decimal("1e-9")
    offsets = {name: Decimal(str(sdc_constraints.bench_output_deadline(sdc_text, name, clock, float(period_ns))
                                 ["sample_offset_ns"])) * 1000
               for name, (port, _) in pins.items() if port["direction"] == "output"}
    signals = [{"name": json.dumps(name), "role": "In" if port["direction"] == "input" else "Out"}
               for name, (port, _) in sorted(pins.items())]
    cycles, facts = [], {"segments": [], "strobes": 0, "masked_strobes": 0, "clock": clock,
                         "period_ns": float(period_ns), "strobe_offsets_ns": {k: float(v / 1000) for k, v in offsets.items()}}
    for item in traces:
        tick, names, changes, last = _trace(item["vcd"], item["scope"])
        absent = sorted({port["name"] for port, _ in pins.values()} - names.keys())
        if absent:
            raise ValueError(f"The suite trace {item['vcd']} carries no value for chip pins {absent}.")
        ids = {port["name"]: names[port["name"]] for port, _ in pins.values()}
        history = {name: [] for name in pins}
        for time, values in changes:
            for name, (port, index) in pins.items():
                value = values.get(ids[port["name"]][0])
                if value is None:
                    continue
                width = ids[port["name"]][1]
                value = value.rjust(width, value[0] if value[0] in "xz" else "0")[-width:]
                bit = value[0 if index is None else index]
                if not history[name] or history[name][-1][1] != bit:
                    history[name].append((Decimal(time) * tick, bit))
        end = Decimal(last) * tick
        events = {name: [] for name in pins}
        for name, (port, _) in pins.items():
            if port["direction"] != "input":
                continue
            driven = False
            for time, bit in history[name]:
                if bit not in "01":
                    if driven:
                        raise ValueError(f"The suite drives {bit.upper()} on input pin {name} at {time} ps.")
                    continue
                driven = True
                events[name].append({"event": "U" if bit == "1" else "D", "time": ps(time)})
        edges = [time for (time, bit), (_, before) in zip(history[clock][1:], history[clock]) if bit == "1" and before == "0"]
        strobes = masked = 0
        for name, offset in offsets.items():
            times = [time for time, _ in history[name]]
            for edge in edges:
                at = edge + offset
                if at >= end:
                    continue
                if bisect_right(times, at) != bisect_left(times, at):
                    masked += 1
                    continue
                index = bisect_left(times, at) - 1
                bit = history[name][index][1] if index >= 0 else "x"
                if bit not in "01":
                    masked += 1
                    continue
                events[name].append({"event": "H" if bit == "1" else "L", "time": ps(at)})
                strobes += 1
        cycles.append({"period": ps(end + 1), "pins": [{"name": json.dumps(name), "events": events[name]}
                                                       for name in sorted(pins)]})
        facts["segments"].append({"trace": str(item["vcd"]), "duration_ns": float(end / 1000),
                                  "clock_edges": len(edges), "strobes": strobes, "masked_strobes": masked})
        facts["strobes"] += strobes
        facts["masked_strobes"] += masked
    if not facts["strobes"]:
        raise ValueError("The functional suite trace gives no output compare at any strobe.")
    return {"signals": signals, "cycles": cycles, "scan_chains": [], "form": "functional_suite_at_chip_pins"}, facts


def functional_parametric_frames(traces, ports, sdc_text, clocks_s, plan):
    """The pad parametric plan as an `openstil-write --frames` program for a chip without scan.

    The same measurement plan the scan route writes (`pad_parametric.measurement_plan`):
    an output measurement follows the functional suite's own clocked frames (the traced
    benches in suite order, each a frame before its first edge then one frame per rising
    edge of the declared clock, inputs as the trace applies them, outputs compared at the
    strobe) up to the first frame whose traced output is the measured value; an input measurement follows a quiet frame (the last
    frame's inputs, no clock edge) with that pin forced to the measured level.
    Returns (data, facts); ValueError when the trace is not a clocked frame program with
    one input arrival (then nothing is written).
    """
    from bisect import bisect_left, bisect_right
    from decimal import Decimal
    import sdc_constraints

    if len(clocks_s) != 1:
        raise ValueError(f"The parametric frames need one declared port clock; the SDC declares {sorted(clocks_s)}.")
    (clock, period_s), = clocks_s.items()

    def scalars(port):
        if port["left"] is None:
            return [(port["name"], None)]
        step = -1 if port["left"] >= port["right"] else 1
        return [(f"{port['name']}[{bit}]", index) for index, bit in
                enumerate(range(port["left"], port["right"] + step, step))]
    inputs = [(name, port, index) for port in ports if port["direction"] == "input" and port["name"] != clock
              for name, index in scalars(port)]
    outputs = [(name, port, index) for port in ports if port["direction"] == "output" for name, index in scalars(port)]
    period_ns = Decimal(str(period_s)) / Decimal("1e-9")
    timing = sdc_constraints.bench_input_timing(sdc_text, [name for name, _, _ in inputs], clock, float(period_ns))
    rise, arrival = Decimal(str(timing["rise_ns"])), Decimal(str(timing["input_arrival_ns"]))
    strobe = {name: Decimal(str(sdc_constraints.bench_output_deadline(sdc_text, name, clock, float(period_ns))
                                ["sample_offset_ns"])) for name, _, _ in outputs}
    if len(set(strobe.values())) != 1:
        raise ValueError("The parametric frames need one output strobe time.")
    offset = next(iter(strobe.values()))
    def segment(trace):
        """One traced bench as frames: a frame before its first edge, then one per rising edge."""
        tick, names, changes, last = _trace(trace["vcd"], trace["scope"])
        history = {}
        for time, values in changes:
            for name, port, index in [*inputs, *outputs, (clock, {"name": clock}, None)]:
                value = values.get(names[port["name"]][0])
                if value is None:
                    continue
                width = names[port["name"]][1]
                value = value.rjust(width, value[0] if value[0] in "xz" else "0")[-width:]
                bit = value[0 if index is None else index]
                if not history.get(name) or history[name][-1][1] != bit:
                    history.setdefault(name, []).append((Decimal(time) * tick / 1000, bit))
        clocked = history.get(clock, [])
        edges = [time for (time, bit), (_, before) in zip(clocked[1:], clocked) if bit == "1" and before == "0"]
        if not edges:
            raise ValueError("The traced bench has no rising edge of the declared clock.")
        late = arrival - rise if arrival >= rise else arrival - rise + period_ns
        starts = [edge for edge in edges]
        for name, _, _ in inputs:
            for time, bit in history.get(name, [])[1:]:
                if time < edges[0]:
                    continue
                if bit not in "01" or (time - late) not in set(starts):
                    raise ValueError(f"Input {name} changes at {time} ns, not at the declared input arrival of a clock cycle.")

        def value(name, time, before=False):
            items = history.get(name, [])
            times = [t for t, _ in items]
            index = (bisect_left(times, time) if before else bisect_right(times, time)) - 1
            return items[index][1] if index >= 0 else "x"
        frames = []
        first = "".join(value(name, edges[0], before=True) for name, _, _ in inputs)
        if "x" in first or "z" in first:
            raise ValueError("Inputs are not all driven before the first clock edge.")
        frames.append(("0", first, "X" * len(outputs)))
        for edge in edges:
            stimulus = "".join(value(name, edge + late) for name, _, _ in inputs)
            expected = "".join("X" if any(t == edge + offset for t, _ in history.get(name, [])) else
                               {"0": "L", "1": "H"}.get(value(name, edge + offset), "X") for name, _, _ in outputs)
            if "x" in stimulus or "z" in stimulus:
                raise ValueError("An input is undriven inside the clocked frames.")
            frames.append(("P", stimulus, expected))
        return frames

    frames, first = [], None
    for trace in traces:
        frames.extend(segment(trace))
        if first is None:
            first = frames[0][1]
        found = {item["statement"] for item in plan if "drive" in item and any(
            expected[[name for name, _, _ in outputs].index(item["pin"])] == {"0": "L", "1": "H"}[str(item["drive"])]
            for _, _, expected in frames) if item["pin"] in [name for name, _, _ in outputs]}
        if all(item["statement"] in found for item in plan if "drive" in item
               and item["pin"] in [name for name, _, _ in outputs]):
            break
    order = [name for name, _, _ in outputs]
    measures, produced, unproduced, need = {}, [], [], 0
    for item in (item for item in plan if "drive" in item):
        column = order.index(item["pin"]) if item["pin"] in order else None
        want = {"0": "L", "1": "H"}[str(item["drive"])]
        index = next((k for k, (_, _, expected) in enumerate(frames) if column is not None
                      and expected[column] == want), None)
        if index is None:
            unproduced.append(item["statement"])
            continue
        measures.setdefault(index, []).append(item["statement"])
        produced.append(item["statement"])
        need = max(need, index)
    lines = [f"{period_ns.normalize():f}ns", f"{arrival.normalize():f}ns", f"{((rise + offset) % period_ns).normalize():f}ns",
             "\t".join(["C", json.dumps(clock), f"{rise.normalize():f}ns", f"{Decimal(str(timing['fall_ns'])).normalize():f}ns"])]
    lines += ["I\t" + json.dumps(name) for name, _, _ in inputs] + ["O\t" + json.dumps(name) for name in order]
    lines += ["", "", first, ""]
    kept = frames[:need + 1] if measures else frames[:1]
    for k, (pulse, stimulus, expected) in enumerate(kept):
        lines.append("F\t" + pulse + stimulus + expected)
        lines += ["M\t" + statement for statement in measures.get(k, [])]
    quiet = kept[-1][1]
    for item in (item for item in plan if "level" in item):
        names_in = [name for name, _, _ in inputs]
        if item["pin"] not in names_in:
            unproduced.append(item["statement"])
            continue
        column = names_in.index(item["pin"])
        lines.append("F\t0" + quiet[:column] + str(item["level"]) + quiet[column + 1:] + "X" * len(order))
        lines.append("M\t" + item["statement"])
        produced.append(item["statement"])
    return "\n".join(lines) + "\n", {"frames": len(kept), "parametric_measurements": len(produced),
                                     "parametric_statements": produced, "parametric_unproduced": unproduced}


_GRADE_RE = re.compile(r"^FAULT_GRADE (-?[0-9]+) ([01]) ([01]) ([01]) ([0-9]+) ([0-9]+) ([0-9]+)$", re.M)
_RANGE_RE = re.compile(r"^FAULT_RANGE (-?\d+) (-?\d+) ([1-9]\d*) ([1-9]\d*)$", re.M)
_VVP_ERROR_RE = re.compile(r"^[ \t]*(?:\*\*[ \t]*)?(?:(?:\$?error|fatal|sdf error)\b|warning\b[^\n]*\$readmem[hb]\b)",
                           re.I | re.M)


_HIT_RE = re.compile(r"FAULT_HIT (\d+) ([01]) (\d+) ([1-9]\d*) ([01])")
_HITS_END_RE = re.compile(r"FAULT_HITS_END (\d+) (\d+)")


def _hit_lines(transcript):
    return [line for line in transcript.splitlines() if line.lstrip().startswith("FAULT_HIT")]


def _matrix_records(lines, grades, rows, prefix, *, fresh=False):
    """Check the native row population, including an explicit zero-hit record."""
    lines = iter(lines)
    for fault, hard0, hard1, _, first, _, _ in grades:
        hits = {}
        for line in lines:
            end = _HITS_END_RE.fullmatch(line)
            if end:
                if end[1] != fault or int(end[2]) != len(hits):
                    raise ValueError("Incomplete or duplicate Icarus fault hits.")
                break
            match = _HIT_RE.fullmatch(line)
            if not match or match[1] != fault:
                raise ValueError("Unexpected Icarus fault hit.")
            state, pattern, row, unload = map(int, match.groups()[1:])
            key = state, pattern, row, unload
            if (row > rows or (hits and key <= next(reversed(hits)))
                    or (prefix == "parallel" and (state != 0 or pattern == 0))
                    or (prefix != "parallel" and (pattern or unload))):
                raise ValueError("Duplicate or invalid Icarus fault hit row.")
            hits[key] = None
        else:
            raise ValueError("Missing Icarus fault hit count.")
        first_row = next((row for state, _, row, _ in hits if state == 0), None)
        second_hit = any(key[0] == 1 for key in hits)
        if fresh or prefix == "parallel":
            second_hit = first_row is not None
        if (bool(first_row) != (hard0 == "1") or (first_row is not None and first_row != int(first))
                or second_hit != (hard1 == "1")):
            raise ValueError("Icarus fault hits disagree with FAULT_GRADE.")
    if next(lines, None) is not None:
        raise ValueError("Extra Icarus fault hit output.")


def _hit_windows(native, scan):
    """Time-ordered phase changes from the serial tester's scan edges."""
    from native_stil_readback import _name
    from serial_scan_stil import _cycle_events

    controls, shift_value = scan["controls"], scan["shift_value"]
    roles = {_name(item["name"]): item["role"] for item in native["signals"]}
    width = len(native["scan_chains"][0]["cells"])
    if not width:
        return []
    active = "U" if shift_value else "D"
    reset = native.get("asynchronous_reset") or {}
    asserting = {0: "D", 1: "U"}.get(reset.get("active"))
    enabled, shifted, pattern, last, level = None, 0, 0, None, None
    windows = []
    for _, _, events, _, _ in _cycle_events(native, roles):
        for time, pin, event, _ in events:
            if pin == controls["scan_enable"]:
                enabled = event
            if asserting and pin == reset.get("signal"):
                level, before = event, level
                if event != asserting or before == asserting or enabled == active:
                    continue
                # A declared clock-idle reset pulse is that pattern's capture (serial_scan_stil.rebuild).
                pattern += 1
                shifted, last = 0, "capture"
                phase = ("reset_test", pattern)
                if not windows or windows[-1][1:] != list(phase):
                    windows.append([int(time * 1000), *phase])
                continue
            if pin != controls["clock"] or event != "U":
                continue
            if enabled == active:
                shifted += 1
                if pattern:
                    phase = ("unload_shift" if shifted <= width else "shift_in", pattern if shifted <= width else pattern + 1)
                else:
                    phase = ("chain_test", max(1, (shifted - 1) // width))
                last = "shift"
            else:
                if last != "capture":
                    pattern += 1
                shifted, last = 0, "capture"
                phase = ("capture", pattern)
            if not windows or windows[-1][1:] != list(phase):
                windows.append([int(time * 1000), *phase])
    return windows


def _matrix_report(parts, facts, prefix):
    from bisect import bisect_right

    windows = facts["hit_windows"]
    times = [window[0] for window in windows]
    hits = []
    for lines in parts:
        for line in lines:
            match = _HIT_RE.fullmatch(line)
            if match is None:
                continue
            fault, state, pattern, row, unload = map(int, match.groups())
            time = facts["times_ps"][row - 1]
            if prefix == "parallel":
                phase = "unload" if unload else "capture"
            else:
                index = bisect_right(times, time) - 1
                phase, pattern = windows[index][1:] if index >= 0 else ("program", 0)
            hits.append({"fault": fault, "state": state, "row": row, "pattern": pattern, "phase": phase})
    return hits


def _with_fault_range_header(source, patterns):
    last = 'if (!$value$plusargs("LAST=%d", fault_last)) fault_last = -1;'
    header = ('$display("FAULT_RANGE %0d %0d %0d %0d", '
              f'fault_first, fault_last, {patterns}, $size(events));')
    return source.replace(last, last + "\n" + header, 1)


def _fault_range_header(transcript, span):
    headers = _RANGE_RE.findall(transcript)
    if len(headers) != 1 or tuple(map(int, headers[0][:2])) != tuple(span):
        raise ValueError("Missing or invalid native Icarus fault range.")
    return headers[0][2:]


_WALK_RE = re.compile(r"^STIL_TIMED_REPLAY rows=(\d+) checks=(\d+) errors=(\d+)$", re.M)


def _scan_control(log, first, checks, end):
    """Keep observations from every attempt, even a signal in the middle of a line."""
    errors = log.count("STIL_REPLAY_MISMATCH")
    incomplete = False
    for line in log.splitlines():
        if line.startswith("FAULT_GRADE "):
            fields = line.split()
            if "1" in fields[2:5]:
                errors = max(errors, 1)
            if len(fields) == 8 and fields[7].isdigit():
                errors = max(errors, int(fields[7]))
            incomplete |= line != f"FAULT_GRADE -1 0 0 0 {first} {checks} 0"
        elif line.startswith("STIL_TIMED_REPLAY "):
            count = re.search(r"errors=(\d+)", line)
            if count:
                errors = max(errors, int(count[1]))
            incomplete |= line != f"STIL_TIMED_REPLAY rows={end} checks={checks} errors=0"
    return errors, incomplete or (end is not None and not _WALK_RE.search(log))


def _scan_walk(records, transcript, bench, facts):
    """The two serial initializations can stop at different compare events."""
    from bisect import bisect_left

    counts, rows = facts.get("row_checks"), facts["rows"]

    def stopped(row, hard):
        return 0 < row <= rows and (counts[row] > counts[row - 1] if hard else row == rows)

    for _, h0, h1, soft, first, checks, errors in records:
        first, checks, errors = int(first), int(checks), int(errors)
        if (h1 == "1" and not errors) or (h1 == soft == "0" and errors):
            return False
        if bench["prefix"] == "parallel":
            complete = (first, checks) == (0, bench["checks"])
            if h0 != h1 or not ((first, checks) in bench["stops"] if h0 == "1" else complete):
                return False
        elif not stopped(first, h0 == "1") or (h1 == "0" and checks != counts[rows]):
            return False
        elif soft == "1" and counts[first] == int(h0) and errors == int(h1):
            # Neither walk could have seen a separate X/Z mismatch.
            return False
        elif h1 == "1":
            # The last walk stops after the entire first hard-hit event. Earlier
            # errors can only be soft. Its compare count identifies that event
            # even for faults preceding the span's single end-of-walk display.
            stop = bisect_left(counts, checks, 1, rows + 1)
            if stop > rows or counts[stop] != checks or (soft == "0" and errors > checks - counts[stop - 1]):
                return False
    if bench["prefix"] == "parallel":
        return True
    if transcript is None:
        # No simulator transcript (the lane engine): only the per-fault checks above apply.
        return True
    # FAULT_GRADE gives the first walk's stop but the last walk's totals.
    # STIL_TIMED_REPLAY is printed once per process, after its final fault.
    ends = _WALK_RE.findall(transcript)
    if len(ends) != 1:
        return False
    last, total, misses = map(int, ends[0])
    return stopped(last, h1 == "1") and total == checks == counts[last] and misses == errors


def _completed_vvp_records(process, span, finish):
    """Admit only a complete native transcript of this exact Icarus span."""
    if process.returncode or any(_VVP_ERROR_RE.search(text) for text in (process.stdout, process.stderr)):
        return []
    records = []
    finished = False
    first, last = span
    # split leaves a final empty element only when the last line has its LF.
    lines = process.stdout.split("\n")
    for index, line in enumerate(lines):
        if line.lstrip().startswith("FAULT_GRADE"):
            match = _GRADE_RE.fullmatch(line)
            expected = first + len(records)
            if not match or finished or expected > last or match[1] != str(expected):
                return []
            records.append(match.groups())
        elif finish.fullmatch(line):
            if finished or len(records) != last - first + 1 or index == len(lines) - 1:
                return []
            finished = True
    return records if finished else []


def second_simulator(primary, models, directory, *, jobs=1):
    """Observe Xezim against Icarus on the already generated fault bench.

    This does not reclassify faults or change the primary coverage verdict.
    Both engines use the same pin forces and compares in zero-delay mode.
    """
    directory = Path(directory)
    report = {"tool": "Xezim", "status": "NOT_MEASURED", "observation_only": True, "qualified": False}
    if primary.get("fresh_replay"):
        report["detail"] = "Second simulator is not qualified for independent bridged fault replays."
        return report
    executable = shutil.which("xezim")
    tb = directory / "production_fault_grade_tb.v"
    if not executable or not tb.is_file():
        report["detail"] = "Xezim is unavailable." if not executable else "No prepared production fault bench."
        return report
    work = directory / "second_simulator"
    work.mkdir(exist_ok=True)
    _, sites = fault_sites(Path(primary["netlist"]).read_text(), primary["top"])
    names = [f"{site} sa{polarity}" for site in sites for polarity in (0, 1)]
    # Four walks bound both preconditioned fault passes. Derive simulated time
    # from the tester events so Xezim's default 100 ms cannot truncate a span.
    duration = 4 * sum(int(line, 16) for line in (directory / "events.waits").read_text().split())
    command = [executable, "+nospecify", "-s", "production_fault_grade_tb", str(tb),
               primary["netlist"], *map(str, models)]
    report["command"] = command

    def run(span):
        first, last = span
        completed = subprocess.run([*command, "--max-time", f"{duration * (last - first + 2)}ps",
                                    f"+FIRST={first}", f"+LAST={last}"], capture_output=True, text=True)
        (work / f"faults_{first}_{last}.log").write_text(completed.stdout + completed.stderr)
        return completed.returncode, {int(row[0]): tuple(map(int, row[1:]))
                                      for row in _GRADE_RE.findall(completed.stdout)}

    code, golden = run((-1, -1))
    report["fault_free"] = {"exit": code, **({"checks": golden[-1][4], "mismatches": golden[-1][5]}
                                           if -1 in golden else {})}
    if code or -1 not in golden or golden[-1][5]:
        report["detail"] = ("Xezim fault-free replay failed, lacks a golden compare count, "
                            "or has compare mismatches; no cross-grading.")
        return report
    first_checks = (primary.get("fault_free") or {}).get("checks")
    if not first_checks or not golden[-1][4] or golden[-1][4] != first_checks:
        report["detail"] = (f"Golden compare count missing or different: first engine {first_checks}, "
                            f"second engine {golden[-1][4]}; no cross-grading.")
        return report
    size = max(1, -(-len(names) // max(1, jobs)))
    spans = [(first, min(len(names), first + size) - 1) for first in range(0, len(names), size)]
    found, failed = {}, []
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for span, (code, rows) in zip(spans, pool.map(run, spans)):
            found.update(rows)
            if code:
                failed.append({"span": span, "exit": code})
    missing = [name for number, name in enumerate(names) if number not in found]
    if missing or failed:
        report.update(detail="Xezim did not complete the fault universe; see native span logs.",
                      ungraded_faults=missing, failed_spans=failed)
        return report
    first_classes = {name: category for category, faults in primary["classes"].items() for name in faults}
    counts = dict.fromkeys(("both", "first_only", "second_only", "neither"), 0)
    table, disagreements = [], []
    for number, name in enumerate(names):
        hard0, hard1, soft, *_ = found[number]
        second = "detected" if hard0 and hard1 else "possibly_detected" if hard0 or hard1 or soft else "undetected"
        first = first_classes[name]
        group = ("both" if first == second == "detected" else "first_only" if first == "detected"
                 else "second_only" if second == "detected" else "neither")
        counts[group] += 1
        row = {"fault": name, "first": first, "second": second, "agreement": group}
        table.append(row)
        if first != second:
            disagreements.append(row)
    report.update(status="NOT_MEASURED" if disagreements else "MEASURED", qualified=not disagreements,
                  faults=len(names), counts=counts, per_fault=table, disagreements=disagreements,
                  detail=(f"Second engine not qualified: {len(disagreements)} per-fault class disagreements. "
                          "These are simulator disagreements, not additional undetected faults."
                          if disagreements else "Both engines agree on every fault in this comparison."))
    return report


def grade(netlist, top, models, expanded, directory, *, jobs=1, iverilog="iverilog", vvp="vvp", logic=None, project=None,
          fresh=False, model="stuck_at", delay_ps=None, sdf=None, golden_only=False, parallel_scan=None, prepare_shards=None,
          fault_subset=None, all_hits=False, sta_screen=None, parallel_control_only=False, exact_reductions=True,
          lane_serial_prefix=False):
    """`fresh`: grade every fault in its own simulation from time zero (a program
    with no scan state to establish, such as a functional pattern set: the
    device starts unknown, as at power-up, exactly as the fault-free replay).

    `model="transition"`: the slow-to-rise and slow-to-fall faults of the same
    sites, each a gross delay of one and a half of the program's longest tester
    cycle, so a transition launched by one capture pulse reaches no capture by
    the next (`transition_netlist`). Needs `logic`.

    `delay_ps` replaces that gross delay by a small delay defect of this size,
    and `sdf` ({"path", "mtm"}) runs the bench with the cells' SDF delays
    (`-gspecify -ginterconnect`), so a small delay fails a compare only where
    the path through the site has less slack than the defect at the tester's
    timing: native small-delay-defect fault simulation.

    `parallel_scan` ({"controls": the documented scan interface, "shift_value": scan-enable
    level that shifts}) grades the faults with the scan state set directly (parallel_bench),
    pattern by pattern, after the serial program's own fault-free replay has passed: only where
    every state element is a scan cell, the chain is a buffer path and the parallel fault-free
    run matches every compare it makes. Otherwise the serial program grades every fault.

    `prepare_shards` is the reference job's span count. Prepare the exact
    native bench and qualify its controls for later execution of those spans.
    The default grades and reduces all spans in this call.

    `fault_subset` selects integer IDs in the original fault universe.
    `all_hits` replays past hard mismatches and records each hard compare row.
    `sta_screen` provides the corner's Liberty paths and reset port for opt-in
    data-site screening. Skipped faults stay in the population as undetected.

    `parallel_control_only`: no fault is graded and the serial program is not run; only the
    parallel scan-load bench's fault-free control runs (with `sdf`, a timed replay of every
    pattern's last shift edge, launch and capture at the program's timing, on the unbranched
    netlist). The report's `parallel_control` carries its compares, mismatches, SDF census and
    timing-violation lines; `fault_simulation` says why when the parallel bench does not apply or
    its compares do not all match.

    `exact_reductions`: simulate one fault of each exact equivalence class (`fault_equivalence`) and
    no fault the program never excites (`not_excited_faults`, from the serial fault-free control run
    after the first full scan load and the opening rows replayed after each scan preload). A class's
    verdict is copied to every member; a fault never excited is undetected. Both stay in the
    population, so coverage is on the full fault list.
    `lane_serial_prefix`: the serial program is replayed by the prefix re-grade (its opening part, or
    the whole tester program for the shift faults still left) and, for a transition grade, `delay_ps`
    is the parallel grade's own gross delay; only
    then may the exact lane engine grade a serial bench or a transition grade with an explicit delay.
    An explicit delay below this program's own gross delay (one and a half of its longest period)
    cancels the flag.
    """
    directory = Path(directory)
    if prepare_shards is not None:
        if prepare_shards < 1 or golden_only:
            raise ValueError("Fault sharding requires a positive span count and fault grading.")
        directory = directory.resolve()
        (directory / "fault_shards.json").unlink(missing_ok=True)
    directory.mkdir(parents=True, exist_ok=True)
    native = read_expanded(expanded)
    sta_netlist = Path(netlist)
    text = sta_netlist.read_text()
    ports, sites = fault_sites(text, top)
    if fault_subset is not None:
        selected = list(fault_subset)
        if not selected or any(type(fault) is not int or not 0 <= fault < 2 * len(sites) for fault in selected):
            raise ValueError("Fault subset must contain valid fault IDs.")
        if len(set(selected)) != len(selected):
            raise ValueError("Fault subset contains duplicate IDs.")
        fault_subset = sorted(selected)
    pad_inputs = None
    if project is not None:
        from sdf_gate_sim import declared_dut_binding
        binding = declared_dut_binding(Path(project), None, text)
        if binding["dut_module"] != top:
            raise ValueError("The grading top does not match the declared DUT binding")
        pad_inputs = binding["input_ports"]
    branches, unmodeled = {}, []
    if model == "transition":
        from native_stil_readback import _time
        if not logic:
            raise ValueError("Transition grading needs the cells' Liberty logic")
        gross = delay_ps is None
        floor_ps = gross_delay_ps(native)
        if gross:
            delay_ps = floor_ps
        elif lane_serial_prefix and delay_ps < floor_ps:
            # Below this program's own gross delay the number is a small delay defect, whatever the
            # caller certifies: only Icarus grades it.
            lane_serial_prefix = False
        # Without a scan load to fix the state, a warm-up run would launch transitions at the
        # program's start that a tester at power-up never applies: grade from time zero.
        fresh = fresh or not native.get("scan_chains")
        wire_delays, consumed, sdf_rest = {}, set(), None
        if sdf:
            try:
                wire_delays = interconnect_delays(Path(sdf["path"]).read_text(), sdf["mtm"])
            except ValueError as exc:
                return {"tool": "Icarus Verilog", "model": model, "status": "NOT_MEASURED", "detail": str(exc) + "."}
        fault_range = None
        if fault_subset is not None and not gross and sdf and parallel_scan:
            fault_range = range(fault_subset[0], fault_subset[-1] + 1)
        delayed, unmodeled = transition_netlist(text, top, logic, sites, delay_ps, wire_delays, consumed,
                                                fault_range)
        if sdf:
            # Only the records an assignment took leave the SDF; the simulator applies or refuses the rest.
            sdf_rest = _INTERCONNECT_RE.sub(lambda m: "" if m[2].replace("\\", "") in consumed else m[0],
                                            Path(sdf["path"]).read_text())
            # A CELL left with no record is not valid SDF: drop the emptied block and cell.
            sdf_rest = re.sub(r"\(\s*DELAY\s*\(\s*ABSOLUTE\s*\)\s*\)", "", sdf_rest)
            sdf_rest = re.sub(r"\(\s*CELL\s*\(\s*CELLTYPE\s+\"[^\"]*\"\s*\)\s*\(\s*INSTANCE[^()]*\)\s*\)", "", sdf_rest)
            folded = len(consumed)
        netlist = directory / "transition_netlist.v"
        netlist.write_text(delayed)
    elif logic and not parallel_control_only:
        branched, branches = branch_netlist(text, top, logic)
        netlist = directory / "branched_netlist.v"
        netlist.write_text(branched)
    screened, held, slack_ns, classes, class_counts = [], [], {}, None, None
    screen_applied, screen_error = False, None
    if model == "transition" and not gross and sdf and parallel_scan and not fresh:
        # The same classification supplies both the report and the OpenSTA screen.
        reset = sta_screen["reset"] if sta_screen is not None else parallel_scan.get("reset_port")
        if sta_screen is not None or (isinstance(reset, str) and reset):
            try:
                classes = transition_fault_classes(text, top, logic, native["scan_chains"],
                    control_ports=(parallel_scan["controls"]["scan_enable"], reset))
                class_counts = Counter(classes[site]["class"] for site in sites)
            except (ValueError, KeyError) as exc:
                classes, screen_error = None, f"fault sites not classified: {exc}"
        if sta_screen is not None and classes is not None:
            try:
                held, screened, slack_ns = small_delay_screen(
                    directory, text, sta_netlist, top, logic, sta_screen["libraries"], native, sites, classes,
                    unmodeled, sdf, delay_ps, parallel_scan, reset)
                screen_applied = True
            except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
                screen_error = str(exc)
        if sta_screen is not None and screen_error is not None:
            (directory / "sta-screen.log").write_text(f"Using native grading for all candidate faults: {screen_error}\n")
        if fault_subset is not None:
            screened = sorted(set(screened).intersection(fault_subset))
            held = sorted(set(held).intersection(fault_subset))
    groups = selections = None
    if exact_reductions and logic and not parallel_control_only and not all_hits:
        groups, selections = fault_equivalence(text, top, logic, sites,
                                               through_cells=not sdf and model != "transition",
                                               stuck_at=model != "transition")
    # The per-fault fault-free run of the program only sets state the scan load would not.
    warm_up, warm_up_why = True, "no Liberty logic to identify state elements"
    if logic and not fresh:
        warm_up_why = scan_load_sets_all_state(text, top, logic, native,
                                               [Path(path).read_text(errors="replace") for path in models])
        warm_up, warm_up_why = not warm_up_why[0], warm_up_why[1]
    source, facts = bench(native, top, ports, sites, directory / "events.hex", branches,
                          pad_inputs=pad_inputs, netlist_text=text, fresh=fresh, model=model, warm_up=warm_up)
    excitation, excitation_why = None, "exact reductions are off"
    if groups is not None:
        excitation_why = ("needs a scan program whose scan load sets every state element, documented scan "
                          "controls and no bidirectional pin")
        if (parallel_scan and not fresh and not warm_up and not facts.get("fresh_replay")
                and all(port["direction"] != "inout" for port in ports)):
            try:
                start, end = _excitation_window(native, parallel_scan["controls"], parallel_scan["shift_value"],
                                                facts["times_ps"])
                signals = (["dut." + _ident(target) for target, _ in selections] if model == "transition"
                           else [_reference(site, ports, branches) for site in sites])
                if not signals:
                    raise ValueError("no fault site to monitor")
                excitation = {"start": start, "end": end, "signals": signals}
            except (ValueError, KeyError) as exc:
                excitation_why = str(exc)
    flags, plusargs, split_checks = ["-g2012"], [], None
    if sdf:
        import sdf_gate_sim as native_sdf
        cells = native_sdf.netlist_used_cells(text)
        source = native_sdf.inject_sdf_annotation(source, "production_fault_grade_tb", "dut", "", runtime=True,
                                                  probe=bool(native_sdf.gf180_timing_families(cells)))
        flags = native_sdf._IVERILOG_FLAGS.split()
        corner = sdf.get("corner", Path(sdf["path"]).stem)
        try:
            sdf_file, split_checks = native_sdf.prepare_sdf_annotation(
                sdf["path"], directory / Path(sdf["path"]).name,
                {str(path): Path(path).read_text() for path in models}, top=top,
                cells=cells, corner=corner, mtm=sdf["mtm"],
                source=sdf_rest if model == "transition" else None, fill_first=True,
                project=sdf.get("project"), netlist=sdf.get("netlist"))
        except (OSError, ValueError) as exc:
            return {"tool": "Icarus Verilog", "model": model, "status": "NOT_MEASURED", "detail": str(exc) + "."}
        plusargs = ["-sdf-info", f"+FLOW_SDF={sdf_file}", f"+FLOW_SDF_MTM={sdf['mtm']}"]
    # The serial bench treats the entire tester program as one pattern.
    # Keep the unmodified source for deriving the parallel scan bench.
    serial_source = _with_fault_range_header(source, '1') if prepare_shards is not None else source
    if all_hits:
        serial_source = _matrix_bench(serial_source)
    tb = directory / "production_fault_grade_tb.v"
    tb.write_text(serial_source)
    finish_site = f"{tb}:{serial_source.splitlines().index('$finish;') + 1}"
    finish = re.compile(re.escape(finish_site) + r": \$finish called at [0-9]+ \([^()]+\)")
    binary = directory / "grade.vvp"
    built = subprocess.run([iverilog, *flags, "-o", str(binary), "-s", "production_fault_grade_tb",
                            str(tb), str(netlist), *map(str, models)], capture_output=True, text=True)
    compile_transcript = built.stdout + built.stderr
    (directory / "compile.log").write_text(compile_transcript)
    report = {"tool": "Icarus Verilog", "netlist": str(netlist), "top": top, "pattern_set": str(expanded),
              "fault_sites": len(sites), "faults": 2 * len(sites), "rows": facts["rows"],
              "input_pin_branches": len(branches),
              "compile_exit": built.returncode, "model": model,
              "per_fault_warm_up": {"run": warm_up and not facts.get("fresh_replay", False), "why": warm_up_why}}
    if model == "transition" and "loc_pattern_ids" in native:
        report["loc_pattern_ids"] = native["loc_pattern_ids"]
    if fault_subset is not None:
        report["fault_subset"] = fault_subset
    if class_counts is not None:
        report["transition_fault_class_counts"] = {
            kind: 2 * class_counts[kind] for kind in ("clock", "control", "scan_path", "data")}
    if sta_screen is not None:
        from sdd_sta_screen import _RESERVE_BASIS, _RESERVE_NS

        report["sta_screened_fault_ids"] = screened
        report["sta_screen_slack_ns"] = {site: slack_ns[site] for site in
                                         dict.fromkeys(transition_fault_name(sites, f).rsplit(" ", 1)[0]
                                                       for f in screened)}
        report["sta_screen_applied"] = screen_applied
        report["small_delay_screen"] = {
            "delay_ps": delay_ps, "reserve_ns": _RESERVE_NS,
            "reserve_basis": _RESERVE_BASIS,
            **_screen_counts(sites, classes, screened, held, report["sta_screen_slack_ns"]),
            "slack_rule": "worst OpenSTA setup slack through the site above the delay plus the reserve in every "
                          "tester timing mode that times its class (capture, shift; scan_enable for scan-enable "
                          "sites); clock sites, sites reaching an asynchronous set/reset pin and sites held "
                          "constant by the program (left to the not-excited rule) are not slack-screened"}
        if screen_error is not None:
            report["sta_screen_error"] = screen_error
    if all_hits:
        report["all_hits"] = True
    if model == "transition":
        report.update({"gross_delay_ps" if gross else "small_delay_ps": delay_ps}, not_modeled_sites=unmodeled)
    if sdf:
        report["sdf"] = {"path": str(sdf["path"]), "mtm": sdf["mtm"], "annotated": str(sdf_file)}
        if model == "transition":
            report["sdf_interconnects_on_pin_wires"] = folded
    if built.returncode:
        report["status"] = "FAIL"
        report["detail"] = "The grading bench did not compile; see compile.log."
        return report

    for table in (directory / "events.hex", directory / "events.waits"):
        try:
            with table.open("rb") as stream:
                short = sum(bool(line.strip()) for line in stream) < len(facts["times_ps"])
        except OSError:
            short = True
        if short:
            report.update(status="NOT_MEASURED", detail=f"Icarus replay table is missing or short: {table.name}.")
            return report

    fresh = facts.get("fresh_replay", False)
    if fresh:
        report["fresh_replay"] = True
    crashes = []

    bench_run = {"binary": binary, "finish": finish, "prefix": "vvp"}
    skipped = None
    if split_checks:
        from flow_native_verification import skipped_conditioned_timing_checks

        skipped = skipped_conditioned_timing_checks(compile_transcript)
        bench_run["skipped"] = skipped
        if skipped:
            report["skipped_conditioned_timing_checks"] = skipped
    # The fault-free control runs on the grading build. The not-excited class reads a separate
    # monitored build of the same bench, which must match that control (`_monitored_control`).
    control_run, control_source = bench_run, serial_source
    monitor_run = monitor_source = None
    if excitation is not None:
        try:
            monitor_source = _excitation_bench(serial_source, facts, excitation["signals"], excitation["start"],
                                               excitation["end"])
            control_tb = directory / "production_fault_grade_control_tb.v"
            control_tb.write_text(monitor_source)
            control_binary = directory / "grade_control.vvp"
            compiled = subprocess.run([iverilog, *flags, "-o", str(control_binary), "-s", "production_fault_grade_tb",
                                       str(control_tb), str(netlist), *map(str, models)], capture_output=True, text=True)
            (directory / "compile_control.log").write_text(compiled.stdout + compiled.stderr)
            if compiled.returncode:
                raise ValueError("the monitored control bench did not compile; see compile_control.log")
            monitor_run = {**bench_run, "binary": control_binary, "prefix": "excite", "finish": re.compile(
                re.escape(f"{control_tb}:{monitor_source.splitlines().index('$finish;') + 1}")
                + r": \$finish called at [0-9]+ \([^()]+\)")}
        except ValueError as exc:
            excitation, excitation_why = None, str(exc)
    binding = None

    def run(span, bench):
        process = _run_vvp_span(vvp, directory, span, bench, plusargs, crashes)
        if split_checks and span == (-1, -1) and bench["prefix"] == "parallel":
            transcript = process.stdout + process.stderr
            parallel_skipped = bench["skipped"]
            if native_sdf.sdf_split_annotation_issue(
                    sdf_file, sdf["mtm"], transcript, split_checks, binding,
                    skipped=parallel_skipped["warnings"] if parallel_skipped else 0):
                return process.returncode, []
        records = _completed_vvp_records(process, span, bench["finish"])
        if (records and span != (-1, -1) and not all_hits and facts.get("row_checks") is not None
                and not _scan_walk(records, process.stdout, bench, facts)):
            records = []
        if all_hits and records and span != (-1, -1):
            try:
                _matrix_records(_hit_lines(process.stdout), records, facts["rows"], bench["prefix"], fresh=fresh)
            except ValueError:
                records = []
        return process.returncode, records

    if split_checks:
        def probe(command):
            result = subprocess.run(command, capture_output=True, text=True)
            (directory / "sdf_signed_annotation.log").write_text(result.stdout + result.stderr)
            return result

        issue, binding = native_sdf.sdf_split_binding(
            probe, sdf_file, sdf["mtm"], split_checks, vvp=vvp, binary=binary, scope_root="production_fault_grade_tb.dut")
        if issue:
            report.update(status="NOT_MEASURED", detail=issue)
            return report
    if parallel_control_only:
        if not parallel_scan:
            report.update(status="NOT_MEASURED", detail="No documented scan controls for the parallel scan-load bench.")
            return report
        parallel_run = bench_run.copy()
        mode = _parallel_scan_bench(parallel_scan, native, text, top, logic, models, source, facts, directory, flags,
                                    netlist, iverilog, lambda span: run(span, parallel_run), parallel_run,
                                    timed=bool(sdf), keep_timing=True)
        report["fault_simulation"] = mode
        log_path = directory / "parallel_-1_-1.log"
        log = log_path.read_text() if log_path.is_file() else ""
        control = {"mode": mode.get("mode"), "patterns": mode.get("patterns"), "checks": mode.get("fault_free_checks"),
                   "timing_violation_lines": [line for line in log.splitlines() if line.startswith("Timing violation:")],
                   "skipped_conditioned_timing_checks": parallel_run.get("skipped"), "log": str(log_path)}
        if sdf:
            import sdf_gate_sim as native_sdf
            control.update(sdf_delays_applied=len(native_sdf._SDF_APPLIED_RE.findall(log)),
                           sdf_nonzero_delays=native_sdf.sdf_nonzero_delays(log),
                           sdf_errors=len(native_sdf._SDF_ERROR_RE.findall(log)),
                           fatal=len(native_sdf._FATAL_LINE_RE.findall(log)))
        report["parallel_control"] = control
        if mode.get("mode") != "parallel_scan_load":
            report.update(status="NOT_MEASURED", detail="Parallel scan-load control not applied: " + str(mode.get("why")))
        else:
            report.update(status="PASS", detail="Parallel scan-load fault-free control only.")
        return report
    native_for_matrix = native if all_hits else None
    has_scan = bool(native.get("scan_chains"))
    mode = {"mode": "serial", "why": "the serial program grades every fault"}
    preparing_parallel = parallel_scan and not fresh and not golden_only
    serial_jobs = jobs - bool(preparing_parallel)
    serial_ranges = []
    if (parallel_scan and not fresh and not warm_up and serial_jobs > 1
            and facts["preload_cycles"] and all(port["direction"] != "inout" for port in ports)):
        try:
            serial_ranges = _serial_control_ranges(native, parallel_scan["controls"], parallel_scan["shift_value"],
                                                   facts["times_ps"], facts["rows"], serial_jobs)
        except (ValueError, KeyError) as exc:
            report["serial_control_fallback"] = str(exc)

    def run_serial_control():
        if len(serial_ranges) > 1:
            try:
                record, issue = _chunked_serial_control(
                    control_source, facts, serial_ranges, directory, flags, netlist, models, iverilog, vvp, plusargs)
            except (OSError, ValueError) as exc:
                record, issue = None, str(exc)
            if record:
                report["serial_control_chunks"] = len(serial_ranges)
                return 0, [record]
            report["serial_control_fallback"] = issue
        return run((-1, -1), control_run)

    if preparing_parallel:
        parallel_run = bench_run.copy()

        def prepare_parallel():
            return _parallel_scan_bench(
                parallel_scan, native, text, top, logic, models, source, facts, directory, flags, netlist,
                iverilog, lambda span: run(span, parallel_run), parallel_run,
                timed=bool(sdf), range_header=prepare_shards is not None, all_hits=all_hits)

        # The two controls use separate simulator processes and native logs.
        # Do not run any fault spans until the serial control has passed.
        if jobs > 1:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(prepare_parallel)
                golden_exit, golden = run_serial_control()
        else:
            golden_exit, golden = run_serial_control()
    else:
        del native
        golden_exit, golden = run_serial_control()
    log = (directory / "vvp_-1_-1.log").read_text()
    annotation_issue = ""
    if sdf:
        # As the STIL timed replay: any refused SDF record fails the grading; a partly annotated
        # run (a clock arc left at zero) would credit small delays silicon does not fail.
        import sdf_gate_sim as native_sdf
        report["sdf_delays_applied"] = len(native_sdf._SDF_APPLIED_RE.findall(log))
        report["sdf_errors"] = len(native_sdf._SDF_ERROR_RE.findall(log))
        native_sdf.record_split_timing_violations(report, log, sdf["mtm"], split_checks)
        if split_checks:
            annotation_issue = native_sdf.sdf_split_annotation_issue(
                sdf_file, sdf["mtm"], log, split_checks, binding,
                skipped=skipped["warnings"] if skipped else 0, row=report)
            if annotation_issue:
                report["sdf_annotation_issue"] = annotation_issue
        if report["sdf_errors"]:
            report.update(status="FAIL", detail=f"Icarus refused {report['sdf_errors']} SDF records; no fault is graded.",
                          sdf_error_lines=[line for line in log.splitlines() if line.startswith("SDF ERROR:")][:20])
            return report
        report["sdf_delays_applied"] += report.get("sdf_interconnects_on_pin_wires", 0)
        if any(line.startswith("Timing violation:") for line in log.splitlines()):
            report.update(status="FAIL", detail="Native timing violation in fault-free SDF replay; no fault is graded.")
            return report
        if not report["sdf_delays_applied"]:
            report.update(status="NOT_MEASURED", detail="Icarus reported no applied SDF delay; no fault is graded.")
            return report
    report["fault_free_mismatches"] = [
        {"row": int(m[1]), "pin": facts["pin_names"][int(m[2])], "expected": m[3], "actual": m[4],
         "time_ns": m[5]} for m in re.finditer(
            r"^STIL_REPLAY_MISMATCH row=(\d+) pin=(\d+) expected=([01]) actual=([01xz])(?: time=(\d+))?", log, re.M)
        if int(m[1]) < facts["rows"] and int(m[2]) < len(facts["pin_names"]) and m[3] != m[4]][:200]
    report["fault_free"] = ({"exit": golden_exit, "checks": int(golden[0][5]), "mismatches": int(golden[0][6])}
                            if golden else {"exit": golden_exit})
    if facts.get("row_checks") is not None:
        errors, incomplete = _scan_control(log, facts["rows"], facts["row_checks"][-1], len(facts["times_ps"]))
        # A serial fallback can replace a missing chunk, never a reported error or short walk.
        chunks = facts.get("chunk_controls", ())
        errors = max(errors, sum(count for count, _ in chunks))
        incomplete |= any(short for _, short in chunks)
        if errors:
            report["fault_free"]["mismatches"] = errors
            report.update(status="FAIL", detail="The serial fault-free replay reported a mismatch.", vvp_crashes=crashes)
            return report
        if incomplete and golden and int(golden[0][5]):
            report.update(status="NOT_MEASURED", detail="Incomplete fault-free serial walk.",
                          fault_free={"exit": golden_exit}, vvp_crashes=crashes)
            return report
    if split_checks and report["fault_free_mismatches"]:
        report.update(status="FAIL", detail="Native functional mismatch in fault-free SDF replay; no fault is graded.")
        return report
    if not golden:
        report.update(status="NOT_MEASURED", detail="The fault-free Icarus transcript is invalid or incomplete; no fault is graded.")
        return report
    if split_checks and not int(golden[0][5]) and not int(golden[0][6]):
        report.update(status="NOT_MEASURED", detail="The fault-free SDF replay reported zero functional compares.")
        return report
    if int(golden[0][6]) or not int(golden[0][5]):
        report["status"] = "FAIL"
        report["detail"] = "The fault-free replay does not match every compare; no fault is graded."
        return report
    if annotation_issue:
        report.update(status="NOT_MEASURED", detail=annotation_issue)
        return report
    not_excited = []
    if excitation is not None:
        logs, excitation_why = _monitored_control(
            report, facts, directory, monitor_source, monitor_run, serial_ranges, int(golden[0][5]),
            lambda: run((-1, -1), monitor_run), flags, netlist, models, iverilog, vvp, plusargs)
        report["not_excited_control"] = {"build": "monitored", "matches_grading_build": excitation_why is None,
                                         **({"why": excitation_why} if excitation_why else {})}
        if excitation_why is None:
            not_excited, excitation_why = _excitation_reduction(
                excitation, facts, monitor_run["binary"], directory, logs, vvp, plusargs, model, sites, selections)
        if fault_subset is not None:
            not_excited = sorted(set(not_excited).intersection(fault_subset))
        not_excited = [fault for fault in not_excited if fault not in set(screened)]
    if groups is not None:
        book_not_excited(report, not_excited, source="monitored fault-free control", why=excitation_why,
                         rule="no assignment of the site changes to the faulted value or to X/Z (transition), "
                              "the net only ever holds the stuck value (stuck-at)")
    if screen_applied:
        book_not_excited(report, held, source=HELD_SOURCE,
                         rule="the site is driven only by tester inputs held at one level for the whole program "
                              "and by tie cells, through combinational cells")
    if golden_only:
        report.update(status="PASS", detail="Fault-free replay only.")
        return report
    if fresh and has_scan:
        report.update(status="NOT_MEASURED", detail="Bridged scan grading needs independent scan initialization; only golden replay ran.")
        return report
    if parallel_scan and not fresh:
        mode = pending.result() if jobs > 1 else prepare_parallel()
        bench_run = parallel_run
        del native
    report["fault_simulation"] = mode
    if mode.get("control_errors") or mode.get("incomplete_control"):
        errors = mode["control_errors"]
        report.update(status="FAIL" if errors else "NOT_MEASURED", detail=mode["why"], vvp_crashes=crashes,
                      fault_free={"mismatches": errors} if errors else {})
        return report
    # The mode, and a serial fallback's reason, are on disk before the first fault runs.
    (directory / "fault_simulation.json").write_text(json.dumps(report["fault_simulation"], indent=1) + "\n")
    print(f"fault simulation: {report['fault_simulation']['mode']} - {report['fault_simulation']['why']}", flush=True)
    total = 2 * len(sites)
    span_count = jobs if prepare_shards is None else prepare_shards
    step = max(1, -(-total // max(1, span_count)))
    spans = [(start, min(total, start + step) - 1) for start in range(0, total, step)]
    # Changing the selected gross transition fault does not reset the DUT or
    # Icarus's pending delayed events. Start each fault in its own process.
    if fresh or all_hits or fault_subset is not None or (model == "transition" and gross):
        spans = [(fault, fault) for fault in (range(total) if fault_subset is None else fault_subset)]
    idle = set(screened) | set(report.get("not_excited_fault_ids", ()))
    if groups is not None:
        first_of, copies = {}, []
        for fault in range(total) if fault_subset is None else fault_subset:
            if fault not in idle:
                if groups[fault] in first_of:
                    copies.append([fault, first_of[groups[fault]]])
                else:
                    first_of[groups[fault]] = fault
        report["equivalent_faults"] = copies
        report["fault_equivalence"] = {
            "rules": [("stem and its only branch" if model == "transition" else
                       "stem on a single-output cell or port and its only branch")]
                     + (["buffer and inverter input and output (not three-state)"]
                        if not sdf and model != "transition" else []),
            "simulated": len(first_of), "copied": len(copies)}
        idle.update(member for member, _ in copies)
    if "small_delay_screen" in report:
        # Counts by basis; every fault stays in the population, screened and not-excited ones as undetected.
        size = len(fault_subset) if fault_subset is not None else total
        copy_count = len(report.get("equivalent_faults", ()))
        report["small_delay_screen"]["basis"] = {
            "slack": len(screened), "not_excited": len(report.get("not_excited_fault_ids", ())),
            "simulated": size - len(screened) - len(report.get("not_excited_fault_ids", ())) - copy_count,
            "simulated_by_equivalent_fault": copy_count}
    if idle:
        spans = [span for first, last in spans for span in _unscreened_spans(first, last, idle)]
    if all_hits:
        facts["hit_windows"] = (_hit_windows(native_for_matrix, parallel_scan)
                                if has_scan and parallel_scan and bench_run["prefix"] != "parallel" else [])
    if prepare_shards is not None:
        _prepare_fault_shards(directory, report, bench_run, plusargs, spans, sites, facts, crashes, vvp)
        report.update(status="NOT_MEASURED", detail="Native controls passed; awaiting the prepared fault spans.")
        return report
    # The exact lane engine grades the same spans when its scope and per-run guards hold; else Icarus runs them.
    import lane_fault_sim
    serial = bench_run["prefix"] != "parallel"

    def guard():
        # The per-run guard's inputs, computed inside the engine's safety net.
        if serial and facts.get("row_checks") is None:
            raise lane_fault_sim.Unsupported("no fault-free record for the serial bench")
        inert = ({"first": facts["rows"], "checks": facts["row_checks"][facts["rows"]]} if serial
                 else {"first": 0, "checks": bench_run.get("checks")})
        role = lane_fault_sim.pin_roles(text, top, logic)
        return (lambda fault: role(sites[fault // 2])), inert
    lanes = lane_fault_sim.span_results(
        bench_run, spans, jobs=jobs, report=report, native=lambda span: run(span, bench_run),
        validate=(lambda records: _scan_walk(records, None, bench_run, facts))
        if facts.get("row_checks") is not None else None,
        refuse="SDF delays" if sdf else "all-hits matrix" if all_hits else "fresh time-zero replay" if fresh
        # A caller-chosen transition delay is refused; the one exception is the prefix re-grade (opening part
        # or whole program), which passes the parallel grade's own gross delay (lane_serial_prefix certifies that).
        else "small delay defect" if model == "transition" and not gross and not lane_serial_prefix
        else "whole serial program: no native agreement check of the engine there yet"
        if serial and not lane_serial_prefix else None,
        guard=guard, vvp=vvp)
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        report = _fault_report(report, sites, facts, golden[0][5], fresh, spans,
                               lanes if lanes is not None else pool.map(lambda span: run(span, bench_run), spans),
                               crashes, vvp, bench_run["binary"])
    if lanes is not None:
        # No Icarus fault process ran: no command or exit codes of one are reported.
        report.pop("vvp_command", None)
        report.pop("vvp_exits", None)
        report["fault_simulator"] = "lane_fault_sim"
    if all_hits and report["status"] == "PASS":
        report["fault_hits"] = _matrix_report(
            (_hit_lines((directory / f"{bench_run['prefix']}_{first}_{last}.log").read_text())
             for first, last in spans), facts, bench_run["prefix"])
    return report


def serial_prefix_cycles(native, controls, shift_value):
    """How many cycles the opening part of a serial scan program has: from time zero through
    its chain test, the first pattern's load and capture, and the shifts that unload that capture,
    ending before the second capture (a capture starts at the first capture-level clock edge after
    a shift edge). The whole program when it has one capture. ValueError when the program does not
    open with a load before its first capture."""
    from native_stil_readback import _name, _time

    clock, enable = controls["clock"], controls["scan_enable"]
    level, previous, captures, loaded = None, None, 0, False
    for index, cycle in enumerate(native["cycles"]):
        events = sorted((_time(event["time"]), _name(pin["name"]), event["event"])
                        for pin in cycle.get("pins", ()) for event in pin["events"])
        for _time_s, name, event in events:
            if name == enable and event in ("U", "D"):
                level = int(event == "U")
            elif name == clock and event == "U":
                if level is None:
                    raise ValueError("the clock rises before the scan enable is driven")
                if level == shift_value:
                    loaded = loaded or not captures
                    previous = "shift"
                    continue
                if previous != "capture":
                    if not loaded:
                        raise ValueError("the program has no load before a capture")
                    captures += 1
                    if captures == 2:
                        return index
                previous = "capture"
    if not captures:
        raise ValueError("the program has no load before a capture")
    return len(native["cycles"])


def _shift_timing(native, controls, shift_value):
    """(outputs the program strobes while the scan enable is at its shift level, the shortest time
    in ns from a load's last shift edge to the next capture edge)."""
    import serial_scan_stil
    from native_stil_readback import _name

    roles = {_name(item["name"]): item["role"] for item in native["signals"]}
    clock, enable = controls["clock"], controls["scan_enable"]
    active = "U" if shift_value else "D"
    level, strobed, last_shift, previous, gaps = None, set(), None, None, []
    for _, _, events, _, _ in serial_scan_stil._cycle_events(native, roles):
        for time, name, event, _ in events:
            if name == enable and event in ("U", "D"):
                level = event
            elif name == clock and event == "U":
                shifting = level == active
                if shifting:
                    last_shift = time
                elif previous == "shift" and last_shift is not None:
                    gaps.append(time - last_shift)
                previous = "shift" if shifting else "capture"
            elif roles.get(name) == "Out" and event in ("L", "H") and level == active:
                strobed.add(name)
    return strobed, (min(gaps) if gaps else None)


def shift_cone(netlist_text, top, logic, native, controls, shift_value):
    """The fault sites that can change a value the serial program loads or observes while shifting.

    During a shift a mux-D scan cell takes scan-in, so only these reach a shift: the fan-in, through
    the cells' Liberty reads, of every chain cell's scan-in pin (back to the previous cell's output
    or the scan-in pad), of the scan-out port and of every output strobed while shifting (both up to
    the cells' outputs), and of every chain cell's clock, asynchronous, scan-enable and any data pin
    that cannot be told from D (through flip-flops too). A fault outside it leaves every load and
    unload of the program fault-free. Returns a predicate on a fault site; ValueError when the
    netlist or the chain cannot be traced (the caller then treats every fault as inside)."""
    ports, cells, drivers, assigned, _tied = _cell_graph(netlist_text, top, logic)
    _, body = top_ports(netlist_text, top)
    norm = lambda net: net.lstrip("\\").strip()
    assigns = {norm(left): norm(right) for left, right in
               re.findall(r"assign\s+(\\\S+|[\w\[\]$.]+)\s*=\s*(\\\S+|[\w\[\]$.]+)\s*;", body)}
    if {norm(net) for net in assigned} - assigns.keys():
        raise ValueError("an assign the cone cannot follow")
    readers = {}
    for name, (cell, pins) in cells.items():
        for pin, net in pins.items():
            if pin not in logic.get(cell, {}).get("outputs", ()):
                readers.setdefault(norm(net), []).append((name, pin))
    by_net = {}
    for net, found in drivers.items():
        by_net.setdefault(norm(net), []).extend(found)

    chain = [_name(cell) for item in native.get("scan_chains") or [] for cell in item.get("cells", [])]
    if not chain:
        raise ValueError("no scan chain cells")
    nets = scan_chain_nets(netlist_text, top, logic, controls["scan_in"], controls["scan_out"], chain)
    enable_nets, todo = set(), [controls["scan_enable"]]
    while todo:          # the scan-enable net and what buffers it, as scan_chain_nets follows a chain
        net = norm(todo.pop())
        if net in enable_nets:
            continue
        enable_nets.add(net)
        for name, pin in readers.get(net, ()):
            cell, pins = cells[name]
            info = logic.get(cell, {})
            todo += [pins[out] for out in info.get("outputs", ()) if out in pins and not info.get("sequential")
                     and (info.get("buffer_outputs", {}).get(out) == pin or set((info.get("reads") or {}).get(out) or ()) == {pin})]
    cone_pins, seeds = set(), []
    for name, (si_net, _q) in zip(chain, nets):
        cell, pins = cells[name]
        info = logic.get(cell)
        if not info or not info.get("sequential"):
            raise ValueError(f"chain cell {name} is not a Liberty flip-flop")
        inputs = [pin for pin in pins if pin not in info.get("outputs", ())]
        scan_in = [pin for pin in inputs if norm(pins[pin]) == norm(si_net)]
        control = [pin for pin in inputs if pin in info.get("clock_inputs", set()) | info.get("asynchronous_inputs", set())
                   or norm(pins[pin]) in enable_nets]
        data = [pin for pin in inputs if pin not in scan_in and pin not in control]
        if not scan_in:
            raise ValueError(f"chain cell {name} has no scan-in pin on the traced chain")
        seeds += [(name, pin, False) for pin in scan_in]
        seeds += [(name, pin, True) for pin in control + (data if len(data) != 1 else [])]
    strobed, _gap = _shift_timing(native, controls, shift_value)
    work = [(name, pin, through) for name, pin, through in seeds]
    port_nets = [(controls["scan_out"], False)] + [(port, False) for port in strobed]
    cone_nets, best = set(), {}
    stack = []
    for name, pin, through in work:
        cone_pins.add((name, pin))
        stack.append((norm(cells[name][1][pin]), through))
    stack += [(norm(net), through) for net, through in port_nets]
    while stack:
        net, through = stack.pop()
        if best.get(net, -1) >= through:
            continue
        best[net] = through
        cone_nets.add(net)
        if net in assigns:
            stack.append((assigns[net], through))
        for name, out in by_net.get(net, ()):
            cell, pins = cells[name]
            info = logic.get(cell, {})
            if info.get("sequential") and not through:
                continue
            read = _sources(logic, cell, pins, out)
            read = [pin for pin in pins if pin not in info.get("outputs", ())] if read is None else read
            for pin in read:
                if pin in pins:
                    cone_pins.add((name, pin))
                    stack.append((norm(pins[pin]), through))

    port_bits = set()
    for port in ports:
        port_bits |= ({port["name"]} if port["left"] is None else
                      {f"{port['name']}[{bit}]" for bit in range(min(port["left"], port["right"]),
                                                                  max(port["left"], port["right"]) + 1)})

    def inside(site):
        instance, _, pin = site.rpartition(".")
        if instance in cells and pin in cells[instance][1]:
            cell, pins = cells[instance]
            if pin in logic.get(cell, {}).get("outputs", ()):
                return norm(pins[pin]) in cone_nets
            return (instance, pin) in cone_pins
        if norm(site) in port_bits:
            return norm(site) in cone_nets
        return True          # a site this trace does not know stays inside
    return inside


def serial_prefix_regrade(report, netlist, top, models, expanded, directory, parallel_scan, *,
                          whole_directory=None, whole_decided=None, **options):
    """Re-grade every fault a parallel scan-load grade left without a hard detection on the opening
    part of the same serial program (serial_prefix_cycles), each fault stopping at its first hard
    mismatch, with main's serial bench. A mismatch in a prefix replayed from time zero is a
    mismatch of the whole tester program, so its detections are added; the fault list and its
    denominator stay the same and no fault is counted twice. When the shift cone applies, only the
    faults inside it are re-graded (`regraded`); one outside it can only be caught at a capture.

    What neither run detected and lies in the shift cone (shift_cone) has not been graded on the
    whole serial program: `not_graded_faults`, counted in `not_graded_on_serial_program`. A fault
    outside the cone meets every load and unload fault-free, so the whole program sees it only in
    the capture windows the parallel grade replays and in the opening rows the prefix replays: it
    is graded. That needs the prefix re-grade to have run, and for a transition fault a delay
    shorter than every load's last shift edge to its capture (else a late shift transition could
    still be seen at the capture); otherwise every fault left counts. When the prefix is the whole
    program, everything is graded. With whole_directory, run the original serial
    program from time zero on just the IDs that still need a shift replay. `whole_decided(classes,
    not_graded)` may return the faults whose replay cannot change the declared verdict, with the
    reason; they stay not graded on the whole program and are not replayed."""
    from native_stil_readback import read_expanded

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    _, sites = fault_sites(Path(netlist).read_text(), top)
    suffix = ("str", "stf") if report["model"] == "transition" else ("sa0", "sa1")
    ids = {f"{sites[fault // 2]} {suffix[fault % 2]}": fault for fault in range(2 * len(sites))}
    classes = report["classes"]
    remaining = set(classes["undetected"] + classes["possibly_detected"])
    left = sorted(ids[name] for name in remaining)
    record = {"faults": len(left), "detected": 0}
    gained, whole, cone, why = set(), False, None, "nothing left"
    # The engine may grade a serial replay when it is a gross-delay grade: no delay, or the parallel
    # grade's own gross delay passed on.
    gross = report["model"] != "transition" or options.get("delay_ps") in (None, report.get("gross_delay_ps"))

    def replay(program, folder, targets, result, **stage):
        try:
            sub = grade(netlist, top, models, program, folder, fault_subset=targets, **options, **stage)
        except (OSError, ValueError, KeyError) as exc:
            sub = {"status": "NOT_MEASURED", "detail": f"{type(exc).__name__}: {exc}"}
        result.update(status=sub["status"], fault_free=sub.get("fault_free"))
        if "lane_fault_sim" in sub:
            result["lane_fault_sim"] = sub["lane_fault_sim"]
        if sub["status"] != "PASS":
            result["detail"] = sub.get("detail") or "no reason recorded"
            report.update(status=sub["status"], detail=result["detail"], fault_free=sub.get("fault_free"))
            return
        hits = set(sub["classes"]["detected"]) & remaining
        gained.update(hits)
        result["detected"] = len(hits)
        report.setdefault("first_detection_time_ps", {}).update(
            {name: time for name, time in sub.get("first_detection_time_ps", {}).items() if name in hits})

    if left:
        try:
            if parallel_scan is None:
                raise ValueError("Serial prefix regrade needs the original scan controls.")
            native = read_expanded(expanded)
            cut = serial_prefix_cycles(native, parallel_scan["controls"], parallel_scan["shift_value"])
            prefix = directory / "serial_prefix_expanded.json"
            prefix.write_text(json.dumps({**native, "cycles": native["cycles"][:cut]}, separators=(",", ":")) + "\n")
            record["cycles"] = cut
            whole = cut == len(native["cycles"])
            try:
                strobed, gap = _shift_timing(native, parallel_scan["controls"], parallel_scan["shift_value"])
                delay = options.get("delay_ps") if report["model"] == "transition" else None
                if delay is not None and (gap is None or gap * 1000 <= delay):
                    why = (f"a {delay} ps transition delay is not shorter than the {gap} ns from a load's last shift "
                           "edge to its capture")
                else:
                    cone = shift_cone(Path(netlist).read_text(), top, options.get("logic") or {}, native,
                                      parallel_scan["controls"], parallel_scan["shift_value"])
                    why = ("outside the shift cone a fault meets every load and unload fault-free; outputs strobed "
                           f"while shifting: {sorted(strobed)}")
            except (ValueError, KeyError) as exc:
                why = f"shift cone not traced: {exc}"
            del native
            # Outside the cone a fault can only be caught at a capture, which the parallel grade replays
            # for every pattern: only the faults inside are re-graded on the opening part.
            names = {fault: name for name, fault in ids.items()}
            targets = left if cone is None or whole else [
                fault for fault in left if cone(names[fault].rsplit(" ", 1)[0])]
            record["regraded"] = len(targets)
            if targets:
                replay(prefix, directory, targets, record, lane_serial_prefix=not whole and gross)
            else:
                record["status"] = "PASS"
        except (OSError, ValueError, KeyError) as exc:
            record.update(status="NOT_MEASURED", detail=f"{type(exc).__name__}: {exc}")
            report.update(status=record["status"], detail=record["detail"])
    rest = sorted(remaining - gained)
    if not rest:
        not_graded = []
    elif record.get("status") != "PASS":
        not_graded, why = rest, "the prefix re-grade did not complete"
    elif whole:
        not_graded, why = [], "the prefix is the whole serial program (one capture)"
    else:
        not_graded = [fault for fault in rest if cone is None or cone(fault.rsplit(" ", 1)[0])]
        if not_graded and whole_directory is not None:
            skipped, decided = [], None
            if whole_decided is not None:
                now = {name: [fault for fault in faults if fault not in gained] for name, faults in classes.items()}
                now["detected"] = classes["detected"] + sorted(gained)
                skipped, decided = whole_decided(now, not_graded)
            replayed = [fault for fault in not_graded if fault not in set(skipped)]
            full = report["serial_whole_regrade"] = {"faults": len(replayed), "detected": 0}
            if skipped:
                full.update(skipped=len(skipped), skipped_why=decided)
            if replayed:
                # One process per fault from time zero, as the prefix: the engine's per-run guard replays
                # its native sample on this whole program too, and any difference sends every fault to Icarus.
                replay(expanded, whole_directory, sorted(ids[name] for name in replayed), full,
                       lane_serial_prefix=gross)
            else:
                full["status"] = "PASS"
            if full["status"] == "PASS":
                not_graded = list(skipped)
    for name in ("undetected", "possibly_detected"):
        classes[name] = [fault for fault in classes[name] if fault not in gained]
    classes["detected"] = classes["detected"] + sorted(gained)
    _drop_contradicted_not_excited(report, gained)
    record.update(whole_program=whole, not_graded_why=why)
    report.update(detected=len(classes["detected"]), possibly_detected=len(classes["possibly_detected"]),
                  undetected=len(classes["undetected"]), serial_prefix_regrade=record,
                  not_graded_on_serial_program=len(not_graded), not_graded_faults=not_graded)
    if report.get("status") in ("FAIL", "NOT_MEASURED"):
        report["fault_coverage_pct"] = None
    elif report.get("fault_coverage_pct") is not None:
        report["fault_coverage_pct"] = 100.0 * report["detected"] / report["faults"]
    return report


def _unscreened_spans(first, last, skipped):
    for fault in range(first, last + 1):
        if fault in skipped:
            if first < fault:
                yield first, fault - 1
            first = fault + 1
    if first <= last:
        yield first, last


def _run_vvp_span(vvp, directory, span, bench, plusargs, crashes):
    first, last = span
    previous = ""
    for attempt in (1, 2):
        process = subprocess.run([vvp, "-n", str(bench["binary"]), *plusargs[:1], f"+FIRST={first}",
                                  f"+LAST={last}", *plusargs[1:]], capture_output=True, text=True)
        # A signal can cut stdout mid-line before a timing diagnostic on stderr.
        log = previous + process.stdout
        if first == -1 and process.stderr and log and not log.endswith("\n"):
            log += "\n"
        log += process.stderr
        (directory / f"{bench['prefix']}_{first}_{last}.log").write_text(log)
        if process.returncode >= 0:
            break
        # Retry the same span once after a signal.
        crashes.append({"faults": [first, last], "attempt": attempt, "exit": process.returncode})
        if first == -1 and log:
            previous = log.rstrip("\n") + "\n"
    return process


def transition_fault_name(sites, fault):
    return f"{sites[fault // 2]} {('str', 'stf')[fault % 2]}"


def _fault_report(report, sites, facts, golden_checks, fresh, spans, records, crashes, vvp, binary):
    model, total = report["model"], report["faults"]
    unmodeled = report.get("not_modeled_sites", [])
    results, exits = {}, []
    for code, found in records:
        # A fresh replay stops at its first hard mismatch; a fault it did not detect ran every compare.
        if any((checks == "0" or int(misses) > int(checks)
                or (fresh and (int(checks) > int(golden_checks) if hard0 == "1" else checks != golden_checks))
                or (hard0 == hard1 == "1" and (int(misses) == 0 or not 1 <= int(row) <= facts["rows"])))
               for _, hard0, hard1, _, row, checks, misses in found):
            found = []
        exits.append(code)
        for fault, hard0, hard1, soft, row, _checks, _miss in found:
            results[int(fault)] = (int(hard0), int(hard1), int(soft), int(row))
    population = report.get("fault_subset", range(total))
    screened = set(report.get("sta_screened_fault_ids", ()))
    quiet = set(report.get("not_excited_fault_ids", ()))
    for member, first in report.get("equivalent_faults", ()):
        if first in results:
            # The member takes the representative's whole record, its first-detection row too. In the
            # parallel bench a scan cell's output net is compared directly, so a stem there can be hit
            # earlier than its only branch would be; the verdict agrees (the chain test and unload go
            # through the branch), the copied first-detection time is the stem's.
            results[member] = results[first]
    missing = [fault for fault in population if fault not in results and fault not in screened | quiet]
    if missing:
        failed = [f"exit {code} on faults {first}-{last}" for (first, last), code in zip(spans, exits) if code]
        report.update(status="NOT_MEASURED",
                      detail=f"Invalid or incomplete Icarus fault output; {len(missing)} faults ungraded."
                             + (" " + "; ".join(failed) if failed else ""),
                      vvp_command=[vvp, "-n", str(binary), "+FIRST=<first>", "+LAST=<last>"],
                      vvp_exits=exits, vvp_crashes=crashes, ungraded_faults=len(missing))
        return report
    classes = {"detected": [], "possibly_detected": [], "undetected": []}
    if model == "transition":
        classes["not_modeled"] = []
    first_time, state_dependent, quiet_names = {}, [], []
    if model == "transition":
        report["ordered_fault_sites"] = sites
    for fault in population:
        name = (transition_fault_name(sites, fault) if model == "transition"
                else f"{sites[fault // 2]} {('sa0', 'sa1')[fault % 2]}")
        if fault in screened or fault in quiet:
            classes["undetected"].append(name)
            if fault in quiet:
                quiet_names.append(name)
            continue
        hard0, hard1, soft, row = results[fault]
        if sites[fault // 2] in unmodeled:
            classes["not_modeled"].append(name)   # simulated fault-free: no verdict either way
        elif hard0 == hard1 == 1:
            classes["detected"].append(name)
            first_time[name] = facts["times_ps"][row - 1]
        elif hard0 or hard1 or soft:
            if hard0 != hard1:
                state_dependent.append(name)
            classes["possibly_detected"].append(name)
        else:
            classes["undetected"].append(name)
    detected = len(classes["detected"])
    report["vvp_command"] = [vvp, "-n", str(binary), "+FIRST=<first>", "+LAST=<last>"]
    report.update({
        "status": "PASS",
        "vvp_exits": exits, "vvp_crashes": crashes, "ungraded_faults": len(missing),
        "detected": detected, "possibly_detected": len(classes["possibly_detected"]),
        "undetected": len(classes["undetected"]),
        "fault_coverage_pct": 100.0 * detected / total if total and "fault_subset" not in report else None,
        "fault_coverage_definition": ("detected / all transition (slow-to-rise, slow-to-fall) faults of the pin fault "
                                      "universe" if model == "transition" else
                                      "detected / all stuck-at faults of the pin fault universe"),
        "test_coverage_pct": None,
        "test_coverage_reason": "No fault of this universe has a tool proof of untestability here.",
        "first_detection_time_ps": first_time,
        "detected_definition": ("hard compare mismatch in an independent time-zero simulation" if fresh else
                                "detected whatever the scan state: a hard compare mismatch after a fault-free "
                                "run ending with the scan chains loaded all 0 and again all 1; detected in "
                                "only one of the two, or seen only as X/Z, is possibly detected"),
        "state_dependent": state_dependent,
        "preload_cycles": facts["preload_cycles"],
        "scan_load_readback_strobes": facts["readback_strobes"],
        "classes": classes,
    })
    if "not_excited_fault_ids" in report:
        # Population order, so the IDs and names stay paired for `_drop_contradicted_not_excited`.
        report["not_excited_fault_ids"] = [fault for fault in population if fault in quiet]
        report["not_excited_faults"] = quiet_names
    return report


def _drop_contradicted_not_excited(report, detected):
    """A later stage (the serial re-grade) detected faults booked as never excited: the rule misfired
    for them. They leave the not-excited list, which then never names a detected fault, and are
    named in report["not_excited_contradicted"]."""
    names = report.get("not_excited_faults")
    wrong = sorted(set(names or ()) & set(detected))
    if not wrong:
        return report
    pairs = [(fault, name) for fault, name in zip(report["not_excited_fault_ids"], names, strict=True)
             if name not in wrong]
    report["not_excited_fault_ids"] = [fault for fault, _ in pairs]
    report["not_excited_faults"] = [name for _, name in pairs]
    report["not_excited_contradicted"] = sorted(set(report.get("not_excited_contradicted", ())) | set(wrong))
    if isinstance(report.get("not_excited"), dict):
        report["not_excited"]["faults"] = len(pairs)
    return report


def _file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _simulator_build(vvp):
    process = subprocess.run([vvp, "-V"], capture_output=True, text=True)
    return ((process.stdout + process.stderr).strip().splitlines() or [""])[0]


def _prepare_fault_shards(directory, report, bench, plusargs, spans, sites, facts, crashes, vvp):
    # The compiled bench has absolute table paths. Mount this directory at
    # the same path on every worker. Never recompile or change process spans.
    # A shard binds to this plan by content: the plan carries the digest of every
    # file a shard reads, of the fault-free controls and the simulator build.
    paths = [Path(bench["binary"])]
    if bench["prefix"] == "parallel":
        paths += [directory / name for name in ("p_load.hex", "p_exp.hex", "p_mask.hex", "p_in.hex", "p_known.hex",
                                                "p_rows.hex", "parallel_events.hex", "parallel_events.waits")]
    else:
        paths += [directory / "events.hex", directory / "events.waits"]
    paths += [Path(arg.split("=", 1)[1]) for arg in plusargs if arg.startswith("+FLOW_SDF=")]
    times = directory / "fault_row_times.bin"
    with times.open("wb") as stream:
        array("q", facts["times_ps"]).tofile(stream)
    paths.append(times)
    controls = ["vvp_-1_-1.log"] + ([] if bench["prefix"] == "vvp" else [f"{bench['prefix']}_-1_-1.log"])
    plan = {
        "files": list(map(str, sorted(paths))),
        "bench": {"binary": str(bench["binary"]), "prefix": bench["prefix"], "finish": bench["finish"].pattern},
        "plusargs": plusargs, "spans": spans, "report": report, "sites": sites,
        "facts": {key: facts[key] for key in ("rows", "preload_cycles", "readback_strobes")},
        "crashes": crashes,
        "simulator": _simulator_build(vvp),
        "digests": {str(path): _file_digest(path) for path in sorted(paths)},
        "controls": {name: _file_digest(directory / name) for name in controls},
    }
    if bench["prefix"] != "parallel" and not report.get("all_hits"):
        # Serial scan: the merge checks each span's walk against these per-row compare counts.
        plan["facts"]["row_checks"] = None if facts.get("row_checks") is None else list(facts["row_checks"])
    if report.get("all_hits"):
        plan["facts"]["hit_windows"] = facts["hit_windows"]
    elif bench["prefix"] == "parallel":
        # Keep the legal compare events from preparation, before the tables go to workers.
        plan["bench"]["stops"] = sorted(bench["stops"])
    pending = directory / "fault_shards.json.part"
    pending.write_text(json.dumps(plan) + "\n")
    pending.replace(directory / "fault_shards.json")


def _fault_shard_plan(directory):
    return json.loads((Path(directory) / "fault_shards.json").read_text())


def shard_binding(directory):
    """The prepared bundle a shard ran on: the plan's own digest. The plan names the fault
    list, spans and simulator arguments and carries the digest of every file it uses."""
    return _file_digest(Path(directory) / "fault_shards.json")


def check_prepared_bundle(directory, *, controls=True):
    """ValueError naming the first prepared file whose content differs from the plan.
    A worker has no use for the fault-free control logs (`controls=False`)."""
    directory = Path(directory)
    plan = _fault_shard_plan(directory)
    digests, logs = plan.get("digests"), plan.get("controls")
    if not isinstance(digests, dict) or sorted(digests) != sorted(plan["files"]) or not isinstance(logs, dict):
        raise ValueError(f"The prepared plan in {directory} has no content digest of its files; prepare it again.")
    checked = [*digests.items(), *((str(directory / name), digest) for name, digest in logs.items() if controls)]
    for path, digest in checked:
        if not Path(path).is_file() or _file_digest(path) != digest:
            raise ValueError(f"Prepared file {path} is missing or differs from the plan in {directory}.")
    return plan


def run_fault_shard(directory, first, last, output, *, jobs=1, vvp="vvp"):
    """Run an inclusive range of complete prepared simulator spans on this
    copy of the prepared bundle, after checking it is the plan's content."""
    plan = check_prepared_bundle(directory, controls=False)
    binding = shard_binding(directory)
    build = _simulator_build(vvp)
    if build != plan["simulator"]:
        raise ValueError(f"Simulator build {build!r} differs from the prepared {plan['simulator']!r}.")
    spans = [span for span in plan["spans"] if first <= span[0] and span[1] <= last]
    if not spans or spans[0][0] != first or spans[-1][1] != last:
        raise ValueError("The range must begin and end on prepared simulator span boundaries.")
    output = Path(output)
    bench = dict(plan["bench"])
    finish = re.compile(bench["finish"])

    def run(span):
        crashes = []
        process = _run_vvp_span(vvp, output.parent, span, bench, plan["plusargs"], crashes)
        records = _completed_vvp_records(process, span, finish)
        headers = [match[0] for match in _RANGE_RE.finditer(process.stdout)]
        if records:
            _fault_range_header(process.stdout, span)
        item = {"span": span, "exit": process.returncode, "crashes": crashes,
                "header": "\n".join(headers),
                "walk": [match[0] for match in _WALK_RE.finditer(process.stdout)],
                "records": ["FAULT_GRADE " + " ".join(record) for record in records]}
        if plan["report"].get("all_hits"):
            hits = _hit_lines(process.stdout)
            try:
                _matrix_records(hits, records, plan["facts"]["rows"], bench["prefix"],
                                fresh=plan["report"].get("fresh_replay", False))
            except ValueError:
                item["records"] = []
            item["hits"] = hits
        return item

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        spans = list(pool.map(run, spans))
    pending = output.with_suffix(output.suffix + ".part")
    pending.write_text(json.dumps({"binding": binding, "spans": spans}) + "\n")
    pending.replace(output)
    return all(span["records"] for span in spans)


def merge_fault_shards(directory, outputs, *, vvp="vvp"):
    """Reduce the entire native fault population with the normal grader. Every shard
    must carry this plan's binding (graded on the same prepared content) and the
    spans must cover the plan exactly once; a refusal names the shard and span."""
    try:
        directory = Path(directory)
        plan = check_prepared_bundle(directory)
        binding = shard_binding(directory)
        serial = (directory / "vvp_-1_-1.log").read_text()
        prefix = plan["bench"]["prefix"]
        control = serial if prefix == "vvp" else (directory / f"{prefix}_-1_-1.log").read_text()
        dimensions = _fault_range_header(control, (-1, -1))
        golden, = _GRADE_RE.findall(serial)
        expected = {tuple(span) for span in plan["spans"]}
        found, matrix, walks, sources = {}, {}, {}, {}
        for path in outputs:
            try:
                shard = json.loads(Path(path).read_text())
                spans = shard["spans"]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"Unreadable or truncated Icarus fault shard {path}: {exc}") from exc
            if shard.get("binding") != binding:
                raise ValueError(f"Foreign Icarus fault shard {path}: not graded on the prepared bundle "
                                 f"(binding {shard.get('binding')}, prepared {binding}).")
            for span in spans:
                key = tuple(span["span"])
                if key in found:
                    raise ValueError(f"Unexpected or duplicate Icarus fault span {list(key)} in {path} "
                                     f"(also in {sources[key]}).")
                if key not in expected:
                    raise ValueError(f"Unexpected or overlapping Icarus fault span {list(key)} in {path}: "
                                     "not a prepared span.")
                try:
                    header = _fault_range_header(span["header"], key)
                except ValueError as exc:
                    raise ValueError(f"{exc} Span {list(key)} in {path}.") from exc
                if header != dimensions:
                    raise ValueError(f"Icarus fault range pattern or row count differs from the control: span "
                                     f"{list(key)} in {path}.")
                records = [_GRADE_RE.fullmatch(line) for line in span["records"]]
                first, last = key
                if (span["exit"] != 0 or len(records) != last - first + 1
                        or any(not match or match[1] != str(fault) for fault, match in enumerate(records, first))):
                    raise ValueError(f"Invalid or incomplete Icarus fault output: span {list(key)} in {path} "
                                     f"(exit {span['exit']}, {len(records)} of {last - first + 1} records).")
                groups = [match.groups() for match in records]
                if plan["report"].get("all_hits"):
                    try:
                        _matrix_records(span["hits"], groups, plan["facts"]["rows"], prefix,
                                        fresh=plan["report"].get("fresh_replay", False))
                    except ValueError as exc:
                        raise ValueError(f"{exc} Span {list(key)} in {path}.") from exc
                    matrix[key] = span["hits"]
                found[key] = (0, groups, span["crashes"])
                walks[key] = span.get("walk")
                sources[key] = str(path)
        if found.keys() != expected:
            missing = sorted(expected - found.keys())
            raise ValueError(f"Missing Icarus fault spans: {len(missing)} of {len(expected)}, "
                             + ", ".join(str(list(span)) for span in missing[:20]) + (" ..." if len(missing) > 20 else ""))
        if prefix == "parallel" and not plan["report"].get("all_hits"):
            bench = plan["bench"]
            bench["checks"] = plan["report"]["fault_simulation"]["fault_free_checks"]
            bench["stops"] = set(map(tuple, bench.get("stops", ())))
            bad = [key for key, (_, groups, _) in found.items() if not _scan_walk(groups, None, bench, plan["facts"])]
            if bad:
                raise ValueError(f"Invalid or incomplete Icarus parallel scan walk: span {list(bad[0])} in "
                                 f"{sources[bad[0]]}.")
        elif prefix != "parallel" and not plan["report"].get("all_hits"):
            if "row_checks" not in plan["facts"]:
                raise ValueError("The prepared serial plan has no per-row compare counts to check the scan walk.")
            bad = [key for key in found if plan["facts"]["row_checks"] is not None and (
                not isinstance(walks[key], list)
                or not _scan_walk(found[key][1], "\n".join(walks[key]), plan["bench"], plan["facts"]))]
            if bad:
                raise ValueError(f"Invalid or incomplete Icarus serial scan walk: span {list(bad[0])} in "
                                 f"{sources[bad[0]]}.")
        times = array("q")
        times.frombytes((directory / "fault_row_times.bin").read_bytes())
        spans = [tuple(span) for span in plan["spans"]]
        crashes = plan["crashes"] + [crash for span in spans for crash in found[span][2]]
        report = plan["report"]
        facts = {**plan["facts"], "times_ps": times}
        report = _fault_report(report, plan["sites"], facts, golden[5], report.get("fresh_replay", False), spans,
                               (found[span][:2] for span in spans), crashes, vvp, plan["bench"]["binary"])
        if report.get("all_hits") and report["status"] == "PASS":
            report["fault_hits"] = _matrix_report((matrix[span] for span in spans), facts, prefix)
        return report
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        return {"tool": "Icarus Verilog", "status": "NOT_MEASURED", "detail": str(exc)}


_INVERTER_RE = re.compile(r"\(?\s*!\s*([A-Za-z_]\w*)\s*\)?|\(?\s*([A-Za-z_]\w*)\s*'\s*\)?")


def liberty_logic(liberty_paths):
    """Per Liberty cell: output pins, constant outputs, the inputs some function
    (`function`, `three_state`, `state_function`) or flip-flop / latch /
    statetable group reads, and buffer outputs (function is one input). A
    statetable names the inputs it reads in its first argument and its state
    nodes in the second."""
    from libparse import LibertyParser

    tokens = lambda items: {token for text in items for token in re.findall(r"[A-Za-z_]\w*", text)}
    cells = {}
    for path in map(Path, liberty_paths):
        with path.open(encoding="utf8") as stream:
            library = LibertyParser(stream).ast
        for cell in ([library] if library.id == "cell" else library.children):
            if cell.id != "cell":
                continue
            inputs, outputs, texts, functions, pin_texts, groups, asynchronous = set(), set(), [], {}, {}, [], []
            clocking, inouts, three_state = [], set(), []
            stack = list(cell.children)
            while stack:
                node = stack.pop()
                if node.id in ("bus", "bundle", "ff", "latch", "statetable"):
                    stack.extend(node.children)
                    if node.id not in ("bus", "bundle"):
                        args = [str(arg).strip('"') for arg in node.args]
                        group = [str(attr.value) for attr in node.children if hasattr(attr, "value")]
                        if node.id == "statetable":
                            group, args = group + args[:1], args[1:]
                        texts += group
                        groups.append((tokens(args), group))
                        asynchronous += [str(attr.value) for attr in node.children
                                         if hasattr(attr, "value") and attr.id in ("clear", "preset")]
                        clocking += [str(attr.value) for attr in node.children
                                     if hasattr(attr, "value") and attr.id in ("clocked_on", "clocked_on_also")]
                    continue
                if node.id != "pin":
                    continue
                name = str(node.args[0]).strip('"')
                attrs = {attr.id: str(attr.value).strip('"') for attr in node.children if hasattr(attr, "value")}
                direction = attrs.get("direction")
                (inputs if direction == "input" else outputs if direction in ("output", "inout") else set()).add(name)
                if direction == "inout":
                    inouts.add(name)
                if "three_state" in attrs:
                    three_state.append(attrs["three_state"])
                for key in ("function", "three_state", "state_function"):
                    if key in attrs:
                        texts.append(attrs[key])
                        pin_texts.setdefault(name, []).append(attrs[key])
                if "function" in attrs:
                    functions[name] = attrs["function"].strip()
            read = tokens(texts)
            reads = {}
            for pin in outputs:
                if pin not in pin_texts:
                    reads[pin] = set(inputs)          # no function: assume it may read every input
                    continue
                found = tokens(pin_texts[pin])
                for state, group in groups:           # a flip-flop or latch output reads its group's pins
                    if found & state:
                        found |= tokens(group)
                reads[pin] = found & inputs
            cells[str(cell.args[0]).strip('"')] = {
                "outputs": outputs,
                "constant_outputs": {pin: int(text) for pin, text in functions.items() if text in ("0", "1")},
                "buffer_outputs": {pin: text for pin, text in functions.items() if text in inputs},
                "inverter_outputs": {pin: match[1] or match[2] for pin, text in functions.items()
                                     if (match := _INVERTER_RE.fullmatch(text)) and (match[1] or match[2]) in inputs},
                "unread_inputs": inputs - read,
                "reads": reads,
                "asynchronous_inputs": tokens(asynchronous) & inputs,
                "clock_inputs": tokens(clocking) & inputs,
                "sequential": any(node.id in ("ff", "ff_bank", "latch", "latch_bank", "statetable")
                                  for node in cell.children),
                "latch": any(node.id in ("latch", "latch_bank") for node in cell.children),
                "inouts": inouts,
                "three_state_inputs": tokens(three_state) & (inputs | inouts),
                "statetable": any(node.id == "statetable" for node in cell.children)}
    return cells


def _reads(info, output, pin):
    """Whether the Liberty function of `output` reads input `pin` (unknown: assume it does)."""
    reads = info.get("reads")
    return reads is None or output not in reads or pin in reads[output]


def asynchronous_pins_reached(netlist_text, top, port, logic):
    """Asynchronous set/reset pins (Liberty `clear`/`preset` of a flip-flop or
    latch) that `port` reaches through any cell of the netlist, sequential cells
    included. Every input is assumed to reach every output of its cell, so the
    answer can only err towards finding a pin. A load on a cell the Liberty does
    not describe, or on a cell described by a `statetable` (no clear/preset to
    read), is counted as reached too."""
    import sdf_gate_sim as native

    _ports, body = top_ports(netlist_text, top)
    loads, outputs_of = {}, {}
    for statement in native._INSTANCE_STMT_RE.finditer(body):
        if statement[1] in ("module", "input", "output", "inout", "wire", "assign", "reg"):
            continue
        name, info = statement[2].lstrip("\\").strip(), logic.get(statement[1], {})
        connections = [(pin.lstrip("\\"), net.strip()) for pin, net in native._CONN_RE.findall(statement[3])]
        outs = [net for pin, net in connections if pin in info.get("outputs", ())]
        for pin, net in connections:
            if pin not in info.get("outputs", ()) and net:
                loads.setdefault(net, []).append((name, pin, statement[1], outs))
    for left, right in re.findall(r"assign\s+(\\\S+|[\w\[\]$]+)\s*=\s*(\\\S+|[\w\[\]$]+)\s*;", body):
        loads.setdefault(right.strip(), []).append((None, None, None, [left.strip()]))
    reached, seen, stack = [], set(), [port]
    while stack:
        net = stack.pop()
        if net in seen:
            continue
        seen.add(net)
        for name, pin, cell, outs in loads.get(net, []):
            if cell is not None and cell not in logic:
                reached.append(f"{name}.{pin} (cell not in Liberty)")
            elif cell is not None and logic[cell].get("statetable"):
                reached.append(f"{name}.{pin} (statetable cell)")
            elif cell is not None and pin in logic[cell].get("asynchronous_inputs", ()):
                reached.append(f"{name}.{pin}")
            stack.extend(outs)
    return sorted(set(reached))


def transition_fault_classes(netlist_text, top, logic, scan_chains, *, control_ports=()):
    """Class and reason for each existing transition site, independent of polarity.

    An input-pin fault follows its own branch, while an output-pin fault
    follows the driven net. The connectivity walk stops at sequential inputs.
    `scan_chains` are the expanded STIL chains; `control_ports` are declared
    scan-enable, reset and other test-mode inputs from the design.
    """
    ports, cells, _, _, _ = _cell_graph(netlist_text, top, logic)
    _, sites = fault_sites(netlist_text, top)
    control_ports = tuple(control_ports)
    scan_inputs, scan_outputs = set(), set()
    for chain in scan_chains:
        names = [_name(cell) for cell in chain["cells"]]
        scan_in, scan_out = (_name(chain[key]) for key in ("scan_in", "scan_out"))
        scan_outputs.add(scan_out)
        for name, (incoming, _) in zip(names, scan_chain_nets(netlist_text, top, logic, scan_in, scan_out, names)):
            cell, pins = cells[name]
            scan_inputs.update(f"{name}.{pin}" for pin, net in pins.items()
                               if net == incoming and pin not in logic[cell]["outputs"])

    preceding, transparent = {}, {}
    clocks, controls, data = set(), set(), set()

    def edge(source, target, *, buffer=False):
        preceding.setdefault(target, set()).add(source)
        if buffer:
            transparent.setdefault(source, set()).add(target)

    for name, (cell, pins) in cells.items():
        info = logic.get(cell, {})
        outputs = info.get("outputs", ())
        for pin, net in pins.items():
            if not net:
                continue
            net = net.lstrip("\\")
            site = f"{name}.{pin}"
            if pin in outputs:
                edge(site, net, buffer=True)
                continue
            edge(net, site, buffer=True)
            if info.get("sequential") and _clocks_reached({name: (cell, {pin: net})}, logic, (), (net,)):
                clocks.add(site)
            elif pin in info.get("asynchronous_inputs", ()):
                controls.add(site)
            elif info.get("sequential") or not info:
                if site not in scan_inputs:
                    data.add(site)
            else:
                for out in outputs:
                    if pins.get(out) and _reads(info, out, pin):
                        edge(site, f"{name}.{out}",
                             buffer=set((info.get("reads") or {}).get(out) or ()) == {pin}
                             or info.get("buffer_outputs", {}).get(out) == pin)

    _, body = top_ports(netlist_text, top)
    for target, source in re.findall(r"assign\s+(\\\S+|[\w\[\]$]+)\s*=\s*(\\\S+|[\w\[\]$]+)\s*;", body):
        edge(source.lstrip("\\"), target.lstrip("\\"), buffer=True)
    for port in ports:
        if port["direction"] == "input":
            continue
        name = port["name"]
        if port["left"] is None:
            data.add(name)
        else:
            low, high = sorted((port["left"], port["right"]))
            data.update(f"{name}[{bit}]" for bit in range(low, high + 1))

    def reach(seeds, edges):
        seen, todo = set(seeds), list(seeds)
        while todo:
            for node in edges.get(todo.pop(), ()):
                if node not in seen:
                    seen.add(node)
                    todo.append(node)
        return seen

    clock_cone = reach(clocks, preceding)
    async_cone = reach(controls, preceding)
    declared_controls = reach(control_ports, transparent)
    scan_path = reach(scan_inputs | scan_outputs, preceding)
    functional_path = reach(data - scan_outputs, preceding)
    declared_reasons = {
        port: "declared control port with asynchronous loads" if
        any(" (" not in pin for pin in asynchronous_pins_reached(netlist_text, top, port, logic))
        else "declared scan or test control port"
        for port in control_ports
    }
    classified = {}
    for site in sites:
        if site in clock_cone:
            kind, reason = "clock", "reaches a sequential clock pin"
        elif site in async_cone:
            kind, reason = "control", "reaches an asynchronous set or reset pin"
        elif site in declared_controls:
            kind, reason = "control", declared_reasons.get(site, "on a declared scan or test control branch")
        elif site in scan_path and site not in functional_path:
            kind, reason = "scan_path", "reaches a scan input or scan-out without a functional sink"
        else:
            kind, reason = "data", "functional fanout" if site in functional_path else "no clock, control or scan path"
        classified[site] = {"class": kind, "reason": reason}
    return classified


def held_ports(native):
    """{input port: 0 or 1} for every tester input the program drives at one level in every cycle
    (only drive-low or only drive-high events, at least one)."""
    from serial_scan_stil import _cycle_events

    roles = {_name(signal["name"]): signal["role"] for signal in native["signals"]}
    seen = {name: set() for name, role in roles.items() if role == "In"}
    for _, _, events, _, _ in _cycle_events(native, roles):
        for _, name, event, _ in events:
            if name in seen:
                seen[name].add(event)
    return {name: int(events == {"U"}) for name, events in seen.items() if events in ({"D"}, {"U"})}


def held_sites(netlist_text, top, logic, ports):
    """Fault sites whose net keeps one level for the whole program: driven only through
    combinational cells (or assigns) from the held tester inputs `ports` and from ties, every
    driver of the net included. Neither transition fault of such a pin is ever excited."""
    norm = lambda net: net.lstrip("\\").strip()
    top_ports_, cells, _, _, tied = _cell_graph(netlist_text, top, logic)
    _, body = top_ports(netlist_text, top)
    inputs = set()
    for port in top_ports_:
        if port["direction"] == "input":
            inputs.update([port["name"]] if port["left"] is None else
                          [f"{port['name']}[{bit}]" for bit in range(min(port["left"], port["right"]),
                                                                    max(port["left"], port["right"]) + 1)])
    drivers = {}
    for name, (cell, pins) in cells.items():
        for out in logic.get(cell, {}).get("outputs", ()):
            if pins.get(out):
                drivers.setdefault(norm(pins[out]), []).append((name, out))
    for target, source in re.findall(r"assign\s+(\\\S+|[\w\[\]$]+)\s*=\s*(\\\S+|[\w\[\]$]+)\s*;", body):
        drivers.setdefault(norm(target), []).append((None, norm(source)))
    # A cell without Liberty facts may drive any net it touches.
    unknown = {norm(net) for cell, pins in cells.values() if cell not in logic for net in pins.values() if net}
    held = set(ports) - unknown
    constant = {norm(net) for net in tied} | {net for net in held if net not in drivers}

    def settled(name, out):
        if name is None:
            return out in constant
        cell, pins = cells[name]
        if logic.get(cell, {}).get("sequential"):
            return False
        read = _sources(logic, cell, pins, out)
        # An unconnected bidirectional pin the function does not read (a pad's supply pin) carries no signal.
        function = set((logic[cell].get("reads") or {}).get(out) or ())
        return read is not None and all(pins.get(pin) and norm(pins[pin]) in constant
                                        for pin in read if pin in function or pins.get(pin))

    changed = True
    while changed:
        changed = False
        for net, sources in drivers.items():
            if net in constant or net in unknown or (net in inputs and net not in held):
                continue
            if all(settled(*source) for source in sources):
                constant.add(net)
                changed = True
    found = {net for net in constant if net in inputs or net in drivers}
    for name, (cell, pins) in cells.items():
        found.update(f"{name}.{pin}" for pin, net in pins.items() if net and norm(net) in constant)
    return found


def _screen_counts(sites, classes, screened, held, slack_ns):
    """Count the selected fault polarities, including a one-polarity subset only once."""
    def counts(ids):
        by_class = Counter(classes[sites[f // 2]]["class"] for f in ids)
        return {kind: by_class[kind] for kind in ("clock", "control", "scan_path", "data")}

    return {"screened_faults_by_class": counts(screened), "held_faults_by_class": counts(held),
            "minimum_screened_slack_ns": min((min(values.values()) for values in slack_ns.values()), default=None)}


def small_delay_screen(directory, netlist_text, sta_netlist, top, logic, libraries, native, sites, classes,
                       unmodeled, sdf, delay_ps, scan, reset):
    """(held fault IDs, slack-screened fault IDs, {screened site: {mode: slack ns}}) for a small delay
    of `delay_ps` on the tester program `native`. Neither set is simulated; both stay in the population
    as undetected. Held faults sit on sites the program holds constant (`held_sites`) and are booked as
    not excited (`book_not_excited`); they are not slack-screened. Unmodeled sites are left to the grade."""
    from sdd_sta_screen import screened_faults

    unmodeled = set(unmodeled)
    # A detected structural exclusion contradicts the coverage denominator.
    # Leave both polarities for the same native checks as an unscreened run.
    chain = [_name(cell) for group in native.get("scan_chains", []) for cell in group["cells"]]
    structural = structural_classes(netlist_text, top, [f"{site} sa{v}" for site in sites for v in (0, 1)],
                                    logic, chain)
    excluded = {fault.rsplit(" ", 1)[0] for fault, kind in structural.items() if kind in ("tied", "unobservable")}
    held = held_sites(netlist_text, top, logic, held_ports(native))
    eligible = held - unmodeled - excluded
    ids = [fault for index, site in enumerate(sites) if site in eligible for fault in (2 * index, 2 * index + 1)]
    screened, slack = screened_faults(directory, sta_netlist, top, libraries, native, sites, classes,
                                      unmodeled | held | excluded, sdf, delay_ps, scan, reset, constant=held)
    return ids, screened, slack


def structural_classes(netlist_text, top, faults, logic, chain_cells):
    """Classify faults by plain connectivity, without a solver.

    tied: the site's net carries a constant (a tie output or an assigned
      constant, followed through buffers only) and the fault sticks it at
      that same value.
    unobservable: the fault's effect has no path, through pins the cells'
      Liberty functions read, to a scan-chain flop or an output port.
    needs_pad_parametric_test: a pin no Liberty function reads, on a tied net,
      stuck at the opposite value; or a tie output stuck at the opposite value
      whose every load is such a pin. Only a parametric test sees these.
    Anything else is None (not classified here). A continuous assign is a
    wire: its right-hand side drives its left-hand side for both rules.
    """
    import sdf_gate_sim as native

    ports, body = top_ports(netlist_text, top)
    pins, cell_of, drivers, loads = {}, {}, {}, {}
    for statement in native._INSTANCE_STMT_RE.finditer(body):
        if statement[1] in ("module", "input", "output", "inout", "wire", "assign", "reg"):
            continue
        name = statement[2].lstrip("\\").strip()
        cell_of[name] = statement[1]
        pins[name] = {pin.lstrip("\\"): net.strip() for pin, net in native._CONN_RE.findall(statement[3])}
        info = logic.get(statement[1], {})
        for pin, net in pins[name].items():
            (drivers if pin in info.get("outputs", ()) else loads).setdefault(net, []).append((name, pin))
    opaque = {net for name, cell in cell_of.items() if not logic.get(cell, {}).get("outputs")
              for net in pins[name].values()}
    driving_ports = {bit for port in ports if port["direction"] != "output"
                     for bit in ([port["name"]] if port["left"] is None else
                                 [f"{port['name']}[{index}]" for index in range(min(port["left"], port["right"]),
                                                                              max(port["left"], port["right"]) + 1)])}
    aliases, unread_assigns = _assign_aliases(body, driven={*drivers, *opaque, *driving_ports})
    for target, source in aliases:
        if isinstance(source, str):
            loads.setdefault(source, []).append((None, target))
    constant = {target: source for target, source in aliases if source in (0, 1)}
    for name, cell in cell_of.items():
        for pin, value in logic.get(cell, {}).get("constant_outputs", {}).items():
            if pin in pins[name]:
                constant[pins[name][pin]] = value
    changed = True
    while changed:
        changed = False
        for target, source in aliases:
            if isinstance(source, str) and source in constant and target not in constant:
                constant[target] = constant[source]
                changed = True
        for name, cell in cell_of.items():
            for out, source in logic.get(cell, {}).get("buffer_outputs", {}).items():
                net, feed = pins[name].get(out), pins[name].get(source)
                if net and feed in constant and net not in constant:
                    constant[net] = constant[feed]
                    changed = True
    chain = {cell.strip('"') for cell in chain_cells}
    observable = {port["name"] for port in ports if port["direction"] != "input"}
    observable |= {f"{port['name']}[{bit}]" for port in ports if port["direction"] != "input"
                   and port["left"] is not None
                   for bit in range(min(port["left"], port["right"]), max(port["left"], port["right"]) + 1)}
    observable |= {net for name in chain if name in pins for net in pins[name].values()}
    base = lambda net: net.split(" ")[0] if net.startswith("\\") else re.sub(r"\s*\[\s*\d+\s*\]$", "", net)
    candidates = {*loads, *drivers, *observable, *unread_assigns,
                  *(net for pair in aliases for net in pair if isinstance(net, str))}
    observable |= {net for net in candidates if base(net) in unread_assigns}
    changed = True
    while changed:
        changed = False
        for target, source in aliases:
            if isinstance(source, str) and target in observable and source not in observable:
                observable.add(source)
                changed = True
        for name, cell in cell_of.items():
            if name in chain:
                continue
            info = logic.get(cell, {})
            for out in info.get("outputs", ()):
                if pins[name].get(out) not in observable:
                    continue
                for pin, net in pins[name].items():
                    if (pin not in info.get("outputs", ()) and pin not in info.get("unread_inputs", ())
                            and _reads(info, out, pin) and net not in observable):
                        observable.add(net)
                        changed = True

    def unread_load(item):
        name, pin = item
        if name is None:              # an assign reads its source only where its target is seen
            return pin not in observable
        return pin in logic.get(cell_of[name], {}).get("unread_inputs", ())

    classes = {}
    for fault in faults:
        site, polarity = fault.rsplit(" sa", 1)
        value = int(polarity)
        instance, _, pin = site.rpartition(".")
        if instance in pins and pin in pins[instance]:
            net, info = pins[instance][pin], logic.get(cell_of[instance], {})
            is_output = pin in info.get("outputs", ())
        else:
            net, info, is_output = site, {}, True
        verdict = None
        if constant.get(net) == value:
            verdict = "tied"
        elif not is_output and pin in info.get("unread_inputs", ()):
            verdict = "needs_pad_parametric_test" if net in constant else None
        elif is_output and net in constant and loads.get(net) and all(map(unread_load, loads[net])):
            verdict = "needs_pad_parametric_test"
        elif is_output and net not in observable:
            verdict = "unobservable"
        elif (not is_output and instance not in chain
              and not any(pins[instance].get(out) in observable and _reads(info, out, pin)
                          for out in info.get("outputs", ()))):
            verdict = "unobservable"
        classes[fault] = verdict
    return classes


def _uncommented(text):
    """Verilog text with its // and /* */ comments, (* *) attributes and strings blanked, read left
    to right so that an escaped identifier stays whole and a comment mark inside a string does not count."""
    return re.sub(r'(\\\S+)|"(?:\\.|[^"\\])*"|\(\*(?!\s*\))(?:"(?:\\.|[^"\\])*"|[^"])*?\*\)|//[^\n]*|/\*.*?\*/',
                  lambda match: match[1] or " ", text, flags=re.S)


def _assign_aliases(body, driven=()):
    """([(target bit, source bit or 0/1)], names in assigns that are not followed).

    An assign is followed only when it is resolved exactly, bit for bit: every name in it has
    its width from a plain declaration (`input|output|inout|wire [m:l] names;`), each select lies
    in that range, every constant is unsigned with its size written out and only 0/1 digits,
    both sides have the same number of bits, and no target bit is an input or inout port, a net
    in `driven` (the cells' output nets) or the target of another assign. Anything else leaves
    the whole statement unread: nothing is tied through it, and every name it mentions is
    returned so the caller keeps every bit of it observable."""
    body = _uncommented(body)
    name_re = r"\\\S+|[A-Za-z_][\w$]*"

    def selected(name, high, low):
        space = " " if name.startswith("\\") else ""
        step = -1 if high >= low else 1
        return [f"{name}{space}[{bit}]" for bit in range(high, low + step, step)]

    widths, unknown, inputs = {}, set(), set()
    for statement in body.split(";"):
        declared = re.fullmatch(rf"\s*(input|output|inout|wire)\s+(?:wire\s+)?(?:\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]\s*)?"
                                rf"((?:{name_re})(?:\s*,\s*(?:{name_re}))*)\s*", statement)
        if not declared:
            if re.match(r"\s*(input|output|inout|wire|reg|tri[01]?|triand|trior|trireg|wand|wor|supply[01]|logic|uwire"
                        r"|integer)\b", statement):
                unknown.update(re.findall(name_re, statement))
            continue
        kind, left, right, names = declared.groups()
        for name in re.findall(name_re, names):
            width = None if left is None else (int(left), int(right))
            if widths.setdefault(name, width) != width:
                unknown.add(name)
            if kind in ("input", "inout"):
                inputs.update([name] if width is None else selected(name, *width))

    def split(text):
        parts, depth, start = [], 0, 0
        for index, char in enumerate(text):
            depth += (char == "{") - (char == "}")
            if char == "," and depth == 0:
                parts.append(text[start:index])
                start = index + 1
        return parts + [text[start:]]

    def bits(text):
        text = text.strip()
        if text.startswith("{") and text.endswith("}"):
            inner = text[1:-1].strip()
            repeat = re.fullmatch(r"(\d+)\s*\{(.*)\}", inner, re.S)
            parts = [bits(part) for part in split(repeat[2] if repeat else inner)]
            if any(part is None for part in parts) or (repeat and int(repeat[1]) < 1):
                return None
            return [bit for part in parts for bit in part] * (int(repeat[1]) if repeat else 1)
        number = re.fullmatch(r"(\d+)\s*'\s*([bBoOhHdD])\s*([0-9a-fA-F_]+)", text)
        if number:
            size, base, digits = int(number[1]), number[2].lower(), number[3].replace("_", "")
            radix = {"b": 2, "o": 8, "d": 10, "h": 16}[base]
            if not digits or size < 1 or any(int(digit, 16) >= radix for digit in digits):
                return None
            value = int(digits, radix)
            return [int(bit) for bit in format(value, f"0{size}b")] if value < 1 << size else None
        select = re.fullmatch(rf"({name_re})\s*(?:\[\s*(\d+)\s*(?::\s*(\d+)\s*)?\])?", text)
        if not select or select[1] not in widths or select[1] in unknown:
            return None
        name, high, low, width = select[1], select[2], select[3], widths[select[1]]
        if high is None:
            return [name] if width is None else selected(name, *width)
        high, low = int(high), int(high if low is None else low)
        if width is None or not all(min(width) <= bit <= max(width) for bit in (high, low)) or (
                high != low and (high > low) != (width[0] > width[1])):
            return None
        return selected(name, high, low)

    statements, assigned, unresolved = [], Counter(), set()
    for target, source in re.findall(r"\bassign\s+((?:\\\S+\s|[^=;])+?)\s*=\s*((?:\\\S+\s|[^;])+?)\s*;", body):
        left, right = bits(target), bits(source)
        exact = (left is not None and right is not None and len(left) == len(right)
                 and all(isinstance(bit, str) and bit not in inputs and bit not in driven for bit in left))
        statements.append((target + " " + source, list(zip(left, right)) if exact else None))
        if left is not None and all(isinstance(bit, str) for bit in left):
            assigned.update(left)
        else:                         # every name of a target that cannot be resolved may be driven
            unresolved.update(re.findall(name_re, target))
    base = lambda bit: bit.split(" ")[0] if bit.startswith("\\") else re.sub(r"\[\d+\]$", "", bit)
    aliases, unread = [], set()
    for text, pairs in statements:
        if pairs is None or any(assigned[target] > 1 or base(target) in unresolved for target, _ in pairs):
            unread.update(re.findall(name_re, text))
        else:
            aliases += pairs
    return aliases, unread


def _strobes(native):
    """{output pin: [(absolute ps, expected 0/1)]} of a program's L/H compares."""
    from native_stil_readback import _name, _time

    found, start = {}, 0
    for cycle in native["cycles"]:
        if cycle.get("iddq") or "pins" not in cycle:
            continue
        for pin in cycle["pins"]:
            for event in pin.get("events") or []:
                if event["event"] in ("L", "H"):
                    found.setdefault(_name(pin["name"]), []).append(
                        (start + _time(event["time"]) * 1000, int(event["event"] == "H")))
        start += _time(cycle["period"]) * 1000
    return {name: sorted(items) for name, items in found.items()}


def _cell_graph(netlist_text, top, logic):
    """(ports, {instance: (cell, {pin: net})}, {net: [(instance, output pin)]}, assigned nets, tie nets)."""
    import sdf_gate_sim as native_netlist

    ports, body = top_ports(netlist_text, top)
    cells, drivers = {}, {}
    for statement in native_netlist._INSTANCE_STMT_RE.finditer(body):
        if statement[1] in ("module", "input", "output", "inout", "wire", "assign", "reg"):
            continue
        name = statement[2].lstrip("\\").strip()
        pins = {pin.lstrip("\\"): net.strip() for pin, net in native_netlist._CONN_RE.findall(statement[3])}
        cells[name] = (statement[1], pins)
        for pin, net in pins.items():
            if pin in logic.get(statement[1], {}).get("outputs", ()):
                drivers.setdefault(net, []).append((name, pin))
    assigned = set(re.findall(r"assign\s+(\\\S+|[\w\[\]$]+)\s*=", body))
    tied = {pins[pin] for cell, pins in cells.values()
            for pin in logic.get(cell, {}).get("constant_outputs", {}) if pin in pins}
    return ports, cells, drivers, assigned, tied


def _sources(logic, cell, pins, out):
    """Pins an output depends on, or None when they cannot be identified."""
    info = logic.get(cell)
    if info is None or "inouts" not in info:   # facts without the bidirectional pins are not enough
        return None
    read = (info.get("reads") or {}).get(out)
    read = set(pins) - set(info.get("outputs", ())) if read is None else set(read)
    read |= set(info.get("inouts", ())) - {out}
    return read if read or out in info.get("constant_outputs", {}) else None


def _held_by_fault(fault, cells, drivers, tied, logic):
    """(fault net, nets held constant by the fault, instance pins held by a pin fault).

    A held input of a cell whose output reads only that pin holds the output."""
    site, _ = fault.rsplit(" sa", 1)
    instance, _, pin = site.rpartition(".")
    constant, blocked_pins = set(tied), set()
    if instance in cells and pin in cells[instance][1]:
        cell, pins = cells[instance]
        fault_net = pins[pin]
        if pin in logic.get(cell, {}).get("outputs", ()):
            constant.add(fault_net)
        else:
            blocked_pins.add((instance, pin))
    else:
        fault_net = site
        constant.add(site)
    changed = True
    while changed:
        changed = False
        for name, (cell, pins) in cells.items():
            info = logic.get(cell, {})
            for out in info.get("outputs", ()):
                if out not in pins or pins[out] in constant or len(drivers.get(pins[out], [])) != 1:
                    continue
                read = _sources(logic, cell, pins, out)
                if read is None or len(read) != 1:
                    continue
                (source,) = read
                if source in pins and (pins[source] in constant or (name, source) in blocked_pins):
                    constant.add(pins[out])
                    changed = True
    return fault_net, constant, blocked_pins


def clock_blocked_detections(netlist_text, top, faults, logic, native):
    """Possibly-detected faults whose faulty response at a strobed pin is provably a constant.

    A fault upgrades to detected at output pin P when, with the fault present:
    every sequential cell in P's fan-in cone is an edge-triggered flip-flop (no
    latch, no statetable, no set/reset) whose every clock pin is held constant
    by the fault (its own net or pin, followed through cells whose output reads
    exactly one input pin and no bidirectional pin); the cone otherwise reaches
    only ties (never a chip input, an undriven or multiply driven net, an output
    whose read pins are unknown, or a bidirectional pin); and the fault does not
    reach a three-state enable of P's driver (a disabled driver is a floating
    pin, not a level). The faulty value at P is then one unknown constant for
    the whole program, which is one power-up (the expanded program is one
    continuous cycle list), while the good machine is compared at P with both 0
    and 1, so one of those two strobes mismatches whatever that constant is.
    Anything else is not upgraded. Returns {fault: {"pin", "strobes": [[ps, 0], [ps, 1]]}}.
    """
    ports, cells, drivers, assigned, tied = _cell_graph(netlist_text, top, logic)
    inputs = {port["name"] for port in ports if port["direction"] != "output"}
    inputs |= {f"{port['name']}[{bit}]" for port in ports if port["direction"] != "output" and port["left"] is not None
               for bit in range(min(port["left"], port["right"]), max(port["left"], port["right"]) + 1)}

    def sources(cell, pins, out):
        return _sources(logic, cell, pins, out)
    strobes = {pin: items for pin, items in _strobes(native).items()
               if {value for _, value in items} == {0, 1}}

    def backward(net, through_sequential):
        """Every net in the full fan-in of `net` (None when a source is unidentified)."""
        seen, stack = set(), [net]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for name, out in drivers.get(current, []):
                cell, pins = cells[name]
                if logic.get(cell, {}).get("sequential") and not through_sequential:
                    continue
                read = sources(cell, pins, out)
                if read is None:
                    return None
                stack.extend(pins[source] for source in read if source in pins)
        return seen
    found = {}
    for fault in faults:
        fault_net, constant, blocked_pins = _held_by_fault(fault, cells, drivers, tied, logic)

        def held(name, pin):
            return (name, pin) in blocked_pins or cells[name][1].get(pin) in constant

        def provable(pin_name):
            if pin_name in assigned or len(drivers.get(pin_name, [])) != 1:
                return False
            name, out = drivers[pin_name][0]
            cell, pins = cells[name]
            for enable in logic.get(cell, {}).get("three_state_inputs", ()):
                if enable not in pins:
                    return False
                cone = backward(pins[enable], through_sequential=True)
                if cone is None or fault_net in cone or (name, enable) in blocked_pins:
                    return False
            seen, stack = set(), [pin_name]
            while stack:
                net = stack.pop()
                if net in seen or net in constant:
                    continue
                seen.add(net)
                if net in inputs or net in assigned or len(drivers.get(net, [])) != 1:
                    return False
                name, out = drivers[net][0]
                cell, pins = cells[name]
                info = logic.get(cell)
                if info is None:
                    return False
                if info.get("sequential"):
                    clocks = info.get("clock_inputs") or set()
                    if (not clocks or info.get("latch") is not False or info.get("statetable")
                            or info.get("asynchronous_inputs")
                            or info.get("inouts") or not all(held(name, clock) for clock in clocks)):
                        return False
                    continue
                read = sources(cell, pins, out)
                if read is None:
                    return False
                stack.extend(pins[source] for source in read if source in pins and (name, source) not in blocked_pins)
            return True
        for pin_name, items in sorted(strobes.items()):
            if provable(pin_name):
                first = {value: next(item for item in items if item[1] == value) for value in (0, 1)}
                found[fault] = {"pin": pin_name, "strobes": [[int(first[0][0]), 0], [int(first[1][0]), 1]]}
                break
    return found


POWER_UP_FLOPS_ENUMERATED = 10   # search size: 2**10 power-up states per fault; larger sets stay possibly detected


def held_clock_flops(netlist_text, top, faults, logic):
    """{fault: [[instance, output pin], ...]} of the flip-flops the fault freezes at their power-up value.

    A flip-flop is frozen when it is edge-triggered (no latch, statetable or
    set/reset), every clock pin is held constant by the fault (as in
    clock_blocked_detections), and each output it has drives its net alone.
    A held flip-flop with no output connected drives nothing and is skipped.
    A fault on a frozen flip-flop's output net, and a fault that freezes
    nothing, are left out. Any other cell keeps its simulated value.
    """
    _, cells, drivers, assigned, tied = _cell_graph(netlist_text, top, logic)
    found = {}
    for fault in faults:
        fault_net, constant, blocked_pins = _held_by_fault(fault, cells, drivers, tied, logic)
        frozen = []
        for name, (cell, pins) in sorted(cells.items()):
            info = logic.get(cell, {})
            clocks = info.get("clock_inputs") or set()
            if (not info.get("sequential") or not clocks or info.get("latch") is not False or info.get("statetable")
                    or info.get("asynchronous_inputs") or info.get("inouts")
                    or not all((name, clock) in blocked_pins or pins.get(clock) in constant for clock in clocks)):
                continue
            outputs = [out for out in sorted(info.get("outputs", ())) if pins.get(out)]
            if not outputs:
                # Drives no net (an unused spare flip-flop with a tied clock): no strobe can see its value.
                continue
            if any(pins[out] in assigned or len(drivers.get(pins[out], [])) != 1 for out in outputs):
                frozen = None
                break
            if fault_net in {pins[out] for out in outputs}:
                frozen = None
                break
            frozen += [[name, out] for out in outputs]
        if frozen and not _clocks_reached(cells, logic, {name for name, _ in frozen},
                                          {cells[name][1][out] for name, out in frozen}):
            found[fault] = frozen
    return found


def reset_held_flops(netlist_text, top, faults, logic):
    """{fault: [[instance, output pin, clock pin], ...]} for faults on the only asynchronous set/reset pin of
    an edge-triggered flip-flop with one clock pin and outputs that drive their nets alone.

    Such a fault can keep the flip-flop out of reset, so in a time-zero replay it stays unknown until a
    clock edge captures a value computed from that unknown -- possibly forever, while on silicon it has a
    definite power-up value. power_up_state_detections forces each power-up value until the flip-flop's
    first rising clock edge and then releases it. If the fault instead holds the pin active, the value
    0 or 1 forced before that edge includes the flip-flop's true set/reset value, and a fault is only
    upgraded when every value is detected."""
    _, cells, drivers, assigned, _tied = _cell_graph(netlist_text, top, logic)
    found = {}
    for fault in faults:
        site = fault.rsplit(" sa", 1)[0]
        if "." not in site:
            continue
        name, pin = site.rsplit(".", 1)
        if name not in cells:
            continue
        cell, pins = cells[name]
        info = logic.get(cell, {})
        clocks = sorted(info.get("clock_inputs") or ())
        # Only the cell's single set/reset pin: with a second one still working, silicon is at its power-up
        # value only until that pin acts, which a constant forced to the first clock edge does not model.
        if (set(info.get("asynchronous_inputs") or ()) != {pin} or not info.get("sequential") or len(clocks) != 1
                or info.get("latch") is not False or info.get("statetable") or info.get("inouts")):
            continue
        outputs = [out for out in sorted(info.get("outputs", ())) if pins.get(out)]
        if not outputs or any(pins[out] in assigned or len(drivers.get(pins[out], [])) != 1 for out in outputs):
            continue
        found[fault] = [[name, out, clocks[0]] for out in outputs]
    return found


def _clocks_reached(cells, logic, frozen, nets):
    """Whether `nets` reach, through combinational cells, a clock pin of a sequential cell not in `frozen`.

    Forcing a frozen output at time zero is an edge in simulation; a flop it clocks (a derived clock) would
    capture in simulation while on silicon it keeps its own unknown power-up value."""
    nets, stack = set(nets), list(nets)
    while stack:
        net = stack.pop()
        for name, (cell, pins) in cells.items():
            info = logic.get(cell)
            read = [pin for pin, wire in pins.items() if wire == net and pin not in (info or {}).get("outputs", ())]
            if not read:
                continue
            if info is None:
                return True
            if info.get("sequential"):
                if name not in frozen and set(read) & set(info.get("clock_inputs") or ()):
                    return True
                continue
            for out in info.get("outputs", ()):
                if pins.get(out) and pins[out] not in nets:
                    nets.add(pins[out])
                    stack.append(pins[out])
    return False


def power_up_state_detections(netlist, top, models, expanded, directory, frozen, report, *, logic, jobs=1,
                              iverilog="iverilog", vvp="vvp"):
    """Possibly-detected faults that are detected whatever power-up value their frozen flip-flops hold.

    A flip-flop whose clock the fault holds never changes after power-up, so
    in the faulty device it is one unknown constant. The fresh time-zero
    replay of `grade` is run again with the fault forced and each frozen
    flip-flop output forced to one assignment, for every assignment of 0/1
    (every other cell starts unknown as before). A fault is upgraded only when
    every assignment ends in a hard compare mismatch; a fault with more than
    POWER_UP_FLOPS_ENUMERATED frozen flip-flop outputs is not enumerated.
    Returns ({fault: {"flops": [...], "states": n}}, {fault: reason}).
    """
    skipped = {fault: f"{len(flops)} frozen flip-flop outputs (more than {POWER_UP_FLOPS_ENUMERATED} are not enumerated)"
               for fault, flops in frozen.items() if len(flops) > POWER_UP_FLOPS_ENUMERATED}
    if len(skipped) == len(frozen):
        return {}, skipped
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    native = read_expanded(expanded)
    text = Path(netlist).read_text()
    ports, sites = fault_sites(text, top)
    branched, branches = branch_netlist(text, top, logic)
    (directory / "branched_netlist.v").write_text(branched)
    source, facts = bench(native, top, ports, sites, directory / "events.hex", branches, netlist_text=text,
                          fresh=True)
    numbers = {f"{site} sa{polarity}": 2 * index + polarity for index, site in enumerate(sites) for polarity in (0, 1)}
    todo = {fault: flops for fault, flops in frozen.items() if fault in numbers and fault not in skipped}
    if not todo:
        return {}, skipped
    task = ["task powerup(input integer f, input integer s); case (f)"]
    for fault, flops in todo.items():
        # [instance, output] is frozen for the whole replay; [instance, output, clock pin] holds its power-up
        # value only until its first rising clock edge, which captures from it, and is then released.
        task.append(f"{numbers[fault]}: begin " + " ".join(
            f"if (s[{bit}]) force {ref} = 1'b1; else force {ref} = 1'b0;"
            + (f" fork begin @(posedge {_reference(f'{flop[0]}.{flop[2]}', ports, branches)}); #1 release {ref}; end join_none"
               if len(flop) > 2 else "")
            for bit, (ref, flop) in enumerate((_reference(f"{flop[0]}.{flop[1]}", ports), flop) for flop in flops)) + " end")
    task.append("default: ; endcase endtask")
    lines = source.split("\n")
    lines[lines.index("initial begin"):lines.index("initial begin")] = task
    hook = lines.index("if (fault >= 0) inject(fault);")
    lines.insert(hook + 1, 'if (fault >= 0 && $value$plusargs("STATE=%d", state)) powerup(fault, state);')
    tb = directory / "power_up_tb.v"
    tb.write_text("\n".join(lines))
    finish = re.compile(re.escape(f"{tb}:{lines.index('$finish;') + 1}") + r": \$finish called at [0-9]+ \([^()]+\)")
    binary = directory / "power_up.vvp"
    built = subprocess.run([iverilog, "-g2012", "-o", str(binary), "-s", "production_fault_grade_tb", str(tb),
                            str(directory / "branched_netlist.v"), *map(str, models)], capture_output=True, text=True)
    (directory / "compile.log").write_text(built.stdout + built.stderr)
    if built.returncode:
        return {}, {**skipped, **{fault: "the power-up bench did not compile" for fault in todo}}
    golden_checks = str((report.get("fault_free") or {}).get("checks"))

    def run(fault, state):
        number = numbers[fault]
        span = (number, number) if state is not None else (-1, -1)
        argv = [vvp, "-n", str(binary), f"+FIRST={span[0]}", f"+LAST={span[1]}"]
        process = subprocess.run(argv + ([f"+STATE={state}"] if state is not None else []), capture_output=True,
                                 text=True)
        (directory / f"vvp_{span[0]}_{state}.log").write_text(process.stdout + process.stderr)
        records = _completed_vvp_records(process, span, finish)
        return records[0] if len(records) == 1 else None

    golden = run(next(iter(todo)), None)
    if not golden or golden[5] != golden_checks or golden[6] != "0":
        return {}, {**skipped, **{fault: "the power-up bench's fault-free replay differs from the graded one"
                                  for fault in todo}}

    def enumerate_states(fault):
        for state in range(2 ** len(todo[fault])):
            record = run(fault, state)
            if record is None:
                return f"state {state}: invalid or incomplete Icarus output"
            _, hard, _, _, row, checks, misses = record
            if hard != "1":
                return f"state {state}: no hard mismatch" if checks == golden_checks else f"state {state}: short replay"
            if misses == "0" or not 1 <= int(row) <= facts["rows"] or int(checks) > int(golden_checks):
                return f"state {state}: inconsistent detection record"
        return None

    upgraded, refused = {}, dict(skipped)
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for fault, reason in zip(todo, pool.map(enumerate_states, todo)):
            if reason is None:
                upgraded[fault] = {"flops": [f"{flop[0]}.{flop[1]}" for flop in todo[fault]],
                                   "states": 2 ** len(todo[fault])}
            else:
                refused[fault] = reason
    return upgraded, refused


PAD_PARAMETRIC_FILE = "pad_parametric_detections.json"


def pad_parametric_detections(path, scan_detected, structural):
    """Faults a pad parametric pattern set detects. Returns (covered, ignored,
    contradictions): detections of faults the scan set does not detect and the
    netlist does not make undetectable; detections the scan set already has;
    and detections of faults classified tied or unobservable (a contradiction).
    An absent file detects nothing."""
    path = Path(path)
    if not path.is_file():
        return [], [], []
    detected = set(json.loads(path.read_text()).get("detected") or [])
    scan = set(scan_detected)
    contradictions = sorted(fault for fault in detected - scan
                            if structural.get(fault) in ("tied", "unobservable", "redundant"))
    ignored = sorted(detected & scan)
    covered = sorted(detected - scan - set(contradictions))
    return covered, ignored, contradictions


def cross_table(structural, simulated):
    """Counts of structural class (tied, unobservable, needs_pad_parametric_test,
    None) against the simulated class (detected, possibly, undetected)."""
    table = {}
    for name, faults in simulated.items():
        for fault in faults:
            key = str(structural.get(fault))
            table.setdefault(key, {}).setdefault(name, 0)
            table[key][name] += 1
    return table


def coverage_bounds(total, detected, undetectable_in_design, not_proven):
    """Test coverage bounds: every unclassified fault in the denominator (lower)
    or out of it (upper). The parametric group always stays in."""
    lower = 100.0 * detected / (total - undetectable_in_design) if total > undetectable_in_design else None
    rest = total - undetectable_in_design - not_proven
    upper = 100.0 * detected / rest if rest > 0 else None
    return lower, upper


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--netlist", required=True)
    parser.add_argument("--top", required=True)
    parser.add_argument("--model", action="append", default=[], required=True)
    parser.add_argument("--patterns", required=True, help="openstil-read --expand JSON of the production STIL")
    parser.add_argument("--directory", required=True)
    parser.add_argument("--json", required=True)
    parser.add_argument("--project", type=Path, help="Use the project's declared IC tester input binding for physical pads")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args(argv)
    report = grade(args.netlist, args.top, args.model, args.patterns, args.directory, jobs=args.jobs,
                   project=args.project)
    Path(args.json).write_text(json.dumps(report, indent=2) + "\n")
    print(f"production_test_fault_grade: {report.get('status')} detected={report.get('detected')} "
          f"possibly={report.get('possibly_detected')} undetected={report.get('undetected')} "
          f"of {report.get('faults')} ({report.get('fault_coverage_pct')})")
    return 0 if report.get("status") == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
