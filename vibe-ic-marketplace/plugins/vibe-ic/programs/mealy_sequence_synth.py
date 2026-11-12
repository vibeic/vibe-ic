#!/usr/bin/env python3
"""Emit input-specified Mealy transition structures, or return None."""
from __future__ import annotations

# --- sibling-import path (vibe-ic#2104) ------------------------------------
# `programs/` is a flat directory whose modules import each other by BARE
# name. Python puts a file's own directory on `sys.path` only when that file
# is run as `__main__`; under `importlib.util.spec_from_file_location` — how
# the gates, the wiring audit and much of the suite load a program — it does
# not, so every bare sibling import below raises ModuleNotFoundError. Measured
# on the base tree: 454 of the 1385 top-level programs died that way. Restore
# the condition the file is written for. Idempotent, and the same shape the
# sibling programs that already carry it use.
import os as _os                                                    # noqa: E402
import sys as _sys                                                  # noqa: E402

if _os.path.dirname(_os.path.abspath(__file__)) not in _sys.path:
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
# ---------------------------------------------------------------------------

import re

from _prose_polarity import LINE_END_BREAKS, is_denied, sentence_scope
from fsm_prose_synth import _parse_onehot_map
from port_parser import parse_ports as _parse_ports


# --------------------------------------------------------------------------- #
# Ports (shared reader — bullet form OR Verilog module header).
# --------------------------------------------------------------------------- #
def _is_moore(prompt: str) -> bool:
    """A prompt that NAMES itself Moore is not ours — the Moore solver owns it.

    POLARITY (vibe-ic#712), and here the reader is a PREDICATE rather than a
    value extractor -- no widening of a write-shape census would ever reach it,
    and the harm is the same. Measured:

        "The detector is not a Moore machine; it is Mealy."  -> True

    A prompt that explicitly REFUSES Moore was handed to the Moore solver, so
    the wrong machine gets synthesised from a document that says so plainly.
    """
    for m in re.finditer(
            r"\bMoore[-\s]?type\b|\bMoore\b\s+(?:finite|state|machine|FSM)",
            prompt, re.I):
        lo, hi = sentence_scope(prompt, m.start(), m.end(),
                                extra_breaks=LINE_END_BREAKS)
        if is_denied(prompt[lo:hi]):
            continue
        return True
    return False


def _says_mealy(prompt: str) -> bool:
    return bool(re.search(r"\bMealy\b", prompt, re.I))


# --------------------------------------------------------------------------- #
# Reset (shared semantics with the Moore solver; for the TABLE form we also need a
# named reset STATE, parsed here too).
# --------------------------------------------------------------------------- #
def _parse_reset_level(prompt: str):
    """Return (is_async, active_high) or None — fully-specified sync/async + level."""
    # "asynchronous" CONTAINS "synchronous": match on a word boundary.
    is_async = bool(re.search(r"\basynchronous", prompt, re.I))
    is_sync = bool(re.search(r"\bsynchronous", prompt, re.I))
    if is_async == is_sync:
        return None
    active_low = bool(re.search(r"active[-\s]?low|reset\s+(?:is\s+)?(?:active\s+)?low",
                                prompt, re.I))
    active_high = bool(re.search(r"active[-\s]?high|reset\s+if\s+high|reset\s+(?:is\s+)?high",
                                 prompt, re.I))
    # an async reset given as "positive/negative edge triggered" fixes the level
    if not active_high and not active_low and is_async:
        if re.search(r"positive[-\s]edge[-\s]?triggered\s+asynchronous", prompt, re.I):
            active_high = True
        elif re.search(r"negative[-\s]edge[-\s]?triggered\s+asynchronous", prompt, re.I):
            active_low = True
    if active_low == active_high:
        return None
    return is_async, active_high


def _parse_reset_state(prompt: str, known):
    """Return the UNIQUE named reset state (for the table form), or None."""
    targets = []
    # soft-wraps the reset clause ("Resets into\nstate A and ..."), so the "into
    # state X" target lives on the next physical line. The UNIQUE-target guard below
    # still SKIPs if two different reset states are named.
    for m in re.finditer(r"resets?\b([^.]*)", prompt, re.I):
        for t in re.finditer(r"\b(?:into|to)\s+state\s+(\w+)", m.group(1), re.I):
            if t.group(1) in known:
                targets.append(t.group(1))
    for m in re.finditer(r"\breset\s+state\s+is\s+(\w+)", prompt, re.I):
        if m.group(1) in known:
            targets.append(m.group(1))
    if len(set(targets)) != 1:
        return None
    return targets[0]


