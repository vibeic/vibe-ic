"""First-stage synchroniser flops in SDF gate-level simulation (convention).

flow/rtl_conventions.json#gls_synchroniser_first_stage. The first flop of a
two-flop synchroniser that samples an input the design declares asynchronous
can violate its D setup/hold window by construction; its cell model's
notifier then drives X. For the D-pin $setup/$hold checks of exactly those
flops the simulator keeps running and reporting each check but leaves the
notifier unchanged (vvp -tchk-notifier-off, "instance pin" lines), so the flop
takes the newly sampled value. Reset recovery/removal, clock width/period and
every other flop keep their notifiers, so a failure to synchronise or a reset
violation still shows. AMD UG900 disables X propagation for such registers
differently (the previous value is retained) and warns that simulation may not
match silicon; the convention discloses both.

The flop set is evidence, never a name: only the records the
implemented-netlist CDC row wrote in its cdc.json `async_input_synchronisers`
(an L9 port declared ``timing_class: asynchronous``, captured by exactly one
flop in the domain, whose Q feeds only the D of one second-stage flop), from a
CDC row that PASSed with a complete traversal. Each record is bound to the
simulated netlist structurally. On the chip route the CDC row records the
pins it found through the elaborated pad and the D-pin setup/hold groups must
reference only the capture clock in shipped Liberty. For other records the
binder derives the data pin through single-input cells. In either case the
first-stage output must feed only the recorded second stage. On a full-scan
chip whose CDC row adopted its functional-mode overlay, an instance pin is set
aside before that check only when the row's two listed Yosys graphs show it
reads its net with the mode pin untied and not with the pin at its documented
value (a scan-in pin); the simulated readers must equal the untied graph's, and
anything else leaves main's result. Bus ports do not
bind. Without that
evidence nothing is exempted. A simulator without the option prints no
acknowledgement; the run is then exactly the unexempted run and is reported so.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

CONVENTION = "flow/rtl_conventions.json#gls_synchroniser_first_stage"
CDC_ROW = "implemented_netlist_cdc_and_rdc"
OPTION = "-tchk-notifier-off="
_INFO_PREFIX = "TCHK INFO: notifier off"
_INFO_RE = re.compile(re.escape(_INFO_PREFIX) + r" for (\d+) \$setup/\$hold check\(s\) in (\d+) of (\d+) "
                      r"listed instance\(s\) from (.+)")
_ERROR_RE = re.compile(r"^TCHK ERROR: (.+)$", re.M)
VIOLATION_PREFIX = "Timing violation:"
_VIOLATION_RE = re.compile(r"^\s*\$(setup|hold)\s+at\s+[^,]+,\s+"
                           r"interval=\S+\s+limit=[^,]+,\s+[^,]+:\d+,\s+"
                           r"scope=([^\n]+?)\s+\(notifier off\)[ \t]*(?=\n|$)")
_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_INSTANCE_RE = re.compile(r"^\s*([A-Za-z_][\w$]*)\s+(\\\S+|[A-Za-z_][\w$]*)\s*\((.*?)\)\s*;",
                          re.MULTILINE | re.DOTALL)
_CONN_RE = re.compile(r"\.\s*(\\\S+|[A-Za-z_][\w$]*)\s*\(\s*([^()]*?)\s*\)")
_PORT_NAME = r"(?:\\\S+|[A-Za-z_][\w$]*)"
_OUTPUT_PORT_DECL = re.compile(
    r"\b(?:output|inout)\b\s*"
    r"(?:(?:reg|wire|logic|signed|unsigned|var|bit|byte|shortint|int|longint|integer|time)\b\s*)*"
    r"(?:(?:[A-Za-z_]\w*::)+[A-Za-z_]\w*\s+)?"
    r"(?:(\[[^\]]*\])\s*)?"
    rf"({_PORT_NAME}(?:\s*,\s*(?!(?:input|output|inout)\b){_PORT_NAME})*)")
_SUPPLIES = {"VDD", "VSS", "VNW", "VPW", "VPWR", "VGND", "VPB", "VNB", "vccd1", "vssd1", "vdd", "vss"}


def label() -> str:
    path = Path(__file__).resolve().parent.parent / "flow" / "rtl_conventions.json"
    try:
        return json.loads(path.read_text())["gls_synchroniser_first_stage"]["label"]
    except (OSError, ValueError, KeyError):
        return "first-stage synchroniser D-pin notifier off in SDF GLS (convention)"


def _plain(name: str) -> str:
    name = name.strip()
    return name[1:].rstrip() if name.startswith("\\") else name


def _unique_members(pairs):
    members = {}
    for key, value in pairs:
        if key in members:
            raise ValueError(f"duplicate CDC JSON member {key!r}")
        members[key] = value
    return members


def qualified_first_stages(project: Path) -> Dict[str, object]:
    """The CDC row's qualified first-stage records, or why there are none."""
    result_path = Path(project) / "steps" / CDC_ROW / "result.json"
    try:
        result = json.loads(result_path.read_text(), object_pairs_hook=_unique_members)
        if not isinstance(result, dict):
            raise ValueError("invalid CDC result")
    except (OSError, ValueError):
        return {"records": [], "reason": f"no {CDC_ROW} result"}
    if result.get("status") != "PASS":
        return {"records": [], "reason": f"{CDC_ROW} is {result.get('status')}, not PASS",
                "cdc_result": str(result_path)}
    paths = result.get("reports")
    if not isinstance(paths, list):
        paths = []
    reports = [Path(p) for p in paths if isinstance(p, str) and p.endswith("cdc.json")]
    report = next((p for p in reports if p.is_file()), None)
    if report is None:
        return {"records": [], "reason": f"{CDC_ROW} cdc.json is not available",
                "cdc_result": str(result_path), "report_missing": True}
    try:
        document = json.loads(report.read_text(), object_pairs_hook=_unique_members)
        section = document.get("async_input_synchronisers") if isinstance(document, dict) else None
    except (OSError, ValueError):
        section = {}
    if not isinstance(section, dict) or section.get("traversal_complete") is not True:
        return {"records": [], "reason": "the CDC record has no complete asynchronous-input traversal",
                "cdc_result": str(result_path), "cdc_report": str(report)}
    roster = section.get("synchronisers")
    if not isinstance(roster, list):
        roster = []
    records = []
    seen = set()
    for record in roster:
        if not isinstance(record, dict) or not record.get("stage1_cell"):
            continue
        cell = record.get("stage1_instance") or record["stage1_cell"]
        if not isinstance(cell, str):
            continue
        if _plain(cell) in seen:
            return {"records": [], "reason": "the CDC report repeats a first-stage instance",
                    "cdc_result": str(result_path), "cdc_report": str(report)}
        seen.add(_plain(cell))
        stage2 = record.get("stage2_cells")
        if isinstance(stage2, list) and len(stage2) == 1 and record.get("declaration_sources"):
            records.append(record)
    return {"records": records, "reason": None if records else
            "the CDC row qualified no synchroniser on a declared asynchronous input",
            "cdc_result": str(result_path), "cdc_report": str(report),
            "cdc_netlist": section.get("netlist"),
            "declaration": section.get("declaration"), "cdc_rejected": section.get("rejected", []),
            **_functional_mode(result, paths, report)}


