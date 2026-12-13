"""Power-up order of a pad ring whose IO enable is tied to its own IO supply.

A sky130 gpiov2 pad's ENABLE_H wired to the pad's TIE_HI_ESD rises with the IO
supply. The foundry asks for enable_h low during power-up and asserted only once
the low-voltage controls are valid; with a supply-tied ENABLE_H that is met by
supply order: the core supply is valid before the IO supply rises. The chip
preparation records the requirement (`sequence`), and the SDF gate-level
simulation replays it on the powered netlist (`gls_plan`, `bind`). The bench's own
clock and stimulus start when the supplies it drives are valid (`hold_start`).
Conventions: flow/rtl_conventions.json#pad_ring_supply_tied_enable_power_up and
#pad_ring_bench_starts_after_supplies_valid.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Dict, Optional, Tuple

KEY = "pad_ring_supply_tied_enable_power_up"
CONVENTION = "flow/rtl_conventions.json#" + KEY
_TABLE = Path(__file__).resolve().parent.parent / "flow" / "rtl_conventions.json"


def convention() -> dict:
    return json.loads(_TABLE.read_text())[KEY]


RESET_ENABLE_KEY = "pad_ring_reset_receiver_enable"
RESET_ENABLE_CONVENTION = "flow/rtl_conventions.json#" + RESET_ENABLE_KEY


def reset_enable_convention() -> dict:
    """The declared option that takes the output pads' ENABLE_H from a reset receiver."""
    return json.loads(_TABLE.read_text())[RESET_ENABLE_KEY]


def sequence(pads: dict) -> Optional[dict]:
    """The power-up record for the prepared ring, or None when no pad needs one.

    A pad needs it when its master is a convention master and its enable pin is
    tied high by the pad's own constant output (supply-tied). An enable driven by
    a signal (a design-declared power-on reset) has no tie and needs nothing here.
    Each bonded supply port is classed by the pad supply pin its rail feeds.
    """
    rule = convention()["applies_to"]
    enable = rule["enable_pin"]
    tied = sorted(name for name, pad in (pads or {}).items() if isinstance(pad, dict)
                  and pad.get("master") in rule["masters"]
                  and (pad.get("ties") or {}).get(enable) == 1
                  and (pad.get("local_tie_sources") or {}).get(enable) == rule["supply_tie_source"])
    if not tied:
        return None
    classes = convention()["supply_classes"]
    rails = {}
    for name in tied:
        for pin, net in (pads[name].get("power_connections") or {}).items():
            for kind, pins in classes.items():
                if pin in pins:
                    rails.setdefault(net, set()).add(kind)
    ports: Dict[str, list] = {kind: [] for kind in classes}
    unclassified = []
    for pad in pads.values():
        if not isinstance(pad, dict) or not pad.get("is_supply_pad"):
            continue
        fed = (pad.get("derivation") or {}).get("fed_rail")
        connections = pad.get("supply_connections") or {}
        port = pad.get("port")
        kinds = rails.get(connections.get(fed), set())
        if len(kinds) == 1 and isinstance(port, str) and port and connections.get(pad.get("terminal")) == port:
            ports[next(iter(kinds))].append(port)
        else:
            unclassified.append(str(port))
    entry = convention()
    reset_enabled = sorted(name for name, pad in (pads or {}).items()
                           if isinstance(pad, dict) and enable in (pad.get("enable_net") or {}))
    record = {"convention": CONVENTION, "requirement": entry["requirement"],
              "enable_pin": enable, "enable_source": rule["supply_tie_source"], "pads": tied,
              "core_supply_ports": sorted(set(ports["core"])), "io_supply_ports": sorted(set(ports["io"])),
              "ground_ports": sorted(set(ports["ground"])), "unclassified_supply_ports": sorted(unclassified),
              "model_check": entry["model_check"], "sources": entry["sources"]}
    if reset_enabled:
        # Only a chip that declares the option carries these keys; every other record is unchanged.
        record["reset_enabled_pads"] = reset_enabled
        record["reset_enable_convention"] = RESET_ENABLE_CONVENTION
    return record


