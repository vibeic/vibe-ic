#!/usr/bin/env python3
"""Supply power-up/power-down states of an always-on multi-supply design.

The design's supplies are the power nets of its declared power domains. A
supply driven by an output port of a declared instance (an on-chip regulator)
is derived: it is on exactly when every supply that instance consumes is on.
The others are external and may ramp in any order, up or down, so every
proper, non-empty subset of them being on is an intermediate state.

Each intermediate state is checked against the sequencing rules of every cell
that connects two or more distinct supplies. A cell's rules come from its
library's own documents (data/pdk_power_sequencing/<library>.json, which cites
the files and states what they forbid, possibly nothing) or from the design's
own declaration (`power_sequencing` in L21 or L9). A multi-supply cell with no
cited rule source leaves the count NOT_MEASURED, and so does a design with no
intermediate state to analyse.

Exit 0 writes a measured count, 2 writes NOT_MEASURED with its reason.
"""
from __future__ import annotations

import argparse
import fnmatch
import itertools
import json
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data/pdk_power_sequencing"


def libraries():
    return [json.loads(path.read_text()) for path in sorted(DATA.glob("*.json"))]


def _library(master, tables):
    for table in tables:
        if any(fnmatch.fnmatchcase(master, pattern) for pattern in table.get("cells", [])):
            return table
    return None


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


def _supplies(l9, l21):
    domains = [row for row in (l21.get("power_domains") or l9.get("power_domains") or [])
               if isinstance(row, dict)]
    return list(dict.fromkeys(str(row.get("supply") or row.get("power_net") or row.get("rail"))
                              for row in domains if row.get("supply") or row.get("power_net") or row.get("rail")))


def _cells(l9, supplies, l21=None):
    """(name, master, {pin: supply}) for every placed cell touching a supply."""
    cells = []
    for row in [*(l9.get("instances") or []), *(l9.get("pad_instances") or [])]:
        if not isinstance(row, dict):
            continue
        pins = {pin: net for pin, net in (row.get("connections") or {}).items() if net in supplies}
        cells.append((str(row.get("name")), str(row.get("master")), pins, row))
    auxiliary = {}
    for row in [*(l9.get("hard_macro_supplies") or []), *((l21 or {}).get("hard_macro_supplies") or [])]:
        if isinstance(row, dict) and row.get("rail") in supplies:
            auxiliary.setdefault(str(row["master"]), {})[str(row["pin"])] = row["rail"]
    placed = {master for _name, master, _pins, _row in cells}
    cells.extend((master, master, pins, {}) for master, pins in auxiliary.items() if master not in placed)
    return cells


def _derived(cells, supplies):
    """Supplies driven by an instance output port: supply -> supplies it consumes."""
    derived = {}
    for _name, _master, pins, row in cells:
        ports = {str(port.get("name")): port for port in row.get("ports") or [] if isinstance(port, dict)}
        for pin, net in pins.items():
            if str((ports.get(pin) or {}).get("direction", "")).lower() == "output":
                derived[net] = sorted({other for other_pin, other in pins.items()
                                       if other_pin != pin and other != net})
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


def analyse(l9, l21, tables=None):
    tables = libraries() if tables is None else tables
    supplies = _supplies(l9, l21)
    if len(supplies) < 2:
        return {"status": "NOT_MEASURED", "reason": "fewer than two declared supplies; no supply sequencing state"}
    cells = _cells(l9, supplies, l21)
    derived = _derived(cells, supplies)
    external = [net for net in supplies if net not in derived]
    undriven = [net for net, sources in derived.items() if not sources]
    if undriven:
        return {"status": "NOT_MEASURED", "reason": "derived supply consumes no declared supply: " + ", ".join(undriven)}
    states = [set(subset) for size in range(1, len(external))
              for subset in itertools.combinations(external, size)]
    if not states:
        return {"status": "NOT_MEASURED", "supplies": supplies, "external": external,
                "reason": "no intermediate supply state to analyse (fewer than two external supplies)"}
    declared = [rule for rule in (l21.get("power_sequencing") or l9.get("power_sequencing") or [])
                if isinstance(rule, dict)]
    rules, sources, unresolved = {}, {}, []
    for name, master, pins, row in cells:
        outputs = {str(port.get("name")) for port in row.get("ports") or []
                   if isinstance(port, dict) and str(port.get("direction", "")).lower() == "output"}
        if len({net for pin, net in pins.items() if pin not in outputs}) < 2:
            continue  # a regulator's own output is not a supply it consumes
        own = [rule for rule in declared if fnmatch.fnmatchcase(master, str(rule.get("cell", "")))]
        table = _library(master, tables)
        if own:
            rules[name] = own
            sources[master] = {"kind": "design", "rules": own}
        elif table is not None:
            rules[name] = table.get("forbidden_states", [])
            sources[master] = {"kind": "library", "library": table["library"], "source": table["source"]}
        else:
            unresolved.append(master)
    if unresolved:
        return {"status": "NOT_MEASURED", "supplies": supplies, "external": external,
                "reason": "no cited sequencing rule source for multi-supply cell(s): "
                          + ", ".join(sorted(set(unresolved)))}
    pins_of = {name: pins for name, _master, pins, _row in cells}
    analysed = []
    for state in states:
        on = _resolve(state, derived)
        violations = []
        for name, forbidden in rules.items():
            pins = pins_of[name]
            for rule in forbidden:
                if (all(pins.get(pin) in on for pin in rule.get("on", []))
                        and all(pins.get(pin) not in on for pin in rule.get("off", []))):
                    violations.append({"cell": name, "rule": rule})
        analysed.append({"on": sorted(on), "off": sorted(set(supplies) - on),
                         "illegal": bool(violations), "violations": violations})
    return {"status": "MEASURED", "illegal_power_states": sum(row["illegal"] for row in analysed),
            "states_analysed": len(analysed), "supplies": supplies, "external": external,
            "derived": derived, "states": analysed, "rule_sources": sources,
            "scope": "intermediate states of every power-up and power-down order of the external supplies; "
                     "steady all-on is the declared operating state"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("project", type=Path)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args(argv)
    l9, l21 = design_inputs(args.project)
    report = {"program": "power_sequencing_states", **analyse(l9, l21)}
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: report.get(key) for key in ("status", "illegal_power_states", "states_analysed", "reason")}))
    return 0 if report["status"] == "MEASURED" else 2


if __name__ == "__main__":
    sys.exit(main())
