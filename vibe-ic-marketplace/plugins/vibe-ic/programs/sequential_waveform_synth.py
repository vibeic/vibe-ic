#!/usr/bin/env python3
"""Complete multi-bit relations and unambiguous storage connections from waveforms."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Reuse the shared port reader and the binary-table helpers (single source of truth).
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import waveform_truth_table_synth as _wtt  # noqa: E402  parse_ports
import waveform_table_conformance_check as _wtc  # noqa: E402  CLOCK_NAMES

CLOCK_NAMES = _wtc.CLOCK_NAMES

# A timestamp-led waveform data row: "<digits>ns <vals...>".
_TS_RE = re.compile(r"^\d+ns$", re.IGNORECASE)
_HEXVAL_RE = re.compile(r"^[0-9a-fA-F]+$")
_BINX_RE = re.compile(r"^[01xzXZ]$")


# --------------------------------------------------------------------------- #
# Shared raw-table reader (keeps the literal cell STRINGS — binary helpers cast
# to 0/1 and so cannot carry a multi-bit hex value or a symbolic port letter).
# --------------------------------------------------------------------------- #
def _read_raw_table(prompt: str) -> Optional[Tuple[List[str], List[Tuple[int, List[str]]]]]:
    """(cols_lower, rows) where each row is (time_ns:int, [cell strings]).
    Reads from the `time ...` header to the first non-data line. Returns the
    cells VERBATIM (lower-cased) so a caller can decide hex vs symbolic vs binary.
    None if no parseable timestamped table is present."""
    lines = prompt.splitlines()
    hdr = next((i for i, ln in enumerate(lines)
                if ln.split() and ln.split()[0].lower() == "time"), None)
    if hdr is None:
        return None
    cols = [x.lower() for x in lines[hdr].split()]
    width = len(cols)
    rows: List[Tuple[int, List[str]]] = []
    for ln in lines[hdr + 1:]:
        t = ln.split()
        if not t:
            if rows:
                break
            continue
        if not _TS_RE.match(t[0]):
            if rows:
                break
            continue
        if len(t) != width:
            # A timestamp-led row of the WRONG arity is a truncation hazard: stop
            # (an SOP/LUT built on a truncated prefix is a wrong function).
            break
        rows.append((int(t[0][:-2]), [c.lower() for c in t[1:]]))
    return (cols, rows) if rows else None


def _all_table_rows_clean(prompt: str, n_parsed: int, width: int) -> bool:
    """True only when EVERY timestamp-led line in the table region is a clean
    `<ts>ns <width-1 cells>` row — i.e. nothing was silently dropped. Mirrors the
    binary solvers' truncation guard so a multi-bit synth can't emit over a prefix."""
    lines = prompt.splitlines()
    hdr = next((i for i, ln in enumerate(lines)
                if ln.split() and ln.split()[0].lower() == "time"), None)
    if hdr is None:
        return False
    clean = 0
    started = False
    for ln in lines[hdr + 1:]:
        t = ln.split()
        if not t:
            if started:
                break
            continue
        looks_ts = bool(re.match(r"^\d+[a-z]*$", t[0], re.IGNORECASE))
        if not looks_ts:
            if started:
                break
            continue
        started = True
        ok = _TS_RE.match(t[0]) and len(t) == width
        if ok:
            clean += 1
        else:
            return False
    return clean == n_parsed


# --------------------------------------------------------------------------- #
# (b) multi-bit combinational LUT — one multi-bit input bus -> constant output
# --------------------------------------------------------------------------- #
def _is_combinational(prompt: str) -> bool:
    low = prompt.lower()
    if "combinational" not in low:
        return False
    # no clock / sequential idiom requested
    return not re.search(r"\b(sequential|posedge|negedge|clock(?:ed)?|flip[- ]?flop|"
                         r"register(?:ed)?|state machine|\bFSM\b)\b", low)


def _synth_multibit_lut(prompt: str, top: str) -> Optional[str]:
    if not _is_combinational(prompt):
        return None
    ports = _wtt.parse_ports(prompt)
    if not ports:
        return None
    raw = _read_raw_table(prompt)
    if not raw:
        return None
    cols, rows = raw
    width = len(cols)
    if not _all_table_rows_clean(prompt, len(rows), width):
        return None
    body = cols[1:]
    if any(c in CLOCK_NAMES for c in body):
        return None
    in_cols = [c for c in body if ports.get(c, ('', 0, ''))[0] == "input"]
    out_cols = [c for c in body if ports.get(c, ('', 0, ''))[0] == "output"]
    # exactly one multi-bit input selecting one multi-bit output; every column a port.
    if len(in_cols) != 1 or len(out_cols) != 1:
        return None
    if (len(in_cols) + len(out_cols)) != len(body) or any(p not in body for p in ports):
        return None
    a, q = in_cols[0], out_cols[0]
    aw, qw = ports[a][1], ports[q][1]
    if aw < 1 or qw < 2:
        return None  # a 1-bit output is the binary solver's; need a real LUT
    idx = {c: i for i, c in enumerate(body)}

    def _v(cell: str) -> Optional[int]:
        if cell in ("x", "z") or not _HEXVAL_RE.match(cell):
            return None
        return int(cell, 16)

    mp: Dict[int, int] = {}
    for _t, vals in rows:
        av, qv = _v(vals[idx[a]]), _v(vals[idx[q]])
        if av is None or qv is None:
            continue
        if av >= (1 << aw) or qv >= (1 << qw):
            return None  # a value wider than its declared port -> not this shape
        if av in mp and mp[av] != qv:
            return None  # same selector, two outputs -> not a function
        mp[av] = qv
    # the LUT must cover the ENTIRE selector space (every input value observed); an
    # unobserved entry would emit an unforced default -> SKIP.
    if len(mp) != (1 << aw) or not mp:
        return None

    decl = []
    for nm in body:
        d, w, orig = ports[nm]
        if nm == q:
            decl.append(f"    output reg [{w-1}:0] {orig}")
        else:
            decl.append(f"    {d:<6} [{w-1}:0] {orig}" if w > 1
                        else f"    {d:<6} {orig}")
    ao, qo = ports[a][2], ports[q][2]
    lines = [f"module {top} (", ",\n".join(decl), ");", "",
             "  always @(*)",
             f"    case ({ao})"]
    for av in sorted(mp):
        lines.append(f"      {aw}'h{av:x}: {qo} = {qw}'h{mp[av]:x};")
    lines += ["    endcase", "endmodule"]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# (c) symbolic mux — selector column + port-passthrough / literal outputs
# --------------------------------------------------------------------------- #
def _synth_symbolic_mux(prompt: str, top: str) -> Optional[str]:
    if not _is_combinational(prompt):
        return None
    ports = _wtt.parse_ports(prompt)
    if not ports:
        return None
    raw = _read_raw_table(prompt)
    if not raw:
        return None
    cols, rows = raw
    width = len(cols)
    if not _all_table_rows_clean(prompt, len(rows), width):
        return None
    body = cols[1:]
    if any(c in CLOCK_NAMES for c in body):
        return None
    in_cols = [c for c in body if ports.get(c, ('', 0, ''))[0] == "input"]
    out_cols = [c for c in body if ports.get(c, ('', 0, ''))[0] == "output"]
    if len(out_cols) != 1 or not in_cols:
        return None
    if (len(in_cols) + len(out_cols)) != len(body) or any(p not in body for p in ports):
        return None
    q = out_cols[0]
    qw = ports[q][1]
    idx = {c: i for i, c in enumerate(body)}
    inport_names = {ports[c][2].lower(): ports[c][2] for c in in_cols}

    # SYMBOLIC table: a cell is either a value letter that NAMES an input port (=that
    # port's value) or a literal hex constant. The shape is symbolic ONLY when at
    # least one input column is CONSTANT-symbolic (always equals its own port name) —
    # that is what tells us the letters are names, not numbers. (A pure-numeric table
    # is the LUT shape above.)  Identify exactly one VARYING selector column.
    const_sym, varying = [], []
    for c in in_cols:
        vals = {vals_[idx[c]] for _t, vals_ in rows}
        # drop pure x rows from consideration
        vals = {v for v in vals if v not in ("x", "z")}
        if not vals:
            return None
        if vals == {c}:                # always literally its own port-name letter
            const_sym.append(c)
        else:
            varying.append(c)
    if not const_sym or len(varying) != 1:
        return None
    sel = varying[0]
    selw = ports[sel][1]
    # the selector cells must be literal hex digits covering the FULL selector space.
    sel_vals = []
    for _t, vals in rows:
        cell = vals[idx[sel]]
        if cell in ("x", "z"):
            continue
        if not _HEXVAL_RE.match(cell) or len(cell) != 1:
            return None  # a multi-char / non-hex selector is out of envelope
        sel_vals.append(int(cell, 16))

    # build selector-value -> output expression (port passthrough OR literal const).
    mp: Dict[int, str] = {}
    for _t, vals in rows:
        scell = vals[idx[sel]]
        ocell = vals[idx[q]]
        if scell in ("x", "z") or ocell in ("x", "z"):
            continue
        sv = int(scell, 16)
        if ocell in inport_names:
            # passthrough: the output equals input-port `ocell`; widths must match.
            if ports[ocell][1] != qw:
                return None
            expr = inport_names[ocell]
        elif _HEXVAL_RE.match(ocell) and len(ocell) == 1:
            iv = int(ocell, 16)
            if iv >= (1 << qw):
                return None
            expr = f"{qw}'h{ocell}"
        else:
            return None  # neither a port nor a 1-digit hex literal -> SKIP
        if sv in mp and mp[sv] != expr:
            return None  # same selector, two expressions -> not a function
        mp[sv] = expr
    if not mp:
        return None
    # must cover the full selector space (so the emitted default is FORCED, not a
    # guess). The case covers the observed values; if a value of the selector space
    # is missing it must be subsumed by a UNANIMOUS default.
    observed = set(mp)
    full = set(range(1 << selw))
    missing = full - observed
    default_expr = None
    if missing:
        # every missing selector value must map to the SAME default to be forced.
        # We can only assert a default if the observed rows already show a repeated
        # tail value that the missing ones plainly continue; require the table to
        # observe the full space OR a clear unanimous high-tail default.
        tail_vals = {mp[v] for v in observed if v >= 4}  # heuristic-free: see below
        # FORCED-default rule: the table must observe a CONTIGUOUS low prefix 0..k-1
        # of distinct expressions and then a single repeated expression for ALL
        # remaining observed values; that repeated expression is the default.
        return _emit_symbolic_default(prompt, top, ports, body, sel, q, mp, selw, qw)
    # full coverage: a plain case with every value listed (no default needed).
    return _emit_symbolic_full(top, ports, body, sel, q, mp, selw, qw)


def _emit_symbolic_full(top, ports, body, sel, q, mp, selw, qw) -> Optional[str]:
    decl = _decl_ports(ports, body, q, qw)
    so, qo = ports[sel][2], ports[q][2]
    lines = [f"module {top} (", ",\n".join(decl), ");", "",
             "  always @(*)", f"    case ({so})"]
    for sv in sorted(mp):
        lines.append(f"      {selw}'h{sv:x}: {qo} = {mp[sv]};")
    lines += ["    endcase", "endmodule"]
    return "\n".join(lines) + "\n"


def _emit_symbolic_default(prompt, top, ports, body, sel, q, mp, selw, qw) -> Optional[str]:
    # FORCED default: the observed rows must show a contiguous prefix 0..k-1 of
    # DISTINCT expressions, then a SINGLE expression repeated for every observed
    # value >= k AND every selector value >= k must be observed (so the repeated
    # value is proven to hold across the whole tail, making the default forced).
    observed = sorted(mp)
    # find the prefix length k where expressions are all distinct
    k = 0
    seen = set()
    for v in observed:
        if v != k:
            break
        e = mp[v]
        if e in seen:
            break
        seen.add(e)
        k += 1
    if k == 0:
        return None
    tail = [v for v in observed if v >= k]
    if not tail:
        return None
    tail_exprs = {mp[v] for v in tail}
    if len(tail_exprs) != 1:
        return None  # tail not unanimous -> default not forced
    default_expr = next(iter(tail_exprs))
    # every selector value >= k must be observed (proves the default across the tail).
    if set(tail) != set(range(k, 1 << selw)):
        return None
    decl = _decl_ports(ports, body, q, qw)
    so, qo = ports[sel][2], ports[q][2]
    lines = [f"module {top} (", ",\n".join(decl), ");", "",
             "  always @(*)", f"    case ({so})"]
    for sv in range(k):
        lines.append(f"      {selw}'h{sv:x}: {qo} = {mp[sv]};")
    lines.append(f"      default: {qo} = {default_expr};")
    lines += ["    endcase", "endmodule"]
    return "\n".join(lines) + "\n"


def _decl_ports(ports, body, q, qw) -> List[str]:
    decl = []
    for nm in body:
        d, w, orig = ports[nm]
        if nm == q:
            decl.append(f"    output reg [{w-1}:0] {orig}" if w > 1
                        else f"    output reg {orig}")
        else:
            decl.append(f"    {d:<6} [{w-1}:0] {orig}" if w > 1
                        else f"    {d:<6} {orig}")
    return decl


# --------------------------------------------------------------------------- #
# (d) negedge-FF + transparent-latch split
# --------------------------------------------------------------------------- #
def _synth_negedge_ff_latch(prompt: str, top: str, *, with_contract=False):
    ports = _wtt.parse_ports(prompt)
    if not ports:
        return None
    raw = _read_raw_table(prompt)
    if not raw:
        return None
    cols, rows = raw
    width = len(cols)
    if not _all_table_rows_clean(prompt, len(rows), width):
        return None
    body = cols[1:]
    clk_cols = [c for c in body if c in CLOCK_NAMES]
    if len(clk_cols) != 1:
        return None
    clk = clk_cols[0]
    in_cols = [c for c in body if ports.get(c, ('', 0, ''))[0] == "input" and c not in CLOCK_NAMES]
    out_cols = [c for c in body if ports.get(c, ('', 0, ''))[0] == "output"]
    # the split shape: exactly ONE single-bit data input and exactly TWO single-bit
    # outputs (one negedge FF, one transparent latch). All ports 1-bit, every column
    # a declared port.
    if len(in_cols) != 1 or len(out_cols) != 2:
        return None
    if any(ports[c][1] != 1 for c in ([clk] + in_cols + out_cols)):
        return None
    if (len(in_cols) + len(out_cols) + 1) != len(body) or any(p not in body for p in ports):
        return None
    a = in_cols[0]
    idx = {c: i for i, c in enumerate(body)}

    def _b(cell: str) -> Optional[int]:
        if not _BINX_RE.match(cell) or cell.lower() in ("x", "z"):
            return None
        return int(cell)

    if (any(_b(v) is None for _, vals in rows for v in (vals[idx[clk]], vals[idx[a]]))
            or any(not _BINX_RE.fullmatch(v) for _, vals in rows for v in vals)
            or any(t <= prev for (prev, _), (t, _) in zip(rows, rows[1:]))):
        return None
    latches = [o for o in out_cols if _matches_transparent_latch(rows, idx, clk, a, o, _b)]
    if len(latches) != 1:
        return None
    latch_out = latches[0]
    ff_out = next(o for o in out_cols if o != latch_out)
    # Qualify emitted connections, including simultaneous input/clock changes.
    sources = [s for s in (a, latch_out) if _matches_negedge_ff(
        rows, idx, clk, a, ff_out, _b, peer=s if s != a else None)]
    if len(sources) != 1:
        return None

    decl = []
    for nm in body:
        d, w, orig = ports[nm]
        if nm in (ff_out, latch_out):
            decl.append(f"    output reg {orig}")
        else:
            decl.append(f"    {d:<6} {orig}")
    clko, ao = ports[clk][2], ports[a][2]
    qo, po = ports[ff_out][2], ports[latch_out][2]
    source = ports[sources[0]][2]
    lines = [f"module {top} (", ",\n".join(decl), ");", "",
             f"  always @(negedge {clko})",
             f"    {qo} <= {source};", "",
             "  always_latch",
             f"    if ({clko})",
             f"      {po} = {ao};",
             "endmodule"]
    for o in out_cols:
        if _b(rows[0][1][idx[o]]) is not None:
            lines.insert(-1, f"  initial {ports[o][2]} = 1'b{rows[0][1][idx[o]]};")
    rtl = "\n".join(lines) + "\n"
    if with_contract:
        # Return metadata from the actual successful owner, not a second
        # inferred HDL parser. The same native source/row identities are used
        # to construct the emitted process and its startup values.
        return rtl, {"ports": ports, "rows": rows, "idx": idx, "clock": clk,
                     "ff": ff_out, "latch": latch_out}
    return rtl


def _matches_transparent_latch(rows, idx, clk, a, o, _b) -> bool:
    """Carry storage through unspecified observations; check every defined value."""
    value = _b(rows[0][1][idx[o]])
    high_rows = holds = 0
    for _t, vals in rows:
        if _b(vals[idx[clk]]) == 1:
            value = _b(vals[idx[a]])
            high_rows += 1
        else:
            holds += value is not None
        observed = _b(vals[idx[o]])
        if observed is not None and observed != value:
            return False
    return high_rows >= 2 and holds >= 1


def _matches_negedge_ff(rows, idx, clk, a, o, _b, peer=None) -> bool:
    """Replay a direct-input or high-latch-fed FF, never invent pre-edge data."""
    value = _b(rows[0][1][idx[o]])
    held = _b(rows[0][1][idx[peer]]) if peer else None
    falls = 0
    for i, (_t, vals) in enumerate(rows):
        cv = _b(vals[idx[clk]])
        if cv == 1:
            held = _b(vals[idx[a]])
        # The initial x-to-low drive also triggers a native Verilog negedge.
        if cv == 0 and (i == 0 or _b(rows[i - 1][1][idx[clk]]) == 1):
            value = held if peer else _b(vals[idx[a]])
            falls += i > 0
        observed = _b(vals[idx[o]])
        if observed is not None and observed != value:
            return False
    return falls >= 1


# An explicitly declared waveform X denotes observed four-state unknown,
# unlike the don't-care X of a truth-table synthesizer. Interpret only an
# affirmative source legend, and only this existing qualified storage shape.
_WAVEFORM_X_PREFIX = r"(?i:(?:in\s+(?:this|the)\s+(?:waveform|timing\s+(?:table|diagram)),?\s*)?(?:the\s+)?(?:symbol\s+)?)\`?[xX]\`?\s*"
_X_UNKNOWN = re.compile(_WAVEFORM_X_PREFIX + r"(?i:(?:denotes|means|represents|indicates|is|=)\s*(?:an?\s+)?unknown(?:\s+(?:logic\s+)?(?:value|state))?)")
_X_DONTCARE = re.compile(_WAVEFORM_X_PREFIX + r"(?i:(?:denotes|means|represents|indicates|is|=)\s*(?:an?\s+)?(?:don'?t[\s-]*care|unspecified)(?:\s+(?:logic\s+)?(?:value|state))?)")

# A definition-shaped clause is not evidence of a particular meaning. Detect
# definition signals separately from the two closed accepted source meanings.
# This includes qualified or scoped declarations, alternatives, and modal
# phrasing. An unparsed declaration must not authorize an initializer.
_X_TOKEN = r"(?<![A-Za-z0-9_$])`?[xX]`?(?![A-Za-z0-9_$])"
_X_MEANING = r"(?:unknown|don[’']?t[\s-]*care|unspecified|undefined|indeterminate|high[\s-]*impedance)"
_X_DEFINITION = re.compile(
    _X_TOKEN + r"[^\n]*?(?:\b(?:mean\w*|denot\w*|represent\w*|indicat\w*|stand\w*|"
    r"interpret\w*|defin\w*|signif\w*|symbol|is|may|might|can|could|shall|must)\b|[:=])"
    r"|\b(?:meaning|definition|symbol|notation)\b[^\n]*?" + _X_TOKEN
    + r"|" + _X_TOKEN + r"[^\n]*?\b" + _X_MEANING + r"\b"
    + r"|\b" + _X_MEANING + r"\b[^\n]*?" + _X_TOKEN, re.I)


def waveform_unknown_startup(prompt, top, rtl, declarations):
    """Bind explicit unknown startup to the actual emitted storage process.

    Any unproved source observation remains an author obligation. Bare X
    cells retain the established default convention; a source legend or
    named affirmative to the contrary takes priority. No HDL is rewritten.
    """
    from dff_edge_synth import _SOURCE_SENTENCE, unknown_startup_conflict
    required = {name:list(clauses) for name,clauses in declarations.items()}
    legends, dontcare, unresolved = [], [], []
    for match in _SOURCE_SENTENCE.finditer(prompt):
        clause = match.group(1).strip()
        question = match.group(0).rstrip().endswith("?")
        if not question and _X_UNKNOWN.fullmatch(clause):
            legends.append(clause)
        elif not question and _X_DONTCARE.fullmatch(clause):
            dontcare.append(clause)
        elif _X_DEFINITION.search(clause):
            unresolved.append(clause)
    # Preserve globally declared actual X as an obligation for visible output
    # columns even if the existing shape/row validation cannot prove it.
    raw = _read_raw_table(prompt)
    ports = _wtt.parse_ports(prompt) or {}
    if (legends or unresolved) and raw and any(c in CLOCK_NAMES for c in raw[0][1:]):
        cols, rows = raw
        for i,c in enumerate(cols[1:]):
            if ports.get(c, ('',0,''))[0]=="output" and any(vals[i]=="x" for _,vals in rows):
                name = ports[c][2]
                required.setdefault(name,[]).extend((clause,None) for clause in legends + unresolved)
    if not required:
        return required, {}
    known = _synth_negedge_ff_latch(prompt, top, with_contract=True)
    if known is None or known[0] != rtl or dontcare or unresolved:
        return required, {}
    _, info = known
    ports, rows, idx, clk = (info[k] for k in ("ports","rows","idx","clock"))
    clock = ports[clk][2]
    clocks = [vals[idx[clk]] for _,vals in rows]
    # A first low drive can itself be a native x->0 negedge, so it cannot
    # establish a pre-event FF observation. Latch first high is its opening.
    events = {
        info["ff"]: next((i for i, v in enumerate(clocks) if v=="0" and
                         (i==0 or clocks[i-1]=="1")),None),
        info["latch"]: next((i for i,v in enumerate(clocks) if v=="1"),None),
    }
    preserve = {}
    for name, clauses in required.items():
        owned = next((key for key in events if ports[key][2]==name),None)
        if owned is None or events[owned] is None or events[owned]==0:
            continue
        event = events[owned]
        observed = [vals[idx[owned]] for _,vals in rows]
        # Source unknown before actual first event only. Known data after that
        # event and no unproved later X are required for this deterministic
        # interpretation. In particular high-Z is not four-state unknown.
        if any(v!="x" for v in observed[:event]) or any(v not in ("0","1") for v in observed[event:]):
            continue
        edge = "negedge" if owned==info["ff"] else "posedge"
        incompatible=False
        for clause, specified_clock in clauses:
            if specified_clock is not None and specified_clock!=clock:
                incompatible=True
            if clause in legends:
                continue
            positive=bool(re.search(r"\brising\b|\bpositive\b|\bposedge\b",clause,re.I))
            negative=bool(re.search(r"\bfalling\b|\bnegative\b|\bnegedge\b",clause,re.I))
            if positive == negative or (positive and edge!="posedge") or (negative and edge!="negedge"):
                incompatible=True
        accepted = {clause for clause,_ in clauses}
        # Competing named meaning declarations may omit a temporal word
        # (e.g. a scoped don't-care). The exact approved named clause alone
        # can establish the startup obligation.
        competing = any(
            m.group(1).strip() not in accepted
            and re.search(r"(?<![A-Za-z0-9_$])" + re.escape(name) + r"(?![A-Za-z0-9_$])", m.group(1))
            and re.search(r"\b" + _X_MEANING + r"\b", m.group(1), re.I)
            for m in _SOURCE_SENTENCE.finditer(prompt)
        )
        if incompatible or competing or unknown_startup_conflict(prompt,name,accepted):
            continue
        preserve[name]={"register":name,"value":"unknown","mechanism":"no_initial_assignment",
                        "source":clauses[0][0],"clock":clock,"edge":edge,
                        "waveform_pretrigger_observations":event}
    return required, preserve


# --------------------------------------------------------------------------- #
# Top-level dispatch — try each proven sub-shape; the FIRST that fires wins.
# --------------------------------------------------------------------------- #
_SUBSHAPES = (
    _synth_multibit_lut,
    _synth_symbolic_mux,
    _synth_negedge_ff_latch,
)


def synth(prompt: str, top: str = "TopModule") -> Optional[str]:
    for fn in _SUBSHAPES:
        try:
            rtl = fn(prompt, top)
        except Exception:
            rtl = None
        if rtl:
            return rtl
    return None


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    prompt = Path(a.prompt).read_text(errors="replace")
    rtl = synth(prompt, a.top)
    if rtl is None:
        print("SKIP: outside the sequential/multi-bit waveform synth envelope", file=sys.stderr)
        return 2
    if a.out:
        Path(a.out).write_text(rtl)
    sys.stdout.write(rtl)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