_MODE_RE = re.compile(r"Functional-mode analysis used with ([A-Za-z_][A-Za-z0-9_$]*) = ([01])\.")


def _functional_mode(result, paths, report) -> dict:
    """The adopted Step 67 functional-mode overlay: its mode and listed graphs."""
    detail = result.get("detail")
    if not isinstance(detail, str):
        return {}
    modes = _MODE_RE.findall(detail)
    graphs = [p for p in paths if isinstance(p, str) and p.endswith(".json") and Path(p) != report]
    if len(modes) != 1:
        return {}
    if len(graphs) < 2:
        # Older functional-mode results published only the normalized graph.
        # A resumed GLS needs the producer to publish the two pin graphs.
        legacy = report.parent.name == "functional_mode" and graphs == [str(report.with_name("graph.json"))]
        return {"legacy_functional_mode": True} if legacy else {}
    return {"cdc_functional_mode": {"pin": modes[0][0], "value": int(modes[0][1]), "graphs": graphs}}


def _instances(netlist_text: str) -> Dict[str, Dict[str, str]]:
    return {_plain(m[2]): {_plain(pin): _plain(net) for pin, net in _CONN_RE.findall(m[3]) if net.strip()}
            for m in _INSTANCE_RE.finditer(netlist_text)}


def chip_pin_scope(graph, mapped, library_cells, flop, index):
    """Map the elaborated flop's bit identities back to shipped Liberty pins."""
    from _cdc_netlist import netlist_instance
    from cdc_signoff import _attr, _groups, _text

    instance = netlist_instance(flop.name)
    master, conns = mapped.get(instance, (None, {}))
    cells = library_cells.get(master, [])
    if len(cells) != 1:
        return None
    pins = [pin for pin in _groups(cells[0], "pin") if pin.args]
    names = [_text(pin.args[0]) for pin in pins]
    if len(names) != len(set(names)):
        return None

    def matching(bit, direction):
        return [pin for pin, name in zip(pins, names)
                if name in conns and _attr(pin, "direction") == direction
                and graph.named_bits.get(f"{instance}.{name}") == [bit]]

    data = matching(flop.d[index], "input")
    clock = matching(flop.clk, "input")
    if len(data) != 1 or len(clock) != 1 or data == clock:
        return None
    clock_name = _text(clock[0].args[0])
    groups = _groups(data[0], "timing")
    types = [[_text(item.value) for item in group.children if item.id == "timing_type"]
             for group in groups]
    if any(len(kind) > 1 for kind in types):
        return None
    checks = [group for group, kind in zip(groups, types)
              if kind and kind[0].startswith(("setup_", "hold_"))]
    if not checks or any([_text(item.value) for item in group.children if item.id == "related_pin"]
                         != [clock_name] for group in checks):
        return None
    return {"stage1_data_pin": _text(data[0].args[0]), "stage1_clock_pin": clock_name}


