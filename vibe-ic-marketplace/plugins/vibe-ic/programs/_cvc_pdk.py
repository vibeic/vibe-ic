"""Lower PDK SPICE primitive calls to CVC's native CDL device syntax."""
from __future__ import annotations

import fnmatch
import gzip
import shutil
import json
from pathlib import Path
import re

from _analog_a8_extraction_wrapper import logical_lines
from _pad_ring import bond_fed_rails, lef_database, parse_spice_subckts


ASSIGN = re.compile(r"\$?\b([A-Za-z_]\w*)\s*=\s*(\{[^}]*\}|'[^']*'|\"[^\"]*\"|[^\s]+)")
KINDS = {"MN": "M", "MP": "M", "LDDN": "M", "LDDP": "M",
         "M": "M", "R": "R", "D": "D", "C": "C", "Q": "Q"}


DEVICE_RANGES = Path(__file__).resolve().parent.parent / "flow/device_operating_ranges.json"
_MODEL_LINE = re.compile(r"^(M[NP])([ \t]+)(\S+)(.*)$")


def documented_operating_ratings(models, pdk_name, ranges=DEVICE_RANGES):
    """(models text, record): the CVC table with Vgs/Vds raised to the PDK's documented operating range.

    The PDK's CVC table (libs.tech/librelane/cvc/models) carries the nominal 1.8 V of its core devices; the
    PDK documentation gives the voltages over which those device models are valid (flow/device_operating_ranges.json,
    each entry quotes the file and lines). A rating is only raised, never lowered, and only for a model the
    documentation names or that the PDK itself aliases to a named model (the "# PDK alias from <model>.pm3.spice"
    lines normalize_cdl adds). A model the documentation names itself, but for which the table states no Vgs or Vds,
    gets the documented value; an alias never does. Every other line is kept byte for byte."""
    documented = json.loads(Path(ranges).read_text()).get(pdk_name, {})
    record, out, alias = {}, [], None
    for line in models.splitlines(keepends=True):
        note = re.match(r"#\s*PDK alias from\s+(\S+)", line)
        if note:
            alias = Path(note[1]).name.split(".")[0]
            out.append(line)
            continue
        found = _MODEL_LINE.match(line.rstrip("\r\n"))
        if not found:
            alias = alias if not line.strip() else None
            out.append(line)
            continue
        key = found[3] if found[3] in documented else alias if alias in documented else None
        rest = found[4]
        if key is not None:
            for name, limit in (("Vgs", documented[key]["vgs_max_v"]), ("Vds", documented[key]["vds_max_v"])):
                value = re.search(rf"\b{name}=([-+0-9.eE]+)", rest)
                if value and float(value[1]) < limit:
                    rest = rest.replace(value[0], f"{name}={limit}")
                    record.setdefault(found[3], {"documented_as": key, "citation": documented[key]["citation"]})[name] = [
                        float(value[1]), limit]
                elif key == found[3] and not re.search(rf"\b{name}=", rest):
                    rest = f"{rest.rstrip()} {name}={limit}"
                    record.setdefault(found[3], {"documented_as": key, "citation": documented[key]["citation"]})[name] = [
                        None, limit]
        out.append(found[1] + found[2] + found[3] + rest + line[len(line.rstrip("\r\n")):])
        alias = None
    return "".join(out), record


