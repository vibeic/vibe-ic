"""Characterize native cell supply pins with ngspice, without a power split.

The input directory is the native CDL/SPICE preparation already produced by
NativeCapacitance. The characterization has no added external output load.
Its optional pulse is a declared bench stimulus, not a routed current profile.
"""
import gzip
import json
import math
import re
from pathlib import Path
from subprocess import CalledProcessError

from libparse import LibertyParser
from librelane.steps import StepException

from lec_post_layout_check import _LibertyFn
from path_spice_tool import device_names, supply_voltages
from psm_native_capacitance import _normal, _snapshot, _statements


def _attributes(group):
    return {child.id: child.value.strip().strip('"')
            for child in group.children if child.value is not None}


def _groups(group, kind):
    if group.id == kind:
        yield group
    for child in group.children:
        yield from _groups(child, kind)


def characterize(native_directory, liberty, activity, instance, directory, run,
                 *, stimulus_pin=None, period_ns=None, slew_index=0, replay=None):
    native_directory, directory = Path(native_directory), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (gzip.open(liberty, "rt") if str(liberty).endswith(".gz") else open(liberty)) as stream:
        library = LibertyParser(stream).ast
    terminals = {}
    for line in (native_directory / "terminals.tsv").read_text().splitlines():
        name, master, pin, role, net = line.split("\t")
        if _normal(name) == instance:
            terminals[pin] = {"master": master, "role": role, "net": _normal(net)}
    if not terminals:
        raise StepException(f"NOT_MEASURED: native terminals contain no instance {instance}")
    master = next(iter(terminals.values()))["master"]
    cell = next((cell for cell in library.children
                 if cell.id == "cell" and cell.args[0].strip('"') == master), None)
    if cell is None:
        raise StepException(f"NOT_MEASURED: {liberty} has no native cell {master}")
    signals = {pin.args[0].strip('"'): _attributes(pin) for pin in _groups(cell, "pin")}
    supplies = {pin.args[0].strip('"'): _attributes(pin) for pin in cell.children if pin.id == "pg_pin"}
    if not supplies:
        raise StepException(f"NOT_MEASURED: native Liberty declares no supply pins for {master}")
    volts = supply_voltages([library])
    rail_volts = {}
    for pin, attributes in supplies.items():
        voltage = volts.get(attributes.get("voltage_name", pin))
        if voltage is None:
            raise StepException(f"NOT_MEASURED: native Liberty has no voltage for {pin}")
        net = terminals[pin]["net"]
        if net in rail_volts and rail_volts[net] != voltage:
            raise StepException(f"NOT_MEASURED: native voltages conflict on connected net {net}")
        rail_volts[net] = voltage
    required = [terminals[pin]["net"] for pin, attributes in signals.items()
                if attributes.get("direction") == "input" and terminals[pin]["net"] not in rail_volts]
    bias = _snapshot(Path(activity["vcd"]), activity["scope"], required)
    bits = {pin: ("1" if rail_volts[terminal["net"]] != 0 else "0")
            if terminal["net"] in rail_volts else bias["nodes"].get(terminal["net"])
            for pin, terminal in terminals.items()}
    if replay:
        bits.update(replay["initial_bits"])
    environment = {pin: int(value) for pin, value in bits.items() if value in ("0", "1")}
    text = (native_directory / "cells.spice").read_text()
    definition = re.search(r"(?ims)^[ \t]*\.subckt\s+" + re.escape(master) +
                           r"[^\n]*\n.*?^[ \t]*\.ends[^\n]*", text)
    if definition is None:
        raise StepException(f"NOT_MEASURED: prepared native SPICE has no {master}")
    ports = _statements(definition[0])[0].split()[2:]
    nodes = {pin: f"n{index}" for index, pin in enumerate(ports)}

    def high_voltage(pin):
        related = signals[pin].get("related_power_pin")
        if related not in supplies:
            raise StepException(f"NOT_MEASURED: native Liberty gives no signal supply for {pin}")
        return volts[supplies[related].get("voltage_name", related)]

    driven = {}
    for pin, attributes in signals.items():
        direction = attributes.get("direction")
        external = direction == "inout" and attributes.get("three_state") and \
            _LibertyFn(attributes["three_state"])(environment)
        if direction == "input" or external:
            if bits[pin] not in ("0", "1"):
                raise StepException(f"NOT_MEASURED: GLS has no known bias for driven pin {pin}")
            net = terminals[pin]["net"]
            driven[pin] = rail_volts[net] if net in rail_volts else high_voltage(pin) if bits[pin] == "1" else 0.0
    base = '* Native per-supply characterization\n'
    base += f'.include "{native_directory / "models.spice"}"\n'
    base += f'.include "{native_directory / "cells.spice"}"\n'
    rails = []
    for index, (pin, attributes) in enumerate(supplies.items()):
        voltage = volts[attributes.get("voltage_name", pin)]
        source = f"Vpg{index}"
        base += f"{source} {nodes[pin]} 0 DC {voltage:.17g}\n"
        rails.append({"pin": pin, "source": source, "voltage_v": voltage,
                      "connected_native_net": terminals[pin]["net"]})
    transient = None
    if replay:
        transient = {"stop_s": replay["duration_s"], "output_step_s": replay["step_s"],
                     "stimulus": "Full gate-level VCD replay with native pin slews and lumped routed net capacitance."}
    if stimulus_pin is not None:
        if stimulus_pin not in driven or period_ns is None or period_ns <= 0:
            raise StepException("NOT_MEASURED: pulse needs a driven pin and a native clock period")
        pin_group = next(pin for pin in _groups(cell, "pin") if pin.args[0].strip('"') == stimulus_pin)
        powers = list(_groups(pin_group, "internal_power"))
        if signals[stimulus_pin].get("direction") == "inout":
            powers = [power for power in powers if "related_pin" not in _attributes(power)]
        table = next((group for power in powers for group in _groups(power, "index_1")), None)
        if table is None:
            raise StepException(f"NOT_MEASURED: native Liberty has no transition grid for {stimulus_pin}")
        values = [float(value) for value in table.args[0].strip('"').split(",")]
        attributes = _attributes(library)
        unit = re.fullmatch(r"([\d.]+)(s|ms|us|ns|ps|fs)", attributes["time_unit"])
        seconds = float(unit[1]) * {"s": 1, "ms": 1e-3, "us": 1e-6,
                                   "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}[unit[2]]
        slew = values[slew_index] * seconds
        rise = slew / ((float(attributes["slew_upper_threshold_pct_rise"]) -
                        float(attributes["slew_lower_threshold_pct_rise"])) / 100)
        fall = slew / ((float(attributes["slew_upper_threshold_pct_fall"]) -
                        float(attributes["slew_lower_threshold_pct_fall"])) / 100)
        period = float(period_ns) * 1e-9
        transient = {"pin": stimulus_pin, "liberty_slew_index": slew_index,
                     "liberty_slew_s": slew, "full_ramp_rise_s": rise,
                     "full_ramp_fall_s": fall, "clock_period_s": period,
                     "stop_s": 4 * period, "output_step_s": slew,
                     "stimulus": "Linear PULSE: initial GLS bias, one-period delay and width, four-period return cycle; native Liberty transition grid/thresholds, no external output load."}
    for index, (pin, voltage) in enumerate(driven.items()):
        source = f"DC {voltage:.17g}"
        if replay and pin in replay["points"]:
            source = "PWL(" + " ".join(f"{time:.17g} {value:.17g}"
                for time, value in replay["points"][pin]) + ")"
        elif transient and pin == stimulus_pin:
            opposite = 0.0 if voltage else high_voltage(pin)
            source = f"PULSE({voltage:.17g} {opposite:.17g} {period:.17g} {rise:.17g} {fall:.17g} {period:.17g} {4 * period:.17g})"
        base += f"Vinput{index} {nodes[pin]} 0 {source}\n"
        if replay and terminals[pin]["net"] in rail_volts:
            rails.append({"pin": pin, "source": f"Vinput{index}", "voltage_v": voltage,
                          "connected_native_net": terminals[pin]["net"],
                          "native_signal_supply_binding": True})
    base += "Xcell " + " ".join(nodes[pin] for pin in ports) + " " + master + "\n"
    if replay:
        for index, (pin, capacitance) in enumerate(replay["loads_f"].items()):
            if pin not in driven and capacitance > 0:
                ground = signals[pin].get("related_ground_pin")
                if ground not in supplies:
                    raise StepException(f"NOT_MEASURED: native Liberty gives no load-reference ground for {pin}")
                base += f"Cload{index} {nodes[pin]} {nodes[ground]} {capacitance:.17g}\n"
    for pin in signals.keys() - driven.keys():
        if bits.get(pin) in ("0", "1") and pin in nodes:
            voltage = high_voltage(pin) if bits[pin] == "1" else 0.0
            base += f".nodeset v({nodes[pin]})={voltage:.17g}\n"
    expressions, vectors = [], []
    for index, rail in enumerate(rails):
        expressions += [f"let i_pin{index} = -i({rail['source']})",
                        f"let v_pin{index} = v({nodes[rail['pin']]})",
                        f"let p_pin{index} = v_pin{index} * i_pin{index}"]
        vectors += [f"i_pin{index}", f"v_pin{index}", f"p_pin{index}"]
    control = ["set wr_singlescale", "set wr_vecnames", "set numdgt=17", "op", *expressions,
               f"wrdata {directory / 'dc-pins.dat'} " + " ".join(vectors),
               f"wrdata {directory / 'dc-nodes.dat'} all"]
    if transient:
        control += [f"tran {transient['output_step_s']:.17g} {transient['stop_s']:.17g}", *expressions]
        if not replay:
            control += [f"wrdata {directory / 'supply-waveforms.dat'} " + " ".join(vectors)]
        for index in range(len(rails)):
            control += [f"meas tran q_pin{index} INTEG i_pin{index}",
                        f"meas tran e_pin{index} INTEG p_pin{index}",
                        f"meas tran imax_pin{index} MAX i_pin{index}",
                        f"meas tran imin_pin{index} MIN i_pin{index}"]
        if replay:
            charges = [f"q_samples{index}" for index in range(len(rails))]
            control += [f"let {charge} = integ(i_pin{index})" for index, charge in enumerate(charges)]
            control += ["linearize " + " ".join(charges),
                        f"wrdata {directory / 'supply-charge.dat'} " + " ".join(charges)]
    deck = directory / "characterize.cir"
    deck.write_text(base + "\n.control\n" + "\n".join(control) + "\nquit\n.endc\n.end\n")
    startup = native_directory / ".spiceinit"
    if startup.is_file():
        (directory / ".spiceinit").write_bytes(startup.read_bytes())
    log = directory / "ngspice.log"
    try:
        run(["ngspice", "-b", str(deck)], log_to=str(log))
    except CalledProcessError:
        refusal = re.search(r"(?im)^.*unknown parameter \(e9\).*$", log.read_text()) if log.is_file() else None
        if refusal:
            raise StepException(f"NOT_MEASURED: ngspice: {refusal[0].strip()}; see {log}") from None
        raise
    transcript = log.read_text()
    if ";;RESIDUAL_FAIL" in transcript or not (directory / "dc-pins.dat").is_file():
        raise StepException(f"NOT_MEASURED: native supply characterization has no valid DC result; see {log}")
    rows = (directory / "dc-pins.dat").read_text().splitlines()
    dc = dict(zip(rows[0].split(), map(float, rows[1].split())))
    with (directory / "dc-nodes.dat").open() as stream:
        node_voltages = dict(zip(next(stream).split(), map(float, next(stream).split())))
    signal_bias = {pin: {"gls_bit": bits.get(pin), "driven": pin in driven,
                         "native_dc_voltage_v": node_voltages[nodes[pin]]}
                   for pin in signals if pin in nodes}
    measurements = dict(re.findall(r"(?im)^\s*((?:q|e|imax|imin)_pin\d+)\s*=\s*([-+\d.eE]+)", transcript))
    for index, rail in enumerate(rails):
        rail.update(current_into_cell_a=dc[f"i_pin{index}"],
                    native_voltage_v=dc[f"v_pin{index}"], power_into_cell_w=dc[f"p_pin{index}"])
        if transient:
            for key, quantity in [("q", "charge_into_cell_c"), ("e", "energy_into_cell_j"),
                                  ("imax", "peak_current_into_cell_a"), ("imin", "minimum_current_into_cell_a")]:
                value = measurements.get(f"{key}_pin{index}")
                if value is None:
                    raise StepException(f"NOT_MEASURED: native ngspice left no {key} for {rail['pin']}")
                rail[quantity] = float(value)
        if not all(math.isfinite(value) for value in rail.values() if isinstance(value, float)):
            raise StepException("NOT_MEASURED: native supply characterization contains a nonfinite value")
    definitions = {match[1]: match[0] for match in re.finditer(
        r"(?ims)^[ \t]*\.subckt\s+(\S+)[^\n]*\n.*?^[ \t]*\.ends[^\n]*", text)}
    needed = {master}
    while True:
        children = device_names("\n".join(definitions[name] for name in needed))
        extra = {name for name in definitions if name.lower() in children} - needed
        if not extra:
            break
        needed |= extra
    config = json.loads((native_directory / "config.json").read_text())
    citations = {}
    for key in ("CELL_SPICE_MODELS", "PAD_SPICE_MODELS", "EXTRA_SPICE_MODELS"):
        for path in config.get(key) or []:
            with (gzip.open(path, "rt") if str(path).endswith(".gz") else open(path)) as stream:
                source = stream.read()
            for match in re.finditer(r"(?im)^[ \t]*\.subckt\s+(\S+)", source):
                if match[1] in needed:
                    citations.setdefault(match[1], {"file": str(path), "line": source.count("\n", 0, match.start()) + 1})
    result = {"instance": instance, "master": master, "liberty": str(liberty),
              "native_cell_sources": citations,
              "native_cell_definition": {"file": str(native_directory / "cells.spice"),
                                         "line": text.count("\n", 0, definition.start()) + 1},
              "native_model_deck": (native_directory / "models.spice").read_text(),
              "bias": {"begin_tick": bias["begin_tick"], "end_tick": bias["end_tick"], "pins": bits},
              "driven_pins_v": driven, "native_signal_bias": signal_bias,
              "transient": transient, "supplies": rails,
              "scope": "Direct native per-pin source current and power, intrinsic PDK cell circuit without added external output load. Pulse is characterization stimulus, not routed waveform or a split of whole-cell Liberty power."}
    if replay:
        result["native_charge_samples"] = str(directory / "supply-charge.dat")
        result["scope"] = "Native per-pin branch currents under full gate-level VCD replay, native input slew and lumped routed output capacitance; native integration sampled on the PSM grid. No whole-cell Liberty power allocation."
        result["replay"] = replay
    (directory / "characterization.json").write_text(json.dumps(result, indent=2) + "\n")
    return result