def _tie_off_nets(netlist_text: str, ports: set, models=()) -> frozenset:
    """Internal two-pin nets joining a constant driver to one model input."""
    from _specrtl_common import _PORT_DECL
    from sdf_gate_sim import _MODULE_BODY_RE, strip_comments

    if not models:
        return frozenset()
    connections = defaultdict(list)
    single_pins = []
    for instance in _INSTANCE_RE.finditer(netlist_text):
        pins = [(_plain(pin), _plain(net)) for pin, net in _CONN_RE.findall(instance[3]) if net.strip()]
        for pin, net in pins:
            connections[net].append((instance[1], pin))
        if len(pins) == 1:
            pin, net = pins[0]
            single_pins.append((instance[1], pin, net))
    candidates = [(cell, pin, net) for cell, pin, net in single_pins
                  if len(connections[net]) == 2 and net not in ports
                  and net.partition("[")[0].rstrip() not in ports]
    cell_types = {cell for _, _, net in candidates for cell, _ in connections[net]}
    inputs = {}
    outputs = {}
    duplicates = set()
    for path in models:
        try:
            source = strip_comments(Path(path).read_text())
        except (OSError, UnicodeError):
            continue
        for kind, cell, body in _MODULE_BODY_RE.findall(source):
            if kind != "module" or cell not in cell_types:
                continue
            if cell in outputs:
                duplicates.add(cell)
            inputs[cell] = {
                name.strip() for declaration in _PORT_DECL.finditer(body) if declaration[1] == "input"
                for name in declaration[3].split(",")
            }
            outputs[cell] = set() if re.search(r"\binput\b", body) else {
                name.strip() for declaration in _PORT_DECL.finditer(body) if declaration[1] == "output"
                for name in declaration[3].split(",")
            }
    return frozenset(net for cell, pin, net in candidates
                     if cell not in duplicates and pin in outputs.get(cell, ())
                     and any(load_cell not in duplicates and load_pin in inputs.get(load_cell, ())
                             for load_cell, load_pin in connections[net]))


def data_pin(netlist_text: str, instance: str, port: str, depth: int = 8, *,
             tied: frozenset = frozenset()) -> Optional[str]:
    """The one pin reaching the port through single-input cells."""
    cells = _instances(netlist_text)
    pins = cells.get(instance)
    if not pins:
        return None
    by_net: Dict[str, List[Tuple[str, Dict[str, str]]]] = {}
    for name, conns in cells.items():
        for net in set(conns.values()):
            by_net.setdefault(net, []).append((name, conns))

    def reaches(net: str) -> bool:
        seen, frontier = {net}, [net]
        for _ in range(depth + 1):
            if port in frontier:
                return True
            following = []
            for current in frontier:
                for name, conns in by_net.get(current, ()):
                    if name == instance:
                        continue
                    signals = _signal_nets(conns, tied)
                    if len(signals) == 2 and current in signals:
                        other = next(iter(signals - {current}))
                        if other not in seen:
                            seen.add(other)
                            following.append(other)
            frontier = following
        return False

    found = [pin for pin, net in pins.items() if net not in _SUPPLIES and reaches(net)]
    return found[0] if len(found) == 1 else None