def assemble_cdl(text, config, pdk, models, source):
    """Resolve referenced cells from the same native views as WriteCDL and LVS."""
    cdls = config.get("CELL_CDLS") or [Path(pdk) / (
        f"libs.ref/{config['STD_CELL_LIBRARY']}/cdl/{config['STD_CELL_LIBRARY']}.cdl")]
    # Netgen.LVS lets SPICE_MODELS replace CELL_SPICE_MODELS, then adds extras/pads.
    spices = config.get("SPICE_MODELS") or config.get("CELL_SPICE_MODELS") or []
    extras = config.get("EXTRA_SPICE_MODELS") or []
    paths = [*cdls, *(config.get("EXTRA_CDLS") or []), *(config.get("PAD_CDLS") or []),
             *spices, *extras,
             *(config.get("PAD_SPICE_MODELS") or [])]
    selected = {}
    for master, macro in (config.get("MACROS") or {}).items():
        views = (macro.get("spice") if isinstance(macro, dict) else macro.spice) or []
        if views:
            selected.setdefault(master.casefold(), set()).update(map(str, views))
            paths.extend(views)
    # PadRing masters leave MACROS. Their selected views travel together in
    # EXTRA_SPICE_MODELS, so resolve by subcircuit name, never by list order.
    if extras:
        pad_views = set(map(str, extras))
        for terminal in config.get("PAD_PLACE_IO_TERMINALS") or []:
            selected.setdefault(terminal.partition("/")[0].casefold(), pad_views)
    # PDK CDL wrappers may call cells in their library's companion SPICE view.
    for cdl in [*cdls, *(config.get("EXTRA_CDLS") or []), *(config.get("PAD_CDLS") or [])]:
        paths.extend(sorted((Path(cdl).parent.parent / "spice").glob("*.spice")))
    headers = {}
    active = None
    # cdl.awk removes Magic's blackboxes. Keep their named terminal order for
    # binding to the PDK view, which can omit electrically aliased terminals.
    with Path(source).open() as stream:
        for line in stream:
            words = line.split()
            if not words or words[0].startswith("*"):
                continue
            if words[0] == "+" and active is not None:
                headers[active].extend(words[1:])
                continue
            active = words[1].casefold() if words[0].casefold() == ".subckt" else None
            if active is not None:
                headers[active] = words[2:]
    circuits, bindings = {}, {}
    local_blocks = {}
    block_pattern = r"(?ims)^[ \t]*\.subckt[ \t]+(\S+)[^\n]*\n.*?^[ \t]*\.ends\b[^\n]*"
    for path in dict.fromkeys(map(str, paths)):
        if path.endswith(".gz"):
            with gzip.open(path, "rt") as stream:
                library = stream.read()
        else:
            library = Path(path).read_text()
        for block in re.finditer(block_pattern, library):
            name = block[1].casefold()
            definition = block[0]
            local_blocks.setdefault((path, name), []).append(definition)
            if name in selected:
                if path not in selected[name]:
                    continue
                if name in circuits:
                    raise ValueError(f"Multiple definitions of {name} in selected SPICE views")
            circuits.setdefault(name, (definition, path))

    def references(source):
        result = set()
        for line in logical_lines(source):
            if not line[:1].casefold() == "x":
                continue
            head = ASSIGN.search(line)
            result.add((line[:head.start()] if head else line).split()[-1].casefold())
        return result

    retained = {block[1].casefold(): (block[0], source)
                for block in re.finditer(block_pattern, text)}
    defined = {name.casefold() for name in re.findall(r"(?im)^\s*\.subckt\s+(\S+)", text)}
    defined.update(model_definitions(models))
    views = []
    checked = set()
    comparisons = []
    # Selected masters still need validation when extraction supplied the body.
    defined.difference_update(retained.keys() & selected.keys())
    pending = references(text) - defined
    # Only helpers private to selected pad views can displace a fallback
    # pad CDL. Preserve the full reachable closure of every other caller,
    # including callers whose definitions are split across library files.
    fallback = set(map(str, config.get("PAD_CDLS") or []))
    if extras and fallback:
        pads = {name for name, views in selected.items() if views is pad_views}
        local = {}
        todo = list((pending & pads) - retained.keys())
        external = pending - set(todo)
        while todo:
            name = todo.pop()
            if name in local or name in external:
                continue
            if name in selected and name not in pads:
                external.add(name)
                continue
            for view in sorted(pad_views):
                if (view, name) in local_blocks:
                    local[name] = (local_blocks[view, name][0], view)
                    todo.extend(references(local[name][0]) - retained.keys())
                    break
            else:
                external.add(name)
        todo = list(external)
        while todo:
            name = todo.pop()
            if name in circuits:
                children = references(circuits[name][0]) - external
                external.update(children)
                todo.extend(children)
        for name in local.keys() - external - selected.keys() - defined:
            if name in circuits and circuits[name][1] in fallback:
                circuits[name] = local[name]
    while pending:
        name = min(pending)
        pending.remove(name)
        if name in selected and name not in circuits:
            raise ValueError(f"Missing {name} in selected SPICE views")
        if name in defined or name not in circuits:
            continue  # CVC reports a genuinely unresolved cell; never invent a model.
        block, path = circuits[name]
        defined.add(name)
        if name not in retained:
            views.extend(logical_lines(f"\n* PDK subcircuit from {path}\n{block}"))
        if name not in retained and name in headers:
            header = logical_lines(block)[0].split(";", 1)[0]
            target = re.split(r"(?i)\s+params:|\s+\w+\s*=", header, maxsplit=1)[0].split()[2:]
            bindings[name] = ([pin.casefold() for pin in headers[name]],
                              [pin.casefold() for pin in target])
        # Identical wrappers can call different local helpers. Follow each
        # reachable definition in its calling view, even after output deduplication.
        children = references(block)
        library = frozenset(selected.get(name, (path,)))
        todo = {name} if name in retained else children.copy()
        while todo:
            child = todo.pop()
            # A retained helper wins over every library, including for nested calls.
            resolved = retained.get(child) or circuits.get(child)
            if not resolved or (library, child) in checked:
                continue
            checked.add((library, child))
            chosen, origin = resolved
            for view in library:
                for local in local_blocks.get((view, child), ()):
                    comparisons.append((child, local, view, chosen, origin))
            todo.update(references(chosen))
        pending.update(children - defined)
    output = []
    for line in logical_lines(text):
        if line[:1].casefold() == "x":
            head = ASSIGN.search(line)
            words = (line[:head.start()] if head else line).split()
            master = words[-1].casefold()
            if master in bindings:
                original, target = bindings[master]
                nodes = [node for node in words[1:-1] if node != "/"]
                named = dict(zip(original, nodes))
                if (len(nodes) == len(original) == len(named)
                        and len(set(target)) == len(target) and all(pin in named for pin in target)):
                    mapped = [named[pin] for pin in target]
                    # A missing physical terminal may be omitted only when its
                    # node already occurs on the native model's retained ports.
                    if set(nodes) <= set(mapped):
                        line = " ".join([words[0], *mapped, words[-1]])
                        if head:
                            line += " " + head.string[head.start():]
                elif len(nodes) == len(target):
                    # CVC can detect a count mismatch, but not a silent permutation.
                    raise ValueError(f"Cannot bind {master} terminals {original} to {target}")
        output.append(line)
    # A retained wrapper can change when its extracted calls are rebound.
    # Compare the actual output body with each reachable library definition.
    emitted = {block[1].casefold(): block[0]
               for block in re.finditer(block_pattern, "\n".join(output))}
    for child, local, view, chosen, origin in comparisons:
        if logical_lines(local) != logical_lines(emitted.get(child, chosen)):
            raise ValueError(f"Conflicting definitions of {child} in {view} and {origin}")
    # Only extracted calls use Magic pin order. Library calls already use their view order.
    output.extend(views)
    return "\n".join(output) + "\n"


