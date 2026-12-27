#!/usr/bin/env python3
"""pad_bterm_coincidence_check — is a chip-top signal BTerm ACTUALLY on its
pad's bond terminal? Measured per net, never declared for a class of nets.

DEF pins declared USE POWER or GROUND belong to the routed power grid. Their
BTerms can land on straps away from the pad, so direct bond-terminal overlap
does not establish their connectivity. They are outside this signal-routing
check and are never added to its connected-net exclusions.

WHY THIS PROGRAM EXISTS
=======================
On a padframed die the port net terminates ON the bond pad: there is no wire
from a die-edge pin to the pad, and the detailed router cannot make one.
MEASURED on one open 5 V IO library: the pad's OWN obstruction fully covers its
bond terminal's footprint on the three layers BELOW it (M2, M3, M4 over a
terminal on M5), so no via can land under any candidate access point and
TritonRoute reports `DRT-0073 No access point` once per padded port — 38 of
them on one chip-path run, after which detailed routing produced nothing and
the streamout was 106 bytes. The obstruction is the VENDOR's: this flow reads
the library LEF unmodified (measured: 118 OBS boxes in the database, the same
118 in the vendor file, set-identical), and a bond pad forbidding routing under
itself is what an IO cell is FOR.

So the connection is real and the router must not be asked to make it. That is
one step away from switching a check off, and the difference is this program:

  A NET IS EXCLUDED ONLY IF THIS PROGRAM MEASURED THE CONNECTION.
  Same layer, and an overlap at least as wide and as tall as that layer's own
  minimum width — a touch of one database unit is not a conductor.

  IT ANSWERS PER NET. A design where 35 ports sit on their pads and one does
  not gets 35 exclusions and one net still routed, still failing loudly.

  IT MEASURES THE DEF, not the producer's record. The producer that placed the
  BTerm is not the witness that it landed: the geometry is re-derived here from
  the DEF's own PINS and COMPONENTS plus the master's LEF pin rectangles,
  transformed by the instance's own orientation.

WHAT A CONSUMER MAY DO WITH IT, AND WHAT IT MAY NOT
===================================================
A consumer may exclude a `CONNECTED` net from signal routing. It may NOT
exclude a net this program reports `NOT_CONNECTED` or `UNDECIDED`, and it may
not exclude "the port nets" as a class. A net whose BTerm is moved off its pad
by one layer or one micron comes back as NOT_CONNECTED and must go back into
the router — that is the control this program exists to make possible.

Exit codes: 0 every net decided (whatever the verdicts), 1 a net could not be
decided, 2 nothing to decide (no pad terminal in this DEF).
"""
from __future__ import annotations

# --- sibling-import path (vibe-ic#2104) ------------------------------------
# `programs/` is a flat directory whose modules import each other by BARE
# name. Python puts a file's own directory on `sys.path` only when that file
# is run as `__main__`; under `importlib.util.spec_from_file_location` — how
# the gates, the wiring audit and much of the suite load a program — it does
# not, so every bare sibling import below raises ModuleNotFoundError. Measured
# on the base tree: 454 of the 1385 top-level programs died that way. Restore
# the condition the file is written for. Idempotent, and the same shape the
# sibling programs that already carry it use.
import os as _os                                                    # noqa: E402
import sys as _sys                                                  # noqa: E402

if _os.path.dirname(_os.path.abspath(__file__)) not in _sys.path:
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
# ---------------------------------------------------------------------------


import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from _atomic_artefact import write_json as atomic_write_json

import _pad_ring as PR
import _source_record_merge as _srm     # noqa: E402

PROGRAM = "pad_bterm_coincidence_check"
SCHEMA = "vibe-ic/pad_bterm_coincidence/1"
REPORT_REL = "reports/phase3/pad_bterm_coincidence.json"



def _overlap(a: List[int], b: List[int]) -> Optional[List[int]]:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    return [x1, y1, x2, y2] if x2 > x1 and y2 > y1 else None


