#!/usr/bin/env python3
"""A18 macro-only chip producer. Missing declarations/views are BLOCKING.

L9 owns macros, instances, pad_instances, connections, placement and ties;
0.5ic owns the core name, rectangles and pad order/map; L21 owns rail kinds
and power/return pairs. No circuit, pad master or supply is inferred by name.
Generation is not physical verification or Flow109 acceptance.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re

import _tapeout_declaration as td
from _atomic_artefact import write_json
from _pad_ring import side_spacing, spacing_multiple
from hardmacro_supply_intent import lef_all_pins, lef_macro_classes
from librelane_contract import Refusal, declaration_config, DECLARATION_REL

DEST = "phase3/analog_top"
RECORD = "reports/phase3/analog_macro_top.json"
PAD_RECORD = "reports/phase3/io_pad_chip_top.json"


def identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise Refusal("A18_IDENTIFIER_INVALID", f"{label}: {value!r}")
    return value


def require(condition, code, detail):
    if not condition:
        raise Refusal(code, detail)


def resolve_output_ties(ties, port_dirs, rails):
    """Existing declared-port/rail alias authority shared with extraction."""
    require(isinstance(ties, dict), "A18_TIE_INVALID", "L9.ties must map output ports to declared rails or ports")
    for net, target in ties.items():
        require(port_dirs.get(net) == "output" and isinstance(target, str)
                and (target in rails or target in port_dirs),
                "A18_TIE_INVALID", f"{net}: {target}")
    resolved_ties = {}
    for net, target in ties.items():
        visited = {net}
        while target in ties:
            require(target not in visited, "A18_TIE_INVALID", f"cyclic output alias: {net}")
            visited.add(target)
            target = ties[target]
        resolved_ties[net] = target
    return resolved_ties



def lef_size(lef, master):
    body = re.search(r"(?ms)^\s*MACRO\s+" + re.escape(master) + r"\s+(.*?)^\s*END\s+" + re.escape(master) + r"\s*$", lef)
    size = re.search(r"\bSIZE\s+([\d.]+)\s+BY\s+([\d.]+)\s*;", body[1]) if body else None
    require(size is not None, "A18_MACRO_SIZE_ABSENT", master)
    return tuple(map(float, size.groups()))


def pad_spacing(config, order, widths, pad_lefs):
    """PAD_SPACING_MULTIPLE in um when LibreLane's one micron leaves a side's
    corner gap off the pad site: the declared pads and die stay as they are."""
    units = 1000
    library = "\n".join(Path(path).read_text() for path in pad_lefs)
    corner = lef_size(library, config["PAD_CORNER"][0])
    quantum = math.gcd(*(round(lef_size(library, name)[0] * units) for name in config["PAD_FILLERS"]))
    die, edge, rows = config["DIE_AREA"], float(config["PAD_EDGE_SPACING"]), []
    for side, names in order.items():
        axis = 0 if side in ("south", "north") else 1
        if names:
            rows.append((round(sum(widths[name] for name in names) * units), len(names),
                         round((die[axis + 2] - die[axis] - 2 * (edge + corner[axis])) * units)))
    if all(side_spacing(*row, quantum, units=units) for row in rows):
        return None
    value = spacing_multiple(rows, quantum, units=units)
    return None if value is None else value / units


def external_macro_views(project, settings):
    """Views may be bound separately; this never supplies missing L9 instances."""
    catalog = settings.get("macros", {})
    require(isinstance(catalog, dict), "A18_MACRO_VIEW_ABSENT", "analog_top.macros must be an object")
    missing = []
    for master, views in catalog.items():
        identifier(master, "analog_top.macros")
        for view in ("gds", "lef", "spice"):
            raw = views.get(view) if isinstance(views, dict) else None
            if not isinstance(raw, str) or not raw or not (project / raw).is_file() or (project / raw).stat().st_size == 0:
                missing.append(f"{master}: {view}: {raw or 'not declared'}")
    require(not missing, "A18_MACRO_VIEW_ABSENT", "; ".join(missing))
    return catalog


def sensitive_route_nets(declaration):
    """Take the population from all existing net declarations, including length-only inputs."""
    return {net for field in ("per_net_derivation", "coupling_limits_fF", "limits", "units")
            for entries in (declaration.get(field),) if isinstance(entries, dict)
            for net in entries}


def hardmacro_core(project, l9, settings):
    """The integrating die owns the pads only for a declared, block-only IP."""
    if td.die_outputs_owed(project):
        doc, _ = td.load(project / DECLARATION_REL)
        require(not doc or td.answer(doc, "deliverable") != td.DELIVERABLE_HARDMACRO,
                "A18_DIE_DECLARATION_REQUIRED", "the current delivery still requires die outputs")
        return False
    # A core has no pad map to catch an omitted port before it becomes a wire.
    from _staged_top_module import selected_interface_ports
    require(selected_interface_ports(project, l9) == l9.get("ports"),
            "A18_PORT_INVALID", "L9.ports must match the selected interface")
    instances = l9.get("instances")
    require(isinstance(instances, list) and instances and all(isinstance(i, dict) for i in instances),
            "A18_INSTANCES_ABSENT", "L9.instances")
    views, catalog = l9.get("macros", {}), settings.get("macros", {})
    require(isinstance(views, dict) and isinstance(catalog, dict), "A18_MACRO_VIEW_ABSENT", "macro views")
    for master in {identifier(i.get("master"), "L9 instance master") for i in instances}:
        view = views.get(master, catalog.get(master))
        require(master not in catalog or catalog[master] == view, "A18_MACRO_VIEW_CONFLICT", master)
        lef = view.get("lef") if isinstance(view, dict) else None
        require(isinstance(lef, str) and (project / lef).is_file(), "A18_MACRO_VIEW_ABSENT", master)
        require(lef_macro_classes((project / lef).read_text()).get(master) == "BLOCK",
                "A18_MACRO_CLASS_INVALID", master)
    return True


def _die_pads(declaration, config):
    require(td.answer(declaration, "deliverable") == td.DELIVERABLE_DIE,
            "A18_DIE_DECLARATION_REQUIRED", "macro-only chip top requires a DIE declaration")
    require(config.get("FP_SIZING") == "absolute" and all(k in config for k in ("DIE_AREA", "CORE_AREA")),
            "A18_GEOMETRY_ABSENT", "declare absolute die_area_um and core_area_um")
    order = td.answer(declaration, "pad_order_by_side")
    signal_map = td.answer(declaration, "pad_signal_map")
    require(isinstance(order, dict) and set(order) == {"south", "east", "north", "west"}
            and all(isinstance(v, list) for v in order.values()),
            "A18_PAD_ORDER_ABSENT", "0.5ic pad_order_by_side")
    pad_names = [identifier(n, "pad_order_by_side") for side in order.values() for n in side]
    require(pad_names and len(set(pad_names)) == len(pad_names)
            and isinstance(signal_map, dict) and set(signal_map) == set(pad_names),
            "A18_PAD_MAP_INVALID", "pad order and pad_signal_map must name the same unique instances")
    for key in ("PAD_SITE_NAME", "PAD_CORNER_SITE_NAME", "PAD_CORNER", "PAD_FILLERS",
                "PAD_EDGE_SPACING", "PAD_ROTATION_HORIZONTAL", "PAD_ROTATION_VERTICAL", "PAD_ROTATION_CORNER"):
        require(key in config, "A18_PAD_DECLARATION_ABSENT", key)
    return order, signal_map, pad_names


def generate(project):
    project = Path(project).resolve()
    inputs = []

    def read(path):
        path = Path(path)
        require(path.is_file(), "A18_DECLARATION_ABSENT", str(path))
        inputs.append(str(path))
        value = json.loads(path.read_text())
        require(isinstance(value, dict), "A18_DECLARATION_INVALID", f"object required: {path}")
        return value

    docs = project / "phase1/generated_docs"
    l9 = read(docs / "L9_INTEGRATION_SPEC.json")
    l21 = read(docs / "L21_POWER_INTENT.json")
    settings_path = project / "input/analog_flow.json"
    settings = read(settings_path).get("analog_top", {}) if settings_path.is_file() else {}
    catalog = external_macro_views(project, settings)
    declaration = read(project / DECLARATION_REL)
    config, sources = declaration_config(project)
    core = identifier(l9.get("top_module"), "L9.top_module")
    require(config.get("DESIGN_NAME") == core and core != "chip_top",
            "A18_CORE_TOP_MISMATCH", "0.5ic top_cell must name L9.top_module, not chip_top")
    hardmacro = hardmacro_core(project, l9, settings)
    if hardmacro:
        # declaration_config reads a hard macro's outline only from macro_area_um.
        require(config.get("FP_SIZING") == "absolute" and "DIE_AREA" in config,
                "A18_GEOMETRY_ABSENT", "declare an absolute macro_area_um")
        config["CORE_AREA"] = config["DIE_AREA"]
        sources["CORE_AREA"] = sources["DIE_AREA"]
        order, signal_map, pad_names = {}, {}, []
    else:
        order, signal_map, pad_names = _die_pads(declaration, config)

    ports = l9.get("ports")
    require(isinstance(ports, list) and ports and all(isinstance(p, dict) for p in ports),
            "A18_PORTS_ABSENT", "L9.ports")
    port_dirs = {}
    for port in ports:
        name = identifier(port.get("name"), "L9.ports.name")
        direction = port.get("direction")
        require(name not in port_dirs and direction in ("input", "output", "inout")
                and port.get("width", 1) == 1, "A18_PORT_INVALID", name)
        port_dirs[name] = direction
    require(hardmacro or set(signal_map.values()) == set(port_dirs), "A18_PAD_PORT_COVERAGE",
            "every L9 port must reach a declared pad; no extra pad ports")

    fields = l21.get("fields", {})
    require(isinstance(fields, dict), "A18_RAILS_ABSENT", "L21.fields must be an object")
    domains = fields.get("power_domains")
    require(isinstance(domains, list) and domains and all(isinstance(d, dict) for d in domains),
            "A18_RAILS_ABSENT", "L21.fields.power_domains")
    rails = {}
    for domain in domains:
        for key, kind in (("power_net", "POWER"), ("ground_net", "GROUND")):
            net = identifier(domain.get(key), f"L21.power_domains.{key}")
            require(net not in rails or rails[net] == kind, "A18_RAIL_KIND_CONFLICT", net)
            rails[net] = kind
    for rail in fields.get("power_rails", []):
        require(isinstance(rail, dict), "A18_RAIL_INVALID", repr(rail))
        net = identifier(rail.get("name") or rail.get("rail"), "L21.power_rails")
        kind = str(rail.get("kind", "")).upper()
        require(kind in ("POWER", "GROUND") and (net not in rails or rails[net] == kind),
                "A18_RAIL_KIND_CONFLICT", net)
        rails[net] = kind
    missing_returns = {n for n, kind in rails.items() if kind == "GROUND"} - set(port_dirs)
    require(not missing_returns, "A18_GROUND_PAD_ABSENT", repr(sorted(missing_returns)))
    ties = resolve_output_ties(l9.get("ties", {}), port_dirs, rails)

    macro_declarations = l9.get("macros", {})
    require(isinstance(macro_declarations, dict), "A18_MACRO_VIEW_ABSENT", "L9.macros must be an object")
    for master, views in catalog.items():
        require(master not in macro_declarations or macro_declarations[master] == views,
                "A18_MACRO_VIEW_CONFLICT", master)
    macro_declarations = {**macro_declarations, **catalog}
    instances = l9.get("instances")
    pads = [] if hardmacro else l9.get("pad_instances")
    require(isinstance(instances, list) and instances and isinstance(pads, list)
            and all(isinstance(i, dict) for i in instances + pads)
            and isinstance(macro_declarations, dict), "A18_INSTANCES_ABSENT",
            "L9.macros, L9.instances and L9.pad_instances must declare the implementation")
    require({p.get("name") for p in pads} == set(pad_names) and len(pads) == len(pad_names),
            "A18_PAD_INSTANCE_MISMATCH", "L9.pad_instances vs 0.5ic pad order")
    macros, interfaces, uses, sizes = {}, {}, {}, {}
    alias_input_pins = {}
    all_rows = instances + pads
    for master in dict.fromkeys(identifier(i.get("master"), "L9 instance master") for i in all_rows):
        views = macro_declarations.get(master, {})
        require(isinstance(views, dict), "A18_MACRO_VIEW_ABSENT", f"{master}: views")
        selected = {}
        for view in ("gds", "lef", "spice"):
            raw = views.get(view)
            require(isinstance(raw, str) and raw, "A18_MACRO_VIEW_ABSENT", f"{master}: {view}")
            path = (project / raw).resolve()
            require(path.is_file() and path.stat().st_size > 0,
                    "A18_MACRO_VIEW_ABSENT", f"{master}: {view}: {path}")
            inputs.append(str(path))
            selected[view] = [str(path)]
        lef = Path(selected["lef"][0]).read_text()
        require(lef_macro_classes(lef).get(master) in ("BLOCK", "PAD", "RING"),
                "A18_MACRO_CLASS_INVALID", master)
        pins = [p for p in lef_all_pins(lef, include_direction=True) if p["master"] == master]
        alias_input_pins[master] = {p["pin"] for p in pins if p["direction"] == "INPUT"
                                    and sum(q["pin"] == p["pin"] for q in pins) == 1}
        require(pins and all(p["use"] in ("POWER", "GROUND", "SIGNAL", "CLOCK", "ANALOG") for p in pins),
                "A18_MACRO_PIN_USE_ABSENT", master)
        spice = re.sub(r"\n\s*\+", " ", Path(selected["spice"][0]).read_text())
        matches = re.findall(r"(?im)^\s*\.subckt\s+" + re.escape(master) + r"\s+([^\n]+)", spice)
        require(len(matches) == 1, "A18_MACRO_SPICE_INTERFACE_INVALID", master)
        pin_order = matches[0].split()
        for pin in pin_order:
            identifier(pin, f"{master} pin")
        require(len(set(pin_order)) == len(pin_order) and set(pin_order) == {p["pin"] for p in pins},
                "A18_MACRO_VIEW_PIN_MISMATCH", master)
        interfaces[master] = pin_order
        uses[master] = {p["pin"]: p["use"] for p in pins}
        sizes[master] = lef_size(lef, master)
        macros[master] = {**selected, "instances": {}}

    # PadRing creates filler/corner instances after netlist import. Their
    # library pins still need explicit L21 bindings; broad SCL patterns would
    # merge rails which the design declared separately.
    pad_masters = {p["master"] for p in pads}
    pad_lefs = list(dict.fromkeys(macros[m]["lef"][0] for m in pad_masters))
    pad_gds = list(dict.fromkeys(macros[m]["gds"][0] for m in pad_masters))
    pad_spice = list(dict.fromkeys(macros[m]["spice"][0] for m in macros if m in pad_masters))
    auxiliary_supplies = {}
    for master in ([] if hardmacro else config["PAD_FILLERS"] + config["PAD_CORNER"]):
        identifier(master, "pad auxiliary master")
        libraries = [Path(p).read_text() for p in pad_lefs]
        require(any(master in lef_macro_classes(s) for s in libraries),
                "A18_MACRO_VIEW_ABSENT", f"{master}: lef (pad auxiliary)")
        pg = {p["pin"]: p["use"] for s in libraries for p in lef_all_pins(s)
              if p["master"] == master and p["use"] in ("POWER", "GROUND")}
        bound = {}
        for pin, kind in pg.items():
            choices = {r.get("rail") for r in fields.get("hard_macro_supplies", [])
                       if r.get("master") == master and r.get("pin") == pin}
            require(len(choices) == 1 and rails.get(next(iter(choices))) == kind,
                    "A18_AUX_SUPPLY_ABSENT", f"{master}.{pin}: declare L21 hard_macro_supplies.rail")
            bound[pin] = (choices.pop(), kind)
        auxiliary_supplies[master] = bound

    seen, physical, core_rows, pad_rows = set(), [], [], []
    core_box = config["CORE_AREA"]
    for is_pad, rows in ((False, instances), (True, pads)):
        for row in rows:
            name = identifier(row.get("name"), "L9 instance name")
            require(name not in seen, "A18_INSTANCE_DUPLICATE", name)
            seen.add(name)
            master = row["master"]
            connections = row.get("connections")
            require(isinstance(connections, dict) and set(connections) == set(interfaces[master]),
                    "A18_CONNECTIVITY_INCOMPLETE", f"{name} ({master})")
            connections = {pin: identifier(net, f"{name}.{pin}") for pin, net in connections.items()}
            for pin, net in connections.items():
                require(is_pad or net not in ties or pin in alias_input_pins[master],
                        "A18_TIE_INVALID", f"{net} may be driven by {name}.{pin}; alias requires explicit INPUT")
                kind = uses[master][pin]
                if kind in ("POWER", "GROUND"):
                    require(rails.get(ties.get(net, net)) == kind,
                            "A18_SUPPLY_UNDECLARED", f"{name}.{pin}: {net} ({kind})")
            target = name if is_pad or hardmacro else "u_core__" + name
            item = {"name": target, "master": master,
                    "connections": {p: ties.get(n, n) for p, n in connections.items()}}
            physical.append(item)
            if is_pad:
                terminal = identifier(row.get("terminal"), f"{name}.terminal")
                require(connections.get(terminal) == signal_map[name],
                        "A18_PAD_TERMINAL_MISMATCH", name)
                require(all(n in port_dirs or n in rails for p, n in connections.items() if p != terminal),
                        "A18_PAD_CORE_NET_UNEXPOSED", name)
                pad_rows.append({**row, "connections": connections, "port": signal_map[name]})
            else:
                placement = row.get("placement", {})
                loc, orient = placement.get("location"), placement.get("orientation")
                require(isinstance(loc, list) and len(loc) == 2
                        and all(type(v) in (int, float) and math.isfinite(v) for v in loc)
                        and orient in ("N", "S", "E", "W", "FN", "FS", "FE", "FW"),
                        "A18_MACRO_PLACEMENT_ABSENT", name)
                w, h = sizes[master]
                if orient in ("E", "W", "FE", "FW"):
                    w, h = h, w
                require(core_box[0] <= loc[0] and core_box[1] <= loc[1]
                        and loc[0] + w <= core_box[2] and loc[1] + h <= core_box[3],
                        "A18_MACRO_OUTSIDE_CORE", name)
                macros[master]["instances"][target] = placement
                core_rows.append({**row, "connections": connections})

    # External bond nets and internal core nets must be different nodes except
    # for explicit supplies/ties. A pad's other terminals name L9 nets directly.
    connected_ports = {n for r in instances for n in r["connections"].values()}
    constraints = project / "requirements/analog_top_route/analog_sensitive_route_constraints.json"
    if hardmacro and constraints.is_file():
        # A literal net takes precedence over a wrapper alias, as in _routed_net.
        inputs.append(str(constraints))
        route_constraints = json.loads(constraints.read_text())
        for net in sensitive_route_nets(route_constraints) if isinstance(route_constraints, dict) else ():
            if net.startswith("core__") and net not in connected_ports and net not in port_dirs:
                terminal = net.removeprefix("core__")
                require(terminal not in connected_ports or terminal in port_dirs,
                        "A18_PORT_INVALID", f"{net} requires the missing terminal {terminal}")
    connected_ports.update(ties)
    require(set(port_dirs) - set(rails) <= connected_ports,
            "A18_CORE_PORT_UNCONNECTED", repr(sorted(set(port_dirs) - set(rails) - connected_ports)))
    internal_map = {} if hardmacro else {n: (n if n in rails else "core__" + n) for n in port_dirs}
    core_internal = {n for r in core_rows for n in r["connections"].values()} - set(port_dirs) - set(rails)
    require(not (set(internal_map.values()) - set(rails)) & (set(port_dirs) | core_internal),
            "A18_NET_NAMESPACE_COLLISION", "core__ prefix collides with a declared net")
    for row in physical[len(instances):]:
        original = next(p for p in pad_rows if p["name"] == row["name"])
        row["connections"] = {p: (n if p == original["terminal"] else internal_map.get(ties.get(n, n), ties.get(n, n)))
                              for p, n in original["connections"].items()}
    for row in physical[:len(instances)]:
        row["connections"] = {p: internal_map.get(n, n) for p, n in row["connections"].items()}

    destination = project / DEST
    destination.mkdir(parents=True, exist_ok=True)
    logical = destination / "chip_top.v"
    flat = destination / "chip_top.physical.v"
    spice = destination / "chip_top.spice"
    pdn = destination / "pdn.tcl"
    sdc = destination / "analog.sdc"

    def verilog_module(name, directions, rows, assignments=None):
        lines = [f"module {name} ({', '.join(directions)});"]
        lines += [f"  {d} {p};" for p, d in directions.items()]
        nets = {n for r in rows for n in r["connections"].values()} - set(directions)
        nets.update(n for n in (assignments or {}).values() if n not in directions)
        lines += [f"  wire {n};" for n in sorted(nets)]
        lines += [f"  assign {n} = {v};" for n, v in (assignments or {}).items()]
        for row in rows:
            conns = ", ".join(f".{p}({n})" for p, n in row["connections"].items())
            lines.append(f"  {row['master']} {row['name']} ({conns});")
        return "\n".join(lines + ["endmodule", ""])

    top = core if hardmacro else "chip_top"
    logical_netlist = verilog_module(core, port_dirs, core_rows, ties)
    if not hardmacro:
        wrapper = [{"master": core, "name": "u_core", "connections": internal_map}]
        logical_netlist += "\n" + verilog_module(top, port_dirs, wrapper + physical[len(instances):])
    logical.write_text(logical_netlist)
    flat.write_text(verilog_module(top, port_dirs, physical, ties if hardmacro else None))
    spice_lines = ["* A18 declared logical connectivity; physical verification is separate."]
    spice_lines += [f'.include "{p}"' for p in dict.fromkeys(m["spice"][0] for m in macros.values())]
    spice_lines += [f".subckt {top} " + " ".join(port_dirs)]
    for row in physical:
        spice_lines.append("X" + row["name"] + " " + " ".join(
            row["connections"][p] for p in interfaces[row["master"]]) + " " + row["master"])
    if hardmacro:
        # The two external terminals of a tied output share one potential.
        spice_lines += [f"V_alias_{i} {a} {b} 0" for i, (a, b) in enumerate(ties.items())]
    spice_lines.append(f".ends {top}")
    spice.write_text("\n".join(spice_lines) + "\n")
    sdc.write_text("# Pure analog macro interconnect: no synthesized clock tree or digital timing target.\n")
    # Preserve every PG connection, including multiple rails on one macro.
    # Disable the PDK's broad global patterns: they can short distinct supplies.
    pdn_lines = []
    for row in physical:
        for pin, net in row["connections"].items():
            kind = uses[row["master"]][pin]
            if kind in ("POWER", "GROUND"):
                pdn_lines.append(f"add_global_connection -net {{{net}}} -inst_pattern {{^{row['name']}$}} "
                                 f"-pin_pattern {{^{pin}$}} -{kind.lower()}")
    for master, bindings in auxiliary_supplies.items():
        pdn_lines += ["foreach inst [[ord::get_db_block] getInsts] {",
                      f"  if {{[[$inst getMaster] getName] eq {{{master}}}}} {{"]
        for pin, (net, kind) in bindings.items():
            pdn_lines += [f"    set supply [[ord::get_db_block] findNet {{{net}}}]",
                          f"    $supply setSigType {kind}", "    $supply setSpecial",
                          f"    [$inst findITerm {{{pin}}}] connect $supply"]
        pdn_lines += ["  }", "}"]
    pdn_lines += ["global_connect"]
    intent = destination / "pdn_intent.json"
    write_json(intent, {"rails": rails, "domains": domains,
                        "core_instances": [r["name"] for r in physical[:len(instances)]],
                        "pads": [{"name": p["name"], "port": p["port"], "terminal": p["terminal"],
                                  "side": next(side for side, names in order.items() if p["name"] in names)}
                                 for p in pad_rows]})
    pdn.write_text("\n".join(pdn_lines) + "\n")
    config.update(DESIGN_NAME=top, MACROS={m: v for m, v in macros.items() if m not in pad_masters},
                  VDD_NETS=[n for n, k in rails.items() if k == "POWER"],
                  GND_NETS=[n for n, k in rails.items() if k == "GROUND"],
                  PDN_CFG=str(pdn), PDN_ENABLE_GLOBAL_CONNECTIONS=False,
                  PDN_CONNECT_MACROS_TO_GRID=False, PDN_ENABLE_RAILS=False,
                  PDN_CORE_RING=not hardmacro, PDN_CORE_RING_CONNECT_TO_PADS=not hardmacro,
                  PNR_SDC_FILE=str(sdc), SIGNOFF_SDC_FILE=str(sdc))
    # Explicit process/tool selection is execution input, never a circuit guess.
    execution = {k: settings[k] for k in ("pdk", "pdk_root", "scl", "pad") if k in settings}
    cfg_path = destination / "librelane.json"
    outputs = [cfg_path, logical, flat, spice, pdn, sdc, intent]
    if hardmacro:
        execution.pop("pad", None)
        for key in [k for k in config if k.startswith("PAD_")]:
            config.pop(key)
            sources.pop(key, None)
    else:
        config.update(PAD_LEFS=pad_lefs, PAD_GDS=pad_gds, EXTRA_SPICE_MODELS=pad_spice,
                      PAD_PLACE_IO_TERMINALS=sorted({p["master"] + "/" + p["terminal"] for p in pad_rows}),
                      PAD_BONDPAD_NAME=None)
        if "pad_spacing_multiple_um" in settings:
            spacing = settings["pad_spacing_multiple_um"]
            try:
                valid_spacing = type(spacing) in (int, float) and math.isfinite(spacing) and spacing > 0
            except OverflowError:
                valid_spacing = False
            require(valid_spacing, "A18_PAD_SPACING_INVALID",
                    "pad_spacing_multiple_um must be a positive finite number")
        else:
            spacing = pad_spacing(config, order, {p["name"]: sizes[p["master"]][0] for p in pads}, pad_lefs)
        if spacing is not None:
            config["PAD_SPACING_MULTIPLE"] = spacing
        pad_record = {"producer": "analog_macro_top_gen", "verdict": "WROTE",
                      "core_module": core, "chip_top_module": "chip_top",
                      "chip_top_verilog": str(logical.relative_to(project)),
                      "pad_instances": {p["name"]: {k: p[k] for k in ("master", "port", "terminal")} for p in pad_rows}}
        write_json(project / PAD_RECORD, pad_record)
        write_json(project / "phase3/stage3/pnr/pad_assignment.json",
                   {**{k: v for k, v in config.items() if k.startswith("PAD_")}, "SIGNAL_MAP": signal_map})
        outputs += [project / PAD_RECORD, project / "phase3/stage3/pnr/pad_assignment.json"]
    write_json(cfg_path, config)
    record = {"producer": "analog_macro_top_gen", "verdict": "WROTE",
              "core_module": core, "chip_top_module": top, "execution": execution,
              "deliverable": td.answer(declaration, "deliverable"),
              "config": str(cfg_path), "netlist": str(flat), "spice": str(spice),
              "inputs": inputs, "outputs": [str(p) for p in outputs],
              "declaration_sources": sources, "stand_in": settings.get("stand_in", False),
              "flow109_acceptance": "NOT_MEASURED", "delivery_accepted": False}
    write_json(project / RECORD, record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    args = parser.parse_args()
    try:
        result = generate(args.project)
    except (Refusal, OSError, ValueError, TypeError, KeyError) as exc:
        result = {"producer": "analog_macro_top_gen", "verdict": "REFUSED",
                  "reason": getattr(exc, "code", "A18_DECLARATION_INVALID"), "detail": str(exc)}
        write_json(args.project / RECORD, result)
    print(json.dumps(result, indent=2))
    return 0 if result["verdict"] == "WROTE" else 2


if __name__ == "__main__":
    raise SystemExit(main())