# --------------------------------------------------------------------------- #
# FORM (a): Mealy transition+output table  `state --in=V (out=V)--> next`
# --------------------------------------------------------------------------- #
# Accept the bare twin too: `A --0 (1)--> B`. The output annotation is REQUIRED on
# the transition (that is what makes it Mealy); the `x=` / `z=` names are optional.
_MEALY_ARROW_RE = re.compile(
    r"^\s*(\w+)\s*--\s*"
    r"(?:[A-Za-z_]\w*\s*=\s*)?([01])\s*"          # input value (named or bare)
    r"\(\s*(?:[A-Za-z_]\w*\s*=\s*)?([01])\s*\)\s*"  # (output value) on the transition
    r"-->\s*(\w+)", re.M)


def _parse_mealy_table(prompt: str):
    """Return (states, trans, mout) or None.
      trans[s][inval] = next_state
      mout[s][inval]  = output bit       (Mealy: output indexed by state AND input)
    Complete = every state has both in=0 and in=1; all next-states known.
    """
    trans, mout, states = {}, {}, []
    for m in _MEALY_ARROW_RE.finditer(prompt):
        s, i, o, nx = m.groups()
        if s not in states:
            states.append(s)
        td = trans.setdefault(s, {})
        od = mout.setdefault(s, {})
        if i in td and td[i] != nx:                 # conflicting next-state -> SKIP
            return None
        if i in od and od[i] != int(o):             # conflicting output cell -> SKIP
            return None
        td[i] = nx
        od[i] = int(o)
    if len(states) < 2:
        return None
    known = set(states)
    for s in states:
        if set(trans.get(s, {}).keys()) != {"0", "1"}:        # incomplete -> SKIP
            return None
        if set(mout.get(s, {}).keys()) != {"0", "1"}:
            return None
        if any(nx not in known for nx in trans[s].values()):  # unknown next -> SKIP
            return None
    return states, trans, mout


# --------------------------------------------------------------------------- #
# FORM (b): stated bit-sequence detector -> KMP prefix-matching Mealy FSM.
# --------------------------------------------------------------------------- #
def _parse_target_sequence(prompt: str):
    """Return the unique stated binary target string (e.g. '101'), or None."""
    seqs = set()
    # quoted form: the sequence "101"
    for m in re.finditer(r"sequence\s+[\"']([01]{2,})[\"']", prompt, re.I):
        seqs.add(m.group(1))
    # unquoted forms: 'sequence 1101', 'searches for the sequence 1101',
    # 'pattern 1101', 'recognizes ... 1101'. Require ≥2 bits and a word boundary so a
    # lone '1'/'0' (a logic level) is never mistaken for a target.
    for m in re.finditer(r"(?:sequence|pattern)\b[^.\n0-9]*?\b([01]{2,})\b", prompt, re.I):
        seqs.add(m.group(1))
    if len(seqs) != 1:
        return None
    return next(iter(seqs))


def _overlap_mode(prompt: str):
    """Return True (overlapping) / False (non-overlapping) / None (unstated)."""
    ov = bool(re.search(r"overlap", prompt, re.I))
    nonov = bool(re.search(r"non[-\s]?overlap|no[nt][-\s]?overlapping|without\s+overlap",
                           prompt, re.I))
    if nonov:
        return False
    if ov:
        return True
    return None


def _kmp_failure(pat: str):
    """Standard KMP failure function: f[i] = length of the longest proper prefix of
    pat[:i] that is also a suffix of pat[:i]."""
    n = len(pat)
    f = [0] * (n + 1)
    k = 0
    for i in range(1, n):
        while k > 0 and pat[i] != pat[k]:
            k = f[k]
        if pat[i] == pat[k]:
            k += 1
        f[i + 1] = k
    return f


def _build_sequence_fsm(pat: str, overlapping: bool):
    """Deterministic prefix-matching automaton.

    States 0..L-1 where L=len(pat); state j == "the last j input bits equal
    pat[:j], and j is the longest such matched prefix". From state j on input bit b:
      - if j < L-1: advance via the KMP automaton to delta(j, b); output 0.
      - if j == L-1 (one bit short of a full match):
          * if b == pat[L-1]  -> FULL MATCH this cycle => Mealy output z = 1.
              overlapping  : next state = automaton-step from the matched prefix
                             (== delta over the KMP overlap), computed below.
              non-overlap. : next state = 0  (the whole matched window is consumed
                             and not reused — textbook non-overlapping convention).
          * else (b != pat[L-1]) -> no match, output 0, next = delta(j, b).
    Returns (out[j][b], nxt[j][b]) dicts over j in 0..L-1, b in '0','1'.
    """
    f = _kmp_failure(pat)
    L = len(pat)

    def delta(j: int, b: str) -> int:
        # KMP automaton transition from a matched-prefix length j (0<=j<=L) on bit b,
        # NOT allowing j to reach L here (callers cap at the recognizer states).
        while j > 0 and b != pat[j]:
            j = f[j]
        if b == pat[j]:
            j += 1
        return j

    out, nxt = {}, {}
    for j in range(L):
        out[j], nxt[j] = {}, {}
        for b in ("0", "1"):
            if j == L - 1 and b == pat[L - 1]:
                # full match completes on this (state, input) -> Mealy assert
                out[j][b] = 1
                if overlapping:
                    # longest prefix that is a suffix of the full match, then we are
                    # already AT that overlap (the matched bit is consumed): the next
                    # state is f[L] capped into recognizer states.
                    nxt[j][b] = min(f[L], L - 1)
                else:
                    # non-overlapping: the whole matched window is consumed — restart
                    # the recognizer at the empty-prefix state (textbook
                    # non-overlapping convention; the matched bits are not reused).
                    nxt[j][b] = 0
            else:
                out[j][b] = 0
                nxt[j][b] = min(delta(j, b), L - 1)
    return out, nxt