def citation(record: dict) -> str:
    """The required supply order with where it comes from: the pad-ring record and the foundry lines."""
    lines: Dict[str, list] = {}
    for source in record.get("sources") or []:
        line = re.match(r"(:\d+(?:-\d+)?)", source.get("statement") or "")
        if line:
            lines.setdefault(source["document"], []).append(line[1])
    foundry = "; ".join(f"{document} {', '.join(found)}" for document, found in lines.items())
    return (f"Supply order (our inference from the foundry lines; IO rise at the earliest time the model "
            f"check allows): {record['requirement']} (pad-ring record {record.get('record', 'not written')}; "
            f"foundry: {foundry or 'no line cited'}).")


def gls_plan(project: Path, design: Optional[str] = None) -> Optional[dict]:
    """The prepared ring's power-up record, or None (no native chip, no such pad).

    With `design`, a chip preparation that does not belong to that design (no
    work/flow/chip/config.json, or another DESIGN_NAME: e.g. an IP-route run of
    a project that also holds a chip record) is not this run's ring: None."""
    def unique_object(pairs):
        contents = {}
        for key, value in pairs:
            if key in contents:
                raise ValueError(f"The pad-ring preparation repeats field {key}.")
            contents[key] = value
        return contents

    path = Path(project) / "work/flow/chip/preparation.json"
    if not path.is_file():
        return None
    if design is not None:
        chip_config = path.with_name("config.json")
        if not chip_config.is_file() or json.loads(chip_config.read_text()).get("DESIGN_NAME") != design:
            return None
    prepared = json.loads(path.read_text(), object_pairs_hook=unique_object)
    pads = prepared.get("pads") or {}
    record = sequence(pads)
    if record is None:
        return None
    sides = prepared.get("pad_sides")
    if not isinstance(sides, dict) or any(not isinstance(side, list) for side in sides.values()):
        raise ValueError("The pad-ring preparation lacks its placement list.")
    placed = [name for side in sides.values() for name in side]
    if len(placed) != len(pads) or set(placed) != pads.keys():
        raise ValueError("The pad-ring preparation records do not match its placement list.")
    record["wiring"] = {
        name: (pad["master"], pad["supply_connections"] if pad.get("is_supply_pad")
               else pad["power_connections"])
        for name, pad in pads.items()
        if isinstance(pad, dict) and (name in record["pads"] or pad.get("is_supply_pad"))
    }
    record["record"] = str(path) + ("#power_up_sequence" if prepared.get("power_up_sequence") else "")
    if record["unclassified_supply_ports"] or not record["core_supply_ports"] or not record["io_supply_ports"]:
        record["refused"] = ("The pad-ring power-up phase cannot class every bonded supply port as core, IO "
                             f"or ground ({CONVENTION}): core {record['core_supply_ports']}, IO "
                             f"{record['io_supply_ports']}, unclassified {record['unclassified_supply_ports']}.")
    return record


def validate_wiring(plan: Optional[dict], netlist: str) -> None:
    """Match the preparation record to the ties in the native State netlist."""
    from sdf_gate_sim import _instances

    rule = convention()["applies_to"]
    if plan is None and not any(master in netlist for master in rule["masters"]):
        return
    enable, source = rule["enable_pin"], rule["supply_tie_source"]
    instances = _instances(netlist)
    actual = {name for name, (master, pins) in instances.items()
              if master in rule["masters"] and pins.get(enable) and pins[enable] == pins.get(source)}
    expected = set(plan["pads"]) if plan else set()
    if expected != actual:
        raise ValueError("The pad-ring preparation does not match the native netlist's supply-tied enables: "
                         f"missing {sorted(actual - expected)}, extra {sorted(expected - actual)}.")
    if plan is None:
        return
    supply_pins = {pin for pins in convention()["supply_classes"].values() for pin in pins}
    for name, (master, expected_pins) in plan["wiring"].items():
        actual_master, pins = instances.get(name, (None, {}))
        if (master != actual_master or not isinstance(expected_pins, dict) or not expected_pins
                or (supply_pins & pins.keys()) != (supply_pins & expected_pins.keys())
                or any(not isinstance(net, str) or not net or pins.get(pin) != net
                       for pin, net in expected_pins.items())):
            raise ValueError(f"The pad-ring preparation supply wiring for {name} does not match "
                             "the native powered netlist.")


