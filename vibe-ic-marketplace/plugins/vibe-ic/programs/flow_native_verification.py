from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_EVEN
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time

from flow_native_adapters import container_cpus


def eqy_partitions(scratch):
    scratch = Path(scratch)
    listing = scratch / "partition.list"
    reports = [listing] if listing.is_file() else []
    heads = [line.partition(":")[0].split()
             for line in listing.read_text().splitlines() if line.strip()] if reports else []
    declared = [head[1] for head in heads if len(head) >= 2]
    xbits = [head[1] for head in heads if len(head) >= 2 and "xbits" in head[2:]]
    parts = {}
    for path in sorted((scratch / "strategies").glob("*/*/status")):
        words = path.read_text().split()
        word = words[0] if words else ""
        log = path.parent / "run.log"
        # EQY's sat strategy also writes UNKNOWN when its SAT solver times out.
        if (word == "UNKNOWN" and log.is_file()
                and "Interrupted SAT solver: TIMEOUT!" in log.read_text(errors="replace")):
            word = "TIMEOUT"
        parts.setdefault(path.parent.parent.name, []).append(word)
        reports.append(path)
    # An undecided partition is unproved only when every strategy EQY chained for it
    # (sat k-induction, then the complete abc pdr engine) finished with UNKNOWN.
    # A timeout, error or a strategy that never wrote its status measured nothing.
    chains = {name: sum(path.is_dir() for path in (scratch / "strategies" / name).iterdir())
              for name in parts}
    unproved = [name for name, words in parts.items() if "PASS" not in words and "FAIL" not in words
                and len(words) == chains[name] and set(words) == {"UNKNOWN"}]
    failed = [name for name, words in parts.items() if "FAIL" in words]
    if failed:
        return ("FAIL", len(failed) + len(unproved), f"EQY disproved {len(failed)} partition(s)"
                + (f" and left {len(unproved)} unproved." if unproved else "."), reports)
    complete = (bool(declared) and len(declared) == len(heads)
                and len(set(declared)) == len(declared) and set(declared) == set(parts))
    if not complete:
        return "NOT_MEASURED", None, "EQY partition declarations or strategy statuses are incomplete.", reports
    if unproved:
        return ("FAIL", len(unproved), f"EQY left {len(unproved)} partition(s) UNKNOWN after every "
                "strategy completed: not proven.", reports)
    unknown = [name for name, words in parts.items() if "PASS" not in words]
    if unknown:
        return ("NOT_MEASURED", None,
                f"EQY has {len(unknown)} partition(s) whose strategies timed out, errored or did not finish, "
                f"and {len(xbits)} gold-x partition(s).", reports)
    return "PASS", 0, f"EQY proved all {len(declared)} partition(s), including {len(xbits)} gold-x partition(s).", reports


_UNDRIVEN_RE = re.compile(r"Wire (.+?) is used but has no driver\.")


def eqy_gold_undriven(scratch):
    """(gold-only, both-sides, logs): wire bits Yosys `check` reports read without a driver in
    EQY's own gold.log (EQY runs `check -initdrv` before `setundef -undriven -undef`), split by
    whether gate.log reports the same name undriven too. Gold x is a don't-care only where the
    gate can differ from it; the same wire undriven on both sides is one free value on both."""
    def read(name):
        log = Path(scratch) / name
        if not log.is_file():
            return None, None
        return list(dict.fromkeys(_UNDRIVEN_RE.findall(log.read_text(errors="replace")))), log
    gold, gold_log = read("gold.log")
    gate, gate_log = read("gate.log")
    if gold is None:
        return [], [], []
    both = set(gate or [])
    return ([wire for wire in gold if wire not in both], [wire for wire in gold if wire in both],
            [log for log in (gold_log, gate_log) if log])


def reset_boundary(project):
    from l8_clock_reset_waveform_emit import _records, _scopes

    clocks, resets = set(), set()
    for pattern in ("L8*.json", "L9*.json"):
        for path in sorted((Path(project) / "phase1/generated_docs").glob(pattern)):
            document = json.loads(path.read_text())
            for scope in _scopes(document):
                containers = [scope]
                if isinstance(scope.get("clock_and_reset_waveform"), dict):
                    containers.append(scope["clock_and_reset_waveform"])
                for container in containers:
                    for row in _records(container, "clocks", "clock_domains"):
                        name, edge = row.get("source_pin") or row.get("name"), row.get("edge")
                        if name and edge in {"posedge", "negedge"}:
                            clocks.add((name, edge))
                    for row in _records(container, "resets", "reset_domains"):
                        name, polarity = row.get("source_pin") or row.get("name"), row.get("polarity")
                        if name and polarity in {"active_low", "active_high"}:
                            resets.add((name, polarity))
    if len(clocks) != 1 or len(resets) != 1:
        return None
    clock, reset = next(iter(clocks)), next(iter(resets))
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", item[0]) for item in (clock, reset)):
        return None
    return clock, reset


def reset_script(script, boundary):
    script = script.replace("setundef -init -zero\n", "")
    if boundary:
        (clock, edge), (reset, polarity) = boundary
        clock_option = "-clock" if edge == "posedge" else "-clockn"
        reset_option = "-resetn" if polarity == "active_low" else "-reset"
        replay = f"sim {clock_option} {clock} {reset_option} {reset} -rstlen 1 -n 1 -w -a\n"
        script = script.replace("async2sync\n", replay + "async2sync\n", 1)
    return script


def eqy_scan_mode(project):
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    _, document = load_l_doc(Path(project), "L20")
    fields = l_doc_fields(document) if isinstance(document, dict) else {}
    chains = fields.get("scan_chains")
    tap = fields.get("jtag_tap") if isinstance(fields.get("jtag_tap"), dict) else {}
    # IEEE 1149.1 TRST* is active low: functional mode holds the TAP in reset.
    tap = {f"tap_{role.lower()}": name for role, name in (tap.get("pins") or {}).items()}
    if chains is None or chains == []:
        return ({"chain": tap, "value": None, "constants": {"tap_trst": 0}} if tap else None), ""
    if (not isinstance(chains, list) or len(chains) != 1 or not isinstance(chains[0], dict)
            or any(not isinstance(chains[0].get(role), str) or not chains[0][role].strip()
                   for role in ("scan_enable", "scan_in", "scan_out"))):
        return None, ("EQY_SCAN_INTERFACE_INVALID: EQY needs one documented scan interface "
                      "with nonempty string terminals.")
    chain = chains[0]
    mode = fields.get("test_mode")
    values = mode.get("functional_values") if isinstance(mode, dict) else None
    value = values.get(chain["scan_enable"]) if isinstance(values, dict) else None
    if type(value) is not int or value not in (0, 1):
        return None, "EQY needs the documented functional scan-enable level."
    if tap:
        return {"chain": {**chain, **tap}, "value": value, "constants": {"scan_enable": value, "tap_trst": 0}}, ""
    return {"chain": chain, "value": value}, ""


def pad_interfaces(directory, reads, pins, commands):
    """Complete imported native library interfaces with their physical LEF pins."""
    from flow_native_adapters import _word

    ports = {}
    for master, directions in pins.items():
        ports[master], buses = [], {}
        for pin, direction in directions.items():
            match = re.fullmatch(r"(.+)\[([0-9]+)\]", pin)
            if match:
                buses.setdefault(match[1], []).append((int(match[2]), direction))
            else:
                ports[master].append((pin, 0, 1, direction))
        for name, bits in buses.items():
            low, high = min(i for i, _ in bits), max(i for i, _ in bits)
            if (len({direction for _, direction in bits}) != 1
                    or {i for i, _ in bits} != set(range(low, high + 1))):
                raise ValueError(f"Native LEF bus {master}.{name} has incomplete or mixed pin directions")
            ports[master].append((name, low, high - low + 1, bits[0][1]))
    model, script = directory / "pad_interfaces.json", directory / "pad_interfaces.py"
    script.write_text("from pyosys import libyosys as ys\n"
        "design = ys.Design()\n"
        f"for command in {reads!r}:\n    ys.run_pass(command, design)\n"
        f"for master, ports in {ports!r}.items():\n"
        "    module = design.module('\\\\' + master)\n"
        "    if module is None:\n"
        "        module = design.addModule('\\\\' + master)\n"
        "        module.attributes['\\\\blackbox'] = ys.Const(1)\n"
        "    for name, offset, width, direction in ports:\n"
        "        if module.wire('\\\\' + name) is not None:\n            continue\n"
        "        wire = module.addWire('\\\\' + name, width)\n"
        "        wire.start_offset = offset\n"
        "        wire.port_input = direction in ('input', 'inout')\n"
        "        wire.port_output = direction in ('output', 'inout')\n"
        "    module.fixup_ports()\n"
        f"ys.run_pass({'write_json ' + _word(model)!r}, design)\n")
    completed = commands.run(["python3", script])
    return model if completed is not None and not completed.returncode and model.is_file() else None, [script, model]


_SKIPPED_TIMING_CHECK_RE = re.compile(
    r"^(?P<file>[^\r\n]+?):(?P<line>\d+): warning: (?P<check>\$\w+) timestamp/timecheck conditions are not "
    r"currently supported; skipping this timing check\.\r?$", re.M)


def skipped_conditioned_timing_checks(transcript):
    """Icarus skips a $setuphold/$recrem that carries timestamp/timecheck conditions (it warns per
    instance and still drives the delayed terminals). Name the declarations it skipped so the row
    says which timing checks this simulation did not evaluate."""
    found = [(match["file"], int(match["line"]), match["check"])
             for match in _SKIPPED_TIMING_CHECK_RE.finditer(transcript or "")]
    if not found:
        return None
    return {"warnings": len(found),
            "declarations": [f"{name}:{line} {check}" for name, line, check in sorted(set(found))]}


_TIMING_CHECK_LIMIT = re.compile(r"\(\s*(?:SETUPHOLD|SETUP|HOLD|RECREM|RECOVERY|REMOVAL|WIDTH|PERIOD)\b")
_TIMING_CHECK_SUMMARY = re.compile(r"^TCHK SUMMARY: built=(\d+) executed=(\d+)(?: retained=(\d+))?$", re.M)


def gls_dynamic_timing(transcript, skipped, *, required, compile_failed):
    annotated = len(re.findall(
        r"^SDF INFO: .*: (?:SETUPHOLD|SETUP|HOLD|RECREM|RECOVERY|REMOVAL|WIDTH|PERIOD) .* (?:limit |annotated$)",
        transcript, re.M))
    unsupplied = re.findall(r"SDF WARNING: .*?: (\d+) \$\w+ timing check\(s\) under .* have no SDF limit", transcript)
    unmatched = len(re.findall(
        r"^SDF (?:ERROR|WARNING): [^\n]+?:\d+: (?:"
        r"Unable to match (?:SETUP(?:HOLD)?|HOLD|RECOVERY|REMOVAL|RECREM|WIDTH|PERIOD)\b"
        r"|(?:SETUP(?:HOLD)?|HOLD|RECOVERY|REMOVAL|RECREM|WIDTH|PERIOD)\b[^\n]*executes no )",
        transcript, re.M))
    summary = _TIMING_CHECK_SUMMARY.findall(transcript)
    built, executed, retained = (None, None, None)
    if len(summary) == transcript.count("TCHK SUMMARY:") == 1:
        built, executed, retained = (int(value) if value else None for value in summary[0])
        if executed > built or (retained is not None and retained > built):
            built = executed = retained = None
    result = {"status": "NOT_MEASURED", "annotated_limits": annotated, "skipped": skipped,
              "unmatched_sdf_checks": unmatched, "disabled_without_sdf_limit": sum(map(int, unsupplied)),
              "built": built, "executed": executed, "retained_declared_limits": retained}
    if skipped or "TIMINGCHECK not supported" in transcript:
        result["reason"] = "gls_timing_checks_skipped"
    elif compile_failed:
        result["reason"] = "gls_timing_checks_not_run"
    elif executed:
        result["status"] = "OBSERVED"
    elif required or built or (built is None and "TCHK SUMMARY:" in transcript):
        result["reason"] = ("gls_timing_check_counts_unavailable" if built is None
                            else "gls_timing_checks_not_executed")
    elif built == 0:
        result["status"] = "NOT_APPLICABLE"
    return result


def _skipped_timing_check_note(rows):
    declarations = sorted({item for row in rows
                           for item in (row.get("skipped_conditioned_timing_checks") or {}).get("declarations", [])})
    if not declarations:
        return ""
    shown = ", ".join(declarations[:6]) + (f" and {len(declarations) - 6} more" if len(declarations) > 6 else "")
    return (f" Icarus did not evaluate {len(declarations)} timing-check declarations that carry timestamp/timecheck"
            f" conditions (it skips them and still drives their delayed terminals): {shown}.")