def _is_latching_output(prompt: str) -> bool:

    return bool(re.search(
        r"\b(?:forever|until\s+reset)\b", prompt, re.I)) and bool(
        re.search(r"\bset\b|\bassert(?:ed)?\b|\bstays?\b|\bremain", prompt, re.I))


# --------------------------------------------------------------------------- #
# Emission
# --------------------------------------------------------------------------- #
def _emit(top, clk, rst, in_name, out_name, states, trans, mout,
          reset_state, level, encoding=(None, None)):
    """Common RTL skeleton for both forms (state reg + Mealy comb output + comb
    next-state), sharing binary code selection and transition/output rendering."""
    code, w = encoding
    if code is None:
        code = dict(zip(states, range(len(states))))
        w = max(1, max(code.values()).bit_length())
    reset_idx = code[reset_state]
    is_async, active_high = level
    rst_lvl = rst if active_high else f"!{rst}"
    edge = f"posedge {clk}" + (
        f" or {'posedge' if active_high else 'negedge'} {rst}" if is_async else "")
    port_lines = [f"input {clk}", f"input {rst}", f"input {in_name}",
                  f"output reg {out_name}"]
    lines = [
        "// program-SOLVED Mealy FSM; encoding follows the declared constraint.",
        f"module {top}(",
        "    " + ",\n    ".join(port_lines),
        ");",
        f"    localparam SW = {w};",
    ]
    for s in states:
        lines.append(f"    localparam [{w-1}:0] S_{s} = {w}'d{code[s]};")
    lines += [f"    reg [{w-1}:0] state, nstate;",
              "    // next-state (depends on state and input)",
              "    always @(*) begin",
              "        case (state)"]
    lines += [f"            S_{s}: nstate = {in_name} ? S_{trans[s]['1']} : S_{trans[s]['0']};"
              for s in states]
    lines += [f"            default: nstate = {w}'d{reset_idx};",
              "        endcase",
              "    end",
              "    // state register",
              f"    always @({edge}) begin",
              f"        if ({rst_lvl}) state <= {w}'d{reset_idx};",
              "        else state <= nstate;",
              "    end",
              "    // Mealy output (depends on state AND input)",
              "    always @(*) begin",
              "        case (state)"]
    lines += [f"            S_{s}: {out_name} = {in_name} ? 1'b{mout[s]['1']} : 1'b{mout[s]['0']};"
              for s in states]
    lines += [f"            default: {out_name} = 1'b0;",
              "        endcase",
              "    end",
              "endmodule", ""]
    return "\n".join(lines)


def _free_onehot_map(prompt, states):
    """Choose codes only for a bare class constraint on our OWN state register.

    Every named-state occurrence must belong to the already parsed complete
    table or reset. Unparsed state annotations remain a handoff, regardless of
    the verb or literal syntax used; the external-state decoder stays strict.
    """
    remaining = prompt
    for match in reversed(list(_MEALY_ARROW_RE.finditer(prompt))):
        tail = prompt[match.end():].split('\n', 1)[0]
        if tail.strip():
            return None
        remaining = remaining[:match.start()] + remaining[match.end():]
    clauses = [" ".join(s.split()) for s in re.split(r"[.;]", remaining)
               if re.search(r"encod|one[-\s]+hot", s, re.I)]
    if len(clauses) != 1 or not re.fullmatch(
            r"(?:use|implement(?: in (?:SystemVerilog|Verilog))? using) "
            r"(?:a |an )?one[-\s]+hot (?:state )?encoding", clauses[0], re.I):
        return None
    names = '|'.join(re.escape(s) for s in states)
    parts = re.split(r'([.;])', remaining)
    for index, part in enumerate(parts):
        reset = re.fullmatch(
            r'(?:resets? (?:into|to) state|reset state is) (\w+)'
            r'(?: and (?:the )?reset is (?:asynchronous|synchronous) active[- ](?:high|low))?',
            ' '.join(part.split()), re.I)
        if reset:
            if reset[1] not in states:
                return None
            parts[index] = ''
    remaining = ''.join(parts)
    if re.search(r'\breset\w*\b[^.;]*\b(?:into|to)\s+state\b|\breset\s+state\s+is\b',
                 remaining, re.I):
        return None
    if re.search(rf"\b(?:{names})\b", remaining) or re.search(
            r"\bstate\s*\[|\bcorrespond\w*|\bcodes?\b|\b(?:width|bitmask|LSB|MSB)\b"
            r"|\b(?:least|most)[-\s]+significant\s+bit\b|\bbit\s+(?:position\s+)?\d+\b"
            r"|\b\w+\s*[:=]\s*(?:\d+|0[bBxX])", remaining, re.I):
        return None
    return {s: 1 << k for k, s in enumerate(states)}, len(states)


