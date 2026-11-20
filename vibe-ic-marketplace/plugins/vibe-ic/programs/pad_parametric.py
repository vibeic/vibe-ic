"""Pad parametric tests at the chip pins, graded on the PDK pad cells' own DC behaviour.

A pad configuration pin tied by the design (pull-up, pull-down, ...) stuck at the
opposite value is a real defect no digital pattern sees. Each pad cell type and
tie pattern is simulated with ngspice from the PDK's own SPICE netlist and
models, fault-free and with one pin at the opposite value, at the PDK's
characterization corners, under the conditions of the PDK's electrical
characteristics table. A fault is credited to a measurement only when the
faulted value is outside the PDK limit at every corner and the fault-free value
is inside it at every corner, and only when the production STIL, read back
natively, carries that measurement for that pin with that limit.
"""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
import re
import shlex
import subprocess
import _progress_run as _pr  # no clock on tool work (vibe-ic#2051)
DATA = Path(__file__).resolve().parent.parent / "data/pdk_io_electrical"


def libraries():
    return [json.loads(path.read_text()) for path in sorted(DATA.glob("*.json"))]


def cell_data(cell):
    for library in libraries():
        if cell in library["cells"]:
            return library
    return None


def _plain(name):
    name = str(name).strip()
    return name[1:].strip() if name.startswith("\\") else name


def chip_pads(netlist_text, config):
    """Pad instances the PDK data describes, with each control pin's tie value and tie driver."""
    import sdf_gate_sim as native

    ties = {}
    for key, value in (("SYNTH_TIEHI_CELL", 1), ("SYNTH_TIELO_CELL", 0)):
        master, _, pin = str(config.get(key) or "").partition("/")
        if master and pin:
            ties[master] = (pin, value)
    instances = []
    for statement in native._INSTANCE_STMT_RE.finditer(netlist_text):
        if statement[1] in ("module", "input", "output", "inout", "wire", "assign", "reg"):
            continue
        pins = {pin.lstrip("\\"): net.strip() for pin, net in native._CONN_RE.findall(statement[3])}
        instances.append((_plain(statement[2]), statement[1], pins))
    tied, loads = {}, {}
    for name, master, pins in instances:
        if master in ties and ties[master][0] in pins:
            tied[pins[ties[master][0]]] = (name, ties[master][0], ties[master][1])
        for net in pins.values():
            loads[net] = loads.get(net, 0) + 1
    pads = []
    for name, master, pins in instances:
        library = cell_data(master)
        if library is None:
            continue  # reported by untested_pads()
        spec = library["cells"][master]
        fixed = set(spec["supplies"]) | {"PAD", "Y", spec.get("data_input")}
        controls = {}
        for pin, net in pins.items():
            if pin not in fixed and net in tied:
                tie_instance, tie_pin, value = tied[net]
                controls[pin] = {"value": value, "tie": f"{tie_instance}.{tie_pin}",
                                 "tie_loads": loads[net] - 1}
        if "PAD" in pins:
            pads.append({"instance": name, "cell": master, "port": _plain(pins["PAD"]), "controls": controls})
    return pads


def _liberty_pad_cells(config):
    """Liberty pad cells of the configured pad libraries: {cell: pins marked is_pad}."""
    cells = {}
    for paths in (config.get("PAD_LIBS") or {}).values():
        for path in (paths if isinstance(paths, list) else [paths]):
            text = Path(str(path)).read_text(errors="replace")
            for block in re.split(r"(?m)^\s*cell\s*\(", text)[1:]:
                name = re.match(r'\s*"?([^")\s]+)', block)
                body = block
                if name and re.search(r"pad_cell\s*:\s*true", body):
                    pins = re.findall(r'pin\s*\(\s*"?(\w+)"?\s*\)\s*\{[^{}]*?is_pad\s*:\s*true', body)
                    cells.setdefault(name[1], set()).update(pins)
        if cells:
            break  # one corner's libraries name every pad cell
    return cells