def eqy_pad_views(directory, top, script, pads, models, commands, boundary, *, project=None, route=None):
    from flow_native_adapters import _word

    core = directory / "core"
    core.mkdir()
    gold, remainder = script.split("[gate]", 1)
    gate, preparation = remainder.split("[script]", 1)
    defines = " ".join("-D" + str(value) for value in pads["defines"])
    includes = " ".join("-I " + _word(path) for path in pads["include_dirs"])
    reads = [f"read_verilog -lib -nooverwrite -sv {defines} {includes} " + _word(path) for path in models]
    reads += ["read_liberty -lib -nooverwrite -ignore_miss_func -ignore_miss_dir " + _word(path)
              for path in pads["liberty"]]
    pg_pins = pads.get("pg_pins", {})
    power_ports = "\n".join(f"add -{direction} \\{pin} 1 ={master}"
        for master, pins in sorted(pg_pins.items()) if master not in pads["types"]
        for pin, direction in sorted(pins.items()))
    views, reports, outputs, native_outputs, disconnected_ports = {}, [], {}, {}, {}
    if pins := pads.get("pins", {master: pins for master, pins in pg_pins.items() if master in pads["types"]}):
        model, reports = pad_interfaces(directory, reads, pins, commands)
        if model is None:
            return None, None, reports, "Native pad interface preparation did not complete."
        reads = ["read_json " + _word(model)]
    for side, source in (("gold", gold.replace("[gold]", "")), ("gate", gate)):
        path = directory / f"{side}_pads.ys"
        path.write_text("\n".join(reads) + "\n" + source + "\n" + power_ports + "\n"
            + f"hierarchy -check -top {top}\nproc\nflatten\n"
            + f"write_json {_word(directory / (side + '.before-normalization.json'))}\n"
            + f"select -set terminals {top}/i:* {top}/o:* %u\n"
            + "\n".join(f"expose -evert {top}/t:{master}"
                         for master in sorted(pads["types"])) + "\n"
            + f"select -set pad_terminals {top}/i:* {top}/o:* %i @terminals %d\n"
            + "delete -output @terminals\ndelete -input @pad_terminals\n"
            + f"write_json {_word(core / (side + '.json'))}\n"
            + f"write_verilog -noattr {_word(core / (side + '.v'))}\n")
        completed = commands.run(["yosys", "-s", path])
        reports.append(path)
        if completed is None or completed.returncode:
            return None, None, reports, "Pad-boundary elaboration did not complete."
        views[side] = json.loads((directory / f"{side}.before-normalization.json").read_text())["modules"][top]
        module = views[side]
        core_connections = {bit for cell in module["cells"].values() if cell["type"] not in pads["types"]
                            for bits in cell["connections"].values() for bit in bits}
        connected = {bit for port in module["ports"].values() for bit in port["bits"]}
        connected.update(core_connections)
        connected_ports = {f"{instance}.{pin}" for instance, cell in module["cells"].items()
                           if cell["type"] in pads["types"] for pin, bits in cell["connections"].items()
                           if bits and (cell["port_directions"].get(pin) == "input"
                                        or connected.intersection(bits) or set(bits).intersection({"0", "1"}))}
        exposed = json.loads((core / f"{side}.json").read_text())["modules"][top]
        disconnected = [f"{top}/{name}" for name, port in exposed["ports"].items()
                        if port["direction"] == "output" and name not in module["ports"]
                        and name not in connected_ports]
        power_bits = {bit for cell in module["cells"].values() if cell["type"] in pads["types"]
                      for pin, bits in cell["connections"].items() if pin in pg_pins.get(cell["type"], {})
                      for bit in bits}
        signal_bits = core_connections | {bit for cell in module["cells"].values() if cell["type"] in pads["types"]
            for pin, bits in cell["connections"].items() if pin not in pg_pins.get(cell["type"], {}) for bit in bits}
        disconnected.extend(f"{top}/{instance}.{pin}" for instance, cell in module["cells"].items()
            if cell["type"] in pads["types"] for pin in pg_pins.get(cell["type"], {})
            if f"{instance}.{pin}" in exposed["ports"]
            and not set(cell["connections"].get(pin, [])) & signal_bits)
        disconnected.extend(f"{top}/{name}" for name, port in module["ports"].items()
            if port["bits"] and set(port["bits"]) <= power_bits and not set(port["bits"]) & signal_bits)
        pad_terminals = {bit for cell in module["cells"].values() if cell["type"] in pads["types"]
                         for pin, bits in cell["connections"].items()
                         for bit in bits}
        package_inputs = {bit for port in module["ports"].values() if port["direction"] in {"input", "inout"}
                          for bit in port["bits"]}
        package_outputs = [f"{top}/{name}" for name, port in module["ports"].items()
                           if port["direction"] == "output" and port["bits"]
                           and all(type(bit) is int and bit in pad_terminals
                                   and bit not in core_connections and bit not in package_inputs for bit in port["bits"])]
        directional = {bit for cell in module["cells"].values() if cell["type"] in pads["types"]
                       for pin, bits in cell["connections"].items()
                       if cell["port_directions"].get(pin) == "output" for bit in bits}
        bidirectional = {bit for cell in module["cells"].values() if cell["type"] in pads["types"]
                         for pin, bits in cell["connections"].items()
                         if cell["port_directions"].get(pin) == "inout" for bit in bits}
        native_outputs[side] = {f"{top}/{name}" for name, port in module["ports"].items()
            if f"{top}/{name}" in package_outputs and set(port["bits"]) <= directional - bidirectional - power_bits}
        outputs[side], disconnected_ports[side] = set(package_outputs), disconnected
        reports.extend([directory / f"{side}.before-normalization.json", core / f"{side}.json"])

    native_package_outputs = native_outputs["gold"] & native_outputs["gate"]
    package_outputs = sorted((outputs["gold"] & outputs["gate"]) - native_package_outputs)
    scan_commands, scan_ignored = {side: [] for side in views}, {side: set() for side in views}
    if scan := pads.get("scan_mode"):
        original_ports = {side: json.loads((core / f"{side}.json").read_text())["modules"][top]["ports"]
                          for side in views}
        signal_boundaries = {side: {} for side in views}
        for side, module in views.items():
            for instance, cell in module["cells"].items():
                if cell["type"] not in pads["types"]:
                    continue
                signal_pins = {pin: bits for pin, bits in cell["connections"].items()
                               if pin not in pg_pins.get(cell["type"], {})}
                for name, port in module["ports"].items():
                    bits = {bit for bit in port["bits"] if type(bit) is int}
                    if any(bits.intersection(terminal) for terminal in signal_pins.values()):
                        signal_boundaries[side].setdefault(name, set()).add(instance)
        wrapped = any(signal_boundaries.values())
        scan_error = "EQY_SCAN_PREPARATION_INVALID: " if wrapped else ""
        tdo_enable = None
        roles = [role for role in ("scan_enable", "scan_in", "scan_out", "tap_trst", "tap_tck", "tap_tms",
                                   "tap_tdi", "tap_tdo") if role in scan["chain"]]
        constants = scan.get("constants", {"scan_enable": scan["value"]})
        outputs = [role for role in ("scan_out", "tap_tdo") if role in roles]
        bindings = {role: scan["chain"][role] for role in roles}
        if wrapped:
            if (route or {}).get("delivery_target") == "ip_hardmacro":
                return None, None, reports, scan_error + "The hard-macro subject has a signal-pad boundary."
            if project is None:
                return None, None, reports, scan_error + "The current wrapper needs its preparation context."
            try:
                pad_preparation = json.loads((Path(project) / "work/flow/chip/preparation.json").read_text())
            except (OSError, ValueError) as exc:
                return None, None, reports, scan_error + f"The current wrapper preparation is unavailable or invalid: {exc}"
            pad_entries = pad_preparation.get("pads") if isinstance(pad_preparation, dict) else None
            if (not isinstance(pad_entries, dict) or any(
                    not isinstance(instance, str) or not instance.strip() or not isinstance(pad, dict)
                    for instance, pad in pad_entries.items())):
                return None, None, reports, scan_error + "The current wrapper needs object pad entries."
            for role, signal in bindings.items():
                matches = [(instance, pad) for instance, pad in pad_entries.items() if pad.get("port") == signal]
                if len(matches) != 1:
                    return None, None, reports, scan_error + f"{signal} needs one current scan-pad mapping."
                instance, pad = matches[0]
                pin = pad.get("core_pin")
                cell = views["gate"]["cells"].get(instance, {})
                if (not isinstance(pin, str) or not pin.strip() or cell.get("type") not in pads["types"]
                        or pin in pg_pins.get(cell.get("type"), {}) or not any(
                            instance in ports.get(signal, set()) for ports in signal_boundaries.values())):
                    return None, None, reports, scan_error + f"{signal} has no usable current scan-pad terminal."
                bindings[role] = f"{instance}.{pin}"
                enable = pad.get("output_enable") if role == "tap_tdo" else None
                if enable:
                    # IEEE 1149.1 releases TDO in Test-Logic-Reset; its enable is test logic.
                    tdo_enable = (instance, enable["pin"])
            if len(set(bindings.values())) != len(bindings):
                return None, None, reports, scan_error + "The current scan-pad terminals must be distinct."
        scan = {**scan, "bindings": bindings}
        fixed = {scan["bindings"][role]: value for role, value in constants.items() if role in bindings}
        for role, name in scan["bindings"].items():
            direction = "output" if role in outputs else "input"
            port = original_ports["gate"].get(name) or views["gate"]["ports"].get(name, {})
            if port.get("direction") != direction or len(port.get("bits", [])) != 1:
                return None, None, reports, scan_error + f"EQY functional scan terminal {name} is missing or has the wrong direction."
        functional = {}
        for role in outputs:
            output = scan["bindings"][role]
            functional[role] = output in views["gold"]["ports"]
            for instance, cell in views["gold"]["cells"].items():
                for pin, bits in cell["connections"].items():
                    if f"{instance}.{pin}" != output:
                        continue
                    other = {bit for name, item in views["gold"]["cells"].items() if name != instance
                             for connected in item["connections"].values() for bit in connected}
                    other.update(bit for port in views["gold"]["ports"].values() for bit in port["bits"])
                    functional[role] = bool(set(bits) & (other | {"0", "1"}))
        for side in views:
            for enable, value in fixed.items():
                if enable in original_ports[side]:
                    scan_commands[side] += [f"connect -set \\{enable} 1'b{value} {top}",
                                            f"delete -input {top}/{enable}"]
            for role in outputs:
                if not functional[role]:
                    scan_commands[side].append(f"delete -output {top}/{scan['bindings'][role]}")
            if tdo_enable and f"{tdo_enable[0]}.{tdo_enable[1]}" in original_ports[side]:
                scan_commands[side].append(f"delete -output {top}/{tdo_enable[0]}.{tdo_enable[1]}")
                scan_ignored[side].add(f"pad:{tdo_enable[0]}:{tdo_enable[1]}:0")
            for role, name in scan["bindings"].items():
                signal = scan["chain"][role]
                if signal not in views["gold"]["ports"]:
                    scan_ignored[side].add(f"port:{signal}:0")
                if name != signal:
                    instance, _, pin = name.rpartition(".")
                    gold_cell = views["gold"]["cells"].get(instance, {})
                    bits = gold_cell.get("connections", {}).get(pin, [])
                    connected = {bit for cell_name, cell in views["gold"]["cells"].items() if cell_name != instance
                                 for values in cell["connections"].values() for bit in values}
                    if not set(bits) & (connected | {"0", "1"}) and (role not in outputs or not functional[role]):
                        scan_ignored[side].add(f"pad:{instance}:{pin}:0")
        final_gold_inputs = {name for name, port in original_ports["gold"].items() if port["direction"] == "input"
                             and f"{top}/{name}" not in disconnected_ports["gold"]}
        for name, port in original_ports["gate"].items():
            if (name not in fixed and port["direction"] == "input" and name not in final_gold_inputs
                    and f"{top}/{name}" not in disconnected_ports["gate"]):
                if name in original_ports["gold"]:
                    if original_ports["gold"][name]["direction"] != "input":
                        return None, None, reports, f"EQY scan input {name} conflicts with a functional Gold port."
                    disconnected_ports["gold"] = [item for item in disconnected_ports["gold"]
                                                  if item != f"{top}/{name}"]
                else:
                    gold_module = json.loads((core / "gold.json").read_text())["modules"][top]
                    if name in gold_module["netnames"]:
                        return None, None, reports, f"EQY scan input {name} conflicts with an internal Gold wire."
                    scan_commands["gold"].append(f"add -input \\{name} {len(port['bits'])} ={top}")
    for side, module in views.items():
        preserved_outputs = [f"{top}/{name}" for name, port in module["ports"].items()
                             if port["direction"] == "output" and f"{top}/{name}" not in package_outputs]
        disconnected = sorted(set(disconnected_ports[side]))
        projection = ["expose " + " ".join(preserved_outputs)] if preserved_outputs else []
        if package_outputs:
            projection.extend(["expose -input " + " ".join(package_outputs),
                               "delete -output " + " ".join(package_outputs)])
        if disconnected:
            projection.append("delete -port " + " ".join(disconnected))
        projection.extend(scan_commands[side])
        path = directory / f"{side}_core.ys"
        path.write_text(f"read_json {_word(core / (side + '.json'))}\n"
            + "\n".join(projection) + "\n"
            + f"hierarchy -top {top}\nclean\n"
            + f"write_json {_word(core / (side + '.json'))}\n"
            + f"write_verilog -noattr {_word(core / (side + '.v'))}\n")
        completed = commands.run(["yosys", "-s", path])
        reports.append(path)
        if completed is None or completed.returncode:
            return None, None, reports, "Pad-free core elaboration did not complete."

    gold = views["gold"]
    driven = {bit for cell in gold["cells"].values() if cell["type"] not in pads["types"]
              for pin, bits in cell["connections"].items()
              if cell["port_directions"].get(pin) == "output" for bit in bits}
    fixed = {bit for port in gold["ports"].values() for bit in port["bits"]}
    pad_driven = {bit for cell in gold["cells"].values() if cell["type"] in pads["types"]
                  for pin, bits in cell["connections"].items()
                  if cell["port_directions"].get(pin) != "input" for bit in bits}
    fixed.update(pad_driven)
    primary_inputs = {bit for port in gold["ports"].values() if port["direction"] == "input"
                      for bit in port["bits"]} - pad_driven
    core_ports = {side: json.loads((core / f"{side}.json").read_text())["modules"][top]["ports"]
                  for side in views}
    interfaces = [{name: (port["direction"], len(port["bits"])) for name, port in ports.items()}
                  for ports in core_ports.values()]
    package_bits = {bit for port in gold["ports"].values() for bit in port["bits"]}
    proved_inputs = {f"pad:{name}:{pin}:{index}" for name, cell in gold["cells"].items()
        if interfaces[0] == interfaces[1] and cell["type"] in pads["types"]
        for pin, bits in cell["connections"].items()
        if cell["port_directions"].get(pin) == "input"
        and all(ports.get(f"{name}.{pin}", {}).get("direction") == "output"
                for ports in core_ports.values())
        for index, bit in enumerate(bits) if type(bit) is int
        and (bit in driven and bit not in fixed or scan and bit not in package_bits
             or bit in primary_inputs and pin not in pg_pins.get(cell["type"], {}))}

    def wrapper(module, ignored):
        instances = {name: cell for name, cell in module["cells"].items()
                     if cell["type"] in pads["types"]}
        declared = {name: views["gold"]["cells"].get(name, {}).get("connections", {})
                    for name in instances}
        protected = {bit for port in module["ports"].values() for bit in port["bits"]}
        protected.update(bit for cell in module["cells"].values() if cell["type"] not in pads["types"]
                         for bits in cell["connections"].values() for bit in bits)
        protected.update(bit for name, cell in instances.items() for pin, bits in cell["connections"].items()
                         if pin in declared[name] or cell["port_directions"].get(pin) != "inout" for bit in bits)
        isolated = {name: sorted(pin for pin, bits in cell["connections"].items()
                    if pin not in declared[name] and cell["port_directions"].get(pin) == "inout"
                    and bits and all(type(bit) is int and bit not in protected for bit in bits))
                    for name, cell in instances.items()}
        nets = {}
        for name, port in module["ports"].items():
            for index, bit in enumerate(port["bits"]):
                label = f"port:{name}:{index}"
                if label not in ignored and (interfaces[0] != interfaces[1]
                                             or f"{top}/{name}" not in native_package_outputs):
                    nets.setdefault(bit, []).append(label)
        for name, cell in instances.items():
            for pin, bits in cell["connections"].items():
                if pin in isolated[name]:
                    continue
                for index, bit in enumerate(bits):
                    if f"pad:{name}:{pin}:{index}" in proved_inputs | ignored:
                        continue
                    nets.setdefault(bit, []).append(f"pad:{name}:{pin}:{index}")
        return {"instances": {name: {"type": cell["type"], "parameters": cell["parameters"],
                                  "port_directions": {pin: direction for pin, direction in cell["port_directions"].items()
                                                      if pin not in isolated[name]}}
                              for name, cell in instances.items()},
                "connections": sorted(sorted(labels + (["constant:" + bit] if isinstance(bit, str) else []))
                                      for bit, labels in nets.items())}, {name: pins for name, pins in isolated.items() if pins}

    signatures, isolated = {}, {}
    for side, module in views.items():
        signatures[side], isolated[side] = wrapper(module, scan_ignored[side])
    differences = [key for key in signatures["gold"] if signatures["gold"][key] != signatures["gate"][key]]
    report = directory / "wrapper.json"
    report.write_text(json.dumps({"views": signatures, "differences": differences, "isolated_inout_ports": isolated,
        "core_proved_inputs": sorted(proved_inputs),
        "scope": "Pad interface, package outputs and pad-output/inout/PG topology, excluding isolated undeclared inouts. "
                 "Native EQY proves core-driven pad inputs and directional package inputs/outputs at the everted boundary."},
        indent=2) + "\n")
    reports.append(report)
    if boundary:
        module = json.loads((core / "gold.json").read_text())["modules"][top]
        gold = views["gold"]
        consumers = {bit for cell in gold["cells"].values() if cell["type"] not in pads["types"]
                     for pin, bits in cell["connections"].items()
                     if cell["port_directions"].get(pin) == "input" for bit in bits}
        rebound = []
        for name, sense in boundary:
            terminal = set(gold["ports"].get(name, {}).get("bits", []))
            ports = []
            for instance, cell in gold["cells"].items():
                if cell["type"] not in pads["types"] or not any(
                        terminal.intersection(bits) and cell["port_directions"].get(pin) in {"input", "inout"}
                        for pin, bits in cell["connections"].items()):
                    continue
                ports.extend(f"{instance}.{pin}" for pin, bits in cell["connections"].items()
                             if cell["port_directions"].get(pin) == "output" and consumers.intersection(bits)
                             and module["ports"].get(f"{instance}.{pin}", {}).get("direction") == "input")
            rebound.append((ports[0] if len(ports) == 1 else name, sense))
        boundary = tuple(rebound)
    prepared = (f"[gold]\nread_verilog -formal -sv -icells {_word(core / 'gold.v')}\n"
                f"[gate]\nread_verilog -formal -sv -icells {_word(core / 'gate.v')}\n"
                "[script]" + preparation.replace(str(directory) + "/", str(core) + "/"))
    aliases, cuts, context = [], set(), set()
    for side in ("gold", "gate"):
        bits = {}
        module = json.loads((core / (side + '.json')).read_text())["modules"][top]
        cut_bits = {bit for port in module["ports"].values()
                    if port["direction"] in {"input", "inout"} for bit in port["bits"]}
        context_bits = set()
        for cell in module["cells"].values():
            kind, connections = cell["type"], cell["connections"]
            if any(fnmatch.fnmatchcase(kind, pattern)
                   for pattern in ("$*ff*", "$*FF*", "$*latch*", "$*LATCH*")):
                cut_bits.update(bit for pin, values in connections.items()
                                if pin in {"Q", "QN", "CLK", "C"} for bit in values)
            if (kind in {"$and", "$or", "$xor", "$xnor", "$not", "$eq", "$ne", "$mux"}
                    or kind.startswith(("$logic_", "$reduce_"))):
                context_bits.update(connections["Y"])
        for name, wire in module["netnames"].items():
            if wire.get("hide_name"):
                continue
            width = len(wire["bits"])
            for index, bit in enumerate(wire["bits"]):
                if type(bit) is not int:
                    continue
                index = wire.get("offset", 0) + (width - 1 - index if wire.get("upto") else index)
                point = f"{name}[{index}]" if width > 1 else name
                bits.setdefault(bit, set()).add(point)
                if bit in cut_bits:
                    cuts.add(point)
                if side == "gold" and bit in context_bits:
                    context.add(point)
        aliases.append(list(bits.values()))
    # Restore Boolean relationships per bit while retaining state, clock and input cuts.
    rules = ["noamend /^(?:" + "|".join(map(re.escape, sorted(cuts))).replace("/", r"\x2f") + ")$/"] if cuts else []
    if context - cuts:
        rules.append("amend /^(?:" + "|".join(map(re.escape, sorted(context - cuts))).replace("/", r"\x2f") + ")$/")
    if rules:
        prepared += "\n[partition *]\n" + "\n".join(rules) + "\n"
    shared = set.union(*aliases[0]) & set.union(*aliases[1]) if all(aliases) else set()
    groups = {tuple(sorted(names & shared)) for side in aliases for names in side
              if len(names & shared) > 1}
    if groups:
        # EQY inserts directional buffers between aliases. Keep each native
        # wire together so a differently ordered alias cannot become a free cut.
        prepared += "\n[collect *]\n" + "\n".join(
            "group /^(?:" + "|".join(map(re.escape, group)).replace("/", r"\x2f") + ")$/" for group in sorted(groups)) + "\n"
    detail = "Pads are black boxes on both sides." if pads["types"] else ""
    return reset_script(prepared, boundary), len(differences) if pads["types"] else None, reports, detail


def eqy_clock_gates(used, libraries, edges=None):
    """Select the native edge-aware model only for instantiated Liberty ICGs.

    When ``edges`` is a set, it also collects the active edge ("rise"/"fall")
    of every instantiated Liberty flip-flop."""
    import gzip
    import shutil
    from contextlib import ExitStack
    from libparse import LibertyParser
    from vibeic_temp import TemporaryFile

    found = set()
    for path in map(Path, libraries):
        with ExitStack() as stack:
            source = stack.enter_context(path.open(encoding="utf8") if path.suffix != ".gz"
                                         else gzip.open(path, "rt"))
            if path.suffix == ".gz":
                stream = stack.enter_context(TemporaryFile(mode="w+"))
                shutil.copyfileobj(source, stream)
                stream.seek(0)
            else:
                stream = source
            library = LibertyParser(stream).ast
        for master in library.children:
            if master.id != "cell" or str(master.args[0]).strip('"') not in used:
                continue
            clock = output = False
            pins, pending = [], list(reversed(master.children))
            while pending:
                node = pending.pop()
                if node.id in ("ff", "ff_bank") and edges is not None:
                    for attr in node.children:
                        if attr.id == "clocked_on":
                            expression = str(attr.value).strip('"').replace("(", "").replace(")", "").strip()
                            edges.add("fall" if expression.startswith("!") or expression.endswith("'") else "rise")
                elif node.id == "pin":
                    pins.append(node)
                elif node.id in ("bus", "bundle"):
                    pending.extend(reversed(node.children))
            for pin in pins:
                direction = next((attr.value.strip('"') for attr in pin.children
                                  if attr.id == "direction"), None)
                clock |= direction == "input" and any(
                    attr.id == "clock_gate_clock_pin" and attr.value.strip('"') == "true"
                    for attr in pin.children)
                output |= direction == "output" and any(
                    attr.id == "clock_gate_out_pin" and attr.value.strip('"') == "true"
                    for attr in pin.children)
            if clock and output:
                found.add(str(master.args[0]).strip('"'))
    return sorted(found)

_CLOCKED_CELLS = ("$*ff*", "$*FF*", "$mem*")
_LATCH_CELLS = ("$*latch*", "$*LATCH*", "$sr", "$_SR_*")
_PROBE_STOP = {"sim", "async2sync", "setundef", "formalff", "clk2fflogic"}


def eqy_probe_scripts(script):
    """Per-side Yosys preparation exactly as EQY runs it, up to its clock model.

    Returns ({side: read lines}, {side: preparation lines}) from an EQY script:
    the side-only read sections, then the shared and side-only lines of [script]
    up to the first command that depends on how clocks are modeled."""
    reads, body = {"gold": [], "gate": []}, {"gold": [], "gate": []}
    in_script, side = False, None
    for raw in script.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].split()[0] if line[1:-1].split() else ""
            if name == "script":
                in_script, side = True, None
            elif name in reads:
                side = name
            elif in_script:
                break
            else:
                side = "skip"
            continue
        if not in_script:
            if side in reads:
                reads[side].append(line)
        elif side is None and line.split()[0] in _PROBE_STOP:
            break
        elif not line.startswith("write_json"):
            for target in ((side,) if side else ("gold", "gate")):
                body[target].append(line)
    return reads, body


def _clock_census(path):
    """(clock nets driving flip-flops or memory ports, latch count) of a written design."""
    clocks, latches = set(), 0
    for name, module in json.loads(Path(path).read_text())["modules"].items():
        for cell in module["cells"].values():
            kind, connections = cell["type"], cell["connections"]
            if any(fnmatch.fnmatchcase(kind, pattern) for pattern in _LATCH_CELLS):
                latches += 1
                continue
            if kind.startswith("$mem"):
                pins = [pin for pin in ("WR_CLK", "RD_CLK", "CLK") if pin in connections
                        and "1" in str(cell["parameters"].get(pin + "_ENABLE", "0"))]
            else:
                pins = [pin for pin in ("CLK", "C") if pin in connections]
            clocks.update((name, bit) for pin in pins for bit in connections[pin] if type(bit) is int)
    return len(clocks), latches