def _synth_table(prompt, top, clk, rst, in_name, out_name, level):
    parsed = _parse_mealy_table(prompt)
    if parsed is None:
        return None
    states, trans, mout = parsed
    known = set(states)
    reset_state = _parse_reset_state(prompt, known)
    if reset_state is None:
        return None
    encoding = _parse_onehot_map(prompt, states, codes=True)
    if encoding is None:
        encoding = _free_onehot_map(prompt, states)
    if encoding is None:
        return None
    return _emit(top, clk, rst, in_name, out_name, states, trans, mout,
                 reset_state, level, encoding)


def _synth_sequence(prompt, top, clk, rst, in_name, out_name, level):
    if _is_latching_output(prompt):           # 'forever/until reset' -> not Mealy
        return None
    pat = _parse_target_sequence(prompt)
    overlapping = _overlap_mode(prompt)
    if pat is None or len(pat) < 2 or overlapping is None:
        return None
    return _emit_sequence(top, clk, rst, in_name, out_name, pat, overlapping, level)


def _emit_sequence(top, clk, rst, in_name, out_name, pat, overlapping, level):
    out, nxt = _build_sequence_fsm(pat, overlapping)
    states = [f"P{j}" for j in range(len(pat))]
    trans = {f"P{j}": {b: f"P{k}" for b, k in row.items()} for j, row in nxt.items()}
    mout = {f"P{j}": row for j, row in out.items()}
    return _emit(top, clk, rst, in_name, out_name, states, trans, mout, states[0], level)


def _fsm_ports(ins, outs):
    if not ins or len(outs) != 1 or outs[0][1] != 1:
        return None
    out_name = outs[0][0]
    names = [n for n, _ in ins]
    clk = next((n for n in names if n.lower() in ("clk", "clock")), None)
    rst = next((n for n in names
                if "reset" in n.lower()
                or n.lower() in ("rst", "rst_n", "arst", "areset", "aresetn", "resetn")),
               None)
    if not clk or not rst:
        return None
    # any non-clk/non-reset multi-bit port would be silently dropped -> SKIP
    if any(w != 1 for n, w in ins if n not in (clk, rst)):
        return None
    fsm_ins = [n for n, w in ins if w == 1 and n not in (clk, rst)]
    if len(fsm_ins) != 1:                     # Mealy table/sequence is a single 1-bit input
        return None
    return clk, rst, fsm_ins[0], out_name



def synth(prompt_text: str, top: str = "TopModule"):
    from dff_edge_synth import _clock_edge
    if _clock_edge(prompt_text) != "posedge":
        return None
    if _is_moore(prompt_text):                # never steal a Moore problem
        return None
    ins, outs = _parse_ports(prompt_text)
    ports = _fsm_ports(ins, outs)
    if ports is None:
        return None
    clk, rst, in_name, out_name = ports

    level = _parse_reset_level(prompt_text)
    if level is None:
        return None

    # FORM (a): explicit Mealy transition+output table wins (it is fully determined).
    rtl = _synth_table(prompt_text, top, clk, rst, in_name, out_name, level)
    if rtl is not None:
        return rtl
    # FORM (b): stated target sequence + stated overlap semantics + Mealy output.
    # require the prompt to actually call itself Mealy OR clearly be a Mealy pulse
    # detector (the output asserts on the completing input, never a latched 'forever'
    # output — that latch case is excluded inside _synth_sequence / _is_latching_output).
    if not _says_mealy(prompt_text):
        return None
    rtl = _synth_sequence(prompt_text, top, clk, rst, in_name, out_name, level)
    if rtl is not None:
        return rtl
    return None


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
        print("SKIP: not a fully-specified Mealy FSM / sequence detector", file=sys.stderr)
        sys.exit(1)
    print(rtl)
