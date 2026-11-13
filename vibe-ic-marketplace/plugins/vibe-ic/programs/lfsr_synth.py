#!/usr/bin/env python3
"""Emit input-specified Galois or Fibonacci shift registers, or return None."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import port_parser as _pp   # noqa: E402  the SHARED interface reader (bullets OR header)


def _stated_width(text: str) -> Optional[int]:
    """The register width N as stated in prose, e.g. "32-bit", "5-bit Galois LFSR"."""
    vals = set()
    for m in re.finditer(r"\b(\d+)\s*-?\s*bit\b", text, re.I):
        vals.add(int(m.group(1)))
    if len(vals) == 1:
        return next(iter(vals))
    return None                # zero or conflicting width statements -> ambiguous


def _stated_taps(text: str) -> Optional[List[int]]:
    """The set of tap bit POSITIONS (1-based) as stated.

    Recognizes the canonical phrasing "taps at bit positions 32, 22, 2, and 1" /
    "taps\\nat bit positions 5 and 3" — a 'tap(s) ... positions?' lead-in (which may
    wrap across a line break) IMMEDIATELY followed by a comma/and list of plain
    integers. The "positions? <number>" adjacency is mandatory, so an explanatory
    "If the taps positions are carefully chosen ..." sentence (no number after
    'positions') is NOT mistaken for the tap list. Returns the de-duplicated
    position list, or None when no fully-numeric tap list is present (SKIP)."""
    found: Optional[List[int]] = None
    for m in re.finditer(
            r"taps?\b[^.]{0,40}?\bpositions?\b\s+"
            r"(\d+(?:\s*(?:,|and|,\s*and)\s*\d+)*)",
            text, re.I | re.S):
        nums = re.findall(r"\d+", m.group(1))
        if not nums:
            continue
        taps = [int(x) for x in nums]
        # a contradictory/duplicate tap list is an authoring ambiguity -> SKIP
        if len(set(taps)) != len(taps):
            return None
        cand = sorted(set(taps))
        if found is not None and found != cand:     # two differing tap lists -> SKIP
            return None
        found = cand
    return found


def _is_galois_right(text: str) -> bool:
    """True ONLY when the text states the GALOIS arrangement AND a RIGHT shift, and
    states NO conflicting/foreign LFSR form (Fibonacci, external XOR, shift-left,
    inverted feedback). The Galois-right next-state function is the only one this
    solver emits; every other form has a different next state -> must SKIP."""
    if not re.search(r"\bGalois\b", text, re.I):
        return False
    if not re.search(r"shift(?:s|ing)?\s+right|right[\s-]*shift", text, re.I):
        return False
    # foreign / conflicting forms — presence of any means this is NOT a plain
    # Galois-right LFSR, so the emitted next state could be wrong: SKIP.
    if re.search(r"\bFibonacci\b", text, re.I):
        return False
    if re.search(r"shift(?:s|ing)?\s+left|left[\s-]*shift", text, re.I):
        return False
    if re.search(r"invert|inverted|\bNOT\b\s+gate|complement", text, re.I):
        return False
    return True


def _stated_reset(text: str) -> Optional[Tuple[int, int]]:
    """(seed_value, seed_width_bits) for an ACTIVE-HIGH SYNCHRONOUS reset with a
    concrete numeric seed, else None.

    Accepts a sized/unsized Verilog literal (32'h1) or a decimal ("reset ... to 1").
    SKIP when the reset is async, active-low, or the seed is non-numeric/absent."""
    if not re.search(r"active[\s-]*high", text, re.I):
        return None
    if not re.search(r"synchronous", text, re.I):
        return None
    if re.search(r"asynchronous|active[\s-]*low", text, re.I):
        return None
    # sized/unsized Verilog literal seed, e.g. 32'h1 / 5'b00001 / 'd1
    m = re.search(r"\breset\w*\b[^.;\n]{0,80}?\bto\s+(\d+)?'\s*([hbd])\s*([0-9a-f_]+)", text, re.I)
    if m:
        base = {"h": 16, "b": 2, "d": 10}[m.group(2).lower()]
        try:
            val = int(m.group(3).replace("_", ""), base)
        except ValueError:
            return None
        w = int(m.group(1)) if m.group(1) else None
        return (val, w if w else -1)
    # decimal seed phrased in prose: "reset ... output to 1" / "reset the LFSR ... to 1".
    # Scan ALL reset->to-<number> phrases (the lead-in may wrap lines but not cross a
    # sentence boundary); if more than one distinct seed is stated -> ambiguous SKIP.
    seeds = {int(m.group(1)) for m in re.finditer(
        r"reset[^.]{0,80}?\boutput\b[^.]{0,30}?\bto\s+(\d+)\b", text, re.I | re.S)}
    if not seeds:
        seeds = {int(m.group(1)) for m in re.finditer(
            r"reset(?:s|\s+the\b)?[^.]{0,60}?\bto\s+(\d+)\b", text, re.I | re.S)}
    if len(seeds) == 1:
        return (next(iter(seeds)), -1)
    return None


def _galois_synth(prompt_text: str, top: str = "TopModule") -> Optional[str]:
    text = prompt_text
    from dff_edge_synth import _clock_edge
    if _clock_edge(text) != "posedge":
        return None

    # --- interface: shared port_parser only (no guessing) ---------------------
    ins, outs = _pp.parse_ports(text)
    if len(ins) != 2 or not outs:
        return None
    clk = next((n for n, w in ins if n.lower() in ("clk", "clock") and w == 1), None)
    rst = next((n for n, w in ins if n.lower() in
                ("reset", "rst", "rst_n", "resetn") and w == 1), None)
    if clk is None or rst is None:
        return None
    # active-low-named reset ports (rst_n/resetn) contradict active-high -> SKIP
    if rst.lower() in ("rst_n", "resetn"):
        return None
    bus_outs = [(n, w) for n, w in outs if w > 1]
    if len(outs) != 1 or len(bus_outs) != 1:        # exactly one multi-bit q bus
        return None
    q, qw = bus_outs[0]

    # --- form: Galois-right only ----------------------------------------------
    if not _is_galois_right(text):
        return None

    # --- width: stated AND consistent with the parsed bus ---------------------
    n = _stated_width(text)
    if n is None or n != qw:
        return None

    # --- taps: fully-numeric position list, every position in 1..N ------------
    taps = _stated_taps(text)
    if not taps or n not in taps:
        return None
    if any(p < 1 or p > n for p in taps):
        return None

    # --- reset: active-high synchronous, concrete numeric seed ----------------
    rinfo = _stated_reset(text)
    if rinfo is None:
        return None
    seed, seed_w = rinfo
    if seed >= (1 << n):                            # seed must fit the bus
        return None

    # --- emit Galois-right LFSR -----------------------------------------------
    # next state: shift right, MSB <- q[0]; XOR q[0] into every NON-top tap index.
    xor_idx = sorted({p - 1 for p in taps if (p - 1) < (n - 1)}, reverse=True)
    seed_lit = f"{n}'h{seed:x}"
    lines = [
        f"module {top} (",
        f"    input  {clk},",
        f"    input  {rst},",
        f"    output reg [{n - 1}:0] {q}",
        ");",
        "",
        f"    reg [{n - 1}:0] q_next;",
        f"    always @(*) begin",
        f"        q_next = {{{q}[0], {q}[{n - 1}:1]}};   // Galois shift-right, MSB <- q[0]",
    ]
    for idx in xor_idx:
        lines.append(f"        q_next[{idx}] = q_next[{idx}] ^ {q}[0];")
    lines += [
        f"    end",
        "",
        f"    always @(posedge {clk}) begin",
        f"        if ({rst})",
        f"            {q} <= {seed_lit};",
        f"        else",
        f"            {q} <= q_next;",
        f"    end",
        "",
        "endmodule",
    ]
    return "\n".join(lines) + "\n"


def _fibonacci_synth(text: str, top: str) -> Optional[str]:
    if (not re.search(r"\blfsr\b|linear[- ]feedback\s+shift\s+register", text, re.I)
            or re.search(r"\bgalois\b|shift\w*\s+right|right[- ]shift", text, re.I)
            or not re.search(r"shift\w*\s+left|left[- ]shift", text, re.I)
            or not re.search(r"\blsb\b|least\s+significant\s+bit", text, re.I)):
        return None
    import prose_port_block_read as bridge
    ins, outs = _pp.parse_ports(bridge.bridge_prompt(text))
    clk = next((n for n, w in ins if w == 1 and n.lower() in ("clk", "clock")), None)
    rst = next((n for n, w in ins if w == 1 and n.lower() in ("rst", "reset")), None)
    if clk is None or rst is None or len(ins) != 2 or len(outs) != 1:
        return None
    q, width = outs[0]
    if width < 2 or _stated_width(text) != width:
        return None
    ranges = re.findall(rf"\b{re.escape(q)}\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]", text)
    if any((int(msb), int(lsb)) != (width - 1, 0) for msb, lsb in ranges):
        return None
    reset_clause = re.search(
        rf"on\s+the\s+(?:rising|positive)\s+edge\s+of\s+{re.escape(clk)},?\s+"
        rf"if\s+{re.escape(rst)}\s+is\s+high,?\s+"
        r"initialize\s+the\s+register\s+to\s+zero", text, re.I)
    if (reset_clause is None
            or re.search(r"asynchronous|active[- ]low|\bnegedge\b|negative\s+edge|falling\s+edge", text, re.I)):
        return None
    feedback = re.search(
        rf"the\s+feedback\s+xors?\s+({re.escape(q)}\s*\[\s*\d+\s*\]"
        rf"(?:\s+and\s+{re.escape(q)}\s*\[\s*\d+\s*\])+),?\s+"
        r"then\s+is\s+inverted", text, re.I)
    if feedback is None:
        return None
    taps = [int(index) for index in re.findall(r"\[\s*(\d+)\s*\]", feedback[1])]
    if len(set(taps)) != len(taps) or any(index >= width for index in taps):
        return None
    xor = " ^ ".join(f"{q}[{index}]" for index in taps)
    return (f"module {top} (\n    input {clk},\n    input {rst},\n"
            f"    output reg [{width - 1}:0] {q}\n);\n"
            f"    always @(posedge {clk}) begin\n"
            f"        if ({rst}) {q} <= {width}'b0;\n"
            f"        else {q} <= {{{q}[{width - 2}:0], ~({xor})}};\n"
            "    end\nendmodule\n")


def synth(prompt_text: str, top: str = "TopModule") -> Optional[str]:
    rtl = _galois_synth(prompt_text, top)
    return rtl if rtl is not None else _fibonacci_synth(prompt_text, top)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not a fully-specified Galois-right LFSR", file=sys.stderr)
        sys.exit(1)
    print(rtl)
