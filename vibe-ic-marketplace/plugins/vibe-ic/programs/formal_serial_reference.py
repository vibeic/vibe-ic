#!/usr/bin/env python3
"""Document-level formal reference for a declared bit-serial multiplication.

A serial-parallel arithmetic block declares, as typed fields, the function it
computes (``function``: result, operands, operator, modulus_bits) and the
interface choices the documents leave to the design (bit_order, latency,
transaction_rearm, rearm_reset_cycles, parallel_hold). The simulation oracle
(``arith_oracle_tb_gen``) already reads exactly these fields. This program reads
the same fields and emits the formal side of the same statement:

  * the document reference: the parallel operand held since the computation
    started, x0, and the sum of the consumed partial products
    sum_i y_i * (x0 << i) mod 2^N;
  * the document property ``a_declared_function_bit``: product bit j on the
    serial output, at the declared settled latency after the edge that sampled
    serial bit j, equals bit j of that sum, guarded by the declared hold of the
    parallel operand;
  * three non-vacuity covers (guard reached, last bit reached, last bit one).

What is proved stays with this program; how it is proved does not. A
k-induction proof still needs invariants that tie the design's own state to
this reference, and those are design-internal: the formal-verify AI backup
writes them next to this text.

Closed world: the text is offered only when every field it depends on is
present and representable here (multiplication, LSB first, clocked reset
re-arm, synchronous reset, hold through the final product bit, settled
latency of at least one cycle, and the declared ports present on the proven
module with the declared direction and elaborated width: the parallel operand
N bits, clock, reset and serial ports one bit). Anything else hands off, with
the reason, to formal-verify.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Iterable, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

PROPERTY = "a_declared_function_bit"
COVERS = ("c_declared_function_bit", "c_declared_function_last",
          "c_declared_function_last_one")


def _sync_reset_declared(project: Path, reset: str) -> bool:
    import arith_oracle_tb_gen as aotg
    l9 = aotg._read_json(aotg._pl.generated_docs_dir(project) / "L9_INTEGRATION_SPEC.json") or {}
    l9 = l9.get("fields") or l9
    resets = l9.get("reset_domains") or l9.get("resets") or []
    return any(isinstance(r, dict) and r.get("name") == reset
               and str(r.get("sync", "")).lower() in ("sync", "synchronous") for r in resets)


def _value(text: str, params: dict, depth: int = 0) -> Optional[int]:
    """An integer constant expression over parameter defaults, or None."""
    if depth > 8:
        return None
    try:
        node = ast.parse(text.strip().replace("/", "//"), mode="eval").body
    except SyntaxError:
        return None

    def ev(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.Name) and n.id in params:
            return _value(str(params[n.id]), params, depth + 1)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            v = ev(n.operand)
            return None if v is None else -v
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = ev(n.left), ev(n.right)
            if a is None or b is None or (type(n.op) is ast.FloorDiv and b == 0):
                return None
            return _OPS[type(n.op)](a, b)
        return None
    return ev(node)


_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b, ast.FloorDiv: lambda a, b: a // b}


def port_width(width: str, params: dict) -> Optional[int]:
    """The elaborated width of a port declared `width` (e.g. "" or "[size-1:0]")
    under the module's parameter defaults; None when it cannot be resolved."""
    width = (width or "").strip()
    if not width:
        return 1
    match = re.fullmatch(r"\[\s*([^:\]]+?)\s*:\s*([^:\]]+?)\s*\]", width)
    if not match:
        return None
    hi, lo = _value(match[1], params), _value(match[2], params)
    return None if hi is None or lo is None else abs(hi - lo) + 1


