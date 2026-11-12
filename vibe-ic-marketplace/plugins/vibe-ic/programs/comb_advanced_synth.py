#!/usr/bin/env python3
"""Emit supported input-described combinational formulas."""
from __future__ import annotations

import re
import sys
from itertools import product
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import port_parser as _pp  # noqa: E402  reuse the SHARED interface reader


Port = Tuple[str, int]


# --------------------------------------------------------------------------- #
# global guards — these mean a DIFFERENT (table/waveform/sequential) path owns  #
# the prompt; a stray hit anywhere => the WHOLE dispatcher SKIPs.               #
# --------------------------------------------------------------------------- #
_WAVEFORM_GUARD = re.compile(
    r"""(?xi)
      \bsimulation\s+waveform | \bwaveform\b |
      \bread\s+the\s+(?:simulation\s+)?waveforms? |
      \bdetermine\s+what\s+the\s+circuit\s+does |
      \btruth\s+table\b
    """
)
# A K-map is normally the K-map-owning path's territory (kmap_grid_synth); only the
# mux-input-decomposition shape (S8) is allowed to read one, because there the K-map
# is NOT the output function — it is decomposed into per-column mux inputs that no
# K-map synth recognizes. Every other shape SKIPs on a K-map cue.
_KMAP_CUE = re.compile(r"(?i)\bkarnaugh\b|\bk-?map\b")
_SEQ_PORTS = {"clk", "clock", "rst", "reset", "rstn", "rst_n", "areset",
              "clken", "clk_en", "ena_clk"}


def _names(ports: List[Port]) -> List[str]:
    return [n for n, _ in ports]


def _is_sequential(ins: List[Port], text: str) -> bool:
    if any(n.lower() in _SEQ_PORTS for n, _ in ins):
        return True
    # explicit clocked / flip-flop / state-machine prose is the sequential path.
    if re.search(r"(?i)\bposedge\b|\bnegedge\b|\bflip[\s-]?flop\b|"
                 r"\bstate\s+machine\b|\bclock\s+cycle\b|\bclocked\b", text):
        return True
    return False


def _decl(name: str, w: int, direction: str) -> str:
    return f"    {direction} {name}" if w == 1 else f"    {direction} [{w-1}:0] {name}"


def _header(top: str, ins, outs, out_reg=False) -> List[str]:
    """Build the module header; out_reg=True emits `output reg` for all outputs."""
    def od(n, w):
        d = "output reg" if out_reg else "output"
        return f"    {d} {n}" if w == 1 else f"    {d} [{w-1}:0] {n}"
    plines = [_decl(n, w, "input") for n, w in ins]
    plines += [od(n, w) for n, w in outs]
    return [f"module {top} (", ",\n".join(plines), ");"]


# --------------------------------------------------------------------------- #
# S3 — adders                                                                  #
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# S2 — minimum / maximum of N unsigned inputs                                  #
# --------------------------------------------------------------------------- #
def _min_max(text: str, ins: List[Port], outs: List[Port], top: str) -> Optional[str]:
    low = text.lower()
    m = re.search(r"\b(minimum|maximum)\s+of\s+the\s+\w+\s+input", low) \
        or re.search(r"\bfind\s+the\s+(minimum|maximum)\b", low)
    if not m:
        return None
    if not re.search(r"\ba\s*<\s*b\b", low):
        return None  # the explicit unsigned-comparison cue both twins state
    kind = m.group(1)
    if len(outs) != 1:
        return None
    on, ow = outs[0]
    # all inputs equal width == output width, count >= 2.
    if len(ins) < 2:
        return None
    w0 = ins[0][1]
    if any(w != w0 for _, w in ins) or w0 != ow:
        return None
    op = "<" if kind == "minimum" else ">"
    innames = _names(ins)
    lines = [f"    {on} = {innames[0]};"]
    for nm in innames[1:]:
        # update if this input is more-extreme than the running result.
        cmp = ">" if kind == "minimum" else "<"
        lines.append(f"    if ({on} {cmp} {nm}) {on} = {nm};")
    body = ["    always @(*) begin"] + ["    " + l for l in lines] + ["    end"]
    return "\n".join(
        [f"// program-SOLVED {kind}-of-N comparator; deterministic."]
        + _header(top, ins, outs, out_reg=True) + body + ["endmodule", ""])


