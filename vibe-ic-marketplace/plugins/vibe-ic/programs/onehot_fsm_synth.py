#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import waveform_truth_table_synth as _wsynth  # noqa: E402

parse_ports = _wsynth.parse_ports

# `<state> (outputs) --<cond>--> <next>`  (the `(outputs)` group may be empty `()`)
_TRANS = re.compile(
    r"^\s*([A-Za-z_]\w*)\s*\(([^)]*)\)\s*--\s*(.+?)\s*-->\s*([A-Za-z_]\w*)\s*$")
# the encoding tuple: `(S, S1, ...) = (10'b...1, 10'b...10, ...)`
_ENC_NAMES = re.compile(r"\(\s*([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)+)\s*\)\s*=")


def _state_index(prompt: str) -> Optional[Dict[str, int]]:
    """Map state-name -> one-hot bit index from the explicit encoding tuple."""
    matches = list(_ENC_NAMES.finditer(prompt))
    if len(matches) != 1:
        return None
    m = matches[0]
    names = [n.strip() for n in m.group(1).split(",")]
    rhs = re.match(r"\s*\(([^)]*)\)", prompt[m.end():])
    literals = re.findall(r"(\d+)'([bBdDhH])([0-9a-fA-F]+)", rhs.group(1)) if rhs else []
    if (len(names) != len(set(names)) or len(literals) != len(names)
            or re.sub(r"\d+'[bBdDhH][0-9a-fA-F]+", "", rhs.group(1)).strip(" ,")):
        return None
    try:
        values = [int(v, {"b": 2, "d": 10, "h": 16}[base.lower()]) for _, base, v in literals]
    except ValueError:
        return None
    if len(set(values)) != len(values) or any(v <= 0 or v & (v-1) or v >= 2**int(w)
                                             for (w, _, _), v in zip(literals, values)):
        return None
    return {n: v.bit_length()-1 for n, v in zip(names, values)}


def _cond_expr(cond: str) -> Optional[str]:
    """Translate a transition condition to a Verilog expression over the inputs.
    `d=0`->~d, `done_counting=1`->done_counting, `(always …)`/unconditional->''."""
    c = cond.strip().strip("()").strip()
    if c.lower() in {"always", "unconditional"}:
        return ""  # unconditional
    # comma/space separated equalities: sig=0 / sig=1
    lits = []
    for part in re.split(r"[,\s]+", c):
        mm = re.fullmatch(r"([A-Za-z_]\w*)=([01])", part)
        if not mm:
            return None
        sig, val = mm.group(1), mm.group(2)
        lits.append(sig if val == "1" else f"~{sig}")
    return " & ".join(lits)


