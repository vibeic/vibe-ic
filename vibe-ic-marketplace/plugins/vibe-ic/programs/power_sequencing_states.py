#!/usr/bin/env python3
"""Supply power-up/power-down states and the domain crossings that are unprotected in them.

The design's supplies are the power nets of its declared power domains. A
supply driven by an output port of a declared instance (an on-chip regulator)
is derived: it is on exactly when every supply that instance consumes is on.
The others are external. Without a declared order they may ramp in any order,
so every proper, non-empty subset of them being on is a reachable intermediate
state. A power sequence the design input declares (L21 `power_sequence`, with
its evidence) limits the states to the prefixes of its power-up and
power-down orders, and may state how the board treats the chip inputs during
every intermediate state (`chip_inputs_driven`), on power-up and on
power-down alike: "undriven_while_any_supply_off" leaves them undriven (an
input of a powered cell then floats), "held_low_while_any_supply_off" holds
them at 0 V, which neither floats an input nor back-powers a rail. Any other
value, or none, means the board may drive them in every state.

A pad's supplies are the declared supply pins its own netlist connects: L9
declares a SPICE view for each pad master (macros.<master>.spice), and a
supply pin that no element inside that subckt touches is not a supply of the
pad. A pad netlist that is not declared, cannot be read, has no element (a
black-box view) or connects none of the supply pins of a pad with signal pins
leaves the count NOT_MEASURED. A block keeps every declared supply pin.

In each state every signal net of the declared connectivity (L9 instances and
pads, with port directions) is checked, both ways:
- back-power: the net is driven (by a powered cell output, or from the board
  through a pad) and reaches a pin of a cell or pad one of whose supplies is
  off; its protection and junction paths then conduct into that off rail;
- floating input: an input of a powered cell whose net has no powered driver
  and no pad.
A crossing is cleared only when the cell's library documents state it is
power-off tolerant (data/pdk_power_sequencing/<library>.json, with the cited
sentence). Silence in a library is not tolerance, and a declared isolation
strategy is not yet checked against an isolation cell, so it clears nothing.
A state with any uncleared crossing is illegal. The count is NOT_MEASURED when
there is no intermediate state, when an instance signal pin has no declared
direction, when a cell's supply is not a declared power domain, or when a pad
netlist cannot be read.

Exit 0 writes a measured count, 2 writes NOT_MEASURED with its reason.
"""
from __future__ import annotations

import argparse
import fnmatch
import itertools
import json
import re
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data/pdk_power_sequencing"


def libraries():
    return [json.loads(path.read_text()) for path in sorted(DATA.glob("*.json"))]


def _fields(document):
    return (document or {}).get("fields") or document or {}