def eqy_clock_structure(directory, script, commands):
    """How EQY must model clocks for this pair of designs.

    EQY's sat and sby strategies run `formalff -clk2ff`, which treats every
    flip-flop as clocked by one global clock without checking. A design whose
    flip-flops sit on a gated or derived clock (a latch and an AND built from
    discrete cells, a divided clock) is then not compared as gated: a flip-flop
    wired to the wrong clock is equivalent. Read what the preparation leaves
    on each side and pick the model that keeps the clocks:
      "async2sync"   one clock net and no latch on both sides: unchanged;
      "declockgate"  one clock and no latch once clock gates become enables;
      "clk2fflogic"  otherwise, which removes every latch and every clock;
      "unresolved"   a side could not be prepared or still has a clock or latch.
    Returns (model, detail, reports); model None when Yosys cannot be run."""
    reads, body = eqy_probe_scripts(script)
    from flow_native_adapters import _word
    census = {}
    reports = []
    for side in ("gold", "gate"):
        paths = [directory / f"clock_probe_{side}_{stage}.json" for stage in range(3)]
        keep = ("select -set vibeic_sequential " + " ".join("t:" + pattern for pattern in
                (*_CLOCKED_CELLS, *_LATCH_CELLS)) + "\n"
                "select -set vibeic_combinational c:* @vibeic_sequential %d\n"
                "delete @vibeic_combinational\n")
        lines = [*reads[side], *body[side],
                 "design -save vibeic_probe_prepared", keep + f"write_json {_word(paths[0])}",
                 "design -load vibeic_probe_prepared",
                 "formalff -declockgate", "opt_clean", "design -save vibeic_probe_declocked",
                 keep + f"write_json {_word(paths[1])}",
                 "design -load vibeic_probe_declocked",
                 "clk2fflogic", keep + f"write_json {_word(paths[2])}"]
        probe = directory / f"clock_probe_{side}.ys"
        probe.write_text("\n".join(lines) + "\n")
        reports.append(probe)
        completed = commands.run(["yosys", "-s", probe])
        if completed is None:
            return None, "", reports
        measured = []
        for path in paths:
            try:
                measured.append(_clock_census(path))
            except (OSError, ValueError, KeyError):
                measured.append(None)
        census[side] = measured
        reports.extend(path for path in paths if path.is_file())
        if completed.returncode and measured[0] is None:
            return "unresolved", (f"Clock structure of the {side} side could not be read: Yosys exited "
                                  f"{completed.returncode} before the design was prepared."), reports

    def clean(stage):
        counts = [census[side][stage] for side in census]
        return all(item is not None and item[0] <= 1 and item[1] == 0 for item in counts)

    def describe(stage):
        return "; ".join(f"{side}: " + ("unreadable" if census[side][stage] is None else
                         f"{census[side][stage][0]} clock net(s), {census[side][stage][1]} latch(es)")
                         for side in census)

    if clean(0):
        return "async2sync", "", reports
    if clean(1):
        return "declockgate", (f"Clock gating found in the prepared netlists ({describe(0)}); modeled as "
                               f"enables by formalff -declockgate ({describe(1)})."), reports
    if clean(2):
        return "clk2fflogic", (f"More than one clock net or a latch is left in the prepared netlists "
                               f"({describe(0)}; {describe(1)} after formalff -declockgate): clk2fflogic "
                               "models every clock edge."), reports
    return "unresolved", (f"Clocks are not lowered: {describe(0)}; {describe(1)} after formalff -declockgate; "
                          f"{describe(2)} after clk2fflogic. EQY's single-clock engines would treat every "
                          "flip-flop as ungated, so equivalence is not measured."), reports


def eqy_register_source(directory, source, top, encoding, commands):
    """The EQY script for several independent clocks, compared register by register.

    Returns (script, detail, reports); script None where eqy_register_points does not apply."""
    from eqy_register_points import clock_step_map, lowering, register_points
    from flow_native_adapters import _word
    from lec_run import fsm_signal_names
    from librelane_eqy import indexed_fsm_words

    # The probe stops before reset replay. Never pair a different initial design.
    if re.search(r"(?m)^sim ", source):
        return None, "", []
    techmap, recoding = directory / "clock_step.v", directory / "gold_fsm_encoding.enc"
    hidden = "rename -hide a:fsm_encoding=auto\n"
    recoded = []
    if encoding:
        recoded = fsm_signal_names(encoding, indexed_suffixes=True)
        if recoded and fsm_signal_names(encoding) is None:
            if hidden not in source:
                return None, "", []
            recoded = indexed_fsm_words(encoding, top)
        if recoded is None:
            return None, "", []
        # Recode in gold the state words that synthesis recoded, with the same native passes.
        source = source.replace(hidden, "fsm_extract\nfsm_opt\nopt_clean\nfsm_opt\n"
                                f"fsm_recode -encfile {recoding.name}\nfsm_map\nopt_clean\n" if recoded else "", 1)
    techmap.write_text(clock_step_map())
    clean = {"gold": ["opt_dff -sat", "opt_merge", "opt_clean"], "gate": []}
    steps = {side: [*clean[side], *lowering(side, _word(techmap))] for side in clean}
    reads, body = eqy_probe_scripts(source)
    reports, designs = [techmap], {}
    for side in steps:
        probe, designs[side] = directory / f"register_probe_{side}.ys", directory / f"register_probe_{side}.json"
        probe.write_text("\n".join([*reads[side], *body[side], *steps[side], "techmap", "simplemap", "opt_clean",
                                    f"write_json {_word(designs[side])}"]) + "\n")
        reports.append(probe)
        completed = commands.run(["yosys", "-s", probe])
        if completed is None or completed.returncode or not designs[side].is_file():
            return None, "", reports

    def codes(path):
        table = {}
        for line in Path(path).read_text().splitlines():
            fields = line.split()
            if fields[:1] == [".fsm"]:
                key = tuple(fields[1:])
                if key in table:
                    return None
                table[key] = []
            elif fields[:1] == [".map"]:
                table[key].append(fields[1:])
        return table

    if recoded and "fsm_recode -encfile" in source:
        if not fsm_signal_names(recoding, indexed_suffixes=True):
            return None, "", reports
        gold = codes(recoding)
        if not gold or gold != codes(encoding):
            return None, "", reports
    points, detail = register_points(designs["gold"], designs["gate"], top, recoded)
    for path in designs.values():
        path.unlink()
    if points is None:
        return None, "", reports
    source = re.sub(r"(?m)^(?:(?:no)?amend|group) .*\n|^\[(?:partition|collect) \*\]\n", "", source)
    source = source.replace("async2sync\n", "".join(
        f"[{side}]\n" + "\n".join([*steps[side], *points[side]]) + "\n" for side in steps) + "[script]\n", 1)
    # With every register cut, a partition is one step of logic: the word-level prover comes first and
    # the bounded-variable SAT strategy, which is slow on wide data-path logic, last.
    strategies = re.findall(r"(?ms)^\[strategy \w+\]\n.*?(?=^\[|\Z)", source)
    rank = {"bitwuzla": 0, "pdr": 1}
    for text in strategies:
        source = source.replace(text, "", 1)
    source = source.rstrip("\n") + "\n\n" + "".join(sorted(
        strategies, key=lambda text: rank.get(re.match(r"\[strategy (\w+)", text)[1], 2)))
    if points["groups"]:
        source += "\n[collect *]\n" + "\n".join(
            "group /^(?:" + "|".join(map(re.escape, names)).replace("/", r"\x2f") + ")$/" for names in points["groups"]) + "\n"
    return source, detail, reports


def synthesis_fsm_encoding(project, netlist):
    """The synthesis row's FSM encoding report for a later netlist of the same step tree."""
    from lec_run import FSM_ENCFILE_NAME
    steps = Path(project) / "steps"
    if steps not in netlist.parents or (netlist.parent / FSM_ENCFILE_NAME).is_file():
        return None
    reports = [path for path in (steps / "synthesis").glob("*/" + FSM_ENCFILE_NAME)
               if path.stat().st_size]
    return str(reports[0]) if len(reports) == 1 else None


def eqy_register_cut(directory, top, source, commands, booth=False):
    """The EQY script that cuts every matched register, or "" when it does not apply.

    Native Yosys prepares both sides exactly as that script will, and the public
    register names both sides kept become the cut points."""
    from librelane_eqy import (SET_FLOP_MAP, prove_booth, register_correspondence, register_cut_lines,
                               register_cut_script)
    from flow_native_adapters import _word
    reads, body = eqy_probe_scripts(source)
    declock = ["formalff -declockgate", "opt_clean"] if "formalff -declockgate\n" in source else []
    reports, modules, outputs = [], {}, None
    for side in ("gate", "gold"):
        prepared, probe = directory / f"registers_{side}.json", directory / f"registers_{side}.ys"
        lines = [*reads[side], *body[side], *declock]
        if outputs is None:
            interface = directory / "registers_interface.json"
            lines += ["design -save prepared", "select -set logic c:*", "delete @logic",
                      f"write_json {_word(interface)}", "design -load prepared"]
            probe.write_text("\n".join(lines) + "\n")
            completed = commands.run(["yosys", "-q", "-s", probe])
            if completed is None or completed.returncode or not interface.is_file():
                return "", "", reports
            ports = json.loads(interface.read_text())["modules"].get(top, {}).get("ports", {})
            outputs = [(name, len(port["bits"])) for name, port in ports.items() if port["direction"] == "output"]
            if not outputs or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$.]*", name) for name in ports):
                return "", "", reports
            lines = lines[:-5]
        section = None
        for line in register_cut_lines(top, outputs):
            if line.startswith("["):
                section = line.strip("[]")
            elif section in {"script", side}:
                lines.append(line)
        probe.write_text("\n".join([*lines, f"write_json {_word(prepared)}"]) + "\n")
        reports.append(probe)
        completed = commands.run(["yosys", "-q", "-s", probe])
        if completed is None or completed.returncode or not prepared.is_file():
            return "", "", reports
        modules[side] = json.loads(prepared.read_text())["modules"].get(top)
        if not modules[side]:
            return "", "", reports
        # Eversion replaces Q with a shared input, losing power-on differences.
        if any(set(net.get("attributes", {}).get("init", "")) & {"0", "1"}
               for net in modules[side]["netnames"].values()):
            return "", "Register cut not tried: explicit initial state.", reports
    products = [c["parameters"] for c in modules["gold"]["cells"].values() if c["type"] == "$mul"]
    if booth and products:
        fields = ("A_WIDTH", "B_WIDTH", "Y_WIDTH", "A_SIGNED", "B_SIGNED")
        shapes = {tuple(int(p[key], 2) for key in fields) for p in products}
        for index, (a, b, y, sa, sb) in enumerate(sorted(shapes)):
            work = directory / f"product_{index}"
            work.mkdir(exist_ok=True)
            if sa != sb or not prove_booth(work, commands, (a, b, y, sa)):
                return "", "Register cut not tried: Booth product not proved.", reports
    matched, gate_only, gold_only = register_correspondence(modules["gold"], modules["gate"])
    if not matched:
        return "", "", reports
    names = directory / "registers.sel"
    names.write_text("".join(f"{top}/{name}\n" for name in matched))
    names.with_suffix(".v").write_text(SET_FLOP_MAP)
    reports.append(names)
    note = (f"Register cut: {len(matched)} register bit(s) matched by name; without a partner "
            f"{len(gate_only)} gate and {len(gold_only)} gold bit(s), kept as state in the proofs.")
    cut = register_cut_script(source, top, outputs, names)
    if cut and products:
        # Match synthesis lowering without assuming or cutting any product output.
        lowering = ("wreduce t:$mul\nbooth\ntechmap t:$fa\nopt_clean\n" if booth else
                    "wreduce\npeepopt\nopt_clean\nalumacc\ntechmap\n")
        boundary = "[script]\ncd " + top + "\n"
        cut = cut.replace(boundary, lowering + boundary, 1)
    return cut, note, reports


