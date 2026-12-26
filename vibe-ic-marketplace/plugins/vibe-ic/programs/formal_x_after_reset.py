"""X-after-reset proof of the produced RTL with Yosys xprop and SymbiYosys.

Every flip-flop starts unknown (X). The documented resets are held at their
active level for the documented number of cycles; afterwards every input is
free but defined. An undriven net is X too (setundef -undriven -undef): nothing
in silicon defines it. SymbiYosys then proves that no primary output is X on any
cycle after release. The verdict is SBY's own status.

A declared interface payload (address/data) may be X only in a cycle where its
own declared strobe, with its declared active level, is proven known and
inactive (flow/rtl_conventions.json interface_payload_qualification, a
convention named in the detail). A payload without a declared strobe and
polarity is asserted like every other output.

A declared delayed-response channel (declaration.json delayed_response_channels,
with its document source) constrains only the environment: a reply is sampled
only for an accepted request that still has none. A reset of the design does not
cancel a reply already owed, so replies may arrive after a later reset. Covers
show that constrained traffic, with and without such a reset, is reachable.

The design's own formal collateral may name helper invariants
(phase2/stage1/formal/x_after_reset_helpers.json). Every helper is asserted in
the same proof as the outputs and never assumed.

Internal flip-flops are not asserted: a register the design leaves out of its
reset (a documented minimal-reset strategy, a datapath loaded before use) is
not a blocking requirement (flow/rtl_conventions.json
register_initial_value.physical_delivery). An unknown that matters reaches an
output and fails there.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

KEY = "x_after_reset:prove"
NAME = "SymbiYosys.x_after_reset"
WRAPPER = "vibeic_x_after_reset"


def documented_reset(project):
    """({port: active level}, cycles or None) from the generated L8/L9 documents."""
    from l8_clock_reset_waveform_emit import _records, _scopes

    levels, cycles = {}, None
    for pattern in ("L8*.json", "L9*.json"):
        for path in sorted((Path(project) / "phase1/generated_docs").glob(pattern)):
            document = json.loads(path.read_text())
            for scope in _scopes(document):
                containers = [scope]
                if isinstance(scope.get("clock_and_reset_waveform"), dict):
                    containers.append(scope["clock_and_reset_waveform"])
                for container in containers:
                    for row in _records(container, "resets", "reset_domains"):
                        name, polarity = row.get("source_pin") or row.get("name"), row.get("polarity")
                        if name and polarity in {"active_low", "active_high"}:
                            levels.setdefault(name, set()).add(int(polarity == "active_high"))
                constants = scope.get("timing_constants")
                value = constants.get("reset_release_cycles") if isinstance(constants, dict) else None
                if type(value) is int and value > 0:
                    cycles = max(cycles or 0, value)
    return levels, cycles


def convention_resets(project):
    """Resets Phase 1 took from flow/rtl_conventions.json#reset_port_naming."""
    from l8_clock_reset_waveform_emit import _records, _scopes

    names = set()
    for pattern in ("L8*.json", "L9*.json"):
        for path in sorted((Path(project) / "phase1/generated_docs").glob(pattern)):
            for scope in _scopes(json.loads(path.read_text())):
                containers = [scope]
                if isinstance(scope.get("clock_and_reset_waveform"), dict):
                    containers.append(scope["clock_and_reset_waveform"])
                for container in containers:
                    for row in _records(container, "resets", "reset_domains"):
                        rule = ((row.get("semantic_provenance") or {}).get("polarity") or {}).get("rule")
                        if rule == "reset_port_naming" and (row.get("source_pin") or row.get("name")):
                            names.add(row.get("source_pin") or row.get("name"))
    return names


def payload_strobes(project, outputs):
    """{payload output: (strobe output, active level)} from the interface declaration.

    The roles come from flow/rtl_conventions.json; the ports from the design's
    plugin_output/declaration.json. Only declared top outputs take part, and only
    a strobe whose active level is declared (<key>_active: high|low); there is no
    default polarity."""
    conventions = json.loads((Path(__file__).resolve().parents[1] / "flow/rtl_conventions.json").read_text())
    rule = conventions.get("interface_payload_qualification") or {}
    strobes, payloads = rule.get("strobe_roles", []), rule.get("payload_roles", [])
    try:
        declaration = json.loads((Path(project) / "plugin_output/declaration.json").read_text())
    except (OSError, ValueError):
        return {}
    outputs, found = set(outputs), {}

    def visit(node):
        if isinstance(node, list):
            for item in node:
                visit(item)
        if not isinstance(node, dict):
            return
        for value in node.values():
            visit(value)
        names = {key: value for key, value in node.items() if isinstance(value, str) and value in outputs}
        for key, strobe in names.items():
            operation, _, role = key.rpartition("_")
            if not operation or role not in strobes:
                continue
            polarity = str(node.get(f"{key}_active", "")).lower()
            if polarity not in {"high", "low"}:
                continue
            level = int(polarity == "high")
            for other, payload in names.items():
                prefix, _, kind = other.rpartition("_")
                if prefix == operation and kind in payloads and payload != strobe:
                    found[payload] = (strobe, level)

    visit(declaration)
    return found


def response_channels(project, inputs, qualified, levels):
    """Bind declared delayed responses to their public request and grant ports."""
    try:
        declaration = json.loads((Path(project) / "plugin_output/declaration.json").read_text())
    except (OSError, ValueError):
        return []
    channels = []
    strobes = {strobe for strobe, level in qualified.values() if level == 1}
    bindings = declaration.get("delayed_response_channels") if isinstance(declaration, dict) else None
    for binding in bindings if isinstance(bindings, list) else []:
        if not isinstance(binding, dict) or not binding.get("source"):
            continue
        request, grant, response, reset = (binding.get(role) for role in ("request", "grant", "response", "reset"))
        if not all(isinstance(port, str) for port in (request, grant, response, reset)):
            continue
        if (request in strobes and (grant, 1) in inputs and (response, 1) in inputs
                and len({grant, response}) == 2 and reset in levels):
            channels.append((request, grant, response, reset, str(binding["source"])))
    return channels


