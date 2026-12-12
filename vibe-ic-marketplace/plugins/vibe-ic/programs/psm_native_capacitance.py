"""Prepare ngspice rail-admittance decks from native routed and PDK inputs.

PSM accepts capacitance but does not characterize the provided cell SPICE.
ngspice does the characterization. PG-only branches are measured once per
native rail binding; their admittances add to the connected signal circuit.
"""
import collections
import gzip
import json
import re
from pathlib import Path
from subprocess import CalledProcessError

from librelane.common import GenericDictEncoder
from librelane.steps import StepException

from ate_pattern_gen import _extend, vcd_header, vcd_changes
from path_spice_tool import device_names, model_file, supply_voltages


def _normal(name):
    return name.lstrip("\\").replace("\\[", "[").replace("\\]", "]")


def _statements(text):
    rows = []
    for line in text.splitlines():
        if line.startswith("+"):
            rows[-1] += " " + line[1:].strip()
        elif line.strip() and not line.lstrip().startswith("*"):
            rows.append(line)
    return rows


def _vcd_slots(path, scope):
    _, names = vcd_header(path, scope)
    ranges, stack = {}, []
    with Path(path).open() as stream:
        for line in stream:
            words = line.split()
            if not words:
                continue
            if words[0] == "$scope":
                stack.append(words[2])
            elif words[0] == "$upscope":
                stack.pop()
            elif words[0] == "$enddefinitions":
                break
            elif words[0] == "$var" and int(words[2]) > 1 and stack == scope.split("/"):
                match = re.fullmatch(r"\[(-?\d+):(-?\d+)\]", words[5])
                if match:
                    first, last = map(int, match.groups())
                    stride = 1 if last > first else -1
                    ranges[words[4]] = range(first, last + stride, stride)
    slots = {}
    for name, (tag, width) in names.items():
        if width == 1:
            slots[_normal(name)] = (tag, 0, width)
        elif name in ranges:
            for position, index in enumerate(ranges[name]):
                slots[_normal(name) + f"[{index}]"] = (tag, position, width)
    return slots


def _snapshot(path, scope, inputs):
    slots = _vcd_slots(path, scope)
    references = collections.defaultdict(list)
    for name, (tag, position, width) in slots.items():
        references[tag].append((name, position, width))
    known, unknown = {}, set(slots)
    unknown_inputs = {_normal(port) for port in inputs}
    required = set(unknown_inputs)
    previous, best, score = None, None, None
    for tick, updates in vcd_changes(path, set(references)):
        if previous is not None and tick > previous:
            candidate = (len(known), tick - previous)
            if not unknown_inputs and (score is None or candidate > score):
                best, score = {"begin_tick": previous, "end_tick": tick, "nodes": dict(known),
                               "unknown_nodes": sorted(unknown)}, candidate
        for tag, value in updates.items():
            for name, position, width in references[tag]:
                bit = _extend(value, width)[position]
                if bit in ("0", "1"):
                    known[name] = bit
                    unknown.discard(name)
                    unknown_inputs.discard(name)
                else:
                    known.pop(name, None)
                    unknown.add(name)
                    if name in required:
                        unknown_inputs.add(name)
        previous = tick
    if best is None:
        raise StepException("NOT_MEASURED: GLS has no interval with known external input biases")
    return best


def _read(path):
    path = Path(path)
    with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open()) as stream:
        return stream.read()