_CHECK_RE = r"\$setuphold\s*\(\s*posedge\s+{ref}\s*,\s*posedge\s+{data}\s*,\s*(\w+)\s*,\s*(\w+)"


def model_hold_ns(model_sources: Dict[str, str]) -> Tuple[float, str]:
    """The hold limit of the model's reference-to-enable check, and where it is.

    Every variant of the check in the simulated model files must agree; the
    value is the model's own specparam, never a number of ours."""
    from _hdl_code_text import strip_hdl_comments_and_strings

    check = convention()["model_check"]
    pattern = re.compile(_CHECK_RE.format(ref=re.escape(check["reference_pin"]),
                                          data=re.escape(check["enable_pin"])))
    found = {}
    for path, text in model_sources.items():
        code = strip_hdl_comments_and_strings(text)
        bounds = list(re.finditer(r"\b(?:specify|endspecify|endmodule)\b", code))
        checks = {match.start() for match in pattern.finditer(code)}
        for opening, closing in zip(bounds, bounds[1:]):
            if opening[0] != "specify" or closing[0] != "endspecify":
                continue
            body = code[opening.end():closing.start()]
            for match in pattern.finditer(body):
                name = match[2]
                position = opening.end() + match.start()
                checks.remove(position)
                line = code.count("\n", 0, position) + 1
                params = re.findall(r"\bspecparam\s+" + re.escape(name) + r"\s*=\s*([^;]*);", body)
                if len(params) != 1 or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", params[0].strip()):
                    raise ValueError(f"The hold limit {name} of {path}:{line} needs one numeric specparam.")
                hold = float(params[0])
                if not math.isfinite(hold):
                    raise ValueError(f"The hold limit {name} of {path}:{line} is not finite.")
                found[f"{path}:{line}"] = hold
        if checks:
            raise ValueError(f"The pad model {path} has a power-up check outside a complete specify block.")
    if not found or len(set(found.values())) != 1:
        raise ValueError(f"The simulated pad model carries no single {check['reference_pin']} -> "
                         f"{check['enable_pin']} hold limit: {found}.")
    return next(iter(found.values())), ", ".join(sorted(found))


def io_rise_ns(hold_ns: float, sdf_text: str, pads, *, design=None) -> int:
    """IO supply rise time: the model hold limit after the core supply (time 0),
    plus the largest SDF interconnect delay into a pad's reference pin, so the
    reference edge seen by the check precedes the enable edge by the limit;
    rounded up to a whole nanosecond, which any bench precision of 1 ns or
    finer represents without moving it below the limit."""
    from sdf_gate_sim import _SDF_TIMESCALE_RE, _UNIT_S

    if design is not None and re.findall(r'\(DESIGN\s+"([^"]+)"\s*\)', sdf_text) != [design]:
        raise ValueError("The pad-ring SDF does not name the native top design.")
    scales = _SDF_TIMESCALE_RE.findall(sdf_text)
    if len(scales) != 1:
        raise ValueError("The pad-ring SDF needs one explicit TIMESCALE.")
    magnitude, unit = scales[0]
    ns_per_unit = int(magnitude) * _UNIT_S[unit] / _UNIT_S["ns"]
    reference = convention()["model_check"]["reference_pin"]
    if not pads or len(set(pads)) != len(pads):
        raise ValueError("The pad-ring reference delay needs distinct pad instances.")
    destinations = {f"{pad}.{reference}": pad for pad in pads}
    delays = {}
    for match in re.finditer(r"\(INTERCONNECT\s+\S+\s+(\S+)\s+((?:\([^()]*\)\s*)+)\)", sdf_text):
        destination, payload = match.groups()
        if destination not in destinations:
            continue
        groups = re.findall(r"\(([^()]*)\)", payload)
        try:
            slots = [group.split(":") for group in groups]
            fields = [value.strip() for group in slots for value in group if value.strip()]
            values = [float(value) for value in fields]
            number = r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
            valid = (all(len(group) in (1, 3) and any(value.strip() for value in group)
                         for group in slots) and all(re.fullmatch(number, value) for value in fields))
        except ValueError:
            valid = False
        if destination in delays or not valid or not all(math.isfinite(value) for value in values):
            raise ValueError(f"Invalid or ambiguous SDF interconnect delay for {destination}.")
        delays[destination] = max(values)
    missing = destinations.keys() - delays.keys()
    if missing:
        raise ValueError(f"The pad-ring SDF lacks reference delays for {', '.join(sorted(missing))}.")
    return math.ceil(hold_ns + max(0.0, max(delays.values())) * ns_per_unit)