def _read(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def design_inputs(project):
    docs = Path(project) / "phase1/generated_docs"
    l9 = _fields(_read(docs / "L9_INTEGRATION_SPEC.json"))
    l21 = {}
    for path in sorted(docs.glob("L21_*.json")):
        l21 = _fields(_read(path))
        if l21.get("power_domains"):
            break
    return l9, l21


def _net(row):
    return row.get("supply") or row.get("power_net") or row.get("rail")


def _cells(l9):
    cells = []
    for kind, rows in (("instance", l9.get("instances") or []), ("pad", l9.get("pad_instances") or [])):
        for row in rows:
            if isinstance(row, dict):
                directions = {str(port.get("name")): str(port.get("direction", "")).lower()
                              for port in row.get("ports") or [] if isinstance(port, dict)}
                cells.append({"name": str(row.get("name")), "master": str(row.get("master")), "kind": kind,
                              "connections": dict(row.get("connections") or {}), "directions": directions})
    return cells


def _derived(cells, supplies):
    """Supplies driven by an instance output port: supply -> supplies that instance consumes."""
    derived = {}
    for cell in cells:
        for pin, net in cell["connections"].items():
            if net in supplies and cell["directions"].get(pin) == "output":
                derived[net] = sorted({other for other_pin, other in cell["connections"].items()
                                       if other in supplies and other_pin != pin and other != net})
    return derived


def _resolve(on_external, derived):
    on = set(on_external)
    changed = True
    while changed:
        changed = False
        for net, sources in derived.items():
            if net not in on and sources and all(source in on for source in sources):
                on.add(net)
                changed = True
    return on


def _states(external, sequence):
    """Reachable intermediate states of the external supplies, and the sequence that bounds them."""
    up, down = sequence.get("power_up_order"), sequence.get("power_down_order")
    # Either unrestricted ramp can reach every intermediate subset.
    if all(isinstance(order, list) and sorted(order) == sorted(external) for order in (up, down)):
        states = [frozenset(up[:index]) for index in range(1, len(up))]
        states += [frozenset(external) - frozenset(down[:index]) for index in range(1, len(down))]
        return list(dict.fromkeys(states))
    return [frozenset(subset) for size in range(1, len(external))
            for subset in itertools.combinations(external, size)]


def _tolerant(cell, tables):
    for table in tables:
        for entry in table.get("off_power_tolerant", []):
            if any(fnmatch.fnmatchcase(cell["master"], pattern) for pattern in entry.get("cells", [])):
                return {"kind": "library statement", "library": table["library"], "citation": entry["citation"]}
    return None


def _netlist_pins(path, master):
    """(subckt ports, ports an element inside touches, element count), or None.

    SPICE names are case-insensitive, so ports and node words are lower-cased; a global
    `pin!` counts as touching `pin`."""
    try:
        text = Path(path).read_text(errors="ignore")
    except OSError:
        return None
    cards = []
    for raw in text.splitlines():
        line = raw.strip()
        if cards and cards[-1].startswith(("D", "d")):
            # ngspice treats a trailing double backslash as a leading + on
            # the next line. A + can also follow blank or comment lines.
            if cards[-1].endswith("\\\\"):
                cards[-1] = cards[-1][:-2] + "\n+" + raw.rstrip()
                continue
            if not line or line.startswith(("*", "$", "#", "//")):
                continue
        if cards and line.startswith("+"):
            cards[-1] += "\n" + line
        else:
            cards.append(line)
    ports, used, inside, elements = None, set(), False, 0
    for line in cards:
        if inside and line.startswith(("D", "d")):
            # Strip physical-line comments before joining the diode terminals.
            line = re.sub(r"(?<=[ \t,])\$.*|;.*|//.*", "", line)
            line = line.replace("\n+", " ")
            # Only standalone grouping marks are separate from the port names.
            line = re.sub(r"(?<=\s)[(),](?=\s)", " ", line)
            # Dname anode cathode model. A comma can separate the nodes,
            # but the model must start a new word and is never a node.
            words = re.split(r"[\s,]+", re.sub(r"\s+=", "=", line), maxsplit=2)
            tail = words.pop().split()
            if len(words) != 2 or len(tail) < 2 or line.rstrip().endswith("\\"):
                return None
            words.append(tail[0].rstrip(","))
            model = tail[1]
            if model == "+" or any(re.search(r"[=(),]", f) or f in ("*", "#", "$") for f in (*words[1:], model)):
                return None
        else:
            words = line.replace("\n+", " ").split()
        if not words or words[0].startswith("*"):
            continue
        head = words[0].lower()
        if head == ".subckt" and len(words) > 1 and words[1].lower() == master.lower():
            ports, inside = [word.lower() for word in words[2:] if "=" not in word], True
        elif inside and head == ".ends":
            return ports, used & set(ports), elements
        elif inside and not head.startswith("."):
            elements += 1
            used.update(word.lower().removesuffix("!") for word in words[1:] if "=" not in word)
    return None


def analyse(l9, l21, tables=None, project=None):
    tables = libraries() if tables is None else tables
    domains = [row for row in (l21.get("power_domains") or l9.get("power_domains") or []) if isinstance(row, dict)]
    supplies = list(dict.fromkeys(str(_net(row)) for row in domains if _net(row)))
    grounds = {str(row["ground_net"]) for row in domains if row.get("ground_net")}
    if len(supplies) < 2:
        return {"status": "NOT_MEASURED", "reason": "fewer than two declared supplies; no supply sequencing state"}
    cells = _cells(l9)
    if not cells:
        return {"status": "NOT_MEASURED", "reason": "no connected instances or pads to analyse"}
    unusable = sorted(f"{cell['name']}.{pin}" for cell in cells for pin, net in cell["connections"].items()
                      if not isinstance(net, str) or not net.strip())
    if unusable:
        return {"status": "NOT_MEASURED", "reason": "connection is not one net name: " + ", ".join(unusable)}
    # A rail the design binds but does not declare as a power domain is a supply of unknown state.
    rails = {str(row.get("rail")) for row in l21.get("hard_macro_supplies") or [] if isinstance(row, dict)}
    undeclared = sorted(f"{cell['name']}.{pin}" for cell in cells for pin, net in cell["connections"].items()
                        if net in rails - set(supplies) - grounds)
    unpowered = sorted(cell["name"] for cell in cells
                       if not any(net in supplies for net in cell["connections"].values()))
    if undeclared or unpowered:
        return {"status": "NOT_MEASURED", "reason": "cell supply is not a declared power domain: "
                + ", ".join([*undeclared, *(name + " (no declared supply pin)" for name in unpowered)])}
    undirected = sorted(f"{cell['name']}.{pin}" for cell in cells if cell["kind"] == "instance"
                        for pin, net in cell["connections"].items()
                        if net not in supplies and net not in grounds
                        and cell["directions"].get(pin) not in {"input", "output", "inout"})
    if undirected:
        return {"status": "NOT_MEASURED", "reason": "signal pin without a declared L9 direction: " + ", ".join(undirected)}
    derived = _derived(cells, supplies)
    external = [net for net in supplies if net not in derived]
    if any(not sources for sources in derived.values()):
        return {"status": "NOT_MEASURED", "reason": "derived supply consumes no declared supply: "
                + ", ".join(net for net, sources in derived.items() if not sources)}
    sequence = l21.get("power_sequence") if isinstance(l21.get("power_sequence"), dict) else {}
    states = _states(external, sequence)
    if not states:
        return {"status": "NOT_MEASURED", "supplies": supplies, "external": external,
                "reason": "no intermediate supply state to analyse (fewer than two external supplies)"}
    inputs = sequence.get("chip_inputs_driven")
    board_driven_in_ramp = inputs not in ("undriven_while_any_supply_off", "held_low_while_any_supply_off")
    held_low = inputs == "held_low_while_any_supply_off"  # driven, at 0 V: neither floating nor back-powering
    supply_pins = {cell["name"]: {pin: net for pin, net in cell["connections"].items()
                                  if net in supplies and cell["directions"].get(pin) != "output"}
                   for cell in cells}
    if len(supply_pins) != len(cells):
        return {"status": "NOT_MEASURED", "reason": "duplicate cell names obscure the supply pin mapping"}
    # A supply pin the cell's own declared netlist never connects inside is not a supply of that cell.
    views, unread, unconnected = l9.get("macros") or {}, [], {}
    for cell in cells:
        if cell["kind"] != "pad":
            continue  # a block keeps every declared supply pin (its netlist may not exist yet; stricter)
        spice = (views.get(cell["master"]) or {}).get("spice") if isinstance(views.get(cell["master"]), dict) else None
        if not spice:
            unread.append(f"{cell['name']} ({cell['master']}: no declared SPICE view)")
            continue
        found = _netlist_pins(Path(project or ".") / spice, cell["master"])
        if found is None or not {pin.lower() for pin in cell["connections"]} <= set(found[0]):
            unread.append(f"{cell['name']} ({cell['master']}: {spice})")
            continue
        if not found[2]:
            unread.append(f"{cell['name']} ({cell['master']}: {spice} has no element, a black-box view)")
            continue
        dropped = sorted(pin for pin in supply_pins[cell["name"]] if pin.lower() not in found[1])
        signals = [pin for pin, net in cell["connections"].items() if net not in supplies and net not in grounds]
        if signals and dropped and len(dropped) == len(supply_pins[cell["name"]]):
            unread.append(f"{cell['name']} ({cell['master']}: {spice} connects none of its supply pins)")
            continue
        if dropped:
            unconnected[cell["master"]] = dropped
            supply_pins[cell["name"]] = {pin: net for pin, net in supply_pins[cell["name"]].items() if pin.lower() in found[1]}
    if unread:
        return {"status": "NOT_MEASURED", "reason": "declared cell netlist cannot be read or does not declare the "
                "connected pins: " + ", ".join(unread)}
    ties = {str(net): str(target) for net, target in (l9.get("ties") or {}).items()}

    def alias(net):  # a tied output alias is the same electrical net as its target
        seen = set()
        while net in ties and net not in seen:
            seen.add(net)
            net = ties[net]
        return net

    nets = {}
    for cell in cells:
        for pin, net in cell["connections"].items():
            if net not in supplies and net not in grounds:
                nets.setdefault(alias(net), []).append((cell, pin))
    analysed = []
    for state in states:
        on = _resolve(state, derived)
        powered = {cell["name"]: all(net in on for net in supply_pins[cell["name"]].values()) for cell in cells}
        crossings = []
        for net, pins in sorted(nets.items()):
            drivers = [f"{cell['name']}.{pin}" for cell, pin in pins
                       if cell["kind"] == "instance" and cell["directions"].get(pin) == "output" and powered[cell["name"]]]
            outputs = [1 for cell, pin in pins if cell["kind"] == "instance" and cell["directions"].get(pin) == "output"]
            # A chip input: a pad net no instance output drives; the board drives it.
            from_board = [f"board via {cell['name']}.{pin}" for cell, pin in pins
                          if cell["kind"] == "pad" and not outputs]
            live = drivers + (from_board if board_driven_in_ramp else [])
            entered = set()
            for cell, pin in pins:
                if powered[cell["name"]] or cell["name"] in entered:
                    continue  # one crossing per cell and net (a pad's pad and padres are one node)
                entered.add(cell["name"])
                off = sorted({rail for rail in supply_pins[cell["name"]].values() if rail not in on})
                if live:
                    crossings.append({"kind": "back_power", "net": net, "into": f"{cell['name']}.{pin}",
                                      "off_rails": off, "driven_by": live,
                                      "cleared_by": _tolerant(cell, tables)})
            if not live and not (held_low and from_board):
                for cell, pin in pins:
                    if powered[cell["name"]] and cell["directions"].get(pin) == "input":
                        crossings.append({"kind": "floating_input", "net": net, "into": f"{cell['name']}.{pin}",
                                          "driven_by": [], "cleared_by": _tolerant(cell, tables)})
        open_crossings = [row for row in crossings if not row["cleared_by"]]
        analysed.append({"on": sorted(on), "off": sorted(set(supplies) - on), "illegal": bool(open_crossings),
                         "unprotected_crossings": open_crossings,
                         "cleared_crossings": [row for row in crossings if row["cleared_by"]]})
    return {"status": "MEASURED", "illegal_power_states": sum(row["illegal"] for row in analysed),
            "states_analysed": len(analysed), "supplies": supplies, "external": external, "derived": derived,
            "declared_power_sequence": sequence or None, "states": analysed,
            "supply_pins_not_connected_in_netlist": unconnected,
            "off_power_tolerance_sources": [{"library": table["library"], "source": table.get("source")}
                                            for table in tables],
            "scope": "intermediate supply states of every power-up/power-down order the design allows; "
                     "steady all-on is the declared operating state"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("project", type=Path)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args(argv)
    report = {"program": "power_sequencing_states", **analyse(*design_inputs(args.project), project=args.project)}
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: report.get(key) for key in ("status", "illegal_power_states", "states_analysed", "reason")}))
    return 0 if report["status"] == "MEASURED" else 2


if __name__ == "__main__":
    sys.exit(main())
