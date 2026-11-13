#!/usr/bin/env python3
"""Shift and rotate logic from explicit code maps, clock events and control priority."""
from __future__ import annotations

import os
import re
import sys


def _parse_ports(prompt):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import port_parser
    return port_parser.parse_ports(prompt)


def _find(ins, *names):
    """First input port whose lower-cased name is one of `names`; (name,width) | None."""
    low = {n.lower(): (n, w) for n, w in ins}
    for nm in names:
        if nm in low:
            return low[nm]
    return None


def _decl(port_kind, name, width):
    if width == 1:
        return f"{port_kind} {name}"
    return f"{port_kind} [{width-1}:0] {name}"


def _is_shift_family(text: str) -> bool:
    # gate on STRUCTURE words, never on a module name.
    return bool(re.search(
        r"shift\s*register|rotat(?:e|or)|barrel\s*shift|"
        r"shift(?:s|ed|ing)?\s+(?:left|right)|(?:left|right)[\s/-]*(?:shift|rotat)",
        text, re.I))


def _try_barrel(text, ins, outs, top):
    sel = _find(ins, "amount", "mode", "sel", "select")
    if not sel:
        return None
    sel_name, sel_w = sel
    if sel_w < 1:
        return None
    clk = _find(ins, "clk", "clock")
    if not clk:
        return None
    q = outs[0]
    q_name, w = q
    data = _find(ins, "data", "d", "din", "load_data")
    load = _find(ins, "load", "ld")
    ena = _find(ins, "ena", "enable", "en")
    if not (data and load and ena and data[1] == w and w >= 2):
        return None
    # must be a SHIFTER (not a rotator) and arithmetic-vs-logical must be explicit.
    if re.search(r"rotat", text, re.I):
        return None
    arith = bool(re.search(r"arithmetic\s+(?:right\s+)?shift|arithmetic\s+shift", text, re.I))
    logical = bool(re.search(r"logical\s+(?:right\s+)?shift|logical\s+shift", text, re.I))
    has_right = bool(re.search(r"shift\s+right|right\s+shift", text, re.I))
    # right shift present but neither arithmetic nor logical stated -> ambiguous fill
    if has_right and not (arith or logical):
        return None
    # parse the per-code map: "(a) 2'b00: shift left by 1 bit." etc.
    codes = {}
    for m in re.finditer(
        r"(?:\d+\s*'\s*[bB])?([01]{1,8})\s*[:\)]?\s*"
        r"(?:[-–]\s*)?shift(?:s)?\s+(left|right)\s+by\s+(\d+)\s*bit",
        text, re.I):
        bits, direction, amt = m.group(1), m.group(2).lower(), int(m.group(3))
        if len(bits) != sel_w:
            continue
        key = int(bits, 2)
        codes[key] = (direction, amt)
    if len(codes) != (1 << sel_w):           # every code must be disclosed
        return None
    if any(amt < 1 or amt >= w for _, amt in codes.values()):
        return None
    # build the case body. arithmetic only matters for a right shift fill.
    body = []
    for key in range(1 << sel_w):
        direction, amt = codes[key]
        bb = format(key, f"0{sel_w}b")
        if direction == "left":
            expr = f"{{{q_name}[{w-1-amt}:0], {amt}'b0}}"
        else:  # right
            if arith:
                expr = f"{{{{{amt}{{{q_name}[{w-1}]}}}}, {q_name}[{w-1}:{amt}]}}"
            else:
                expr = f"{{{amt}'b0, {q_name}[{w-1}:{amt}]}}"
        body.append(f"            {sel_w}'b{bb}: {q_name} <= {expr};")
    lines = [
        "// program-SOLVED barrel shifter (arithmetic/logical, amount-coded); deterministic, no AI.",
        f"module {top}(",
        "    " + ",\n    ".join([
            _decl("input", clk[0], 1), _decl("input", load[0], 1),
            _decl("input", ena[0], 1), _decl("input", sel_name, sel_w),
            _decl("input", data[0], w), _decl("output reg", q_name, w)]),
        ");",
        f"    always @(posedge {clk[0]}) begin",
        f"        if ({load[0]})",
        f"            {q_name} <= {data[0]};",
        f"        else if ({ena[0]}) begin",
        f"            case ({sel_name})",
    ]
    lines += body
    lines += [
        f"                default: {q_name} <= {{{w}{{1'bx}}}};",
        "            endcase",
        "        end",
        "    end",
        "endmodule",
        "",
    ]
    return "\n".join(lines)


