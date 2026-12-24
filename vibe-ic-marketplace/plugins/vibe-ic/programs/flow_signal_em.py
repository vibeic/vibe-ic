"""Signal-net electromigration from the routed extraction, against the PDK's own current limits.

Every signal, clock and IO net is judged, wire segment by wire segment and via by via. The charge that
one transition moves through an element of the extracted RC network is fixed by charge conservation: the
voltage swing of the net (the highest Liberty supply of its cell pins) times the capacitance on its far side
from the driver, whatever the waveform. The current averaged over one direction, the quantity the foundry limits
for a bi-directional current (GF180MCU DRM 14.2.1), is that charge times the number of full cycles per second.

What is not known exactly is taken on the high side: every net completes one full cycle in every period
of the design's fastest clock (a glitch-free data net does at most half of that), whatever clock reaches
it, each neighbour adds its coupling charge in the same direction, an element also carries the whole
capacitance of its near node, a net with several drivers takes the worst one, and an element inside a
loop carries the whole net. A routed shape carries the largest current of the elements that end inside
it, and the whole net when none does. This is not a bound for a net that glitches more than once per
clock period.

Where the PDK also publishes an RMS limit for a wire (SKY130 metals), the RMS current is judged too. An
edge that moves the charge C*V through an element squares to (C*V)^2 * k / t: t is the driver's fastest
transition at this corner (OpenSTA), and k = ln((1-lo)/(1-hi))/2 is that of an exponential edge crossing
the Liberty slew thresholds lo and hi in t (0.69 for 20-80 %; a straight ramp has 0.60). A node behind
wire resistance moves no faster than its driver, so charges add up as amplitudes: every net makes two such
edges per cycle, and a neighbour's coupling charge counts with the neighbour's own transition. A net whose
driver has no transition in OpenSTA (a constant) takes the fastest one of the design. The edge shape is an
approximation, not a bound for a driver whose waveform has a steeper part outside the thresholds.

A net whose every driver has the constant Liberty function "0" or "1" makes no transitions: it carries only the
charge its neighbours couple into it, at their rate and swing. A net without any routed wire or via has no routed
metal to judge (its pins meet inside or at the edge of the cells) and is listed; that it is connected is proven by
LVS, not here.

A net with a pin that may carry DC (analog, supply, or without a digital function in
Liberty) is not rated: its current does not follow from switched capacitance.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
import csv
import gzip
import json
import math
import re
from pathlib import Path

from librelane.state import DesignFormat
from librelane.steps import Step, StepError, StepException
from librelane.steps.openroad import RCX, OpenROADStep

from em_current_density_check import current_limits_by_kind, judge_em_corners

RCX_RULESETS = [variable for variable in RCX.config_vars if variable.name == "RCX_RULESETS"]


def read_nets(text: str) -> tuple[list[dict], float | None]:
    """The routed nets written by signal_net_currents.tcl and the fastest clock rate in Hz."""
    lines = text.splitlines()
    if not lines or lines[-1] != "END":
        raise StepException("NOT_MEASURED: the signal-net report is truncated")
    nets, clocks = [], []
    for line in lines[:-1]:
        kind, *fields = line.split("\t")
        if kind == "CLOCK":
            clocks.append(float(fields[1]))
        elif kind == "NET":
            nets.append({"id": fields[0], "name": fields[1].replace("\\", ""),
                         "special_wires": int(fields[2]), "use": fields[3],
                         "wire": len(fields) > 4 and fields[4] == "1",
                         "shapes": [], "elements": [], "pins": [], "edge": None})
        elif kind == "EDGE":  # a driver's fastest transition in ns; OpenSTA gives 0 or its infinity without one
            edge = float(fields[0]) * 1e-9
            if 0 < edge < 1e-3:
                nets[-1]["edge"] = min(edge, nets[-1]["edge"] or edge)
        elif kind in ("WIRE", "VIA"):
            nets[-1]["shapes"].append({"layer": fields[0], "cuts": int(fields[1]), "size": float(fields[2]),
                                       "box": tuple(map(int, fields[3:7]))})
        elif kind == "RC":
            nets[-1]["elements"].append((fields[0], fields[1], int(fields[2]), int(fields[3])))
        elif kind == "PIN":
            nets[-1]["pins"].append({"node": fields[0], "name": fields[1].replace("\\", ""), "driver": fields[2] == "1",
                                     "load": None if fields[3] == "none" else float(fields[3]), "dc": fields[4],
                                     "cell_pin": fields[5].replace("\\", "") if len(fields) > 5 else ""})
        else:
            raise StepException(f"NOT_MEASURED: unknown signal-net record {kind}")
    clocks = [period for period in clocks if math.isfinite(period) and period > 0]
    return nets, 1 / min(clocks) if clocks else None


def read_capacitances(text: str) -> dict[str, tuple[dict, list]]:
    """{net name: ({node: ground F}, [(node, neighbour node, F)])} with nodes named as SPEF names them."""
    scale = re.search(r"^\*C_UNIT\s+(\S+)\s+([PF])F\s*$", text, re.M)
    if not scale:
        raise StepException("NOT_MEASURED: the extraction states no capacitance unit")
    farad = float(scale[1]) * (1e-12 if scale[2] == "P" else 1e-15)
    names = {number: name.replace("\\", "") for number, name in re.findall(r"^(\*\d+) (\S+)$", text, re.M)}

    def node(token):
        base, colon, tail = token.partition(":")
        return names.get(base, base).replace("\\", "") + colon + tail

    result, section, current = {}, None, None
    for line in text.splitlines():
        if line.startswith("*D_NET "):
            current = result[node(line.split()[1])] = ({}, [])
        elif line.startswith("*") and line.split()[0] in ("*CONN", "*CAP", "*RES", "*END"):
            section = line.split()[0]
        elif section == "*CAP" and line.strip():
            _, first, *rest = line.split()
            if len(rest) == 1:
                current[0][node(first)] = current[0].get(node(first), 0.0) + float(rest[0]) * farad
            else:
                current[1].append((node(first), node(rest[0]), float(rest[1]) * farad))
    return result


def external_loads(sdc: str) -> tuple[dict[str, float], set[str]]:
    """(largest external load in F of each port, nets with a load of their own), as the tool wrote them in pF."""
    loads: dict[str, dict[str, float]] = {}
    nets = set()
    for line in sdc.splitlines():
        if not line.lstrip().startswith("set_load"):
            continue
        found = re.fullmatch(r"\s*set_load((?:\s+-(?:pin_load|wire_load|min|max|rise|fall))*)\s+([0-9][0-9.eE+-]*)"
                             r"\s+\[get_(ports|nets) \{([^{}]+)\}\]\s*", line)
        if not found:
            raise StepException(f"NOT_MEASURED: external load not understood: {line.strip()}")
        flags, value, kind, name = found[1].split(), float(found[2]), found[3], found[4].replace("\\", "")
        if kind == "nets":
            nets.add(name)
            continue
        part = "wire" if "-wire_load" in flags else "pin"
        parts = loads.setdefault(name, {})
        parts[part] = max(parts.get(part, 0.0), value * 1e-12)
    return {port: sum(parts.values()) for port, parts in loads.items()}, nets


def _attributes(group) -> dict[str, str]:
    return {node.id: node.value.strip('" ') for node in group.children if node.value}


def _pins(cell):
    """(group, the names it declares, its own or inherited attributes) of each pin, bus and bundle of a Liberty cell."""
    groups = [(node, {}) for node in cell.children]
    for node, parent in groups:
        if node.id in ("pin", "bus", "bundle"):
            attributes = {**parent, **_attributes(node)}
            groups.extend((child, attributes) for child in node.children)
            yield node, [name.strip('" ') for name in ",".join(node.args).split(",")], attributes


def pin_roles(library) -> dict[str, str]:
    """{"cell/pin": "constant", "input" or "other"} of one parsed Liberty library. Constant: an output with the
    function "0" or "1" and no three_state."""
    roles = {}
    for cell in library.children:
        if cell.id == "cell":
            for _, names, attributes in _pins(cell):
                way = attributes.get("direction")
                constant = (way == "output" and attributes.get("function", "").strip("() ") in ("0", "1")
                            and "three_state" not in attributes)
                roles.update(dict.fromkeys((f"{cell.args[0].strip(chr(34))}/{name}" for name in names),
                                           "constant" if constant else "input" if way == "input" else "other"))
    return roles


def constant_nets(nets: list[dict], roles: dict[str, str]) -> set[str]:
    """The nets that only constant outputs drive: every other pin is a Liberty input or a port that drives nothing."""
    found = set()
    for net in nets:
        kinds = [roles.get(pin["cell_pin"], "other") if pin["cell_pin"] else "other" if pin["driver"] else "input"
                 for pin in net["pins"]]
        if "constant" in kinds and "other" not in kinds and not any(
                pin["driver"] and kind != "constant" for pin, kind in zip(net["pins"], kinds)):
            found.add(net["name"])
    return found


def pin_supplies(library) -> dict[str, float]:
    """{"cell/pin": V} of one parsed Liberty library: the voltage_map value of the pin's related_power_pin, never below
    nom_voltage. nom_voltage names one supply only: an IO library states its core voltage there. A pin that names no
    supply gets the highest one of the library. A pin whose stated supply has no value is left out."""
    nominal = float(_attributes(library).get("nom_voltage", 0))
    supplies = {node.args[0].strip('" '): float(node.args[1].strip('" '))
                for node in library.children if node.id == "voltage_map"}
    found = {}
    for cell in library.children:
        if cell.id != "cell":
            continue
        rails = {node.args[0].strip('" '): supplies.get(_attributes(node).get("voltage_name"))
                 for node in cell.children if node.id == "pg_pin"}
        for _, names, attributes in _pins(cell):
            rail = attributes.get("related_power_pin")
            stated = rails.get(rail) if rail else max(supplies.values(), default=nominal)
            value = max(nominal, stated) if stated is not None else 0.0
            if math.isfinite(value) and value > 0:
                found.update(dict.fromkeys((f"{cell.args[0].strip(chr(34))}/{name}" for name in names), value))
    return found


def net_swings(nets: list[dict], supplies: dict[str, float], core: float = 0.0) -> dict[str, float]:
    """The highest supply of the cell pins of each net, never below the corner's `core` supply. A net with a pin of
    unknown supply is left out."""
    swings = {}
    for net in nets:
        values = [supplies.get(pin["cell_pin"], supplies.get(pin["cell_pin"].partition("[")[0]))
                  for pin in net["pins"] if pin["cell_pin"]]
        if values and None not in values:
            swings[net["name"]] = max(*values, core)
    return swings


def edge_shape(libraries: list[str]) -> float:
    """k of the module text: the square integral of an edge, times its time between the Liberty slew thresholds."""
    shapes = []
    for text in libraries:
        found = dict(re.findall(r"^\s*(slew_(?:lower|upper)_threshold_pct_(?:rise|fall)|slew_derate_from_library)"
                                r"\s*:\s*\"?([0-9.eE+-]+)", text, re.M))
        for way in ("rise", "fall"):
            try:
                low, high = (float(found[f"slew_{side}_threshold_pct_{way}"]) / 100 for side in ("lower", "upper"))
                derate = float(found.get("slew_derate_from_library", 1))
            except (KeyError, ValueError) as exc:
                raise StepException("NOT_MEASURED: RMS current needs the Liberty slew thresholds") from exc
            if derate != 1 or not 0 <= low < high < 1:
                raise StepException("NOT_MEASURED: RMS current needs plain Liberty slew thresholds, got "
                                    f"{low} to {high} with a slew derate of {derate}")
            shapes.append(math.log((1 - low) / (1 - high)) / 2)
    if not shapes:
        raise StepException("NOT_MEASURED: RMS current needs the Liberty slew thresholds")
    return max(shapes)


def element_currents(net: dict, node_current: dict[str, float]) -> list[float]:
    """One-direction average current in A of each RC element of one net."""
    neighbours: dict[str, list[tuple[str, int]]] = {}
    for index, (first, second, _, _) in enumerate(net["elements"]):
        neighbours.setdefault(first, []).append((second, index))
        neighbours.setdefault(second, []).append((first, index))
    for node in node_current:
        if node not in neighbours:
            raise ValueError(f"node {node} is not in the extracted network")
    total = sum(node_current.values())
    drivers = [pin["node"] for pin in net["pins"] if pin["driver"]] or [pin["node"] for pin in net["pins"]]
    if not drivers:
        raise ValueError("the net has routed metal and no pin")
    worst = [0.0] * len(net["elements"])
    for root in dict.fromkeys(drivers):
        if root not in neighbours:
            raise ValueError("a driver is not in the extracted network")
        # Depth first: an edge below which nothing reaches back above it is a bridge.
        order, low, down, stack = {root: 0}, {root: 0}, {root: node_current.get(root, 0.0)}, [(root, -1, 0)]
        while stack:
            node, via, position = stack.pop()
            if position < len(neighbours[node]):
                stack.append((node, via, position + 1))
                other, index = neighbours[node][position]
                if index == via:
                    continue
                if other not in order:
                    order[other] = low[other] = len(order)
                    down[other] = node_current.get(other, 0.0)
                    stack.append((other, index, 0))
                elif order[other] <= order[node]:
                    low[node] = min(low[node], order[other])
                    worst[index] = total
            elif stack:
                above = stack[-1][0]
                low[above] = min(low[above], low[node])
                down[above] += down[node]
                bridge = low[node] > order[above]
                worst[via] = max(worst[via],
                                 down[node] + node_current.get(above, 0.0) if bridge else total)
        if len(order) != len(neighbours):
            raise ValueError("the extracted network is not connected to its driver")
    return worst


def shape_currents(net: dict, node_current: dict[str, float]) -> list[tuple[dict, float]]:
    """[(routed shape, one-direction average A)]; raises ValueError when the net cannot be solved."""
    ends = sorted((x, y, current) for (_, _, x, y), current
                  in zip(net["elements"], element_currents(net, node_current)))
    columns, total, placed, result = [end[0] for end in ends], sum(node_current.values()), set(), []
    for shape in net["shapes"]:
        left, bottom, right, top = shape["box"]
        inside = [index for index in range(bisect_left(columns, left), bisect_right(columns, right))
                  if bottom <= ends[index][1] <= top]
        placed.update(inside)
        result.append((shape, max((ends[index][2] for index in inside), default=total)))
    if len(placed) != len(ends):
        raise ValueError("an extracted element ends outside the routed metal")
    return result


def judge(nets: list[dict], rate: float | None, capacitances: dict, loads: tuple[dict[str, float], set[str]],
          voltage: float | dict[str, float], limits: dict,
          shape_factor: float | None = None, constants: set[str] = frozenset()) -> tuple[list[dict], list[dict]]:
    """(one row per judged net with its worst segment, the nets left unmeasured with the reason).
    `voltage`: the swing of every net, or {net: swing}; a neighbour without one counts with the highest swing.
    `constants`: the nets without transitions of their own (constant_nets)."""
    port_loads, loaded_nets = loads
    unknown = sorted(port_loads.keys() - {pin["name"] for net in nets for pin in net["pins"]})
    if unknown:
        raise StepException(f"NOT_MEASURED: external load on {', '.join(unknown)}, which is on no signal net")
    rows, unmeasured = [], []
    with_rms = any("rms_A_per_unit" in limit for limit in limits.values())
    edges = {net["name"]: net["edge"] for net in nets if net["edge"]}
    fastest_edge = min(edges.values(), default=None)
    swings = voltage if isinstance(voltage, dict) else {net["name"]: voltage for net in nets}
    highest = max(swings.values(), default=0.0)
    pin_nets = {pin["name"]: net["name"] for net in nets for pin in net["pins"]}
    for net in nets:
        name = net["name"]
        try:
            if net["special_wires"]:
                raise ValueError("the net is routed with special wires, which are not in the extraction")
            if not net["shapes"]:
                if net["wire"] or net["elements"]:
                    raise ValueError("the net has a routed wire whose shapes were not read")
                rows.append({"net": name, "segments": 0})
                continue
            if net["use"] == "ANALOG":
                raise ValueError("the net is analog and its DC current is not known")
            for pin in net["pins"]:
                if pin["dc"]:
                    raise ValueError(f"pin {pin['name']} {pin['dc']}, so the net may carry a DC current "
                                     "that is not known")
            if name in loaded_nets:
                raise ValueError("the constraints set a load on the net itself, which is not modelled")
            if rate is None:
                raise ValueError("no clock is defined, so the net has no switching rate")
            if name not in swings:
                raise ValueError("a cell pin of the net has no supply voltage in Liberty")
            if name not in capacitances:
                raise ValueError("the net has routed metal and no extraction")
            pins = {pin["name"]: pin["node"] for pin in net["pins"]}

            def key(node):
                slash = node.rpartition(":")
                if node in pins:
                    return pins[node]
                if f"{slash[0]}/{slash[2]}" in pins:
                    return pins[f"{slash[0]}/{slash[2]}"]
                return "J" + slash[2] if slash[0] == name else None

            def owner(node):
                return node if node in edges else node.rpartition(":")[0]

            ground, coupling = capacitances[name]
            current: dict[str, float] = {}
            rms: dict[str, float] = {}
            if with_rms:
                if fastest_edge is None or shape_factor is None:
                    raise ValueError("no driver has a transition time, so the RMS current is not known")
                if name not in edges and any(pin["driver"] and pin["node"].startswith("B") for pin in net["pins"]):
                    raise ValueError("the input port has no transition time, so the RMS current is not known")

            def swing(node):
                slash = node.rpartition(":")
                return next((swings[other] for other in (node, slash[0], pin_nets.get(f"{slash[0]}/{slash[2]}"))
                             if other in swings), highest)

            def add(node, amount, mover=name, volts=0.0 if name in constants else swings[name]):
                charge = amount * volts
                current[node] = current.get(node, 0.0) + charge * rate
                if with_rms:
                    edge = edges.get(mover, fastest_edge)
                    rms[node] = rms.get(node, 0.0) + charge * math.sqrt(2 * rate * shape_factor / edge)

            for node, farad in ground.items():
                if key(node) is None:
                    raise ValueError(f"extraction node {node} is not on the net")
                add(key(node), farad)
            for first, second, farad in coupling:
                near, other = (first, second) if key(first) is not None else (second, first)
                if key(near) is None:
                    raise ValueError(f"extraction node {first} is not on the net")
                add(key(near), farad)  # its own transitions and the neighbour's
                add(key(near), farad, owner(other), swing(other))
            for pin in net["pins"]:
                if pin["load"] is None:
                    raise ValueError(f"pin {pin['name']} has no Liberty capacitance")
                add(pin["node"], (pin["load"] + port_loads.get(pin["name"], 0.0)))
            extracted = sum(ground.values()) + sum(farad for _, _, farad in coupling)
            if not all(map(math.isfinite, current.values())) or not (
                    0 < extracted < math.inf if name in constants else sum(current.values()) > 0):
                raise ValueError("the net has no finite extracted capacitance")
            worst = None
            squares = [amount for _, amount in shape_currents(net, rms)] if with_rms else []
            for index, (shape, amount) in enumerate(shape_currents(net, current)):
                layer, size, cuts = shape["layer"], shape["size"], shape["cuts"]
                limit = limits.get(layer.lower())
                if limit is None or not size > 0:
                    raise ValueError(f"the PDK states no average current limit for {layer}")
                allowed = limit["A_per_cut"] * cuts if "A_per_cut" in limit else limit["A_per_unit"] * size
                judged = [(amount, allowed, limit["basis"])]
                if "rms_A_per_unit" in limit:
                    judged.append((squares[index], limit["rms_A_per_unit"] * size, "LEF ACCURRENTDENSITY RMS"))
                for value, allowed, basis in judged:
                    percent = value / allowed * 100
                    if worst is None or percent > worst["utilization_pct"]:
                        worst = {"net": name, "segments": len(net["shapes"]), "rate_hz": rate,
                                 "voltage_v": swings[name],
                                 "layer": layer, "width_um_or_cut_area_um2": size, "cuts": cuts,
                                 "current_a": value, "limit_a": allowed, "limit": basis,
                                 "utilization_pct": percent}
            if with_rms:
                worst["edge_s"] = edges.get(name, fastest_edge)
                worst["edge_from"] = ("constant driver, only its neighbours move" if name in constants else
                                      "OpenSTA" if name in edges else "fastest transition of the design")
            rows.append(worst)
        except ValueError as exc:
            unmeasured.append({"net": name, "reason": str(exc)})
    return rows, unmeasured


class SignalCurrentReport(OpenROADStep):
    id = "VibeIC.SignalCurrentReport"
    name = "Signal-net current density"
    long_name = name
    inputs = [DesignFormat.ODB]
    outputs = []
    config_vars = OpenROADStep.config_vars + RCX_RULESETS

    def get_script_path(self):
        return str(Path(__file__).with_name("signal_net_currents.tcl"))

    def run(self, state_in, **kwargs):
        root, corner = Path(self.step_dir).resolve(), self.config["DEFAULT_CORNER"]
        rules = self.toolbox.filter_views(self.config, self.config["RCX_RULESETS"])
        lefs = self.toolbox.filter_views(self.config, self.config["TECH_LEFS"], timing_corner="nom_")
        if len(rules) != 1 or len(lefs) != 1:
            raise StepException(f"NOT_MEASURED: signal-net EM needs one extraction rule file for {corner} "
                                "and the nominal PDK technology LEF")
        limits, unjudged = current_limits_by_kind(Path(lefs[0]).read_text(), self.config["PDK"])
        from flow_power_basis import corner_libraries
        from libparse import LibertyParser
        cells = {key: self.config.get(key) for key in ("CELL_LIBS", "LIB")}
        core = 0.0  # the corner's core supply: a macro library may exist at a lower voltage only
        supplies: dict[str, float] = {}
        roles: dict[str, str] = {}
        for path in corner_libraries(self.config, corner):
            with (gzip.open if str(path).endswith(".gz") else open)(path, "rt") as stream:
                library = LibertyParser(stream).ast
            if path in corner_libraries(cells, corner):
                core = max(core, float(_attributes(library).get("nom_voltage", 0)))
            for pin, value in pin_supplies(library).items():
                supplies[pin] = max(value, supplies.get(pin, 0.0))
            for pin, role in pin_roles(library).items():
                roles[pin] = role if roles.get(pin, role) == role else "other"
        with_rms = any("rms_A_per_unit" in limit for limit in limits.values())
        if not supplies:
            raise StepException(f"NOT_MEASURED: supply voltage is missing for {corner}")
        kwargs, env = self.extract_env(kwargs)
        shape_factor = edge_shape([Path(path).read_text() for path in corner_libraries(self.config, corner)]
                                  ) if with_rms else None
        files = {name: root / name for name in ("signal_nets.tsv", "signal_nets.spef", "signal_nets.sdc")}
        for path in files.values():
            path.unlink(missing_ok=True)
        env.update(RCX_RULESET=str(rules[0]), SIGNAL_EM_NETS=str(files["signal_nets.tsv"]),
                   SIGNAL_EM_SPEF=str(files["signal_nets.spef"]), SIGNAL_EM_SDC=str(files["signal_nets.sdc"]),
                   SIGNAL_EM_EDGES=str(int(with_rms)))
        views, metrics = super().run(state_in, env=env, corners=[corner], **kwargs)
        nets, fastest = read_nets(files["signal_nets.tsv"].read_text())
        swings, constants = net_swings(nets, supplies, core), constant_nets(nets, roles)
        rows, unmeasured = judge(nets, fastest, read_capacitances(files["signal_nets.spef"].read_text()),
                                 external_loads(files["signal_nets.sdc"].read_text()), swings, limits,
                                 shape_factor, constants)
        routed = [row for row in rows if row["segments"]]
        routed.sort(key=lambda row: -row["utilization_pct"])
        fields = ["net", "segments", "rate_hz", "voltage_v", "layer", "width_um_or_cut_area_um2", "cuts",
                  "current_a", "limit_a", "limit", "utilization_pct", *(["edge_s", "edge_from"] if with_rms else [])]
        with (root / "signal_em.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            writer.writerows(routed)
        over = [row for row in routed if row["utilization_pct"] > 100]
        summary = {"corner": corner, "voltages_v": sorted(set(swings.values())), "fastest_clock_hz": fastest,
                   "signal_nets": len(nets), "judged_nets": len(routed),
                   "judged_segments": sum(row["segments"] for row in routed),
                   "nets_without_routed_metal": [row["net"] for row in rows if not row["segments"]],
                   "constant_nets": {row["net"]: row["utilization_pct"] for row in routed if row["net"] in constants},
                   "unmeasured_nets": unmeasured, "limits": limits, "published_limits_not_judged": unjudged,
                   "limits_not_published": [kind for kind in ("RMS", "PEAK")
                                            if not any(item.endswith(kind) for item in unjudged)
                                            and not (kind == "RMS" and with_rms)],
                   **({"rms_edge_shape_factor": shape_factor, "nets_at_the_fastest_edge": [
                       row["net"] for row in routed if row["edge_from"].startswith("fastest")]} if with_rms else {}),
                   "violations": over, "worst": routed[:20]}
        (root / "signal_em.json").write_text(json.dumps(summary, indent=2) + "\n")
        result = {"signal_em_judged_nets": len(routed), "signal_em_judged_segments": summary["judged_segments"],
                  "signal_em_constant_nets": len(summary["constant_nets"]),
                  "signal_em_unmeasured_nets": len(unmeasured)}
        complete = bool(routed) and not unmeasured and not unjudged
        if complete or over:
            result.update(em_violations=len(over), em_worst_utilization_pct=routed[0]["utilization_pct"])
        elif routed:
            result["signal_em_partial_worst_utilization_pct"] = routed[0]["utilization_pct"]
        return views, {**metrics, **result}


def measure_corners(step: Step, state_in, corners, temperatures, basis, derating, design_temperature) -> dict:
    """``signal_em_*`` metrics over the supply-analysis corners, judged as the supply nets are."""
    from flow_ir_corners import _run_native
    measured, metrics = {}, {}
    for corner in corners:
        directory = Path(step.step_dir).resolve() / corner / "signal_nets"
        directory.mkdir(parents=True, exist_ok=True)
        try:
            emitted = _run_native(step, SignalCurrentReport, step.config.copy(DEFAULT_CORNER=corner),
                                  state_in, {}, directory)[0]
        except (StepException, StepError) as exc:
            step.warn(f"Signal-net EM is not measured at {corner}: {exc}")
            continue
        for name, value in emitted.items():
            if name.startswith("em_"):
                measured[f"{name}__corner:{corner}"] = value
                metrics[f"signal_{name}__corner:{corner}"] = value
            elif name.startswith("signal_em_"):
                metrics[f"{name}__corner:{corner}"] = value
    judged = judge_em_corners(measured, corners, temperatures, basis, derating, design_temperature)
    for name in ("em_violations", "em_worst_utilization_pct", "em_derated_worst_utilization_pct"):
        if name in judged:
            metrics[f"signal_{name}"] = judged[name]
    return metrics