def _signal_nets(conns: Dict[str, str], tied: frozenset = frozenset()) -> set:
    return {n for n in conns.values() if n not in _SUPPLIES and not re.fullmatch(r"\d*'[bh][01xz]+|[01]", n)} - tied


def feeds_only(netlist_text: str, instance: str, data: str, stage2: str, *,
               tied: frozenset = frozenset()) -> bool:
    """Exactly one non-data pin of `instance` reaches, through single-input
    cells, exactly one reader: `stage2` (the first stage's Q feeds only
    the second stage in the simulated netlist)."""
    from _specrtl_common import _PORT_DECL
    from sdf_gate_sim import strip_comments

    cells = _instances(netlist_text)
    pins = cells.get(instance)
    if not pins or stage2 not in cells:
        return False
    by_net: Dict[str, List[str]] = {}
    for name, conns in cells.items():
        for net in set(conns.values()):
            by_net.setdefault(net, []).append(name)

    inputs = {_plain(name) for decl in re.findall(r"\binput\b\s*(?:wire\s*)?(?:\[[^\]]*\]\s*)?([^;]+);", netlist_text)
              for name in decl.split(",")}
    source = strip_comments(netlist_text)
    output_ports = {name.strip(): declaration[2]
                    for declaration in _PORT_DECL.finditer(source)
                    if declaration[1] in {"output", "inout"}
                    for name in declaration[3].split(",")}
    escaped_outputs = {_plain(name): width
                       for width, names in _OUTPUT_PORT_DECL.findall(source)
                       for name in re.findall(_PORT_NAME, names) if name.startswith("\\")}

    def terminals(net: str) -> Optional[set]:
        """Readers reached through single-input cells, or None upon reaching an input."""
        seen_nets, seen_cells, found, frontier = {net}, {instance}, set(), [net]
        while frontier:
            current = frontier.pop()
            if current in inputs:
                return None
            bus, bit, _ = current.partition("[")
            escaped_bus, escaped_bit, _ = current.rpartition("[")
            if (current in output_ports or (bit and output_ports.get(bus.rstrip()))
                    or current in escaped_outputs
                    or (escaped_bit and escaped_outputs.get(escaped_bus.rstrip()))):
                found.add(("port", current))
            for name in by_net.get(current, ()):
                if name in seen_cells:
                    continue
                seen_cells.add(name)
                signals = _signal_nets(cells[name], tied)
                if len(signals) == 2 and current in signals:
                    other = next(iter(signals - {current}))
                    if other not in seen_nets:
                        seen_nets.add(other)
                        frontier.append(other)
                else:
                    found.add(name)
        return found

    # The output (Q) is the one non-data pin whose net reaches no input port:
    # clock and reset pins trace back to their ports. It must reach only stage 2.
    driven = {pin: terminals(net) for pin, net in pins.items() if pin != data and net not in _SUPPLIES}
    outputs = [found for found in driven.values() if found is not None]
    return len(outputs) == 1 and outputs[0] == {stage2}


def instance_path(tb_module: str, dut_instance: str, cell: str) -> str:
    leaf = cell if _SIMPLE.fullmatch(cell) else "\\" + cell + " "
    return f"{tb_module}.{dut_instance.lstrip(chr(92)).strip()}.{leaf}"