def _try_rotator(text, ins, outs, top):
    if not re.search(r"rotat(?:e|or|ing)", text, re.I):
        return None
    clk = _find(ins, "clk", "clock")
    if not clk:
        return None
    q_name, w = outs[0]
    if w < 2:
        return None
    data = _find(ins, "data", "d", "din", "load_data")
    load = _find(ins, "load", "ld")
    ena = _find(ins, "ena", "enable", "en")
    if not (data and load and ena and data[1] == w):
        return None
    # the rotator's enable is the 2-bit direction selector.
    if ena[1] != 2:
        return None
    # must explicitly state which code rotates which direction, AND that the
    # remaining codes DO NOT rotate. We require all four 2-bit codes accounted for.
    # find "<code> rotates right"/"rotates left"/"do not rotate".
    right_codes, left_codes, none_codes = set(), set(), set()
    for m in re.finditer(
        r"(?:\d+\s*'\s*[bhBH])?([01]{2})\b[^.\n]{0,60}?rotat\w*\s+(right|left)",
        text, re.I):
        code = int(m.group(1), 2)
        (right_codes if m.group(2).lower() == "right" else left_codes).add(code)
    for m in re.finditer(
        r"((?:\d+\s*'\s*[bhBH])?[01]{2})\s+and\s+((?:\d+\s*'\s*[bhBH])?[01]{2})"
        r"[^.\n]{0,40}?(?:do\s+not\s+rotate|no\s+rotat)",
        text, re.I):
        for g in (m.group(1), m.group(2)):
            none_codes.add(int(re.sub(r".*[bhBH]", "", g) or g, 2)
                           if re.search(r"[bhBH]", g) else int(g, 2))
    # also a single-code "X do not rotate"
    for m in re.finditer(
        r"(?:\d+\s*'\s*[bhBH])?([01]{2})\b[^.\n]{0,40}?(?:do\s+not\s+rotate|no\s+rotat)",
        text, re.I):
        none_codes.add(int(m.group(1), 2))
    if len(right_codes) != 1 or len(left_codes) != 1:
        return None
    rc, lc = next(iter(right_codes)), next(iter(left_codes))
    if rc == lc:
        return None
    accounted = right_codes | left_codes | none_codes
    if accounted != {0, 1, 2, 3}:
        return None
    # rotate right = LSB wraps to MSB: {q[0], q[w-1:1]}
    # rotate left  = MSB wraps to LSB: {q[w-2:0], q[w-1]}
    lines = [
        "// program-SOLVED left/right rotator (wrap-around); deterministic, no AI.",
        f"module {top}(",
        "    " + ",\n    ".join([
            _decl("input", clk[0], 1), _decl("input", load[0], 1),
            _decl("input", ena[0], 2), _decl("input", data[0], w),
            _decl("output reg", q_name, w)]),
        ");",
        f"    always @(posedge {clk[0]}) begin",
        f"        if ({load[0]})",
        f"            {q_name} <= {data[0]};",
        f"        else if ({ena[0]} == 2'd{rc})",
        f"            {q_name} <= {{{q_name}[0], {q_name}[{w-1}:1]}};",
        f"        else if ({ena[0]} == 2'd{lc})",
        f"            {q_name} <= {{{q_name}[{w-2}:0], {q_name}[{w-1}]}};",
        "    end",
        "endmodule",
        "",
    ]
    return "\n".join(lines)