def eqy(project, directory, tool, commands, *, state, config, route=None):
    from librelane_eqy import eqy_script, failed_partition_merges
    from flow_config import design_parameters
    from lec_run import fsm_encfile_beside_netlist
    from sdf_gate_sim import netlist_used_cells, verilog_model_closure
    from flow_chip_inputs import _paths
    from _pad_ring import lef_database

    project, directory = Path(project), Path(directory)
    top, netlist = config.get("DESIGN_NAME"), state.get("nl") if state is not None else None
    rtl = [Path(p) if Path(p).is_absolute() else project / p for p in config.get("VERILOG_FILES") or []]
    if not top or not netlist or not Path(netlist).is_file() or not rtl or any(not path.is_file() for path in rtl):
        return commands.result(detail="EQY needs produced RTL, State netlist and the configured corner's Liberty models.")
    scan_mode, scan_error = eqy_scan_mode(project)
    if scan_error:
        return commands.result(detail=scan_error)
    used = set().union(*(netlist_used_cells(path.read_text()) for path in [*rtl, Path(netlist)]))
    classes, pg_pins, pad_pins = {}, {}, {}
    for key in ("CELL_LEFS", "PAD_LEFS", "EXTRA_LEFS"):
        for path in _paths(config.get(key)):
            path = path if path.is_absolute() else project / path
            if path.is_file():
                text = path.read_text()
                delimiters = re.search(r'BUSBITCHARS\s+"(.)(.)"\s*;', text)
                left, right = delimiters.groups() if delimiters else ("[", "]")
                with lef_database([path]) as database:
                    for library in database.getLibs():
                        bus_pin = re.compile(r"(.+)" + re.escape(left) + r"([0-9]+)" + re.escape(right) + r"$")
                        for cell in library.getMasters():
                            master = cell.getName()
                            classes[master] = str(cell.getType()).replace("_", " ")
                            pins = {pin.getName(): (str(pin.getIoType()), str(pin.getSigType()))
                                    for pin in cell.getMTerms()}
                            normalized = {f"{match[1]}[{match[2]}]" if (match := bus_pin.fullmatch(pin)) else pin:
                                          direction.lower()
                                for pin, (direction, _use) in pins.items()
                                if direction in {"INPUT", "OUTPUT", "INOUT"}}
                            pad_pins.setdefault(master, {}).update(normalized)
                            pg_pins.setdefault(master, {}).update({pin: direction.lower()
                                for pin, (direction, use) in pins.items()
                                if use in {"POWER", "GROUND"} and direction in {"INPUT", "OUTPUT", "INOUT"}})
    def physical_only(names):
        return {name for name in names if (kind := classes.get(name, "")) in {"PAD SPACER", "CORE SPACER", "CORE WELLTAP"}
                or kind.startswith("ENDCAP ")}

    physical = physical_only(used)
    corner = config.get("DEFAULT_CORNER", "")
    liberty, external_liberty, pad_liberty = [], [], []
    cell_rosters = {}
    for key in ("CELL_LIBS" if config.get("CELL_LIBS") else "LIB", "PAD_LIBS", "EXTRA_LIBS"):
        libraries = config.get(key) or []
        groups = ([paths for pattern, paths in libraries.items() if fnmatch.fnmatchcase(corner, pattern)]
                  if isinstance(libraries, dict) else [libraries])
        for paths in groups:
            values = [str(path) for path in (paths if isinstance(paths, (list, tuple)) else [paths])]
            if key in {"PAD_LIBS", "EXTRA_LIBS"}:
                from libparse import LibertyParser
                selected = []
                for path in values:
                    if not Path(path).is_file():
                        selected.append(path)
                        continue
                    with Path(path).open(encoding="utf8") as stream:
                        library = LibertyParser(stream).ast
                    cell_rosters[path] = {str(cell.args[0]).strip('"') for cell in library.children
                                          if cell.id == "cell"}
                    if used.intersection(cell_rosters[path]):
                        selected.append(path)
                values = selected
            if key == "PAD_LIBS":
                pad_liberty.extend(values)
            else:
                liberty.extend(values)
            if key == "EXTRA_LIBS":
                external_liberty.extend(values)
    liberty = list(dict.fromkeys(liberty))
    if not liberty or any(not Path(path).is_file() for path in liberty):
        return commands.result(detail="EQY needs produced RTL, State netlist and the configured corner's Liberty models.")
    pad_models = [Path(path) if Path(path).is_absolute() else project / path
                  for path in config.get("PAD_VERILOG_MODELS") or []]
    declared = [Path(path) if Path(path).is_absolute() else project / path
                for path in config.get("EXTRA_VERILOG_MODELS") or []]
    missing = [str(path) for path in [*declared, *pad_models, *map(Path, pad_liberty)] if not path.is_file()]
    if missing:
        return commands.result(detail="EQY declared pad/extra models are unavailable: " + ", ".join(missing))
    for library in external_liberty:
        declared.extend(sorted((Path(library).parent.parent / "verilog").glob("*.v")))
    models = []
    if declared:
        from pdk_udp_synth_shim_gen import _strip_specials
        for index, path in enumerate(map(Path, verilog_model_closure(declared, used)["files"])):
            source = path.read_text()
            prepared = _strip_specials(source)
            if prepared != source:
                output = directory / f"model_{index + 1}" / path.name
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(prepared)
                path = output
            models.append(path)
    # A hard macro is the same native netlist under the RTL and under the gates.
    macros = {name: views for name, views in macro_netlists(config).items() if name in used}
    models.extend(path for name, views in macros.items()
                  for path in parameterized_macro_netlist(directory, name, views, config))
    stubs = macro_physical_cell_stubs(directory, [path for views in macros.values() for path in views],
                                      classes, liberty_files=liberty, model_files=models)
    if stubs:
        models.append(stubs)
    pad_types = set().union(*(cell_rosters[path] for path in pad_liberty))
    from lec_post_layout_check import _NETLIST_MODULE_RE
    pad_types.update(match["name"] for path in pad_models
                     for match in _NETLIST_MODULE_RE.finditer(path.read_text()))
    pad_types.update(master for master, kind in classes.items() if kind.startswith("PAD") and master in pad_pins)
    pad_types &= used
    pad_types -= physical
    if pad_types and state.get("pnl"):
        netlist = state["pnl"]
        # The power view also carries the physical-only cells the logical netlist omits (well taps).
        physical |= physical_only(netlist_used_cells(Path(netlist).read_text()))
    script = directory / "equivalence.eqy"
    source = eqy_script(top, rtl, Path(netlist), liberty[0], synthesis=config,
        views=directory, liberty_files=list(map(Path, liberty)), model_verilog=models,
        parameters=design_parameters(project, config),
        encoding=synthesis_fsm_encoding(project, Path(netlist)))
    if stubs:
        # Flattened into the parent they are cells without logic; EQY cannot match an empty module.
        # Yosys selects an empty module only with the `=` prefix.
        flatten = f"prep -top {top} -flatten\n"
        names = re.findall(r"^module (\S+) ", stubs.read_text(), re.M)
        source = source.replace(flatten, flatten + "".join(f"delete */t:{name}\ndelete ={name}\n" for name in names), 1)
    if physical:
        removal = "\n".join("delete */t:" + master for master in sorted(physical)) + "\n"
        source = source.replace("[gate]", removal + "[gate]", 1).replace("[script]", removal + "[script]", 1)
    wrapper_count, wrapper_reports, wrapper_detail = None, [], ""
    if pad_types or scan_mode:
        from pdk_udp_synth_shim_gen import _strip_specials
        prepared_models = []
        for index, path in enumerate(pad_models):
            prepared = directory / f"pad_model_{index + 1}.v"
            prepared.write_text(_strip_specials(path.read_text()))
            prepared_models.append(prepared)
        source, wrapper_count, wrapper_reports, wrapper_detail = eqy_pad_views(directory, top, source,
            {"liberty": pad_liberty, "types": pad_types, "defines": config.get("VERILOG_DEFINES") or [],
             "pg_pins": {master: pins for master, pins in pg_pins.items() if pins and master in used - physical},
             "pins": {master: pins for master, pins in pad_pins.items() if pins and master in pad_types},
             "include_dirs": sorted({path.parent for path in pad_models}), "scan_mode": scan_mode},
            prepared_models, commands, reset_boundary(project), project=project, route=route)
        if source is None:
            return commands.result(reports=wrapper_reports, detail=wrapper_detail)
    else:
        source = reset_script(source, reset_boundary(project))
    edges = set()
    clock_gates = eqy_clock_gates(used, liberty, edges)
    # Whole-proof switch, gated on a declared TAP (IEEE 1149.1 uses TCK on both edges);
    # the edge polarities are read from the instantiated Liberty masters, not traced to TCK.
    both_edges = edges == {"rise", "fall"} and bool(scan_mode and "tap_tck" in scan_mode["chain"])
    clock_lowered = bool(clock_gates or both_edges)
    lower_clocks = "formalff -declockgate\nopt_clean\nclk2fflogic\n"
    declocked, by_register, clock_note = False, False, ""
    if not clock_lowered:
        model, clock_note, probe_reports = eqy_clock_structure(directory, source, commands)
        if model == "unresolved":
            script.write_text(source)
            result = commands.result(reports=[script, *probe_reports, *wrapper_reports], detail=clock_note)
            result["native_steps"] = [{"name": "Yosys.EQY.Core" if pad_types else "Yosys.EQY", "ran": True,
                "exit_code": None, "status": "NOT_MEASURED", "clock_model": "unresolved",
                "clock_gates": clock_gates, "logical_netlist": str(state.get("nl")), "detail": clock_note}]
            return result
        clock_lowered, declocked = model == "clk2fflogic", model == "declockgate"
        if clock_lowered:
            encoding = synthesis_fsm_encoding(project, Path(netlist)) or fsm_encfile_beside_netlist(str(netlist))
            registers, register_note, register_reports = eqy_register_source(directory, source, top, encoding, commands)
            probe_reports = [*probe_reports, *register_reports]
            if registers:
                source, clock_lowered, by_register = registers, False, True
                clock_note = ("Several independent clock inputs and no latch: every flip-flop is one state bit that "
                              "loads in the steps of its own clock. " + register_note)
        wrapper_detail = (wrapper_detail + " " + clock_note).strip()
    if declocked:
        source = source.replace("async2sync\n", "formalff -declockgate\nopt_clean\nasync2sync\n")
    if clock_lowered:
        # async2sync leaves distinct gated clocks on FFs; EQY's single-edge
        # engines cannot compare them to an ungated enable FF. The native
        # generic clock-edge model preserves both latch and FF behavior.
        # EQY's sat strategy (formalff -clk2ff) also rejects one clock used on
        # both edges and asks for clk2fflogic instead.
        source = source.replace("async2sync\n", lower_clocks)
    # The first EQY run tries ABC's complete latch-pair induction (pdr -E: base
    # plus CEC-proved step, never a bounded check) before the stock strategies.
    # It only proves or stays undecided; EQY then continues the stock chain, so
    # a disproof or an all-UNKNOWN partition is reported exactly as before.
    # Refinement reruns keep the stock deck: a refined partition can absorb a
    # derived clock that SBY's single-clock preparation rejects.
    initial_source = source
    if abc := shutil.which(os.environ.get("ABC", "yosys-abc")):
        try:
            help_result = subprocess.run([abc, "-s", "-c", "pdr -h"],
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, errors="replace")
        except OSError:
            pass
        else:
            if "only try one-step latch-pair induction with CEC" in help_result.stdout:
                # Let native EQY use its own partition attributes when supported.
                skip_xbits = ""
                try:
                    eqy_help = subprocess.run(["eqy", "--help"], stdout=subprocess.PIPE,
                                              stderr=subprocess.STDOUT, text=True, errors="replace")
                except OSError:
                    pass
                else:
                    if eqy_help.returncode == 0 and "'skip_xbits on'" in eqy_help.stdout:
                        skip_xbits = "skip_xbits on\n"
                initial_source = source.replace("[strategy sat]", "[strategy cec_induction]\n"
                                                f"use sby\nengine abc pdr -E\n{skip_xbits}\n[strategy sat]", 1)
    script.write_text(initial_source)
    jobs = min(container_cpus(), max(1, int(os.environ.get("VIBEIC_EDA_THREADS", "8"))))
    completed = commands.run(["eqy", "-j", str(jobs), "-f", "-d", directory / "scratch", script])
    if completed is None:
        return commands.result(reports=[script], detail="The native EQY executable is unavailable.")
    status, count, detail, reports = eqy_partitions(directory / "scratch")
    earlier_reports = []
    register_cut = False
    refinement = 0
    while True:
        scratch = directory / "scratch"
        # A clock inferred from RTL can reach EQY without an instantiated
        # Liberty ICG. In a merged partition, xprop then sees the derived
        # clock as logic and rejects the flop. Use the same native
        # edge model as for a Liberty ICG, on both sides.
        retry_clock = (not clock_lowered and completed.returncode != 0
                       and "Only non-x CLK inputs are currently supported"
                       in completed.stdout + completed.stderr
                       and "async2sync\n" in source)
        if status == "FAIL" and not retry_clock and not register_cut:
            # Cuts on combinational names give impossible inputs. Before joining
            # partitions, prove the same outputs and registers cut at the registers only.
            register_cut = True
            cut, note, extra = eqy_register_cut(directory, top, source, commands,
                                                booth=bool(config.get("SYNTH_MUL_BOOTH")))
            wrapper_detail = (wrapper_detail + " " + note).strip()
            if cut:
                named, first = directory / "scratch-name-cuts", (completed, status, count, detail, reports)
                scratch.rename(named)
                shutil.copyfile(script, directory / "equivalence.name-cuts.eqy")
                script.write_text(cut)
                completed = commands.run(["eqy", "-j", str(jobs), "-f", "-d", scratch, script])
                if completed is None:
                    return commands.result(reports=[script, *wrapper_reports],
                                           detail="The native EQY executable is unavailable.")
                status, count, detail, reports = eqy_partitions(scratch)
                earlier_reports.extend([*extra, directory / "equivalence.name-cuts.eqy",
                                        named / "partition.list", *sorted((named / "strategies").glob("*/*/status"))])
                if status == "PASS":
                    break
                scratch.rename(directory / "scratch-register-cuts")
                script.replace(directory / "equivalence.register-cuts.eqy")
                named.rename(scratch)
                shutil.copyfile(directory / "equivalence.name-cuts.eqy", script)
                completed, status, count, detail, reports = first
        rules = failed_partition_merges(scratch) if status == "FAIL" and not retry_clock else ""
        if not retry_clock and not rules:
            break
        before_count = len(list((scratch / "partitions").glob("*.json")))
        refinement += 1
        earlier = directory / f"scratch-before-refinement-{refinement}"
        scratch.rename(earlier)
        earlier_script = directory / f"equivalence.before-refinement-{refinement}.eqy"
        shutil.copyfile(script, earlier_script)
        earlier_reports.extend([earlier_script, earlier / "partition.list",
                                *sorted((earlier / "strategies").glob("*/*/status"))])
        if retry_clock:
            source = initial_source.replace("async2sync\n", lower_clocks)
            clock_lowered = True
        else:
            source += rules
        script.write_text(source)
        completed = commands.run(["eqy", "-j", str(jobs), "-f", "-d", scratch, script])
        if completed is None:
            return commands.result(reports=[script, *earlier_reports, *wrapper_reports],
                                   detail="The native EQY executable is unavailable.")
        status, count, detail, reports = eqy_partitions(scratch)
        if not retry_clock and len(list((scratch / "partitions").glob("*.json"))) >= before_count:
            break
    undriven, shared, gold_logs = eqy_gold_undriven(directory / "scratch")
    reports.extend(gold_logs)
    if undriven and status == "PASS":
        status, count = "NOT_MEASURED", None
        detail += (f" Not a proof: the gold design reads {len(undriven)} undriven wire bit(s) the gate does "
                   f"not leave undriven (Yosys check in EQY's gold.log/gate.log: {', '.join(undriven[:5])}). "
                   "EQY sets undriven gold bits to x (setundef -undriven -undef) and compares a gold x as a "
                   "don't-care, so the cones that read them are not proven equivalent.")
    if shared:
        detail += f" Undriven on both sides (same free value; disclosed): {', '.join(shared[:5])}."
    if status == "NOT_MEASURED":
        logs = list((directory / "scratch/strategies").glob("*/*/*/logfile.txt"))
        witness_error = any("yosys-witness" in (text := path.read_text(errors="replace"))
                            and ("bad interpreter" in text or "No such file or directory" in text)
                            for path in logs)
        witness = shutil.which("yosys-witness")
        if (witness_error and witness and not Path("/usr/bin/env").exists()
                and Path(witness).read_text(errors="replace").splitlines()[0].startswith("#!/usr/bin/env")):
            detail += " Native yosys-witness cannot execute: its /usr/bin/env shebang interpreter is absent."
        reports.extend(logs)
    metrics = {}
    if count is not None or wrapper_count:
        metrics = dict.fromkeys({"unproved_equivalence", "final_lec_unproved",
                                tool.get("metric", "unproved_equivalence")}, count or wrapper_count or 0)
    if wrapper_count:
        wrapper_detail += f" Native wrapper views disagree in {wrapper_count} connection/instance field(s)."
    if scan_mode and "tap_tck" in scan_mode["chain"]:
        wrapper_detail += (" Functional-mode equivalence only: TRST held low (TAP in Test-Logic-Reset)"
                           + (", scan enable held at its functional level" if "scan_enable" in scan_mode["chain"] else "")
                           + "; TDO data and enable are test logic and not compared; TAP operation is "
                           "evidenced separately by step 35's SVF replay.")
    if both_edges and not clock_gates:
        wrapper_detail += (" The both-edge clock model (clk2fflogic) is applied to the whole equivalence proof because "
                           "a TAP is declared and both flip-flop edge polarities are instantiated; edges are not "
                           "traced to TCK.")
    result = commands.result(metrics, [script, *earlier_reports, *reports, *wrapper_reports],
                             (detail + " " + wrapper_detail).strip())
    if refinement or (register_cut and status == "PASS"):
        result["exit_code"] = completed.returncode
    result["native_steps"] = [{"name": "Yosys.EQY.Core" if pad_types else "Yosys.EQY", "ran": True,
                               "exit_code": completed.returncode, "status": status,
        "clock_model": ("clk2fflogic" if clock_lowered else "declockgate" if declocked
                        else "independent_clocks" if by_register else "async2sync"),
        "clock_gates": clock_gates, "logical_netlist": str(state.get("nl"))}]
    if wrapper_count is not None:
        result["native_steps"].append({"name": "Yosys.Wrapper", "ran": True,
            "exit_code": 0, "status": "FAIL" if wrapper_count else "PASS"})
    if tool.get("metric") == "final_lec_unproved":
        kepler_lec(project, directory, Path(state.get("nl")), liberty, models,
                   scan_mode, commands, result, status, physical=physical, config=config)
    else:
        result["detail"] += " kepler-formal NOT_MEASURED here: it has no RTL-to-gate mode; row 66 runs it."
    return result


def kepler_lec(project, directory, gate, liberty, models, scan_mode, commands, result, eqy_status, *, physical=(), config=None):
    """Independent second engine: kepler-formal gate-level LEC of the netlist the RTL
    equivalence row proved against this final netlist. A counterexample fails the row;
    a run without a verdict leaves the second-engine observation NOT_MEASURED."""
    def unmeasured(reason):
        result["detail"] += f" kepler-formal NOT_MEASURED: {reason}"
    if scan_mode:
        return unmeasured("its LEC has no test-mode constraint, and scan stitching after "
                          "placement changes test-mode connectivity.")
    earlier = project / "steps/netlist_equivalence/result.json"
    earlier = json.loads(earlier.read_text()) if earlier.is_file() else {}
    gold = next((item.get("logical_netlist") for item in earlier.get("native_steps", [])
                 if item.get("name", "").startswith("Yosys.EQY")), None)
    if not gold or not Path(gold).is_file() or not gate.is_file():
        return unmeasured("the netlist equivalence row recorded no netlist to compare.")
    folder = directory / "kepler"
    folder.mkdir(exist_ok=True)
    views = []
    first = len(commands.records)
    interfaces = directory / "pad_interfaces.json"
    if models or interfaces.is_file():
        from pdk_udp_synth_shim_gen import _strip_specials
        prepared = folder / "models.input.v"
        prepared.write_text("\n".join(_strip_specials(Path(path).read_text()) for path in models))
        views = [folder / "models.v"]
        # Yosys resolves vendor preprocessing; empty modules remain kepler black boxes.
        script = folder / "models.ys"
        reads = f'read_json "{interfaces}"\n' if interfaces.is_file() else ""
        if models:
            defines = " ".join("-D" + str(value) for value in (config or {}).get("VERILOG_DEFINES") or [])
            includes = " ".join("-I " + str(path) for path in sorted({Path(path).parent for path in models}))
            reads += f'read_verilog -formal -sv -icells {defines} {includes} "{prepared}"\n'
        script.write_text(reads + 'proc\nsetattr -mod -unset blackbox =*\n'
                          + f'write_verilog -noattr "{views[0]}"\n')
        normalized = commands.run(["yosys", "-q", "-s", script], cwd=folder)
        if normalized is None or normalized.returncode:
            result["reports"].extend(record["log"] for record in commands.records[first:])
            return unmeasured("Yosys could not normalize the declared model views; see its log.")
    if physical:
        removal = "".join(f"delete */t:{master}\n" for master in sorted(physical))
        script = folder / "physical_cells.ys"
        paths = [folder / "gold.v", folder / "gate.v"]
        script.write_text("design -reset\n".join(
            f'read_verilog -sv "{original}"\n' + removal + f'write_verilog -noattr "{target}"\n'
            for original, target in zip([gold, gate], paths)))
        normalized = commands.run(["yosys", "-q", "-s", script], cwd=folder)
        if normalized is None or normalized.returncode:
            result["reports"].extend(record["log"] for record in commands.records[first:])
            return unmeasured("Yosys could not remove the LEF-classified physical-only cells; see its log.")
        gold, gate = paths
    completed = commands.run(["kepler-formal", "-verilog", "--design1", *views, gold,
                              "--design2", *views, gate, "--liberty", *liberty], cwd=folder)
    if completed is None:
        return unmeasured("the native executable is unavailable.")
    result["reports"].extend(record["log"] for record in commands.records[first:])
    result["reports"].extend(str(path) for path in sorted(folder.glob("miter_log_*.txt")))
    result["tool_seconds"] = commands.seconds
    text = completed.stdout + completed.stderr
    if "No difference was found." in text:
        differing = 0
    elif "Difference was found." in text:
        differing = len({match for path in folder.glob("miter_log_*.txt") for match in
                         re.findall(r"Found difference for PO: (\d+)", path.read_text(errors="replace"))}) or 1
    else:
        return unmeasured(f"no verdict (exit {completed.returncode}); see its log.")
    status = "FAIL" if differing else "PASS"
    result["metrics"]["kepler_lec_differing_outputs"] = differing
    if differing:
        result["metrics"]["final_lec_unproved"] = (result["metrics"].get("final_lec_unproved") or 0) + differing
    result["native_steps"].append({"name": "kepler-formal.LEC", "ran": True,
        "exit_code": completed.returncode, "status": status, "gold": str(gold), "gate": str(gate),
        "agrees_with_eqy": status == eqy_status})
    result["detail"] += (f" kepler-formal LEC of the netlist row 37 proved against this one: "
                         + (f"{differing} differing output(s)." if differing else "no difference.")
                         + (" Engines agree." if status == eqy_status else f" EQY: {eqy_status}."))


def xor(project, directory, tool, commands, *, state, config):
    if tool.get("scope") == "finishing" or tool.get("metric") == "unexplained_stream_xor":
        return finishing_xor(project, directory, tool, commands, state=state, config=config)
    metric = "design__xor_difference__count"
    value = state.metrics.get(metric) if state is not None else None
    if value is not None:
        result = commands.result({metric: value, tool.get("metric", metric): value},
                                 tool.get("reports", []), "Reused the native KLayout stream XOR count from State.")
        result.update(ran=True, exit_code=0)
        return result
    if state is None or state.get("mag_gds") is None or state.get("klayout_gds") is None:
        return commands.result(detail="KLayout.XOR needs the Magic and KLayout GDS views in State.")
    from librelane.steps.klayout import XOR
    return layout_step(directory, tool, commands, state, config, XOR, metric,
                       {"KLAYOUT_XOR_THREADS": 8}, "xor.xml")


def finishing_xor(project, directory, tool, commands, *, state, config):
    if state is None or state.get("gds") is None:
        return commands.result(detail="Finishing XOR needs the current GDS view in State.")
    primary = config.get("PRIMARY_GDSII_STREAMOUT_TOOL")
    pre = (tool.get("pre_gds") or config.get("VIBEIC_FINISHING_PRE_GDS")
           or state.get({"magic": "mag_gds", "klayout": "klayout_gds"}.get(primary, "")))
    sealed = tool.get("sealed_gds") or config.get("VIBEIC_FINISHING_SEALED_GDS")
    core = (config.get("VIBEIC_FINISHING_CORE_AREA") or config.get("CORE_AREA")
            or state.metrics.get("design__core__bbox"))
    if not pre or core is None:
        return commands.result(detail="Finishing XOR needs the native pre-finishing stream and core rectangle.")
    if state.metrics.get("design__seal_ring__verified") == 1 and not sealed:
        row = "seal_ring_and_die_identification"
        seal_state = Path(project) / "steps" / row / "state_out.json"
        if not seal_state.is_file():
            # An analog-only die keeps each row's State in that row's own attempt folder.
            from flow_native_analog_die import state_path_for_rows
            seal_state = state_path_for_rows(project, [row])
        if seal_state is not None:
            sealed = json.loads(seal_state.read_text()).get("gds")
        if not sealed:
            return commands.result(detail="Finishing XOR needs the native seal-ring output as well as the finished GDS.")
    from librelane_plugins.librelane_plugin_vibeic.signoff import FinishingXOR
    core = core.replace(",", " ").split() if isinstance(core, str) else list(core)
    if len(core) != 4:
        return commands.result(detail="Finishing XOR has no four-coordinate native core rectangle.")
    overrides = {"VIBEIC_FINISHING_PRE_GDS": str(pre),
                 "VIBEIC_FINISHING_CORE_AREA": ",".join(map(str, core)),
                 "VIBEIC_FINISHING_SEALED_GDS": str(sealed) if sealed else None,
                 "VIBEIC_FINISHING_XOR_THREADS": min(8, container_cpus())}
    return layout_step(directory, tool, commands, state, config, FinishingXOR,
                       "vibeic__finishing_xor__defect__count", overrides, "finishing_xor.xml")