def bind(selection: Dict[str, object], netlist_text: str, netlist_path: Optional[Path],
         models=()) -> Dict[str, object]:
    """Main's binding, then the functional-mode overlay for records it left unbound."""
    base = _bind_base(selection, netlist_text, netlist_path, models)
    mode = selection.get("cdc_functional_mode")
    if not mode or not base["unbound"]:
        return base
    try:
        graphs = [_graph(path) for path in mode["graphs"]]
        rows, changed = [], False
        for record in selection["records"]:
            one = _bind_base({"records": [record]}, netlist_text, netlist_path, models)
            row = (one["records"] or one["unbound"])[0]
            if not row["gls_data_pin"]:
                found = _overlay_bind(row, mode, graphs, netlist_text, netlist_path, models)
                if found is not None:
                    row, changed = found, True
            rows.append(row)
    except Exception:
        return base
    if not changed:
        return base
    return {**base, "records": [r for r in rows if r["gls_data_pin"]],
            "unbound": [r for r in rows if not r["gls_data_pin"]], "reason": selection.get("reason")}


def _strict_json(text: str):
    def refuse(value):
        raise ValueError(f"non-finite JSON number {value}")
    return json.loads(text, object_pairs_hook=_unique_members, parse_constant=refuse)


@lru_cache(maxsize=4)
def _graph_at(path: str, stamp: Tuple[int, int]) -> Dict[str, object]:
    from _cdc_netlist import netlist_instance

    tops = [(name, module) for name, module in _strict_json(Path(path).read_text())["modules"].items()
            if str(module.get("attributes", {}).get("top", "0")).strip("0")]
    if len(tops) != 1:
        raise ValueError(f"{path}: not exactly one top module")
    top, module = tops[0]
    pins: Dict[Tuple[str, str], list] = {}
    for net in module["netnames"].values():
        parts = str(net.get("attributes", {}).get("hdlname", "")).split(" ")
        if len(parts) == 2 and all(parts):
            if tuple(parts) in pins:
                raise ValueError(f"{path}: repeated instance pin {parts}")
            pins[tuple(parts)] = list(net["bits"])
    readers, drivers, read_arcs = defaultdict(set), defaultdict(set), defaultdict(set)
    for name, cell in module["cells"].items():
        owner = netlist_instance(name)
        owner = owner if owner != name else None
        for port, bits in cell["connections"].items():
            direction = cell["port_directions"][port]
            for bit in bits:
                if type(bit) is int:
                    (readers if direction == "input" else drivers)[bit].add(owner)
                    if direction == "input":
                        select = tuple(cell["connections"].get("S", ())) if cell["type"] == "$_MUX_" else ()
                        read_arcs[owner, bit].add((port, select))
    masters = {name: cell["attributes"]["module"] for name, cell in module["cells"].items()
               if cell["type"] == "$scopeinfo" and cell.get("attributes", {}).get("module")}
    return {"path": path, "top": top, "ports": module["ports"], "pins": pins, "masters": masters,
            "nets": {name: net["bits"] for name, net in module["netnames"].items()},
            "readers": dict(readers), "drivers": dict(drivers), "read_arcs": dict(read_arcs),
            "port_bits": {bit for port in module["ports"].values() for bit in port["bits"]}}


def _graph(path: str) -> Dict[str, object]:
    stat = Path(path).stat()
    return _graph_at(str(path), (stat.st_mtime_ns, stat.st_size))


def _pin_bit(graph, instance: str, pin: str):
    bits = graph["pins"].get((instance, pin))
    return bits[0] if bits and len(bits) == 1 and type(bits[0]) is int else None


def _graph_readers(graph, bit: int, first: str) -> Optional[set]:
    """Instance pins of other cells on `bit`, or None when a reader is unexplained."""
    found = {key for key, bits in graph["pins"].items() if bits == [bit] and key[0] != first}
    owners = graph["readers"].get(bit, set()) - {first}
    if bit in graph["port_bits"] or any(o is None or all(i != o for i, _ in found) for o in owners):
        return None
    return found


def _without(text: str, connections: set) -> str:
    """The netlist with the given (instance, pin) connections left open."""
    def instance(m):
        drop = {pin for name, pin in connections if name == _plain(m[2])}
        if not drop:
            return m[0]
        body = _CONN_RE.sub(lambda c: f".{c[1]} ()" if _plain(c[1]) in drop else c[0], m[3])
        return m[0][:m.start(3) - m.start(0)] + body + m[0][m.end(3) - m.start(0):]
    return _INSTANCE_RE.sub(instance, text)