HELPERS = "phase2/stage1/formal/x_after_reset_helpers.json"
_HELPER_TOKEN = re.compile(r"\s*(?:(\d+'[bdh][0-9a-fA-F_]+|\d+)|([A-Za-z_]\w*)|(\|\||&&|==|!=|<=|>=|[!~&|^<>+\-?:,()\[\]{}]))")


def helper_expression(text, names):
    """A helper expression over the declared aliases, or ValueError.

    Only literals, aliases, known(alias) and operators pass, inside balanced
    brackets. A helper therefore always stays the condition of one assertion."""
    out, open_brackets, position, text = [], [], 0, text.strip()
    while position < len(text):
        token = _HELPER_TOKEN.match(text, position)
        if token is None:
            raise ValueError(f"helper expression {text!r}: unsupported text at {text[position:][:20]!r}")
        position = token.end()
        literal, name, symbol = token.groups()
        if name == "known":
            call = re.compile(r"\s*\(\s*([A-Za-z_]\w*)\s*\)").match(text, position)
            if call is None or call[1] not in names or names[call[1]][1] is None:
                raise ValueError(f"helper expression {text!r}: known() takes one design signal alias")
            out.append(f"({names[call[1]][1]} == 0)")
            position = call.end()
        elif name:
            if name not in names:
                raise ValueError(f"helper expression {text!r}: {name} is no declared alias")
            out.append(names[name][0])
        else:
            if symbol in ("(", "[", "{"):
                open_brackets.append(symbol)
            elif symbol in (")", "]", "}") and (
                    not open_brackets or open_brackets.pop() != {")": "(", "]": "[", "}": "{"}[symbol]):
                raise ValueError(f"helper expression {text!r}: unbalanced brackets")
            out.append(literal or symbol)
    if open_brackets or not out:
        raise ValueError(f"helper expression {text!r}: " + ("unbalanced brackets" if open_brackets else "empty"))
    return " ".join(out)


def helper_invariants(project):
    """The design's helper invariants for this proof, or None when it ships none."""
    path = Path(project) / HELPERS
    return json.loads(path.read_text()) if path.is_file() else None


def _helper_assertions(helpers, unknown, outputs, channels):
    """(wires, port connections, assertions) of the helper invariants.

    Every flip-flop outside `known_when` is asserted known unconditionally."""
    index_of, widths = {name: index for index, (name, _) in enumerate(unknown)}, dict(unknown)
    names, wires, connections = {}, [], []
    replies = {channel[2]: f"vibeic_pending_{number}" for number, channel in enumerate(channels)}
    for alias, signal in (helpers.get("signals") or {}).items():
        if not re.fullmatch(r"[A-Za-z_]\w*", alias) or alias == "known":
            raise ValueError(f"helper alias {alias!r} is not an identifier")
        if isinstance(signal, dict):
            if signal.get("outstanding_replies") not in replies:
                raise ValueError(f"helper alias {alias}: no declared delayed response {signal.get('outstanding_replies')}")
            names[alias] = (replies[signal["outstanding_replies"]], None)
        elif signal not in index_of or signal in outputs:
            raise ValueError(f"helper alias {alias}: {signal} is no flip-flop of the proof top")
        else:
            index = index_of[signal]
            names[alias] = (f"vibeic_xr_h_{index}", f"vibeic_xr_x_{index}")
            wire = f"  wire [{widths[signal] - 1}:0] vibeic_xr_h_{index};"
            if wire not in wires:
                wires.append(wire)
                connections.append(f".{_id(signal + '_d')}(vibeic_xr_h_{index})")
    assertions, conditional = [], {}
    for row in helpers.get("known_when") or []:
        signal, bits = row["signal"], row.get("bits")
        if signal not in index_of or signal in outputs:
            raise ValueError(f"helper known_when: {signal} is no flip-flop of the proof top")
        width = widths[signal]
        high, low = (width - 1, 0) if bits is None else (int(bit) for bit in str(bits).split(":")) \
            if ":" in str(bits) else (int(bits), int(bits))
        if not width > high >= low >= 0:
            raise ValueError(f"helper known_when: {signal}[{bits}] is out of range")
        conditional.setdefault(signal, set()).update(range(low, high + 1))
        assertions.append(f"vibeic_xr_x_{index_of[signal]}[{high}:{low}] == 0 || "
                          f"!({helper_expression(row['when'], names)})")
    for name, index in index_of.items():
        if name in outputs:
            continue
        rest = set(range(widths[name])) - conditional.get(name, set())
        if name not in conditional:
            assertions.append(f"vibeic_xr_x_{index} == 0")
        elif rest:
            assertions += [f"vibeic_xr_x_{index}[{bit}] == 0" for bit in sorted(rest)]
    assertions += [helper_expression(row["holds"], names) for row in helpers.get("invariants") or []]
    return wires, connections, assertions


FETCH_CONVENTION = "processor_instruction_stream_in_declared_isa"
COVER_DEPTH = 100  # run budget of the vacuity cover; not reaching it is NOT_MEASURED, never PASS