# --------------------------------------------------------------------------- #
# S1 — explicit input-value -> output-value case map                          #
# --------------------------------------------------------------------------- #
# A `Vi | Oi` table OR a prose list "if the input is V1, V2, ... the output will be
# O1, O2, ... respectively". One multi-bit input drives one (or a couple of) outputs.


# --------------------------------------------------------------------------- #
# S4 — per-bit neighbour vector relations                                     #
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# S5 — one-hot FSM next-state by inspection                                   #
# --------------------------------------------------------------------------- #
_ARROW = re.compile(
    r"^\s*([A-Za-z]\w*)\s*\(\s*[01]\s*\)\s*--\s*([01])\s*-->\s*([A-Za-z]\w*)\s*$",
    re.M)


# --------------------------------------------------------------------------- #
# S6 — dual/triple-implementation primitive (assign + always)                 #
# --------------------------------------------------------------------------- #
def _dual_impl(text: str, ins: List[Port], outs: List[Port],
               top: str) -> Optional[str]:
    low = text.lower()
    procedural = re.findall(r"\bprocedural\s+([a-z]+)\s+statement", low)
    if any(kind != "if" for kind in procedural):
        return None
    procedural_if = "if" in procedural
    if not (re.search(r"assign\s+statement", low) and
            (re.search(r"always\s+block", low) or procedural_if)):
        return None
    expr: Optional[str] = None
    mux_if: Optional[Tuple[str, str, str]] = None
    innames = _names(ins)

    mm = re.search(r"choose\s+(\w+)\s+if\s+both\s+(\w+)\s+and\s+(\w+)\s+are\s+true.*?"
                   r"otherwise[, ]+choose\s+(\w+)", low, re.S)
    if mm:
        bsel, s1, s2, asel = mm.groups()
        nmap = {n.lower(): n for n in innames}
        if all(x in nmap for x in (bsel, s1, s2, asel)):
            mux_if = (f"{nmap[s1]} & {nmap[s2]}", nmap[bsel], nmap[asel])
            expr = f"({mux_if[0]}) ? {mux_if[1]} : {mux_if[2]}"

    if expr is None:
        gm = re.search(r"\b(and|or|xor|nand|nor|xnor)\s+gate\b", low)
        scal = [n for n, w in ins if w == 1 and n.lower() not in _SEQ_PORTS]
        if gm and len(scal) == 2:
            opmap = {"and": ("&", False), "or": ("|", False), "xor": ("^", False),
                     "nand": ("&", True), "nor": ("|", True), "xnor": ("^", True)}
            op, inv = opmap[gm.group(1)]
            inner = f"{scal[0]} {op} {scal[1]}"
            expr = f"~({inner})" if inv else inner

    if expr is None:
        return None
    if procedural_if and mux_if is None:
        return None

    assign_outs, comb_outs, ff_outs = [], [], []
    for on, ow in outs:
        if ow != 1:
            return None
        l = on.lower()
        if "ff" in l or "always_ff" in l or l.endswith("_ff"):
            ff_outs.append(on)
        elif "assign" in l:
            assign_outs.append(on)
        elif "always" in l or "comb" in l:
            comb_outs.append(on)
        else:
            return None
    if ff_outs:
        # a clocked output makes this the sequential path — out of scope here.
        return None
    if not assign_outs or not comb_outs:
        return None
    body = [f"    assign {on} = {expr};" for on in assign_outs]
    for on in comb_outs:
        if procedural_if:
            condition, true_value, false_value = mux_if
            body.append(f"    always @(*) begin\n        if ({condition})\n"
                        f"            {on} = {true_value};\n        else\n"
                        f"            {on} = {false_value};\n    end")
        else:
            body.append(f"    always @(*) {on} = {expr};")
    plines = [_decl(n, w, "input") for n, w in ins]
    for on, ow in outs:
        d = "output reg" if on in comb_outs else "output"
        plines.append(f"    {d} {on}" if ow == 1 else f"    {d} [{ow-1}:0] {on}")
    hdr = [f"module {top} (", ",\n".join(plines), ");"]
    return "\n".join(
        ["// program-SOLVED dual-implementation primitive (assign + always); deterministic."]
        + hdr + body + ["endmodule", ""])