def assignments(text):
    return {name.casefold(): value for name, value in ASSIGN.findall(text)}


def model_definitions(text):
    result = {}
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] in KINDS:
            result[words[1].casefold()] = (KINDS[words[0]], line)
    return result


def primitive_definitions(pdk, needed):
    result = {}
    aliases = {}
    folders = [*(Path(pdk) / "libs.ref").glob("*/spice"), Path(pdk) / "libs.tech/ngspice"]
    for folder in folders:
        for path in sorted(folder.glob("*.spice")):
            text = path.read_text()
            if not any(name in text.casefold() for name in needed):
                continue
            for name, (ports, body) in parse_spice_subckts(text, preserve_parameters=True).items():
                key = name.casefold()
                if key not in needed:
                    continue
                defaults = assignments(" ".join(ports))
                for row in body:
                    if row[0].casefold() == ".param":
                        defaults.update(assignments(" ".join(row[1:])))
                elements = [row for row in body if not row[0].startswith(".")]
                if defaults and key not in result:
                    result[key] = {"defaults": defaults, "source": str(path)}
                if len(elements) == 1 and elements[0][0][0].casefold() == "x":
                    element = " ".join(elements[0])
                    head = ASSIGN.search(element)
                    words = (element[:head.start()] if head else element).split()
                    values = assignments(element)
                    terminals = [port for port in ports if "=" not in port]
                    if (words[1:-1] == terminals and all(values.get(name, "").strip("{}'\"") == name
                                                       for name in ("l", "w"))):
                        aliases.setdefault(key, {}).setdefault(words[-1].casefold(), str(path))
    for name, targets in aliases.items():
        if len(targets) == 1:
            target, source = next(iter(targets.items()))
            result.setdefault(name, {"defaults": {}}).update(alias=target, alias_source=source)
    return result