def decide(pin_rec: Dict[str, Any], term_layer: str, term_rect: List[int],
           min_width: Optional[int]) -> Tuple[str, str, Optional[List[int]]]:
    """(verdict, reason, overlap). The whole judgement, in one place."""
    if pin_rec.get("rect") is None:
        return ("UNDECIDED",
                "the DEF places this pin with no LAYER rectangle, so where it "
                "is cannot be compared with anything", None)
    if pin_rec["layer"] != term_layer:
        return ("NOT_CONNECTED",
                f"the pin is on {pin_rec['layer']} and the pad terminal is on "
                f"{term_layer}; two shapes on different layers do not touch",
                None)
    ov = _overlap(pin_rec["rect"], term_rect)
    if ov is None:
        return ("NOT_CONNECTED",
                f"the pin {pin_rec['rect']} and the pad terminal {term_rect} "
                f"do not overlap on {term_layer}", None)
    w, h = ov[2] - ov[0], ov[3] - ov[1]
    if min_width is None:
        return ("UNDECIDED",
                f"the overlap is {w}x{h} but the tech LEF states no minimum "
                f"width for {term_layer}, so 'wide enough to conduct' cannot "
                f"be answered", ov)
    if w < min_width or h < min_width:
        return ("NOT_CONNECTED",
                f"the overlap is {w}x{h} and {term_layer}'s minimum width is "
                f"{min_width}; a touch narrower than the layer's own minimum "
                f"is not a conductor", ov)
    return ("CONNECTED",
            f"the pin and the pad terminal share {w}x{h} of {term_layer}, "
            f"at or above that layer's minimum width {min_width}", ov)