def untested_pads(netlist_text, config):
    """Signal pad instances (Liberty pad cells with a connected, non-supply is_pad pin) that the
    PDK parametric data does not describe: {cell: instance count}. They get no parametric test."""
    import sdf_gate_sim as native

    liberty = _liberty_pad_cells(config)
    supplies = {str(name) for key in ("VDD_NETS", "GND_NETS") for name in (config.get(key) or [])}
    counts = {}
    for statement in native._INSTANCE_STMT_RE.finditer(netlist_text):
        master = statement[1]
        if master not in liberty or cell_data(master) is not None:
            continue
        pins = {pin.lstrip("\\"): net.strip() for pin, net in native._CONN_RE.findall(statement[3])}
        if any(pin in liberty[master] and _plain(net) not in supplies for pin, net in pins.items()):
            counts[master] = counts.get(master, 0) + 1
    return dict(sorted(counts.items()))


def _statement(port, kind, library, cell):
    tokens = [token.replace("{rated}", f"{(Decimal(str(library['cells'][cell].get('rated_current', 0))) * 1000).normalize():f}mA")
              for token in library["measurements"][kind]["statement"]]
    return " ".join(json.dumps(token) for token in (port, kind, *tokens))


def measurement_plan(pads):
    """One parametric measurement per pad pin and PDK measurement kind."""
    plan = []
    for pad in pads:
        library = cell_data(pad["cell"])
        for kind in library["cells"][pad["cell"]]["measurements"]:
            spec = library["measurements"][kind]
            item = {"pin": pad["port"], "kind": kind, "statement": _statement(pad["port"], kind, library, pad["cell"])}
            if spec["measure"] == "pad_current":
                item["level"] = 0 if spec["pad_force_voltage"] == "0" else 1
            else:
                item["drive"] = spec["drive"]
            plan.append(item)
    return plan


def _subckt(pdk, library, cell):
    for path in sorted((pdk / "libs.ref" / library / "spice").glob("*.spice")):
        match = re.search(r"(?ims)^\.subckt\s+" + re.escape(cell) + r"\b.*?^\.ends\b[^\n]*", path.read_text(errors="replace"))
        if match:
            return path, match.group(0)
    raise ValueError(f"The PDK has no SPICE subcircuit for {cell}")


def reaches(subckt_text, pin):
    """Cell outputs (PAD, Y) a control pin reaches through gates, channels and resistors."""
    text = re.sub(r"\n\+", " ", subckt_text)
    devices = []
    for line in text.splitlines()[1:]:
        words = line.split()
        if not words or words[0][0] in "*.":
            continue
        kind = words[0][0].upper()
        if kind in "MX" and len(words) > 5 and any("fet" in word for word in words[1:6]):
            devices.append(("M", words[1:5]))
        elif kind == "R" and len(words) > 2:
            devices.append(("R", words[1:3]))
    header = text.splitlines()[0].split()[2:]
    rails = {name for name in header if name.upper() in ("DVDD", "DVSS", "VDD", "VSS")}
    seen, frontier = {pin}, [pin]
    while frontier:
        node = frontier.pop()
        for kind, nodes in devices:
            nxt = []
            if kind == "M" and nodes[1] == node:
                nxt = [nodes[0], nodes[2]]
            elif kind == "R" and node in nodes:
                nxt = [nodes[1] if nodes[0] == node else nodes[0]]
            for other in nxt:
                if other not in rails and other not in seen:
                    seen.add(other)
                    frontier.append(other)
    return sorted(seen & {"PAD", "Y"})


def _run(directory, name, deck, probes):
    path = directory / (name + ".cir")
    control = ".control\nop\n" + "".join(f'echo "VAL {p} $&{e}"\n' for p, e in probes.items()) + "quit\n.endc\n.end\n"
    path.write_text(deck + control)
    process = _pr.run(["ngspice", "-b", str(path)], capture_output=True, text=True)
    log = process.stdout + process.stderr
    (directory / (name + ".log")).write_text(log)
    values = {m[1]: float(m[2]) for m in re.finditer(r"VAL (\S+) ([-+0-9.eE]+)", log)}
    if process.returncode or set(values) != set(probes):
        raise ValueError(f"ngspice did not complete {name}; see {path.with_suffix('.log')}")
    return values


