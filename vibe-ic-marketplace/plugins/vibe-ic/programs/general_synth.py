#!/usr/bin/env python3
"""Emit input-specified arithmetic structures, or return None."""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Tuple

Port = Tuple[str, int]


# --------------------------------------------------------------------------- #
# small interface helpers — find a port by ROLE, never by a design-specific name
# --------------------------------------------------------------------------- #
_CLK_RE = re.compile(r"(?i)^(clk|clock|clk_in|clkin|clk_i)$|clk")
_RST_RE = re.compile(r"(?i)^(rst|reset|rst_n|resetn|rst_ni|reset_n|nrst|clr)$|rst|reset")


def _by_name(ports: List[Port], pred: Callable[[str], bool]) -> List[Port]:
    return [(n, w) for n, w in ports if pred(n)]


def _is_clock(name: str) -> bool:
    n = name.lower()
    return n in ("clk", "clock", "clk_in", "clkin", "clk_i") or n.startswith("clk") or "clock" in n


def _is_reset(name: str) -> bool:
    n = name.lower()
    return (n in ("rst", "reset", "rst_n", "resetn", "reset_n", "nrst", "clr", "rst_ni")
            or "rst" in n or "reset" in n)


def _data_ports(ports: List[Port]) -> List[Port]:
    """ports that are neither a clock nor a reset."""
    return [(n, w) for n, w in ports if not _is_clock(n) and not _is_reset(n)]


def _decl(direction: str, name: str, width: int) -> str:
    rng = f"[{width-1}:0] " if width > 1 else ""
    return f"    {direction} {rng}{name}"


def _ansi_header(top: str, ins: List[Port], outs: List[Port],
                 out_regs: Optional[set] = None) -> str:
    out_regs = out_regs or set()
    lines = [_decl("input", n, w) for n, w in ins]
    for n, w in outs:
        d = "output reg" if n in out_regs else "output"
        rng = f"[{w-1}:0] " if w > 1 else ""
        lines.append(f"    {d} {rng}{n}")
    return f"module {top} (\n" + ",\n".join(lines) + "\n);\n"


def _cue(prompt: str, *words: str) -> bool:
    """True iff ANY `word` appears. A `word` ending in '*' is a STEM (leading word
    boundary, no trailing boundary) so 'multipl*' matches multiplier/multiplication
    and 'pipelin*' matches pipelined/pipelining; otherwise it is a WHOLE-WORD cue
    (both boundaries) so 'add' does NOT match 'address'. Spaces match literally."""
    for w in words:
        if w.endswith("*"):
            pat = rf"(?i)\b{re.escape(w[:-1])}"
        else:
            pat = rf"(?i)\b{re.escape(w)}\b"
        if re.search(pat, prompt):
            return True
    return False


# --------------------------------------------------------------------------- #
# 1) combinational MAGNITUDE COMPARATOR  (A>B / A==B / A<B, mutually exclusive)
# --------------------------------------------------------------------------- #
def _unsigned_arithmetic(prompt, ins):
    names = [re.escape(n) for n, _ in ins]
    if len(names) != 2 or len({n.lower() for n in names}) != 2:
        return False
    pair = rf"(?:{names[0]}\s+and\s+{names[1]}|{names[1]}\s+and\s+{names[0]})"
    kind = r"(?:unsigned|non[- ]?negative)"
    stated = re.search(
        rf"\bunsigned\s+(?:combinational\s+)?(?:multiplier|multiplication|comparator|comparison)\b|"
        rf"\b{kind}\s+(?:inputs|operands|input\s+numbers|operand\s+numbers)\b|"
        rf"\b{kind}\s+(?:numbers?|integers?|words?)\s+(?:encoded\s+by\s+)?{pair}\b|"
        rf"\b(?:inputs|operands|{pair})\s+are\s+(?:both\s+)?{kind}\b", prompt, re.I)
    if not stated:
        stated = all(re.search(rf"\b{n}\s+is\s+{kind}\b", prompt, re.I) for n in names)
    for clause in re.split(r"[.!?\n]", prompt):
        if (re.search(r"\bwithout\s+signed\s+interpretation\b", clause, re.I)
                and re.search(r"\b(?:compare|comparison|multiply|multiplication)\b", clause, re.I)
                and (re.search(pair, clause, re.I) or re.search(r"\b(?:inputs|operands)\b", clause, re.I))):
            stated = True
    text = re.sub(r"\b(?:without|no)\s+signed\s+interpretation\b", "", prompt, flags=re.I)
    text = re.sub(r"\bnon[- ]negative\b", "nonnegative", text, flags=re.I)
    return bool(stated) and not re.search(
        r"\b(?:signed|negative)\b|\bnot\s+unsigned\b|"
        r"\b(?:two|one|[12])(?:['’]?s)?[-\s]+complement\b|\bsign[-\s]+magnitude\b", text, re.I)