# --------------------------------------------------------------------------- #
# S7 — wire connection list                                                    #
# --------------------------------------------------------------------------- #
def _wire_connections(text: str, ins: List[Port], outs: List[Port],
                      top: str) -> Optional[str]:
    low = text.lower()
    if not re.search(r"behaves?\s+like\s+wires?\b", low):
        return None
    in_names = {n for n, _ in ins}
    out_names = {n for n, _ in outs}
    if any(w != 1 for _, w in ins) or any(w != 1 for _, w in outs):
        return None
    # connection lines `src -> dst`.
    conns: Dict[str, str] = {}
    for m in re.finditer(r"(\w+)\s*->\s*(\w+)", text):
        src, dst = m.group(1), m.group(2)
        if src not in in_names or dst not in out_names:
            return None
        if dst in conns:
            return None  # an output driven twice is a contradiction
        conns[dst] = src
    if set(conns) != out_names:
        return None  # every output must be wired exactly once
    body = [f"    assign {{{', '.join(n for n, _ in outs)}}} = "
            f"{{{', '.join(conns[n] for n, _ in outs)}}};"]
    return "\n".join(
        ["// program-SOLVED wire connection list; deterministic."]
        + _header(top, ins, outs) + body + ["endmodule", ""])


# --------------------------------------------------------------------------- #
# S9 — per-output "OR of N-input AND gates over named inputs"                  #
# --------------------------------------------------------------------------- #
# The prose explicitly writes each output as a two-level AND-OR network over the
# DECLARED scalar inputs, naming every operand:
#   "p1y should be the OR of two 3-input AND gates: one that ANDs p1a, p1b, and
#    p1c, and the second that ANDs p1d, p1e, and p1f."
# This is a fully-pinned boolean function (no chip-name reliance — we read the
# operand lists, not the chip number). Each output drives exactly one such sentence.
def _and_clauses(seg: str) -> List[str]:
    """Split a segment into its individual 'ANDs <list>' clauses. Each clause runs
    from an 'ANDs' token up to (but not into) the NEXT 'ANDs' token or a sentence
    end. Robust to the 'one that ANDs ..., and the second that ANDs ...' phrasing."""
    # the VERB form "ANDs <list>" (note the 's'); the noun "AND gates" is NOT a clause
    # start, so we require the trailing 's' on the verb.
    verb = re.compile(r"(?i)\bANDs\b")
    starts = [m.start() for m in verb.finditer(seg)]
    if not starts:
        return []
    clauses = []
    for i, s in enumerate(starts):
        # body begins right after the ANDs token.
        body_start = verb.match(seg[s:]).end() + s
        # clause ends at the next ANDs, or at a sentence boundary, whichever first.
        end = starts[i + 1] if i + 1 < len(starts) else len(seg)
        sub = seg[body_start:end]
        # cut off any trailing connector phrase that introduces the next gate.
        sub = re.split(r"(?i),?\s*and\s+the\s+(?:second|other|next)\b", sub)[0]
        sub = re.split(r"[.;]", sub)[0]
        clauses.append(sub)
    return clauses