def instruction_fetch_assumption(project):
    """The declared-ISA fetch assumption, or {"not_applied": reason}.

    Every fact comes from the design's declaration and input documents; the
    encodings come from flow/isa_encodings.json. Nothing is guessed by name."""
    plugin = Path(__file__).resolve().parents[1]
    try:
        declaration = json.loads((Path(project) / "plugin_output/declaration.json").read_text())
    except (OSError, ValueError):
        return {"not_applied": "no declaration.json"}
    fetch, extensions = declaration.get("instruction_fetch"), declaration.get("isa_extensions")
    if not isinstance(extensions, list) or not extensions:
        return {"not_applied": "the declaration names no ISA (isa_extensions)"}
    docs = sorted((Path(project) / "input").rglob("*.md")) if (Path(project) / "input").is_dir() else []
    base, citations, promises, misaligned, trap_lines = None, [], [], [], []
    for path in docs:
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if re.search(r"misalign|unaligned|非對齊|未對齊", line, re.I) and re.search(
                    r"support|trap|exception|支援|例外|陷入", line, re.I):
                misaligned.append(f"{path.name}:{number}")
            if re.search(r"WITH_CSR|Zicsr", line):
                trap_lines.append(f"{path.name}:{number}")
            found = re.search(r"\bRV(32|64)I", line)
            if found and base in (None, "rv" + found.group(1)):
                base = "rv" + found.group(1)
                citations.append(f"{path.name}:{number}")
            if re.search(r"illegal|非法指令", line, re.I) and re.search(
                    r"trap|exception|defined|例外|陷入|定義", line, re.I):
                promises.append(f"{path.name}:{number}")
    if promises:
        return {"not_applied": "the documents promise illegal-instruction behaviour at " + ", ".join(promises)}
    if base is None:
        return {"not_applied": "no input document names the base ISA (RV32I/RV64I)"}
    if not (isinstance(fetch, dict) and isinstance(fetch.get("data"), str) and isinstance(fetch.get("valid"), str)):
        return {"not_applied": "the declaration binds no instruction fetch (instruction_fetch.data/valid)"}
    table = json.loads((plugin / "flow/isa_encodings.json").read_text())["isa"].get(base, {})
    missing = [name for name in extensions if name not in table]
    if missing:
        return {"not_applied": f"no {base} encodings for declared extension(s) {', '.join(missing)}"}
    encodings = [row for name in extensions for row in table[name]]
    signals = {"data": fetch["data"], "valid": fetch["valid"]}
    with_csr = declaration.get("WITH_CSR")
    if misaligned:
        alignment = {"applied": False, "reason": "the documents declare misaligned behaviour at " + ", ".join(misaligned)}
    elif "Zicsr" in extensions or with_csr not in (None, 0, False, "0"):
        alignment = {"applied": False, "reason": "the design declares a trap mechanism (Zicsr / WITH_CSR)"}
    else:
        alignment = {"applied": True, "document_lines": trap_lines[:4] + ["plugin_output/declaration.json: "
                     f"isa_extensions={extensions}, WITH_CSR={with_csr}"],
                     "fetch_alignment_bytes": json.loads((plugin / "flow/isa_encodings.json").read_text())
                     ["instruction_alignment_bytes"]["with_C" if "C" in extensions else "without_C"],
                     "expressed": []}
        if isinstance(fetch.get("address"), str):
            signals["address"] = fetch["address"]
            alignment["expressed"].append("control-transfer target (fetch address) aligned")
    return {"convention": FETCH_CONVENTION, "base": base, "extensions": list(extensions),
            "data": fetch["data"], "valid": fetch["valid"], "document_lines": citations[:4],
            "encodings": encodings, "signals": signals, "alignment": alignment}


def _label(name):
    return re.sub(r"\W", "_", name)


def _ports(document):
    modules = document.get("modules", {})
    tops = [name for name, body in modules.items() if str(body.get("attributes", {}).get("top", "0")).strip("0")]
    top = tops[0] if len(tops) == 1 else next(iter(modules)) if len(modules) == 1 else None
    if top is None:
        return None, [], []
    ports = modules[top].get("ports", {})
    inputs = [(name, len(port["bits"])) for name, port in ports.items() if port["direction"] == "input"]
    unknown = [(name[:-2], len(port["bits"])) for name, port in ports.items()
               if port["direction"] == "output" and name.endswith("_x") and name[:-2] + "_d" in ports]
    return top, inputs, unknown


def _output_names(path):
    """Output port names of the top module before `expose` added any port."""
    try:
        modules = json.loads(Path(path).read_text()).get("modules", {})
    except (OSError, ValueError):
        return None
    tops = [body for body in modules.values() if str(body.get("attributes", {}).get("top", "0")).strip("0")]
    body = tops[0] if len(tops) == 1 else next(iter(modules.values())) if len(modules) == 1 else {}
    return {name for name, port in body.get("ports", {}).items() if port["direction"] == "output"}


def _id(name):
    return "\\" + name + " "