_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_MODULE_BLOCK_RE = re.compile(r"\bmodule\s+(\\\S+|[A-Za-z_][\w$]*)\s*(\((.*?)\))?\s*;(.*?)\bendmodule\b", re.S)
_SUPPLY_DECL_RE = re.compile(r"\bsupply[01]\s+([^;]+);")


_DECLARATION_RE = re.compile(r"\b(?:input|output|inout|supply0|supply1|wire|tri)\b[^;=]*;")


def _model_ports(model_sources: Dict[str, str]) -> Dict[str, dict]:
    """{module: {"ports", "supplies", "bodies"}} over every definition of the module.

    The PDK models define a cell once per `ifdef USE_POWER_PINS` branch: with the
    power pins as ports, and without them as supply0/supply1 nets. Both branches
    are read as text, so a port is a supply port only when the model itself
    declares that name a supply. "bodies" keeps each definition's statements
    other than port and net declarations."""
    modules: Dict[str, dict] = {}
    for text in model_sources.values():
        for match in _MODULE_BLOCK_RE.finditer(_COMMENT_RE.sub(" ", text)):
            name, header, body = match.group(1).lstrip("\\"), match.group(3), match.group(4)
            entry = modules.setdefault(name, {"ports": set(), "supplies": set(), "bodies": []})
            for item in (header or "").split(","):
                words = re.findall(r"\\\S+|[A-Za-z_][\w$]*", re.sub(r"\[[^\]]*\]", " ", item))
                if words:
                    entry["ports"].add(words[-1].lstrip("\\"))
            for declared in _SUPPLY_DECL_RE.findall(body):
                entry["supplies"].update(n.strip().lstrip("\\") for n in declared.split(",") if n.strip())
            rest = re.sub(r"(?m)^\s*`.*$", " ", _DECLARATION_RE.sub(" ", body))
            entry["bodies"].append(rest.strip())
    return modules


def _empty_model(name: str, models: Dict[str, dict], seen=()) -> bool:
    """True when every definition of the cell does nothing: no assign, primitive,
    behaviour or timing, only instances of cells that are themselves empty."""
    from sdf_gate_sim import _INSTANCE_STMT_RE

    if name not in models or name in seen:
        return False
    for body in models[name]["bodies"]:
        rest = body
        for match in _INSTANCE_STMT_RE.finditer(body):
            if not _empty_model(match.group(1), models, (*seen, name)):
                return False
            rest = rest.replace(match.group(0), " ", 1)
        if rest.strip():
            return False
    return True