def _and_operands(seg: str, in_names: set) -> Optional[List[str]]:
    """Extract the operand identifiers in an 'ANDs x, y, and z' clause; all must be
    declared inputs and there must be >= 2 of them, with NO foreign token between."""
    seg = seg.strip().rstrip(",.;")
    toks = re.findall(r"\b\w+\b", seg)
    ops = [t for t in toks if t in in_names]
    # the clause must contain ONLY input identifiers + the connective word "and".
    junk = [t for t in toks if t not in in_names and t.lower() != "and"]
    if junk or len(ops) < 2:
        return None
    return ops


def _or_of_ands(text: str, ins: List[Port], outs: List[Port],
                top: str) -> Optional[str]:
    low = text.lower()
    # require the explicit two-level "OR of ... AND gates" framing.
    if "or of" not in low or "and gate" not in low:
        return None
    in_names = {n for n, _ in ins}
    if any(w != 1 for _, w in ins) or any(w != 1 for _, w in outs):
        return None
    if not outs:
        return None
    out_names = [o for o, _ in outs]
    # the body of the prompt where each output is defined: find every occurrence of
    # "<out> ... OR of ... AND gates: <clauses>" and slice it up to (but not into) the
    # NEXT output's definition. Each output must be defined exactly once.
    # Collect (position, out) for each "<out>" that is followed by an "OR of" within
    # the same clause.
    defs: List[Tuple[int, str]] = []
    for on in out_names:
        found = False
        for m in re.finditer(r"\b" + re.escape(on) + r"\b", text):
            # the DEFINING occurrence is the one followed (within a short window) by
            # the "OR of" phrasing — port-list mentions are skipped. Whitespace
            # (incl. line wraps) in the window is collapsed before the check.
            tail = re.sub(r"\s+", " ", text[m.end():m.end() + 40]).lower()
            if "or of" in tail:
                defs.append((m.start(), on))
                found = True
                break
        if not found:
            return None
    if len(defs) != len(out_names):
        return None
    defs.sort()
    assigns: Dict[str, str] = {}
    for i, (pos, on) in enumerate(defs):
        end = defs[i + 1][0] if i + 1 < len(defs) else len(text)
        seg = text[pos:end]
        if "or of" not in re.sub(r"\s+", " ", seg).lower():
            return None
        clauses = _and_clauses(seg)
        if len(clauses) < 2:
            return None
        terms = []
        for clause in clauses:
            ops = _and_operands(clause, in_names)
            if ops is None:
                return None
            terms.append("&{" + ", ".join(ops) + "}")
        assigns[on] = " | ".join(terms)
    if set(assigns) != set(out_names):
        return None
    body = [f"    assign {on} = {assigns[on]};" for on, _ in outs]
    return "\n".join(
        ["// program-SOLVED OR-of-AND-gates per-output network; deterministic."]
        + _header(top, ins, outs) + body + ["endmodule", ""])


