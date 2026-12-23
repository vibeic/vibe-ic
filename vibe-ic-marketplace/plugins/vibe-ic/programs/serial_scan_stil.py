"""Serial scan-protocol STIL at the package pins, its native read-back and timed replay.

Writer: the native ATPG vectors (Fault TVInfo for stuck-at, the native LOC models
for transition), ordered by the implementation's own scan list exactly as the
existing scan replay orders them, are handed to ``openstil-write --scan``.
OpenSTIL writes Signals, ScanStructures, the SDC tester timing and the
``load_unload`` procedure. Read-back: ``openstil-read --expand`` evaluates the STIL
natively (procedures, Shift, scan data, timing) into tester cycles. A pin-level
shift-register model rebuilds every flop's load and unload, and every capture
frame's inputs and outputs, from those cycles alone and compares them with the
native ATPG source data. The same native cycles drive the timed replay.
"""
from __future__ import annotations

from collections import deque
from decimal import Decimal
from itertools import groupby
import json
import math
from pathlib import Path
import re
import shutil


def _quoted(name):
    return '"' + str(name).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _ns(value):
    return f"{Decimal(str(value)).normalize():f}ns"


def _plain(name):
    return str(name)[1:] if str(name).startswith("\\") else str(name)


def _scalar_names(port):
    """Scalar pin names from the port's LSB (``right``) upward."""
    if not port.ranged and port.width == 1:
        return [port.name]
    step = 1 if port.left >= port.right else -1
    return [f"{port.name}[{port.right + index * step}]" for index in range(port.width)]


CHAIN_STREAM = "0011"