def synth(prompt: str, top: str = "TopModule") -> Optional[str]:
    low = prompt.lower()
    if "one-hot" not in low and "one hot" not in low:
        return None
    ports = parse_ports(prompt)
    if not ports:
        return None
    idx = _state_index(prompt)
    if not idx:
        return None
    # parse transitions + per-state asserted outputs
    edges: List[Tuple[str, str, str]] = []   # (from, cond_expr, to)
    declared_outputs = {n for n, p in ports.items() if p[0] == "output" and not n.endswith("_next")}
    stated_outputs = {}
    asserts: Dict[str, List[str]] = {}       # output-name -> [state names]
    for ln in prompt.splitlines():
        m = _TRANS.match(ln)
        if not m:
            # A line that is CLEARLY a transition FROM an encoded state (its first
            # token is a state name, and it carries the `-->` arrow) but does not
            # fully parse (e.g. a missing `(out)` group) would otherwise be
            # silently skipped, DROPPING that edge and emitting an INCOMPLETE
            # next-state equation (a wrong function that still compiles). The
            # docstring promises SKIP-on-any-unparseable-piece; honor it — a
            # malformed transition row makes the whole table untrustworthy → SKIP.
            # The `first token in idx` qualifier excludes the legend/header line
            # (e.g. `state (output) --input--> next state`), whose first token is
            # not an encoded state. (Step-2.7 §4.05: never EMIT over a partial parse.)
            toks = ln.split()
            if "-->" in ln and toks and toks[0] in idx:
                return None
            continue
        frm, outs, cond, to = m.group(1), m.group(2), m.group(3), m.group(4)
        if frm not in idx or to not in idx:
            return None  # a state not in the encoding -> SKIP (unparseable)
        ce = _cond_expr(cond)
        if ce is None:
            return None
        values = {n.lower(): int(v) for n, v in re.findall(r"(\w+)\s*=\s*([01])", outs)}
        if (set(values) != declared_outputs or len(values) != len(re.findall(r"\w+\s*=\s*[01]", outs))
                or re.sub(r"\w+\s*=\s*[01]", "", outs).strip(" ,")
                or frm in stated_outputs and values != stated_outputs[frm]):
            return None
        stated_outputs[frm] = values
        signals = re.findall(r"[A-Za-z_]\w*", ce)
        if (len(signals) != len(set(signals))
                or any(n.lower() not in ports or ports[n.lower()][:2] != ("input", 1)
                       for n in signals)):
            return None
        ce = re.sub(r"[A-Za-z_]\w*", lambda m: ports[m[0].lower()][2], ce)
        edges.append((frm, ce, to))
        for o in re.findall(r"([A-Za-z_]\w*)\s*=\s*1", outs):
            asserts.setdefault(o, [])
            if frm not in asserts[o]:
                asserts[o].append(frm)
    for state in idx:
        cubes = [dict((n, not inv) for inv, n in re.findall(r"(~?)([A-Za-z_]\w*)", ce))
                 for frm, ce, _ in edges if frm == state]
        variables = set().union(*(set(c) for c in cubes))
        if not cubes or sum(2**(len(variables)-len(c)) for c in cubes) != 2**len(variables):
            return None
        if any(not any(n in b and v != b[n] for n, v in a.items())
               for i, a in enumerate(cubes) for b in cubes[i+1:]):
            return None
    if any(p[1] != 1 for p in ports.values() if p[0] == "output"):
        return None
    controls = {n for _, ce, _ in edges for n in re.findall(r"[A-Za-z_]\w*", ce)}
    inputs = {p[2] for n, p in ports.items() if p[0] == "input" and n != "state"}
    if controls != inputs:
        return None
    # The emit references `state[<bit>]`, so `state` MUST be a declared input port
    # WIDE ENOUGH for the highest one-hot index — else the RTL references an
    # undeclared signal (caught only by the downstream compiler) or an
    # out-of-range bit-select that silently evaluates 1'bx (wrong + compiles).
    # Validate structurally and SKIP otherwise. (Step-2.7 §4.05.)
    st = ports.get("state")
    if not st or st[0] != "input" or st[1] <= max(idx.values()):
        return None

    def term(frm: str, ce: str) -> str:
        s = f"{ports['state'][2]}[{idx[frm]}]"
        return f"{s} & {ce}" if ce else s

    assigns = []
    out_ports = [ports[n][2] for n, v in ports.items() if v[0] == "output"]
    for op in out_ports:
        # next-state output: `X_next` asserts when next-state is X
        mn = re.fullmatch(r"(.+?)_next", op, re.IGNORECASE)
        if mn:
            stname = None
            # match the state name case-insensitively against the encoding
            for nm in idx:
                if nm.lower() == mn.group(1).lower():
                    stname = nm
                    break
            if stname is None:
                return None
            terms = [term(f, ce) for (f, ce, t) in edges if t == stname]
            rhs = " | ".join(terms) if terms else "1'b0"
            assigns.append(f"  assign {op} = {rhs};")
        else:
            # Moore output: OR of state[bit] over asserting states
            st = None
            for nm in asserts:
                if nm.lower() == op.lower():
                    st = asserts[nm]
                    break
            if st is None:
                assigns.append(f"  assign {op} = 1'b0;")
            else:
                assigns.append("  assign " + op + " = " +
                               " | ".join(f"{ports['state'][2]}[{idx[s]}]" for s in st) + ";")

    decl = []
    for nm, (d, w, orig) in ports.items():
        rng = f"[{w-1}:0] " if w > 1 else ""
        decl.append(f"    {d:<6} {rng}{orig}")
    return (f"module {top} (\n" + ",\n".join(decl) + "\n);\n\n"
            + "\n".join(assigns) + "\nendmodule\n")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: outside the one-hot-FSM synth envelope", file=sys.stderr)
        return 2
    if a.out:
        Path(a.out).write_text(rtl)
    sys.stdout.write(rtl)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
