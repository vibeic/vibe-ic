#!/usr/bin/env python3
"""deterministic_rtl_dispatcher.py — Phase-2 program-first RTL router.

since v0.1.9.

The "program-first, Claude-as-backup" entry point for Phase 2. Given ONE
structured design spec, it auto-detects whether the design falls into a
mechanically-derivable class and, if so, routes to the matching DETERMINISTIC
generator — emitting correct RTL with no LLM. If no deterministic generator
applies, it returns a clear `fall-back-to-LLM` verdict so the caller knows the
body-synthesis genuinely needs the reasoning engine.

This wires the VerilogEval-driven generator family into one automatic path:
  - `gates`        present → gate_netlist_rtl_gen   (logic-gate netlist)
  - `transitions`  present → fsm_table_rtl_gen      (FSM state table; needs `kind`)
  - `rows`         present → truth_table_rtl_gen    (truth table / K-map)
  - `op` ∈ {reverse,split,concat,sign_extend,zero_extend} → vector_op_rtl_gen
  - else                  → NO deterministic generator → fall back to LLM.
A spec may force a class with `"generator": "<name>"`.

Inside a design project (`design_one_shot_runner.step_rtl_gen`), only
PROJECT_FAMILIES publish, through `project_candidate`, and only under closed-world
admission: the spec, every staged Phase-1 document and the operator interface may
declare only what the producer implements exactly, and the emitted header must
reproduce every declared port list in its declared order. Anything else raises
`Handoff` and the AI author receives the design with no RTL.

chip-AGNOSTIC. Deterministic: same spec → same route → byte-identical RTL.

CLI:
    python3 deterministic_rtl_dispatcher.py <spec.json|spec.yaml> [-o out.sv] [--explain]

Exit codes:
    0 = deterministic RTL generated     2 = file/parse error
    1 = a matched generator rejected the spec (invalid)
    3 = no deterministic generator applies → caller should use LLM generation
"""
from __future__ import annotations
import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fsm_table_rtl_gen import generate as _fsm_gen           # noqa: E402
from truth_table_rtl_gen import generate as _tt_gen          # noqa: E402
from gate_netlist_rtl_gen import generate as _gate_gen       # noqa: E402
from vector_op_rtl_gen import generate as _vec_gen           # noqa: E402

_VECTOR_OPS = {"reverse", "split", "concat", "sign_extend", "zero_extend"}

# name → (generate fn, human label)
_GENERATORS = {
    "gate_netlist": (_gate_gen, "gate-netlist"),
    "fsm_table": (_fsm_gen, "FSM-table"),
    "truth_table": (_tt_gen, "truth-table"),
    "vector_op": (_vec_gen, "vector-op"),
}


def classify(spec: dict) -> str | None:
    """Return the generator name for `spec`, or None if no deterministic
    generator applies (→ LLM fallback). Detection is by spec SHAPE, with a
    fixed precedence so a route is never ambiguous."""
    forced = spec.get("generator")
    if forced:
        if forced not in _GENERATORS:
            raise ValueError(f"unknown forced generator '{forced}'")
        return forced
    if "gates" in spec:
        return "gate_netlist"
    if "transitions" in spec:
        return "fsm_table"
    if "rows" in spec:
        return "truth_table"
    if str(spec.get("op", "")).lower() in _VECTOR_OPS:
        return "vector_op"
    return None


def dispatch(spec: dict) -> tuple[str | None, str]:
    """Return (generator_name_or_None, rtl_or_empty)."""
    name = classify(spec)
    if name is None:
        return None, ""
    gen, _ = _GENERATORS[name]
    return name, gen(spec)


class Handoff(Exception):
    """A declared obligation this producer cannot preserve exactly: emit nothing."""


# Families a design project may publish from. Each has a closed schema below:
# every field it admits is one the producer implements exactly.
PROJECT_FAMILIES = ("fsm_table", "truth_table", "vector_op")


def project_family(spec) -> str | None:
    """The project producer family `spec` selects, or None. Never raises."""
    if not isinstance(spec, dict):
        return None
    try:
        name = classify(spec)
    except (ValueError, TypeError):
        return None
    return name if name in PROJECT_FAMILIES else None