# --------------------------------------------------------------------------- #
# S10 — pairwise-equality vector from an explicit per-bit `~X ^ Y` example     #
# --------------------------------------------------------------------------- #
# "compute all N*N pairwise one-bit comparisons ... 1 if the two bits are equal.
#  Example: out[24] = ~a ^ a; out[23] = ~a ^ b; ... out[0] = ~e ^ e."
# The examples pin the bit ordering: out[k] = ~OUTER(k) ^ INNER(k) where OUTER runs
# slowest over the M scalar inputs (a..e) from the high output bit down, INNER fastest.
def _pairwise_equality(text: str, ins: List[Port], outs: List[Port],
                       top: str) -> Optional[str]:
    low = text.lower()
    if "pairwise" not in low or "comparison" not in low:
        return None
    if len(outs) != 1:
        return None
    on, ow = outs[0]
    scal = [n for n, w in ins if w == 1]
    M = len(scal)
    if M < 2 or ow != M * M:
        return None
    # the equality semantics must be stated and the ~X^Y example present.
    if not re.search(r"\b1\b[^.]*\bequal\b", low):
        return None
    exs = re.findall(r"out\[\s*(\d+)\s*\]\s*=\s*~\s*(\w+)\s*\^\s*(\w+)", text)
    if len(exs) < 3:
        return None
    # verify the example matches the canonical outer/inner ordering BEFORE emitting.
    order = scal  # declared order a, b, c, d, e
    def expected(k: int) -> Tuple[str, str]:
        idx = (M * M - 1) - k          # 0 at the top (out[M*M-1]) .. M*M-1 at out[0]
        return order[idx // M], order[idx % M]
    for ks, x, y in exs:
        k = int(ks)
        if not (0 <= k < M * M):
            return None
        ex_x, ex_y = expected(k)
        if x != ex_x or y != ex_y:
            return None
    outer = "{" + ", ".join(f"{{{M}{{{n}}}}}" for n in order) + "}"
    inner = "{" + str(M) + "{" + ", ".join(order) + "}}"
    body = [f"    assign {on} = ~{outer} ^ {inner};"]
    return "\n".join(
        ["// program-SOLVED pairwise-equality vector (example-pinned ordering); deterministic."]
        + _header(top, ins, outs) + body + ["endmodule", ""])


def _d_latch(text: str, ins: List[Port], outs: List[Port],
             top: str) -> Optional[str]:
    low = text.lower()
    if not re.search(r"\bd\s*latch\b", low):
        return None
    if not re.search(r"always\s+block", low) or not re.search(r"active[- ]high", low):
        return None
    if len(outs) != 1 or any(w != 1 for _, w in outs):
        return None
    # identify the enable input (ena/en/enable/g/gate) and the data input.
    en = None
    data = None
    for n, w in ins:
        if w != 1:
            return None
        l = n.lower()
        if l in ("ena", "en", "enable", "g", "gate", "le"):
            en = n
        elif l in ("d", "data", "din"):
            data = n
    if en is None or data is None or len(ins) != 2:
        return None
    out_name = outs[0][0]
    body = [f"    always_latch if ({en}) {out_name} = {data};"]
    return "\n".join(
        ["// program-SOLVED transparent D latch (explicit, intentional); deterministic."]
        + _header(top, ins, outs, out_reg=True) + body + ["endmodule", ""])


_SHAPES = (
    _pairwise_equality,      # S10 — N*N pairwise-equality vector (example-pinned)
    _min_max,                # S2 — minimum/maximum of N
    _or_of_ands,             # S9 — per-output OR of named-input AND gates
    _dual_impl,              # S6 — assign + always dual
    _wire_connections,       # S7 — wire connection list
    _d_latch,                # S11 — explicit transparent D latch
)


def synth(prompt_text: str, top: str = "TopModule") -> Optional[str]:
    if not prompt_text or not prompt_text.strip():
        return None
    ins, outs = _pp.parse_ports(prompt_text)
    if not ins or not outs:
        return None
    seq = _is_sequential(ins, prompt_text)
    waveform = bool(_WAVEFORM_GUARD.search(prompt_text))
    kmap = bool(_KMAP_CUE.search(prompt_text))
    for shape in _SHAPES:
        # the one-hot FSM shape is the ONLY one allowed to see clocked-FSM prose
        # (its ports are y/w, purely combinational next-state logic); it derives the
        # next-state by inspection, not the state register. Every other shape SKIPs
        # on any sequential / waveform / K-map cue (those are other paths' territory).
        if shape is _onehot_fsm_nextstate:
            if waveform or kmap:
                continue
        else:
            if seq or waveform or kmap:
                continue
        try:
            rtl = shape(prompt_text, ins, outs, top)
        except Exception:
            rtl = None
        if rtl:
            return rtl
    return None


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True, help="path to the spec prompt .txt")
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not an unambiguously-specified advanced-combinational spec",
              file=sys.stderr)
        sys.exit(1)
    print(rtl)