def _overlay_bind(record, mode, graphs, netlist_text, netlist_path, models) -> Optional[dict]:
    """Bind one record BASE left unbound, setting aside the instance pins that
    Step 67's two Yosys graphs show read a net only with the mode pin untied."""
    from _specrtl_common import _PORT_DECL
    from sdf_gate_sim import strip_comments

    chip = "stage1_data_pin" in record
    source = strip_comments(netlist_text) if chip else netlist_text
    cells = _instances(source)
    first, port = record["gls_instance"], record["port"]
    second = (record.get("stage2_instances") or record["stage2_cells"])[0]
    pins = cells.get(first)
    if not pins or second not in cells:
        return None
    # The data pin BASE would bind on the simulated netlist as it is.
    if chip:
        declarations = list(_PORT_DECL.finditer(source))
        ports = {name.strip() for declaration in declarations for name in declaration[3].split(",")}
        data = record["stage1_data_pin"]
        if data != data_pin(source, first, port, tied=_tie_off_nets(source, ports, models)):
            return None
    else:
        data = data_pin(netlist_text, first, port)
        if not data:
            return None
    # The two graphs: the untied one and the one with the mode pin at its documented value.
    held = [g for g in graphs if all((first, pin) in g["pins"] for pin in pins if pins[pin] not in _SUPPLIES)]
    untied = [g for g in held if g["ports"].get(mode["pin"], {}).get("direction") == "input"
              and len(g["ports"][mode["pin"]]["bits"]) == 1 and type(g["ports"][mode["pin"]]["bits"][0]) is int]
    tied = [g for g in held if g["ports"].get(mode["pin"], {}).get("bits") == [str(mode["value"])]]
    if (len(untied) != 1 or len(tied) != 1 or untied[0]["top"] != tied[0]["top"]
            or not re.search(rf"\bmodule\s+{re.escape(untied[0]['top'])}\b", source)):
        return None
    untied, tied = untied[0], tied[0]
    outputs = {g["path"]: [pin for pin in pins if pin != data and pins[pin] not in _SUPPLIES
                           and (bit := _pin_bit(g, first, pin)) is not None and first in g["drivers"].get(bit, ())]
               for g in (untied, tied)}
    if len(outputs[untied["path"]]) != 1 or outputs[untied["path"]] != outputs[tied["path"]]:
        return None
    output = outputs[untied["path"]][0]
    net, bit, functional_bit = pins[output], _pin_bit(untied, first, output), _pin_bit(tied, first, output)
    untied_readers, tied_readers = _graph_readers(untied, bit, first), _graph_readers(tied, functional_bit, first)
    simulated = {(name, pin) for name, conns in cells.items() if name != first
                 for pin, value in conns.items() if value == net}
    if untied_readers is None or untied_readers != tied_readers or simulated != untied_readers:
        return None
    set_aside = {(name, pin) for name, pin in untied_readers
                 if name in untied["readers"].get(bit, ()) and name not in tied["readers"].get(functional_bit, ())}
    # The first stage's own inputs that only the untied graph reads (its scan-in).
    for pin in pins:
        if pin in (data, output) or pins[pin] in _SUPPLIES:
            continue
        bits = untied["pins"][(first, pin)], tied["pins"][(first, pin)]
        if any(len(b) != 1 for b in bits):
            return None
        if (type(bits[0][0]) is int and first in untied["readers"].get(bits[0][0], ())
                and first not in tied["readers"].get(bits[1][0], ())):
            set_aside.add((first, pin))
    if not set_aside:
        return None
    # The cut must describe the simulated cells, not a same-named scan
    # successor with different semantics or a pair with a different clock.
    masters = {_plain(m[2]): m[1] for m in _INSTANCE_RE.finditer(source)}
    affected = {first, second} | {name for name, _ in set_aside}
    if any(g["masters"].get(name) != masters[name] for g in (untied, tied) for name in affected):
        return None
    for name in (first, second):
        if any(untied["nets"].get(non_supply_net) != untied["pins"].get((name, pin), ())
               for pin, non_supply_net in cells[name].items() if non_supply_net not in _SUPPLIES):
            return None
    # A missing functional reader alone does not prove that its input was
    # disabled by the scan mode. Confirm how the original graph reads it.
    select = tuple(untied["ports"][mode["pin"]]["bits"])
    inactive_input = "B" if mode["value"] == 0 else "A"
    # Check the select connection for each affected mux against the netlist
    # being simulated. A stale graph can have the same Q-reader roster.
    for name in {name for name, _ in set_aside}:
        # A missing reader does not prove that its scan mux was folded if
        # the functional graph also lost that instance's output driver.
        driven_pins = {
            pin for pin in cells[name]
            if name in untied["drivers"].get(_pin_bit(untied, name, pin), ())
        }
        if not driven_pins or any(
            name not in tied["drivers"].get(_pin_bit(tied, name, pin), ())
            for pin in driven_pins
        ):
            return None
        select_pins = [pin for pin in cells[name] if (_pin_bit(untied, name, pin),) == select]
        if not select_pins or any(
            untied["nets"].get(cells[name][pin]) != list(select) for pin in select_pins
        ):
            return None
    for name, pin in set_aside:
        raw_bit = _pin_bit(untied, name, pin)
        expected_port = "S" if (raw_bit,) == select else inactive_input
        if untied["read_arcs"].get((name, raw_bit)) != {(expected_port, select)}:
            return None
    original = {k: v for k, v in record.items() if k not in ("gls_instance", "gls_data_pin")}
    trial = _bind_base({"records": [original]}, _without(source, set_aside), netlist_path, models)
    if [r["gls_data_pin"] for r in trial["records"]] != [data]:
        return None
    return {**trial["records"][0],
            "gls_functional_mode": {"pin": mode["pin"], "value": mode["value"],
                                    "untied_graph": untied["path"], "functional_graph": tied["path"],
                                    "set_aside": [f"{name}.{pin}" for name, pin in sorted(set_aside)]}}