def chain_patterns(cells):
    """The chain (flush) test: 0011... shifted through the whole chain, then its complement.

    Per-cell values in ScanCells order; the first bit shifted in ends next to scan-out.
    """
    stream = (CHAIN_STREAM * (cells // len(CHAIN_STREAM) + 1))[:cells]
    complement = stream.translate(str.maketrans("01", "10"))
    return [value[::-1] for value in (stream, complement)]


def program_inputs(context):
    """The input pins every serial program drives (scalar names, no clock and no supply)."""
    clock, supplies = context.controls["clock"], context.chain.supplies
    return [name for port in context.ports if port.name not in supplies and port.direction == "input"
            and port.name != clock for name in _scalar_names(port)]


def build_data(context, rows, frames, state_offset, width, *, scan_enable_level=1, iddq=False, parametric=(),
               leading=()):
    """The writer's input: encoded native rows in the native scan-list order.

    Every frame drives the primary inputs and strobes its outputs in one cycle
    without a clock edge or after the previous frame's edge; a final cycle gives
    the last capture edge. Consecutive edges are one clock period apart.

    ``parametric`` items (pad_parametric.measurement_plan) become a DC section
    after the chain test: each measurement follows a vector that holds the
    chip in a quiet state (chain loaded, clocks static); an input is held at
    the forced level, an output is driven to the measured value by the load and
    inputs of a native pattern whose good-machine response gives that value.

    ``leading`` patterns (scan_reset_test.program_patterns: load, clock-idle cycles of input
    levels, unload) follow the chain test, before every other pattern.
    """
    from atpg_pattern_replay import _missing
    from sdc_constraints import bench_input_timing, bench_output_deadline

    controls, chain, supplies = context.controls, context.chain, context.chain.supplies
    clock = controls["clock"]
    ports = [port for port in context.ports if port.name not in supplies]
    if any(port.direction not in ("input", "output") for port in ports):
        _missing("has no bidirectional-port stimulus")
    inputs = program_inputs(context)
    outputs = [name for port in ports if port.direction == "output" for name in _scalar_names(port)]
    try:
        clocking = bench_input_timing(context.sdc_text, inputs, clock, context.period)
        period = Decimal(str(clocking["clock_period_ns"]))
        sample = max(Decimal(str(bench_output_deadline(context.sdc_text, name, clock, context.period)
                                 ["sample_offset_ns"])) for name in outputs)
    except ValueError as exc:
        _missing(f"has no SDC tester timing: {exc}")
    rise = Decimal(str(clocking["rise_ns"]))
    strobe = (rise + sample) % period
    lines = [_ns(period), _ns(clocking["input_arrival_ns"]), _ns(strobe),
             "\t".join(["C", _quoted(clock), _ns(rise), _ns(clocking["fall_ns"])])]
    lines += ["I\t" + _quoted(name) for name in inputs]
    lines += ["O\t" + _quoted(name) for name in outputs]
    lines += ["", "\t".join(["S", _quoted("chain0"), _quoted(controls["scan_in"]),
                             _quoted(controls["scan_out"]), _quoted(clock),
                             *map(_quoted, chain.cells)]), ""]
    held = {controls["scan_enable"]: str(scan_enable_level),
            context.reset["signal"]: str(context.reset["shift_value"])}
    lines += ["".join(held.get(name, "0") for name in inputs), ""]

    def located(fields):
        return {name: field.offset + index for field in fields
                for index, name in enumerate(_scalar_names(field.port))}
    cells = len(chain.cells)
    for load in chain_patterns(cells):
        # No capture: the next load_unload observes exactly what was shifted in.
        lines += ["L\t" + load, "U\t" + load.translate(str.maketrans("01", "LH"))]
    for pattern in leading:
        if len(pattern["load"]) != cells or len(pattern["unload"]) != cells:
            raise ValueError("a leading pattern does not cover the scan chain")
        hold = pattern.get("hold")
        if hold and hold["cycles"] * period < Decimal(str(hold["minimum_ns"])):
            raise ValueError(f"a leading pattern holds {hold['pin']} for {hold['cycles']} cycles of {period} ns, "
                             f"shorter than the documented {hold['minimum_ns']} ns")
        if hold:
            # The release is forced at the input time of its clock-idle cycle; the nearest rising
            # edges are the load's last shift edge before the first frame and the unload's first
            # edge after the last frame.
            arrival = Decimal(str(clocking["input_arrival_ns"]))
            before = hold["release_frame"] * period + arrival + (period - rise)
            after = (len(pattern["frames"]) - hold["release_frame"]) * period - arrival + rise
            limits = {"the documented release margin": hold.get("release_margin_ns") or 0,
                      "the scan cells' Liberty removal": hold.get("removal_ns") or 0}
            after_limits = {"the documented release margin": hold.get("release_margin_ns") or 0,
                            "the documented quiet time after the release": hold.get("quiet_ns") or 0,
                            "the scan cells' Liberty recovery": hold.get("recovery_ns") or 0,
                            "one clock-idle tester period": period}
            for gap, bounds, side in ((before, limits, "after the previous"), (after, after_limits, "before the next")):
                for what, bound in bounds.items():
                    if gap < Decimal(str(bound)):
                        raise ValueError(f"a leading pattern releases {hold['pin']} {gap} ns {side} rising clock "
                                         f"edge, less than {what} ({bound} ns)")
        lines.append("L\t" + "".join(pattern["load"]))
        lines += ["F\t0" + "".join(levels[name] for name in inputs) + "X" * len(outputs)
                  for levels in pattern["frames"]]
        lines.append("U\t" + "".join(pattern["unload"]))
    quiet = "".join(held.get(name, "0") for name in inputs)
    produced, unproduced = [], []
    measured_inputs = []
    for item in parametric:
        if "level" not in item:
            continue
        # A single quiet DC frame cannot guarantee a reset pulse and its release timing.
        if item["pin"] == context.reset["signal"] and str(item["level"]) != held[item["pin"]]:
            unproduced.append(item["statement"])
        else:
            measured_inputs.append(item)
    if measured_inputs:
        lines.append("L\t" + "0" * cells)
        for item in measured_inputs:
            levels = {item["pin"]: str(item["level"])} if item["pin"] in inputs else {}
            lines.append("F\t0" + "".join(levels.get(name, quiet[i]) for i, name in enumerate(inputs))
                         + "X" * len(outputs))
            lines.append("M\t" + item["statement"])
            produced.append(item["statement"])
        lines.append("U\t" + "X" * cells)
    first = located(frames[0].drive), located(frames[0].observe)
    for item in (item for item in parametric if "drive" in item):
        source = next((row for row in rows if item["pin"] in first[1]
                       and row[width - 1 - first[1][item["pin"]]] == str(item["drive"])), None)
        if source is None:
            unproduced.append(item["statement"])
            continue
        bit = lambda index: source[width - 1 - index]
        lines.append("L\t" + "".join(bit(index) for index in range(cells)))
        lines.append("F\t0" + "".join(bit(first[0][name]) if name in first[0] else "0" for name in inputs)
                     + "X" * len(outputs))
        lines.append("M\t" + item["statement"])
        lines.append("U\t" + "X" * cells)
        produced.append(item["statement"])
    for row in rows:
        bit = lambda index: row[width - 1 - index]
        lines.append("L\t" + "".join(bit(index) for index in range(cells)))
        for number, frame in enumerate(frames):
            driven, observed = located(frame.drive), located(frame.observe)
            stimulus = "".join(bit(driven[name]) if name in driven else "0" for name in inputs)
            expected = "".join(("H" if bit(observed[name]) == "1" else "L") if name in observed else "X"
                               for name in outputs)
            lines.append("F\t" + ("0" if number == 0 else "P") + stimulus + expected)
            if iddq and number == 0:
                lines.append("Q")
        lines.append("F\t" + "P" + stimulus + "X" * len(outputs))
        lines.append("U\t" + "".join("H" if bit(state_offset + index) == "1" else "L"
                                     for index in range(cells)))
    return "\n".join(lines) + "\n", {"patterns": len(rows), "chain_patterns": 2, "cells": cells, "frames": len(frames),
                                      "leading_patterns": len(leading),
                                      "parametric_measurements": len(produced), "parametric_statements": produced,
                                      "parametric_unproduced": unproduced,
                                      "inputs": len(inputs), "outputs": len(outputs),
                                      "period_ns": float(period), "input_arrival_ns": clocking["input_arrival_ns"],
                                      "strobe_ns": float(strobe), "rise_ns": float(rise),
                                      "fall_ns": clocking["fall_ns"]}


def expected_stuck_at(document, pairs):
    """Per-pattern load/capture/unload straight from Fault's TVInfo."""
    from native_stil_readback import _source

    signals, rows = _source(document)
    pairs = {_plain(cell): (_plain(pi), _plain(po)) for cell, pi, po in pairs}
    signals = {_plain(name): role for name, role in signals.items()}
    state = {name for pair in pairs.values() for name in pair}
    patterns = []
    for row in rows:
        row = {_plain(name): value for name, value in row.items()}
        patterns.append({
            "load": {cell: row[pi] for cell, (pi, _) in pairs.items()},
            "unload": {cell: row[po] for cell, (_, po) in pairs.items()},
            "frames": [{"inputs": {n: row[n] for n, role in signals.items() if role == "In" and n not in state},
                        "outputs": {n: row[n] for n, role in signals.items() if role == "Out" and n not in state}}]})
    return patterns


def expected_two_pattern(project, context, metadata):
    """Per-pattern load/launch/capture/unload straight from the native LOC models."""
    from atpg_pattern_replay import _model_ports, _name, _wave_values

    inputs = _model_ports(metadata["primary_inputs"], "input")
    outputs = _model_ports(metadata["primary_outputs"], "output")
    states = {_name(item["instance"]): item for item in metadata["scan_state"]}
    signals = metadata["primary_output_signals"]
    clock = context.controls["clock"]
    required = {port.name: port.width for port in inputs}
    required.update({_name(item[key]): 1 for item in states.values() for key in ("initial", "capture")})
    required.update({_name(item[key]): port.width for item, port in zip(signals, outputs)
                     for key in ("launch", "capture")})
    def scalars(port, value, kind):
        names = _scalar_names(port)
        return {name: (("H" if value >> index & 1 else "L") if kind == "Out" else str(value >> index & 1))
                for index, name in enumerate(names)}
    patterns = []
    for model in metadata["models"]:
        values = _wave_values((Path(project) / model["path"]).resolve(), required)
        driven = {}
        for port in inputs:
            if port.name != clock:
                driven.update(scalars(port, values[port.name], "In"))
        frames = []
        for key in ("launch", "capture"):
            observed = {}
            for item, port in zip(signals, outputs):
                observed.update(scalars(port, values[_name(item[key])], "Out"))
            frames.append({"inputs": dict(driven), "outputs": observed})
        patterns.append({
            "load": {cell: str(values[_name(item["initial"])]) for cell, item in states.items()},
            "unload": {cell: "H" if values[_name(item["capture"])] else "L" for cell, item in states.items()},
            "frames": frames})
    return patterns


def _cycle_events(native, roles):
    """Yield validated cycles in time order without retaining the program timeline."""
    from native_stil_readback import _name, _time

    start = Decimal(0)
    for index, cycle in enumerate(native["cycles"]):
        if cycle.get("iddq"):
            yield start, start, (), 0, True
            continue
        if "pins" not in cycle:
            continue  # a user statement (ParametricMeasure) between cycles
        pins = [(_name(pin["name"]), pin) for pin in cycle["pins"]]
        names = {name for name, _ in pins}
        duplicates = len(pins) - len(names)
        if names != roles.keys():
            raise ValueError("A native cycle does not carry every declared signal")
        period = _time(cycle["period"])
        events = []
        for name, pin in pins:
            times = set()
            for event in pin["events"]:
                time = _time(event["time"])
                if not 0 <= time < period:
                    raise ValueError("A native event lies outside its cycle")
                duplicates += time in times
                times.add(time)
                events.append((start + time, name, event["event"], index))
        end = start + period
        yield start, end, sorted(events, key=lambda item: item[0]), duplicates, False
        start = end


def _timeline(native, roles):
    """Every native pin event on one absolute time axis, cycle by cycle."""
    timeline, iddq, end, duplicates = [], [], Decimal(0), 0
    for start, end, events, repeated, measure in _cycle_events(native, roles):
        if measure:
            iddq.append(start)
        timeline.extend(events)
        duplicates += repeated
    return timeline, iddq, end, duplicates


def rebuild(native, controls, scan_enable_level=1):
    """Patterns as a tester applies them, from the native cycles alone.

    A shift register over the native ScanCells (scan-in to scan-out) is clocked
    by each rising clock event while scan enable is active. A rising edge with
    scan enable inactive is a capture frame: its inputs are the pin levels at
    the edge and its outputs the strobes since the previous edge. Scan-out
    strobes after the last capture are that pattern's unload, the first one
    observing the cell next to scan-out; `unload_ps` holds each unload strobe's time per cell.

    When the program declares an asynchronous reset (`asynchronous_reset`: {"signal", "active"},
    written with a reset test), the reset changing to its active level while scan enable is
    inactive and no clock edge occurs is a capture frame too: its inputs are the pin levels after
    the assertion. Without the declaration a reset event is only a level change.
    """
    from native_stil_readback import _name

    if not isinstance(native, dict) or not all(isinstance(native.get(key), list)
                                               for key in ("signals", "scan_chains", "cycles")):
        raise ValueError("Incomplete native expanded parser result")
    roles = {}
    for item in native["signals"]:
        name = _name(item["name"])
        if name in roles or item["role"] not in ("In", "Out"):
            raise ValueError("Ambiguous native signal declarations")
        roles[name] = item["role"]
    if len(native["scan_chains"]) != 1:
        raise ValueError("Exactly one native ScanChain is supported")
    chain = native["scan_chains"][0]
    cells = [_name(cell) for cell in chain["cells"]]
    scan_in, scan_out = _name(chain["scan_in"]), _name(chain["scan_out"])
    clock, enable = controls["clock"], controls["scan_enable"]
    if (roles.get(scan_in) != "In" or roles.get(scan_out) != "Out" or roles.get(clock) != "In"
            or roles.get(enable) != "In" or [_name(c) for c in chain["clocks"]] != [clock]
            or (scan_in, scan_out) != (controls["scan_in"], controls["scan_out"])):
        raise ValueError("Native ScanChain pins do not match the documented scan interface")
    reset = native.get("asynchronous_reset")
    if reset is not None and (not isinstance(reset, dict) or roles.get(reset.get("signal")) != "In"
                              or reset.get("active") not in (0, 1) or reset.get("signal") in (clock, enable)):
        raise ValueError("The declared asynchronous reset is not an input pin with a binary active level")
    asserted = None if reset is None else ("U" if reset["active"] else "D")
    iddq, end, duplicates = [], Decimal(0), 0

    def scan_events():
        nonlocal end, duplicates
        for start, end, events, repeated, measure in _cycle_events(native, roles):
            if measure:
                iddq.append(start)
            duplicates += repeated
            yield from events

    active = "U" if scan_enable_level else "D"
    level, patterns, window, extra = {}, [], [], []
    register = deque([None] * len(cells), maxlen=max(1, len(cells)))
    # "si" while a cell holds shifted-in data, "capture" after a capture.
    origin = register.copy()
    chain = {"checks": 0, "mismatches": 0}
    since, last = None, None  # shift edges since the last capture; kind of the last edge

    def settle(kind):
        """Attribute the strobes since the previous edge, now that the next edge is known."""
        nonlocal window
        if kind == "capture":
            return window
        for name, event, time in window:
            if name == scan_out and origin[-1] == "capture" and since is not None and since < len(cells):
                cell = cells[len(cells) - 1 - since]
                patterns[-1]["unload"].setdefault(cell, set()).add(event)
                patterns[-1]["unload_ps"].setdefault(cell, []).append(int(time * 1000))
            elif name == scan_out and origin[-1] == "si":
                # Chain (flush) test: no capture since the load; scan-out shows what was shifted in.
                chain["checks"] += 1
                if {"L": "0", "H": "1"}[event] != register[-1]:
                    chain["mismatches"] += 1
            else:
                extra.append((name, event))
        return []

    def capture(time):
        """A capture frame at `time`: a new pattern after a load, or the next frame of the pattern."""
        nonlocal window, since, last
        outputs = {}
        for pin, value, _ in settle("capture"):
            outputs.setdefault(pin, set()).add(value)
        frame = {"inputs": {pin: {"D": "0", "U": "1"}.get(value) for pin, value in level.items()
                            if pin != clock and roles[pin] == "In"}, "outputs": outputs}
        if last == "capture":
            patterns[-1]["frames"].append(frame)
        else:
            patterns.append({"load": dict(zip(cells, register)), "frames": [frame],
                             "unload": {}, "unload_ps": {}, "edge": time})
        window, since, last = [], 0, "capture"
        origin.clear()
        origin.extend(["capture"] * len(cells))

    for _, events in groupby(scan_events(), key=lambda item: item[0]):
        row = list(events)
        edge = any(name == clock and event == "U" for _, name, event, _ in row)
        if edge and any(roles[name] == "In" and name != clock and event in ("D", "U")
                        for _, name, event, _ in row):
            raise ValueError("An input changes at a clock edge")
        before = level.get(reset["signal"]) if asserted else None
        for time, name, event, _ in row:
            if roles[name] == "In" and event in ("D", "U"):
                if name == clock and event == "U":
                    if level.get(enable) == active:
                        window = settle("shift")
                        register.appendleft({"D": "0", "U": "1"}.get(level.get(scan_in)))
                        origin.appendleft("si")
                        since = None if since is None else since + 1
                        last = "shift"
                    else:
                        capture(time)
                level[name] = event
            elif roles[name] == "Out" and event in ("L", "H", "X"):
                if event == "X":
                    continue
                if edge:
                    raise ValueError("An output strobe coincides with a clock edge")
                window.append((name, event, time))
            else:
                raise ValueError("Unsupported native event " + str(event) + " on " + name)
        if (asserted and not edge and before != asserted and level.get(reset["signal"]) == asserted
                and level.get(enable) != active):
            capture(row[0][0])
    settle("end")
    points = []
    for time in iddq:
        following = [index for index, pattern in enumerate(patterns) if pattern["edge"] >= time]
        points.append(following[0] if following else None)
    return {"cells": cells, "patterns": patterns, "extra_strobes": extra, "iddq_patterns": points,
            "chain_checks": chain["checks"], "chain_mismatches": chain["mismatches"],
            "duplicate_pin_records_or_events": duplicates,
            "duration_ns": float(end),
            "tester_cycles": sum(1 for cycle in native["cycles"] if "pins" in cycle)}


def compare(expected, rebuilt, *, iddq_expected=0, chain_expected=0):
    """Count every differing scan, input and output bit; never fill a missing one.

    ``chain_expected`` is the number of scan-out strobes the chain test must make
    (chain patterns x scan cells); each must show the bit shifted in.
    """
    duplicates = rebuilt["duplicate_pin_records_or_events"]
    errors = duplicates + len(rebuilt["extra_strobes"]) + abs(len(expected) - len(rebuilt["patterns"]))
    errors += rebuilt["chain_mismatches"] + abs(rebuilt["chain_checks"] - chain_expected)
    errors += abs(len(rebuilt["iddq_patterns"]) - iddq_expected)
    mismatches = []
    def record(index, kind, name, got, want):
        nonlocal errors
        if got != want:
            errors += 1
            if len(mismatches) < 20:
                mismatches.append({"pattern": index, "kind": kind, "name": name, "readback": got, "source": want})
    joined = lambda values: "".join(sorted(values)) or None
    for index, (want, got) in enumerate(zip(expected, rebuilt["patterns"])):
        if set(want["load"]) != set(rebuilt["cells"]):
            errors += len(set(want["load"]) ^ set(rebuilt["cells"]))
        for cell in want["load"]:
            record(index, "load", cell, got["load"].get(cell), want["load"][cell])
            record(index, "unload", cell, joined(got["unload"].get(cell, ())), want["unload"][cell])
        errors += abs(len(want["frames"]) - len(got["frames"]))
        for number, (frame, actual) in enumerate(zip(want["frames"], got["frames"])):
            for pin, value in frame["inputs"].items():
                record(index, f"frame{number}_input", pin, actual["inputs"].get(pin), value)
            for pin in set(frame["outputs"]) | set(actual["outputs"]):
                record(index, f"frame{number}_output", pin, joined(actual["outputs"].get(pin, ())),
                       frame["outputs"].get(pin))
    return {"errors": errors, "vectors": len(expected), "readback_patterns": len(rebuilt["patterns"]),
            "scan_cells": len(rebuilt["cells"]), "capture_frames": max((len(p["frames"]) for p in rebuilt["patterns"]), default=0),
            "iddq_points": len(rebuilt["iddq_patterns"]), "tester_cycles": rebuilt["tester_cycles"],
            "chain_test_strobes": rebuilt["chain_checks"], "chain_test_mismatches": rebuilt["chain_mismatches"],
            "duplicate_pin_records_or_events": duplicates,
            "test_time_ns": rebuilt["duration_ns"], "mismatches": mismatches}


def measure(expected, stil, controls, directory, *, model, form="serial_scan_protocol",
            scan_enable_level=1, iddq_expected=0, chain_expected=0, statements=(), pattern_ids=None,
            reset_pulse=None):
    """Read the STIL back natively and compare it with `expected`. `reset_pulse` declares the
    program's asynchronous reset (rebuild); it is kept in the expansion the grader reads."""
    from flow_native_adapters import Commands
    from native_stil_readback import read_expanded

    directory.mkdir(parents=True, exist_ok=True)
    report = {"measured": False, "model": model, "form": form, "stil": str(stil),
              "scope": "Serial scan-protocol STIL at the chip pins; every flop's load/unload and every "
                       "capture frame rebuilt from the native OpenSTIL cycles."}
    path = directory / "stil_roundtrip.json"
    try:
        reader = shutil.which("openstil-read")
        if not reader:
            raise ValueError("Image OpenSTIL reader unavailable")
        decoded = directory / "native_stil_expanded.json"
        commands = Commands(directory)
        help_result = commands.run([reader, "--help"])
        compact = (help_result is not None and help_result.returncode == 0
                   and "--expand-compact" in help_result.stdout.split())
        option = "--expand-compact" if compact else "--expand"
        decoded.unlink(missing_ok=True)
        process = commands.run([reader, option, "--input", stil, "--output", decoded])
        if process is None or process.returncode or not decoded.is_file():
            raise ValueError("Native OpenSTIL expansion unavailable; see command log")
        native = read_expanded(decoded, compact_required=compact)
        if reset_pulse is not None:
            native["asynchronous_reset"] = dict(reset_pulse)
        rebuilt = rebuild(native, controls, scan_enable_level)
        report.update(compare(expected, rebuilt, iddq_expected=iddq_expected, chain_expected=chain_expected))
        read = [cycle.get("text") for cycle in native["cycles"] if cycle.get("user") == "ParametricMeasure"]
        # Every planned parametric statement read back once, in order, and nothing else.
        report["parametric_statements"] = len(read)
        report["errors"] += sum(a != b for a, b in zip(read, statements)) + abs(len(read) - len(statements))
        report["measured"] = True
        if reset_pulse is not None or (pattern_ids is not None and report["errors"] == 0):
            from _atomic_artefact import write_json

            # Preserve the verified source order on the exact input the grader reads.
            # Keep OpenSTIL's compact cycle table intact.
            expansion = json.loads(decoded.read_text())
            if pattern_ids is not None and report["errors"] == 0:
                expansion["loc_pattern_ids"] = list(pattern_ids)
            if reset_pulse is not None:
                expansion["asynchronous_reset"] = dict(reset_pulse)
                report["reset_test_patterns"] = sum(1 for pattern in rebuilt["patterns"]
                                                    if pattern["frames"][0]["inputs"].get(reset_pulse["signal"])
                                                    == str(reset_pulse["active"]))
            write_json(decoded, expansion, indent=None)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        report["reason"] = str(exc)
    path.write_text(json.dumps(report, indent=2) + "\n")
    return report


def scan_enable_level(project):
    """Shift level of scan enable: the opposite of its documented functional value."""
    from l_doc_consumer_contract import load_l_doc, l_doc_fields
    from flow_dft_steps import scan_intent

    controls, _ = scan_intent(project)
    _, document = load_l_doc(Path(project), "L20")
    values = (l_doc_fields(document).get("test_mode") or {}).get("functional_values") or {}
    functional = values.get(controls["scan_enable"])
    return 1 - functional if functional in (0, 1) else 1


def scan_enable_window(project):
    """The scan-enable pin and its shift level: the replay is in shift while the pin holds it."""
    from flow_dft_steps import scan_intent

    controls, _ = scan_intent(project)
    return {"pin": controls["scan_enable"], "shift_level": scan_enable_level(project)}


def scan_tools_capable():
    """Whether the OpenSTIL tools on PATH have the scan-protocol modes, asked of the tools.

    The scan writer answers `--scan` with an empty input by refusing to open the
    input; a writer without the mode answers with its plain usage line. The
    expanding reader lists `--expand` in its help.
    """
    import subprocess

    writer, reader = shutil.which("openstil-write"), shutil.which("openstil-read")
    if not writer or not reader:
        return False, "the OpenSTIL writer/reader is not on PATH"
    probe = subprocess.run([writer, "--scan", "--input", "", "--output", ""],
                           capture_output=True, text=True, timeout=60)
    answer = (probe.stdout + probe.stderr).strip()
    if "Cannot open input data" not in answer:
        return False, "the image's openstil-write has no scan-protocol mode (" + (answer.splitlines() or [""])[-1] + ")"
    usage = subprocess.run([reader, "--help"], capture_output=True, text=True, timeout=60)
    if "--expand" not in usage.stdout + usage.stderr:
        return False, "the image's openstil-read has no --expand mode"
    return True, ""


def shift_cycles(project, clock, period_ns):
    """Tester periods from one shift edge to the next: more than one only where L20 declares a
    shift frequency slower than the tester clock (the one STA times scan shift at). The tester
    period is the SDC's, printed with 6 significant digits (_sdc) and then 4 decimals (write_sdc):
    half the last digit of both together is no difference."""
    from flow_native_timing import documented_test_modes

    modes, _ = documented_test_modes(project)
    declared = modes["modes"]["scan_shift"]["clocks"].get(clock) if modes else None
    period = Decimal(str(period_ns))
    rounding = Decimal("0.00005") + Decimal(5).scaleb(period.adjusted() - 6)
    return max(1, math.ceil(Decimal(declared) / (period + rounding))) if declared else 1


def _write(directory, name, data, shift_cycles=1):
    from flow_native_adapters import Commands

    directory.mkdir(parents=True, exist_ok=True)
    (directory / (name + ".data")).write_text(data)
    output = directory / (name + ".stil")
    writer = shutil.which("openstil-write")
    logs = directory / ("native_" + name)
    logs.mkdir(exist_ok=True)
    process = Commands(logs).run(
        [writer, "--scan", "--input", directory / (name + ".data"), "--output", output,
         *(["--shift-cycles", str(shift_cycles)] if shift_cycles > 1 else [])]) if writer else None
    if process is None or process.returncode or not output.is_file():
        output.unlink(missing_ok=True)
        if shift_cycles > 1:
            raise ValueError(f"the native serial STIL writer did not write the declared shift clock ({shift_cycles} "
                             "tester periods per bit; it needs --shift-cycles)")
        raise ValueError("native serial STIL writer unavailable or refused the patterns")
    return output


def export(project, directory, *, state, config, model="stuck_at", report=None, parametric=(),
           pattern_ids=None):
    """Write and read back serial STIL, optionally for ordered 1-based LOC IDs."""
    from atpg_pattern_replay import Frame, _context, _two_pattern_vectors, _vectors
    from transition_fault_atpg_run import parse_cut_ports

    project, directory = Path(project), Path(directory)
    if pattern_ids is not None and model != "transition":
        raise ValueError("pattern selection requires transition LOC models")
    context = _context(project, state, config)
    level = scan_enable_level(project)
    results = []
    leading, reset_pulse, leading_expected = (), None, []
    if model == "stuck_at":
        import scan_reset_test

        source = project / "phase2/stage2/dft"
        _, _, _, pairs = parse_cut_ports((source / "cut_netlist.v").read_text())
        document = json.loads((source / "tv.json").read_text())
        coverage = project / "reports/phase2/dft/coverage.json"
        bypassing = json.loads(coverage.read_text()).get("bypassed_inputs", []) if coverage.is_file() else []
        rows, drive, observe, state_offset, width = _vectors(
            document, context.ports, context.chain, context.controls, pairs, bypassing)
        frames, expected = (Frame(drive, observe),), expected_stuck_at(document, pairs)
        plans = [("stuck_at_serial", False), ("iddq_serial", True)]
        # Step 74's reset test opens the stuck-at program after the chain test.
        cells = [_plain(cell).strip() for cell in context.chain.cells]
        leading, reset_pulse = scan_reset_test.program_patterns(
            project, cells, program_inputs(context))
        leading_expected = scan_reset_test.expected(leading, cells, reset_pulse) if leading else []
    else:
        metadata = report.get("native_two_pattern_models") if isinstance(report, dict) else None
        if pattern_ids is not None:
            ids = tuple(pattern_ids)
            models = metadata.get("models") if isinstance(metadata, dict) else None
            if (not isinstance(models, list) or not ids
                    or any(type(i) is not int or not 1 <= i <= len(models) for i in ids)
                    or ids != tuple(sorted(set(ids)))):
                raise ValueError("expected nonempty, unique LOC IDs in original order")
            metadata = {**metadata, "models": [models[i - 1] for i in ids]}
        rows, frames, state_offset, width = _two_pattern_vectors(project, context, metadata)
        expected = expected_two_pattern(project, context, metadata)
        plans = [(model + "_serial", False)]
    for name, iddq in plans:
        opening = leading if name == "stuck_at_serial" else ()
        data, facts = build_data(context, rows, frames, state_offset, width, scan_enable_level=level, iddq=iddq,
                                 parametric=parametric if name == "stuck_at_serial" else (), leading=opening)
        cycles = shift_cycles(project, context.controls["clock"], facts["period_ns"])
        output = _write(directory, name, data, **({"shift_cycles": cycles} if cycles > 1 else {}))
        readback = measure((leading_expected if opening else []) + expected, output, context.controls,
                           directory / ("native_" + name + "_readback"),
                           model=model if not iddq else "iddq", scan_enable_level=level,
                           iddq_expected=len(rows) if iddq else 0,
                           chain_expected=facts["chain_patterns"] * facts["cells"],
                           statements=facts["parametric_statements"],
                           pattern_ids=ids if pattern_ids is not None else None,
                           reset_pulse=reset_pulse if opening else None)
        results.append((output, readback, facts))
    return results


def timed_bench(native, top, ports, supplies, table, module="stil_timed_replay_tb", *,
                pad_inputs=None, netlist_text=None, row_times_ps=None, row_checks=None):
    """A bench that applies the native STIL cycles at the chip pins, event by event.

    The native events are transcribed into a table, one row per distinct event
    time (per pin: none, force 0/1, compare L/H) plus the wait before it in
    picoseconds, that the bench walks in order. Nothing is reordered or retimed.
    """
    from flow_chip_inputs import _identifier
    from native_stil_readback import _name

    roles = {_name(item["name"]): item["role"] for item in native["signals"]}
    input_pads = {}
    physical_inouts = {port.name: port for port in ports if port.direction == "inout"} if pad_inputs is not None else {}
    if physical_inouts:
        for name, role in roles.items():
            base = name if name in physical_inouts else re.sub(r"\[-?\d+\]$", "", name)
            if role == "In" and base in physical_inouts and base not in supplies:
                if base not in pad_inputs:
                    raise ValueError(f"STIL drives inout {base!r} without a declared DUT input binding")
                input_pads[base] = pad_inputs[base]
    declared = {}
    for port in ports:
        if port.name in supplies:
            continue
        kind = "reg" if port.direction == "input" or port.name in input_pads else "wire"
        span = f"[{port.left}:{port.right}] " if port.ranged else ""
        # A tester pin is disconnected until its first drive; omitted bus bits
        # stay high impedance instead of fighting the DUT or board pulls.
        initial = " = 'z" if port.name in input_pads else ""
        declared[port.name] = f"{kind} {span}{_identifier(port.name)}{initial};"

    def reference(name, compare):
        match = re.fullmatch(r"(.+)\[(-?\d+)\]", name)
        base = name if name in declared or not match else match[1]
        if base in input_pads:
            port = physical_inouts[base]
            if name == base:
                if port.ranged:
                    raise ValueError(f"STIL must address a bit of bridged pad {base!r}")
            elif not port.ranged or not min(port.left, port.right) <= int(match[2]) <= max(port.left, port.right):
                raise ValueError(f"STIL signal {name} is not a bit of bridged pad {base!r}")
            # Drive the tester reg, but sample the resolved pin on the DUT side.
            if compare:
                bit = "" if name == base else f"[{match[2]}]"
                return f"dut.{_identifier(base)}{bit}"
        if name in declared:
            return _identifier(name)
        if match and match[1] in declared:
            return f"{_identifier(match[1])}[{match[2]}]"
        raise ValueError(f"STIL signal {name} is not a chip pin")
    names = sorted(roles)
    index = {name: number for number, name in enumerate(names)}
    codes = {"D": 1, "U": 2, "L": 3, "H": 4}
    width = 4 * len(names)
    table, previous = Path(table), Decimal(0)
    delays = table.with_suffix(".waits")
    rows = checks = 0
    end = Decimal(0)

    def timed_events():
        nonlocal end
        for _, end, events, duplicates, _ in _cycle_events(native, roles):
            if duplicates:
                raise ValueError("Duplicate native pin records or same-time events")
            yield from events

    with table.open("w") as words, delays.open("w") as waits:
        for time, group in groupby(timed_events(), key=lambda item: item[0]):
            word = seen = 0
            for _, name, event, _ in group:
                if event == "X" and roles[name] == "Out":
                    continue
                if (roles[name] == "In") != (event in ("D", "U")):
                    raise ValueError(f"Unsupported native event {event} on {name}")
                code = codes[event]
                pin = index[name]
                if seen & (1 << pin):
                    raise ValueError(f"Two native events on {name} at one time")
                seen |= 1 << pin
                word |= code << (4 * pin)
                checks += code in (3, 4)
            step = (time - previous) * 1000
            if step != step.to_integral_value():
                raise ValueError("A native event time is finer than 1 ps")
            words.write(f"{word:0{len(names)}x}\n")
            waits.write(f"{int(step):016x}\n")
            if row_times_ps is not None:
                row_times_ps.append(int(time * 1000))
            if row_checks is not None:
                row_checks.append(checks)
            rows += 1
            previous = time
        if not rows:
            words.write("\n")
            waits.write("\n")
    lines = ["`timescale 1ns/1ps", f"module {module};", *declared.values()]
    lines += [f"wire {_identifier(name)}=1'b{level};" for name, level in supplies.items()
              if any(port.name == name for port in ports)]
    connections = ",".join(f".{_identifier(port.name)}({_identifier(port.name)})" for port in ports)
    lines += [f"{_identifier(top)} dut({connections});",
              f"reg [{width - 1}:0] events [0:{rows - 1}];",
              f"reg [63:0] waits [0:{rows - 1}];",
              "integer checks=0, errors=0, row;",
              "task check(input actual, input expected, input integer at, input integer pin);",
              "begin checks=checks+1; if (actual !== expected) begin errors=errors+1;",
              '$display("STIL_REPLAY_MISMATCH row=%0d pin=%0d expected=%b actual=%b time=%0t", '
              'at, pin, expected, actual, $realtime);',
              "end end endtask",
              # Native switching activity of the replay, only when a run asks for it.
              "reg [8*1024-1:0] flow_activity;",
              'initial if ($value$plusargs("FLOW_ACTIVITY=%s", flow_activity)) begin',
              "$dumpfile(flow_activity); $dumpvars(1, dut); end",
              "initial begin",
              f'$readmemh("{table}", events);',
              f'$readmemh("{delays}", waits);',
              f"for (row=0; row<{rows}; row=row+1) begin", "#(waits[row] / 1000.0);"]
    for name in names:
        field = f"events[row][{4 * index[name] + 3}:{4 * index[name]}]"
        pin = reference(name, roles[name] != "In")
        if roles[name] == "In":
            lines.append(f"case ({field}) 4'd1: {pin}=1'b0; 4'd2: {pin}=1'b1; default: ; endcase")
        else:
            lines.append(f"case ({field}) 4'd3: check({pin},1'b0,row,{index[name]}); "
                         f"4'd4: check({pin},1'b1,row,{index[name]}); default: ; endcase")
    lines += ["end",
              '$display("STIL_TIMED_REPLAY rows=%0d checks=%0d errors=%0d", row, checks, errors);',
              '$display("ORACLE_TB_DONE pass=%0d/%0d", checks-errors, checks);',
              "$finish;", "end", "endmodule", ""]
    source = "\n".join(lines)
    if input_pads:
        from sdf_gate_sim import bridge_bench_inputs
        source, bridges = bridge_bench_inputs(source, top, "dut", input_pads, netlist_text)
        if bridges.keys() != input_pads.keys():
            raise ValueError("The native DUT input pad bridge is incomplete")
    facts = {"pins": index, "rows": rows, "checks": checks, "duration_ns": float(end)}
    if input_pads:
        facts["bridged_pads"] = sorted(input_pads)
    return source, facts


def timed_replay(project, directory, native_path, *, state, config, context, dump_activity=False):
    """Replay the native STIL cycles on the final netlist with each corner's SDF.

    The flow's own SDF gate-level engine (Icarus with `-ginterconnect -gspecify`,
    the model closure, SDF scope binding and annotation census of the GLS step)
    runs the STIL bench as written: the STIL already places every input at its
    SDC arrival and every strobe at its SDC deadline, so no bench clock, input
    bridge or sample re-timing is added. Icarus applies SDF delays but does not
    execute timing checks; setup/hold during the replay is reported NOT_MEASURED
    until a timing-checking simulator is qualified for SDF replay.
    """
    from concurrent.futures import ThreadPoolExecutor
    import shlex
    import sdf_gate_sim as native
    from flow_native_adapters import Commands, container_cpus
    from flow_native_verification import hierarchy_netlist, skipped_conditioned_timing_checks
    from native_stil_readback import read_expanded

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    commands = Commands(directory)
    top, netlist = config["DESIGN_NAME"], Path(str(state.get("nl") or ""))
    sdfs = state.get("sdf") or {}
    sdfs = sdfs if isinstance(sdfs, dict) else {"default": sdfs}
    if not netlist.is_file() or not sdfs or any(not Path(str(path)).is_file() for path in sdfs.values()):
        return commands.result(detail="STIL timed replay needs the native netlist and every corner's SDF.")
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        return commands.result(detail="The native Icarus compiler or simulator is unavailable.")
    native_cycles = read_expanded(native_path)
    bench, facts = timed_bench(native_cycles, top, context.ports, context.chain.supplies,
                               directory / "stil_events.hex")
    (directory / "stil_bench_index.json").write_text(json.dumps(facts, indent=2) + "\n")
    simulated, _ = hierarchy_netlist(directory, netlist, netlist.read_text(), config)
    declared = [Path(str(path)) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS")
                for path in config.get(key) or []]
    used = native.netlist_used_cells(simulated.read_text())
    closure = native.verilog_model_closure(declared, used)
    sources = {path: Path(path).read_text() for path in closure["files"]}
    stubs = native.missing_empty_cell_stubs(simulated.read_text(), used, "\n".join(sources.values()))
    unresolved = sorted(set(closure["unresolved"]) - set(stubs))
    if unresolved or closure["clashes"]:
        return commands.result(detail=f"STIL timed replay cell models incomplete: unresolved={unresolved}, "
                                      f"clashes={closure['clashes']}.")
    stub_file = directory / "physical_cells.v"
    stub_file.write_text("\n".join(f"module {name} (); endmodule" for name in stubs) + "\n")
    module = "stil_timed_replay_tb"
    tb = directory / "stil_timed_replay_tb.v"
    tb.write_text(native.inject_sdf_annotation(bench, module, "dut", "", runtime=True,
                                               probe=bool(native.gf180_timing_families(used))))
    binary = directory / "sim.vvp"
    built = commands.run(["iverilog", *shlex.split(native._IVERILOG_FLAGS), "-s", module, "-o", binary,
                          tb, simulated, *closure["files"], stub_file])
    skipped = skipped_conditioned_timing_checks(built.stdout + built.stderr) if built is not None else None

    def replay_corner(item):
        index, (corner, path) = item
        work = directory / f"corner_{index + 1}"
        work.mkdir(exist_ok=True)
        corner_commands = Commands(work)
        row = {"name": "Icarus.STILReplay", "corner": corner, "ran": False, "exit_code": None,
               "status": "NOT_MEASURED"}
        mtm = native.corner_mtm(corner)
        if built is None or built.returncode:
            row["detail"] = "The STIL bench did not compile natively; see the command log."
            row.update(ran=built is not None, exit_code=built.returncode if built else None,
                       status="FAIL" if built is not None else "NOT_MEASURED")
            return row, corner_commands
        if mtm is None:
            row["detail"] = f"Native SDF delay selection is unknown for corner {corner!r}."
            return row, corner_commands
        try:
            sdf, split_checks = native.prepare_sdf_annotation(
                path, directory / "sdf" / str(corner) / Path(path).name, sources,
                top=top, cells=used, corner=corner, mtm=mtm, project=project, netlist=netlist)
        except (OSError, ValueError) as exc:
            row["detail"] = f"The corner's SDF cannot be read at {mtm}: {exc}."
            return row, corner_commands
        trace = directory / "activity" / str(corner) / "scan_replay.vcd"
        dump = dump_activity and str(corner) == str(config.get("DEFAULT_CORNER"))
        if dump:
            trace.parent.mkdir(parents=True, exist_ok=True)
        binding = None
        if split_checks:
            issue, binding = native.sdf_split_binding(
                corner_commands.run, sdf, mtm, split_checks, vvp="vvp", binary=binary, scope_root=f"{module}.dut")
            if issue:
                row["detail"] = issue
                return row, corner_commands
        run = corner_commands.run(["vvp", binary, "-sdf-info", f"+FLOW_SDF={sdf}",
                                   f"+FLOW_SDF_MTM={mtm}", *([f"+FLOW_ACTIVITY={trace}"] if dump else [])])
        if run is None:
            row["detail"] = "The native Icarus simulator is unavailable."
            return row, corner_commands
        transcript = run.stdout + run.stderr
        summaries = [line for line in transcript.splitlines() if line.startswith("STIL_TIMED_REPLAY")]
        match = (re.fullmatch(r"STIL_TIMED_REPLAY rows=(\d+) checks=(\d+) errors=(\d+)", summaries[0])
                 if len(summaries) == 1 else None)
        applied = len(native._SDF_APPLIED_RE.findall(transcript))
        nonzero = native.sdf_nonzero_delays(transcript)
        errors = len(native._SDF_ERROR_RE.findall(transcript))
        fatal = len(native._FATAL_LINE_RE.findall(transcript))
        complete = bool(match) and int(match[1]) == facts["rows"] and 0 < int(match[2]) == facts["checks"]
        mismatches = int(match[3]) if match and 0 <= int(match[3]) <= int(match[2]) <= facts["checks"] else None
        if re.search(r"^STIL_REPLAY_MISMATCH row=\d+ pin=\d+ expected=[01] actual=[01xz] time=\d+$", transcript, re.M):
            mismatches = max(mismatches or 0, 1)
        violations = sum(line.startswith("Timing violation:") for line in transcript.splitlines())
        native.record_split_timing_violations(row, transcript, mtm, split_checks)
        annotation_issue = ""
        if split_checks:
            if skipped:
                row["skipped_conditioned_timing_checks"] = skipped
            annotation_issue = native.sdf_split_annotation_issue(
                sdf, mtm, transcript, split_checks, binding, skipped=skipped["warnings"] if skipped else 0, row=row)
        status = ("FAIL" if run.returncode or errors or fatal or mismatches or violations else
                  "PASS" if complete and nonzero and mismatches == 0 and not annotation_issue else "NOT_MEASURED")
        row.update(ran=True, exit_code=run.returncode, status=status, sdf=str(sdf), mtm=mtm,
                   rows=int(match[1]) if match else None, checks=int(match[2]) if match else None,
                   mismatches=mismatches, sdf_delays_applied=applied, sdf_nonzero_delays_applied=nonzero,
                   sdf_errors=errors, timing_violations=violations, fatal=fatal,
                   detail=((annotation_issue + " ") if annotation_issue else "")
                          + ("" if complete else "The STIL bench did not report every native row and compare. ")
                          + ("" if applied else "Icarus reported no applied SDF delay records. ")
                          + ("" if nonzero or not applied else
                             "Icarus applied only zero SDF delays (a zero-delay simulation). ")
                          + f"Icarus reported {violations} timing violation(s).")
        if dump and status == "PASS" and trace.is_file():
            # The replay's own switching, scoped to the chip, for test-mode power and IR.
            from sim_activity_dump import vcd_scopes
            row["activity"] = {"vcd": str(trace), "scope": f"{module}/dut", "dut_module": top,
                               "corner": str(corner), "status": status,
                               "scope_verified": f"{module}/dut" in vcd_scopes(trace),
                               "scan_enable": scan_enable_window(project)}
        return row, corner_commands

    rows, reports = [], [tb, stub_file, directory / "stil_events.hex"]
    # All corners read the completed bench and event tape. Each writes its own log.
    workers = min(container_cpus(thread_budget=False), len(sdfs))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for row, corner_commands in pool.map(replay_corner, enumerate(sdfs.items())):
            rows.append(row)
            commands.records.extend(corner_commands.records)
            commands.seconds += corner_commands.seconds
    summary = directory / "stil_timed_replay.json"
    summary.write_text(json.dumps({"runs": rows, "bench": facts["rows"], "duration_ns": facts["duration_ns"],
                                   "cell_models": closure}, indent=2) + "\n")
    metrics = {}
    if rows and (any(row["status"] == "FAIL" for row in rows)
                 or all(row["status"] == "PASS" for row in rows)):
        metrics["stil_timed_replay_errors"] = sum((row.get("mismatches") or 0) + row.get("sdf_errors", 0)
                                                  + row.get("timing_violations", 0) + row.get("fatal", 0)
                                                  + int(bool(row["exit_code"]) and not row.get("mismatches"))
                                                  for row in rows)
        metrics["sdf_delays_applied"] = sum(row.get("sdf_delays_applied", 0) for row in rows)
        metrics["sdf_annotation_errors"] = sum(row.get("sdf_errors", 0) for row in rows)
    result = commands.result(metrics, [*reports, summary],
        f"STIL timed replay at the chip pins on corners {list(sdfs)}: "
        + ", ".join(f"{row['corner']} {row['status']} ({row.get('checks')} strobes, {row.get('mismatches')} mismatches)"
                    for row in rows) + ". Timing-check coverage is not established by the violation count.")
    result["native_steps"] = rows
    return result