def strict_decode(raw: bytes, suffix: str):
    """Decode a typed source; a repeated key or a non-finite number is ambiguous."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Handoff(f"repeated key {key!r}")
            result[key] = value
        return result

    def finite(text):
        value = float(text)
        if not math.isfinite(value):
            raise Handoff(f"non-finite number {text}")
        return value

    def constant(text):
        raise Handoff(f"non-finite number {text}")

    try:
        if suffix.lower() not in (".yaml", ".yml"):
            return json.loads(raw, object_pairs_hook=unique,
                              parse_float=finite, parse_constant=constant)
        import yaml

        class Loader(yaml.SafeLoader):
            def construct_mapping(self, node, deep=False):
                self.flatten_mapping(node)
                return unique(self.construct_pairs(node, deep=deep))

        value = yaml.load(raw, Loader=Loader)
        if any(isinstance(v, float) and not math.isfinite(v) for v in _leaves(value)):
            raise Handoff("non-finite number")
        return value
    except Handoff:
        raise
    except Exception as exc:
        raise Handoff(f"not strictly decodable: {exc}") from exc


def _leaves(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    else:
        yield value


def _ident(value, what):
    from in_order_watchdog_synth import _identifier
    try:
        return _identifier(value)
    except ValueError:
        raise Handoff(f"{what} {value!r} is not a plain Verilog identifier") from None


def _fields(mapping, allowed, what):
    if not isinstance(mapping, dict):
        raise Handoff(f"{what} is not a mapping")
    extra = set(mapping) - set(allowed)
    if extra:
        raise Handoff(f"{what} declares fields this producer does not implement: "
                      f"{sorted(map(str, extra))}")


def _count(value, what, minimum):
    if type(value) is not int or value < minimum:
        raise Handoff(f"{what} must be an integer >= {minimum}, not {value!r}")
    return value


def _vector_schema(spec):
    op = spec.get("op")
    if not isinstance(op, str) or op.lower() not in ("reverse", "split", "sign_extend", "zero_extend"):
        raise Handoff(f"vector op {op!r} is not in the closed project set")
    op = op.lower()
    _fields(spec, {"module", "generator", "op", "inputs", "outputs"}
            | ({"chunk"} if op == "reverse" else set()), "vector spec")
    if "chunk" in spec:
        _count(spec["chunk"], "reverse chunk", 1)
    for key in ("inputs", "outputs"):
        rows = spec.get(key)
        if not isinstance(rows, list) or not rows:
            raise Handoff(f"vector spec needs a nonempty {key} list")
        for row in rows:
            row = {"name": row} if isinstance(row, str) else row
            _fields(row, {"name", "width"}, "vector port")
            _ident(row.get("name"), "vector port")
            width = _count(row.get("width", 1), "vector port width", 1)
            if key == "inputs" and width == 1 and op != "zero_extend":
                raise Handoff("vector producer cannot select bits of a scalar input")
    return {"latency_registered": False}


def _truth_schema(spec):
    """A complete or defaulted 0/1 table over named ports; its producer emits
    exactly that function. A typed logic obligation (gate basis, minimization)
    is not implemented by a case table, so it hands off by name."""
    from _specrtl_common import DECLARED_LOGIC_OBLIGATION_UNSUPPORTED
    obligations = spec.get("logic_obligations")
    if obligations not in (None, []):
        rows = obligations if isinstance(obligations, list) else [obligations]
        raise Handoff(DECLARED_LOGIC_OBLIGATION_UNSUPPORTED + ": " + "; ".join(
            f"{row.get('kind')}: {row.get('source_sentence')}" if isinstance(row, dict) else repr(row)
            for row in rows))
    _fields(spec, {"module", "generator", "inputs", "outputs", "rows", "default", "logic_obligations"},
            "truth-table spec")
    for key in ("inputs", "outputs"):
        ports = spec.get(key)
        if not isinstance(ports, list) or not ports:
            raise Handoff(f"truth-table spec needs a nonempty {key} list")
        for row in ports:
            row = {"name": row} if isinstance(row, str) else row
            _fields(row, {"name", "width"}, "truth-table port")
            if _ident(row.get("name"), "truth-table port") == "_tt_o":
                raise Handoff("truth-table port collides with the producer's internal _tt_o")
            _count(row.get("width", 1), "truth-table port width", 1)
    rows = spec.get("rows")
    if not isinstance(rows, list) or not rows:
        raise Handoff("truth-table spec needs a nonempty rows list")
    for row in rows:
        _fields(row, {"in", "out"}, "truth-table row")
        if not all(isinstance(row.get(k), str) and row[k] and set(row[k]) <= set("01") for k in ("in", "out")):
            raise Handoff(f"truth-table row {row!r} is not a 0/1 in/out pair")
    if "default" in spec and not (isinstance(spec["default"], str) and set(spec["default"]) <= set("01")):
        raise Handoff("truth-table default is not a 0/1 string")
    if "default" not in spec:
        # The producer would fill unstated combinations with zeros: a value no input declared.
        width = sum(int(row.get("width", 1)) if isinstance(row, dict) else 1 for row in spec["inputs"])
        unstated = 2 ** width - len({row["in"] for row in rows})
        if unstated > 0:
            raise Handoff(f"truth-table spec leaves {unstated} input combination(s) unstated and declares no default")
    return {"latency_registered": False}


def _fsm_schema(spec):
    kind = spec.get("kind")
    if kind not in ("moore_comb", "moore_seq", "mealy_seq"):
        raise Handoff(f"FSM kind {kind!r} is not in the closed project set")
    comb = kind == "moore_comb"
    _fields(spec, {"module", "generator", "kind", "encoding", "transitions", "outputs", "input", "output"}
            | ({"state_in", "next_state_out"} if comb else {"clk", "reset"}), "FSM spec")
    enc, trans, outputs = (spec.get(key) for key in ("encoding", "transitions", "outputs"))
    if not isinstance(enc, dict) or not enc:
        raise Handoff("FSM needs a nonempty encoding")
    for state, code in enc.items():
        _ident(state, "FSM state")
        _count(code, f"FSM encoding of {state}", 0)
    if len(set(enc.values())) != len(enc):
        raise Handoff("FSM encodings are not distinct")
    if (not isinstance(trans, dict) or trans.keys() != enc.keys()
            or any(not isinstance(row, dict) or row.keys() != {"0", "1"}
                   or any(not isinstance(nxt, str) or nxt not in enc for nxt in row.values())
                   for row in trans.values())):
        raise Handoff("FSM transitions must be a complete one-bit-input table over the encoded states")
    keys = ({f"{s},{i}" for s in enc for i in (0, 1)} if kind == "mealy_seq" else enc.keys())
    if (not isinstance(outputs, dict) or outputs.keys() != keys
            or any(type(v) is not int or v not in (0, 1) for v in outputs.values())):
        raise Handoff("FSM outputs must give one bit for every table row")
    names = [_ident(spec.get(key, default), f"FSM {key}") for key, default in
             (("input", "in"), ("output", "out"))
             + ((("state_in", "state"), ("next_state_out", "next_state")) if comb else (("clk", "clk"),))]
    semantics = {"fsm_output_style": "mealy" if kind == "mealy_seq" else "moore"}
    if comb:
        semantics["latency_registered"] = False
    else:
        reset = spec.get("reset")
        _fields(reset, {"name", "mode", "polarity", "to"}, "FSM reset")
        if (set(reset) != {"name", "mode", "polarity", "to"} or reset["mode"] not in ("sync", "async")
                or reset["polarity"] not in ("high", "low")
                or not isinstance(reset["to"], str) or reset["to"] not in enc):
            raise Handoff("FSM reset needs name, sync/async mode, high/low polarity and an encoded state")
        names += [_ident(reset["name"], "FSM reset"), "state", "next_state"]
        if kind == "mealy_seq":
            names.append(names[1] + "_r")
        semantics.update(reset_signal=reset["name"],
                         reset_mode={"sync": "synchronous", "async": "asynchronous"}[reset["mode"]],
                         reset_polarity="active-" + reset["polarity"])
    names += list(enc)
    if len(set(names)) != len(names):
        raise Handoff("FSM ports, states and internal names collide")
    return semantics


_HEADER = re.compile(r"\bmodule\s+([A-Za-z_]\w*)\s*([#(;])")
_HEADER_PORT = re.compile(
    r"(input|output)\b(?:\s+(?:wire|reg|logic)\b)?\s*(?:\[\s*(\d+)\s*:\s*0\s*\])?\s*([A-Za-z_]\w*)")
# Numbered list items count as port-like too; only -/* bullets are in the grammar.
_BULLET_LIKE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]*[*_`]*(?:input|output|inout)\b.*$", re.I | re.M)
_BULLET = re.compile(r"[ \t]*[-*][ \t]*(input|output)[ \t]+([A-Za-z_]\w*)"
                     r"[ \t]*(?:\([ \t]*(\d+)[ \t]*bits?[ \t]*\))?[ \t]*", re.I)


def declared_headers(text: str) -> list:
    """(module, ordered ports) for every Verilog module header in `text`.

    The grammar is closed: an ANSI list of `input|output [wire|reg|logic]
    [[N:0]] name`, no parameter list. Anything else (signed, parameters,
    non-ANSI, other ranges, comments) is not representable: Handoff."""
    headers = []
    for match in _HEADER.finditer(text):
        name, opener = match.groups()
        close = text.find(")", match.end())
        body = text[match.end():close]
        if opener != "(" or close < 0 or "(" in body or not re.match(r"\s*;", text[close + 1:]):
            raise Handoff(f"module {name} header is outside the closed ANSI port grammar")
        ports = []
        for item in body.split(","):
            port = _HEADER_PORT.fullmatch(item.strip())
            if not port:
                raise Handoff(f"module {name} port {item.strip()!r} is outside the closed ANSI port grammar")
            direction, msb, port_name = port.groups()
            ports.append((_ident(port_name, "header port"), direction, int(msb) + 1 if msb else 1))
        headers.append((name, ports))
    return headers


def declared_bullets(text: str) -> list:
    """Ordered ports from interface bullets; a port-like bullet outside
    `- input|output name [(N bits)]` is not representable: Handoff."""
    ports = []
    for line in _BULLET_LIKE.findall(text):
        port = _BULLET.fullmatch(line)
        if not port:
            raise Handoff(f"interface line {line.strip()!r} is outside the closed bullet grammar")
        direction, name, width = port.groups()
        ports.append((_ident(name, "bullet port"), direction.lower(), int(width) if width else 1))
    return ports


def _operator(text, module, ports, semantics, spec):
    """Admit operator prose only when its extracted interface is re-derived
    losslessly and in order, and every extracted typed field is implemented."""
    from dataclasses import fields
    from _specrtl_common import SpecContract, emission_spec_contract

    try:
        contract = emission_spec_contract(text, "", module)
    except ValueError as exc:
        raise Handoff(f"operator contract: {exc}") from exc
    if contract.source not in ("", "none", "nl", "verilog"):
        raise Handoff(f"operator interface source {contract.source!r} is outside the closed grammars")
    default = SpecContract()
    for field in fields(contract):
        key, value = field.name, getattr(contract, field.name)
        if key in ("ports", "source") or value == getattr(default, key):
            continue
        if key == "module":
            if value != module:
                raise Handoff(f"operator names module {value!r}, spec emits {module!r}")
        elif semantics.get(key, object()) != value:
            raise Handoff(f"operator {key}={value!r} is not what this producer implements")
    declared = []
    for name, found in declared_headers(text):
        if name != module:
            raise Handoff(f"operator declares another module {name!r}")
        declared.append(found)
    bullets = declared_bullets(text)
    if bullets:
        declared.append(bullets)
    extracted = [(p.name, p.direction, p.width) for p in contract.ports]
    if any(p.optional for p in contract.ports):
        raise Handoff("operator marks a port optional")
    if extracted and not declared:
        raise Handoff("operator interface was extracted from a form outside the closed grammars")
    if not declared:
        raise Handoff("operator source did not establish an interface")
    for found in declared + ([extracted] if extracted else []):
        if found != ports:
            raise Handoff(f"operator interface {found} differs from the emitted header {ports}")
    if spec.get("kind") in ("moore_seq", "mealy_seq"):
        from canonical_primitive_synth import stated_clock_edge
        if stated_clock_edge(text, spec.get("clk", "clk")) != "posedge":
            raise Handoff("operator clock edge is not stated as posedge, the edge this producer emits")


def _l9(data, module, ports):
    from l9_rtl_pin_consistency_check import _L9_PORT_KEYS

    _fields(data, {"top_module", *_L9_PORT_KEYS}, "L9_INTEGRATION_SPEC.json")
    if "top_module" in data and data["top_module"] != module:
        raise Handoff(f"L9 top_module {data['top_module']!r} differs from {module!r}")
    for key in _L9_PORT_KEYS:
        if key not in data:
            continue
        rows = data[key]
        if not isinstance(rows, list):
            raise Handoff(f"L9 {key} is not a list")
        found = []
        for row in rows:
            _fields(row, {"name", "direction", "width"}, f"L9 {key} row")
            if (set(row) != {"name", "direction", "width"} or row["direction"] not in ("input", "output")
                    or type(row["width"]) is not int):
                raise Handoff(f"L9 {key} row {row} is outside name/input|output/integer width")
            found.append((row["name"], row["direction"], row["width"]))
        if found != ports:
            raise Handoff(f"L9 {key} {found} differs from the emitted header {ports}")


def project_candidate(spec: dict, family: str, operator_text: str, layers) -> str:
    """Return RTL only when every declared obligation is preserved exactly.

    Closed world: the spec, each staged typed layer and the operator interface
    may declare only what this producer implements, and the emitted header must
    reproduce every declared port list in order. Anything else: Handoff."""
    if family not in PROJECT_FAMILIES or project_family(spec) != family:
        raise Handoff(f"{family} is not a project producer family for this spec")
    if spec.get("generator", family) != family:
        raise Handoff("generator field disagrees with the selected family")
    module = _ident(spec.get("module"), "module")
    semantics = {"fsm_table": _fsm_schema, "truth_table": _truth_schema,
                 "vector_op": _vector_schema}[family](spec)
    try:
        rtl = _GENERATORS[family][0](spec)
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        raise Handoff(f"{family} producer rejected the spec: {exc}") from exc
    except RuntimeError as exc:
        raise Handoff(f"{family} producer raised {type(exc).__name__}: {exc}") from exc
    headers = declared_headers(rtl)
    if len(headers) != 1 or headers[0][0] != module:
        raise Handoff("emitted RTL does not declare exactly the spec module")
    ports = headers[0][1]
    if len({name for name, _, _ in ports}) != len(ports):
        raise Handoff("emitted header repeats a port name")
    for name, data in layers:
        if name == "L9_INTEGRATION_SPEC.json":
            _l9(data, module, ports)
        elif data not in (None, "", {}, []):
            raise Handoff(f"{name} declares obligations this producer does not implement")
    if operator_text.strip():
        _operator(operator_text, module, ports, semantics, spec)
    return rtl


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec")
    ap.add_argument("-o", "--out")
    ap.add_argument("--explain", action="store_true",
                    help="report the detected class only; do not generate")
    a = ap.parse_args()
    p = Path(a.spec)
    if not p.is_file():
        print(f"deterministic_rtl_dispatcher: spec not found: {p}", file=sys.stderr)
        return 2
    try:
        text = p.read_text()
        spec = (__import__("yaml").safe_load(text)
                if p.suffix.lower() in (".yaml", ".yml") else json.loads(text))
        if not isinstance(spec, dict):
            raise ValueError("spec must be a mapping")
        name = classify(spec)
    except (ValueError, KeyError) as e:
        print(f"deterministic_rtl_dispatcher: invalid spec: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"deterministic_rtl_dispatcher: {e}", file=sys.stderr)
        return 2

    if name is None:
        print("deterministic_rtl_dispatcher: NO deterministic generator applies "
              "for this spec — fall back to LLM generation.", file=sys.stderr)
        return 3

    label = _GENERATORS[name][1]
    if a.explain:
        print(f"deterministic_rtl_dispatcher: route → {name} ({label})")
        return 0
    try:
        rtl = dispatch(spec)[1]
    except (ValueError, KeyError) as e:
        print(f"deterministic_rtl_dispatcher: {name} rejected spec: {e}", file=sys.stderr)
        return 1

    if a.out:
        Path(a.out).write_text(rtl)
        print(f"deterministic_rtl_dispatcher: {label} → wrote {a.out} "
              f"({rtl.count(chr(10))} lines)")
    else:
        sys.stdout.write(rtl)
        sys.stderr.write(f"deterministic_rtl_dispatcher: route → {name} ({label})\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