def _bind_base(selection: Dict[str, object], netlist_text: str, netlist_path: Optional[Path],
               models=()) -> Dict[str, object]:
    """Bind each record to the simulated netlist; unbound records are not exempted."""
    from _specrtl_common import _PORT_DECL
    from sdf_gate_sim import strip_comments

    bound, unbound = [], []
    scalar_inputs = None
    for record in selection.get("records", []):
        cell = record.get("stage1_instance") or record["stage1_cell"]
        if "stage1_data_pin" in record:
            if scalar_inputs is None:
                source = strip_comments(netlist_text)
                declarations = list(_PORT_DECL.finditer(source))
                scalar_inputs = {name.strip() for declaration in declarations
                                 if declaration[1] in {"input", "inout"} and declaration[2] is None
                                 for name in declaration[3].split(",")}
                ports = {name.strip() for declaration in declarations for name in declaration[3].split(",")}
                tied = _tie_off_nets(source, ports, models)
            data = record.get("stage1_data_pin")
            clock = record.get("stage1_clock_pin")
            pins = _instances(source).get(cell, {})
            pin = data if (record["port"] in scalar_inputs
                           and all(isinstance(name, str) and name in pins for name in (data, clock))
                           and data != clock
                           and data == data_pin(source, cell, record["port"], tied=tied)) else None
        else:
            pin = data_pin(netlist_text, cell, record["port"])
        stage2 = (record.get("stage2_instances") or record["stage2_cells"])[0]
        if pin:
            single_stage2 = (feeds_only(source, cell, pin, stage2, tied=tied)
                             if "stage1_data_pin" in record else feeds_only(netlist_text, cell, pin, stage2))
            if not single_stage2:
                pin = None  # the simulated netlist does not show the recorded single second stage
        (bound if pin else unbound).append({**record, "gls_instance": cell, "gls_data_pin": pin})
    return {**selection, "records": bound, "unbound": unbound,
            "gls_netlist": str(netlist_path) if netlist_path else None,
            "reason": selection.get("reason") or (None if bound else
                      "no qualified first stage could be bound to a data pin of the simulated netlist")}


def write_list(records: List[dict], tb_module: str, dut_instance: str, path: Path) -> List[str]:
    lines, names = [], []
    for r in records:
        name = instance_path(tb_module, dut_instance, r["gls_instance"])
        lines.append(f"# {r['port']}[{r['port_bit_index']}] -> {r['stage1_label']} -> {', '.join(r['stage2_labels'])}\n"
                     f"{name} {r['gls_data_pin']}\n")
        names.append(name)
    path.write_text("".join(lines))
    return names