def _try_load_shift(text, ins, outs, top):
    from _specrtl_common import _detect_reset
    clk = _find(ins, "clk", "clock")
    if not clk:
        return None
    q_name, w = outs[0]
    if w < 2:
        return None
    data = _find(ins, "data", "d", "din", "load_data")
    load = _find(ins, "load", "ld")
    ena = _find(ins, "ena", "enable", "en")
    if not (data and load and ena and data[1] == w):
        return None
    if ena[1] != 1:                          # the rotator/barrel shapes own multi-bit ena
        return None
    if re.search(r"rotat", text, re.I):
        return None
    # direction must be stated.
    is_right = bool(re.search(r"right[\s/-]*shift|shift\s+right|shift\s+register\s*\(right", text, re.I))
    is_left = bool(re.search(r"left[\s/-]*shift|shift\s+left", text, re.I))
    if is_right == is_left:                  # neither or both -> ambiguous direction
        return None
    if not re.search(r"becomes?\s+zero|shifts?\s+in\s+(?:a\s+)?zero|fill\w*\s+with\s+zero|"
                     r"zero\s+is\s+shifted\s+in", text, re.I):
        return None
    # an arithmetic right shift fills with the sign bit, NOT zero -> different shape.
    if re.search(r"arithmetic\s+(?:right\s+)?shift", text, re.I):
        return None
    # reset: async positive-edge areset that clears to zero, stated.
    areset = _find(ins, "areset", "arst", "areset_n")
    rst = _find(ins, "reset", "rst", "resetn")
    reset_port = areset or rst
    if not reset_port:
        return None
    async_reset = bool(re.search(r"asynchronous", text, re.I)) and areset is not None
    if not async_reset or _detect_reset(text)[:2] != ("asynchronous", "active-high"):
        # only the async-areset variant is handled deterministically here; the
        # synchronous plain-shift variant is handled by _try_plain_shift.
        return None
    if not re.search(r"reset\w*\s+(?:shift\s+register\s+)?to\s+zero|resets?\s+.*\s+to\s+zero",
                     text, re.I):
        return None
    # PRIORITY: load must be explicitly higher than ena.
    if not re.search(r"load\s+(?:input\s+)?has\s+higher\s+priority|"
                     r"load\s+(?:has|takes)\s+priority|load\s+.*\s+priority", text, re.I):
        return None
    if is_right:
        shift_expr = f"{{1'b0, {q_name}[{w-1}:1]}}"
    else:
        shift_expr = f"{{{q_name}[{w-2}:0], 1'b0}}"
    lines = [
        "// program-SOLVED load/shift register (areset, load>ena, zero-fill); deterministic, no AI.",
        f"module {top}(",
        "    " + ",\n    ".join([
            _decl("input", clk[0], 1), _decl("input", reset_port[0], 1),
            _decl("input", load[0], 1), _decl("input", ena[0], 1),
            _decl("input", data[0], w), _decl("output reg", q_name, w)]),
        ");",
        f"    always @(posedge {clk[0]} or posedge {reset_port[0]}) begin",
        f"        if ({reset_port[0]})",
        f"            {q_name} <= 0;",
        f"        else if ({load[0]})",
        f"            {q_name} <= {data[0]};",
        f"        else if ({ena[0]})",
        f"            {q_name} <= {shift_expr};",
        "    end",
        "endmodule",
        "",
    ]
    return "\n".join(lines)






def synth(prompt_text: str, top: str = "TopModule"):
    if not _is_shift_family(prompt_text):
        return None
    ins, outs = _parse_ports(prompt_text)
    from _reset_input_semantics import event_declarations
    # dialect, which port_parser cannot read without the bridge), fall straight
    # through to the dialect.
    if ins and outs and len(outs) == 1:
        clk = _find(ins, "clk", "clock")
        if not clk or {e["edge"] for e in event_declarations(prompt_text, clock_name=clk[0]) if e["name"] == clk[0]} != {"posedge"}:
            return None
        if not re.search(r"load\s+(?:input\s+)?(?:has\s+higher|takes)\s+priority", prompt_text, re.I):
            return None
        controls = [_find(ins, "load", "ld"), _find(ins, "ena", "enable", "en")]
        if any(port and not re.search(rf"\b{re.escape(port[0])}\s+is\s+active[- ]high\b", prompt_text, re.I)
               for port in controls):
            return None
        for fn in (_try_barrel, _try_rotator, _try_load_shift):
            try:
                rtl = fn(prompt_text, ins, outs, top)
            except Exception:
                rtl = None
            if rtl:
                return rtl
    # in the structured "Module name:/Input ports:" prose. parse-or-SKIP.
    return None


# =========================================================================== #
#
#  (width, direction, shift-in value, clocking) is PARSED from prose; ANY unstated
#  barrel_shifter's prose does NOT state shift LEFT vs RIGHT, so it honestly SKIPs
#  (a guessed direction is a coin-flip cheat). Ports read via the prose bridge.
# =========================================================================== #




# --- right shifter: N-bit serial-in right shift, new bit into MSB ---------- #


# --- barrel shifter: direction NOT stated in prose -> honest SKIP ---------- #








if __name__ == "__main__":
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not an unambiguously-stated shift/rotate/barrel register", file=sys.stderr)
        sys.exit(1)
    print(rtl)