def admit(project: Path, ic_class: str,
          module_ports: Optional[Iterable[Tuple[str, str, str]]] = None,
          module_params: Optional[dict] = None) -> Tuple[Optional[dict], str]:
    """The declared fields this reference needs, or (None, hand-off reason).

    ``module_ports`` are (name, direction, width) of the module the harness
    proves, ``module_params`` its parameter defaults: every declared role must
    name one of those ports with the same direction, the parallel operand must
    elaborate to the declared word width and the clock, reset and serial ports
    to one bit. Any width that cannot be resolved hands off.
    """
    import arith_oracle_tb_gen as aotg
    spec, why = aotg.extract_serial_arith_spec(project, ic_class)
    if spec is None:
        return None, why
    if spec["operator"] != "*":
        return None, f"declared operator {spec['operator']!r} has no reference here"
    if spec.get("other_inputs") or spec.get("functional_inputs"):
        return None, "inputs beyond clock, reset and the two operands are not modelled"
    if not spec.get("rst"):
        return None, "no reset role: a computation start cannot be placed"
    conv = aotg.read_declared_conventions(project, spec["ports"])
    if not conv:
        return None, "bit_order or latency is undeclared"
    if conv["bit_order"] != "LSB":
        return None, "only an LSB-first serial order is represented"
    latency = conv["settled_latency"]
    if latency < 1:
        return None, ("a zero settled latency makes the observed bit depend on "
                      "the live serial input; not represented")
    if conv.get("transaction_rearm") != "clocked_reset":
        return None, "transaction_rearm must be declared clocked_reset"
    cycles = conv.get("rearm_reset_cycles")
    if type(cycles) is not int or cycles < 1:
        return None, "rearm_reset_cycles must be a declared positive integer"
    if conv.get("parallel_hold") != "through_final_product_bit":
        return None, "parallel_hold must be declared through_final_product_bit"
    if not _sync_reset_declared(project, spec["rst"]):
        return None, "a synchronous reset declaration is required"
    n = spec["width"]
    roles = {spec["clk"]: ("input", 1), spec["rst"]: ("input", 1),
             spec["parallel"]: ("input", n), spec["serial_in"]: ("input", 1),
             spec["serial_out"]: ("output", 1)}
    for port in spec["ports"]:
        declared = port.get("numeric_width")
        if port["name"] in roles and type(declared) is int and declared != roles[port["name"]][1]:
            return None, (f"port {port['name']} is declared {declared} bits, "
                          f"the reference needs {roles[port['name']][1]}")
    if module_ports is not None:
        params = dict(module_params or {})
        present = {str(name): (str(direction), port_width(width, params))
                   for name, direction, width in module_ports}
        missing = sorted(p for p, (d, _) in roles.items() if present.get(p, ("",))[0] != d)
        if missing:
            return None, ("the proven module does not carry the declared ports "
                          + ", ".join(missing))
        wrong = sorted(f"{p} ({present[p][1]} bits, needs {w})"
                       for p, (_, w) in roles.items() if present[p][1] != w)
        if wrong:
            return None, "port widths differ from the declared widths: " + ", ".join(wrong)
    return {"width": spec["width"], "latency": latency, "reset_cycles": cycles,
            "clk": spec["clk"], "rst": spec["rst"],
            "reset_active_low": bool(spec["reset_active_low"]),
            "parallel": spec["parallel"], "serial_in": spec["serial_in"],
            "serial_out": spec["serial_out"]}, ""