def layout_step(directory, tool, commands, state, config, step_class, metric, overrides, report):
    from librelane.config import Config
    from librelane.steps import StepError, StepException

    class Observed(step_class):
        def run_subprocess(self, cmd, *args, **kwargs):
            started, code, log = time.perf_counter(), None, None
            try:
                result = super().run_subprocess(cmd, *args, **kwargs)
                code = result["returncode"]
                log = result["log_path"]
                return result
            except subprocess.CalledProcessError as exc:
                code = exc.returncode
                raise
            finally:
                commands.seconds += time.perf_counter() - started
                if code is not None:
                    commands.records.append({"command": list(map(str, cmd)), "exit_code": code,
                                             "log": str(log or directory / (self.id.lower().replace(".", "-") + ".log"))})

    native = Observed(Config(config).copy(**overrides), state)
    detail, status = f"Native {step_class.id} on its actual GDS inputs.", "PASS"
    try:
        output = native.start(step_dir=str(directory))
    except StepError as exc:
        return commands.result(reports=list(directory.glob("*.log")), detail=str(exc))
    except (StepException, FileNotFoundError) as exc:
        return commands.result(detail=str(exc))
    value = output.metrics.get(metric)
    metrics = dict(output.metrics)
    if value is not None:
        metrics[tool.get("metric", metric)] = value
    if value is None:
        detail, status = f"{step_class.id} left no native difference count.", "NOT_MEASURED"
    elif value:
        status = "FAIL"
    result = commands.result(metrics, [directory / report], detail)
    result["native_steps"] = [{"name": step_class.id, "ran": bool(commands.records),
                               "exit_code": result["exit_code"], "status": status}]
    return result


def macro_netlists(config):
    """Each hard macro's own native netlist files, as MACROS names them."""
    found = {}
    for name, macro in (config.get("MACROS") or {}).items():
        views = macro.get("nl") if isinstance(macro, dict) else getattr(macro, "nl", None)
        views = [views] if isinstance(views, (str, Path)) else list(views or [])
        if views and all(Path(path).is_file() for path in views):
            found[name] = [Path(path) for path in views]
    return found


def parameterized_macro_netlist(directory, name, views, config):
    """The macro netlist as its parent instantiates it.

    The parent RTL binds parameters that the hardened netlist already has
    applied, and the parent's own netlist keeps the binding on the instance.
    Both sides of the equivalence read the same netlist with those parameters
    declared, at the values of the macro's Verilog header.
    """
    macro = (config.get("MACROS") or {})[name]
    headers = macro.get("vh") if isinstance(macro, dict) else getattr(macro, "vh", None)
    headers = [headers] if isinstance(headers, (str, Path)) else list(headers or [])
    declared = [row for header in headers
                for row in re.findall(r"^\s*parameter\b[^;]*;", Path(header).read_text(), re.M)]
    if not declared:
        return list(views)
    bound = []
    for path in views:
        text, count = re.subn(r"(\bmodule\s+" + re.escape(name) + r"\s*\([^;]*\)\s*;)",
                              lambda header: header.group(1) + "\n" + "\n".join(declared), path.read_text(), count=1)
        output = Path(directory) / "parameterized_macros" / path.name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text)
        bound.append(output if count else path)
    return bound


def macro_physical_cell_stubs(directory, netlists, classes, *, liberty_files, model_files):
    """Empty modules for the physical-only cells inside hard macro netlists.

    A hardened child's netlist keeps its taps, fill and end caps. They have no
    logic and no model; a parent that reads the child needs their names
    defined, or reading stops at the first tap.
    """
    from lec_post_layout_check import _NETLIST_MODULE_RE
    from sdf_gate_sim import netlist_used_cells

    used = set().union(*(netlist_used_cells(Path(path).read_text()) for path in netlists)) if netlists else set()
    physical = {name for name in used if (kind := classes.get(name, ""))
                in {"PAD SPACER", "CORE SPACER", "CORE WELLTAP"} or kind.startswith("ENDCAP ")}
    for path in liberty_files:
        if physical:
            from libparse import LibertyParser
            with Path(path).open(encoding="utf8") as stream:
                library = LibertyParser(stream).ast
            physical -= {str(cell.args[0]).strip('"') for cell in library.children if cell.id == "cell"}
    for path in model_files:
        if physical:
            physical -= {match["name"] for match in _NETLIST_MODULE_RE.finditer(Path(path).read_text())}
    if not physical:
        return None
    output = Path(directory) / "macro_physical_cells.v"
    output.write_text("\n".join(f"module {name} (); endmodule" for name in sorted(physical)) + "\n")
    return output


def hierarchy_netlist(directory, netlist, text, config):
    """Read each hard macro's own final netlist under its parent instance.

    MACROS names the child's native netlist; without it the child module stays
    unresolved and the run is NOT_MEASURED, never a PASS on a stand-in.
    Returns the combined netlist and the parent's macro instance names.
    """
    import sdf_gate_sim as native

    names = macro_netlists(config)
    files = [path for views in names.values() for path in views]
    instances = sorted(instance[2].lstrip("\\") for instance in native._INSTANCE_STMT_RE.finditer(text)
                       if instance[1] in names)
    if not instances:
        return Path(netlist), []
    combined = Path(directory) / "hierarchy_netlist.v"
    combined.write_text("\n".join([text, *(path.read_text() for path in dict.fromkeys(files))]))
    return combined, instances


@dataclass(frozen=True)
class GLSArm:
    # Timing ownership means SDF/STA views on the native chip; otherwise the
    # arm is functional-only (the split workload supplies the routed core).
    owns_timing: bool
    executables: tuple[str, ...]


GLS_ARMS = {
    "icarus": GLSArm(owns_timing=True, executables=("iverilog", "vvp")),
    "verilator": GLSArm(owns_timing=False, executables=("verilator",)),
}


def _observe_gls_clocks(trace, clocks_s, diagnostics="", results_xml=None,
                        *, scope="flow_sdf_tb/dut"):
    from ate_pattern_gen import vcd_header, vcd_changes

    limit = ("Period observation at native VCD resolution; same-slot glitches suppressed "
             "by the VCD writer are unobservable.")
    result = {"qualified": False, "scope": scope, "clocks": {}}
    try:
        if re.search(r"VCD\s+(?:warning|error)|(?:warning|error):[^\n]*dump\s*file", diagnostics, re.I):
            raise ValueError("The native VCD writer reported a warning or error.")
        timescale, names = vcd_header(trace, scope)
        match = re.fullmatch(r"(1|10|100)\s*(s|ms|us|ns|ps|fs)", timescale)
        if not match:
            raise ValueError("The native clock trace has no supported timescale.")
        units = {"s": "1", "ms": "1e-3", "us": "1e-6", "ns": "1e-9",
                 "ps": "1e-12", "fs": "1e-15"}
        tick = Decimal(match[1]) * Decimal(units[match[2]])
        result.update(timescale=timescale, tick_seconds=str(tick))
        names = {name.lstrip("\\"): value for name, value in names.items()}
        if not clocks_s:
            raise ValueError("No native SDC port clock is declared.")
        for name, seconds in clocks_s.items():
            if name not in names or names[name][1] != 1:
                raise ValueError(f"Clock {name!r} has no unique scalar observation in {scope}.")
            period = Decimal(str(seconds)) / tick
            if not period.is_finite() or period <= 0 or period != period.to_integral_value():
                raise ValueError(f"Clock {name!r} period is not representable at the native VCD resolution.")
            result["clocks"][name] = {"period_ticks": int(period), "rise_periods": 0, "fall_periods": 0}
        ids = {names[name][0] for name in clocks_s}

        # The shared streaming reader coalesces a timestamp's updates. Reject
        # duplicate raw updates before using it to measure observed periods.
        header, timestamp, stack, declarations, updated = True, None, [], set(), set()
        comment = ""
        with Path(trace).open(errors="replace") as stream:
            for line in stream:
                value = line.strip()
                words = value.split()
                if not words:
                    continue
                if header:
                    if words[0] == "$scope" and len(words) >= 3:
                        stack.append(words[2])
                    elif words[0] == "$upscope" and stack:
                        stack.pop()
                    elif words[0] == "$var" and len(words) >= 5 and stack == scope.split("/"):
                        name = words[4].lstrip("\\")
                        if name in clocks_s:
                            if name in declarations:
                                raise ValueError(f"Clock {name!r} has conflicting VCD declarations.")
                            declarations.add(name)
                    elif words[0] == "$enddefinitions":
                        header = False
                    continue
                if comment or words[0] == "$comment":
                    comment += " " + " ".join(words)
                    if "dump file limit" in comment.lower():
                        raise ValueError("The native clock trace reached its dump limit.")
                    if "$end" in words:
                        comment = ""
                    continue
                if value.startswith("#"):
                    current = int(value[1:])
                    if timestamp is not None and current < timestamp:
                        raise ValueError("Native clock timestamps are not monotonic.")
                    if current != timestamp:
                        updated.clear()
                    timestamp = current
                elif words[0] in {"$dumpoff", "$dumpon"}:
                    raise ValueError("The native clock observation was interrupted.")
                elif value[0] in "01xXzZbB":
                    code = words[-1] if value[0] in "bB" else value[1:]
                    if code in ids:
                        if timestamp is None or code in updated:
                            raise ValueError("A native clock has duplicate or conflicting same-tick updates.")
                        updated.add(code)
        if comment:
            raise ValueError("The native clock trace ends inside a comment.")
        final_timestamp = timestamp
        result["end_tick"] = final_timestamp

        windows = [(0, final_timestamp, False)]
        if results_xml is None:
            from sim_activity_dump import completion_record

            end_s = completion_record(diagnostics)["simulation_end_s"]
            if end_s is None:
                raise ValueError("The native simulator did not report a unique completion time.")
            end_tick = int((Decimal(end_s) / tick).to_integral_value(rounding=ROUND_HALF_EVEN))
            if final_timestamp != end_tick:
                raise ValueError("The native clock trace does not end at the simulator completion time.")
        else:
            from xml.etree import ElementTree
            from _sim_results_bridge import parse_junit
            try:
                cases = ElementTree.parse(results_xml).getroot().iter("testcase")
            except ElementTree.ParseError as exc:
                raise ValueError("Native JUnit simulation intervals are unreadable.") from exc
            windows = []
            fields = {"sim_time_unit", "sim_time_start", "sim_time_stop", "sim_time_duration"}
            for case in cases:
                properties = [prop for prop in case.findall("properties/property")
                              if prop.get("name") in fields]
                if (len(properties) != len(fields)
                        or {prop.get("name") for prop in properties} != fields
                        or any(not prop.get("value") for prop in properties)):
                    raise ValueError("Every native JUnit test needs a complete simulation interval.")
                properties = {prop.get("name"): prop.get("value") for prop in properties}
                unit = properties["sim_time_unit"]
                if unit not in units:
                    raise ValueError("A native JUnit simulation interval has an unsupported time unit.")
                times = [Decimal(properties[field]) * Decimal(units[unit]) / tick
                         for field in ("sim_time_start", "sim_time_stop", "sim_time_duration")]
                if any(not value.is_finite() or value < 0 for value in times):
                    raise ValueError("A native JUnit simulation interval has an invalid time.")
                # Cocotb serializes float-valued times. Quantize only native
                # test boundaries; measured clock periods remain exact ticks.
                start, stop, duration = [int(value.to_integral_value(rounding=ROUND_HALF_EVEN))
                                         for value in times]
                if stop <= start or duration != stop - start or (windows and start < windows[-1][1]):
                    raise ValueError("Native JUnit simulation intervals are inconsistent or overlap.")
                if final_timestamp is None or final_timestamp < stop:
                    raise ValueError("The native clock trace does not cover a JUnit test's stop time.")
                windows.append((start, stop, True))
            if not windows:
                raise ValueError("Native JUnit has no simulation intervals.")
            summary = parse_junit(Path(results_xml))
            if not summary or summary["tests"] != len(windows):
                raise ValueError("Simulation intervals do not cover every native JUnit test.")
            result["test_windows"] = []

        values = {name: None for name in clocks_s}
        changes = iter(vcd_changes(trace, ids))
        current = next(changes, None)
        for start, stop, exclusive in windows:
            while current is not None and current[0] < start:
                for name in clocks_s:
                    value = current[1].get(names[name][0])
                    if value is not None:
                        values[name] = value if value in {"0", "1"} else None
                current = next(changes, None)
            edges = {name: {} for name in clocks_s}
            counts = {name: {"rise_periods": 0, "fall_periods": 0} for name in clocks_s}
            while current is not None and (current[0] < stop or (not exclusive and current[0] == stop)):
                timestamp, updates = current
                for name in clocks_s:
                    value = updates.get(names[name][0])
                    if value is None:
                        continue
                    if value not in {"0", "1"}:
                        if value not in {"x", "z"}:
                            raise ValueError(f"Clock {name!r} has a malformed scalar observation.")
                        if values[name] is not None:
                            raise ValueError(f"Clock {name!r} becomes unknown after known activity.")
                        continue
                    previous = values[name]
                    values[name] = value
                    if previous is None or previous == value:
                        continue
                    edge = "rise" if value == "1" else "fall"
                    if edge in edges[name]:
                        elapsed = timestamp - edges[name][edge]
                        if elapsed != result["clocks"][name]["period_ticks"]:
                            raise ValueError(f"Clock {name!r} has an observed {edge} period of {elapsed} ticks.")
                        counts[name][edge + "_periods"] += 1
                        result["clocks"][name][edge + "_periods"] += 1
                    edges[name][edge] = timestamp
                current = next(changes, None)
            if any(not clock[edge + "_periods"] for clock in counts.values() for edge in ("rise", "fall")):
                raise ValueError("Every declared clock needs complete rising and falling cycles in each observation interval.")
            for name, clock in result["clocks"].items():
                for edge in ("rise", "fall"):
                    deadline = edges[name][edge] + clock["period_ticks"]
                    if stop > deadline or (not exclusive and stop == deadline):
                        raise ValueError(f"Clock {name!r} stops before its native observation interval ends.")
            if results_xml is not None:
                result["test_windows"].append({"start_tick": start, "stop_tick": stop, "clocks": counts})
        observed = ("Every observed clock period within the native JUnit test intervals matches the native SDC. "
                    if results_xml is not None else "Every observed clock period matches the native SDC. ")
        result.update(qualified=True, detail=observed + limit)
    except (OSError, ValueError, ArithmeticError) as exc:
        result["detail"] = str(exc) + " " + limit
    return result


def canonical_gls_sdc(directory, state, config, sdc, commands=None):
    """Let the native STA reader resolve Tcl before bench clock/delay binding."""
    from librelane.config import Config
    from librelane.state import DesignFormat, State
    from librelane.steps.openroad import OpenROADStep

    directory = Path(directory) / "native_sdc"
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "export_sdc.tcl"
    script.write_text("source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\n"
                      "read_current_odb\nwrite_views\n")

    class ExportSDC(OpenROADStep):
        id = "Vibeic.GLSCanonicalSDC"
        inputs = [DesignFormat.ODB]
        outputs = [DesignFormat.SDC]

        def get_script_path(self):
            return str(script)

        def run_subprocess(self, cmd, *args, **kwargs):
            started, code, log = time.perf_counter(), None, None
            try:
                result = super().run_subprocess(cmd, *args, **kwargs)
                code, log = result["returncode"], result["log_path"]
                return result
            except subprocess.CalledProcessError as exc:
                code = exc.returncode
                raise
            finally:
                if commands is not None and code is not None:
                    seconds = time.perf_counter() - started
                    commands.seconds += seconds
                    commands.records.append({"command": list(map(str, cmd)), "exit_code": code,
                        "log": str(log or directory / "glscanonicalsdc.log"), "seconds": seconds})

    native = ExportSDC(Config(config).copy(PNR_SDC_FILE=str(sdc)),
                       State.load(dict(state), validate_path=False))
    output = native.start(step_dir=str(directory))
    return Path(str(output[DesignFormat.SDC]))


def cocotb_shim_wrapper(top, ports, driver_inputs, interface, functional_values):
    """The Verilog shell a cocotb bench drives the gate-level netlist through.

    Each input the bench may drive is a reg. One the python bench never touches would stay x, so an
    input L20 declares a functional-mode level for starts at that level; the bench may still drive it.
    Inputs with no declared level start undriven, as they always did."""
    declarations = []
    for port in ports:
        kind = ("reg" if port.name in driver_inputs else
                {"input": "wire", "output": "wire", "inout": "tri"}[port.direction])
        width = f"[{port.width - 1}:0] " if port.width > 1 else ""
        visible = " /* verilator public_flat_rw */" if interface else ""
        level = functional_values.get(port.name) if kind == "reg" and port.direction == "input" else None
        initial = f" = {port.width}'b{level:0{port.width}b}" if level is not None else ""
        declarations.append(f"{kind} {width}{port.name}{visible}{initial};")
    connections = ",".join(f".{port.name}({port.name})" for port in ports)
    return ("module flow_sdf_tb;\n" + "\n".join(declarations)
            + f"\n{top} dut({connections});\nendmodule\n")