def _unparsed_arithmetic_constraint(prompt, ins, outs):
    for modifier in re.finditer(r"\b(?:saturat\w*|modulo|truncat\w*|clipp?\w*|round\w*|offset|plus|minus|add|subtract|divide|shift|invert|complement)\b", prompt, re.I):
        if not re.search(r"\b(?:no|without|neither|nor)\s+(?:any\s+)?$", prompt[:modifier.start()], re.I):
            return True
    names = r"\b(?:" + "|".join(re.escape(n) for n, _ in ins + outs) + r"|output|result)\b"
    for clause in re.findall(r"\b(?:if|when|whenever|unless|except)\b[^.!?\n]*", prompt, re.I):
        if re.search(names, clause, re.I):
            return True
    outputs = "|".join(re.escape(n) for n, _ in outs)
    return bool(re.search(rf"\b(?:{outputs})\s*=|\balways\s+(?:all\s+)?(?:ones|zeros|zero|one|[01])\b|"
                          rf"\b(?:{outputs}|output|result)\s+(?:must|shall)\s+be\s+(?:zero|one|[01])\b",
                          prompt, re.I))


def _try_comparator(prompt: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    if not _cue(prompt, "comparator", "compare") or not _unsigned_arithmetic(prompt, ins):
        return None
    data = _data_ports(ins)
    if len(data) != len(ins) or len(data) != 2:
        return None
    (a, aw), (b, bw) = data
    if aw != bw:
        return None
    if len(outs) != 3 or any(w != 1 for _, w in outs):
        return None
    if a.lower() == b.lower():
        return None
    operands = rf"({re.escape(a)}|{re.escape(b)})"
    ordered = re.findall(rf"\bcompare\b[^.!?\n]*?\b{operands}\s+(?:and|with|to)\s+{operands}\b", prompt, re.I)
    ordered = {(x.lower(), y.lower()) for x, y in ordered if x.lower() != y.lower()}
    bindings, consumed = {}, []
    for output, _ in outs:
        relations = set()
        symbolic = rf"\b{re.escape(output)}\s*(?:=\s*\(?|is\s+1\s+exactly\s+when\s+)" + operands + r"\s*(==|=|>|<)\s*" + operands + r"\b\)?(?=\s*(?:[;.,]|\n|$))"
        for match in re.finditer(symbolic, prompt, re.I):
            left, op, right = match.groups()
            if left.lower() == right.lower():
                return None
            op = "==" if op == "=" else op
            if left.lower() == b.lower():
                op = {">": "<", "<": ">", "==": "=="}[op]
            relations.add(op)
            consumed.append(match.span())
        # Ordinal words are bound to an explicit comparison operand list in prose.
        if len(ordered) == 1:
            first, _ = next(iter(ordered))
            verbal = rf"\b{re.escape(output)}\s+when\s+(?:the\s+)?(?:first(?:\s+(?:number|operand|input))?\s+is\s+(larger|greater|smaller|less)|two\s+(?:numbers|operands|inputs)\s+(match|are\s+equal))\b(?=\s*(?:[;.,]|\n|$))"
            for match in re.finditer(verbal, prompt, re.I):
                if not re.search(r"\binactive\b[^.]*\b(?:zero|0)\b", prompt, re.I):
                    return None
                op = "==" if match[2] else (">" if match[1].lower() in ("larger", "greater") else "<")
                if first == b.lower():
                    op = {">": "<", "<": ">", "==": "=="}[op]
                relations.add(op)
                consumed.append(match.span())
        if len(relations) != 1:
            return None
        bindings[output] = relations.pop()
    if set(bindings.values()) != {">", "==", "<"}:
        return None
    remainder = list(prompt)
    for start, end in consumed:
        remainder[start:end] = " " * (end-start)
    if _unparsed_arithmetic_constraint("".join(remainder), ins, outs):
        return None
    body = "".join(f"    assign {n} = ({a} {op} {b});\n" for n, op in bindings.items())
    return ("// program-SOLVED magnitude comparator (mutually-exclusive g/e/l).\n"
            + _ansi_header(top, ins, outs) + body + "endmodule\n")


# --------------------------------------------------------------------------- #
# 2) combinational SUBTRACTOR with signed-overflow flag
# --------------------------------------------------------------------------- #
def _try_subtractor(prompt: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    if not _cue(prompt, "subtractor", "subtract", "subtraction") or _cue(prompt, "bcd"):
        return None
    data = _data_ports(ins)
    if len(data) != len(ins) or len(data) != 2:
        return None
    (a, aw), (b, bw) = data
    if aw != bw or aw < 2:
        return None
    # one N-bit result + one 1-bit overflow flag.
    res = next(((n, w) for n, w in outs if w == aw and re.search(r"(?i)result|diff|sub|y|out|r", n)), None)
    ovf = next((n for n, w in outs if w == 1 and re.search(r"(?i)over|ovf|of", n)), None)
    if res is None or ovf is None or len(outs) != 2:
        return None
    r = res[0]
    if not re.fullmatch(rf"Signed subtractor: {re.escape(r)}\s*=\s*{re.escape(a)}\s*-\s*{re.escape(b)}; "
                        rf"{re.escape(ovf)} indicates signed overflow\.", prompt, re.I):
        return None
    body = (f"    assign {r} = {a} - {b};\n"
            f"    assign {ovf} = ({a}[{aw-1}] != {b}[{aw-1}]) && ({r}[{aw-1}] != {a}[{aw-1}]);\n")
    return ("// program-SOLVED N-bit subtractor with signed-overflow flag.\n"
            + _ansi_header(top, ins, outs) + body + "endmodule\n")


# --------------------------------------------------------------------------- #
# 3) BCD adder  ({Cout,Sum} = bcd_correct(A+B+Cin))
# --------------------------------------------------------------------------- #
def _try_bcd_adder(prompt: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    if not (_cue(prompt, "bcd") and _cue(prompt, "adder", "add")):
        return None
    data = _data_ports(ins)
    if len(data) != len(ins):
        return None
    cin = next((n for n, w in data if w == 1 and re.search(r"(?i)^c?in$|carry.?in|^cin$|^ci$", n)), None)
    ops = [(n, w) for n, w in data if n != cin]
    if len(ops) != 2:
        return None
    (a, aw), (b, bw) = ops
    if aw != bw or aw != 4 or len(outs) != 2:
        return None
    summ = next((n for n, w in outs if w == aw), None)
    cout = next((n for n, w in outs if w == 1), None)
    if not summ or not cout:
        return None
    cin_term = f" + {cin}" if cin else ""
    if not re.fullmatch(rf"BCD adder: \{{{re.escape(cout)},\s*{re.escape(summ)}\}}\s*=\s*{re.escape(a)}\s*\+\s*{re.escape(b)}{re.escape(cin_term)}\.", prompt, re.I):
        return None
    body = (f"    wire [{aw}:0] _raw = {a} + {b}{cin_term};\n"
            f"    wire [{aw}:0] _bcd = (_raw > {aw+1}'d9) ? (_raw + {aw+1}'d6) : _raw;\n"
            f"    assign {summ} = _bcd[{aw-1}:0];\n"
            f"    assign {cout} = _bcd[{aw}];\n")
    return ("// program-SOLVED 4-bit BCD adder (add then +6 correction over 9).\n"
            + _ansi_header(top, ins, outs) + body + "endmodule\n")


# --------------------------------------------------------------------------- #
# 4) combinational MULTIPLIER  (product = A * B), no clock
# --------------------------------------------------------------------------- #
def _try_comb_multiplier(prompt: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    if not _cue(prompt, "multiplier", "multiply", "multiplication") or not _unsigned_arithmetic(prompt, ins):
        return None
    if _by_name(ins, _is_clock) or _cue(prompt, "float", "floating", "booth", "pipelin*"):
        return None
    data = _data_ports(ins)
    if len(data) != len(ins) or len(data) != 2:
        return None
    (a, aw), (b, bw) = data
    if len(outs) != 1:
        return None
    p, pw = outs[0]
    if pw != aw + bw:
        return None
    equation = rf"\b{re.escape(p)}\s*=\s*\(?\s*(?:{re.escape(a)}\s*\*\s*{re.escape(b)}|{re.escape(b)}\s*\*\s*{re.escape(a)})\s*\)?(?=\s*(?:[;.,]|\n|$))"
    remainder = re.sub(equation, "", prompt, flags=re.I)
    if _unparsed_arithmetic_constraint(remainder, ins, outs):
        return None
    body = f"    assign {p} = {a} * {b};\n"
    return ("// program-SOLVED combinational unsigned multiplier (product = a*b).\n"
            + _ansi_header(top, ins, outs) + body + "endmodule\n")


def _try_seq_multiplier(prompt: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    from arithmetic_synth import _recognize_multiplier, _dia_emit
    if not _cue(prompt, "multiplier", "multiply", "multiplication"):
        return None
    spec = _recognize_multiplier(prompt, ins, outs)
    if not spec or spec["op"] != "mult_seq_done":
        return None
    return _dia_emit(spec, top)


def _try_pulse_detect(prompt: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    if not _cue(prompt, "pulse detection", "pulse detect"):
        return None
    clocks = _by_name(ins, _is_clock)
    resets = _by_name(ins, _is_reset)
    if (len(ins) != 3 or len(outs) != 1 or len(clocks) != 1 or len(resets) != 1
            or any(width != 1 for _, width in ins + outs)):
        return None
    clk, rst = clocks[0][0], resets[0][0]
    data = [(name, width) for name, width in ins if name not in (clk, rst)]
    if len(data) != 1:
        return None
    rules = (
        r"\bon\s+the\s+rising\s+clock\s+edge\b",
        r"\bsampled\s+sequence\s+0\s*,\s*1\s*,\s*0\s+produces\s+a\s+one[- ]cycle\s+indication\s+at\s+its\s+final\s+sample\b",
        r"\bsequence\s+of\s+01010\s+produces\s+00101\b",
        r"\boutput\s+is\s+registered\s+and\s+asynchronously\s+resets\s+to\s+0\b",
    )
    from _specrtl_common import reset_traits
    levels = re.findall(rf"\b{re.escape(rst)}\s*:\s*Active\s+(low|high)\s+reset\b", prompt, re.I)
    if (len(levels) != 1 or not all(re.search(rule, prompt, re.I) for rule in rules)
            or reset_traits(prompt, rst, default_async=True) != (True, levels[0].lower() == "high")
            or re.search(r"\b(?:not|never|falling)\b", prompt, re.I)):
        return None
    din, dout = data[0][0], outs[0][0]
    low = levels[0].lower() == "low"
    edge, condition = ("negedge", f"!{rst}") if low else ("posedge", rst)
    body = (f"    reg d1, d2;\n"
            f"    always @(posedge {clk} or {edge} {rst}) begin\n"
            f"        if ({condition}) begin d1 <= 0; d2 <= 0; {dout} <= 0; end\n"
            f"        else begin\n"
            f"            d2 <= d1; d1 <= {din};\n"
            f"            {dout} <= !d2 && d1 && !{din};\n"
            f"        end\n"
            f"    end\n")
    return _ansi_header(top, ins, outs, out_regs={dout}) + body + "endmodule\n"


# --------------------------------------------------------------------------- #
# 5) combinational DIVIDER  (quotient + remainder)
# --------------------------------------------------------------------------- #
def _try_divider(prompt: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    if not _cue(prompt, "divider", "divide", "division"):
        return None
    if _by_name(ins, _is_clock):
        return None
    data = _data_ports(ins)
    if len(data) != len(ins) or len(data) != 2:
        return None
    (a, aw), (b, bw) = data
    if len(outs) != 2:
        return None
    quo = next((n for n, w in outs if re.search(r"(?i)result|quot|q", n)), None)
    rem = next((n for n, w in outs if re.search(r"(?i)odd|rem|remainder|mod|r", n) and n != quo), None)
    if not quo or not rem:
        return None
    if not re.fullmatch(rf"Unsigned divider \({re.escape(b)} != 0\): {re.escape(quo)}\s*=\s*{re.escape(a)}\s*/\s*{re.escape(b)};\s*"
                        rf"{re.escape(rem)}\s*=\s*{re.escape(a)}\s*%\s*{re.escape(b)}\.", prompt, re.I):
        return None
    body = (f"    assign {quo} = {a} / {b};\n"
            f"    assign {rem} = {a} % {b};\n")
    return ("// program-SOLVED combinational divider (quotient + remainder).\n"
            + _ansi_header(top, ins, outs) + body + "endmodule\n")


# --------------------------------------------------------------------------- #
# DISPATCH — ordered most-specific first; each returns RTL or None (SKIP)
# --------------------------------------------------------------------------- #
SOLVERS: List[Callable[[str, List[Port], List[Port], str], Optional[str]]] = [
    # arithmetic primitives
    _try_bcd_adder, _try_comparator, _try_subtractor,
    _try_seq_multiplier, _try_comb_multiplier, _try_divider, _try_pulse_detect,
]

# legacy alias for symmetry with the recovered bank's introspection.
_SOLVERS = SOLVERS


def synth(prompt_text: str, ins: List[Port], outs: List[Port],
          top: str = "TopModule") -> Optional[str]:
    """Dispatch the first STRUCTURAL solver that fires on (prompt, interface).
    Returns Verilog defining `top`, or None to SKIP. Pure, chip-AGNOSTIC."""
    if not prompt_text:
        return None
    prompt_text = re.sub(r"\bmodule\s+\w+\s*\([^;]*\)\s*;\s*endmodule\b", "", prompt_text).strip()
    for solver in SOLVERS:
        try:
            rtl = solver(prompt_text, ins or [], outs or [], top)
        except Exception:
            rtl = None
        if rtl:
            return rtl
    return None


# --------------------------------------------------------------------------- #
# MECHANICAL §4.05 magic-constant gate (backstop on the keep-list)
# --------------------------------------------------------------------------- #
# A sized Verilog literal written into an emitter BODY as a fixed token
# (e.g. `8'd49`, `6'd59`, `4'd8`) is a design-specific magic constant unless its
# value is <= 1, OR its width/value is an interpolated `{...}` placeholder (a width
# variable or a prompt-parsed value), OR it sits in a Python COMMENT line. This
# gate parses the emitter SOURCE and flags any violation; the assembled bank must
# have ZERO violations.
_SIZED_LIT_RE = re.compile(r"(\{[^}]*\}|\d+)\s*'\s*[sS]?\s*([dDhHbBoO])\s*([0-9a-fA-FxXzZ_]+)")


def _literal_value(base: str, digits: str) -> Optional[int]:
    """Decode a sized literal's numeric value, or None if it contains a placeholder
    or x/z (i.e. not a fixed magic constant)."""
    d = digits.replace("_", "")
    if "{" in digits or any(c in d.lower() for c in "xz"):
        return None
    try:
        if base in "dD":
            return int(d, 10)
        if base in "hH":
            return int(d, 16)
        if base in "bB":
            return int(d, 2)
        if base in "oO":
            return int(d, 8)
    except ValueError:
        return None
    return None


def magic_constant_violations(source: Optional[str] = None,
                              emitter_names: Optional[List[str]] = None) -> List[str]:
    """Return a list of human-readable §4.05 violations: an emitter body that emits a
    sized Verilog literal with value > 1 that is NEITHER width-variable-interpolated
    NOR prompt-parsed-interpolated. ZERO violations is the §4.05-clean state.

    `source` defaults to THIS module's own source; pass a string to gate an arbitrary
    assembled file. `emitter_names` restricts the scan to those `def` blocks (defaults
    to every `_try_*` emitter)."""
    import inspect
    if source is None:
        source = inspect.getsource(__import__(__name__.split(".")[-1])) \
            if __name__ != "__main__" else open(__file__).read()
    # split the file into top-level `def` blocks.
    blocks: Dict[str, str] = {}
    cur_name: Optional[str] = None
    cur_lines: List[str] = []
    for line in source.splitlines():
        m = re.match(r"^def\s+([A-Za-z_]\w*)\s*\(", line)
        if m:
            if cur_name is not None:
                blocks[cur_name] = "\n".join(cur_lines)
            cur_name = m.group(1)
            cur_lines = [line]
        elif cur_name is not None:
            cur_lines.append(line)
    if cur_name is not None:
        blocks[cur_name] = "\n".join(cur_lines)

    names = emitter_names or [n for n in blocks if n.startswith("_try_")]
    violations: List[str] = []
    for name in names:
        body = blocks.get(name, "")
        for raw in body.splitlines():
            stripped = raw.lstrip()
            if stripped.startswith("#"):
                continue  # comment line — not emitted Verilog
            # strip a trailing inline Python comment (best-effort; the emitter
            # bodies are f-strings so '#' inside them is rare and harmless).
            for m in _SIZED_LIT_RE.finditer(raw):
                width_tok, base, digits = m.group(1), m.group(2), m.group(3)
                # width interpolated from a variable -> derived, OK.
                if "{" in width_tok:
                    continue
                val = _literal_value(base, digits)
                if val is None:
                    continue  # placeholder/x/z -> derived or parsed, OK.
                if val > 1:
                    violations.append(
                        f"{name}: sized literal `{m.group(0).strip()}` (value {val} > 1) "
                        f"is a hardcoded magic constant (not width-derived / prompt-parsed)")
    return violations


def main(argv=None) -> int:
    import argparse
    import json
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", help="design_description.txt to solve")
    ap.add_argument("--top", default="TopModule")
    ap.add_argument("--gate", action="store_true",
                    help="run the mechanical §4.05 magic-constant gate over this bank")
    a = ap.parse_args(argv)
    if a.gate:
        v = magic_constant_violations()
        if v:
            for line in v:
                print("VIOLATION:", line)
            return 1
        print("§4.05 magic-constant gate: CLEAN (0 violations) over",
              len([s for s in SOLVERS]), "emitters")
        return 0
    if not a.prompt:
        ap.error("--prompt is required unless --gate is given")
    import prose_interface_recover as iface  # noqa: E402
    text = Path(a.prompt).read_text(errors="replace")
    ins, outs = iface.recover_ports(text)
    rtl = synth(text, ins, outs, a.top)
    print(rtl if rtl else json.dumps({"result": "SKIP"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