def wrapper(top, inputs, unknown, levels, cycles, clock=None, qualified=None, fetch=None, exposed=(), channels=(), *,
            lemmas=(), helpers=None, outputs=()):
    """The reset sequence and one assertion per output X mask.

    `qualified` maps a payload output to (strobe output, active level): its X
    is accepted only while the strobe is known and inactive. With `helpers`, only
    `outputs` are asserted as outputs; the flip-flops carry the helper assertions,
    which hold from power-on, not only after release."""
    qualified = {name: value for name, value in (qualified or {}).items()
                 if name in dict(unknown) and value[0] in dict(unknown)}
    reset_steps = 2 * cycles if clock else cycles
    width = max(1, reset_steps.bit_length())
    lines = [f"module {WRAPPER} (" + ", ".join(_id(name) for name, _ in inputs) + ");"]
    lines += [f"  input [{width_ - 1}:0] {_id(name)};" for name, width_ in inputs]
    lines += [f"  reg [{width - 1}:0] vibeic_xr_cycles = 0;",
              f"  wire vibeic_xr_released = vibeic_xr_cycles >= {reset_steps};",
              "  always @($global_clock) if (!vibeic_xr_released) vibeic_xr_cycles <= vibeic_xr_cycles + 1;"]
    if clock:
        lines += [f"  reg vibeic_xr_clock = {int(clock[1] == 'negedge')};",
                  "  always @($global_clock) vibeic_xr_clock <= !vibeic_xr_clock;",
                  f"  always @* if (!vibeic_xr_released) assume ({_id(clock[0])} == vibeic_xr_clock);"]
    connections = []
    for name, width_ in inputs:
        if name in levels:
            lines.append(f"  wire [{width_ - 1}:0] vibeic_xr_reset_{len(connections)} = "
                         f"vibeic_xr_released ? {_id(name)} : {{{width_}{{1'b{levels[name]}}}}};")
            connections.append(f".{_id(name)}(vibeic_xr_reset_{len(connections)})")
        else:
            connections.append(f".{_id(name)}({_id(name)})")
    labels, index_of = {}, {name: index for index, (name, _) in enumerate(unknown)}
    strobes = {strobe for strobe, _ in qualified.values()}
    guards, invariants = {}, []

    def flop_values(values, *, negate=False):
        """Match known values, or refute a conjunction by a known mismatch.

        The data rail is not meaningful when its X mask is set. In particular,
        an unknown antecedent cannot make an implication vacuously true.
        """
        if not values:
            raise ValueError("empty flop condition")
        terms = []
        for name, value in values.items():
            if type(value) is not int or not 0 <= value < 1 << dict(unknown)[name]:
                raise ValueError("invalid flop value")
            strobes.add(name)
            index = index_of[name]
            op = "!=" if negate else "=="
            terms.append(f"(vibeic_xr_x_{index} == 0 && vibeic_xr_d_{index} {op} {value})")
        return (" || " if negate else " && ").join(terms)

    # Project hints can only change auxiliary assertions. No HDL or assumptions.
    for rule in lemmas:
        if "unless" in rule:
            guard = flop_values(rule["unless"])
            for name in rule["flops"]:
                if name in outputs or name not in index_of:
                    raise ValueError("only exposed flops can be guarded")
                guards.setdefault(name, []).append(guard)
        else:
            invariants.append(f"    assert (({flop_values(rule['when'], negate=True)}) || ({flop_values(rule['then'])}));")
    tags = {name: tag for tag, name in (fetch or {}).get("signals", {}).items()}
    for name, width_ in exposed:
        tag = tags[name]
        lines += [f"  wire [{width_ - 1}:0] vibeic_xr_fetch_{tag}_d, vibeic_xr_fetch_{tag}_x;"]
        connections += [f".{_id(name + '_d')}(vibeic_xr_fetch_{tag}_d)", f".{_id(name + '_x')}(vibeic_xr_fetch_{tag}_x)"]
    bound = {name for name, _ in exposed}
    for index, (name, width_) in enumerate(unknown):
        # A bound signal that is itself a primary output is still checked; its
        # ports are already connected to the fetch wires above.
        if name in bound:
            lines.append(f"  wire [{width_ - 1}:0] vibeic_xr_x_{index} = vibeic_xr_fetch_{tags[name]}_x;")
        else:
            lines.append(f"  wire [{width_ - 1}:0] vibeic_xr_x_{index};")
            connections.append(f".{_id(name + '_x')}(vibeic_xr_x_{index})")
        if name in strobes or (fetch and name in {strobe for strobe, _ in (fetch.get("strobes") or [])}):
            if name in bound:
                lines.append(f"  wire [{width_ - 1}:0] vibeic_xr_d_{index} = vibeic_xr_fetch_{tags[name]}_d;")
            else:
                lines.append(f"  wire [{width_ - 1}:0] vibeic_xr_d_{index};")
                connections.append(f".{_id(name + '_d')}(vibeic_xr_d_{index})")
        labels[f"known_{index}"] = name
    helper_assertions = []
    if helpers is not None:
        wires, more, helper_assertions = _helper_assertions(helpers, unknown, outputs, channels)
        lines += wires
        connections += more
    lines.append(f"  {_id(top)}vibeic_xr_dut (" + ", ".join(connections) + ");")
    if fetch and exposed:
        legal = " || ".join(f"((vibeic_xr_fetch_data_d & 32'h{int(row['mask'], 16):08x}) == 32'h{int(row['match'], 16):08x})"
                            for row in fetch["encodings"])
        fetched = "vibeic_xr_fetch_valid_d && vibeic_xr_fetch_valid_x == 0 && vibeic_xr_fetch_data_x == 0"
        def matches(word, row):
            return f"(({word} & 32'h{int(row['mask'], 16):08x}) == 32'h{int(row['match'], 16):08x})"
        lines += [f"  wire vibeic_xr_fetched = vibeic_xr_released && {fetched};",
                  f"  always @* if (vibeic_xr_fetched) declared_isa: assume ({legal});"]
        if "address" in set(tags.values()):
            low = fetch["alignment"]["fetch_alignment_bytes"].bit_length() - 2
            lines.append("  always @* if (vibeic_xr_released && vibeic_xr_fetch_valid_d && vibeic_xr_fetch_valid_x == 0 && "
                         f"vibeic_xr_fetch_address_x[{low}:0] == 0) fetch_aligned: assume (vibeic_xr_fetch_address_d[{low}:0] == 0);")
        for row in fetch["encodings"]:
            if row.get("class") != "store":
                continue
            seen = f"vibeic_xr_seen_{_label(row['name'])}"
            lines += [f"  reg {seen} = 0;",
                      f"  always @($global_clock) if (vibeic_xr_fetched && {matches('vibeic_xr_fetch_data_d', row)}) {seen} <= 1;"]
            for strobe, level in fetch.get("strobes") or []:
                s = index_of[strobe]
                lines.append(f"  always @* if (vibeic_xr_released) {_label(row['name'])}_reaches_{_label(strobe)}: "
                             f"cover ({seen} && vibeic_xr_x_{s} == 0 && vibeic_xr_d_{s} == {level});")

    for channel, (request, grant, response, reset, *_) in enumerate(channels):
        index = index_of[request]
        state = f"vibeic_pending_{channel}"
        accepted = f"vibeic_accepted_{channel}"
        owed = f"vibeic_owed_{channel}"
        seen = f"vibeic_reset_seen_{channel}"
        active = f"vibeic_in_reset_{channel}"
        reset_index = next(i for i, (name, _) in enumerate(inputs) if name == reset)
        reset_wire = f"vibeic_xr_reset_{reset_index}"
        reset_active = f"{reset_wire} == 1'b{levels[reset]}"
        sample = f"{clock[1]} {_id(clock[0])}" if clock else "$global_clock"
        lines += [
            # Zero at power-on: no request was accepted yet. A later reset of the design
            # does not cancel a reply the other side still owes, so the count is kept.
            f"  reg [2:0] {state} = 0;",
            f"  wire {accepted} = vibeic_xr_x_{index} == 0 && vibeic_xr_d_{index} && {_id(grant)};",
            # Coverage only. Witness a grant outstanding at reset entry and
            # the first response after it, with no intervening response.
            f"  reg {owed} = 0, {seen} = 0, {active} = 0;",
            f"  always @({sample}) begin",
            f"    {active} <= {reset_active};",
            f"    if (vibeic_xr_released && {reset_active}) {seen} <= 1;",
            f"    if ({_id(response)}) {owed} <= 0;",
            f"    else if (vibeic_xr_released && {reset_active} && !{active}) {owed} <= {state} != 0;",
            "  end",
            f"  always @({sample})",
            # Saturation only loosens the environment after the tracked history fills.
            # Legal traffic never needs to satisfy a monitor-capacity assertion.
            f"    if ({state} != 7 && {accepted} != {_id(response)})",
            f"      {state} <= {accepted} ? {state} + 1'b1 : {state} - ({state} != 0);",
            f"  always @({sample}) if (!({reset_active})) begin",
            f"    response_has_grant_{channel}: assume (!{_id(response)} || {state} != 0);",
            f"    if (vibeic_xr_released) reply_{channel}: cover ({_id(response)} && !{seen} && {state} != 0 && {state} != 7);",
            f"    if (vibeic_xr_released) reply_owed_across_reset_{channel}: cover ({_id(response)} && {owed} && {state} != 0 && {state} != 7);",
            "  end",
        ]
    lines.append("  always @* if (vibeic_xr_released) begin")
    for index, (name, _) in enumerate(unknown):
        if helpers is not None and name not in outputs:
            del labels[f"known_{index}"]
        elif name in guards:
            skip = " || ".join(f"({term})" for term in guards[name])
            lines.append(f"    known_{index}: assert (vibeic_xr_x_{index} == 0 || {skip});")
        elif name in qualified:
            strobe, level = qualified[name]
            s = index_of[strobe]
            lines.append(f"    known_{index}: assert (vibeic_xr_x_{index} == 0 || "
                         f"(vibeic_xr_x_{s} == 0 && vibeic_xr_d_{s} == {1 - level}));")
        else:
            lines.append(f"    known_{index}: assert (vibeic_xr_x_{index} == 0);")
    lines += invariants + ["  end"]
    if helpers is not None:
        # The proof harness' own counters are part of the same induction.
        monitor = [f"vibeic_xr_cycles <= {reset_steps}",
                   *(f"vibeic_xr_released || vibeic_pending_{channel} == 0" for channel in range(len(channels)))]
        if clock:
            phase = "" if clock[1] == "posedge" else "!"
            monitor.append(f"vibeic_xr_released || vibeic_xr_clock == {phase}vibeic_xr_cycles[0]")
        lines += ["  always @* begin",
                  *(f"    helper_{number}: assert ({text});" for number, text in enumerate(monitor + helper_assertions)),
                  "  end"]
    lines += ["endmodule", ""]
    return "\n".join(lines), labels


