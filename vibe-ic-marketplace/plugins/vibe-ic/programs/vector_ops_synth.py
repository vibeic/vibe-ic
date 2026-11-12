#!/usr/bin/env python3
"""Emit input-specified vector reverse and extension structures, or return None."""
from __future__ import annotations

import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import port_parser as _pp  # noqa: E402  reuse the SHARED interface reader


# control ports that mean "this is not a pure combinational wiring op" -> SKIP.
_CONTROL = ("clk", "clock", "rst", "reset", "rstn", "rst_n", "areset", "aresetn",
            "en", "enable", "load", "valid", "ready", "clr", "clear", "set")


def _has_control(ins) -> bool:
    return any(n.lower() in _CONTROL for n, _ in ins)


# --------------------------------------------------------------------------- #
# emit helper                                                                 #
# --------------------------------------------------------------------------- #
def _decl(name: str, w: int, direction: str) -> str:
    if w == 1:
        return f"    {direction} {name}"
    return f"    {direction} [{w-1}:0] {name}"


def _module(top: str, ports, body_lines, note) -> str:
    lines = [f"// program-SOLVED vector op ({note}); deterministic wiring.",
             f"module {top} ("]
    lines.append(",\n".join(ports))
    lines.append(");")
    lines.extend(body_lines)
    lines.append("endmodule")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# FORM 1/2: reverse                                                           #
# --------------------------------------------------------------------------- #
def _try_reverse(t: str, ins, outs, top):
    low = t.lower()
    byte_rev = bool(re.search(r"\breverse[s]?\b.{0,40}\bbyte\s*order\b", low) or
                    re.search(r"\bbyte\s*order\b.{0,20}\breverse", low) or
                    re.search(r"\breverse[s]?\b.{0,20}\border\s+of\s+(?:the\s+)?bytes\b", low))
    bit_rev = bool(re.search(r"\breverse[s]?\b.{0,40}\bbit\s+order", low) or
                   re.search(r"\breverse[s]?\b.{0,40}\bbit\s+ordering", low) or
                   re.search(r"\breverse[s]?\b.{0,40}\border(?:ing)?\s+of\s+(?:the\s+)?bits\b",
                             low))
    if not (byte_rev or bit_rev):
        return None
    if byte_rev and bit_rev:
        return None                              # conflicting granularity -> SKIP
    # exactly one input vector, one output vector, equal width.
    in_v = [(n, w) for n, w in ins if w > 1]
    out_v = [(n, w) for n, w in outs if w > 1]
    if len(ins) != 1 or len(outs) != 1 or len(in_v) != 1 or len(out_v) != 1:
        return None
    iname, iw = in_v[0]
    oname, ow = out_v[0]
    if iw != ow or iw < 2:
        return None

    ports = [_decl(iname, iw, "input"), _decl(oname, ow, "output")]
    if byte_rev:
        if iw % 8 != 0:
            return None                          # byte granularity needs whole bytes
        nbytes = iw // 8
        # reverse byte order: byte 0 (in[7:0]) becomes the MSB byte of the output.
        parts = [f"{iname}[{b*8+7}:{b*8}]" for b in range(nbytes)]
        body = [f"    assign {oname} = {{{', '.join(parts)}}};"]
        return _module(top, ports, body, "byte reverse")
    # bit reverse: out[i] = in[W-1-i]. Emit the generic for-loop form (works for
    body = [f"    integer i;",
            f"    always @(*)",
            f"        for (i = 0; i < {iw}; i = i + 1)",
            f"            {oname}[i] = {iname}[{iw-1} - i];"]
    ports[-1] = _decl(oname, ow, "output reg")
    return _module(top, ports, body, "bit reverse")


# --------------------------------------------------------------------------- #
# FORM 3: sign / zero extend                                                  #
# --------------------------------------------------------------------------- #
def _try_extend(t: str, ins, outs, top):
    low = t.lower()
    sign = bool(re.search(r"\bsign[-\s]?extend", low))
    zero = bool(re.search(r"\bzero[-\s]?extend", low))
    if not (sign or zero):
        return None
    if sign and zero:
        return None                              # ambiguous which kind -> SKIP
    in_v = [(n, w) for n, w in ins if w >= 1]
    out_v = [(n, w) for n, w in outs if w > 1]
    if len(ins) != 1 or len(outs) != 1 or len(out_v) != 1:
        return None
    iname, iw = ins[0]
    oname, ow = outs[0]
    if ow <= iw or iw < 1:
        return None                              # extension must widen
    pad = ow - iw
    ports = [_decl(iname, iw, "input"), _decl(oname, ow, "output")]
    if sign:
        body = [f"    assign {oname} = {{ {{{pad}{{{iname}[{iw-1}]}}}}, {iname} }};"]
        return _module(top, ports, body, "sign-extend")
    body = [f"    assign {oname} = {{ {{{pad}{{1'b0}}}}, {iname} }};"]
    return _module(top, ports, body, "zero-extend")


# --------------------------------------------------------------------------- #
# FORM 4: split one input into upper / lower halves (named)                   #
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# FORM 5: passthrough vector + position-mapped 1-bit outputs                  #
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# FORM 6: concat N equal-width inputs (+ trailing const) -> split M outputs    #
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# the solver                                                                  #
# --------------------------------------------------------------------------- #
def synth(prompt_text: str, top: str = "TopModule"):
    ins, outs = _pp.parse_ports(prompt_text)
    if not ins or not outs:
        return None
    if _has_control(ins):
        return None                              # pure combinational wiring only

    t = prompt_text
    # ordered, mutually-exclusive attempts; each is conservative and SKIP-safe.
    for fn in (_try_reverse, _try_extend):
        try:
            r = fn(t, ins, outs, top)
        except Exception:
            r = None
        if r:
            return r
    return None


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not an unambiguously-specified vector manipulation",
              file=sys.stderr)
        sys.exit(1)
    print(rtl)
