#!/usr/bin/env python3
"""Emit input-specified counter and reduction structures, or return None."""
from __future__ import annotations

import math
import os
import re
import sys


def _parse_ports(prompt):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import port_parser  # bullet form OR Verilog module header (v2/human twins)
    return port_parser.parse_ports(prompt)


def _emit(top, ports_decl, body):
    return (
        f"module {top} (\n"
        + ",\n".join("  " + p for p in ports_decl)
        + "\n);\n\n"
        + body
        + "\nendmodule\n"
    )


# ---------------------------------------------------------------------------
# (a) population count
# ---------------------------------------------------------------------------
def _unparsed_output_constraint(prompt, inputs, output):
    # Operation names define the reduction; additional conditional assignments do not.
    for modifier in re.finditer(r"\b(?:saturat\w*|modulo|truncat\w*|clipp?\w*|round\w*|offset|plus|minus)\b", prompt, re.I):
        if not re.search(r"\b(?:no|without|neither|nor)\s+(?:any\s+)?$", prompt[:modifier.start()], re.I):
            return True
    names = r"\b(?:" + "|".join(re.escape(n) for n in inputs + [output]) + r"|output|result)\b"
    for clause in re.findall(r"\b(?:if|when|whenever|unless|except)\b[^.!?\n]*", prompt, re.I):
        if re.search(names, clause, re.I):
            return True
    return bool(re.search(rf"\b{re.escape(output)}\s*=|\balways\s+(?:all\s+)?(?:ones|zeros|zero|one|[01])\b|"
                          r"\b(?:invert|complement|negate)\b|\b(?:output|result)\s+(?:must|shall)\s+be\s+(?:zero|one|[01])\b",
                          prompt, re.I))


def _try_popcount(prompt, ins, outs, top):
    # STATED structure: a "population count" / "number of 1s" circuit.
    if not re.search(
        r"population\s+count|number\s+of\s+['\"`]?1['\"`]?s|count(?:s|ing)?\s+"
        r"the\s+number\s+of\s+(?:set\s+)?(?:bits|ones)",
        prompt, re.I,
    ):
        return None
    # exactly one input bus and exactly one output -> unambiguous mapping.
    if len(ins) != 1 or len(outs) != 1:
        return None
    in_name, in_w = ins[0]
    out_name, out_w = outs[0]
    if in_w < 1 or out_w < 1:
        return None
    if _unparsed_output_constraint(prompt, [in_name], out_name):
        return None
    # output must be able to hold 0..N (N = in_w). Required width = bits to hold N.
    need = max(1, math.ceil(math.log2(in_w + 1)))
    if out_w < need:
        return None  # stated width can't represent the max count -> SKIP (don't guess)
    in_decl = f"input [{in_w-1}:0] {in_name}" if in_w > 1 else f"input {in_name}"
    out_decl = (
        f"output reg [{out_w-1}:0] {out_name}" if out_w > 1
        else f"output reg {out_name}"
    )
    if in_w == 1:
        body = f"  always @(*) {out_name} = {in_name};\n"
    else:
        body = (
            "  integer i;\n"
            "  always @(*) begin\n"
            f"    {out_name} = 0;\n"
            f"    for (i = 0; i < {in_w}; i = i + 1)\n"
            f"      {out_name} = {out_name} + {in_name}[i];\n"
            "  end\n"
        )
    return _emit(top, [in_decl, out_decl], body)


# ---------------------------------------------------------------------------
# (b) parity / reduction XOR
# ---------------------------------------------------------------------------
def _try_parity(prompt, ins, outs, top):
    if not re.search(r"parity|reduction|XN?OR\s+of\s+all|exclusive[- ]or\s+of\s+all",
                     prompt, re.I):
        return None
    # exactly one input bus, exactly one 1-bit output.
    if len(ins) != 1 or len(outs) != 1:
        return None
    in_name, in_w = ins[0]
    out_name, out_w = outs[0]
    if out_w != 1 or in_w < 1:
        return None
    operators = set()
    for match in re.finditer(r"\b(XOR|XNOR)\s+of\s+all\b", prompt, re.I):
        operators.add("^" if match[1].upper() == "XOR" else "~^")
    for sense in re.findall(r"\b(even|odd)\s+parity\s+bit\b", prompt, re.I):
        operators.add("^" if sense.lower() == "even" else "~^")
    detector = re.search(r"\bOutput\s+1\s+indicates\s+an?\s+(even|odd)\s+parity\s+input\b", prompt, re.I)
    if detector:
        operators.add("~^" if detector[1].lower() == "even" else "^")
    definitions = re.sub(rf"\b{re.escape(out_name)}\s*=\s*(?:XOR|XNOR) of all bits of {re.escape(in_name)}\.", "", prompt, flags=re.I)
    if len(operators) != 1 or _unparsed_output_constraint(definitions, [in_name], out_name):
        return None
    op = operators.pop()
    in_decl = f"input [{in_w-1}:0] {in_name}" if in_w > 1 else f"input {in_name}"
    out_decl = f"output {out_name}"
    body = f"  assign {out_name} = {op}{in_name};\n"
    return _emit(top, [in_decl, out_decl], body)


