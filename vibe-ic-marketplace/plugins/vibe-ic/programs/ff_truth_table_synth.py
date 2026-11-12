#!/usr/bin/env python3
"""Emit input-specified flip-flop truth table structures, or return None."""
from __future__ import annotations
import itertools
import re

_CELL = {"qold": "Q", "~qold": "~Q", "!qold": "~Q", "0": "1'b0", "1": "1'b1"}


def _parse_ports(prompt):
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import port_parser
    return port_parser.parse_ports(prompt)


def synth(prompt_text: str, top: str = "TopModule"):
    if not re.search(r"flip.?flop", prompt_text, re.I):
        return None
    from dff_edge_synth import _clock_edge
    event_text = re.sub(r"\b(positive|negative)\s+clock\s+edge\b", r"\1 edge", prompt_text, flags=re.I)
    if _clock_edge(event_text) != "posedge" or re.search(
            r"\basynchronous\b|\basync\b", prompt_text, re.I):
        return None
    ins, outs = _parse_ports(prompt_text)
    if len(outs) != 1 or outs[0][1] != 1:
        return None
    out_name = outs[0][0]
    clk = next((n for n, _ in ins if n.lower() in ("clk", "clock")), None)
    if not clk:
        return None
    ctrl = [n for n, w in ins if w == 1 and n != clk]
    if not ctrl or any(w != 1 for n, w in ins if n != clk):
        return None
    # header row: <ctrl...> | <out>  ; then 2^len(ctrl) rows of {0/1 ctrl} | <cell>
    names = {n.lower(): n for n in ctrl}
    if len(names) != len(ctrl):
        return None
    headers = [cells for line in prompt_text.splitlines()
               if (cells := [part.strip().lower() for part in line.split("|")])[-1] == out_name.lower()
               and len(cells) == len(ctrl) + 1 and set(cells[:-1]) == set(names)]
    if len(headers) != 1:
        return None
    ctrl = [names[n] for n in headers[0][:-1]]
    table = {}
    for ln in prompt_text.splitlines():
        cells = [c.strip() for c in ln.split("|")]
        if len(cells) != len(ctrl) + 1:
            continue
        try:
            key = tuple(int(cells[i]) for i in range(len(ctrl)))
        except ValueError:
            continue
        if any(b not in (0, 1) for b in key):
            continue
        val = cells[-1].lower().replace(" ", "")
        if val not in _CELL:
            return None                      # an output token we don't understand -> SKIP
        cv = _CELL[val]
        if key in table and table[key] != cv:  # conflicting duplicate row -> SKIP
            return None
        table[key] = cv
    if len(table) != 2 ** len(ctrl):         # incomplete -> SKIP
        return None
    lines = [
        "// program-SOLVED flip-flop truth table (Qold feedback); deterministic, no AI.",
        f"module {top}(",
        "    " + ",\n    ".join([f"input {clk}"] + [f"input {n}" for n in ctrl]
                                + [f"output reg {out_name}"]),
        ");",
        f"    always @(posedge {clk}) begin",
        f"        case ({{{', '.join(ctrl)}}})",
    ]
    for combo in itertools.product([0, 1], repeat=len(ctrl)):
        bits = "".join(str(b) for b in combo)
        nxt = table[combo].replace("Q", out_name)
        lines.append(f"            {len(ctrl)}'b{bits}: {out_name} <= {nxt};")
    lines += ["        endcase", "    end", "endmodule", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    import sys
    from pathlib import Path
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not a complete flip-flop truth table", file=sys.stderr)
        sys.exit(1)
    print(rtl)
