#!/usr/bin/env python3
"""Emit input-specified explicit state mapping structures, or return None."""
from __future__ import annotations
import re


def _parse_ports(prompt):
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import port_parser
    return port_parser.parse_ports(prompt)


def _parse_decode_table(prompt, n_outputs):
    """Return (states, trans, souts) from a COMPLETE one-hot decode table, else None.

    `trans[s]` is {"0": next_on_in0, "1": next_on_in1}; `souts[s]` is the tuple of
    per-state Moore output bits (length == n_outputs), default all-zero unless the
    state is annotated. Two written forms are accepted, mirroring the sibling solver:

    SKIPs (returns None) on any conflict / incompleteness / inconsistent annotation.
    """
    trans, souts, states = {}, {}, []

    # (a) arrow with a parenthesised K-tuple of 0/1 outputs.
    #   `S8 (1, 0) --0--> S0`  /  `A (0) --1--> B`
    arrow_re = re.compile(
        r"^\s*(\w+)\s*\(\s*([01](?:\s*,\s*[01])*)\s*\)\s*--\s*([01])\s*-->\s*(\w+)",
        re.M)
    saw_arrow = False
    for m in arrow_re.finditer(prompt):
        saw_arrow = True
        s, otxt, i, nx = m.groups()
        obits = tuple(int(b) for b in re.split(r"\s*,\s*", otxt.strip()))
        if len(obits) != n_outputs:          # output arity must match the module
            return None
        if s not in states:
            states.append(s)
        _d = trans.setdefault(s, {})
        if i in _d and _d[i] != nx:          # conflicting duplicate arc -> SKIP
            return None
        _d[i] = nx
        if s in souts and souts[s] != obits:  # inconsistent per-state output -> SKIP
            return None
        souts[s] = obits

    # (b) tabular `state | next0, next1 | output` (single output column only).
    if not saw_arrow:
        if n_outputs != 1:                    # tabular form encodes ONE output column
            return None
        for m in re.finditer(
                r"^\s*(\w+)\s*\|\s*(\w+)\s*,\s*(\w+)\s*\|\s*([01])\s*$", prompt, re.M):
            s, n0, n1, o = m.groups()
            if s.lower() == "state":          # header row
                continue
            if s in trans:                    # duplicate row -> SKIP
                return None
            states.append(s)
            trans[s] = {"0": n0, "1": n1}
            souts[s] = (int(o),)

    if len(states) < 2:
        return None
    known = set(states)
    for s in states:
        if set(trans.get(s, {}).keys()) != {"0", "1"}:   # incomplete -> SKIP
            return None
        if any(nx not in known for nx in trans[s].values()):
            return None
    return states, trans, souts


def _parse_onehot_map(prompt, states, *, codes=False):
    # codes=True returns (integer codes, declared width), (None, None) when
    # unconstrained, or None on unsupported/ambiguous constraints. Default keeps
    # the combinational decoder's original bit-index/positional API.
    n, idx, width = len(states), {}, None
    for s, literal in re.findall(r"\b(\w+)\s*=\s*([^\s,;.]+)", prompt):
        m = re.fullmatch(r"(?:(\d+)'[bB])?([01]{2,})", literal)
        if s not in states:
            if m:
                return None                 # extraneous state code
            continue
        if not m or s in idx:
            return None
        declared, bits = m.groups()
        w = int(declared) if declared else len(bits)
        if w != len(bits) or bits.count("1") != 1 or width not in (None, w):
            return None
        width = w
        idx[s] = len(bits) - 1 - bits.index("1")
    # A numeric range states the correspondence independently of table row order.
    ranges = re.findall(
        r"state\[(\d+)\]\s+(?:through|to)\s+state\[(\d+)\]"
        r"\s+correspond\w*\s+to\s+(?:the\s+)?states?\s+"
        r"([A-Za-z_]\w*?)(\d+)\s+(?:through|though|to)\s+([A-Za-z_]\w*?)(\d+)"
        r"\s*,?\s*respectively", prompt, re.I)
    for first, last, prefix, lo, end_prefix, hi in ranges:
        first, last, lo, hi = map(int, (first, last, lo, hi))
        if prefix != end_prefix or abs(last-first) != n-1 or abs(hi-lo) != n-1:
            return None
        bits = range(first, last + (1 if last >= first else -1), 1 if last >= first else -1)
        numbers = range(lo, hi + (1 if hi >= lo else -1), 1 if hi >= lo else -1)
        stated = {f"{prefix}{s}": bit for s, bit in zip(numbers, bits)}
        if set(stated) != set(states) or set(stated.values()) != set(range(n)):
            return None
        if idx and idx != stated:
            return None
        idx, width = stated, n
    if idx:
        if len(idx) != n or len(set(idx.values())) != n:
            return None
        if codes:
            return {s: 1 << k for s, k in idx.items()}, width
        return idx if width == n and set(idx.values()) == set(range(n)) else None
    if codes:
        return None if re.search(r"encod|one[-\s]?hot", prompt, re.I) else (None, None)

    return None