# ---------------------------------------------------------------------------
# (c) modulo-N up counter
# ---------------------------------------------------------------------------
_NUM = r"(\d[\d,]*)"


def _i(s):
    return int(s.replace(",", ""))


def _try_counter(prompt, ins, outs, top):
    low = prompt.lower()
    from dff_edge_synth import _clock_edge
    if _clock_edge(prompt) != "posedge":
        return None
    if "counter" not in low and "counts" not in low and "count " not in low:
        return None
    # Direction must be UP. Any down/decrement language -> not this shape -> SKIP.
    if re.search(r"down[- ]?counter|counts?\s+down|decrement|count\s+down", low):
        return None
    # Things that are NOT a plain modulo-N up counter (other shapes) -> SKIP.
    if re.search(r"\bbcd\b|saturat|terminal\s+count|am/pm|12-hour|clock\b.*hours|"
                 r"hours|minutes|seconds|load\b|timer", low):
        return None
    # exactly one clocked output bus.
    if len(outs) != 1:
        return None
    q_name, q_w = outs[0]
    if q_w < 1:
        return None
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = next((n for n, l in zip(in_names, in_low) if l in ("clk", "clock")), None)
    if clk is None:
        return None
    # reset: synchronous active-high is the ONLY supported reset here. An
    # asynchronous reset (areset) would need different RTL -> SKIP.
    rst = next((n for n, l in zip(in_names, in_low) if l in ("reset", "rst")), None)
    if rst is None:
        return None
    if re.search(r"\basync|asynchronous|areset|negedge\s+reset", low):
        return None
    if not re.search(r"synchronous", low) or not re.search(
            r"active\s+high|active-high", low):
        return None  # reset polarity / sync-ness not unambiguously stated -> SKIP

    if len(ins) != 2:
        return None

    # ---- modulus + reset value, from STATED range/period ----
    start = end = reset_val = None
    # "counts from A through/to B" / "counts A through B"
    m = re.search(r"counts?\s+(?:from\s+)?" + _NUM +
                  r"\s+(?:through|to|up\s+to|thru)\s+" + _NUM, low)
    if m:
        start, end = _i(m.group(1)), _i(m.group(2))
    if start is None:
        # "<W>-bit binary counter ... period of P" without an explicit range:
        # only the canonical 0..(2^W-1) full-range counter is unambiguous.
        mp = re.search(r"period\s+of\s+" + _NUM, low)
        if mp and re.search(r"binary\s+counter", low):
            period = _i(mp.group(1))
            if period == (1 << q_w):
                start, end = 0, period - 1
    if start is None or end is None:
        return None
    if end <= start:
        return None

    # cross-check an explicitly stated period, if present, against the range.
    mp = re.search(r"period\s+of\s+" + _NUM, low)
    if mp:
        period = _i(mp.group(1))
        if period != (end - start + 1):
            return None  # stated period disagrees with stated range -> SKIP

    # reset value must be STATED ("reset the counter to V"). Don't assume.
    mr = re.search(r"reset(?:s|\s+the\s+counter)?\s+to\s+" + _NUM, low)
    if mr:
        reset_val = _i(mr.group(1))
    else:
        return None
    if reset_val < start or reset_val > end:
        return None

    # width must hold 'end'.
    if (1 << q_w) <= end:
        return None

    if not re.fullmatch(rf"A counter counts from {start} through {end}\. "
                        rf"On the positive edge of {re.escape(clk)} it increments\. "
                        rf"The synchronous active-high {re.escape(rst)} resets to {reset_val}\. After {end}, wrap to {start}\.", prompt, re.I):
        return None
    ports = [f"input {clk}", f"input {rst}", f"output reg [{q_w-1}:0] {q_name}"]
    body = (f"  always @(posedge {clk}) begin\n"
            f"    if ({rst}) {q_name} <= {reset_val};\n"
            f"    else if ({q_name} == {end}) {q_name} <= {start};\n"
            f"    else {q_name} <= {q_name} + 1;\n  end\n")
    return _emit(top, ports, body)


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def synth(prompt_text: str, top: str = "TopModule"):
    """Emit RTL for a popcount / parity-reduction / modulo-N up counter, or
    None (SKIP) on ANY ambiguity. chip-agnostic; keys on STATED structure."""
    if not isinstance(prompt_text, str) or not prompt_text.strip():
        return None
    try:
        ins, outs = _parse_ports(prompt_text)
    except Exception:
        return None
    if not outs:
        return None

    prompt_text = re.sub(r"\bmodule\s+\w+\s*\([^;]*\)\s*;\s*endmodule\b", "", prompt_text).strip()
    # Try each shape; the prompt structure makes them mutually exclusive in
    # practice (popcount has a multi-bit out, parity a 1-bit out + parity word,
    # counter is clocked). Order popcount -> parity -> counter.
    for fn in (_try_popcount, _try_parity, _try_counter):
        rtl = fn(prompt_text, ins, outs, top)
        if rtl is not None:
            return rtl
    return None


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not a determinate counter / popcount / parity prompt",
              file=sys.stderr)
        sys.exit(1)
    print(rtl)