def _static_tap_models(pdk, models):
    """Use native conducting switches for contacts tied to their well or substrate in LVS."""
    deck = Path(pdk) / "libs.tech/klayout/tech/lvs/rule_decks/tap_connections.lvs"
    if not deck.is_file():
        return models
    connections = {line.strip() for line in deck.read_text().splitlines()}
    for name, body in (("ptap1", "sub"), ("ntap1", "well")):
        if f"connect({name}_tie, {name}_{body})" not in connections:
            continue
        # Only the unqualified tap default. Never override rated or conditional models.
        if len(re.findall(rf"(?im)^[ \t]*R[ \t]+{name}\b", models)) == 1:
            models = re.sub(rf"(?m)^R {name} R=262\.8$", f"R {name} model=switch_on", models)
    return models


def _resistor_bodies(pdk):
    """A native resistor model alone does not determine the subcircuit pin order."""
    signatures = {}
    spice = Path(pdk) / "libs.tech/ngspice"
    files = [*spice.glob("*.spice"), *(spice / "models").glob("*.lib"),
             *(Path(pdk) / "libs.ref").glob("*/spice/*.spice")]
    for path in files:
        for line in logical_lines(path.read_text(errors="replace")):
            fields = line.lower().split()
            if len(fields) >= 2 and fields[0] == ".subckt":
                _, model, *pins = fields
                signatures.setdefault(model, set()).add(tuple(pins))
    return {model for model, pins in signatures.items() if pins == {("1", "2", "bn")}}


def normalize_cdl(text, pdk, models):
    definitions = model_definitions(models)
    circuit_names = {name.casefold() for name in
                     re.findall(r"(?im)^[ \t]*\.subckt[ \t]+(\S+)", text)}
    lines = logical_lines(text)
    needed = set()
    for index, line in enumerate(lines):
        words = line.split()
        if not words or words[0][0].upper() not in {"X", "M", "R", "C", "D", "Q"}:
            continue
        # CVC consumes CDL element designators; PDK SPICE can use lowercase.
        line = line[0].upper() + line[1:]
        # A Calibre bias terminal is metadata, and can precede the model tag.
        # Keep its connection while placing it after the model/geometry fields.
        bias = [word for word in line.split() if word.startswith("$SUB=")]
        if bias:
            line = " ".join([word for word in line.split() if not word.startswith("$SUB=")] + bias)
        head = ASSIGN.search(line)
        before = line[:head.start()] if head else line
        token = before.split()[-1]
        name = token.casefold()
        # Calibre wraps primitive model identifiers in $[...]. Bind to the
        # identically named native CVC profile without changing its properties.
        if name.startswith("$[") and name.endswith("]") and name[2:-1] in definitions:
            start = len(before.rstrip()) - len(token)
            native_name = definitions[name[2:-1]][1].split()[1]
            line = line[:start] + native_name + line[start + len(token):]
            name = name[2:-1]
        lines[index] = line
        definition = definitions.get(name)
        geometry = definition is not None and (definition[0] == "M" or
                    re.search(r"\b[wl]\b", definition[1].split("R=", 1)[-1], re.I))
        if ((geometry and not {"l", "w"} <= assignments(line).keys()) or
                (words[0][0].upper() == "X" and name not in circuit_names and definition is None)):
            needed.add(name)
    primitives = primitive_definitions(pdk, needed)
    pending = set(needed - definitions.keys())
    while pending:
        resolved = set()
        for name in sorted(pending):
            primitive = primitives.get(name, {})
            alias = definitions.get(primitive.get("alias"))
            if alias is not None:
                words = alias[1].split(maxsplit=2)
                line = words[0] + " " + name + (" " + words[2] if len(words) > 2 else "")
                models += f"\n# PDK alias from {primitive['alias_source']}\n{line}\n"
                definitions[name] = (alias[0], line)
                resolved.add(name)
        if not resolved:
            break
        pending -= resolved
    bodies = None
    output = []
    for line in lines:
        words = line.split()
        if not words or words[0][0].upper() not in {"X", "M", "R", "C", "D", "Q"}:
            output.append(line)
            continue
        head = ASSIGN.search(line)
        before = line[:head.start()] if head else line
        name = before.split()[-1].casefold()
        definition = definitions.get(name)
        if definition is None or (words[0][0].upper() == "X" and name in circuit_names):
            output.append(line)
            continue
        if words[0][0].upper() == "X":
            # A three-terminal resistor call has its body after the two
            # endpoints. In CDL the model follows the endpoints directly.
            pins = before.split()
            if definition[0] == "R" and len(pins) == 5 and "$SUB" not in line.upper():
                if bodies is None:
                    bodies = _resistor_bodies(pdk)
                if name in bodies:
                    line = " ".join([*pins[:3], pins[4]]) + line[len(before.rstrip()):] + " $SUB=" + pins[3]
            line = definition[0] + line
        values = assignments(line)
        defaults = primitives.get(name, {}).get("defaults", {})
        for key in ("l", "w"):
            if key not in values and key in defaults:
                line += f" {key}={defaults[key]}"
        output.append(line)
    return "\n".join(output) + "\n", _static_tap_models(pdk, models)