def emit(fields: dict) -> str:
    """The SystemVerilog text, to be included inside the harness module."""
    n, lat, r = fields["width"], fields["latency"], fields["reset_cycles"]
    clk, x, y, p = fields["clk"], fields["parallel"], fields["serial_in"], fields["serial_out"]
    reset = f"!{fields['rst']}" if fields["reset_active_low"] else fields["rst"]
    last = n + lat
    kw = (last + 1).bit_length()
    rw = r.bit_length()
    k = f"{kw}'d"
    return "\n".join([
        "// formal_serial_reference: program-emitted document reference and property.",
        f"// Declared: {p} = {x} * {y} mod 2^{n}; {y} and {p} bit-serial LSB first; product bit j",
        f"// is on {p} {lat} edge(s) after the edge that sampled serial bit j; a computation",
        f"// starts on the first edge after >= {r} reset edge(s); {x} is held through the",
        "// final product bit (a guard, never an assumption). Paste unchanged; add only",
        "// design-internal helper assertions next to it.",
        f"reg [{rw-1}:0] fref_rcount = {rw}'d0;  // consecutive reset edges, saturating",
        "reg fref_armed = 1'b0;  // a computation is running",
        f"reg [{kw-1}:0] fref_k = {k}0;  // sample edges since it started, saturating",
        f"reg [{n-1}:0] fref_x0 = {n}'d0;  // parallel operand at the first sample edge",
        "reg fref_xheld = 1'b0;  // parallel operand unchanged since then",
        f"reg [{n-1}:0] fref_ppx = {n}'d0;  // sum of consumed y_i * (x0 << i) mod 2^N",
        f"always @(posedge {clk}) begin",
        f"    if ({reset}) begin",
        f"        if (fref_rcount != {rw}'d{r}) fref_rcount <= fref_rcount + 1'b1;",
        f"        fref_armed <= 1'b0; fref_k <= {k}0; fref_xheld <= 1'b0;",
        f"        fref_x0 <= {n}'d0; fref_ppx <= {n}'d0;",
        "    end else begin",
        f"        fref_rcount <= {rw}'d0;",
        f"        if (fref_rcount == {rw}'d{r}) begin",
        f"            fref_armed <= 1'b1; fref_k <= {k}1; fref_x0 <= {x}; fref_xheld <= 1'b1;",
        f"            fref_ppx <= {{{n}{{{y}}}}} & {x};",
        "        end else if (fref_armed) begin",
        f"            if (fref_k != {k}{last + 1}) fref_k <= fref_k + 1'b1;",
        f"            fref_xheld <= fref_xheld && ({x} == fref_x0);",
        f"            if (fref_k < {k}{n}) fref_ppx <= fref_ppx + (({{{n}{{{y}}}}} & fref_x0) << fref_k);",
        "        end",
        "    end",
        "end",
        f"wire fref_check = fref_armed && fref_xheld && fref_k >= {k}{lat + 1} && fref_k <= {k}{last};",
        f"wire [{kw-1}:0] fref_j = fref_k - {k}{lat + 1};",
        f"always @(posedge {clk}) begin",
        f"    if (fref_check) {PROPERTY}: assert ({p} == fref_ppx[fref_j]);",
        f"    {COVERS[0]}: cover (fref_check);",
        f"    {COVERS[1]}: cover (fref_check && fref_k == {k}{last});",
        f"    {COVERS[2]}: cover (fref_check && fref_k == {k}{last} && {p});",
        "end",
        "",
    ])


def offer(project: Path, ic_class: Optional[str] = None,
          module_ports: Optional[Iterable[Tuple[str, str, str]]] = None,
          module_params: Optional[dict] = None) -> dict:
    """EMITTED with the text, or HANDED_OFF with the reason."""
    try:
        if ic_class is None:
            from professional_tb_gen import _detect_ic_class
            ic_class = _detect_ic_class(project)
        fields, why = admit(project, ic_class, module_ports, module_params)
    except (KeyError, TypeError, ValueError, ImportError) as exc:
        fields, why = None, f"declared fields could not be read: {exc}"
    if fields is None:
        return {"status": "HANDED_OFF", "reason": why, "fallback_skill": "formal-verify"}
    return {"status": "EMITTED", "program": "formal_serial_reference",
            "property": PROPERTY, "covers": list(COVERS), "fields": fields,
            "text": emit(fields)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--project", required=True, type=Path)
    ap.add_argument("--ic-class", default=None)
    args = ap.parse_args(argv)
    result = offer(args.project, args.ic_class)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "EMITTED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
