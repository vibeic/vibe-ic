#!/usr/bin/env python3
"""Emit supported input-described combinational arithmetic."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import record_prompt_context_bridge as _bridge  # noqa: E402  INTERFACE + module-name source

from _prose_polarity import is_denied, sentence_scope

Port = Tuple[str, int]  # (name, width)

_NOT_A_PORT_NAME = {
    "signed", "unsigned", "wire", "reg", "logic", "input", "output", "inout",
    "module", "endmodule", "parameter", "localparam", "for", "if", "begin", "end",
}

# Clock / reset / handshake / control names that are never a DATA operand.
_SEQ_PORTS = {"clk", "clock", "i_clk", "rst", "reset", "rstn", "rst_n", "i_rst_n",
              "resetn", "reset_n", "areset", "aresetn", "arst_n", "clk_en", "clken",
              "srst", "enable", "en", "i_enable"}


# --------------------------------------------------------------------------- #
# §4.05 FUNCTION-CHANGING / NOT-PLAIN-INTEGER SKIP cues (keyed on SEMANTICS).
# A plain-integer `a+b`/`a*b` emit would be functionally WRONG for any of these.
# --------------------------------------------------------------------------- #
_NON_PLAIN_FN_RE = re.compile(
    r"""(?xi)
      \bgalois\b | \bgf\s*\(\s*2 | \bgf\(2 | \bcarry[-\s]?less\b |
      \birreducible\s+polynomial\b | \bpolynomial\s+reduction\b | \bfinite\s+field\b |
      \bmodular\s+(?:multipl|arithmetic)\b | \bmontgomery\b |
      \bbcd\b | \bbinary[-\s]coded[-\s]decimal\b | \bdecimal\s+(?:adder|digit)\b |
      \bfixed[-\s]?point\b | \bfloating[-\s]?point\b | \bIEEE[-\s]?754\b |
      \bcomplex\s+(?:multipl|number)\b | \bimaginary\b | \breal\s+and\s+imaginary\b |
      \bmatrix\b | \bdot[-\s]?product\b |
      \bmultiply[-\s]?accumulate\b | \bmac\b | \baccumulat |
      \bthreshold\b | \bmoving\s+average\b | \bwindow[-\s]?based\b |
      \bgenerate\b[^.\n]*\bpropagate\b | \bgenerate/propagate\b
    """,
)

# Composite / protocol / memory cues — not a single atomic arithmetic function.
_COMPOSITE_RE = re.compile(
    r"""(?xi)
      \baxi\b | \bapb\b | \bahb\b | \bwishbone\b | \buart\b | \bspi\b | \bi2c\b |
      \bfifo\b | \blifo\b | \bcache\b | \bsram\b | \bdram\b | \bregister\s+file\b |
      \bprocessor\b | \bcpu\b | \bsequencer\b | \bcontroller\b | \bpacket\b |
      \bfilter\b | \bfir\b | \biir\b | \bfft\b | \bdft\b
    """,
)


_PIPELINE_PROSE_RE = re.compile(
    r"""(?xi)
      \bpipelined?\b | \bpipeline\s+stages?\b | \bmulti[-\s]?stage\b |
      \bnumber\s+of\s+(?:pipeline\s+)?stages\b | \bstage\s+count\b |
      \blatency\s+of\s+\w+\s+(?:clock\s+)?cycles?\b |
      \bover\s+\w+\s+(?:pipeline\s+)?(?:clock\s+)?(?:stages?|cycles?)\b
    """,
)
_FSM_PROSE_RE = re.compile(
    r"(?xi)"
    r"\bstate\s+machine\b | \bfinite[-\s]?state\b | \bFSM\b |"
    r" \bstate\s+(?:code|encoding)\b | reports?\s+the\s+current\s+state\b |"
    r" current\s+state\s+of\s+the\s+(?:fsm|machine)\b")
_STATE_OUT_RE = re.compile(r"(?i)(?:^|_)(?:status|state)(?:$|_)")


def _prose_pins_protocol(prompt: str, outs: List[Port]) -> bool:
    if _PIPELINE_PROSE_RE.search(prompt):
        return True
    if _FSM_PROSE_RE.search(prompt) and any(
            _STATE_OUT_RE.search(n) for n, _ in outs):
        return True
    return False


_PROMPT_LINE_BREAKS = (".\n", "!\n", "?\n")


def _param_defaults(prompt: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for m in re.finditer(
            r"`?([A-Z][A-Z0-9_]+)`?[^.\n]{0,80}?default(?:\s+value)?(?:\s+of)?\s*"
            r"(?:is\s+|=\s*)?`?(\d+)`?", prompt):
        lo, hi = sentence_scope(prompt, m.start(), m.end(),
                                extra_breaks=_PROMPT_LINE_BREAKS)
        if is_denied(prompt[lo:hi]):
            continue
        out.setdefault(m.group(1), int(m.group(2)))
    for m in re.finditer(r"parameter\s+(?:int\s+)?([A-Z][A-Z0-9_]+)\s*=\s*(\d+)", prompt):
        lo, hi = sentence_scope(prompt, m.start(), m.end(),
                                extra_breaks=_PROMPT_LINE_BREAKS)
        if is_denied(prompt[lo:hi]):
            continue
        out.setdefault(m.group(1), int(m.group(2)))
    return out


# --------------------------------------------------------------------------- #
# port classification helpers
# --------------------------------------------------------------------------- #
_A_NAMES = ("a", "x", "in_a", "i_a", "operand_a", "i_operand_a", "ina", "mul_a",
            "multiplicand", "adda", "augend")
_B_NAMES = ("b", "y", "in_b", "i_b", "operand_b", "i_operand_b", "inb", "mul_b",
            "multiplier", "addb", "addend")
_SUM_NAMES = ("sum", "s", "result", "out", "o_sum", "o_result", "y_out", "o_data")
_PROD_NAMES = ("product", "prod", "result", "p", "mul_out", "out", "o_product")
_CIN_NAMES = ("cin", "carry_in", "carryin", "ci", "c_in", "i_cin")
_COUT_NAMES = ("cout", "carry_out", "carryout", "co", "c_out", "o_cout", "carry")
_OVF_NAMES = ("overflow", "ovf", "o_overflow", "of")
_ZERO_NAMES = ("zero", "is_zero", "z", "o_zero", "zero_flag")
_NEG_NAMES = ("negative", "neg", "o_negative", "sign", "n_flag")
_BORROW_NAMES = ("borrow", "bout", "b_out", "o_borrow")
_DONE_NAMES = ("done", "valid_out", "o_valid", "out_valid", "ready", "o_ready",
               "rdy", "data_valid_out")
_START_NAMES = ("start", "i_start", "valid_in", "i_valid", "in_valid", "go")


def _find(ports: List[Port], names) -> Optional[Port]:
    low = {n.lower(): (n, w) for n, w in ports}
    for nm in names:
        if nm in low:
            return low[nm]
    return None


def _clk_port(ports): return _find(ports, ("clk", "clock", "i_clk", "i_clock"))


def _rst_port(ports):
    for n, w in ports:
        if re.search(r"(?i)(rst|reset|areset)", n):
            return (n, w)
    return None


# --------------------------------------------------------------------------- #
# RTL emit helpers
# --------------------------------------------------------------------------- #
def _decl(direction: str, name: str, w: int, reg: bool = False) -> str:
    kw = f"{direction} reg" if reg else direction
    return f"    {kw} [{w-1}:0] {name}" if w > 1 else f"    {kw} {name}"


def _module(top: str, in_decls: List[str], out_decls: List[str], body: List[str],
            comment: str) -> str:
    return "\n".join(
        [comment, f"module {top} ("]
        + [",\n".join(in_decls + out_decls), ");"]
        + body + ["endmodule", ""])


def _signed(name: str, signed: bool) -> str:
    return f"$signed({name})" if signed else name


# =========================================================================== #
# FUNCTION recognition + emit
# =========================================================================== #
def _recognize_and_emit(record: dict, top: str, prompt: str,
                        ins: List[Port], outs: List[Port]) -> Optional[str]:
    low = prompt.lower().replace("’", "\'")

    a = _find(ins, _A_NAMES)
    b = _find(ins, _B_NAMES)
    if not (a and b):
        return None
    aw, bw = a[1], b[1]

    clk = _clk_port(ins)
    done = _find(outs, _DONE_NAMES)
    seq = clk is not None
    if seq:
        return None

    if re.search(r"sign[-\s]+magnitude", low):
        return None
    signed = bool(re.search(r"\bsigned\b|two'?s[-\s]+complement", low))
    if re.search(r"\bunsigned\b", low) and not re.search(
            r"two'?s[-\s]+complement", low) \
            and not re.search(r"(?<!un)\bsigned\b", low):
        signed = False

    if signed and re.search(r"\bunsigned\b", low):
        return None

    # ---- operation family ---------------------------------------------------#
    is_mul = bool(re.search(r"\bmultipl(?:y|ier|ication)\b", low))
    is_addsub_mode = bool(re.search(r"add(?:ition)?\s*/?\s*subtract|add\s+or\s+subtract|"
                                    r"adder[-/\s]*subtractor", low))
    is_sat = bool(re.search(r"\bsaturat", low))
    is_add = bool(re.search(r"\badder\b|\badd\b|\bsum\b", low))
    is_sub = bool(re.search(r"\bsubtract", low)) and not is_addsub_mode

    cout = _find(outs, _COUT_NAMES)
    ovf = _find(outs, _OVF_NAMES)
    zero = _find(outs, _ZERO_NAMES)
    neg = _find(outs, _NEG_NAMES)
    borrow = _find(outs, _BORROW_NAMES)
    cin = _find(ins, _CIN_NAMES)
    flags = [f for f in (cout, ovf, zero, neg, borrow) if f]

    # §4.05: a signed-ness-dependent flag (overflow/negative/borrow) but the
    # signed-ness is NOT stated -> SKIP (signed vs unsigned flag logic differ).
    signedness_stated = bool(re.search(r"\b(un)?signed\b|two'?s[-\s]+complement",
                                       low))
    if (ovf or neg or borrow) and not signedness_stated:
        return None

    # the single result output (sum or product).
    res = None
    if is_mul:
        res = _find(outs, _PROD_NAMES)
    if res is None:
        res = _find(outs, _SUM_NAMES)
    if res is None:
        wide = [(n, w) for n, w in outs
                if (n, w) not in flags and (not done or n != done[0])]
        wide = [p for p in wide if p[1] > 1] or wide
        res = wide[0] if len(wide) == 1 else None
    if res is None:
        return None
    rname, rw = res

    if aw != bw or aw < 1:
        return None

    if is_sat:
        if not signedness_stated or cin or any(port != res for port in outs):
            return None
        return _try_saturating(top, prompt, ins, outs, a, b, res, signed, is_sub)
    if is_mul and (cin or cout or ovf or borrow):
        return None

    if is_addsub_mode:
        mode = _find(ins, ("mode", "i_mode", "op", "sub", "add_sub", "sel"))
        if not mode:
            return None
        m0 = re.search(r"`?0`?\s*[:=].{0,40}?(add)", low)
        m1 = re.search(r"`?1`?\s*[:=].{0,40}?(subtract|sub)", low)
        if not (m0 and m1):
            return None
        return _emit_addsub_mode(top, ins, outs, a, b, res, mode, signed,
                                 zero, seq)

    if is_sub:
        equations = re.findall(r"\b" + re.escape(rname) + r"\s*(?:=|<=)\s*(\w+)\s*-\s*(\w+)\b", prompt.replace("`", ""))
        pairs = set(equations)
        if not pairs:
            pairs = {(right, left) for left, right in re.findall(r"\bsubtract(?:ing)?\s+(\w+)\s+from\s+(\w+)\b", prompt.replace("`", ""), re.I)}
        if not pairs:
            return None
        if len(pairs) > 1:
            return None
        if pairs:
            left, right = next(iter(pairs))
            if (left, right) == (b[0], a[0]):
                a, b = b, a
            elif (left, right) != (a[0], b[0]):
                return None
    if not signedness_stated and rw > aw:
        exact = re.search(r"\b" + re.escape(rname) + r"\s*(?:=|<=)\s*" + re.escape(a[0])
                          + r"\s*[+*\-]\s*" + re.escape(b[0]) + r"\b", prompt.replace("`", ""))
        if exact is None:
            return None

    if is_mul:
        if rw < aw:
            return None
        core = f"{_signed(a[0], signed)} * {_signed(b[0], signed)}"
        fn_label = "multiply (a*b)"
    elif is_sub:
        core = f"{_signed(a[0], signed)} - {_signed(b[0], signed)}"
        fn_label = "subtract (a-b)"
    elif is_add:
        rhs = f"{_signed(a[0], signed)} + {_signed(b[0], signed)}"
        if cin:
            rhs += f" + {cin[0]}"
        core = rhs
        fn_label = "add (a+b)"
    else:
        return None

    flag_assigns = _flag_exprs(a, b, res, cout, ovf, zero, neg, borrow,
                               cin, is_sub, is_mul)

    if not seq:
        in_decls = [_decl("input", n, w) for n, w in ins]
        out_decls = [_decl("output", n, w) for n, w in outs]
        body = [f"    assign {rname} = {core};"]
        body += flag_assigns
        return _module(top, in_decls, out_decls, body,
                       f"// program-SOLVED combinational {fn_label}; "
                       f"architecture-agnostic; deterministic.")


def _flag_exprs(a, b, res, cout, ovf, zero, neg, borrow, cin, is_sub, is_mul
                ) -> List[str]:
    """assign statements for ONLY the declared flag outputs, computed from a
    full-width temp of the operation."""
    out: List[str] = []
    aw = a[1]
    rname = res[0]
    msb = aw - 1
    if cout and not is_mul:
        if is_sub:
            out.append(f"    assign {cout[0]} = ({a[0]} < {b[0]});")
        else:
            addends = f"{a[0]} + {b[0]}" + (f" + {cin[0]}" if cin else "")
            out.append(f"    wire [{aw}:0] _co = {addends};")
            out.append(f"    assign {cout[0]} = _co[{aw}];")
    if ovf:
        if is_sub:
            out.append(f"    wire [{aw-1}:0] _ov = {a[0]} - {b[0]};")
            out.append(
                f"    assign {ovf[0]} = "
                f"({a[0]}[{msb}] & ~{b[0]}[{msb}] & ~_ov[{msb}]) | "
                f"(~{a[0]}[{msb}] & {b[0]}[{msb}] & _ov[{msb}]);")
        else:
            out.append(f"    wire [{aw-1}:0] _ov = {a[0]} + {b[0]}{' + ' + cin[0] if cin else ''};")
            out.append(
                f"    assign {ovf[0]} = "
                f"(~({a[0]}[{msb}] ^ {b[0]}[{msb}])) & "
                f"({a[0]}[{msb}] ^ _ov[{msb}]);")
    if zero:
        out.append(f"    assign {zero[0]} = ({rname} == 0);")
    if neg:
        out.append(f"    assign {neg[0]} = {rname}[{res[1]-1}];")
    if borrow:
        out.append(f"    assign {borrow[0]} = ({a[0]} < {b[0]});")
    return out


def _emit_addsub_mode(top, ins, outs, a, b, res, mode, signed, zero, seq) -> Optional[str]:
    rname = res[0]
    sa, sb = _signed(a[0], signed), _signed(b[0], signed)
    add_expr = f"{sa} + {sb}"
    sub_expr = f"{sa} - {sb}"
    if not seq:
        in_decls = [_decl("input", n, w) for n, w in ins]
        out_decls = [_decl("output", n, w, reg=(n == rname)) for n, w in outs]
        body = ["    always @(*) begin",
                f"        case ({mode[0]})",
                f"            0: {rname} = {add_expr};",
                f"            1: {rname} = {sub_expr};",
                f"            default: {rname} = {add_expr};",
                "        endcase",
                "    end"]
        if zero:
            body.append(f"    assign {zero[0]} = ({rname} == 0);")
        return _module(top, in_decls, out_decls, body,
                       "// program-SOLVED combinational add/subtract by stated mode "
                       "bit; deterministic.")


# --------------------------------------------------------------------------- #
# multi-operand: sum of N slices of a flattened input vector.
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# saturating add/sub with a STATED bound.
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #
def _try_saturating(top, prompt, ins, outs, a, b, res, signed, is_sub) -> Optional[str]:
    low = prompt.lower()
    rname, rw = res
    aw = a[1]
    if re.search(r"(?:maximum|minimum|max|min|bound|limit)\s+(?:value\s+)?(?:of\s+|=\s*)?\d+", low):
        return None
    if not re.search(r"maximum\s+representable|saturat\w*\s+(?:to|at)\s+(?:the\s+)?maximum|clamp\w*\s+to\s+the\s+maximum", low):
        return None
    if aw < 2 or aw != b[1] or rw != aw:
        return None
    op = "-" if is_sub else "+"
    in_decls = [_decl("input", n, w) for n, w in ins]
    out_decls = [_decl("output", n, w, reg=(n == rname)) for n, w in outs]
    if signed:
        maxv = f"{{1'b0, {{{aw-1}{{1'b1}}}}}}"   # 0_111..1 = 2^(W-1)-1
        minv = f"{{1'b1, {{{aw-1}{{1'b0}}}}}}"   # 1_000..0 = -2^(W-1)
        body = [
            f"    wire signed [{aw}:0] _ext = "
            f"$signed({a[0]}) {op} $signed({b[0]});",
            "    always @(*) begin",
            f"        if (_ext > {(1 << (aw-1))-1})",
            f"            {rname} = {maxv};",
            f"        else if (_ext < {- (1 << (aw-1))})",
            f"            {rname} = {minv};",
            "        else",
            f"            {rname} = _ext[{aw-1}:0];",
            "    end",
        ]
    else:
        body = [
            f"    wire [{aw}:0] _ext = {a[0]} {op} {b[0]};",
            "    always @(*) begin",
        ]
        if is_sub:
            body += [
                f"        if (_ext[{aw}])",          # borrow -> underflow -> 0
                f"            {rname} = 0;",
                "        else",
                f"            {rname} = _ext[{aw-1}:0];",
            ]
        else:
            body += [
                f"        if (_ext[{aw}])",          # carry -> overflow -> all ones
                f"            {rname} = {{{aw}{{1'b1}}}};",
                "        else",
                f"            {rname} = _ext[{aw-1}:0];",
            ]
        body.append("    end")
    return _module(top, in_decls, out_decls, body,
                   "// program-SOLVED combinational saturating "
                   + ("subtract" if is_sub else "add")
                   + " (stated bound); deterministic.")

def solve(record: dict) -> Optional[str]:
    if not isinstance(record, dict):
        return None
    prompt = (record.get("input") or {}).get("prompt") or ""
    if not prompt.strip():
        return None

    # §4.05 up-front SKIPs (function-changing / composite).
    if _NON_PLAIN_FN_RE.search(prompt) or _COMPOSITE_RE.search(prompt):
        return None

    # module name + interface come ONLY from input.prompt + input.context.
    top = _bridge.toplevel_name(record)
    if not top:
        return None
    iface = _bridge.extract_interface(record, top)
    if not iface:
        return None
    ins, outs = iface

    if _prose_pins_protocol(prompt, outs):
        return None
    try:
        return _recognize_and_emit(record, top, prompt, ins, outs)
    except Exception:
        return None


def family_of(record: dict) -> Optional[str]:
    """Reporting helper: the variant family this solver emitted, or None."""
    rtl = solve(record)
    if not rtl:
        return None
    c = rtl.splitlines()[0]
    for key in ("multi-operand", "saturating", "multiply", "add/subtract",
                "subtract", "add"):
        if key in c:
            return key
    return "arith"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--jsonl", required=True)
    ap.add_argument("--id")
    ap.add_argument("--emit", action="store_true")
    a = ap.parse_args(argv)
    recs = [json.loads(l) for l in open(a.jsonl)]
    n = 0
    fam: Dict[str, int] = {}
    for r in recs:
        if a.id and r.get("id") != a.id:
            continue
        rtl = solve(r)
        if rtl:
            n += 1
            k = family_of(r)
            fam[k] = fam.get(k, 0) + 1
            if a.emit or a.id:
                print(f"=== {r.get('id')}  family={k} ===")
                print(rtl)
    print(f"emitted={n}/{len(recs)}  families={fam}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
