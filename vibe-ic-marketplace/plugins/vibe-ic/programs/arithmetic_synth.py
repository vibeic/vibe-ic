#!/usr/bin/env python3
"""Emit supported arithmetic from input requirements."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import port_parser as _pp  # noqa: E402  reuse the SHARED interface reader
import prose_port_block_read as _bridge  # noqa: E402  prose "Input ports:" -> bullet form

Port = Tuple[str, int]


# --------------------------------------------------------------------------- #
# global blocking guards — if ANY trip, the whole prompt SKIPs                 #
# --------------------------------------------------------------------------- #

# A table / K-map / waveform encodes the function as ROWS -> a DIFFERENT path.
_TABLE_OR_WAVEFORM = re.compile(
    r"""(?xi)
      \bkarnaugh\b | \bk-?map\b | \btruth\s+table\b |
      \bwaveform\b | \bsimulation\s+waveform\b |
      \bstate\s+table\b
    """,
)

_FSM_OR_SERIAL = re.compile(
    r"""(?xi)
      \bfinite[-\s]state\b | \bstate\s+machine\b | \bmealy\b | \bmoore\b |
      \bone-?hot\b | \bnext[-\s]state\b |
      \bposedge\b | \bnegedge\b | \balways\s*@\s*\(\s*posedge\b |
      \bone\s+per\s+clock\s+cycle\b | \bper\s+clock\s+cycle\b |
      \bserial\b | \bbit[-\s]stream\b |
      \bcase\s*\(\s*state\b | \breg\s*(\[[^\]]*\]\s*)?state\b
    """,
)

_OUT_OF_SCOPE_OP = re.compile(
    r"""(?xi)
      \bmultiplier\b | \bmultiply\b | \bmultiplication\b |
      \bdivider\b | \bdivide\b | \bdivision\b | \bmodulo\b | \bmodulus\b |
      \bbcd\b | \bbinary[-\s]coded[-\s]decimal\b |
      \bbarrel\s+shifter\b | \baccumulat
    """,
)

# clock / sequential ports => not a combinational/parallel arithmetic block here.
_SEQUENTIAL_PORTS = {"clk", "clock", "rst", "reset", "rstn", "rst_n",
                     "areset", "aresetn", "clk_en", "clken"}


def _has_blocking_guard(text: str) -> bool:
    return bool(
        _TABLE_OR_WAVEFORM.search(text)
        or _FSM_OR_SERIAL.search(text)
        or _OUT_OF_SCOPE_OP.search(text)
    )


def _is_sequential(ins: List[Port]) -> bool:
    return any(n.lower() in _SEQUENTIAL_PORTS for n, _ in ins)


# --------------------------------------------------------------------------- #
# tiny port helpers + module-header emitter                                   #
# --------------------------------------------------------------------------- #
def _by_name(ports: List[Port], *names: str) -> Optional[Port]:
    low = {n.lower(): (n, w) for n, w in ports}
    for nm in names:
        if nm.lower() in low:
            return low[nm.lower()]
    return None


def _decl(name: str, w: int, direction: str, reg: bool = False) -> str:
    kind = f"{direction} reg" if reg else direction
    if w == 1:
        return f"    {kind} {name}"
    return f"    {kind} [{w-1}:0] {name}"


def _module_header(top: str, in_decls: List[str], out_decls: List[str]) -> List[str]:
    return [f"module {top} (", ",\n".join(in_decls + out_decls), ");"]


def _emit(comment: str, top: str, in_decls, out_decls, body: List[str]) -> str:
    return "\n".join(
        [comment]
        + _module_header(top, in_decls, out_decls)
        + body
        + ["endmodule", ""]
    )


# --------------------------------------------------------------------------- #
# FORM A — half adder                                                         #
# --------------------------------------------------------------------------- #
_HALF_ADDER = re.compile(r"(?i)\bhalf[-\s]?adder\b")
# carry-out output: any of these declared names is the carry-out.
_COUT_NAMES = ("cout", "carry_out", "carryout", "co", "c_out", "carry")
_SUM_NAMES = ("sum", "s")
_CIN_NAMES = ("cin", "carry_in", "carryin", "ci", "c_in")


def _half_adder(text: str, ins, outs, top: str) -> Optional[str]:
    if not _HALF_ADDER.search(text):
        return None
    # exactly two 1-bit data inputs and (sum, cout) 1-bit outputs; no carry-in.
    if len(ins) != 2 or len(outs) != 2:
        return None
    if any(w != 1 for _, w in ins) or any(w != 1 for _, w in outs):
        return None
    s = _by_name(outs, *_SUM_NAMES)
    co = _by_name(outs, *_COUT_NAMES)
    if not s or not co or s[0] == co[0]:
        return None
    # the two data inputs must not be a carry-in (half adder has no carry-in).
    if _by_name(ins, *_CIN_NAMES):
        return None
    in_decls = [_decl(n, w, "input") for n, w in ins]
    out_decls = [_decl(n, w, "output") for n, w in outs]
    body = [f"    assign {{{co[0]}, {s[0]}}} = {ins[0][0]} + {ins[1][0]};"]
    return _emit("// program-SOLVED half adder; deterministic.",
                 top, in_decls, out_decls, body)


# --------------------------------------------------------------------------- #
# FORM B — full adder                                                         #
# --------------------------------------------------------------------------- #
_FULL_ADDER = re.compile(r"(?i)\bfull[-\s]?adder\b")


def _full_adder(text: str, ins, outs, top: str) -> Optional[str]:
    if not _FULL_ADDER.search(text):
        return None
    if len(ins) != 3 or len(outs) != 2:
        return None
    if any(w != 1 for _, w in ins) or any(w != 1 for _, w in outs):
        return None
    cin = _by_name(ins, *_CIN_NAMES)
    if not cin:
        return None
    # the other two inputs are the addends.
    addends = [n for n, _ in ins if n != cin[0]]
    if len(addends) != 2:
        return None
    s = _by_name(outs, *_SUM_NAMES)
    co = _by_name(outs, *_COUT_NAMES)
    if not s or not co or s[0] == co[0]:
        return None
    in_decls = [_decl(n, w, "input") for n, w in ins]
    out_decls = [_decl(n, w, "output") for n, w in outs]
    body = [f"    assign {{{co[0]}, {s[0]}}} = "
            f"{addends[0]} + {addends[1]} + {cin[0]};"]
    return _emit("// program-SOLVED full adder; deterministic.",
                 top, in_decls, out_decls, body)


# --------------------------------------------------------------------------- #
# FORM C — N-bit UNSIGNED adder whose (N+1)-bit output INCLUDES the carry bit  #
# --------------------------------------------------------------------------- #
# the prompt must say the sum output carries the overflow/carry bit explicitly.
_OVERFLOW_BIT_IN_SUM = re.compile(
    r"""(?xi)
      sum\s+should\s+include\s+the\s+overflow\s+bit |
      include\s+the\s+(?:overflow|carry(?:[-\s]out)?)\s+bit |
      output\s+(?:should\s+)?includes?\s+the\s+(?:overflow|carry) |
      \(?n\+1\)?[-\s]?bit\s+(?:sum|result)\s+(?:to\s+)?include
    """,
)
# the prompt must say "add" (and must NOT request a separate signed overflow flag,
# which is FORM D).
_ADD_VERB = re.compile(r"(?i)\badder\b|\badd\b|\badd\s+these\s+numbers\b")


def _nbit_unsigned_adder_with_carry(text: str, ins, outs, top: str) -> Optional[str]:
    if not _OVERFLOW_BIT_IN_SUM.search(text):
        return None
    if not _ADD_VERB.search(text):
        return None
    # exactly two N-bit operands and ONE (N+1)-bit output.
    if len(ins) != 2 or len(outs) != 1:
        return None
    (a, aw), (b, bw) = ins[0], ins[1]
    if aw < 1 or aw != bw:
        return None
    out_name, out_w = outs[0]
    if out_w != aw + 1:
        return None  # the single output must be exactly one wider (carry in MSB)
    # signed-overflow FLAG style (separate 1-bit overflow + N-bit sum) is FORM D.
    in_decls = [_decl(n, w, "input") for n, w in ins]
    out_decls = [_decl(out_name, out_w, "output")]
    body = [f"    assign {out_name} = {a} + {b};"]
    requests = []
    target = r"(?:(?:(?:an?|the|this)\s+)?(?:(?:unsigned|(?:\d+|[a-z]+)[-\s]+bit)\s+)*(?:adder|implementation)|it)\b"
    construction = re.compile(r"(?:(?:and|but)\s+)?(?:do\s+)?(?:(?P<deny>not|never|without|avoid)\s+)?"
                              r"(?:(?:use|using|with|from|instantiate)\s+|(?:built|build|construct)\s+"
                              r"(?:(?:it|the\s+(?:adder|implementation))\s+)?(?:from|using)\s+)?"
                              r"(?:(?:only|multiple|individual|one[-\s]bit|1[-\s]bit|a|network|of)\s+)*"
                              r"full[-\s]+adders?(?:\s+cells)?(?:\s+without\s+registers)?", re.I)
    for clause in re.findall(r"[^.;]*\bfull[-\s]+adders?\b[^.;]*", text, re.I):
        if re.fullmatch(r"\s*(?:a\s+different|another|the\s+previous)\s+(?:design|implementation)\s+"
                        r"(?:uses?|was\s+(?:built|constructed))\s+(?:(?:from|using)\s+)?(?:a\s+network\s+of\s+)?full[-\s]+adders?(?:\s+cells)?\s*", clause, re.I):
            continue
        request = re.match(r"\s*(?:please\s+)?(?:do\s+)?(?:(?P<deny>not|never|avoid)\s+)?"
                           r"(?:implement|construct|build|use|instantiate)\b\s*(?:" + target + r"\s*)?(?P<body>[\s\S]*)", clause, re.I)
        if request is None:
            return None
        for piece in re.split(r"\s+(?:and|but)\s+", request["body"].strip(), flags=re.I):
            parsed = construction.fullmatch(piece.strip())
            if parsed is None or request["deny"] and parsed["deny"]:
                return None
            positive = not (request["deny"] or parsed["deny"])
            if requests and positive != requests[-1]:
                return None
            requests.append(positive)
    if requests and requests[0]:
        packed = []
        _pp._bullet_ports(text, packed)
        header_ins, header_outs = _pp._header_ports(text, packed)
        if (header_ins or header_outs) and _pp.enforce_unique_port_names(header_ins, header_outs) != (ins, outs):
            return None
        widths = dict(ins + outs)
        spans = {}
        for name, hi, lo in packed:
            if (name not in widths or abs(hi - lo) + 1 != widths[name]
                    or name in spans and spans[name] != (hi, lo)):
                return None
            spans[name] = (hi, lo)

        def declaration(name, width, direction):
            if name in spans:
                hi, lo = spans[name]
                return f"    {direction} [{hi}:{lo}] {name}"
            return _decl(name, width, direction)

        def bit(name, offset):
            if name not in spans and widths[name] == 1:
                return name
            hi, lo = spans.get(name, (widths[name] - 1, 0))
            return f"{name}[{lo + offset * (1 if hi >= lo else -1)}]"

        in_decls = [declaration(n, w, "input") for n, w in ins]
        out_decls = [declaration(out_name, out_w, "output")]
        carry = "_vibeic_carry"
        while carry in widths:
            carry += "_"
        body = [f"    wire [{aw}:0] {carry};", f"    assign {carry}[0] = 1'b0;"]
        for index in range(aw):
            left, right, incoming = bit(a, index), bit(b, index), f"{carry}[{index}]"
            body += [f"    assign {bit(out_name, index)} = {left} ^ {right} ^ {incoming};",
                     f"    assign {carry}[{index+1}] = ({left} & {right}) | (({left} ^ {right}) & {incoming});"]
        body.append(f"    assign {bit(out_name, aw)} = {carry}[{aw}];")
    return _emit("// program-SOLVED N-bit unsigned adder (carry in MSB); "
                 "deterministic.", top, in_decls, out_decls, body)


# --------------------------------------------------------------------------- #
# FORM D — SIGNED two's-complement adder + SIGNED-overflow flag               #
# --------------------------------------------------------------------------- #
_TWOS_COMPLEMENT = re.compile(
    r"(?xi)\btwo'?s?[-\s]complement\b | \b2'?s?[-\s]complement\b")
_SIGNED_OVERFLOW = re.compile(
    r"(?xi)\(?\s*signed\s*\)?\s*overflow | signed\s+overflow | overflow\s+has\s+occurred")
_OVERFLOW_NAMES = ("overflow", "ovf", "of", "overflow_flag")


def _signed_adder_with_overflow(text: str, ins, outs, top: str) -> Optional[str]:
    # require BOTH the two's-complement statement AND a signed-overflow request.
    if not (_TWOS_COMPLEMENT.search(text) and _SIGNED_OVERFLOW.search(text)):
        return None
    if len(ins) != 2 or len(outs) != 2:
        return None
    (a, aw), (b, bw) = ins[0], ins[1]
    if aw < 2 or aw != bw:
        return None
    # one N-bit sum output + one 1-bit overflow output.
    ovf = _by_name(outs, *_OVERFLOW_NAMES)
    if not ovf or ovf[1] != 1:
        return None
    sum_out = [(n, w) for n, w in outs if n != ovf[0]]
    if len(sum_out) != 1:
        return None
    s, sw = sum_out[0]
    if sw != aw:
        return None  # the sum is the SAME width (carry is captured by the flag)
    msb = aw - 1
    in_decls = [_decl(n, w, "input") for n, w in ins]
    out_decls = [_decl(s, sw, "output"), _decl(ovf[0], 1, "output")]
    body = [
        f"    assign {s} = {a} + {b};",
        # signed overflow: operands share a sign but the result's sign differs.
        f"    assign {ovf[0]} = (~({a}[{msb}] ^ {b}[{msb}])) "
        f"& ({a}[{msb}] ^ {s}[{msb}]);",
    ]
    return _emit("// program-SOLVED signed two's-complement adder + signed-overflow "
                 "flag; deterministic.", top, in_decls, out_decls, body)


# --------------------------------------------------------------------------- #
# FORM E — add/subtract by a STATED control bit (optional zero flag)          #
# --------------------------------------------------------------------------- #
# An embedded Verilog `case(ctrl) 0: out = a+b; 1: out = a-b;` (or the reverse
# polarity) pins BOTH the control signal AND the polarity explicitly. We parse
# the case arms structurally; we never guess which polarity adds.
_CASE_HEADER = re.compile(r"(?i)case\s*\(\s*(\w+)\s*\)")
# an arm:  `<value> : <lhs> = <a> <op> <b> ;`  with op in {+,-}.
_CASE_ARM = re.compile(
    r"(?im)^\s*(?P<val>[01])\s*:\s*(?P<lhs>\w+)\s*=\s*"
    r"(?P<x>\w+)\s*(?P<op>[+\-])\s*(?P<y>\w+)\s*;")
_ZERO_FLAG_NAMES_RE = re.compile(r"(?i)(?:is_zero|result_is_zero|zero|_zero|z_flag)$")


def _add_sub_control(text: str, ins, outs, top: str) -> Optional[str]:
    mh = _CASE_HEADER.search(text)
    if not mh:
        return None
    ctrl = mh.group(1)
    if not _by_name(ins, ctrl):
        return None  # the case selector must be a declared input
    # collect the +/- arms; require EXACTLY the two polarities {0,1}, each mapped.
    arms = {}
    for m in _CASE_ARM.finditer(text):
        val, lhs, x, op, y = (m.group("val"), m.group("lhs"),
                              m.group("x"), m.group("op"), m.group("y"))
        if val in arms:
            return None  # duplicate polarity -> ambiguous
        arms[val] = (lhs, x, op, y)
    if set(arms.keys()) != {"0", "1"}:
        return None
    # both arms must drive the SAME output LHS and operate on the SAME two operands.
    lhss = {a[0] for a in arms.values()}
    if len(lhss) != 1:
        return None
    out_lhs = next(iter(lhss))
    operand_pairs = {tuple(sorted((a[1], a[3]))) for a in arms.values()}
    if len(operand_pairs) != 1:
        return None
    xa, yb = next(iter(operand_pairs))
    # exactly one arm must be '+' and the other '-' (a genuine add/sub).
    ops = {a[2] for a in arms.values()}
    if ops != {"+", "-"}:
        return None
    # the out_lhs must be a declared (reg) output of the operand width.
    out_port = _by_name(outs, out_lhs)
    px = _by_name(ins, xa)
    py = _by_name(ins, yb)
    if not out_port or not px or not py:
        return None
    if px[1] != py[1] or out_port[1] != px[1]:
        return None
    w = px[1]
    # optional zero flag: a declared 1-bit output whose name reads "*_is_zero" etc.
    zero_out = None
    for n, ow in outs:
        if n == out_port[0]:
            continue
        if ow == 1 and _ZERO_FLAG_NAMES_RE.search(n):
            zero_out = n
            break
    # any OTHER undeclared-purpose output makes the spec ambiguous -> SKIP.
    extra = [n for n, _ in outs if n not in (out_port[0],)
             and n != (zero_out or "")]
    if extra:
        return None

    # reconstruct the per-polarity expression. arms[val] = (lhs, x, op, y).
    def _arm_expr(val: str) -> str:
        _lhs, x, op, y = arms[val]
        return f"{x} {op} {y}"

    in_decls = [_decl(n, ww, "input") for n, ww in ins]
    out_decls = [_decl(out_port[0], w, "output", reg=True)]
    if zero_out:
        out_decls.append(_decl(zero_out, 1, "output", reg=True))
    body = ["    always @(*) begin",
            f"        case ({ctrl})",
            f"            0: {out_port[0]} = {_arm_expr('0')};",
            f"            1: {out_port[0]} = {_arm_expr('1')};",
            "        endcase"]
    if zero_out:
        body.append(f"        {zero_out} = ({out_port[0]} == 0);")
    body.append("    end")
    return _emit("// program-SOLVED add/subtract by stated control bit"
                 + ("" if not zero_out else " + zero flag") + "; deterministic.",
                 top, in_decls, out_decls, body)


# --------------------------------------------------------------------------- #
# the solver                                                                  #
# --------------------------------------------------------------------------- #
def synth(prompt_text: str, top: str = "TopModule") -> Optional[str]:
    if not prompt_text or not prompt_text.strip():
        return None
    if re.search(r"saturat|clamp", prompt_text, re.I):
        return None

    if not _has_blocking_guard(prompt_text):
        ins, outs = _pp.parse_ports(prompt_text)
        if ins and outs:
            rtl = _add_sub_control(prompt_text, ins, outs, top)
            if rtl is not None:
                return rtl
            if not _is_sequential(ins):
                for builder in (_half_adder, _full_adder,
                                _nbit_unsigned_adder_with_carry,
                                _signed_adder_with_overflow):
                    rtl = builder(prompt_text, ins, outs, top)
                    if rtl is not None:
                        return rtl

    return _dialect_synth(prompt_text, top)


# ----------------------------------------------------------------------------- #
#  Interface helpers
# ----------------------------------------------------------------------------- #
def _dia_parse_ports(text: str) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    """(ins, outs) as [(name,width)] in prose order — bridge THEN port_parser."""
    bridged = _bridge.bridge_prompt(text)
    return _pp.parse_ports(bridged)


def _prose_port_width(text: str, name: str) -> Optional[int]:
    """Read a single port's width straight from its prose port line's explicit
    `name [hi:lo]:` bus range. Used ONLY as a fallback when the bridge dropped a
    port (the bridge conservatively drops a port whose *description* carries two
    width tokens, e.g. `product [15:0]: 16-bit ... two 8-bit inputs`); the explicit
    range is authoritative, so we recover the width without touching the bridge.
    Returns None if the port line has no explicit range."""
    m = re.search(
        rf"^\s*{re.escape(name)}\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*[:：]",
        text, re.M)
    if not m:
        return None
    hi, lo = int(m.group(1)), int(m.group(2))
    return abs(hi - lo) + 1


def module_name_from_prompt(text: str) -> Optional[str]:
    m = re.search(r"Module\s+name\s*[:：]\s*\n?\s*([A-Za-z_]\w*)", text, re.I)
    return m.group(1) if m else None


def _find(name_options, ports):
    """Return (name,width) of the first port whose name is in name_options."""
    lut = {n: (n, w) for n, w in ports}
    for opt in name_options:
        if opt in lut:
            return lut[opt]
    return None


def _bus(name: str, width: int) -> str:
    return f"[{width-1}:0] {name}" if width > 1 else name


def _dia_decl(direction: str, name: str, width: int) -> str:
    return f"    {direction} {_bus(name, width)}"


def _dia_header(module: str, ins, outs) -> str:
    lines = [_dia_decl("input", n, w) for n, w in ins] + \
            [_dia_decl("output", n, w) for n, w in outs]
    body = ",\n".join(lines)
    return f"module {module} (\n{body}\n);"


# ----------------------------------------------------------------------------- #
#  Prose feature detectors (operation words — NEVER a design name)
# ----------------------------------------------------------------------------- #
_RE_ADDER = re.compile(r"\badder\b", re.I)
_RE_SUBTRACT = re.compile(r"\bsubtract", re.I)
_RE_COMPARATOR = re.compile(r"\bcomparator\b", re.I)
# The OPERATION noun — never the adjective "multiple". (A prompt for an N-bit
# adder built from "multiple bit-level adders" must NOT trip the multiplier path.)
_RE_MULTIPLIER = re.compile(
    r"\bmultiplier\b|\bmultiplication\b|\bmultiply\b|\bmultiplying\b", re.I)
_RE_ACCUM = re.compile(r"\baccumulat", re.I)
_RE_BCD = re.compile(r"\bBCD\b", re.I)
_RE_PIPE = re.compile(r"\bpipelin", re.I)
_RE_BOOTH = re.compile(r"\bbooth\b", re.I)
_RE_FLOAT = re.compile(r"\bfloating[- ]point\b|\bIEEE[- ]?754\b", re.I)
_RE_FIXEDPOINT = re.compile(r"\bfixed[- ]point\b", re.I)
_RE_DIVIDER = re.compile(r"\bdivider\b|\bdivision\b|\bdivide\b", re.I)
_RE_MAC = re.compile(r"\bmultiplying accumulator\b|\bMAC\b|accumulat", re.I)
_RE_ALU = re.compile(r"\bALU\b", re.I)
# An opcode/parameter table: at least two `parameter NAME = N'bxxxx;` lines.
_RE_PARAM = re.compile(r"\bparameter\s+(\w+)\s*=\s*(\d+'[bdh][0-9a-fxz_]+)\s*;", re.I)
# Active-low / active-high reset cues (for sequential emits).
_RE_RST_N = re.compile(r"\brst_n\b|active[- ]low\b", re.I)


# ----------------------------------------------------------------------------- #
#  STATED-LATENCY PARSERS  (§4.05: PARSE the cycle/stage count, never guess)
#
#  These read the completion latency / pipeline depth straight from the prose.
#  Each returns None when the count is genuinely NOT stated in this design's
#  prose — the caller then keeps the shape DEFERRED (honest SKIP), it NEVER
#  falls back to a width-derived or constant guess.
# ----------------------------------------------------------------------------- #

# spelled-out small integers that prose uses for a stage/level count.
_WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
             "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}


def _parse_counter_bound(text: str) -> Optional[int]:
    """The loop bound a start->done / rdy counter FSM tests against, e.g.
    '...register (i) is less than 17' or 'counter (5bit ctr) is less than 16'.
    Returns the integer N, or None if no such 'less than N' bound is stated."""
    m = re.search(r"(?:counter|register|\bctr\b|\bi\b)[^.\n]*?"
                  r"\bis\s+less\s+than\s+(\d+)\b", text, re.I)
    return int(m.group(1)) if m else None


def _parse_done_raise_cycle(text: str) -> Optional[int]:
    """The counter value at which the done flag is SET to 1, e.g.
    '...(i) is equal to 16, indicating the completion ... (done_r) is set to 1'.
    Returns the integer, or None if the prose does not state it."""
    m = re.search(r"\bis\s+equal\s+to\s+(\d+)\b[^.\n]*?\b(?:done\w*)\b"
                  r"[^.\n]*?\b(?:is\s+)?set\s+to\s+1\b", text, re.I)
    return int(m.group(1)) if m else None


def _parse_done_clear_cycle(text: str) -> Optional[int]:
    """The counter value at which the done flag is RESET to 0, e.g.
    '...(i) is equal to 17, ... (done_r) is reset to 0'. Returns the integer, or
    None if the prose does not state it (then the done window is left open)."""
    m = re.search(r"\bis\s+equal\s+to\s+(\d+)\b[^.\n]*?\b(?:done\w*)\b"
                  r"[^.\n]*?\b(?:is\s+)?(?:reset|set)\s+to\s+0\b", text, re.I)
    return int(m.group(1)) if m else None


def _completion_enable_qualification(text: str, enable: str) -> Optional[bool]:
    """Read completion's own enable, including a separately stated qualification."""
    name = rf"\b{re.escape(enable)}\b"

    def qualifier(clause):
        if re.search(rf"\b(?:independent(?:ly)?\s+of|regardless\s+of)\s+{name}", clause, re.I):
            return False
        if re.search(rf"{name}\s+(?:is\s+)?(?:low|0)\b.*\b(?:reset|set)\s+to\s+0\b", clause, re.I):
            return True
        return True if re.search(rf"{name}\s+(?:is\s+)?(?:high|1|asserted)\b", clause, re.I) else None

    rules = re.findall(r"[^.]*\bdone\w*\b[^.]*", text, re.I)
    predicates = [rule for rule in rules if re.search(r"\bis\s+equal\s+to\s+\d+\b", rule, re.I)]
    context = {qualifier(rule) for rule in rules if rule not in predicates
               and re.search(name, rule, re.I)}
    if None in context or len(context) > 1:
        return None
    default = next(iter(context), False)
    guards = {qualifier(rule) if re.search(name, rule, re.I) else default for rule in predicates}
    return next(iter(guards)) if len(guards) == 1 and None not in guards else None


def _parse_rdy_raise_count(text: str) -> Optional[int]:
    """The counter value at which the rdy flag is raised, e.g.
    'Once the counter (ctr) reaches 16, ... the ready signal (rdy) is set to 1'.
    Returns the integer, or None if the prose does not state it."""
    m = re.search(r"\b(?:reaches|equal\s+to|equals)\s+(\d+)\b[^.\n]*?"
                  r"\b(?:ready\s+signal|\brdy\b)\b[^.\n]*?"
                  r"\b(?:is\s+)?set\s+to\s+1\b", text, re.I)
    return int(m.group(1)) if m else None


def _parse_pipeline_stages(text: str) -> Optional[int]:
    """The stated pipeline depth (number of register levels / stages), e.g.
    'consists of two levels of registers' or 'N pipeline stages'. Returns the
    integer N when the prose states an explicit numeric/spelled count, else None.
    An indefinite quantifier ('several', 'multiple', 'some' registers/stages) is
    NOT a count -> None (the caller must honestly SKIP)."""
    # explicit digit forms: 'N pipeline stages', 'N levels of registers', etc.
    m = re.search(r"\b(\d+)\s+(?:pipeline\s+)?(?:stages?|levels?)\b"
                  r"(?:\s+of\s+registers?)?", text, re.I)
    if m:
        return int(m.group(1))
    # spelled-out forms: 'two levels of registers', 'three pipeline stages'.
    m = re.search(r"\b(" + "|".join(_WORD_NUM) +
                  r")\s+(?:pipeline\s+)?(?:stages?|levels?)\b"
                  r"(?:\s+of\s+registers?)?", text, re.I)
    if m:
        return _WORD_NUM[m.group(1).lower()]
    return None


# ----------------------------------------------------------------------------- #
#  STRUCTURED-SPEC EXTRACTION  (recognize)
# ----------------------------------------------------------------------------- #
def _declared_magnitude_signs(text: str) -> Optional[Dict[str, str]]:
    """Read literal sign assignments on stated magnitude-comparison branches.

    Absence keeps the existing sign-magnitude convention. A conflicting or
    unsupported explicit assignment declines instead of silently choosing it.
    This reads public operands and clauses, never a design identifier.
    """
    signs: Dict[str, str] = {}
    for left, right in (("a", "b"), ("b", "a")):
        clauses = re.findall(
            rf"\bif\s+`?{left}`?\s+(?:is\s+)?(?:greater|larger)\s+than\s+"
            rf"`?{right}`?\b[^.\n]*", text, re.I)
        for clause in clauses:
            if re.search(r"\b(?:not|never|unless|except)\b", clause, re.I):
                return None
            assignment = re.search(
                r"\b(?:MSB|sign(?:\s+bit)?)\b.*?\bset\s+to\s+([^\s,;.]+)",
                clause, re.I)
            if assignment is None:
                continue
            value = assignment.group(1).strip("`")
            if not re.fullmatch(r"[01]|1'[bB][01]", value):
                return None
            bit = value[-1]
            if left in signs and signs[left] != bit:
                return None
            signs[left] = bit
    return signs


def recognize(text: str) -> Optional[Dict]:
    """Parse the prose into a structured spec dict, or None to SKIP (§4.05).

    The returned dict always carries `op` (the shape tag the emitter switches on)
    plus exactly the fields that shape needs. None means: the prose does not pin
    this design down deterministically -> hand to AI, do not guess.
    """
    if _RE_FIXEDPOINT.search(text):
        rules = (
            r"\bfixed[- ]point\s+adder\b",
            r"\bQ\s+fractional\s+bits\s*;\s*N\s+total\s+bits\s+including\s+sign\b",
            r"\bUse\s+N[- ]bit\s+result\s+storage\b",
            r"\bWith\s+equal\s+signs\s+add\s+magnitudes\s+and\s+retain\s+the\s+common\s+sign\b",
            r"\bWith\s+different\s+signs\s+subtract\s+the\s+smaller\s+magnitude\s+from\s+the\s+larger\s+and\s+use\s+the\s+dominant\s+operand\s+sign\b",
            r"\bEqual\s+opposite\s+magnitudes\s+produce\s+zero\b",
        )
        if not all(re.search(rule, text, re.I) for rule in rules):
            return None
        if (not all(re.search(rf"(?m)^\s*{name}\s*\[\s*N\s*-\s*1\s*:\s*0\s*\]\s*:", text)
                    for name in ("a", "b", "c"))
                or re.search(r"\b(?:subtractor|saturat\w*|clamp\w*|two.s\s+complement)\b", text, re.I)):
            return None
        signs = _declared_magnitude_signs(text)
        if signs is None:
            return None
        return {"op": "fixed_add", "a": "a", "b": "b", "c": "c",
                "magnitude_signs": signs}

    ins, outs = _dia_parse_ports(text)
    if _is_sequential(ins):
        return _recognize_multiplier(text, ins, outs) if _RE_MULTIPLIER.search(text) else None

    # --- Float multiplier: rounding mode UNSTATED -> §4.05 SKIP -------------- #
    if _RE_FLOAT.search(text) and _RE_MULTIPLIER.search(text):
        if not re.search(r"round[- ]?to[- ]?nearest|round half|truncat|RNE|"
                         r"round toward", text, re.I):
            return {"op": "SKIP", "reason":
                    "IEEE-754 multiplier but the rounding mode is not stated in the "
                    "input. AI authoring is required."}
        return None

    # --- Divider --------------------------------------------------------------#
    if _RE_DIVIDER.search(text):
        # Combinational quotient+remainder divider: ports A, B -> result, odd.
        A = _find(("A", "a", "dividend"), ins)
        B = _find(("B", "b", "divisor"), ins)
        q = _find(("result", "quotient"), outs)
        rem = _find(("odd", "remainder", "rem"), outs)
        is_comb = bool(re.search(r"\bcombinational\b", text, re.I))
        has_clk = _find(("clk",), ins) is not None
        if is_comb and A and B and q and rem and not has_clk:
            return {"op": "div_comb", "A": A[0], "B": B[0], "Aw": A[1],
                    "Bw": B[1], "result": q[0], "rw": q[1], "odd": rem[0],
                    "ow": rem[1], "ins": ins, "outs": outs}
        if has_clk:
            return {"op": "SKIP", "reason":
                    "Sequential (radix-2/restoring) divider: the cycle protocol "
                    "and the signed result-packing convention are not fully pinned "
                    "by the input. AI authoring is required."}
        return None

    # --- Multiplier family ----------------------------------------------------#
    if _RE_MULTIPLIER.search(text):
        return _recognize_multiplier(text, ins, outs)

    # --- Comparator -----------------------------------------------------------#
    if _RE_COMPARATOR.search(text):
        A = _find(("A", "a"), ins)
        B = _find(("B", "b"), ins)
        gt = _find(("A_greater", "greater", "gt"), outs)
        eq = _find(("A_equal", "equal", "eq"), outs)
        lt = _find(("A_less", "less", "lt"), outs)
        if A and B and gt and eq and lt and A[1] == B[1]:
            return {"op": "cmp", "A": A[0], "B": B[0], "w": A[1],
                    "gt": gt[0], "eq": eq[0], "lt": lt[0],
                    "subtraction_architecture": bool(re.search(
                        r"subtraction\s+operation|borrow\s+occurs", text, re.I)),
                    "ins": ins, "outs": outs}
        return None

    # --- Subtractor (combinational, optional overflow/borrow) ----------------#
    if _RE_SUBTRACT.search(text):
        A = _find(("A", "a"), ins)
        B = _find(("B", "b"), ins)
        diff = _find(("result", "diff", "y", "S", "sub"), outs)
        if A and B and diff and A[1] == B[1] == diff[1]:
            ovf = _find(("overflow", "ovf"), outs)
            bor = _find(("borrow", "Bout", "bout"), outs)
            spec = {"op": "sub", "A": A[0], "B": B[0], "w": A[1],
                    "diff": diff[0], "ins": ins, "outs": outs}
            if ovf:
                spec["overflow"] = ovf[0]
            if bor:
                spec["borrow"] = bor[0]
            return spec
        return None

    # --- Adder family (the dominant arithmetic shape) -------------------------#
    if _RE_ADDER.search(text):
        return _recognize_adder(text, ins, outs)

    return None


def _recognize_adder(text: str, ins, outs) -> Optional[Dict]:
    A = _find(("a", "A", "adda"), ins)
    B = _find(("b", "B", "addb"), ins)
    if not (A and B and A[1] == B[1]):
        return None
    cin = _find(("cin", "Cin", "CIN", "carry_in", "c_in"), ins)

    # BCD adder: per-digit add + decimal correction.
    sum_ = _find(("sum", "Sum", "S", "y"), outs)
    cout = _find(("cout", "Cout", "Co", "C32", "carry_out", "c_out"), outs)
    if _RE_BCD.search(text):
        if A and B and cin and sum_ and cout and A[1] == B[1] == sum_[1]:
            return {"op": "adder_bcd", "A": A[0], "B": B[0], "cin": cin[0],
                    "w": A[1], "sum": sum_[0], "cout": cout[0],
                    "ins": ins, "outs": outs}
        return None

    if sum_ and cout and A[1] == sum_[1]:
        spec = {"op": "adder", "a": A[0], "b": B[0], "w": A[1],
                "sum": sum_[0], "cout": cout[0], "ins": ins, "outs": outs,
                "prompt_text": text}
        if cin:
            spec["cin"] = cin[0]
        return spec
    return None


def _recognize_multiplier(text: str, ins, outs) -> Optional[Dict]:
    # Operand pair + product width.
    a = _find(("A", "a", "ain", "mul_a", "multiplicand"), ins)
    b = _find(("B", "b", "bin", "mul_b", "multiplier"), ins)
    prod = _find(("product", "yout", "p", "mul_out", "result"), outs)
    if not (a and b):
        return None
    if not prod:
        # The bridge may have dropped the product port (two width tokens in its
        # description). Recover it from the explicit prose range.
        for cand in ("product", "yout", "p", "mul_out", "result"):
            w = _prose_port_width(text, cand)
            if w is not None:
                prod = (cand, w)
                outs = outs + [(cand, w)]
                break
    if not prod:
        return None
    clk = _find(("clk",), ins)
    signed = bool(re.search(r"\bsigned\b", text, re.I))

    # Combinational multiplier (no clock): product = A*B (width from ports).
    if not clk:
        return {"op": "mult_comb", "a": a[0], "b": b[0], "prod": prod[0],
                "aw": a[1], "bw": b[1], "pw": prod[1], "signed": signed,
                "shift_add": bool(re.search(
                    r"shift(?:ing)?[-\s]*(?:and|&)??[-\s]*add|shift[-\s]*and[-\s]*add",
                    text, re.I)),
                "ins": ins, "outs": outs}

    rst = _find(("rst", "reset", "rst_n"), ins)
    start = _find(("start",), ins)
    done = _find(("done",), outs)
    if (not (rst and start and done) or len(ins) != 5 or len(outs) != 2
            or any(port[1] != 1 for port in (clk, rst, start, done))
            or a[1] != b[1] or prod[1] != a[1] + b[1] or signed):
        return None
    bound = _parse_counter_bound(text)
    raise_at = _parse_done_raise_cycle(text)
    clear_at = _parse_done_clear_cycle(text)
    enabled = _completion_enable_qualification(text, start[0])
    if (None in (bound, raise_at, clear_at, enabled)
            or not (a[1] <= raise_at < clear_at < bound)):
        return None
    en = re.escape(start[0])
    if (re.search(rf"\bWhen\s+{en}\s+is\s+low\s*,\s*done_r\s+is\s+reset\s+to\s+0\b", text, re.I)
            and re.search(rf"\bdone_r\s+register\s+updates\s+only\s+when\s+{en}\s+is\s+high\b", text, re.I)):
        return {"op": "SKIP", "reason":
                "conflicting completion update rules: done_r resets when "
                f"{start[0]} is low but updates only when {start[0]} is high"}
    rules = (
        r"\bunsigned\s+sequential\s+shift[- ]and[- ]accumulate\s+multiplier\b",
        rf"\b{re.escape(rst[0])}\s*:\s*Active[- ]high\s+asynchronous\s+reset\b",
        rf"\bWhen\s+{en}\s+is\s+high\s+and\s+the\s+counter\s+register\s*\(i\)\s+is\s+less\s+than\s+{bound}\s*,\s*increment\s+i\s+on\s+each\s+rising\s+clock\s+edge\b",
        rf"\bwhen\s+{en}\s+is\s+low\s*,\s*reset\s+i\s+to\s+zero\b",
        rf"\bWhile\s+{en}\s+is\s+high\s*,\s*capture\s+{re.escape(a[0])}\s+and\s+{re.escape(b[0])}\s+and\s+clear\s+the\s+product\s+at\s+i\s*=\s*0\b",
        rf"\bconditionally\s+add\s+the\s+shifted\s+operand\s+for\s+each\s+of\s+the\s+next\s+{a[1]}\s+counts\b",
        rf"\bWhen\s+{en}\s+is\s+low\s*,\s*retain\s+the\s+product\b",
        r"\bReset\s+clears\s+the\s+counter\s*,\s*datapath\s+and\s+done_r\b",
        r"\bAt\s+other\s+enabled\s+counts\s*,\s*done_r\s+holds\s+its\s+value\b",
        (rf"\bWhen\s+{en}\s+is\s+low\s*,\s*done_r\s+is\s+reset\s+to\s+0\b" if enabled else
         rf"\bindependent\s+of\s+{en}\b"),
    )
    if not all(re.search(rule, text, re.I) for rule in rules):
        return None
    from _specrtl_common import reset_traits
    if reset_traits(text, rst[0]) != (True, True):
        return None
    return {"op": "mult_seq_done", "a": a[0], "b": b[0], "prod": prod[0],
            "aw": a[1], "bw": b[1], "pw": prod[1], "clk": clk[0],
            "rst": rst[0], "rst_active_high": True, "start": start[0],
            "done": done[0], "done_enabled": enabled, "bound": bound,
            "raise_at": raise_at, "clear_at": clear_at, "ins": ins, "outs": outs}


def _emit_adder(s, m):
    prompt = s.get("prompt_text", "")
    if re.search(r"bit[-\s]*level|full\s+adders?|small\s+bit[-\s]*width|"
                 r"carry[-\s]*lookahead|\bCLA\b", prompt, re.I):
        import arith_ext_synth as _arith_ext
        return _arith_ext.synth(prompt, s["ins"], s["outs"], m)
    h = _dia_header(m, s["ins"], s["outs"])
    rhs = f'{s["a"]} + {s["b"]}'
    if "cin" in s:
        rhs += f' + {s["cin"]}'
    return (f"{h}\n"
            f'    assign {{{s["cout"]}, {s["sum"]}}} = {rhs};\n'
            f"endmodule\n")


def _emit_adder_bcd(s, m):
    h = _dia_header(m, s["ins"], s["outs"])
    w = s["w"]
    return (f"{h}\n"
            f"    wire [{w}:0] raw = {s['A']} + {s['B']} + {s['cin']};\n"
            f"    wire correct = raw > 5'd9;\n"
            f"    wire [{w}:0] adj = correct ? raw + 4'd6 : raw;\n"
            f"    assign {s['sum']} = adj[{w-1}:0];\n"
            f"    assign {s['cout']} = correct;\n"
            f"endmodule\n")


def _emit_sub(s, m):
    h = _dia_header(m, s["ins"], s["outs"])
    w = s["w"]
    lines = [h, f"    assign {s['diff']} = {s['A']} - {s['B']};"]
    if "overflow" in s:
        # signed subtraction overflow: A,B sign bits and result sign bit.
        sb = w - 1
        lines.append(
            f"    wire [{w-1}:0] _r = {s['A']} - {s['B']};")
        lines.append(
            f"    assign {s['overflow']} = "
            f"({s['A']}[{sb}] & ~{s['B']}[{sb}] & ~_r[{sb}]) | "
            f"(~{s['A']}[{sb}] & {s['B']}[{sb}] & _r[{sb}]);")
    if "borrow" in s:
        lines.append(f"    assign {s['borrow']} = ({s['A']} < {s['B']});")
    lines.append("endmodule\n")
    return "\n".join(lines)


def _emit_cmp(s, m):
    h = _dia_header(m, s["ins"], s["outs"])
    if s.get("subtraction_architecture"):
        w = s["w"]
        return (f"{h}\n"
                f"    wire [{w}:0] subtraction = "
                f"{{1'b0,{s['A']}}} + {{1'b0,~{s['B']}}} + 1'b1;\n"
                f"    wire difference_is_zero = ~|subtraction[{w-1}:0];\n"
                f"    wire no_borrow = subtraction[{w}];\n"
                f"    assign {s['eq']} = difference_is_zero;\n"
                f"    assign {s['lt']} = ~no_borrow;\n"
                f"    assign {s['gt']} = no_borrow & ~difference_is_zero;\n"
                f"endmodule\n")
    return (f"{h}\n"
            f"    assign {s['gt']} = ({s['A']} > {s['B']});\n"
            f"    assign {s['eq']} = ({s['A']} == {s['B']});\n"
            f"    assign {s['lt']} = ({s['A']} < {s['B']});\n"
            f"endmodule\n")


def _emit_mult_comb(s, m):
    h = _dia_header(m, s["ins"], s["outs"])
    if s.get("shift_add"):
        # The architecture is explicit: emit the bit-wise algorithm instead of
        # asking synthesis to infer an opaque `*` operator.
        aw, bw, pw = s["aw"], s["bw"], s["pw"]
        return (f"{h}\n"
                f"    reg [{pw-1}:0] accumulator;\n"
                f"    reg [{pw-1}:0] shifted_multiplicand;\n"
                f"    integer bit_index;\n"
                f"    always @(*) begin\n"
                f"        accumulator = {pw}'d0;\n"
                f"        shifted_multiplicand = "
                f"{{{{{pw-aw}{{1'b0}}}}, {s['a']}}};\n"
                f"        for (bit_index = 0; bit_index < {bw}; "
                f"bit_index = bit_index + 1) begin\n"
                f"            if ({s['b']}[bit_index])\n"
                f"                accumulator = accumulator + "
                f"shifted_multiplicand;\n"
                f"            shifted_multiplicand = "
                f"shifted_multiplicand << 1;\n"
                f"        end\n"
                f"    end\n"
                f"    assign {s['prod']} = accumulator;\n"
                f"endmodule\n")
    if s["signed"]:
        return (f"{h}\n"
                f"    assign {s['prod']} = "
                f"$signed({s['a']}) * $signed({s['b']});\n"
                f"endmodule\n")
    return (f"{h}\n"
            f"    assign {s['prod']} = {s['a']} * {s['b']};\n"
            f"endmodule\n")


def _emit_div_comb(s, m):
    h = _dia_header(m, s["ins"], s["outs"])
    return (f"{h}\n"
            f"    assign {s['result']} = {s['A']} / {s['B']};\n"
            f"    assign {s['odd']} = {s['A']} % {s['B']};\n"
            f"endmodule\n")


def _emit_fixed_add(s, m):
    signs = s["magnitude_signs"]
    a_sign = f"1'b{signs['a']}" if "a" in signs else f"{s['a']}[N-1]"
    b_sign = f"1'b{signs['b']}" if "b" in signs else f"{s['b']}[N-1]"
    return (
        f"module {m} #(parameter Q, parameter N) (\n"
        f"    input [N-1:0] {s['a']},\n"
        f"    input [N-1:0] {s['b']},\n"
        f"    output [N-1:0] {s['c']}\n);\n"
        f"    reg [N-1:0] res;\n"
        f"    always @(*) begin\n"
        f"        if ({s['a']}[N-1] == {s['b']}[N-1]) begin\n"
        f"            res[N-2:0] = {s['a']}[N-2:0] + {s['b']}[N-2:0];\n"
        f"            res[N-1] = {s['a']}[N-1];\n"
        f"        end else if ({s['a']}[N-2:0] > {s['b']}[N-2:0]) begin\n"
        f"            res[N-2:0] = {s['a']}[N-2:0] - {s['b']}[N-2:0];\n"
        f"            res[N-1] = {a_sign};\n"
        f"        end else if ({s['b']}[N-2:0] > {s['a']}[N-2:0]) begin\n"
        f"            res[N-2:0] = {s['b']}[N-2:0] - {s['a']}[N-2:0];\n"
        f"            res[N-1] = {b_sign};\n"
        f"        end else res = 0;\n"
        f"    end\n"
        f"    assign {s['c']} = res;\n"
        f"endmodule\n")


def _emit_mult_seq_done(s, m):
    header = _dia_header(m, s["ins"], s["outs"])
    aw, bw, pw = s["aw"], s["bw"], s["pw"]
    cnt_w = max(1, s["bound"].bit_length())
    done = (f"            if (i == {s['raise_at']}) done_r <= 1'b1;\n"
            f"            else if (i == {s['clear_at']}) done_r <= 1'b0;\n")
    if s["done_enabled"]:
        done = (f"            if ({s['start']}) begin\n{done}"
                f"            end else done_r <= 1'b0;\n")
    return (
        f"{header}\n"
        f"    reg [{cnt_w-1}:0] i;\n"
        f"    reg done_r;\n"
        f"    reg [{aw-1}:0] areg;\n"
        f"    reg [{bw-1}:0] breg;\n"
        f"    reg [{pw-1}:0] product_r;\n"
        f"    always @(posedge {s['clk']} or posedge {s['rst']}) begin\n"
        f"        if ({s['rst']}) begin\n"
        f"            i <= 0; done_r <= 0; areg <= 0; breg <= 0; product_r <= 0;\n"
        f"        end else begin\n"
        f"            if ({s['start']}) begin\n"
        f"                if (i < {s['bound']}) i <= i + 1'b1;\n"
        f"                if (i == 0) begin\n"
        f"                    areg <= {s['a']}; breg <= {s['b']}; product_r <= 0;\n"
        f"                end else if (i <= {aw}) begin\n"
        f"                    if (areg[i-1]) product_r <= product_r + "
        f"({{{{{pw-bw}{{1'b0}}}}, breg}} << (i-1));\n"
        f"                end\n"
        f"            end else i <= 0;\n"
        f"{done}"
        f"        end\n"
        f"    end\n"
        f"    assign {s['prod']} = product_r;\n"
        f"    assign {s['done']} = done_r;\n"
        f"endmodule\n")


_EMITTERS = {
    "adder": _emit_adder,
    "adder_bcd": _emit_adder_bcd,
    "sub": _emit_sub,
    "cmp": _emit_cmp,
    "mult_comb": _emit_mult_comb,
    "div_comb": _emit_div_comb,
    "fixed_add": _emit_fixed_add,
    "mult_seq_done": _emit_mult_seq_done,
}

def _dia_emit(spec: dict, module: str) -> str:
    return _EMITTERS[spec["op"]](spec, module)


def _dialect_synth(text: str, top: str) -> Optional[str]:
    spec = recognize(text)
    if not spec or spec.get("op") not in _EMITTERS:
        return None
    if spec.get("_latency_unparsed"):
        return None  # stated latency/stage count absent -> honest §4.05 SKIP
    return _dia_emit(spec, top)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True, help="path to the spec prompt .txt")
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not an unambiguously-specified integer-arithmetic datapath",
              file=sys.stderr)
        sys.exit(1)
    print(rtl)