def grade_cells(directory, pads, config):
    """ngspice DC per pad cell type, tie pattern, fault, measurement state and PDK corner."""
    import os

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    root = Path(str(config.get("PDK_ROOT") or os.environ.get("PDK_ROOT", ""))) / str(config.get("PDK") or "")
    results = {}
    for pad in pads:
        library = cell_data(pad["cell"])
        ties = {pin: item["value"] for pin, item in sorted(pad["controls"].items())}
        key = pad["cell"] + ":" + ",".join(f"{pin}={value}" for pin, value in ties.items())
        pad["grading"] = key
        if key in results:
            continue
        spice_path, text = _subckt(root, library["library"], pad["cell"])
        cell = library["cells"][pad["cell"]]
        # The pin order is the PDK netlist's own; every pin must have a known role.
        header = re.sub(r"\n\+", " ", text).splitlines()[0].split()[2:]
        known = set(cell["supplies"]) | {"PAD", "Y", cell.get("data_input")} | set(ties)
        unknown = [pin for pin in header if pin not in known]
        if unknown:
            raise ValueError(f"{pad['cell']} pins {unknown} in the PDK netlist are neither supplies, PAD, Y, "
                             "the data input nor tied control pins")
        sim = library["ngspice"]
        include = directory / (pad["cell"] + ".sp")
        include.write_text(text + "\n")
        states = {}
        for kind in cell["measurements"]:
            spec = library["measurements"][kind]
            if spec["measure"] == "pad_current":
                force = "0" if spec["pad_force_voltage"] == "0" else "{supply}"
                states[kind] = ({}, f"VPAD PAD 0 DC {force}", {"pad": "i(VPAD)"})
            else:
                drive = {cell["data_input"]: spec["drive"]}
                current = cell["rated_current"]
                source = (f"IPAD 0 PAD DC {current}" if "pad_sink_current" in spec
                          else f"IPAD PAD 0 DC {current}")
                states[kind] = (drive, source, {"pad": "v(PAD)"})
            if cell.get("data_input"):
                states["quiescent_" + kind] = (states[kind][0], "", {})
        variants = {"fault_free": {}}
        variants.update({f"{pin} sa{1 - value}": {pin: 1 - value} for pin, value in ties.items()})
        table = {}
        for variant, change in variants.items():
            for state, (drive, source, probes) in states.items():
                for corner, condition in library["corners"].items():
                    section = condition["model_section"]
                    lines = ["* pad parametric", f".include {root / sim['include']}",
                             f".lib {root / sim['library']} {section}"]
                    lines += [f".lib {root / sim['library']} {name.format(section=section)}"
                              for name in sim["companion_sections"]]
                    lines += [f".option {option}" for option in sim.get("options", [])]
                    lines += [f".temp {condition['temperature']}", f".param supply={condition['supply']}",
                              f".include {include}"]
                    lines += [f"V{name} {name} 0 DC " + ("{supply}" if level else "0")
                              for name, level in cell["supplies"].items()]
                    levels = {**ties, **drive, **change}
                    lines += [f"V{name} {name} 0 DC " + ("{supply}" if level else "0") for name, level in levels.items()]
                    if source:
                        lines.append(source)
                    lines.append("XDUT " + " ".join(header) + " " + pad["cell"])
                    want = {**probes, **{f"supply_{name}": f"i(V{name})"
                                         for name, level in cell["supplies"].items() if level}}
                    name = re.sub(r"[^A-Za-z0-9_]+", "_", f"{key}_{variant}_{state}_{corner}")
                    table.setdefault(variant, {}).setdefault(state, {})[corner] = _run(
                        directory, name, "\n".join(lines) + "\n", want)
        results[key] = {"cell": pad["cell"], "spice": str(spice_path), "ties": ties, "table": table,
                        "reaches": {pin: reaches(text, pin) for pin in ties}}
    return results