def simulation_netlist(netlist_text: str, model_sources: Dict[str, str]) -> Tuple[str, Dict[str, int]]:
    """The powered netlist for simulation, without instances of cells that only
    connect rails and do nothing (fill, decap, tap).

    Decided from the resolved model text: a cell is left out only when every
    port of every definition is declared a supply (supply0/supply1) by the model
    AND every definition's body is empty (`_empty_model`). A diode's DIODE, a tie
    cell's HI/LO, a pad's signals or a rail-joining slice's assign keep the cell.
    Returns the text and the left-out instance count per cell type. An empty
    netlist, a cell with no model or a model with no port list is refused."""
    from sdf_gate_sim import _INSTANCE_STMT_RE, _MODULE_RE, _VERILOG_NON_CELL_WORDS

    if not (netlist_text or "").strip() or not _MODULE_RE.search(netlist_text):
        raise ValueError("The powered netlist for the pad-ring power-up phase is empty.")
    defined = set(_MODULE_RE.findall(netlist_text))
    models = _model_ports(model_sources)
    supply_only: Dict[str, bool] = {}
    keep_spans, dropped = [], {}
    cursor = 0
    for match in _INSTANCE_STMT_RE.finditer(netlist_text):
        master = match.group(1)
        if master in _VERILOG_NON_CELL_WORDS or master in defined:
            continue
        if master not in supply_only:
            if master not in models:
                raise ValueError(f"The powered netlist instantiates {master}, which no resolved cell model defines.")
            if not models[master]["ports"]:
                raise ValueError(f"The cell model of {master} has no port list.")
            supply_only[master] = (models[master]["ports"] <= models[master]["supplies"]
                                   and _empty_model(master, models))
        if supply_only[master]:
            keep_spans.append(netlist_text[cursor:match.start()])
            cursor = match.end()
            dropped[master] = dropped.get(master, 0) + 1
    keep_spans.append(netlist_text[cursor:])
    return "".join(keep_spans), dict(sorted(dropped.items()))


def check_sdf_netlist(simulated_text: str, sdf_netlist_text: str, model_sources: Dict[str, str]) -> None:
    """Refuse when the simulated powered netlist is not the netlist the SDF was
    written for: every instance of the SDF's netlist must be simulated with the
    same cell, and an instance only the powered view has must be a cell whose
    model is empty (e.g. a corner pad), so the SDF had nothing to annotate on it."""
    from sdf_gate_sim import _instances

    simulated, annotated = _instances(simulated_text), _instances(sdf_netlist_text)
    if not annotated:
        raise ValueError("The netlist the SDF was written for has no instances.")
    models = _model_ports(model_sources)
    missing = sorted(name for name in annotated if name not in simulated)
    changed = sorted(name for name in annotated if name in simulated and simulated[name][0] != annotated[name][0])
    extra = sorted(name for name, (master, _) in simulated.items()
                   if name not in annotated and not _empty_model(master, models))
    if missing or changed or extra:
        raise ValueError("The powered netlist does not match the netlist its SDF was written for: "
                         f"missing {missing[:5]}{'...' if len(missing) > 5 else ''} ({len(missing)}), "
                         f"different cell {changed[:5]} ({len(changed)}), "
                         f"extra active {extra[:5]} ({len(extra)}).")


#: Run-time argument that carries the IO supply rise time (whole ns) into the
#: bench, so one compile of a bench serves every corner.
RISE_PLUSARG = "FLOW_IO_RISE_NS"


#: The bench's own sequence starts once the supplies the bench drives are valid.
START_KEY = "pad_ring_bench_starts_after_supplies_valid"
START_CONVENTION = "flow/rtl_conventions.json#" + START_KEY
_WORD_RE = re.compile(r"\\\S+|[A-Za-z_$][\w$]*")
_BLOCK_END = {"begin": ("end",), "fork": ("join", "join_any", "join_none")}
_HEADED = {"if", "for", "repeat", "while", "wait", "foreach"}
_DECLARES = {"integer", "int", "reg", "logic", "bit", "byte", "shortint", "longint", "real", "realtime", "time",
             "string", "automatic", "static", "var", "parameter", "localparam", "event"}