def gls(project, directory, tool, commands, *, state, config, first_stage_selection=None):
    if tool.get("functional_simulator") == "verilator":
        from gls_workload import run
        return run(project, directory, tool, commands, state=state, config=config)
    import sdf_gate_sim as native
    from _sim_results_bridge import parse_junit
    from flow_native_adapters import COCOTB_FULL_SUITE_ARGS, testbenches

    project, directory = Path(project), Path(directory)
    simulator = tool.get("simulator", "icarus")
    arm = GLS_ARMS[simulator]  # Every engine must declare its role.
    replay_metric = tool.get("metric", "gls_failures")
    enforce_timing_coverage = replay_metric in (
        "gls_failures", "final_gls_function_timing_errors", "final_pattern_good_machine_errors")
    compiled_simulator = simulator == "verilator"
    top = config.get("DESIGN_NAME")
    netlist = state.get("nl") if state is not None else None
    sdfs = state.get("sdf") if state is not None else None
    if not top or not netlist or not Path(netlist).is_file() or not sdfs:
        return commands.result(detail="GLS needs the declared top, native State netlist and corner SDF files.")
    sdfs = sdfs if isinstance(sdfs, dict) else {"default": sdfs}
    native_sdfs = [Path(path) for path in sdfs.values() if path]
    sdc = state.get("sdc") or config.get("SIGNOFF_SDC_FILE") or config.get("PNR_SDC_FILE")
    requested = tool.get("corners")
    if requested == "all":
        selected = list(sdfs)
    elif requested is not None:
        selected = [requested] if isinstance(requested, str) else list(requested)
    else:
        selected = [config.get("DEFAULT_CORNER") or next(iter(sdfs))]
        if len(sdfs) == 1 and "default" in sdfs:
            selected = ["default"]
    if not selected or any(corner not in sdfs for corner in selected):
        return commands.result(detail=f"GLS selected SDF corners are unavailable: {selected}; native corners: {list(sdfs)}.")
    unmeasured = [corner for corner in sdfs if corner not in selected]
    sdfs = {corner: sdfs[corner] for corner in selected}
    missing = [str(path) for path in sdfs.values() if not path or not Path(path).is_file()]
    if missing:
        return commands.result(detail="Native SDF files are absent: " + ", ".join(missing))
    benches = testbenches(project, tool)
    from flow_native_adapters import testbenches_left_out
    from gls_workload import left_out_detail
    left_out = testbenches_left_out(project, tool)
    if not benches:
        reused = native.find_reusable_testbench(project, top)
        benches = [reused["path"]] if reused else []
    if not benches or any(not path.is_file() for path in benches):
        return commands.result(detail="GLS needs the existing functional self-checking testbench suite."
                               + left_out_detail(left_out))
    executables = list(arm.executables) + (
        ["cocotb-config", "make"] if any(p.suffix == ".py" for p in benches) else [])
    absent = [name for name in executables if not shutil.which(name)]
    if absent:
        return commands.result(detail="GLS executables are unavailable: " + ", ".join(absent))
    power_up, power_up_hold = None, None
    if arm.owns_timing:
        # A pad ring whose IO enables are tied to the IO supply is simulated with its
        # supplies and their documented power-up order (pad_ring_power_up.CONVENTION).
        from pad_ring_power_up import gls_plan, validate_wiring
        try:
            power_up = gls_plan(project, design=top)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return commands.result(detail=f"The pad-ring power-up record cannot be read: {exc}")
        if power_up is not None:
            if power_up.get("refused"):
                return commands.result(detail=power_up["refused"])
            if not state.get("pnl") or not Path(state["pnl"]).is_file():
                return commands.result(detail="The pad ring ties its IO enables to the IO supply; its power-up "
                                       "phase needs the native powered netlist (State pnl).")
            netlist = state["pnl"]
    text = Path(netlist).read_text()
    if power_up is not None:
        # Only where the power-up phase is used; every other run reads main's inputs.
        try:
            validate_wiring(power_up, text)
        except ValueError as exc:
            return commands.result(detail=str(exc))
    declared = [Path(path) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS")
                for path in config.get(key) or []]
    if any(not path.is_file() for path in declared):
        return commands.result(detail="GLS needs the configured PDK's functional and timing cell models.")
    # The STA identity stays the parent's native netlist; simulation also
    # elaborates each macro's own final netlist below its parent instance.
    simulated, macro_instances = hierarchy_netlist(directory, netlist, text, config)
    if power_up is not None and macro_instances:
        return commands.result(detail="The pad-ring power-up phase runs the powered netlist; hard macros "
                               f"{sorted(macro_instances)} have no powered view here.")
    text = simulated.read_text()
    used = native.netlist_used_cells(text)
    closure = native.verilog_model_closure(declared, used)
    signal_netlist, signal_text, physical = Path(simulated), text, []
    model_sources = {path: Path(path).read_text() for path in closure["files"]}
    model_text = "\n".join(model_sources.values())
    supply_only_left_out = {}
    if power_up is not None:
        from pad_ring_power_up import model_hold_ns, simulation_netlist
        try:
            power_up_hold = model_hold_ns(model_sources)
            # Cells whose model has only supply ports (fill, decap, tap) carry no
            # signal; the simulation copy leaves them out (pad_ring_power_up).
            reduced, supply_only_left_out = simulation_netlist(text, model_sources)
            # The SDF was written for the State netlist (nl); simulate only a powered view that matches it.
            from pad_ring_power_up import check_sdf_netlist
            check_sdf_netlist(reduced, Path(state["nl"]).read_text(), model_sources)
        except (OSError, ValueError) as exc:
            return commands.result(detail=str(exc))
        if supply_only_left_out:
            simulated = directory / ("powered_simulation_" + Path(simulated).name)
            simulated.write_text(reduced)
            text = reduced
            used = native.netlist_used_cells(text)
            closure = native.verilog_model_closure(declared, used)
            signal_netlist, signal_text = Path(simulated), text
            model_sources = {path: Path(path).read_text() for path in closure["files"]}
            model_text = "\n".join(model_sources.values())
    split_corners, unreadable_sdfs, required_timing_checks, sdf_cell_coverage = {}, {}, {}, {}
    if arm.owns_timing:
        bound_sdfs, timed_instances = {}, None
        for corner, path in sdfs.items():
            bound_sdfs[corner] = path
            try:
                bound, split_inventory = native.prepare_sdf_annotation(
                    path, directory / "sdf" / corner / Path(path).name, model_sources,
                    top=top, cells=used, corner=corner, mtm=native.corner_mtm(corner),
                    project=project, netlist=netlist)
                bound_sdfs[corner] = str(bound)
                required_timing_checks[corner] = bool(_TIMING_CHECK_LIMIT.search(bound.read_text()))
                # Every timed instance needs its own CELL record; a missing one silently keeps the
                # model's declared delays and limits.
                if timed_instances is None:
                    timed_instances = native.timed_top_instances(Path(netlist).read_text(), top, model_sources)
                coverage = native.sdf_cell_coverage(Path(path).read_text(), timed_instances)
                sdf_cell_coverage[corner] = coverage
                if coverage["missing"]:
                    raise ValueError(f"SDF_CELL_RECORDS_MISSING: {coverage['missing']} of "
                                     f"{coverage['timed_instances']} timed instance(s) have no CELL record in "
                                     f"{path}: {', '.join(coverage['missing_instances'])}")
                if split_inventory:
                    split_corners[corner] = split_inventory
            except (OSError, ValueError) as exc:
                unreadable_sdfs[corner] = str(exc)
        sdfs = bound_sdfs
    stubs = native.missing_empty_cell_stubs(signal_text, used, model_text)
    unresolved = sorted(set(closure["unresolved"]) - set(stubs))
    if unresolved or closure["clashes"]:
        return commands.result(detail=f"GLS cell models incomplete: unresolved={unresolved}, "
            f"clashes={closure['clashes']}.")
    if sdc and state.get("odb"):
        from librelane.steps import StepError, StepException
        try:
            sdc = canonical_gls_sdc(directory, state, config, sdc, commands)
        except (StepError, StepException) as exc:
            return commands.result(reports=list((directory / "native_sdc").glob("*.log")), detail=str(exc))
    stub_file = directory / "physical_cells.v"
    stub_file.write_text("\n".join(f"module {name} (); endmodule" for name in stubs) + "\n")
    model_files = list(closure["files"])
    zero_delay_models = {}
    if compiled_simulator:  # zero-delay: the models' literal primitive delays are left out of copies
        from cell_model_zero_delay import zero_delay
        reduced, kept = {}, {}
        for path in model_files:
            report = {}
            text_without, removed = zero_delay(model_sources[path], report)
            kept.update(report["modules_kept"])
            if removed:
                reduced[path] = text_without
        if reduced and kept:  # one delay left between two that are gone would reorder the clock and the data
            zero_delay_models = {"copies": {}, "delays_kept_because_of": kept}
        elif reduced:
            for index, path in enumerate(model_files):
                if path in reduced:
                    copy = directory / f"zero_delay_{index}_{Path(path).name}"
                    copy.write_text(f'`line 1 "{path}" 0\n' + reduced[path])  # messages name the original
                    model_files[index] = str(copy)
                    zero_delay_models.setdefault("copies", {})[path] = str(copy)
    rows, reports = [], [stub_file]
    # Owner plan WP3: a final replay may take an identical published case (gls_case_reuse).
    reuse_from = tool.get("reuse_cases_from") if arm.owns_timing and not compiled_simulator else None
    if arm.owns_timing and not compiled_simulator:
        import gls_case_reuse as case_reuse
    published = case_reuse.published_cases(project, reuse_from) if reuse_from else None
    from concurrent.futures import ThreadPoolExecutor, Future
    from threading import Lock

    parent_commands, compiled, compile_lock = commands, {}, Lock()
    port_ranges, port_ranges_error = None, None

    def load_port_ranges():
        nonlocal port_ranges, port_ranges_error
        if port_ranges_error is not None:
            raise ValueError(port_ranges_error)
        if port_ranges is None:
            from flow_native_adapters import _word
            script, output = directory / "native-port-ranges.ys", directory / "native-port-ranges.json"
            try:
                script.write_text(f"read_verilog -sv -lib -icells {_word(netlist)}\n"
                                  f"write_json {_word(output)}\n")
                reports.append(script)
                parsed = parent_commands.run(["yosys", "-s", script])
                if parsed is None or parsed.returncode or not output.is_file():
                    reason = ((parsed.stderr or parsed.stdout).strip() if parsed is not None
                              else "Yosys executable is unavailable.")
                    raise ValueError("Native Yosys output-port ranges are unavailable: " + reason)
                reports.append(output)
                port_ranges = json.loads(output.read_text())["modules"][top]["ports"]
                if not isinstance(port_ranges, dict):
                    raise ValueError("Native Yosys output-port ranges are not a port mapping.")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                port_ranges_error = str(exc)
                raise ValueError(port_ranges_error) from exc
        return port_ranges

    def compile_once(key, build):
        with compile_lock:
            future = compiled.get(key)
            owner = future is None
            if owner:
                future = compiled[key] = Future()
        if owner:
            try:
                future.set_result(build())
            except BaseException as exc:
                future.set_exception(exc)
                raise
        return future.result()

    def power_up_plusarg(row):
        from pad_ring_power_up import plusarg
        return plusarg(row["power_up"]["io_supply_rise_ns"])

    def bind_power_up(instance, bench_text, sdf):
        from pad_ring_power_up import bind, io_rise_ns
        hold, where = power_up_hold
        t_io = io_rise_ns(hold, Path(sdf).read_text(), power_up["pads"], design=top)
        bench_text, record = bind(bench_text, top, instance, power_up, t_io)
        record.update(model_hold_ns=hold, model_check=where, io_supply_rise_ns=t_io)
        return bench_text, record

    def prepare_case(corner, sdf, bench, index):
        mtm_spec = native.corner_mtm(corner)
        split_checks = split_corners.get(corner)
        work = directory / ("corner_" + str(index + 1))
        work.mkdir(parents=True, exist_ok=True)
        row = {"corner": corner, "testbench": str(bench), "status": "NOT_MEASURED",
               "ran": False, "exit_code": None}
        commands = type(parent_commands)(work)
        reports = []
        if mtm_spec is None:
            row["detail"] = f"Native SDF delay selection is unknown for corner {corner!r}."
            return lambda: (row, reports, commands)
        if corner in unreadable_sdfs:
            row["detail"] = f"The corner's SDF cannot be read at {mtm_spec}: {unreadable_sdfs[corner]}."
            return lambda: (row, reports, commands)
        if reuse_from and bench.suffix == ".py":
            row["case_reuse"] = {"from": reuse_from, "reused": False, "reason": case_reuse.COCOTB_REASON}
        clock_unmeasured = False
        clock_trace = None
        dump_activity = tool.get("dump_activity") and (not any(
            previous.get("corner") == corner and previous.get("status") == "PASS"
            and previous.get("activity", {}).get("status") == "PASS"
            and previous["activity"].get("scope_verified") for previous in rows))
        # The chip-pin waveform of the suite at one named corner (the functional tester program's source).
        port_trace = tool.get("trace_ports") == corner
        models = [str(signal_netlist), *model_files, str(stub_file)]
        flags = (["-Wno-fatal", "--threads", str(min(tool.get("simulation_threads", 1), container_cpus())), "-DFUNCTIONAL"]
                 if compiled_simulator else shlex.split(native._IVERILOG_FLAGS))
        if power_up is not None:
            flags.append("-DUSE_POWER_PINS")
        for parent in dict.fromkeys([str(bench.parent), *(str(Path(p).parent) for p in [*models, *closure["files"]])]):
            flags.extend(["-I" + parent] if compiled_simulator else ["-I", parent])
        if bench.suffix == ".py":
            # The RTL external tri-net wrapper has a different interface from
            # this SDF/power/timing-specific shim. Do not silently run the
            # reference against the wrong handles or change annotation scope.
            import _sim_inout_harness as inout
            try:
                if inout.requested(bench):
                    row["detail"] = "Explicit RTL tri-net harness is not supported by the gate-level SDF shim."
                    return lambda: (row, reports, commands)
            except (OSError, ValueError) as exc:
                row["detail"] = str(exc)
                return lambda: (row, reports, commands)
            from _specrtl_common import parse_rtl_ports
            _, ports = parse_rtl_ports(signal_text, top)
            if not ports or any(type(port.width) is not int or port.width < 1 for port in ports):
                row["detail"] = "The native netlist's top port dimensions are unavailable for the cocotb shim."
                return lambda: (row, reports, commands)
            driver_inputs = {port.name: port.width for port in ports if port.direction == "input"}
            try:
                chip = project / "work/flow/chip"
                record = project / native.CHIP_TOP_RECORD_REL
                if (chip / "preparation.json").is_file():
                    chip_top = json.loads((chip / "config.json").read_text())["DESIGN_NAME"]
                else:
                    chip_top = json.loads(record.read_text()).get("chip_top_module") if record.is_file() else None
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                chip_top = None
            try:
                if chip_top == top:
                    binding = native.declared_dut_binding(project, None, signal_text)
                    if binding["dut_module"] != top:
                        raise ValueError("The declared chip binding disagrees with the native configured top.")
                    driver_inputs = binding.get("input_ports", driver_inputs)
                    row["dut_binding"] = binding
            except (OSError, ValueError, KeyError) as exc:
                row["detail"] = str(exc)
                return lambda: (row, reports, commands)
            shim = work / "annotation.v"
            clock_trace = work / "flow_clocks.vcd"
            from gls_workload import interface_only
            interface = compiled_simulator and interface_only(bench, {port.name for port in ports})
            supplies = set(power_up["ground_ports"] + power_up["core_supply_ports"]
                           + power_up["io_supply_ports"]) if power_up is not None else set()
            ports = [port for port in ports if port.name not in supplies]
            wrapper = cocotb_shim_wrapper(top, ports, driver_inputs, interface,
                                          native.declared_functional_values(project))
            try:
                clocks = {}
                arrivals = {}
                if sdc and arm.owns_timing:
                    from sdc_constraints import without_reset_window
                    clocks = native.declared_sdc_clocks(Path(sdc), [Path(sdf).read_text()])
                    periods = {name: format(Decimal(str(value)) / Decimal("1e-9"), "f")
                               for name, value in clocks["clocks_s"].items()}
                    clock_settings = native.cocotb_clock_settings(bench, periods) if periods else {}
                    if len(periods) == 1 and not clock_settings:
                        delays = native.bench_input_delays("`timescale 1ns/1ps", clocks,
                            without_reset_window(Path(sdc).read_text(), project))
                        observation = {}
                        if native.bind_literal_cocotb_clock(bench, work, periods, sdc=Path(sdc),
                                                           observation=observation, arrivals=delays):
                            row["clock_driver_retimed"] = True
                            if observation:
                                row["manual_output_sample"] = observation
                        if delays and (row.get("clock_driver_retimed") or
                                       native.drives_cocotb_clock(bench, next(iter(periods)))):
                            arrivals = delays
                            wrapper = "`timescale 1ns/1ps\n" + wrapper
                            row["input_arrivals"] = arrivals
                            native.mark_cocotb_case_starts(bench, work)
                wrapper, row["input_driver_bridges"] = native.bridge_bench_inputs(
                    wrapper, top, "dut", driver_inputs, signal_text, arrivals,
                    launch_clock=next(iter(clocks["clocks_s"])) if arrivals else None)
                if power_up is not None:
                    wrapper, row["power_up"] = bind_power_up("dut", wrapper, sdf)
            except (OSError, ValueError, KeyError) as exc:
                row["detail"] = str(exc)
                return lambda: (row, reports, commands)
            makefile = work / "simulation.mk"
            sources = " ".join(shlex.quote(path).replace("$", "$$") for path in [*models, str(shim)])
            compile_flags = " ".join(shlex.quote(flag).replace("$", "$$") for flag in flags)
            module = shlex.quote(bench.stem).replace("$", "$$")
            if clocks:
                if clocks["clocks_s"]:
                    manual_clock = native.manual_cocotb_clock(bench, periods)
                    entry = work / "flow_clocked_suite.py"
                    entry.write_text("from decimal import Decimal\nfrom importlib import import_module\n"
                        f"suite = import_module({bench.stem!r})\nperiods = {periods!r}\n"
                        "clock = getattr(suite, 'CLK', None)\n"
                        "if (clock in periods and hasattr(suite, 'HALF_NS')\n"
                        "        and callable(getattr(suite, '_start_clock', None))):\n"
                        "    suite.HALF_NS = Decimal(periods[clock]) / 2\n"
                        "    print(f'COCOTB_CLOCK_NS {clock}={periods[clock]}', flush=True)\n"
                        f"elif {manual_clock!r} is not None and hasattr(suite, 'HALF_NS'):\n"
                        f"    clock = {manual_clock!r}\n"
                        "    suite.HALF_NS = float(Decimal(periods[clock]) / 2)\n"
                        "    print(f'COCOTB_CLOCK_NS {clock}={periods[clock]}', flush=True)\n"
                        "else:\n    clock = None\n"
                        "bound = {clock} if clock else set()\n"
                        f"for pin, setting in {clock_settings!r}.items():\n"
                        "    value = Decimal(periods[pin]) * Decimal('1e-9') / Decimal(setting['unit_s'])\n"
                        "    setattr(suite, setting['constant'], float(value))\n"
                        "    bound.add(pin)\n"
                        "    print(f'COCOTB_CLOCK_NS {pin}={periods[pin]}', flush=True)\n"
                        "if set(periods) != bound:\n"
                        "    print('COCOTB_CLOCK_UNBOUND: suite has no supported clock setting', flush=True)\n"
                        "globals().update({name: value for name, value in vars(suite).items()\n"
                        "                  if not name.startswith('__')})\n")
                    module = entry.stem
                    row["clock"] = clocks
                    reports.append(entry)
                    clock_ports = {port.name for port in ports if port.width == 1}
                    if set(clocks["clocks_s"]) <= clock_ports:
                        targets = ("dut" if dump_activity else ", ".join(f"dut.\\{name} " for name in (
                            [port.name for port in ports] if port_trace else clocks["clocks_s"])))
                        depth = 1 if dump_activity else 0
                        dump = ('\ninitial begin\n  $dumpfile("flow_clocks.vcd");\n'
                                f'  $dumpvars({depth}, {targets});\nend\n'
                                + ('final $display("VIBEIC_ACTIVITY_END_S=%.17g", $realtime / 1s);\n'
                                   if dump_activity else ''))
                        wrapper = wrapper.replace("\nendmodule\n", dump + "\nendmodule\n", 1)
            shim.write_text(wrapper if not arm.owns_timing else native.inject_sdf_annotation(
                wrapper, "flow_sdf_tb", "dut", str(sdf), runtime=True, probe=bool(split_checks)))
            simulator = "verilator" if compiled_simulator else "icarus"
            if compiled_simulator:
                compile_flags += " --no-timing -DUNIT_DELAY="
            makefile.write_text(f"SIM = {simulator}\nTOPLEVEL_LANG = verilog\n"
                f"VERILOG_SOURCES = {sources}\nCOCOTB_TOPLEVEL = flow_sdf_tb\n"
                f"COCOTB_TEST_MODULES = {module}\n"
                f"COMPILE_ARGS += {compile_flags}\n"
                + ("" if compiled_simulator else "SIM_ARGS += -i\n")
                + ("" if not arm.owns_timing else "COCOTB_PLUSARGS += -sdf-info "
                   + shlex.quote(f"+FLOW_SDF={sdf}").replace("$", "$$")
                   + f" +FLOW_SDF_MTM={mtm_spec}"
                   + (" " + power_up_plusarg(row) if row.get("power_up") else "") + "\n")
                + "SIM_BUILD = build\nCOCOTB_RESULTS_FILE = results.xml\n"
                f"export PYTHONPATH := {str(work).replace('$', '$$')}:{str(bench.parent).replace('$', '$$')}:$(PYTHONPATH)\n"
                "include $(shell cocotb-config --makefiles)/Makefile.sim\n"
                + ("COMPILE_ARGS := $(filter-out --public-flat-rw,$(COMPILE_ARGS))\n" if interface else ""))
            def simulate():
                binding = None
                def build_python():
                    binary = "build/Vtop" if compiled_simulator else "build/sim.vvp"
                    built = commands.run(["make", "-f", makefile, f"-j{min(4, container_cpus())}", binary], cwd=work)
                    return built, work / binary, shim
                built, binary, compiled_shim = compile_once(
                    ("python", shim.read_text(), tuple(flags), tuple(models)), build_python)
                row["compile_exit_code"] = built.returncode if built is not None else None
                if built is not None and not compiled_simulator:
                    skipped = skipped_conditioned_timing_checks((built.stdout or "") + (built.stderr or ""))
                    if skipped:
                        row["skipped_conditioned_timing_checks"] = skipped
                if split_checks and built is not None and not built.returncode:
                    issue, binding = native.sdf_split_binding(lambda argv: commands.run(argv, cwd=work),
                        sdf, mtm_spec, split_checks, vvp="vvp", binary=binary, scope_root="flow_sdf_tb.dut")
                    if issue:
                        row["annotation_issue"] = issue
                        return None, True, None, None, None, None
                makefile.write_text(makefile.read_text().replace(str(shim), str(compiled_shim)).replace(
                    "SIM_BUILD = build", "SIM_BUILD = " + str(binary.parent)))
                # On a chip whose CDC row adopted a functional (scan) mode, the same first-stage list as
                # the directed benches, on the cocotb shim's DUT scope. Other chips keep main's cocotb route.
                first_stages, first_stage_list = {}, None
                if arm.owns_timing and not compiled_simulator:
                    import gls_synchronizer_convention as first_stage
                    selection = (first_stage_selection if first_stage_selection is not None
                                 else first_stage.qualified_first_stages(project))
                    first_stages = selection if selection.get("cdc_functional_mode") else {}
                    if first_stages and first_stages["records"]:
                        first_stages = first_stage.bind(first_stages, signal_text, Path(signal_netlist), tuple(models))
                    if first_stages and first_stages["records"]:
                        first_stage_list = work / "synchroniser_first_stages.txt"
                        first_stages["names"] = first_stage.write_list(
                            first_stages["records"], "flow_sdf_tb", "dut", first_stage_list)
                        reports.append(first_stage_list)
                        include = "include $(shell cocotb-config --makefiles)/Makefile.sim\n"
                        makefile.write_text(makefile.read_text().replace(include, "COCOTB_PLUSARGS += " + shlex.quote(
                            first_stage.OPTION + str(first_stage_list)).replace("$", "$$") + "\n" + include, 1))
                results_xml = work / "results.xml"
                # This invocation must produce the report that decides the case.
                results_xml.unlink(missing_ok=True)
                completed = (commands.run(["make", "-f", makefile, f"-j{min(8, container_cpus())}",
                                           *COCOTB_FULL_SUITE_ARGS], cwd=work)
                             if built is not None and not built.returncode else built)
                if first_stages:
                    row["synchroniser_first_stage"] = first_stage.observe(
                        (completed.stdout + completed.stderr) if completed is not None else "",
                        first_stages, first_stages.get("names", []), first_stage_list)
                clock_unmeasured = (completed is not None and "COCOTB_CLOCK_UNBOUND:" in
                                    completed.stdout + completed.stderr)
                if clock_unmeasured or (row.get("clock_driver_retimed") and completed is not None):
                    row["clock_observation"] = _observe_gls_clocks(
                        clock_trace, row.get("clock", {}).get("clocks_s", {}),
                        completed.stdout + completed.stderr, work / "results.xml")
                    clock_unmeasured = not row["clock_observation"]["qualified"]
                if clock_trace.is_file():
                    import gzip
                    from ate_pattern_gen import sha256_file
                    trace_sum = sha256_file(clock_trace) if dump_activity else None
                    compressed = clock_trace.with_suffix(".vcd.gz")
                    with clock_trace.open("rb") as source, gzip.open(compressed, "wb") as destination:
                        shutil.copyfileobj(source, destination)
                    clock_trace.unlink()
                    reports.append(compressed)
                    if port_trace:
                        row["port_trace"] = {"vcd": str(compressed), "scope": "flow_sdf_tb/dut",
                                             "sdc": str(sdc) if sdc else None, "sdf": str(sdf)}
                    if dump_activity:
                        row["activity"] = {"vcd": str(compressed), "scope": "flow_sdf_tb/dut",
                                           "vcd_sha256": trace_sum,
                                           "dut_module": top, "tb": str(bench), "corner": str(corner),
                                           "sdc": str(sdc) if sdc else None}
                    if "clock_observation" in row:
                        row["clock_observation"]["trace"] = str(compressed)
                summary = parse_junit(results_xml, testcase_classname=bench.stem)
                verdict = None
                if summary and summary["tests"] > 0:
                    if summary["failures"] or summary["errors"] or not summary["skipped"]:
                        verdict = summary
                failures = verdict["failures"] + verdict["errors"] if verdict else None
                passed = verdict["passed"] if verdict else None
                total = verdict["tests"] if verdict else None
                reports.extend([shim, makefile, work / "results.xml"])
                return completed, clock_unmeasured, failures, passed, total, binding
        else:
            import arith_oracle_tb_gen as arithmetic
            tb_text = native.strip_comments(bench.read_text())
            module = native._TB_MODULE_RE.search(tb_text)
            plan = arithmetic._scenario_header(bench)
            manifest = bench.parent / "arith_oracle_manifest.json"
            sample = json.loads(manifest.read_text()) if manifest.is_file() else {}
            generated = (sample.get("topology") == "serial_parallel"
                         and project / sample.get("tb", "") == bench)
            binding = None
            input_delays = {}
            try:
                import sim_activity_dump as activity
                if activity.parameter_instances(bench.read_text(), top):
                    parameters = compile_once(("gate_parameters", top), lambda: activity.gate_parameters(
                        project, top, config, work / "gate_parameters", commands))
                    tb_text, root_parameters = compile_once(("gate_testbench", str(bench), compiled_simulator),
                        lambda: activity.prepare_gate_testbench(bench, parameters,
                            work / "gate_testbench", commands,
                            "verilator" if compiled_simulator else "iverilog", flags))
                    tb_text = native.strip_comments(tb_text)
                    from flow_config import parameter_args
                    flags.extend(parameter_args(root_parameters,
                        "verilator" if compiled_simulator else "iverilog", module[1]))
                if (module and not (plan or generated) and not native._tb_dut_instance(tb_text, top)
                        and ((project / native.CHIP_TOP_RECORD_REL).is_file()
                             or (project / "work/flow/chip/preparation.json").is_file())):
                    binding = native.declared_dut_binding(project, None, text)
                    logical_top = binding["from"]
                    logical_instance = native._tb_dut_instance(tb_text, logical_top)
                    if logical_instance:
                        if binding["dut_module"] != top:
                            raise ValueError("The declared chip binding disagrees with the native configured top.")
                        tb_text, row["dut_binding"] = native.bind_dut_module(
                            tb_text, logical_top, logical_instance, text, binding)
                if module and not (plan or generated) and not native._tb_dut_instance(tb_text, top):
                    from testbench_gen import (
                        _DELIVERED_RE, _is_authored_tb, delivered_case_oracle, emit_unit_tbs,
                    )
                    if (not _is_authored_tb(bench) and not _DELIVERED_RE.search(bench.read_text())
                            and delivered_case_oracle(project, bench.stem) is None):
                        from _specrtl_common import parse_rtl_ports
                        _, ports = parse_rtl_ports(text, top)
                        if not ports or any(type(port.width) is not int or port.width < 1 for port in ports):
                            raise ValueError("The native top port dimensions are unavailable for the case producer.")
                        surface = [(port.direction, f"[{port.width - 1}:0]" if port.width > 1 else "", port.name)
                                   for port in ports]
                        producer = {}
                        output = work / "generated_tb"
                        count = emit_unit_tbs(project, top=top, report=producer, out_dir=output,
                            scaffold=False, case_stated=True, case_ids=[bench.stem], dut_ports=surface)
                        rebound = output / (bench.stem + ".v")
                        if (count != 1 or not rebound.is_file()
                                or producer.get("known_answer_vector_unbound")):
                            raise ValueError("The native chip-port case producer could not ground the declared case: "
                                             + json.dumps(producer))
                        tb_text = native.strip_comments(rebound.read_text())
                        module = native._TB_MODULE_RE.search(tb_text)
                        row["generated_testbench"] = str(rebound)
                        reports.append(rebound)
                # Only timing owners consume STA-bound observation/chip views;
                # functional arms replay the original suite on the routed core.
                if module and (plan or generated) and arm.owns_timing:
                    from _specrtl_common import parse_rtl_ports
                    _, ports = parse_rtl_ports(text, top)
                    inout_ports = {port.name for port in ports if port.direction == "inout"}
                    if not sdc:
                        raise ValueError("The generated arithmetic bench needs the native timing SDC.")
                    if plan:
                        spec = plan["spec"]
                    else:
                        from professional_tb_gen import _detect_ic_class
                        spec, why = arithmetic.extract_serial_arith_spec(project, _detect_ic_class(project))
                        if spec is None:
                            raise ValueError(why)
                    logical_top = spec["top"]
                    chip_binding = ((project / native.CHIP_TOP_RECORD_REL).is_file()
                                    or (project / "work/flow/chip/preparation.json").is_file())
                    binding = (native.declared_dut_binding(project, logical_top, text) if chip_binding
                               else {"dut_module": top, "rebound": top != logical_top, "port_map": {}})
                    clocks = native.declared_sdc_clocks(Path(sdc), [Path(sdf).read_text()])
                    clock = binding["port_map"].get(spec["clk"], spec["clk"]) if binding.get("port_map") else spec["clk"]
                    period = clocks["clocks_s"][clock] / 1e-9
                    from sdc_constraints import without_reset_window
                    folder = Path(sdf).parent.parent
                    if plan and chip_binding and binding["rebound"]:
                        _, observation = native._bound_arithmetic_case(project,
                            {"path": bench, "text": tb_text, "module": module[1]}, logical_top,
                            binding, closure["files"], netlist=Path(netlist), sdc=Path(sdc),
                            sdfs=native_sdfs, sta_step_dir=folder, existing_plan=plan,
                            header_producer="synthesis")
                        plan["observation"] = observation
                    else:
                        timed_plan = plan or {"spec": spec, "observation": {"clock_period_ns": period}}
                        deadline = native._postlayout_output_deadline(project, timed_plan, binding,
                            Path(netlist), Path(sdc), native_sdfs, sta_step_dir=folder)
                        observation = {**timed_plan["observation"], "top": top,
                            "sample_offset_ns": deadline["sample_offset_ns"], "postlayout_deadline": deadline,
                            "input_delays_ns": {name: float(value) for name, value in
                                native.bench_input_delays('`timescale 1ns/1ps', clocks,
                                    without_reset_window(Path(sdc).read_text(), project)).items()}}
                        if plan:
                            plan["observation"] = observation
                            if plan.get("reset_observation") and top != logical_top:
                                sources = [Path(p) if Path(p).is_absolute() else project / p
                                           for p in config.get("VERILOG_FILES") or []]
                                cores = [name for source in sources
                                         for name, (master, _) in native._instances(
                                             native.strip_comments(source.read_text())).items()
                                         if master == logical_top]
                                if len(cores) != 1:
                                    raise ValueError("The arithmetic reset observer needs the declared core instance.")
                                observation["reset_state_targets"] = arithmetic.mapped_reset_state_targets(
                                    plan, text, cores[0])
                    port_map = binding.get("port_map") or {}
                    spec = json.loads(json.dumps(spec))
                    if plan and chip_binding:
                        inout_ports = {logical for logical, physical in port_map.items()
                                       if physical in inout_ports}
                    else:
                        for key in ("parallel", "serial_in", "serial_out", "clk", "rst"):
                            spec[key] = port_map.get(spec[key], spec[key])
                        for port in spec["ports"]:
                            port["name"] = port_map.get(port["name"], port["name"])
                    if plan:
                        plan["spec"] = spec
                        tb_text = arithmetic.emit_arithmetic_scenario_module(module[1], plan,
                            dut_module=logical_top if chip_binding else top, inout_ports=inout_ports)
                    else:
                        tb_text = arithmetic.emit_serial_oracle_module(module[1], spec,
                            arithmetic.select_operand_pairs(spec, "mixed"), dut_module=top,
                            clock_period_ns=period, sample_offset_ns=observation["sample_offset_ns"],
                            inout_ports=inout_ports)
                    if plan and chip_binding:
                        tb_text, row["dut_binding"] = native.bind_dut_module(
                            tb_text, logical_top, 'dut', text, binding)
                    row["observation"] = observation
                if (module and plan and not arm.owns_timing
                        and ((project / native.CHIP_TOP_RECORD_REL).is_file()
                             or (project / "work/flow/chip/preparation.json").is_file())):
                    logical_top = plan["spec"]["top"]
                    if logical_top != top:
                        binding = native.declared_dut_binding(project, logical_top, text)
                        tb_text = arithmetic.emit_arithmetic_scenario_module(
                            module[1], plan, dut_module=logical_top)
                        tb_text, row["dut_binding"] = native.bind_dut_module(
                            tb_text, logical_top, 'dut', text, binding)
                tb_text, memory_files = native.bind_memory_files(
                    tb_text, Path(row.get("generated_testbench", bench)))
                if memory_files:
                    row["memory_files"] = memory_files
                instance = native._tb_dut_instance(tb_text, top)
                if instance:
                    values = native.declared_functional_values(project)
                    if values:
                        tb_text = native.connect_missing_functional_inputs(
                            tb_text, top, instance, signal_text, values)
                    tb_text, row["undriven_input_connections"] = native.connect_undriven_inputs(
                        tb_text, top, instance, signal_text)
                if instance and (plan or generated):
                    tb_text, row["unobserved_output_connections"] = native.connect_unobserved_outputs(
                        tb_text, top, instance, signal_text)
                if sdc and instance and not (plan or generated) and arm.owns_timing:
                    clocks = native.declared_sdc_clocks(Path(sdc), [Path(sdf).read_text()])
                    if str(bench) == tool.get("pad_path_testbench"):
                        row["clock"] = {**clocks, "drive": "directed pad-path values, one SDC period per observation"}
                    else:
                        try:
                            tb_text, row["clock"] = native.bind_bench_clock(tb_text, instance, clocks)
                        except ValueError as exc:
                            if not str(exc).startswith("BENCH_CLOCK_NOT_BOUND:"):
                                raise
                            row["clock"] = {**clocks, "drive": "native DUT-port period observation"}
                            clock_trace = work / "flow_clocks.vcd"
                        from sdc_constraints import without_reset_window
                        sdc_text = without_reset_window(Path(sdc).read_text(), project)
                        input_delays = native.bench_input_delays(tb_text, clocks, sdc_text)
                        row["input_arrivals"] = input_delays
                        from cpu_datapath_program import bind_gls_reset_launch
                        tb_text, row["reset_launch"] = bind_gls_reset_launch(
                            tb_text, bench.read_text(), input_delays)
                        from reset_invariant_oracle_tb_gen import bind_gls_retention_startup
                        tb_text, row["retention_startup"] = bind_gls_retention_startup(
                            tb_text, bench.read_text(), row["clock"], input_delays, sdc_text)
                        from cpu_boot_latency_oracle_tb_gen import bind_gls_boot_reset
                        tb_text, boot_reset = bind_gls_boot_reset(
                            tb_text, bench.read_text(), row["clock"], instance,
                            input_delays, sdc_text)
                        if boot_reset:
                            row["boot_reset"] = boot_reset
                        tb_text, row["output_samples"] = native.bind_bench_output_samples(
                            tb_text, instance, clocks, sdc_text,
                            producer_text=bench.read_text(), port_ranges=load_port_ranges)
                bound_to_chip = row.get("dut_binding") or {}
                if instance and not (plan or generated) and not arm.owns_timing and bound_to_chip.get("rebound"):
                    # A compiled simulator's replay of a routed chip: its input pads are inout ports, which
                    # take a net (IEEE 1800), not the bench's variable. The timing arm bridges the same way.
                    from _specrtl_common import parse_rtl_ports
                    _, ports = parse_rtl_ports(signal_text, top)
                    declared_inputs = native.declared_dut_binding(project, bound_to_chip["from"], text).get("input_ports") or {}
                    pad_inputs = {port.name: port.width for port in ports
                                  if port.direction == "inout" and port.name in declared_inputs}
                    tb_text, row["input_driver_bridges"] = native.bridge_bench_inputs(
                        tb_text, top, instance, pad_inputs, signal_text)
                if instance and not (plan or generated) and arm.owns_timing:
                    from _specrtl_common import parse_rtl_ports
                    _, ports = parse_rtl_ports(signal_text, top)
                    driver_inputs = (binding["input_ports"] if binding and binding.get("input_ports") else
                        {port.name: port.width for port in ports
                         if port.direction == "input" and port.name in input_delays})
                    bound_clocks = (row.get("clock") or {}).get("clocks") or []
                    waits = any(sample.get("bench_default") not in (None, "negedge") for sample in (row.get("output_samples") or {}).values()
                                if isinstance(sample, dict))
                    tb_text, row["input_driver_bridges"] = native.bridge_bench_inputs(
                        tb_text, top, instance, driver_inputs, signal_text, input_delays,
                        sampled_clock=(bound_clocks[0]["signal"], f'{2 * float(bound_clocks[0]["bench_half_period"]):.9g}')
                        if waits and len(bound_clocks) == 1 else None)
                    tb_text, row["unobserved_output_connections"] = native.connect_unobserved_outputs(
                        tb_text, top, instance, signal_text)
                    if clock_trace and not set(clocks["clocks_s"]) <= {
                            port.name for port in ports if port.width == 1}:
                        raise ValueError("BENCH_CLOCK_NOT_BOUND: native SDC clock ports are not scalar DUT ports.")
            except (OSError, ValueError, KeyError) as exc:
                row["detail"] = str(exc)
                return lambda: (row, reports, commands)
            if not module or not instance:
                row["detail"] = "The testbench does not instantiate the native netlist top."
                return lambda: (row, reports, commands)
            if power_up is not None:
                try:
                    tb_text, row["power_up"] = bind_power_up(instance, tb_text, sdf)
                except (OSError, ValueError) as exc:
                    row["detail"] = str(exc)
                    return lambda: (row, reports, commands)
            injected = work / "annotated_tb.v"
            deck_text = tb_text  # the case as compiled, before the observation-only dump probe
            taken = []
            observe_clock_trace = bool(clock_trace)
            if dump_activity or port_trace:
                clock_trace = work / "flow_clocks.vcd"
            if clock_trace:
                if port_trace:
                    from _specrtl_common import parse_rtl_ports
                    traced = [port.name for port in parse_rtl_ports(signal_text, top)[1]]
                targets = (instance if dump_activity else
                           ", ".join(f"{instance}.\\{port} " for port in (traced if port_trace else clocks["clocks_s"])))
                depth = 1 if dump_activity else 0
                probe = ('\ninitial begin\n  $dumpfile("flow_clocks.vcd");\n'
                         f'  $dumpvars({depth}, {targets});\nend\n'
                         + ('final $display("VIBEIC_ACTIVITY_END_S=%.17g", $realtime / 1s);\n'
                            if dump_activity or observe_clock_trace else ''))
                header = r"(?m)^(\s*module\s+" + re.escape(module[1]) + r"\b[^;]*;)"
                tb_text = re.sub(header, lambda match: match[0] + probe, tb_text, count=1)
            injected.write_text(tb_text if not arm.owns_timing else native.inject_sdf_annotation(
                tb_text, module[1], instance, str(sdf), runtime=True, probe=bool(split_checks)))
            def simulate():
                binding = None
                def build_hdl():
                    from flow_native_adapters import simulation_sources
                    sources, include_dirs = simulation_sources(
                        project, list(map(Path, models)), top, [injected])
                    model_paths = {Path(path).resolve() for path in models}
                    support = [path for path in sources if path not in model_paths]
                    row["testbench_support"] = list(map(str, support))
                    compile_flags = [*flags]
                    for parent in include_dirs:
                        compile_flags.extend(["-I" + str(parent)] if compiled_simulator
                                             else ["-I", str(parent)])
                    if compiled_simulator:
                        binary = work / "build/sim_gls"
                        built = commands.run(["verilator", "--binary", "--timing", "-j", str(min(4, container_cpus())),
                            *compile_flags, "-DUNIT_DELAY=", "--Mdir", work / "build", "-o", "sim_gls",
                            "--top-module", module[1], *sources, injected], cwd=work)
                    else:
                        binary = work / "sim.vvp"
                        bench_source = injected
                        if support:
                            lowered = commands.run(["sv2v", "--exclude=SeverityTask", *["-I" + str(path) for path in include_dirs],
                                                    *support, injected], cwd=work)
                            if lowered is None or lowered.returncode:
                                return lowered, binary
                            bench_source = work / "bench_support.v"
                            timescale = native._TB_TIMESCALE_RE.search(injected.read_text())
                            bench_source.write_text((timescale[0] + "\n" if timescale else "")
                                                    + lowered.stdout)
                            reports.append(bench_source)
                        built = commands.run(["iverilog", *compile_flags, "-M", work / "iverilog.deps",
                                              "-s", module[1], "-o", binary, bench_source, *models], cwd=work)
                    return built, binary
                built, binary = compile_once(
                    ("hdl", injected.read_text(), tuple(flags), tuple(models)), build_hdl)
                row["compile_exit_code"] = built.returncode if built is not None else None
                if built is not None and not compiled_simulator:
                    skipped = skipped_conditioned_timing_checks((built.stdout or "") + (built.stderr or ""))
                    if skipped:
                        row["skipped_conditioned_timing_checks"] = skipped
                reports.append(injected)
                if split_checks and built is not None and not built.returncode:
                    issue, binding = native.sdf_split_binding(lambda argv: commands.run(argv, cwd=work),
                        sdf, mtm_spec, split_checks, vvp="vvp", binary=binary, scope_root=f"{module[1]}.{instance}")
                    if issue:
                        row["annotation_issue"] = issue
                        return None, True, None, None, None, None
                invocation = ([binary] if compiled_simulator else ["vvp", binary, "-sdf-info", f"+FLOW_SDF={sdf}",
                                                           f"+FLOW_SDF_MTM={mtm_spec}"])
                if row.get("power_up") and not compiled_simulator:
                    invocation.append(power_up_plusarg(row))
                first_stages, first_stage_list = {}, None
                if arm.owns_timing and not compiled_simulator and instance:
                    import gls_synchronizer_convention as first_stage
                    first_stages = (first_stage_selection if first_stage_selection is not None
                                    else first_stage.qualified_first_stages(project))
                    if first_stages["records"]:
                        first_stages = first_stage.bind(first_stages, signal_text, Path(signal_netlist), tuple(models))
                    if first_stages["records"]:
                        first_stage_list = work / "synchroniser_first_stages.txt"
                        first_stages["names"] = first_stage.write_list(
                            first_stages["records"], module[1], instance, first_stage_list)
                        reports.append(first_stage_list)
                        invocation.append(first_stage.OPTION + str(first_stage_list))
                if arm.owns_timing and not compiled_simulator and built is not None and not built.returncode:
                    owner = Path(binary).parent
                    support = owner / "bench_support.v"
                    current, why = case_reuse.case_inputs(
                        directory=directory, cwd=work, injected=owner / "annotated_tb.v",
                        bench_text=native.inject_sdf_annotation(deck_text, module[1], instance, str(sdf),
                                                                runtime=True, probe=bool(split_checks)),
                        deps=owner / "iverilog.deps",
                        sources=[support if support.is_file() else owner / "annotated_tb.v", *models],
                        flags=flags, invocation=invocation, sdf=sdf,
                        lists=[first_stage_list] if first_stage_list else [],
                        tools=("iverilog", "vvp", *(("sv2v",) if support.is_file() else ())))
                    row["case_inputs"] = current
                    if why:
                        row["case_inputs_unavailable"] = why
                    if reuse_from:
                        reused, why = (case_reuse.reused_case(published, corner, bench, current, step=reuse_from)
                                       if current else (None, why))
                        if reused is not None:
                            reused["compile_exit_code"] = row["compile_exit_code"]
                            taken.append(reused)
                            return None, True, None, None, None, None
                        row["case_reuse"] = {"from": reuse_from, "reused": False, "reason": why}
                if clock_trace is not None:
                    # This case directory may be reused after an interrupted run.
                    clock_trace.unlink(missing_ok=True)
                completed = (commands.run(invocation, cwd=work)
                             if built is not None and not built.returncode else built)
                transcript = completed.stdout + completed.stderr if completed is not None else ""
                if first_stages:
                    row["synchroniser_first_stage"] = first_stage.observe(
                        transcript, first_stages, first_stages.get("names", []), first_stage_list)
                verdict = native.parse_l10_case_stdout(transcript)
                passed, total = verdict["passed"], verdict["total"]
                failures = total - passed if verdict["verdict"] else None
                if split_checks and total == passed == 0:
                    failures = None
                unmeasured = False
                if clock_trace:
                    if observe_clock_trace:
                        row["clock_observation"] = _observe_gls_clocks(
                            clock_trace, clocks["clocks_s"], transcript, scope=f"{module[1]}/{instance}")
                        unmeasured = not row["clock_observation"]["qualified"]
                    if clock_trace.is_file():
                        import gzip
                        from ate_pattern_gen import sha256_file
                        trace_sum = sha256_file(clock_trace) if dump_activity else None
                        compressed = clock_trace.with_suffix(".vcd.gz")
                        with clock_trace.open("rb") as source, gzip.open(compressed, "wb") as destination:
                            shutil.copyfileobj(source, destination)
                        clock_trace.unlink()
                        reports.append(compressed)
                        if port_trace:
                            row["port_trace"] = {"vcd": str(compressed), "scope": f"{module[1]}/{instance}",
                                                 "sdc": str(sdc) if sdc else None, "sdf": str(sdf)}
                        if dump_activity:
                            row["activity"] = {"vcd": str(compressed), "scope": f"{module[1]}/{instance}",
                                               "vcd_sha256": trace_sum,
                                               "dut_module": top, "tb": str(bench), "corner": str(corner),
                                               "sdc": str(sdc) if sdc else None}
                        if observe_clock_trace:
                            row["clock_observation"]["trace"] = str(compressed)
                return completed, unmeasured, failures, passed, total, binding
        def execute_case():
            completed, clock_unmeasured, failures, passed, total, binding = simulate()
            if bench.suffix != ".py" and taken:
                # Compiled here, not simulated here: the row carries the earlier step's verdict.
                taken[0]["commands"] = [{"tool": Path(record["command"][0]).name,
                                         "seconds": round(record["seconds"], 3)} for record in commands.records]
                return taken[0], reports, commands
            if completed is None:
                row["detail"] = row.get("annotation_issue") or (
                    "A native GLS compiler, SystemVerilog converter or simulator executable is unavailable.")
                return row, reports, commands
            transcript = completed.stdout + completed.stderr
            severity_errors = len(native._FATAL_LINE_RE.findall(transcript))
            if severity_errors:
                failures = max(failures or 0, severity_errors)
            applied = len(native._SDF_APPLIED_RE.findall(transcript))
            nonzero = native.sdf_nonzero_delays(transcript)
            errors = len(native._SDF_ERROR_RE.findall(transcript))
            convention = row.get("synchroniser_first_stage") or {}
            violations = 0
            if arm.owns_timing and enforce_timing_coverage:
                from gls_synchronizer_convention import VIOLATION_PREFIX
                violations = transcript.count(VIOLATION_PREFIX) - convention.get("first_stage_violations", 0)
                row["unexcused_timing_violations"] = violations
            native.record_split_timing_violations(row, transcript, mtm_spec, split_checks)
            skipped = (row.get("skipped_conditioned_timing_checks") or {}).get("warnings", 0)
            annotation_issue = (native.sdf_split_annotation_issue(sdf, mtm_spec, transcript, split_checks, binding, skipped=skipped, row=row)
                                if split_checks else "")
            status = ("FAIL" if completed.returncode or errors or failures or violations else
                      "PASS" if (nonzero or not arm.owns_timing) and failures == 0
                      and not clock_unmeasured and not annotation_issue else "NOT_MEASURED")
            detail = ("Icarus reported no applied SDF delay records. " if not applied and arm.owns_timing else
                      "Icarus applied only zero SDF delays (a zero-delay simulation). "
                      if not nonzero and arm.owns_timing else "")
            if annotation_issue:
                detail += annotation_issue + " "
            if clock_unmeasured:
                detail += ("The Python suite has no supported setting for every native SDC clock. "
                           if bench.suffix == ".py" else
                           "The HDL suite has no measured binding for every native SDC clock. ")
            if "clock_observation" in row:
                detail += row["clock_observation"]["detail"] + " "
            if failures is None:
                detail += "No native self-check or complete JUnit functional verdict was produced. "
            if violations:
                detail += f"Icarus reported {violations} unexcused timing violation(s). "
            if convention.get("applied"):
                detail += (f"Convention {convention['label']} ({convention['convention']}) applied: D-pin "
                           f"$setup/$hold notifiers off on {convention['instances_applied']} CDC-qualified "
                           f"first-stage synchroniser flop(s) ({convention['first_stage_violations']} "
                           "timing-check violation(s) observed there). ")
            timing = "Compiled functional replay; SDF is checked by the separate Icarus arm."
            if arm.owns_timing:
                row["delay_and_functional_replay"] = status
                if completed.returncode and row.get("compile_exit_code"):
                    row["delay_and_functional_replay"] = "NOT_MEASURED"
                skipped = (row.get("skipped_conditioned_timing_checks") or {}).get("warnings", 0)
                timing_required = required_timing_checks[corner]
                coverage = gls_dynamic_timing(transcript, skipped, required=timing_required,
                                              compile_failed=bool(row.get("compile_exit_code")))
                if reason := coverage.get("reason"):
                    row["reason"] = reason
                    if status == "PASS" and enforce_timing_coverage and (
                        reason == "gls_timing_checks_skipped"
                        or (coverage["built"] and coverage["executed"] == 0)
                        or (replay_metric == "final_pattern_good_machine_errors" and timing_required)
                    ):
                        status = "NOT_MEASURED"
                row["dynamic_timing_checks"] = coverage
                row.setdefault("synchroniser_first_stage", {"applied": False})
                timing = (f"Icarus reported {coverage['annotated_limits']} annotated timing-check limit(s), "
                          f"{coverage['skipped']} skipped check(s), "
                          f"{coverage['unmatched_sdf_checks']} unmatched SDF check(s), and "
                          f"{coverage['disabled_without_sdf_limit']} check(s) disabled without SDF limits. "
                          f"Dynamic timing: {coverage['status']} "
                          f"(built={coverage['built']}, executed={coverage['executed']}, "
                          f"retained={coverage['retained_declared_limits']}). "
                          + (coverage.get("reason") or ""))
            row.update(ran=True, exit_code=completed.returncode, status=status, tests=total,
                       passed=passed, failures=failures, detail=detail + timing)
            if activity := row.get("activity"):
                from sim_activity_dump import MANIFEST, write_json, vcd_scopes, completion_record
                activity["status"] = status
                activity["scope_verified"] = activity["scope"] in vcd_scopes(Path(activity["vcd"]))
                activity.update(completion_record(transcript, work / 'results.xml'))
                if not activity["scope_verified"]:
                    activity.update(status="NOT_MEASURED", reason="The GLS dump has no declared DUT scope.")
                manifest = work / MANIFEST
                write_json(manifest, activity)
                reports.append(manifest)
            if not arm.owns_timing:
                row["simulation_mode"] = "zero_delay"
            else:
                row.update(sdf_delays_applied=applied, sdf_nonzero_delays_applied=nonzero, sdf_errors=errors)
                if unsolved := native.negative_sum_limits(transcript):
                    row["sdf_negative_sum_limits_evaluated_as_zero"] = unsolved
            row["commands"] = [{"tool": Path(record["command"][0]).name,
                                "seconds": round(record["seconds"], 3)}
                               for record in commands.records]
            return row, reports, commands
        return execute_case
    cases = list(enumerate((corner, sdf, bench) for corner, sdf in sdfs.items() for bench in benches))
    stop_on_failure = tool.get("stop_on_failure", False)
    probe = next((bench for bench in benches if bench.suffix != ".py"), None)
    first = [case for case in cases if case[1][2] == probe] if stop_on_failure and probe else []
    batches = [first, [case for case in cases if case not in first]] if first else [cases]
    failed = False
    for batch in batches:
        if not batch:
            continue
        if failed:
            rows.extend({"corner": corner, "testbench": str(bench), "status": "NOT_MEASURED",
                         "ran": False, "exit_code": None,
                         "detail": "Not launched after a completed native GLS failure; suite coverage is incomplete."}
                        for _, (corner, _, bench) in batch)
            continue
        tasks = [prepare_case(corner, sdf, bench, index) for index, (corner, sdf, bench) in batch]
        # An Icarus case is one single-threaded process, so the cases take the whole container grant.
        with ThreadPoolExecutor(max_workers=min(container_cpus(thread_budget=compiled_simulator), len(tasks))) as pool:
            for row, case_reports, case_commands in pool.map(lambda task: task(), tasks):
                rows.append(row)
                reports.extend(case_reports)
                commands.records.extend(case_commands.records)
                commands.seconds += case_commands.seconds
        failed = stop_on_failure and any(row["status"] == "FAIL" for row in rows)
    order = {(corner, str(bench)): index for index, (corner, _, bench) in cases}
    rows.sort(key=lambda row: order[(row["corner"], row["testbench"])])
    incomplete = any(not row["ran"] and not row.get("reused_from") for row in rows)
    summary = directory / "gls.json"
    summary.write_text(json.dumps({"runs": rows, "cell_models": closure,
        **({"zero_delay_models": zero_delay_models} if zero_delay_models else {}),
        "macro_instances_simulated_from_their_own_netlist": macro_instances,
        "physical_only_types_omitted": physical,
        "sdf_cell_coverage": sdf_cell_coverage,
        "selected_corners": selected, "unmeasured_corners": unmeasured,
        "discovery_left_out": list(map(str, left_out)),
        "suite_fully_launched": not incomplete, "stop_on_failure": stop_on_failure,
        "corner_selection": "explicit tool selection" if requested is not None else "direct owner single-SDF default"},
        indent=2) + "\n")
    metrics = {"sdf_delays_applied": sum(row.get("sdf_delays_applied", 0) for row in rows),
               "sdf_annotation_errors": sum(row.get("sdf_errors", 0) for row in rows)} if (
                   any(row["ran"] or row.get("reused_from") for row in rows) and arm.owns_timing) else {}
    if rows and (any(row["status"] == "FAIL" for row in rows)
                 or all(row["status"] == "PASS" for row in rows)):
        failures = sum((row.get("failures") or 0) + row.get("sdf_errors", 0)
                       + row.get("unexcused_timing_violations", 0)
                       + int(bool(row["exit_code"]) and not row.get("failures")) for row in rows)
        metrics.update(dict.fromkeys({"gls_failures", "final_gls_function_timing_errors",
                                     tool.get("metric", "gls_failures")}, failures))
    result = commands.result(metrics, [*reports, summary],
        f"Selected GLS corners: {selected}; other native SDF corners unmeasured: {unmeasured}. "
        "Signal simulation retains the original netlist cell instances. "
        + ("Observed failure counts cover completed runs only; remaining suite coverage is NOT_MEASURED. "
         if incomplete else "The full existing suite is replayed. ")
        + "No timing annotation means NOT_MEASURED."
        + _skipped_timing_check_note(rows)
        + (" Dynamic timing is NOT_MEASURED: gls_timing_checks_skipped."
           if any(row.get("reason") == "gls_timing_checks_skipped" for row in rows) else ""))
    result["native_steps"] = [{"name": "Verilator.GLS" if compiled_simulator else "Icarus.GLS", **row} for row in rows]
    taken_rows = [row for row in rows if row.get("reused_from")]
    if taken_rows:
        result["detail"] += (f" {len(taken_rows)} case(s) not simulated here: each takes the native result of "
                             f"{reuse_from} because every case input is identical (row field reused_from); "
                             f"{sum(1 for row in rows if row['ran'])} case(s) simulated.")
    if not compiled_simulator:
        import gls_synchronizer_convention as first_stage
        relieved, disclosed = first_stage.row_disclosure(rows)
        result["metrics"].update(relieved)
        result["detail"] = disclosed + result["detail"]
        clamped, clamped_detail = native.clamped_limit_disclosure(rows)
        result["metrics"].update(clamped)
        result["detail"] += clamped_detail
    if compiled_simulator:
        result["detail"] = "Full existing functional suite on the compiled native netlist; no SDF timing verdict."
    if power_up is not None and not compiled_simulator:
        timed = [row["power_up"] for row in rows if row.get("power_up")]
        from pad_ring_power_up import bench_start_detail, citation
        result["power_up_detail"] = (f"Power-up phase ({power_up['convention']}): powered netlist; "
            f"ground {power_up['ground_ports']} and core supply {power_up['core_supply_ports']} from 0 ns, IO supply "
            f"{power_up['io_supply_ports']} from {sorted({r['io_supply_rise_ns'] for r in timed})} ns "
            f"(model hold {power_up_hold[0]} ns at {power_up_hold[1]} plus the largest SDF delay into "
            f"{len(power_up['pads'])} pads' ENABLE_VDDIO); pads are X until the IO supply is valid. "
            + bench_start_detail(timed)
            + (f"{sum(supply_only_left_out.values())} instances whose cell model has only supply ports "
               f"{supply_only_left_out} are not simulated. " if supply_only_left_out else "")
            + citation(power_up) + " ")
        result["detail"] = result["power_up_detail"] + result["detail"]
        result["metrics"]["power_up_supply_tied_enable_pads"] = len(power_up["pads"])
        result["metrics"]["power_up_supply_only_instances_not_simulated"] = sum(supply_only_left_out.values())
    result["detail"] += left_out_detail(left_out)
    return result