def unknown_after_reset(log, labels, status):
    """Outputs named by SBY's counterexample; an induction-step failure is not one."""
    if status != "FAIL":
        return []
    return sorted({labels[label] for label in re.findall(
        r"^(?!.*\.induction:).*Assert failed in \S+: (known_\d+)", log, re.M) if label in labels})


def _similar_port_name(declared, port):
    """Flag a possible binding error without using the guess to drive RTL."""
    declared, port = declared.casefold(), port.casefold()
    if len(declared) == len(port):
        differences = [i for i, (a, b) in enumerate(zip(declared, port)) if a != b]
        if len(differences) <= 1:
            return True
        if len(differences) != 2:
            return False
        first, second = differences
        return (second == first + 1
                and declared[first:second + 1] == port[first:second + 1][::-1])
    shorter, longer = sorted((declared, port), key=len)
    return len(longer) == len(shorter) + 1 and any(
        longer[:i] + longer[i + 1:] == shorter for i in range(len(longer)))



def _run_sby(commands, work, deck):
    # A failed launch can leave a previous run's status intact even with -f.
    path = work / "status"
    path.unlink(missing_ok=True)
    completed = commands.run(["sby", "-f", "-d", work, deck], cwd=deck.parent)
    words = path.read_text().split() if path.is_file() else []
    status = words[0] if words else "NOT_MEASURED"
    if status == "PASS" and (completed is None or completed.returncode != 0):
        status = "NOT_MEASURED"
    return completed, status


def _flop_lemma_proof(output, commands, frontend, top, levels, cycles, clock, qualified, clock_lowered, hints=None, *,
                      channels=(), helpers=None):
    """Prove the output assertions and optional guarded flop invariants together.

    The flop assertions only strengthen the property: a PASS proves every
    output assertion of the outputs-only proof (when all flops are reset, the
    strengthened property is inductive, while the outputs-only one may need
    PDR to rediscover one invariant per flop). Any other status gives no
    verdict and the outputs-only proof decides, so a flop left out of the
    reset is still never a requirement. Returns the SBY status and paths.

    With the design's `helpers`, a flop left out of the reset is asserted known
    only under its declared condition, and the helper invariants are asserted too.
    That proof frees every multiplier product (`cutpoint t:$mul`): the model then
    has more behaviours than the design, so only its PASS is used."""
    work = output / "flop_lemmas"
    work.mkdir(parents=True, exist_ok=True)
    model, script, primary = work / "design_xprop.il", work / "xprop.ys", work / "design_before_expose.json"
    script.write_text(frontend + f"\nprep -top {top} -flatten\n"
        "delete t:$print t:$check t:$assert t:$assume t:$cover t:$live t:$fair\n"
        f"write_json {primary}\nmemory_map\nexpose -dff\n" + ("clk2fflogic\n" if clock_lowered else "")
        + "async2sync\nsetundef -undriven -undef\nxprop -split-outputs -assume-def-inputs -required\nopt_clean\n"
        f"write_rtlil {model}\nwrite_json {model.with_suffix('.json')}\n")
    elaborated = commands.run(["yosys", "-q", "-s", script], cwd=work)
    if elaborated is None or elaborated.returncode != 0 or not model.is_file():
        return {"status": "NOT_MEASURED", "reports": [script]}
    module, inputs, unknown = _ports(json.loads(model.with_suffix(".json").read_text()))
    outputs = _output_names(primary)
    if module is None or not outputs or not outputs <= {name for name, _ in unknown}:
        return {"status": "NOT_MEASURED", "reports": [script]}
    lemmas = json.loads(hints.read_text()) if hints and hints.is_file() else ()
    text, labels = wrapper(module, inputs, unknown, levels, cycles, clock, qualified, channels=channels,
                           lemmas=lemmas, helpers=helpers, outputs=outputs)
    (work / "wrapper.sv").write_text(text)
    (work / "known_signals.json").write_text(json.dumps(labels, indent=2) + "\n")
    # When every flop is reset, the strengthened property holds from release on
    # and is inductive over one model step (two when the clock is lowered), so
    # that is the depth asked; a design that needs more gets UNKNOWN here and the
    # outputs-only proof decides. Not a time budget: SBY's status is final.
    depth = (2 * cycles if clock else cycles) + (2 if clock else 1)
    deck = work / "x_after_reset_flop_lemmas.sby"
    solver = "bitwuzla" if lemmas else "yices"
    multiclock = "multiclock on\n" if clock and channels else ""
    # Two solvers on the same obligation: SBY takes the first one that settles it.
    cut, engines, simplify = (("cutpoint t:$mul\n", "smtbmc yices\nsmtbmc bitwuzla", "opt -full\n")
                              if helpers is not None else ("", f"smtbmc {solver}", ""))
    deck.write_text(f"[options]\nmode prove\n{multiclock}depth {depth}\n\n[engines]\n{engines}\n\n[script]\n"
                    f"read_rtlil design_xprop.il\n{cut}read_verilog -formal wrapper.sv\nprep -top {WRAPPER}\n"
                    f"chformal -cover -remove\n{simplify}\n"
                    f"[files]\n{model}\n{work / 'wrapper.sv'}\n")
    proof = work / "proof"
    completed, status = _run_sby(commands, proof, deck)
    return {"status": status, "deck": deck, "proof": proof,
            "flops": len(unknown) - len(outputs), "helpers": text.count(": assert (") - len(labels)
            if helpers is not None else 0, "depth": depth, "completed": completed, "guarded": bool(lemmas),
            "reports": [script, model.with_suffix(".json"), work / "wrapper.sv", work / "known_signals.json", deck,
                        *sorted(proof.glob("*.txt"))]}