def measure(directory, config, activity, period_ns, sources, liberties, run, *, prepare_only=False):
    from libparse import LibertyParser

    power = list(config.get("VDD_NETS") or [config["VDD_PIN"]])
    if len(power) != 1:
        raise StepException("NOT_MEASURED: native capacitance input needs one measured supply rail")
    target = power[0]
    libraries = []
    for path in liberties:
        with (gzip.open(path, "rt") if str(path).endswith(".gz") else open(path)) as stream:
            libraries.append(LibertyParser(stream).ast)
    attributes = {child.id: child.value.strip().strip('"')
                  for child in libraries[0].children if child.value}
    conditions = [child for child in libraries[0].children if child.id == "operating_conditions"]
    selected = next((child for child in conditions
                     if child.args[0].strip('"') == attributes.get("default_operating_conditions")), None)
    temperature = next((float(child.value) for child in selected.children if child.id == "temperature"), None) if selected else None
    if temperature is None and "nom_temperature" in attributes:
        temperature = float(attributes["nom_temperature"])
    if temperature is None:
        raise StepException("NOT_MEASURED: native library provides no temperature for capacitance")
    volts = supply_voltages(libraries)
    if "nom_voltage" in attributes:
        volts.setdefault(config["VDD_PIN"], float(attributes["nom_voltage"]))
    terminals, rail_voltages = collections.defaultdict(dict), {}
    for line in (directory / "terminals.tsv").read_text().splitlines():
        instance, master, pin, role, net = line.split("\t")
        terminals[_normal(instance)][pin] = (master, role, net)
        if net and role == "GROUND":
            rail_voltages[net] = 0.0
        elif net and role == "POWER" and pin in volts:
            rail_voltages.setdefault(net, volts[pin])
    if target not in rail_voltages:
        raise StepException(f"NOT_MEASURED: Liberty gives no voltage for native supply {target}")
    cell_libraries = {cell.args[0].strip('"'): cell for library in libraries
                      for cell in library.children if cell.id == "cell"}
    high_voltages = {}
    signal_nets = set()
    for pins in terminals.values():
        master = next(iter(pins.values()))[0]
        library = cell_libraries.get(master)
        signal_groups = {pin.args[0].strip('"'): pin for pin in library.children if pin.id == "pin"} if library else {}
        supplies = {rail_voltages[net] for _, role, net in pins.values()
                    if role == "POWER" and net in rail_voltages}
        for name, (_, role, net) in pins.items():
            if role in ("POWER", "GROUND") or not net:
                continue
            signal_nets.add(_normal(net))
            group = signal_groups.get(name)
            related = next((child.value.strip().strip('"') for child in group.children
                            if child.id == "related_power_pin" and child.value), None) if group else None
            power_net = pins[related][2] if related in pins else None
            if power_net in rail_voltages:
                high_voltages[_normal(net)] = rail_voltages[power_net]
            elif len(supplies) == 1:
                high_voltages.setdefault(_normal(net), next(iter(supplies)))
    ports = [line.split("\t") for line in (directory / "ports.tsv").read_text().splitlines()]
    inputs = [name for name, direction, role in ports if direction == "INPUT" and role not in ("POWER", "GROUND")]
    bias = _snapshot(Path(activity["vcd"]), activity["scope"], inputs)
    def signal_voltage(node, value):
        if value == "0":
            return 0.0
        if _normal(node) not in high_voltages:
            raise StepException(f"NOT_MEASURED: Liberty gives no signal supply voltage for {node}")
        return high_voltages[_normal(node)]
    statements = _statements((directory / "routed.cdl").read_text())
    used = {line.split()[-1] for line in statements if line[0].lower() == "x"}
    definitions = {}
    for source in sources:
        text = _read(source)
        for match in re.finditer(r"(?ims)^\s*\.subckt\s+(\S+)[^\n]*\n.*?^\s*\.ends[^\n]*", text):
            definitions.setdefault(match[1], {"text": match[0], "source": source,
                                              "line": text.count("\n", 0, match.start()) + 1})
    needed = used & definitions.keys()
    while True:
        children = device_names("\n".join(definitions[name]["text"] for name in needed))
        extra = {name for name in definitions if name.lower() in children} - needed
        if not extra:
            break
        needed |= extra
    cells = directory / "cells.spice"
    cell_text = "\n".join(definitions[name]["text"] for name in sorted(needed))
    cells.write_text(cell_text + "\n")
    tech = Path(config["PDK_ROOT"]) / config["PDK"] / "libs.tech/ngspice"
    models = directory / "models.spice"
    native_models = model_file(tech, str(tech), "ngspice", str(liberties[0]),
                               device_names(cell_text), temperature, models)
    with (directory / ".spiceinit").open("a") as stream:
        stream.write("set wnflag=1\n")
    if prepare_only:
        return None
    frequency = 1e9 / float(period_ns)
    shared = f'.include "{models}"\n.include "{cells}"\n'
    shared += "".join(f"Vrail{index} {net} 0 DC {voltage:.17g} AC {1 if net == target else 0}\n"
                      for index, (net, voltage) in enumerate(rail_voltages.items()))
    rail_source = "Vrail" + str(list(rail_voltages).index(target))

    def solve(name, circuit):
        output = directory / (name + ".dat")
        deck = directory / (name + ".cir")
        deck.write_text("* Native on-die rail capacitance\n" + shared + circuit +
                        "\n.control\nset wr_singlescale\nset wr_vecnames\nop\n" +
                        (f"wrdata {directory / 'bias.dat'} all\n" if name == "connected" else "") +
                        f"ac lin 1 {frequency:.17g} {frequency:.17g}\n" +
                        f"let rail_cap = -imag(i({rail_source}))/(2*pi*frequency)\n" +
                        f"wrdata {output} rail_cap\nquit\n.endc\n.end\n")
        log = directory / (name + ".log")
        try:
            run(["ngspice", "-b", str(deck)], log_to=str(log))
        except CalledProcessError:
            refusal = re.search(r"(?im)^.*unknown parameter \(e9\).*$", log.read_text()) if log.is_file() else None
            if refusal:
                raise StepException(f"NOT_MEASURED: ngspice: {refusal[0].strip()}; see {log}") from None
            raise
        if ";;RESIDUAL_FAIL" in log.read_text() or not output.is_file():
            raise StepException(f"NOT_MEASURED: ngspice left no valid rail admittance for {name}; see {log}")
        return float(output.read_text().splitlines()[1].split()[1])

    groups, active = collections.Counter(), []
    for line in statements:
        if line[0].lower() != "x":
            active.append(line)
            continue
        fields = line.split()
        # A missing signal terminal can put a connected cell in a PG group.
        signal_nets.update(map(_normal, fields[1:-1]))
        master, instance = fields[-1], _normal(fields[0][1:])
        pins = terminals.get(instance, {})
        if master not in definitions or not pins or any(role not in ("POWER", "GROUND") for _, role, _ in pins.values()):
            active.append(line)
        else:
            groups[(master, tuple(fields[1:-1]))] += 1
    pg, citations = 0.0, []
    for index, ((master, nodes), count) in enumerate(groups.items()):
        definition = definitions[master]
        body = _statements(definition["text"])[1:-1]
        capacitance = solve(f"pg-{index}", "Xcell " + " ".join(nodes) + " " + master) if body else 0.0
        pg += capacitance * count
        citations.append({"master": master, "count": count, "rail_nodes": nodes,
                          "capacitance_f": capacitance, "source": definition["source"], "line": definition["line"],
                          "empty_native_definition": not body})
    connected = directory / "connected.cdl"
    connected.write_text("\n".join(active) + "\n")
    header = next(line.split() for line in active if line.lower().startswith(".subckt"))
    port_nodes = header[2:]
    nodes = {node for line in active if line[0].lower() == "x" for node in line.split()[1:-1]}
    # Keep the full GLS snapshot and Xchip interface. A header-only port with
    # no routed terminal or CDL cell connection has no device to bias.
    unused_ports = {port for port in port_nodes if _normal(port) not in signal_nets}
    circuit = f'.include "{connected}"\n'
    circuit += "".join(f"Vinput{index} {port} 0 DC {signal_voltage(port, bias['nodes'][_normal(port)]):.17g}\n"
                       for index, port in enumerate(inputs) if port not in unused_ports)
    circuit += "Xchip " + " ".join(port_nodes) + " " + header[1] + "\n"
    for node in sorted(nodes - rail_voltages.keys()):
        value = bias["nodes"].get(_normal(node))
        if value is not None:
            native = node if node in port_nodes else "xchip." + node
            circuit += f".nodeset v({native})={signal_voltage(node, value):.17g}\n"
    signal = solve("connected", circuit)
    total = pg + signal
    result = {"total_capacitance_f": total, "pg_capacitance_f": pg,
              "connected_capacitance_f": signal, "frequency_hz": frequency,
              "temperature_c": temperature, "voltage_v": rail_voltages[target],
              "pg_cells": citations, "model_sections": native_models,
              "cell_sources": {name: {key: value for key, value in definition.items() if key != "text"}
                               for name, definition in definitions.items() if name in needed},
              "bias": bias, "activity": activity,
              "model": "Native SPICE small-signal rail admittance at one GLS-observed DC bias; PSM distributes this scalar uniformly. Native empty definitions provide no additional model capacitance."}
    (directory / "capacitance.json").write_text(json.dumps(result, cls=GenericDictEncoder, indent=2) + "\n")
    return result
