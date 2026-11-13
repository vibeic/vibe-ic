#!/usr/bin/env python3
"""Single-output constants and equality relations stated by the input."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from port_parser import parse_ports  # noqa: E402  shared bullet/header port reader


# --------------------------------------------------------------------------- #
# Shared §4.05 disqualifiers — if the prompt smells of anything beyond a tiny
# pure-combinational stateless circuit, NONE of the residual sub-shapes apply.
# (Sequential / structural / arithmetic prompts are owned by other families or
# are genuine AI floor; we must never mis-fire onto them.)
# --------------------------------------------------------------------------- #
_SEQ_OR_STRUCT_RE = re.compile(
    r"\b(clk|clock|posedge|negedge|always\s*@|reset|register|flip[- ]?flop|"
    r"latch|state\b|next[- ]?state|sequence|counter|shift|sub[- ]?module|"
    r"submodule|instantiate|memory|ram\b|rom\b|fsm)\b",
    re.I,
)


def _disqualified(text: str) -> bool:
    """True if the prompt references sequential / structural / hierarchical
    behaviour that none of the residual combinational sub-shapes may touch."""
    return bool(_SEQ_OR_STRUCT_RE.search(text))


def _emit(top: str, port_decls: List[str], body_lines: List[str]) -> str:
    ports = ",\n  ".join(port_decls)
    body = "\n".join("  " + b for b in body_lines)
    return (
        f"module {top} (\n  {ports}\n);\n\n"
        f"{body}\n\n"
        f"endmodule\n"
    )


def _decl(direction: str, name: str, width: int) -> str:
    rng = "" if width <= 1 else f"[{width - 1}:0] "
    return f"{direction} {rng}{name}"


# --------------------------------------------------------------------------- #
# (1) constant_output
# --------------------------------------------------------------------------- #
# Prose forms that fully determine a constant 0 or 1 on the single output:
#   "always drive 0 (or logic low)"   "always outputs a LOW"
#   "always drive 1 (or logic high)"  "always output a HIGH"
_CONST_LOW_RE = re.compile(
    r"always\s+(?:out\w*|drive[s]?)\b[^.\n]*\b(?:low|logic\s*low|0\b|a\s+0\b)",
    re.I,
)
_CONST_HIGH_RE = re.compile(
    r"always\s+(?:out\w*|drive[s]?)\b[^.\n]*\b(?:high|logic\s*high|1\b|a\s+1\b)",
    re.I,
)


def _synth_constant_output(text: str, top: str) -> Optional[str]:
    if _disqualified(text):
        return None
    ins, outs = parse_ports(text)
    # exactly one 1-bit output, NO inputs — a constant has no functional input.
    if ins or len(outs) != 1:
        return None
    oname, owidth = outs[0]
    if owidth != 1:
        return None
    low = bool(_CONST_LOW_RE.search(text))
    high = bool(_CONST_HIGH_RE.search(text))
    # exactly one of {low, high} — never both (ambiguous), never neither.
    if low == high:
        return None
    val = "1'b0" if low else "1'b1"
    return _emit(top,
                 [_decl("output", oname, 1)],
                 [f"assign {oname} = {val};"])


def _synth_equality_comparator(text: str, top: str) -> Optional[str]:
    if _disqualified(text):
        return None
    ins, outs = parse_ports(text)
    if len(ins) != 2 or len(outs) != 1 or outs[0][1] != 1:
        return None
    (left, width), (right, other_width) = ins
    if width != other_width:
        return None
    output = outs[0][0]
    relation = rf"(?:{re.escape(left)}\s*(?:==|=|equals?)\s*{re.escape(right)}|{re.escape(right)}\s*(?:==|=|equals?)\s*{re.escape(left)})"
    if not re.search(
        rf"\b{re.escape(output)}\s+(?:should\s+be|is)\s+1\s+(?:if|when)\s+{relation}"
        rf"\s*,?\s*otherwise\s+(?:{re.escape(output)}\s+)?(?:should\s+be|is)\s+0\b",
        text, re.I,
    ):
        return None
    return _emit(top, [_decl("input", left, width), _decl("input", right, width),
                       _decl("output", output, 1)],
                 [f"assign {output} = ({left} == {right});"])



# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
_SUBSHAPES = (
    _synth_constant_output,
    _synth_equality_comparator,
)


def synth(prompt_text: str, top: str = "TopModule") -> Optional[str]:
    """Return synthesizable RTL for the first residual sub-shape that fires,
    or None (SKIP) if the prompt is ambiguous / out of the deterministic subset.

    At most one sub-shape can fire because their interface signatures are
    mutually exclusive (constant=no-inputs; equation=needs a stated equation;
    comparator=exactly-2-equal-width-inputs+equality-prose). Dispatch order is
    therefore irrelevant to correctness; it is fixed for determinism."""
    if not prompt_text or not prompt_text.strip():
        return None
    for fn in _SUBSHAPES:
        try:
            rtl = fn(prompt_text, top)
        except Exception:
            rtl = None
        if rtl:
            return rtl
    return None


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("prompt", help="path to a spec / prompt text file")
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args(argv)
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("// SKIP — no residual-combinational sub-shape matched")
        return 1
    sys.stdout.write(rtl)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