def pad_power_setup(netlist, config, views):
    """Declare native primary pad supplies and documented logical inputs.

    The PDK's power.awk only sees Verilog inputs, which omit physical supply
    bonds in a chip netlist. Bind the extracted top's terminals to its native
    pad subcircuits, then reuse the chip producer's PDK bond-to-rail discovery.
    CVC requires power settings for internal as well as external power nets:
    https://github.com/d-m-bailey/cvc/wiki/Power
    Only Liberty primary supplies are fixed; non-primary supplies and
    ordinary signals are not inferred from a voltage or a net name.
    """
    if not netlist or not config.get("PAD_LEFS"):
        return {}, {}
    top = re.search(r"(?ims)^[ \t]*\.subckt[ \t]+" + re.escape(config["DESIGN_NAME"])
                    + r"[ \t]+([^\n]*)\n(.*?)^[ \t]*\.ends\b[^\n]*", netlist)
    if top is None:
        return {}, {}  # Native CVC diagnoses an absent top.
    ports = set(top[1].split())
    subckts = parse_spice_subckts(netlist[:top.start()] + netlist[top.end():])
    roles = {}
    for path in config["PAD_LEFS"]:
        with lef_database([path]) as database:
            for library in database.getLibs():
                for cell in library.getMasters():
                    roles[cell.getName()] = {
                        pin.getName(): (str(pin.getIoType()), str(pin.getSigType()))
                        for pin in cell.getMTerms()}
    cells = {master: [(library, cell) for library in views for cell in library.children
                      if cell.id == "cell" and cell.args[0].strip('"') == master]
             for master in roles}
    prepared = (Path(config["DESIGN_DIR"]) / "work/flow/chip/preparation.json"
                if config.get("DESIGN_DIR") else None)
    pads = json.loads(prepared.read_text()).get("pads", {}) if prepared and prepared.is_file() else {}
    configured = set((config.get("VDD_NETS") or [config.get("VDD_PIN")])
                     + (config.get("GND_NETS") or [config.get("GND_PIN")]))
    result, inputs = {}, {}

    def declare(name, voltage):
        if name in result and result[name] != voltage:
            raise ValueError(f"Conflicting active PDK Liberty voltages for {name}")
        result[name] = voltage

    for match in re.finditer(r"(?m)^[ \t]*[Xx]\S+[^\n]*", top[2]):
        words = match[0].split()
        master = words[-1]
        if master not in cells or master not in subckts:
            continue
        terminals = subckts[master][0]
        if len(terminals) != len(words) - 2:
            continue  # Keep a native terminal-count error visible.
        nets = dict(zip(terminals, words[1:-1]))
        declared = pads.get(words[0][1:], {})
        for library, cell in cells[master]:
            if not any(node.id == "nom_voltage" for node in library.children):
                continue
            voltages = {node.args[0].strip('"'): float(node.args[1].strip('"'))
                        for node in library.children if node.id == "voltage_map"}
            pg_pins = {node.args[0].strip('"'): node for node in cell.children
                       if node.id == "pg_pin"}
            pg_voltages = {}
            for pin, node in pg_pins.items():
                attrs = {attr.id: attr.value.strip('"') for attr in node.children}
                if (pin in nets and attrs.get("pg_type") in {"primary_power", "primary_ground"}
                        and attrs.get("voltage_name") in voltages):
                    name = nets[pin] if nets[pin] in ports else "/" + nets[pin]
                    declare(name, voltages[attrs["voltage_name"]])
                if attrs.get("voltage_name") in voltages:
                    pg_voltages[pin] = (attrs.get("pg_type"), voltages[attrs["voltage_name"]])
            pin_nodes = list(cell.children)
            for node in pin_nodes:
                if node.id in {"bus", "bundle"}:
                    pin_nodes.extend(node.children)
                if node.id not in {"pin", "pg_pin"}:
                    continue
                attrs = {attr.id: attr.value.strip('"') for attr in node.children}
                for argument in node.args:
                    pin = argument.strip('"')
                    use = roles[master].get(pin, (None, None))[1]
                    name = nets.get(pin)
                    if (node.id == "pin" and attrs.get("is_pad") == "true" and name in ports
                            and declared.get("direction") == "input"
                            and declared.get("master") == master and declared.get("port") == name
                            and declared.get("terminal") == pin):
                        bounds = [pg_voltages.get(attrs.get(key))
                                  for key in ("related_ground_pin", "related_power_pin")]
                        if all(bound is not None for bound in bounds):
                            levels = tuple(bound[1] for bound in bounds)
                            if name in inputs and inputs[name] != levels:
                                raise ValueError(f"Conflicting active PDK Liberty input levels for {name}")
                            inputs[name] = levels
                    if (attrs.get("is_pad") != "true" or nets.get(pin) not in ports
                            or use not in {"POWER", "GROUND"}):
                        continue
                    if nets[pin] in configured:
                        continue
                    fed = [pin] if node.id == "pg_pin" else bond_fed_rails(subckts, master, pin)[0]
                    polarity = "primary_power" if use == "POWER" else "primary_ground"
                    values = {pg_voltages[rail][1] for rail in fed
                              if rail in pg_voltages and pg_voltages[rail][0] == polarity}
                    if len(values) != 1:
                        raise ValueError(f"No unique PDK Liberty voltage for supply bond {master}/{pin}")
                    declare(nets[pin], values.pop())
    return result, inputs