_ASSIGNS_RE = re.compile(r"(?:\\\S+\s|[A-Za-z_][\w$.]*)\s*(?:\[[^\]]*\]\s*)*<?=(?!=)|\{[^{}]*\}\s*<?=(?!=)")


def _space(code: str, at: int) -> int:
    while at < len(code) and code[at].isspace():
        at += 1
    return at


def _closing(code: str, at: int) -> int:
    """Offset just past the parenthesis group that opens at `at`."""
    if at >= len(code) or code[at] != "(":
        raise ValueError("unread statement")
    depth = 0
    for index in range(at, len(code)):
        depth += {"(": 1, ")": -1}.get(code[index], 0)
        if not depth:
            return index + 1
    raise ValueError("unread statement")


def _statement_end(code: str, at: int) -> int:
    """Offset just past the one procedural statement that starts at `at` (comments and strings blanked)."""
    at = _space(code, at)
    if at >= len(code) or code[at] == "`":
        raise ValueError("unread statement")
    if code[at] in "#@":
        at = _space(code, at + 1)
        if code[at] == "(":
            return _statement_end(code, _closing(code, at))
        token = re.compile(r"\*|[\w$.']+").match(code, at)
        if token is None:
            raise ValueError("unread statement")
        return _statement_end(code, token.end())
    word = _WORD_RE.match(code, at)
    name = word[0] if word else ""
    if name in _BLOCK_END:
        at = _space(code, word.end())
        if code[at] == ":":
            at = _WORD_RE.match(code, _space(code, at + 1)).end()
        while True:
            at = _space(code, at)
            closing = _WORD_RE.match(code, at)
            if closing and closing[0] in _BLOCK_END[name]:
                at = closing.end()
                label = _space(code, at)
                if code[label:label + 1] == ":":
                    at = _WORD_RE.match(code, _space(code, label + 1)).end()
                return at
            at = _statement_end(code, at)
    if name in _HEADED:
        at = _statement_end(code, _closing(code, _space(code, word.end())))
        otherwise = _WORD_RE.match(code, _space(code, at))
        if name == "if" and otherwise and otherwise[0] == "else":
            at = _statement_end(code, otherwise.end())
        return at
    if name == "forever":
        return _statement_end(code, word.end())
    if name in {"case", "casex", "casez", "do", "unique", "unique0", "priority", "assert", "assume", "cover",
                "else", "end", "join", "endcase", "endmodule", "endgenerate", "initial", "always", "final"}:
        raise ValueError("unread statement")
    depth = 0
    for index in range(at, len(code)):
        depth += {"(": 1, ")": -1}.get(code[index], 0)
        if code[index] == ";" and not depth:
            return index + 1
    raise ValueError("unread statement")


def _takes_no_time(code: str, at: int, end: int) -> bool:
    """A declaration, a plain assignment, a system task call, or a `for` over one of them."""
    at = _space(code, at)
    statement = code[at:end]
    if re.search(r"[#@]|->", statement):
        return False
    word = _WORD_RE.match(statement)
    name = word[0] if word else ""
    if name == "for":
        return _takes_no_time(code, _closing(code, _space(code, at + word.end())), end)
    if name in _HEADED or name in _BLOCK_END or name in {"forever", "disable", "return"}:
        return False
    declares = name in _DECLARES or re.match(r"[A-Za-z_][\w$]*\s+[A-Za-z_][\w$]*\s*[;=,\[]", statement)
    return bool(name.startswith("$") or declares or _ASSIGNS_RE.match(statement))