def synth(prompt_text: str, top: str = "TopModule"):
    ins, outs = _parse_ports(prompt_text)
    if not ins or not outs:
        return None

    # --- combinational one-hot decode interface: state(input) / next_state(output) ---
    state_in = next(((n, w) for n, w in ins if n.lower() == "state"), None)
    nstate_out = next(((n, w) for n, w in outs if n.lower() == "next_state"), None)
    if state_in is None or nstate_out is None:
        return None                          # not the decode shape -> SKIP
    n_bits = state_in[1]
    if n_bits < 2 or nstate_out[1] != n_bits:
        return None                          # state / next_state width must match, >=2

    # Mutual-exclusion with full_moore_fsm_synth.py: that solver fires on a SEQUENTIAL
    # machine (it REQUIRES clk + reset and emits a register). The combinational decode
    # has neither; if a clk OR reset port is present this is NOT our shape -> SKIP and
    # leave it to the sequential solver / the AI floor.
    lower_in = [n.lower() for n, _ in ins]
    if any(n in ("clk", "clock") for n in lower_in):
        return None
    if any("reset" in n or n in ("rst", "rst_n", "arst", "areset", "resetn")
           for n in lower_in):
        return None

    # the governing input is the single 1-bit input that is NOT `state`.
    one_bit_ins = [n for n, w in ins if w == 1 and n.lower() != "state"]
    if len(one_bit_ins) != 1:
        return None                          # exactly one 1-bit arc input
    in_name = one_bit_ins[0]
    # no OTHER multi-bit input may exist (it would be silently dropped from the decode).
    if any(w != 1 and n.lower() != "state" for n, w in ins):
        return None

    # Moore outputs = every 1-bit output that is NOT next_state. The table annotation
    # arity must equal this count.
    mo_outs = [n for n, w in outs if w == 1 and n.lower() != "next_state"]
    if any(w != 1 and n.lower() != "next_state" for n, w in outs):
        return None                          # an extra multi-bit non-next_state output

    parsed = _parse_decode_table(prompt_text, len(mo_outs))
    if parsed is None:
        return None
    states, trans, souts = parsed
    if len(states) != n_bits:                # one state per one-hot bit, exactly
        return None

    idx = _parse_onehot_map(prompt_text, states)
    if idx is None:
        return None

    # --- emit (free formula, pinned by the explicit one-hot map) ---
    # next_state[j] = OR over (state s, input value v) with trans[s][v] == state_j,
    #                 ANDed with the input being v.
    def in_term(v):
        return in_name if v == "1" else f"!{in_name}"

    next_terms = {j: [] for j in range(n_bits)}
    for s in states:
        for v in ("0", "1"):
            tgt = trans[s][v]
            j = idx[tgt]
            next_terms[j].append(f"({state_in[0]}[{idx[s]}] & {in_term(v)})")

    # output K = OR over states whose annotation bit K is 1.
    out_terms = {k: [] for k in range(len(mo_outs))}
    for s in states:
        for k in range(len(mo_outs)):
            if souts[s][k]:
                out_terms[k].append(f"{state_in[0]}[{idx[s]}]")

    port_lines = [f"input {n}" for n, _ in ins if n.lower() != "state"]
    port_lines.append(f"input [{n_bits-1}:0] {state_in[0]}")
    port_lines += [f"output [{n_bits-1}:0] {nstate_out[0]}"]
    port_lines += [f"output {n}" for n in mo_outs]

    lines = [
        "// program-SOLVED combinational one-hot FSM decode (encoding pinned by the",
        "// stated one-hot map); deterministic, no AI.",
        f"module {top}(",
        "    " + ",\n    ".join(port_lines),
        ");",
    ]
    for j in range(n_bits):
        rhs = " | ".join(next_terms[j]) if next_terms[j] else "1'b0"
        lines.append(f"    assign {nstate_out[0]}[{j}] = {rhs};")
    for k, on in enumerate(mo_outs):
        rhs = " | ".join(out_terms[k]) if out_terms[k] else "1'b0"
        lines.append(f"    assign {on} = {rhs};")
    lines += ["endmodule", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    import sys
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    from pathlib import Path
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not a combinational one-hot FSM decode", file=sys.stderr)
        sys.exit(1)
    print(rtl)