def observe(transcript: str, selection: Dict[str, object], names: List[str],
            list_path: Optional[Path]) -> Dict[str, object]:
    """What the simulator applied and what the relieved first stages saw."""
    acknowledgements = re.findall(rf"^{re.escape(_INFO_PREFIX)}[^\n]*", transcript, re.M)
    info = _INFO_RE.fullmatch(acknowledgements[0]) if len(acknowledgements) == 1 else None
    row = {"convention": CONVENTION, "label": label(),
           "cdc_result": selection.get("cdc_result"), "cdc_report": selection.get("cdc_report"),
           "cdc_netlist": selection.get("cdc_netlist"), "gls_netlist": selection.get("gls_netlist"),
           "instances": [{"instance": name, "data_pin": record["gls_data_pin"], "cdc_record": record}
                         for name, record in zip(names, selection.get("records", []))],
           "unbound": selection.get("unbound", []), "list": str(list_path) if list_path else None}
    if not names:
        row.update(applied=False, reason=selection.get("reason"))
    elif not acknowledgements:
        row.update(applied=False, reason="the simulator does not support -tchk-notifier-off; "
                                         "every notifier stayed in force")
    elif (not info or info[4] != str(list_path)
          or not int(info[1]) >= int(info[2]) == int(info[3]) == len(names)):
        row.update(applied=False, reason="the simulator did not acknowledge the current first-stage list")
    else:
        checks, done, listed, _file = info.groups()
        # The native marker is emitted only after vvp binds the list's data pin
        # to a standalone setup/hold check. Match the same bound scope here.
        bound = {name.strip(): record["gls_data_pin"]
                 for name, record in zip(names, selection.get("records", []))}
        violations = [match[1] for record in transcript.split(VIOLATION_PREFIX)[1:]
                      if (match := _VIOLATION_RE.match(record)) and bound.get(match[2].strip())]
        row.update(applied=True, notifier_off_checks=int(checks), instances_applied=int(done),
                   instances_listed=int(listed), errors=_ERROR_RE.findall(transcript),
                   first_stage_violations=len(violations),
                   first_stage_violation_kinds=sorted(set(violations)))
    return row


def row_disclosure(native_steps: List[dict]) -> Tuple[Dict[str, int], str]:
    """Row-level metrics and detail sentence for the runs that applied the convention."""
    applied = [r["synchroniser_first_stage"] for r in native_steps
               if (r.get("synchroniser_first_stage") or {}).get("applied")]
    if not applied:
        return {}, ""
    flops = sorted({f"{i['cdc_record']['gls_instance']} {i['data_pin']}" for row in applied for i in row["instances"]})
    count = sum(row["first_stage_violations"] for row in applied)
    kinds = sorted({k for row in applied for k in row["first_stage_violation_kinds"]})
    # Set-aside pins of two kinds: the first stage's own scan inputs, and scan inputs of other
    # cells that read its output. A pin can be both (one stage's own SI reading another's Q).
    own, readers = set(), set()
    for row in applied:
        for i in row["instances"]:
            for pin in (i["cdc_record"].get("gls_functional_mode") or {}).get("set_aside", []):
                (own if pin.rsplit(".", 1)[0] == i["cdc_record"]["gls_instance"] else readers).add(pin)
    own, readers = sorted(own), sorted(readers)
    metrics = {"synchroniser_first_stage_relieved_flops": len(flops),
               "synchroniser_first_stage_violations": count}
    if own:
        metrics["synchroniser_first_stage_own_scan_pins_set_aside"] = len(own)
    if readers:
        metrics["synchroniser_first_stage_scan_readers_set_aside"] = len(readers)
    detail = (f"Convention {applied[0]['label']} ({CONVENTION}) applied in {len(applied)} run(s): D-pin "
              f"$setup/$hold notifiers off on {len(flops)} CDC-qualified first-stage flop(s) "
              f"[{'; '.join(flops)}] from {applied[0]['cdc_report']}; {count} timing-check violation(s) "
              f"observed on them ({', '.join(kinds) or 'none'}). "
              + (f"Set aside for binding in the adopted functional mode: {len(own)} own scan-only input pin(s) of "
                 f"the first stages [{'; '.join(own)}] and {len(readers)} scan-only reader pin(s) of their outputs "
                 f"[{'; '.join(readers)}]. " if own or readers else "")
              + "Their recovery/removal/width/period checks and all other flops keep their notifiers. ")
    return metrics, detail