def hold_start(tb_text: str, instance_at: int, valid: str) -> Tuple[str, dict]:
    """Start the bench's own sequence when `valid` rises (START_CONVENTION).

    In the bench module that holds the DUT instance, every `initial` waits for
    `valid` before its first statement that can take time, and every `always`
    that is not started by an event waits for it on each pass. Declared initial
    values and the assignments an `initial` makes before that statement stay at
    time 0, so a reset the bench asserts there is held through power-up; clock
    generators and time-driven stimulus keep their authored statements and run
    from the supply-valid instant on. A bench whose processes cannot all be read
    is left as authored, with the reason in the record: its start-up violations
    then stay reported."""
    from _hdl_code_text import strip_hdl_comments_and_strings

    code = strip_hdl_comments_and_strings(tb_text)
    headers = [match for match in re.finditer(r"(?m)^\s*module\s+[A-Za-z_][\w$]*\b[^;]*;", code)
               if match.end() <= instance_at]
    closing = re.compile(r"\bendmodule\b").search(code, instance_at)
    as_authored = lambda reason: (tb_text, {"convention": START_CONVENTION, "bound": False, "reason": reason})
    if not headers or closing is None:
        return as_authored("the bench module of the DUT instance is not found")
    wait, edits, counts = f"wait ({valid});", [], {"initial": 0, "always": 0}
    try:
        for process in re.finditer(r"(?<![\w$.`\\])(initial|always)(?![\w$])", code[:closing.start()]):
            if process.start() < headers[-1].end():
                continue
            body = _space(code, process.end())
            end = _statement_end(code, body)
            if process[1] == "always":
                if code[body] == "@":
                    continue
                edits += [(body, f"begin {wait} "), (end, " end")]
            else:
                word = _WORD_RE.match(code, body)
                if word and word[0] == "begin":
                    at = _space(code, word.end())
                    if code[at] == ":":
                        at = _WORD_RE.match(code, _space(code, at + 1)).end()
                    while True:  # the statements that take no time stay at time 0
                        at = _space(code, at)
                        last = _WORD_RE.match(code, at)
                        following = None if last and last[0] == "end" else _statement_end(code, at)
                        if following is None or not _takes_no_time(code, at, following):
                            break
                        at = following
                    if following is None:
                        continue
                    edits.append((at, wait + " "))
                elif _takes_no_time(code, body, end):
                    continue
                else:
                    edits += [(body, f"begin {wait} "), (end, " end")]
            counts[process[1]] += 1
    except (ValueError, IndexError, AttributeError):
        return as_authored("a process of the bench is not read as a procedural statement")
    if not edits:
        return as_authored("the bench module has no process that takes time")
    for at, inserted in sorted(edits, reverse=True):
        tb_text = tb_text[:at] + inserted + tb_text[at:]
    at = headers[-1].end()
    tb_text = tb_text[:at] + f"\nreg {valid} = 1'b0;" + tb_text[at:]
    return tb_text, {"convention": START_CONVENTION, "bound": True, "signal": valid,
                     "initial_blocks_waiting": counts["initial"], "always_blocks_waiting": counts["always"]}


def bench_start_detail(records: list) -> str:
    """How many cases started their bench at the supply-valid instant, and how many ran as authored."""
    starts = [record.get("bench_start") or {} for record in records]
    bound = sum(1 for start in starts if start.get("bound"))
    reasons = sorted({start.get("reason") or "the bench is not a Verilog bench" for start in starts
                      if not start.get("bound")})
    return (f"Bench start ({START_CONVENTION}): in {bound} of {len(starts)} case(s) the bench module's free-running "
            "`always` and time-taking `initial` blocks, the only processes edited, wait for the IO supply rise with "
            "their initial values, reset included, held; an `always` started by an event and other modules of the "
            "bench file are not edited"
            + (f"; {len(starts) - bound} case(s) run as authored from 0 ns ({'; '.join(reasons)}), so their "
               "start-up violations stay reported" if len(starts) > bound else "") + ". ")