def generated_supply(project, spice, gds, net, terminals, bonds):
    """Match a regulator output and the actual bond in one Magic conductor.

    Only extraction merges join nodes. Neither a device, a resistor nor a
    protected terminal in the same instance establishes a direct metal path.
    """
    if not (project and spice and gds and bonds):
        return None
    project, spice = Path(project), Path(spice)
    try:
        state = json.loads((spice.parent / "state_in.json").read_text())
        if state.get("gds") != str(gds) or not spice.is_file() or not Path(gds).is_file():
            return None
        design = json.loads((project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
        ext = spice.parent / "extraction" / (spice.stem + ".ext")
        text = ext.read_text()
        if not re.search(r'^port "' + re.escape(net) + r'"\s', text, re.M):
            return None
        masters = {inst: master for master, inst in re.findall(r"^use (\S+) (\S+) ", text, re.M)}
        graph = {}
        for left, right in re.findall(r'^merge "([^"]+)" "([^"]+)"', text, re.M):
            graph.setdefault(left, set()).add(right)
            graph.setdefault(right, set()).add(left)
        metal, todo = {net}, [net]
        while todo:
            new = graph.get(todo.pop(), set()) - metal
            metal.update(new)
            todo.extend(new)

        def present(inst, master, pin):
            return (masters.get(inst) == master and (inst, master, pin) in terminals
                    and f"{inst}/{pin}" in metal)

        from io_pad_chip_top_gen import merge_liberty_pad_cells, Refusal
        config = json.loads((spice.parent / "config.json").read_text())
        libraries = {Path(path) for paths in config["PAD_LIBS"].values() for path in paths}
        if not libraries or not all(path.is_file() for path in libraries):
            return None
        try:
            roles, _ = merge_liberty_pad_cells(sorted(libraries))
        except Refusal:
            return None
        for pad in design.get("pad_instances", []):
            name, master, pin = pad["name"], pad["master"], pad["terminal"]
            marked = [p for p, attrs in roles.get(master, {}).items() if attrs.get("is_pad") == "true"]
            if (marked != [pin] or f"{master}/{pin}" not in bonds or pad["connections"].get(pin) != net
                    or not present(name, master, pin)):
                continue
            for source in design.get("instances", []):
                if source.get("block_type") != "ldo":
                    continue
                block = source["master"]
                topology = json.loads((project / "phase3/analog" / block / "topology.json").read_text())
                if topology.get("block_type") != source["block_type"]:
                    continue
                binding = topology.get("port_binding", {})
                if binding.get("refusal") or "vout" not in binding.get("library_ports", []):
                    continue
                regulated = binding.get("renamed", {}).get("vout", "vout")
                instance = "u_core__" + source["name"]
                for port in topology.get("interface_pins", []):
                    out = port["name"]
                    if (out == regulated and port.get("direction") == "output"
                            and source["connections"].get(out) == net
                            and present(instance, block, out)):
                        return {"instance": name, "terminal": pin, "master": master,
                                "source": f"{instance}/{out}", "extraction": str(ext)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


def run(def_path: Path, tech_lef: Path, io_lefs: List[Path], *,
        odb_path: Optional[Path] = None, cell_lefs: List[Path] = (), project=None,
        spice=None, gds=None, bonds=()
        ) -> Tuple[int, Dict[str, Any]]:
    port_sources, size_sources, class_sources, role_sources = [], [], [], []
    for lef in io_lefs:
        ports, sizes, classes, roles = {}, {}, {}, {}
        try:
            with PR.lef_database([lef], [tech_lef]) as database:
                for library in database.getLibs():
                    units = database.getTech().getDbUnitsPerMicron()
                    for master in library.getMasters():
                        name = master.getName()
                        sizes[name] = (master.getWidth() / units, master.getHeight() / units)
                        classes[name] = master.getType().replace("_", " ", 1)
                        roles[name] = {terminal.getName(): (
                            terminal.getIoType(), terminal.getSigType())
                            for terminal in master.getMTerms()}
                        master_ports = {terminal.getName(): [
                            (shape.getTechLayer().getName(), (
                                shape.xMin() / units, shape.yMin() / units,
                                shape.xMax() / units, shape.yMax() / units))
                            for pin in terminal.getMPins() for shape in pin.getGeometry()
                            if shape.getTechLayer() is not None]
                            for terminal in master.getMTerms()}
                        master_ports = {name: shapes for name, shapes in master_ports.items() if shapes}
                        if master_ports:
                            ports[name] = master_ports
        except OSError:
            ports = sizes = classes = roles = None
        port_sources.append(ports)
        size_sources.append(sizes)
        class_sources.append(classes)
        role_sources.append(roles)
    pin_ports, _pp_conf = _srm.merge_source_records(port_sources, on_conflict="richer")
    sizes, _sz_conf = _srm.merge_source_records(size_sources, on_conflict="richer")
    classes, _cl_conf = _srm.merge_source_records(class_sources, on_conflict="richer")
    pin_roles, _pr_conf = _srm.merge_source_records(role_sources, on_conflict="richer")
    conflicting_classes = {conflict["key"] for conflict in _cl_conf}

    with PR.def_block(def_path, odb_path=odb_path, tech_lefs=[tech_lef],
                      lefs=[*io_lefs, *cell_lefs]) as block:
        units = block.getDbUnitsPerMicron()
        with PR.lef_database([], [tech_lef]) as database:
            tech = database.getTech()
            widths = {layer.getName(): round(layer.getWidth() * units / tech.getDbUnitsPerMicron())
                      for layer in tech.getLayers() if layer.getWidth() > 0}

        def terminal_row(pin_name, rec, terminal):
            component = terminal.getInst()
            instance = component.getName()
            master = component.getMaster().getName()
            tpin = terminal.getMTerm().getName()
            rects = pin_ports[master][tpin]
            size = sizes.get(master)
            orient = PR.normalise_orient(component.getOrient())
            if size is None or not component.isPlaced():
                return {"pin": pin_name, "net": rec["net"], "instance": instance,
                        "terminal": tpin, "verdict": "UNDECIDED",
                        "reason": "the DEF does not place this pad, or its "
                                  "master has no LEF SIZE, so the terminal's "
                                  "absolute position is unknown"}
            x, y = component.getLocation()
            best: Tuple[str, str, Optional[List[int]], Optional[List[int]]] = (
                "NOT_CONNECTED", "no rectangle of the terminal matched", None, None)
            for layer, rect in rects:
                try:
                    x1, y1, x2, y2 = PR.orient_rect(rect, orient, size)
                except KeyError:
                    best = ("UNDECIDED",
                            f"the pad is placed {orient!r}, an orientation "
                            f"this program cannot map", None, None)
                    break
                absolute = [x + int(round(x1 * units)), y + int(round(y1 * units)),
                            x + int(round(x2 * units)), y + int(round(y2 * units))]
                verdict, reason, overlap = decide(rec, layer, absolute, widths.get(layer))
                if best[0] == "CONNECTED":
                    continue
                if verdict == "CONNECTED" or best[0] != "UNDECIDED":
                    best = (verdict, reason, overlap, absolute)
            return {"pin": pin_name, "net": rec["net"], "instance": instance,
                    "terminal": tpin, "master": master, "orient": orient,
                    "pin_layer": rec["layer"], "pin_rect": rec["rect"],
                    "terminal_rect": best[3], "overlap": best[2],
                    "verdict": best[0], "reason": best[1]}

        rows: List[Dict[str, Any]] = []
        routed_supply_pins = []
        rank = {"NOT_CONNECTED": 0, "UNDECIDED": 1, "CONNECTED": 2}
        for pin in sorted(block.getBTerms(), key=lambda term: term.getName()):
            net = pin.getNet()
            if net is None:
                continue
            pin_name, net_name = pin.getName(), net.getName()
            pin_use, net_use = pin.getSigType(), net.getSigType()
            use = pin_use if pin_use in ("POWER", "GROUND") else net_use
            candidates = list(net.getITerms())
            if use in ("POWER", "GROUND"):
                supply_pad_terminals = []
                for terminal in candidates:
                    component = terminal.getInst()
                    master = component.getMaster().getName()
                    tpin = terminal.getMTerm().getName()
                    if (master not in conflicting_classes
                            and classes.get(master) in ("PAD POWER", "PAD GROUND")
                            and pin_roles.get(master, {}).get(tpin, ("", ""))[1] == use):
                        supply_pad_terminals.append({"instance": component.getName(),
                                                     "terminal": tpin, "master": master})
                if use == "POWER" and not supply_pad_terminals and spice and Path(spice).stem == block.getName():
                    terminals = {(it.getInst().getName(), it.getInst().getMaster().getName(), it.getMTerm().getName())
                                 for it in candidates}
                    direct = generated_supply(project, spice, gds, net_name, terminals, bonds)
                    if (direct and direct["master"] not in conflicting_classes
                            and classes.get(direct["master"], "").partition(" ")[0] == "PAD"):
                        supply_pad_terminals.append(direct)
                routed_supply_pins.append({
                    "pin": pin_name, "net": net_name, "use": use,
                    "source": "DEF PINS USE" if pin_use in ("POWER", "GROUND") else "DEF net USE",
                    "supply_pad_terminals": supply_pad_terminals})
                if not supply_pad_terminals:
                    rows.append({"pin": pin_name, "net": net_name,
                                 "verdict": "NOT_CONNECTED",
                                 "reason": "DEF connects no declared supply-pad terminal to this net"})
                continue
            records = [
                {"net": net_name, "layer": box.getTechLayer().getName(),
                 "rect": [box.xMin(), box.yMin(), box.xMax(), box.yMax()]}
                for port in pin.getBPins() for box in port.getBoxes()
                if port.getPlacementStatus() in {"PLACED", "FIRM", "LOCKED", "COVER"}
                and box.getTechLayer() is not None]
            if not records:
                records = [{"net": net_name, "layer": None, "rect": None}]
            chosen = None
            for terminal in candidates:
                master = terminal.getInst().getMaster().getName()
                tpin = terminal.getMTerm().getName()
                if (tpin not in pin_ports.get(master, {}) or master in conflicting_classes
                        or classes.get(master, "").partition(" ")[0] != "PAD"):
                    continue
                for rec in records:
                    row = terminal_row(pin_name, rec, terminal)
                    if chosen is None or rank[row["verdict"]] > rank[chosen["verdict"]]:
                        chosen = row
                if chosen is not None and chosen["verdict"] == "CONNECTED":
                    break
            if chosen is not None:
                rows.append(chosen)

        connected = [row["net"] for row in rows if row["verdict"] == "CONNECTED"]
        undecided = [row for row in rows if row["verdict"] == "UNDECIDED"]
        report = {
            "schema": SCHEMA, "program": PROGRAM,
            "design": block.getName(), "units": units,
            "layer_min_widths": widths, "n_ports_on_a_pad": len(rows),
            "connected_nets": sorted(connected),
            "not_connected_nets": sorted(row["net"] for row in rows if row["verdict"] == "NOT_CONNECTED"),
            "undecided_nets": sorted(row["net"] for row in undecided),
            "nets": rows, "routed_supply_pins": routed_supply_pins,
            "consumer_contract": (
                "This check measures signal bond-terminal coincidence. Declared "
                "POWER/GROUND pins list their DEF-connected, LEF-declared supply "
                "pad terminals or an extracted direct bond to a declared regulator output in routed_supply_pins. "
                "Physical grid connectivity is outside this check. "
                "A consumer may exclude a net from signal routing ONLY if it "
                "appears in `connected_nets`. `not_connected_nets` and "
                "`undecided_nets` must stay in the router, and a consumer that "
                "excludes a class of nets rather than these names is switching "
                "the check off."),
        }
        if not rows:
            return 2, report
        return (1 if undecided else 0), report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project_dir")
    ap.add_argument("--def", dest="def_path", default=None,
                    help=f"DEF to measure (default {PR.PADRING_DEF_REL})")
    ap.add_argument("--tech-lef", required=True,
                    help="the tech LEF whose layer WIDTH records decide "
                         "'wide enough to conduct'")
    ap.add_argument("--io-lef", action="append", default=None)
    ap.add_argument("--cell-lef", action="append", default=[])
    ap.add_argument("--odb", default=None)
    ap.add_argument("--pdk-root", default=None)
    ap.add_argument("--pdk", default=None)
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)

    project = Path(args.project_dir).resolve()
    def_path = (Path(args.def_path) if args.def_path
                else project / PR.PADRING_DEF_REL)
    if not def_path.is_absolute():
        def_path = project / def_path
    io_lefs = ([Path(p) for p in args.io_lef] if args.io_lef
               else PR.discover_io_lefs(args.pdk_root, args.pdk))
    if not def_path.is_file():
        print(f"[{PROGRAM}] no DEF at {def_path}", file=sys.stderr)
        return 2
    try:
        rc, report = run(def_path, Path(args.tech_lef), io_lefs,
                         odb_path=Path(args.odb) if args.odb else None,
                         cell_lefs=list(map(Path, args.cell_lef)))
    except OSError as exc:
        if (exc.filename not in {str(path) for path in io_lefs}
                or exc.filename == str(Path(args.tech_lef))):
            raise
        rc, report = 2, {
            "schema": SCHEMA, "program": PROGRAM,
            "design": None, "units": None, "layer_min_widths": {},
            "n_ports_on_a_pad": 0, "connected_nets": [],
            "not_connected_nets": [], "undecided_nets": [],
            "nets": [], "routed_supply_pins": [], "error": str(exc),
            "consumer_contract": "No signal-routing exclusions were measured.",
        }
    report["def"] = str(def_path)
    dest = Path(args.json) if args.json else (project / REPORT_REL)
    if not dest.is_absolute():
        dest = project / dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(dest, report)
    print(f"=== {PROGRAM} ({project.name}) ===")
    print(f"  {report['n_ports_on_a_pad']} port(s) sit on a pad terminal: "
          f"{len(report['connected_nets'])} CONNECTED, "
          f"{len(report['not_connected_nets'])} NOT_CONNECTED, "
          f"{len(report['undecided_nets'])} UNDECIDED")
    for row in report["nets"]:
        if row["verdict"] != "CONNECTED":
            print(f"  {row['verdict']}: {row['net']} — {row['reason']}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