def stated_rail_voltage(config, rail):
    """The voltage the design's own rail table states for `rail`, or None."""
    if not config.get("DESIGN_DIR"):
        return None
    from l21_doc_supply_rail_synth import derive
    return next((row["voltage_v"] for row in derive(Path(config["DESIGN_DIR"]))["rails"]
                 if str(row["rail"]).casefold() == rail.casefold()), None)


def unconnected_ports(netlist, top):
    """Top ports with neither a local connection nor an explicit global declaration."""
    lines = logical_lines(netlist or "")
    block = re.search(r"(?ims)^[ \t]*\.subckt[ \t]+" + re.escape(top) + r"[ \t]+([^\n]*)\n(.*?)^[ \t]*\.ends\b",
                      "\n".join(lines) + "\n")
    if block is None:
        return set()
    used = {name.casefold() for line in lines
            if (words := line.split()) and words[0].casefold() == ".global"
            for name in words[1:]}
    for line in block[2].splitlines():
        if not line or line.startswith(("*", ";")):
            continue
        used.update(line.casefold().split())
        if not line.startswith(".") and (bias := assignments(line).get("sub")):
            used.add(bias.casefold())
    return {port for port in block[1].split() if port.casefold() not in used}


def power_setup(text, config, netlist=None):
    views = []
    for key in ("LIB", "PAD_LIBS", "EXTRA_LIBS"):
        libraries = config.get(key) or []
        if isinstance(libraries, dict):
            libraries = [path for pattern, paths in libraries.items()
                         if fnmatch.fnmatchcase(config.get("DEFAULT_CORNER", ""), pattern)
                         for path in paths]
        for path in libraries:
            from libparse import LibertyParser
            if str(path).endswith(".gz"):
                from vibeic_temp import TemporaryFile
                with gzip.open(path, "rt") as source, TemporaryFile(mode="w+") as stream:
                    shutil.copyfileobj(source, stream)
                    stream.seek(0)
                    views.append(LibertyParser(stream).ast)
            else:
                with Path(path).open() as stream:
                    views.append(LibertyParser(stream).ast)
    voltages = {}
    for library in views:
        if not any(node.id == "nom_voltage" for node in library.children):
            continue
        for node in library.children:
            if node.id != "voltage_map":
                continue
            name, value = node.args[0].strip('"'), float(node.args[1].strip('"'))
            if name in voltages and voltages[name] != value:
                raise ValueError(f"Conflicting active PDK Liberty voltages for {name}")
            voltages[name] = value
    nominal = (next((float(node.value.strip('"')) for node in views[0].children
                     if node.id == "nom_voltage"), None) if views else None)
    supplies = config.get("VDD_NETS") or [config["VDD_PIN"]]
    grounds = config.get("GND_NETS") or [config["GND_PIN"]]
    lines = text.splitlines()
    original = {words[0]: words[2] for line in lines
                if len(words := line.split()) == 3 and words[1] == "power"}
    domains, inputs = pad_power_setup(netlist, config, views)
    rails = set(supplies + grounds) | domains.keys()
    result = [line for line in lines if not re.match(r"^\S+\s+power\s", line)
              and not (len(words := line.split()) > 1 and words[0] in rails and words[1] == "input")]
    unused = unconnected_ports(netlist, config["DESIGN_NAME"]) if netlist else set()
    for name in supplies:
        value = voltages.get(name, nominal if name == supplies[0] else None)
        if value is None:
            value = original.get(name)
        if value is None:
            # No library characterizes an on-chip regulator's output; the design states it.
            value = stated_rail_voltage(config, name)
        if value is None and name in unused:
            continue  # No declared voltage and no connected device: do not invent a voltage.
        if value is None:
            raise ValueError(f"No PDK Liberty voltage or CVC power declaration for {name}")
        name = "/" + name if "/" + name in domains else name
        result.insert(0, f"{name} power {value}")
    for name in grounds:
        value = voltages.get(name, original.get(name, original.get(grounds[0])))
        if value is None:
            raise ValueError(f"No PDK Liberty voltage or CVC power declaration for {name}")
        name = "/" + name if "/" + name in domains else name
        result.insert(0, f"{name} power {value}")
    for name, value in domains.items():
        existing = next((line.split()[2] for line in result
                         if line.split()[:2] == [name, "power"]), None)
        if existing is not None and float(existing) != value:
            raise ValueError(f"Conflicting active PDK Liberty voltages for {name}")
        if existing is None:
            result.insert(0, f"{name} power {value}")
    for name, (low, high) in inputs.items():
        # Replace only the native core-domain default, preserving explicit levels.
        result = [line for line in result if line.split() != [name, "input", "std_input"]]
        if not any(line.split()[:1] == [name] for line in result):
            result.append(f"{name} input min@{low} max@{high}")
    return "\n".join(result) + "\n"


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdk", type=Path, required=True)
    parser.add_argument("--cdl", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    args = parser.parse_args()
    text, models = normalize_cdl(args.cdl.read_text(), args.pdk, args.models.read_text())
    args.cdl.write_text(text)
    (args.cdl.parent / "models").write_text(models)


if __name__ == "__main__":
    main()