def bind(tb_text: str, dut_module: str, dut_instance: str, plan: dict, t_io_ns: int
         ) -> Tuple[str, dict]:
    """Connect the chip's supply ports with the power-up phase in the bench.

    Ground and core supply ports are driven 0 and 1 from time 0; IO supply ports
    are 0 until the rise time, then 1. The rise time is read at run time from
    +FLOW_IO_RISE_NS=<ns> (`plusarg(t_io_ns)`), which the caller passes to the
    simulator; the bench text does not depend on it, and a missing value stops
    the simulation. An authored supply can only be credited after its own
    sequence is measured."""
    from sdf_gate_sim import _INSTANCE_STMT_RE

    instance = next((match for match in _INSTANCE_STMT_RE.finditer(tb_text)
                     if match[1] == dut_module and match[2].lstrip("\\") == dut_instance), None)
    if instance is None:
        raise ValueError(f"No native DUT instance {dut_instance!r} for the pad-ring power-up phase.")
    connections = instance[3]
    if (connections.strip() and not connections.lstrip().startswith(".")) or ".*" in connections:
        raise ValueError("The pad-ring power-up phase needs named DUT connections.")
    levels = {**{port: 0 for port in plan["ground_ports"]}, **{port: 1 for port in plan["core_supply_ports"]},
              **{port: "io" for port in plan["io_supply_ports"]}}
    authored = [port for port in levels
                if re.search(r"\.\s*\\?" + re.escape(port) + r"\s*\(", connections)]
    if authored:
        raise ValueError("Cannot establish the automatic pad-ring power-up with authored supply connections: "
                         + ", ".join(authored))
    start = None
    if plan["io_supply_ports"]:
        valid = "flow_supplies_valid"
        while re.search(r"\b" + valid + r"\b", tb_text):
            valid += "_"
        tb_text, start = hold_start(tb_text, instance.start(), valid)
        instance = next(match for match in _INSTANCE_STMT_RE.finditer(tb_text)
                        if match[1] == dut_module and match[2].lstrip("\\") == dut_instance)
    declarations, driven = [], {}
    for port, level in levels.items():
        rail = "flow_supply_" + re.sub(r"\W", "_", port)
        while re.search(r"\b" + rail + r"(?:_drive|_rise_ns)?\b", tb_text):
            rail += "_"
        if level == "io":
            declarations.append(f"reg {rail}_drive = 1'b0;\nwire {rail} = {rail}_drive;\n"
                                f"integer {rail}_rise_ns;\n"
                                f"initial begin\n"
                                f"  if (!$value$plusargs(\"{RISE_PLUSARG}=%d\", {rail}_rise_ns))\n"
                                f"    $fatal(1, \"{RISE_PLUSARG} is required by the pad-ring power-up phase\");\n"
                                f"  #({rail}_rise_ns * 1ns) {rail}_drive = 1'b1;\n"
                                + (f"  {start['signal']} = 1'b1;\n" if start and start["bound"] else "")
                                + "end")
        else:
            declarations.append(f"wire {rail} = 1'b{level};")
        driven[port] = rail
        connections = connections.rstrip() + (", " if connections.strip() else "") + f".{port}({rail})"
    record = {"convention": plan["convention"], "requirement": plan["requirement"],
              "netlist_view": "powered (pnl, USE_POWER_PINS)", "pads": len(plan["pads"]),
              "ground_ports_0_from_ns": {port: 0 for port in plan["ground_ports"] if port in driven},
              "core_supply_ports_1_from_ns": {port: 0 for port in plan["core_supply_ports"] if port in driven},
              "io_supply_ports_1_from_ns": {port: t_io_ns for port in plan["io_supply_ports"] if port in driven}}
    if start is not None:
        record["bench_start"] = start
    if not declarations:
        return tb_text, record
    return (tb_text[:instance.start()] + "\n" + "\n".join(declarations) + "\n"
            + tb_text[instance.start():instance.start(3)] + connections + tb_text[instance.end(3):]), record


def plusarg(t_io_ns: int) -> str:
    """The simulator argument that sets the bound bench's IO supply rise time."""
    if isinstance(t_io_ns, bool) or not isinstance(t_io_ns, int) or t_io_ns < 0:
        raise ValueError(f"Invalid IO supply rise time {t_io_ns!r} ns.")
    return f"+{RISE_PLUSARG}={t_io_ns}"