def _limit(spec, condition):
    low, high = spec.get("min"), spec.get("max")
    if "min_below_supply" in spec:
        low = condition["supply"] - spec["min_below_supply"]
    return low, high


def _inside(value, low, high):
    return (low is None or value >= low) and (high is None or value <= high)


def _same(a, b, reltol=1e-3, abstol=1e-12):
    # ngspice's own default convergence tolerances (reltol, abstol).
    return abs(a - b) <= max(reltol * max(abs(a), abs(b)), abstol)


def classify(pads, results, measured):
    """Detections file content. `measured` holds (pin, kind, tokens) read back from the STIL."""
    detected, evidence, no_dc, undetected, iddq = [], {}, {}, {}, {}
    for pad in pads:
        library = cell_data(pad["cell"])
        result = results[pad["grading"]]
        free = result["table"]["fault_free"]
        for pin, control in sorted(pad["controls"].items()):
            fault = f"{pin} sa{1 - control['value']}"
            table = result["table"][fault]
            names = [f"{pad['instance']}.{fault}"]
            if control["tie_loads"] == 1:
                names.append(f"{control['tie']} sa{1 - control['value']}")
            values, supply = {}, {}
            for state, corners in table.items():
                for corner, probes in corners.items():
                    for probe, number in probes.items():
                        reference = free[state][corner][probe]
                        item = {"fault_free": reference, "faulted": number, "same": _same(number, reference)}
                        if probe.startswith("supply"):
                            item["ratio"] = number / reference if reference else None
                            supply.setdefault(f"{state}:{probe}", {})[corner] = item
                        else:
                            values.setdefault(state, {})[corner] = item
            credit = None
            for kind in library["cells"][pad["cell"]]["measurements"]:
                spec = library["measurements"][kind]
                limits = {corner: _limit(spec, library["corners"][corner]) for corner in table[kind]}
                outside = all(not _inside(table[kind][c]["pad"], *limits[c]) for c in limits)
                inside = all(_inside(free[kind][c]["pad"], *limits[c]) for c in limits)
                tokens = tuple(json.loads(token) for token in
                               _statement(pad["port"], kind, library, pad["cell"]).split(" "))
                present = (tokens[0], tokens[1], tokens[2:]) in measured
                if outside and inside and present and credit is None:
                    credit = {"measurement": kind, "condition": spec["row"], "statement": list(tokens),
                              "limit": {key: spec.get(key) for key in ("min", "max", "min_below_supply", "unit")},
                              "limit_source": library["source"]["repository"] + " @ " + library["source"]["commit"]
                                              + ": " + library["source"]["limits"]}
            record = {"cell": pad["cell"], "pin": pin, "pad": pad["port"], "spice": result["spice"],
                      "reaches": result["reaches"][pin], "pad_values": values, "supply_current": supply}
            pad_same = all(item["same"] for state in values.values() for item in state.values())
            supply_same = all(item["same"] for state in supply.values() for item in state.values())
            for name in names:
                if credit:
                    detected.append(name)
                    evidence[name] = {**record, **credit}
                elif pad_same and supply_same:
                    no_dc[name] = {**record, "statement": "faulted and fault-free DC values at the pad and on "
                                   "the supplies agree within ngspice's tolerances at every corner; in the PDK "
                                   "netlist the pin reaches only " + ", ".join(result["reaches"][pin]) + "."}
                elif not supply_same:
                    iddq[name] = {**record, "statement": "the quiescent supply current changes" + (
                                  "" if pad_same else " (the pad DC value also moves, inside the PDK limits)")
                                  + "; not credited without a silicon-characterized IDDQ limit."}
                else:
                    undetected[name] = {**record, "statement": "the pad DC value moves but stays inside the PDK "
                                        "limit at some corner, or no read-back measurement covers it."}
    return {"detected": sorted(detected), "evidence": evidence, "no_dc_effect": no_dc,
            "iddq_observations": iddq, "undetected": undetected}