def prove(project, directory, commands, rtl_inputs):
    """Run the proof on rtl_inputs() = (files, top, parameters).

    Returns {"row": native step or None, "detail": str, "reports": [...]}.
    """
    from flow_config import parameter_args

    levels, cycles = documented_reset(project)
    if not levels:
        return {"row": None, "reports": [],
                "detail": "X-after-reset proof not formed: the documents declare no reset."}
    files, top, parameters = rtl_inputs()
    if not top or not files:
        return {"row": None, "reports": [],
                "detail": "X-after-reset proof not formed: no produced RTL and declared top."}
    documented_levels = levels
    levels = {name: next(iter(level)) for name, level in levels.items() if len(level) == 1}
    cycles = cycles or 1
    output = Path(directory) / "x_after_reset"
    output.mkdir(parents=True, exist_ok=True)
    model, script = output / "design_xprop.il", output / "xprop.ys"
    primary_ports = output / "design_before_expose.json"
    includes = " ".join(f"-I {path}" for path in sorted({Path(path).parent for path in files}))
    sources = " ".join(map(str, files))
    frontends = [f"read_verilog -sv {includes} {sources}\nhierarchy -top {top} "
                 + " ".join(parameter_args(parameters or {}, "yosys")),
                 f"read_slang --single-unit --ignore-timing --top {top} "
                 + " ".join(parameter_args(parameters or {}, "slang")) + f" {includes} {sources}"]
    row = {"name": NAME, "ran": True, "exit_code": None, "status": "NOT_MEASURED", "task": KEY,
           "mode": "prove", "reset": {"levels": levels, "cycles": cycles}}
    fetch = instruction_fetch_assumption(project)
    reports = [script]
    clock_lowered = False
    for frontend in frontends:
        script.write_text(frontend + f"\nprep -top {top} -flatten\n"
            "delete t:$print t:$check t:$assert t:$assume t:$cover t:$live t:$fair\n"
            + (f"write_json {primary_ports}\nexpose " + " ".join(f"w:{name}" for name in fetch["signals"].values()) + "\n"
               if "data" in fetch else "")
            + "memory_map\nasync2sync\n"
            "setundef -undriven -undef\nxprop -split-outputs -assume-def-inputs -required\nopt_clean\n"
            f"write_rtlil {model}\nwrite_json {model.with_suffix('.json')}\n")
        elaborated = commands.run(["yosys", "-q", "-s", script], cwd=output)
        if elaborated is None:
            return {"row": None, "reports": [], "detail": "X-after-reset proof not formed: Yosys is unavailable."}
        if elaborated.returncode != 0 and "Only non-x CLK inputs are currently supported" in (
                (elaborated.stdout or "") + (elaborated.stderr or "")):
            (output / "xprop_native.ys").write_text(script.read_text())
            script.write_text(script.read_text().replace(
                "memory_map\nasync2sync\n", "memory_map\nclk2fflogic\nasync2sync\n"))
            elaborated = commands.run(["yosys", "-q", "-s", script], cwd=output)
            clock_lowered = elaborated is not None and elaborated.returncode == 0 and model.is_file()
        if elaborated is not None and elaborated.returncode == 0 and model.is_file():
            break
    else:
        row.update(exit_code=elaborated.returncode, detail="Yosys xprop could not encode the RTL.")
        return {"row": row, "reports": reports, "detail": "X-after-reset: " + row["detail"]}
    module, inputs, unknown = _ports(json.loads(model.with_suffix(".json").read_text()))
    exposed = [(name, width_) for name, width_ in unknown if "data" in fetch and name in fetch["signals"].values()]
    if "data" in fetch and len(exposed) != len(fetch["signals"]):
        fetch = {"not_applied": "the declared bindings " + ", ".join(sorted(fetch["signals"].values()))
                                + f" are not all signals of {top}"}
    # Only internal wires made visible by `expose` leave the checked set; a bound
    # signal that is a primary output of the design is asserted like any output.
    primary = _output_names(primary_ports) if exposed else set()
    unknown = [item for item in unknown if item not in exposed or primary is None or item[0] in primary]
    if "data" not in fetch:
        exposed = []
    if module is None:
        row["detail"] = "The xprop model has no top module."
        return {"row": row, "reports": [script, model.with_suffix(".json")], "detail": "X-after-reset: " + row["detail"]}
    input_names = {name for name, _ in inputs}
    missing = sorted(set(documented_levels) - input_names)
    unresolved = []
    outside = []
    for name in missing:
        base = name.partition("[")[0].rstrip()
        if "[" in name and base in input_names:
            unresolved.append(f"{name}: indexed reset of top input {base}; "
                              "bit-level reset stimulus is unsupported")
            continue
        candidates = sorted(port for port in input_names if _similar_port_name(base, port))
        if candidates:
            unresolved.append(f"{name}: possible top input " + ", ".join(candidates)
                              + "; use the exact port name")
        else:
            outside.append(name)
    if outside:
        row["out_of_scope_resets"] = [
            {"name": name, "reason": f"Not an input of selected proof top {top}."}
            for name in outside]
    if unresolved:
        row["detail"] = "Unresolved documented reset bindings: " + "; ".join(unresolved) + "."
        return {"row": row, "reports": [script, model.with_suffix(".json")],
                "detail": "X-after-reset: " + row["detail"]}
    scoped = {name: values for name, values in documented_levels.items() if name in input_names}
    if not scoped or any(len(values) != 1 for values in scoped.values()):
        row["detail"] = ("No documented reset is an input of selected proof top " + top + "."
                         if not scoped else "A proof-scope reset has conflicting documented polarities.")
        return {"row": row, "reports": [script, model.with_suffix(".json")], "detail": "X-after-reset: " + row["detail"]}
    levels = {name: next(iter(values)) for name, values in scoped.items()}
    row["reset"]["levels"] = levels
    clock = None
    if clock_lowered:
        from l8_clock_reset_waveform_emit import _records, _scopes
        clocks = set()
        for path in sorted((Path(project) / "phase1/generated_docs").glob("L8*.json")):
            for scope in _scopes(json.loads(path.read_text())):
                containers = [scope]
                if isinstance(scope.get("clock_and_reset_waveform"), dict):
                    containers.append(scope["clock_and_reset_waveform"])
                for container in containers:
                    for record in _records(container, "clocks", "clock_domains"):
                        name = record.get("source_pin") or record.get("name")
                        if (name, 1) in inputs:
                            clocks.add((name, record.get("edge", "posedge")))
        if len(clocks) != 1 or next(iter(clocks))[1] not in {"posedge", "negedge"}:
            row["detail"] = "Clock-lowered X model needs one documented primary input clock."
            return {"row": row, "reports": [script, model.with_suffix(".json")],
                    "detail": "X-after-reset: " + row["detail"]}
        clock = next(iter(clocks))
    qualified = {name: value for name, value in
                 payload_strobes(project, [name for name, _ in unknown]).items()
                 if dict(unknown).get(value[0]) == 1}
    if "data" in fetch:
        fetch["strobes"] = sorted({value for value in qualified.values()})
    channels = response_channels(project, inputs, qualified, levels)
    text, labels = wrapper(module, inputs, unknown, levels, cycles, clock, qualified,
                           fetch if "data" in fetch else None, exposed, channels)
    row["delayed_response_channels"] = [dict(zip(("request", "grant", "response", "reset", "source"), channel))
                                        for channel in channels]
    row["payload_qualified_by_strobe"] = {name: value[0] for name, value in sorted(qualified.items())}
    row["instruction_stream_convention"] = (
        {key: fetch[key] for key in ("convention", "base", "extensions", "data", "valid", "document_lines", "alignment")}
        if "data" in fetch else {"applied": False, "reason": fetch["not_applied"]})
    (output / "wrapper.sv").write_text(text)
    (output / "known_signals.json").write_text(json.dumps(labels, indent=2) + "\n")
    lemma = None
    helpers = None
    if "data" not in fetch:
        try:
            helpers = helper_invariants(project)
            if helpers is not None or not channels:
                lemma = _flop_lemma_proof(output, commands, frontend, top, levels, cycles, clock, qualified,
                                          clock_lowered, Path(project) / "phase2/stage1/formal/x_after_reset_lemmas.json",
                                          channels=channels, helpers=helpers)
        except Exception as exc:  # noqa: BLE001 -- the lemma gives no verdict; the outputs-only proof decides
            lemma = {"status": "NOT_MEASURED", "reports": [], "error": repr(exc)}
    if lemma:
        if helpers is not None:
            (output / Path(HELPERS).name).write_text(json.dumps(helpers, indent=2) + "\n")
            reports.append(output / Path(HELPERS).name)
        reports += lemma["reports"]
        row["flop_lemma_proof"] = {"status": lemma["status"], "flops": lemma.get("flops"), "depth": lemma.get("depth"),
                                   **({"helper_assertions": lemma["helpers"]} if lemma.get("helpers") else {}),
                                   **({"error": lemma["error"]} if "error" in lemma else {})}
    deck = output / "x_after_reset.sby"
    multiclock = "multiclock on\n" if clock and channels else ""
    deck.write_text(f"[options]\nmode prove\n{multiclock}\n[engines]\nsmtbmc yices\nabc pdr\n\n[script]\n"
                    f"read_rtlil design_xprop.il\nread_verilog -formal wrapper.sv\nprep -top {WRAPPER}\n"
                    "chformal -cover -remove\n\n"
                    f"[files]\n{model}\n{output / 'wrapper.sv'}\n")
    proof = output / "proof"
    if lemma and lemma["status"] == "PASS":
        # The stronger property is proven; the outputs-only deck stays written for a rerun.
        deck, proof, completed = lemma["deck"], lemma["proof"], lemma["completed"]
        status = lemma["status"]
    else:
        completed, status = _run_sby(commands, proof, deck)
    failed = unknown_after_reset((proof / "logfile.txt").read_text(errors="replace"), labels, status) \
        if (proof / "logfile.txt").is_file() else []
    witness = None
    if status == "FAIL" and failed:
        # Diagnosis only: name the X sources of the counterexample; never a verdict.
        from formal_x_witness_replay import REPORT, TESTBENCH, replay
        try:
            witness = replay(proof, output, commands, files, top, parameters, inputs, unknown, levels,
                             2 * cycles if clock else cycles, watch=failed, qualified=qualified)
        except Exception as exc:  # noqa: BLE001 -- a failed diagnosis leaves the proof row as it is
            witness = {"replayed": False, "detail": f"witness replay not run: {exc!r}"}
        if witness:
            reports += [path for path in (output / REPORT, output / TESTBENCH) if path.is_file()]
    cover_status = None
    if "data" in fetch or channels:
        cover_deck = output / "x_after_reset_cover.sby"
        cover_deck.write_text(f"[options]\nmode cover\ndepth {COVER_DEPTH}\n{multiclock}\n[engines]\nsmtbmc yices\n\n[script]\n"
                              f"read_rtlil design_xprop.il\nread_verilog -formal wrapper.sv\nprep -top {WRAPPER}\n"
                              "chformal -assert -remove\n\n"
                              f"[files]\n{model}\n{output / 'wrapper.sv'}\n")
        cover = output / "cover"
        _, cover_status = _run_sby(commands, cover, cover_deck)
        if "data" in fetch:
            if not fetch["strobes"]:
                cover_status = "NOT_MEASURED"
            row["instruction_stream_convention"].update(vacuity_cover=cover_status, cover_status_file=str(cover / "status"),
                assumptions=["fetched word (known, when fetch valid) is a valid encoding of the declared ISA",
                             *fetch["alignment"].get("expressed", [])])
        if channels:
            row["delayed_response_cover"] = {"status": cover_status, "status_file": str(cover / "status")}
        reports += [cover_deck, *sorted(cover.glob("*.txt")), *sorted(cover.rglob("trace*.vcd"))]
        if status == "PASS" and cover_status != "PASS":
            status = "NOT_MEASURED"
    row.update(exit_code=completed.returncode if completed is not None else None,
               status=status if status in {"PASS", "FAIL"} else "NOT_MEASURED",
               native_status=status, deck_path=str(deck), status_file=str(proof / "status"),
               checked_signals=len(labels), unknown_after_reset=failed)
    if witness:
        row["witness_replay"] = {key: witness[key] for key in
                                 ("replayed", "failing_step", "x_outputs", "x_source_candidates", "detail")
                                 if key in witness}
    row["assumptions"] = [
        f"reset stimulus: {', '.join(f'{name} held at {level}' for name, level in sorted(levels.items()))} "
        f"for {cycles} cycle(s); every flop starts X; afterwards every primary input is free but defined",
        *(f"interface_payload_qualification: {name} may be X only while {value[0]} is known and inactive "
          f"(declared active {'high' if value[1] else 'low'})" for name, value in sorted(qualified.items())),
        *(f"delayed_response_channels: {response} is sampled only for a request accepted by {request} && {grant} on an "
          f"earlier clock edge that has no reply yet ({source}); a reset at {reset} cancels no reply already owed; "
          "the count starts at zero at power-on and stops constraining once 7 replies are owed"
          for request, grant, response, reset, source in channels),
        *([f"{FETCH_CONVENTION}: fetched word at {fetch['data']} (known, when {fetch['valid']}) is a valid "
           f"{fetch['base'].upper()} {'+'.join(fetch['extensions'])} encoding",
           *(f"{FETCH_CONVENTION} EEI exclusion: {item}" for item in fetch["alignment"].get("expressed", []))]
          if "data" in fetch else [])]
    reports += [model.with_suffix(".json"), output / "wrapper.sv", output / "known_signals.json", deck,
                *sorted(proof.glob("*.txt")), *sorted(proof.rglob("trace*.vcd"))]
    detail = (f"X-after-reset {status or 'NOT_MEASURED'}: {len(labels)} output signals checked after "
              f"{cycles} reset cycle(s) on {', '.join(sorted(levels))}"
              + (f"; X after reset: {', '.join(failed)}" if failed else "")
              + (f"; {witness['detail']}" if witness else "")
              + ("; payload X accepted only while its strobe is known and inactive "
                 "(convention interface_payload_qualification, from the interface declaration): "
                 + ", ".join(f"{name} by {value[0]} (declared active {'high' if value[1] else 'low'})"
                             for name, value in sorted(qualified.items()))
                 if qualified else "")
              + ("; declared delayed replies arrive only for accepted requests, also after a later reset: "
                 + ", ".join(f"{response} for {request} && {grant} ({source})"
                             for request, grant, response, _, source in channels)
                 + f"; covers (each reply, each reply owed across a reset, within {COVER_DEPTH} steps): {cover_status}"
                 if channels else "")
              + (f"; under disclosed convention {FETCH_CONVENTION}: every fetched word at {fetch['data']} "
                 f"(when {fetch['valid']}) is a valid {fetch['base'].upper()} {'+'.join(fetch['extensions'])} encoding "
                 f"(documents {', '.join(fetch['document_lines'])})"
                 + ("; EEI-dependent behaviours the documents do not define are excluded: "
                    + (", ".join(fetch["alignment"]["expressed"]) or "none expressible from declared bindings")
                    + f" (documents/declaration {', '.join(fetch['alignment']['document_lines'])})"
                    if fetch["alignment"].get("applied") else f"; EEI exclusions off: {fetch['alignment']['reason']}")
                 + f"; vacuity covers (each store encoding fetched, then the write strobe active, within {COVER_DEPTH} steps): "
                 f"{cover_status}"
                 if "data" in fetch else "") + ".")
    if lemma and lemma["status"] == "PASS" and helpers is not None:
        detail += (f" Proven together with {lemma['helpers']} helper assertions over {lemma['flops']} flop signals "
                   f"({HELPERS}; asserted, none assumed) by SBY smtbmc k-induction at depth {lemma['depth']}, "
                   "with every multiplier product left free.")
    elif lemma and lemma["status"] == "PASS":
        detail += ((" Proven together with project-specified flop invariants," if lemma.get("guarded") else
                    f" Proven together with every internal flip-flop known ({lemma['flops']} flop signals), a stronger property,"
                    if lemma["flops"] else " Proven with no internal flip-flop beyond the outputs,")
                   + f" by SBY smtbmc k-induction at depth {lemma['depth']}.")
    named = sorted(convention_resets(project) & set(levels))
    if named:
        detail += (" Resets held under convention flow/rtl_conventions.json#reset_port_naming "
                   "(rst_<domain>_n[i], active low): " + ", ".join(named) + ".")
        row["assumptions"].append("reset_port_naming: " + ", ".join(named) + " are active-low resets by name")
    if outside:
        detail += " OUT OF THIS PROOF SCOPE: " + "; ".join(
            f"{item['name']} ({item['reason']})" for item in row["out_of_scope_resets"]) + "."
    row["detail"] = detail
    return {"row": row, "reports": reports, "detail": detail}
