#!/usr/bin/env python3
"""clock_divider_phase_form_check.py — inspect a two-edge clock-divider form.

The legacy structural detector flags a clock-named output formed by OR-ing
multiple low-initialized self-toggling registers. It does not read the design
specification. Period and duty alone do not determine reset-relative phase,
so the detected form does not establish a violation of an unstated phase
contract. Check the required waveform against explicit input timing clauses.

A single toggle, a non-clock name, a high-initialized operand or an output
without the supported OR structure is outside this detector's pattern.
CLI: <rtl.v> [--strict] [--json OUT]; structural information only, exit 0.
The legacy strict option does not turn a structural pattern into a phase verdict."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    src = re.sub(r"//[^\n]*", " ", src)
    return src


# a divided-CLOCK output name. MUST carry a clock root (`clk`/`clock`) AND a
# divide/output token (`div`/`out`) — so a NON-clock signal merely named with a
# bare `div` substring (dividend / division / divmod_done / bank_a_div) is NOT
# matched. The earlier loose `\w*div\w*` arm false-fired on such non-clock names
# (Step-2.7 §4.05 reproduced: a `bank_a_div | bank_b_en` status OR was blocked).
_DIVOUT_RE = re.compile(r"\b(?=\w*(?:clk|clock))\w*(?:div|out)\w*\b", re.I)
_SELFTOGGLE_RE = re.compile(r"\b(\w+)\s*<=\s*[~!]\s*\1\b")


def _resets_high(src: str, reg: str) -> bool:
    """Return whether the register is assigned constant one anywhere in the text.
    This syntactic predicate does not distinguish a reset arm from another write
    and cannot determine the phase required by the design input."""
    return bool(re.search(
        rf"\b{re.escape(reg)}\s*<=\s*(?:1\s*'\s*[bdh]?\s*1|1)\s*;", src))


def _or_operands(rhs: str) -> list[str]:
    """Return the identifier OR-operands of an RHS like `a | b | c` (no other ops)."""
    rhs = rhs.strip().rstrip(";").strip()
    if "|" not in rhs:
        return []
    parts = [p.strip() for p in rhs.split("|")]
    ids = []
    for p in parts:
        m = re.fullmatch(r"\(?\s*([A-Za-z_]\w*)\s*\)?", p)
        if not m:
            return []  # a non-trivial operand → not the clean two-edge-OR idiom
        ids.append(m.group(1))
    return ids


def analyze(rtl: str) -> dict:
    src = strip_comments(rtl)
    self_toggled = set(_SELFTOGGLE_RE.findall(src))

    # find divided-clock outputs assigned as an OR of >=2 identifiers
    findings = []
    # continuous: assign <out> = a | b ...;
    for m in re.finditer(r"\bassign\s+(\w+)\s*=\s*([^;]+);", src):
        out, rhs = m.group(1), m.group(2)
        ops = _or_operands(rhs)
        if len(ops) >= 2 and (_DIVOUT_RE.search(out) or any(_DIVOUT_RE.search(o) for o in ops)):
            risky = sorted(set(ops) & self_toggled)
            # The genuine two-edge-OR trap has >=2 self-toggling intermediates
            # (one per clock edge), each reset LOW. Require BOTH:
            #  - len(risky) >= 2 : excludes a plain even divider written in the
            #    degenerate OR form (one self-toggle + one constant operand),
            #    which is phase-CORRECT (Step-2.7 §4.05 reproduced it firing);
            #  - no risky reg reset HIGH : a reset-HIGH self-toggle is plausibly
            #    phase-correct, so don't block it (errs to safe false-SKIP).
            if len(risky) >= 2 and not any(_resets_high(src, r) for r in risky):
                findings.append({"output": out, "or_operands": ops, "self_toggled": risky})
    # procedural: <out> <= a | b ...;  (registered OR of two intermediates)
    for m in re.finditer(r"\b(\w+)\s*<=\s*([^;]+);", src):
        out, rhs = m.group(1), m.group(2)
        ops = _or_operands(rhs)
        if len(ops) >= 2 and (_DIVOUT_RE.search(out) or any(_DIVOUT_RE.search(o) for o in ops)):
            risky = sorted(set(ops) & self_toggled)
            # The genuine two-edge-OR trap has >=2 self-toggling intermediates
            # (one per clock edge), each reset LOW. Require BOTH:
            #  - len(risky) >= 2 : excludes a plain even divider written in the
            #    degenerate OR form (one self-toggle + one constant operand),
            #    which is phase-CORRECT (Step-2.7 §4.05 reproduced it firing);
            #  - no risky reg reset HIGH : a reset-HIGH self-toggle is plausibly
            #    phase-correct, so don't block it (errs to safe false-SKIP).
            if len(risky) >= 2 and not any(_resets_high(src, r) for r in risky):
                findings.append({"output": out, "or_operands": ops, "self_toggled": risky})

    return {"self_toggled_regs": sorted(self_toggled), "findings": findings,
            "structural_match": bool(findings)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("rtl", type=Path)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args(argv)
    if not a.rtl.is_file():
        print(f"ERROR: no such file {a.rtl}", file=sys.stderr)
        return 2
    res = analyze(a.rtl.read_text(errors="replace"))
    if a.json:
        a.json.write_text(json.dumps(res, indent=1))
    if res["structural_match"]:
        print("INFO: two-edge OR self-toggle structure observed; phase is not "
              "determined without the design input's timing contract.")
    else:
        print("INFO: no supported two-edge OR self-toggle structure observed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