def statements_capable():
    """Whether the OpenSTIL scan writer on PATH accepts ParametricMeasure records, asked of the tool."""
    import shutil
    import tempfile

    writer = shutil.which("openstil-write")
    if not writer:
        return False
    data = ("24ns\n4.8ns\n19.2ns\nC\t\"c\"\t0ns\t12ns\nI\t\"s\"\nO\t\"o\"\n\n"
            "S\t\"k\"\t\"s\"\t\"o\"\t\"c\"\t\"f\"\n\n0\n\nL\t0\nF\t00X\nM\t\"s\" \"IIL\"\nU\tX\n")
    with tempfile.TemporaryDirectory() as folder:
        source, output = Path(folder) / "probe.data", Path(folder) / "probe.stil"
        source.write_text(data)
        process = subprocess.run([writer, "--scan", "--input", str(source), "--output", str(output)],
                                 capture_output=True, text=True, timeout=60)
        return process.returncode == 0 and output.is_file() and "ParametricMeasure" in output.read_text()


def measured_statements(expanded):
    """(pin, kind, tokens) of every ParametricMeasure statement the native reader returned."""
    found = set()
    for cycle in expanded.get("cycles", []):
        if cycle.get("user") == "ParametricMeasure":
            tokens = shlex.split(cycle.get("text", ""))
            if len(tokens) >= 2:
                found.add((tokens[0], tokens[1], tuple(tokens[2:])))
    return found


def design_leakage(netlist_text, config):
    """Predicted fault-free quiescent current per Liberty corner: cell_leakage_power / supply.

    Liberty's state-averaged cell leakage of every instance (standard and pad
    cells); pull resistors are disabled in the fault-free design; no analog bias.
    """
    import sdf_gate_sim as native

    masters = {}
    for statement in native._INSTANCE_STMT_RE.finditer(netlist_text):
        if statement[1] not in ("module", "input", "output", "inout", "wire", "assign", "reg"):
            masters[statement[1]] = masters.get(statement[1], 0) + 1
    out = {}
    libs = {}
    for key in ("LIB", "PAD_LIBS"):
        for corner, paths in (config.get(key) or {}).items():
            libs.setdefault(corner, []).extend(paths if isinstance(paths, list) else [paths])
    for corner, paths in libs.items():
        leakage, unit, voltage = {}, None, None
        for path in paths:
            text = Path(str(path)).read_text(errors="replace")
            unit_match = re.search(r'leakage_power_unit\s*:\s*"?(\d+)\s*([munpf]?W)', text)
            if unit_match:
                unit = Decimal(unit_match[1]) * {"W": Decimal(1), "mW": Decimal("1e-3"), "uW": Decimal("1e-6"),
                                                  "nW": Decimal("1e-9"), "pW": Decimal("1e-12"),
                                                  "fW": Decimal("1e-15")}[unit_match[2]]
            volt = re.search(r"nom_voltage\s*:\s*([0-9.]+)", text)
            voltage = voltage or (Decimal(volt[1]) if volt else None)
            for cell in re.finditer(r'(?m)^\s*cell\s*\(\s*"?([^")]+)"?\s*\)\s*\{(.*?)(?=^\s*cell\s*\(|\Z)', text, re.S):
                value = re.search(r"cell_leakage_power\s*:\s*([0-9.eE+-]+)", cell[2])
                if value:
                    leakage[cell[1]] = Decimal(value[1])
        missing = sorted(name for name in masters if name not in leakage)
        if unit is None or voltage is None:
            continue
        power = sum(leakage[name] * count for name, count in masters.items() if name in leakage) * unit
        out[corner] = {"current_A": float(power / voltage), "supply_V": float(voltage),
                       "cells_without_leakage": missing}
    return out
