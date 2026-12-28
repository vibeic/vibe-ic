#!/usr/bin/env python3
"""Supplemental emitters for explicitly supplied vector and state relations.

Public API
    emit(prob) -> (kind, rtl) | (None, None)
        prob is the load_problem(...) dict; tries each structural emitter in
        order and returns the first that fires (the pipeline then iverilog-checks
        it). Pure-structural; no AI.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------- #
# Interface parse for literal-width ANSI headers.
# ---------------------------------------------------------------------------- #
_MODULE_HEADER_RE = re.compile(
    r"\bmodule\s+(\w+)\s*(?:#\s*\(.*?\)\s*)?\((?P<ports>.*?)\)\s*;", re.S)
_PORT_RE = re.compile(
    r"\b(input|output|inout)\b\s+(?:(?:wire|reg|logic)\b\s*)?(?:signed\b\s*)?"
    r"(?:\[\s*([^\]:]+)\s*:\s*([^\]]+)\s*\]\s*)?(\w+)")


def _parse_iface(ifc_text: str) -> Optional[Tuple[str, List[dict]]]:
    """(module_name, ports[{name,dir,hi,lo,width}]) from an ANSI header. hi/lo are
    the literal range bounds (ints) or None for a 1-bit port; width is the bit
    count or None when a bound is not an integer literal."""
    m = _MODULE_HEADER_RE.search(ifc_text or "")
    if not m:
        return None
    name = m.group(1)
    ports: List[dict] = []
    for pm in _PORT_RE.finditer(m.group("ports") or ""):
        d, hi, lo, pname = pm.groups()
        ihi = ilo = None
        width: Optional[int] = 1
        if hi is not None and lo is not None:
            try:
                ihi, ilo = int(hi.strip()), int(lo.strip())
                width = abs(ihi - ilo) + 1
            except ValueError:
                width = None
        ports.append({"name": pname, "dir": d, "hi": ihi, "lo": ilo, "width": width})
    return name, ports


def _iface_of(prob: dict) -> Optional[Tuple[str, List[dict]]]:
    parsed = _parse_iface(prob.get("ifc") or "")
    if parsed is None:
        parsed = _parse_iface(prob.get("prompt") or "")
    return parsed


def _port(ports: List[dict], name: str) -> Optional[dict]:
    for p in ports:
        if p["name"] == name:
            return p
    return None


def _decl(p: dict, kw: str) -> str:

    if p["hi"] is not None and p["lo"] is not None:
        return f"  {kw} [{p['hi']}:{p['lo']}] {p['name']}"
    return f"  {kw} {p['name']}"


# ---------------------------------------------------------------------------- #
# Per-bit neighbour relations at the declared ranges.
# ---------------------------------------------------------------------------- #
def _emit_neighbour_vector(prob: dict) -> Optional[Tuple[str, str]]:

    text = (prob.get("prompt") or "").lower()
    if not ("neighbour" in text or "neighbor" in text):
        return None
    if not ("out_both" in text and "out_any" in text and "out_different" in text):
        return None
    neighbour = r"(?:its\s+)?neighbou?r\s+to\s+the\s+"
    patterns = (
        rf"out_both\s*\[i\]\s*=\s*in\s*\[i\]\s+and\s+{neighbour}left(?:\s*\(higher\s+index\))?",
        rf"out_any\s*\[i\]\s*=\s*in\s*\[i\]\s+or\s+{neighbour}right(?:\s*\(lower\s+index\))?",
        rf"out_different\s*\[i\]\s*=\s*in\s*\[i\]\s+xor\s+{neighbour}left\s*,?\s*wrap\s+around",
    )
    if not all(re.search(pattern + r"\s*(?:\.|$)", text, re.M) for pattern in patterns):
        return None
    parsed = _iface_of(prob)
    if parsed is None:
        return None
    name, ports = parsed
    pin = _port(ports, "in")
    pb = _port(ports, "out_both")
    pa = _port(ports, "out_any")
    pd = _port(ports, "out_different")
    if not (pin and pb and pa and pd):
        return None
    # `in` must be a full [N-1:0] vector; need a known MSB index.
    if pin["hi"] is None or pin["lo"] is None or pin["lo"] != 0:
        return None
    N = pin["hi"]  # MSB index, vector is in[N:0]
    if N < 1:
        return None
    remaining = _MODULE_HEADER_RE.sub("", text)
    for port in ports:
        remaining = re.sub(
            rf"(?m)^[ \t]*[-*][ \t]*{port['dir']}[ \t]+{re.escape(port['name'])}"
            rf"(?:[ \t]*\([ \t]*{port['width']}[ \t]+bits?[ \t]*\))?[ \t]*$",
            "", remaining,
        )
    remaining = re.sub(r"(?im)^\s*module\s+name\s*:\s*\w+\s*$", "", remaining)
    for pattern in patterns:
        remaining = re.sub(pattern + r"\s*(?:\.|$)", "", remaining, flags=re.M)
    remaining = re.sub(
        rf"out_both\s*\[{N-1}\]\s+uses\s+in\s*\[{N-1}\]\s+and\s+in\s*\[{N}\]\s*[.;]?",
        "", remaining,
    )
    for output, boundary in (("out_both", N), ("out_any", 0)):
        remaining = re.sub(
            rf"{output}\s*\[{boundary}\]\s*(?:is\s+obvious\s+so\s+we\s+don't\s+need\s+it|(?:is\s+)?not\s+needed|don't\s+need)\s*[.;]?",
            "", remaining,
        )
    if re.sub(r"\(\d+\)|\s+", "", remaining):
        return None
    # Verify the declared output ranges are EXACTLY the stated narrower windows:
    #   out_both        : [N-1:0]   (drop MSB — in[N] has no left neighbour)
    #   out_any         : [N:1]     (drop LSB — in[0] has no right neighbour)
    #   out_different   : [N:0]     (full width, wrap-around)
    if not (pb["hi"] in (N - 1, N) and pb["lo"] == 0):
        return None
    if not (pa["hi"] == N and pa["lo"] in (0, 1)):
        return None
    if not (pd["hi"] == N and pd["lo"] == 0):
        return None
    both = f"in[{N-1}:0] & in[{N}:1]"
    any_bit = f"in[{N-1}:0] | in[{N}:1]"
    for port, boundary in ((pb, N), (pa, 0)):
        full = port["hi"] == N and port["lo"] == 0
        if full and not re.search(
            rf"{port['name']}\s*\[\s*{boundary}\s*\][^.\n]*"
            r"(?:don't\s+need|do\s+not\s+need|not\s+needed)", text,
        ):
            return None
    if pb["hi"] == N:
        both = "{1'b0, (" + both + ")}"
    if pa["lo"] == 0:
        any_bit = "{(" + any_bit + "), 1'b0}"
    rtl = (
        "// Per-bit neighbour relations at the supplied output ranges.\n"
        f"module {name} (\n"
        f"{_decl(pin, 'input')},\n"
        f"{_decl(pb, 'output')},\n"
        f"{_decl(pa, 'output')},\n"
        f"{_decl(pd, 'output')}\n"
        ");\n"
        f"  assign out_both = {both};\n"
        f"  assign out_any = {any_bit};\n"
        "  assign out_different = in ^ { in[0], in[" + str(N) + ":1] };\n"
        "endmodule\n"
    )
    return "neighbour_vector_exact_width", rtl


# ---------------------------------------------------------------------------- #
# arrow-table FSM parse — shared by the next-state-bit and full-FSM emitters
# ---------------------------------------------------------------------------- #
# one arrow line: `A (0) --0--> B`  or  `A --0--> B`  (Moore output in parens
# is optional on each line; we collect the first one seen per state).
_ARROW_RE = re.compile(
    r"^\s*([A-Za-z]\w*)\s*(?:\(\s*(\d+)\s*\))?\s*--\s*([01])\s*-->\s*([A-Za-z]\w*)\s*$",
    re.M)


def _parse_arrow_fsm(text: str) -> Optional[dict]:
    """Parse an arrow-form Moore transition table:
        states (insertion order = reset-first), transitions[state][in]->state,
        moore_output[state]. Returns None unless the table is COMPLETE: every
        state has BOTH a 0- and a 1- transition and a declared Moore output."""
    states: List[str] = []
    trans: Dict[str, Dict[str, str]] = {}
    out: Dict[str, int] = {}
    seen_any = False
    for m in _ARROW_RE.finditer(text or ""):
        src, ob, inb, dst = m.group(1), m.group(2), m.group(3), m.group(4)
        seen_any = True
        for s in (src, dst):
            if s not in states:
                states.append(s)
                trans.setdefault(s, {})
        if ob is not None and src not in out:
            out[src] = int(ob)
        trans[src][inb] = dst
    if not seen_any or len(states) < 2:
        return None
    # COMPLETE := every state fully specified (both inputs + a Moore output).
    for s in states:
        if set(trans.get(s, {}).keys()) != {"0", "1"}:
            return None
        if s not in out:
            return None
    return {"states": states, "transitions": trans, "moore_output": out}


# ---------------------------------------------------------------------------- #
# emitter 2 — FSM NEXT-STATE BIT by inspection (explicit state encoding given)
# ---------------------------------------------------------------------------- #
def _parse_state_encoding(text: str, states: List[str]) -> Optional[Dict[str, int]]:
    """Recover the explicit state-code assignment the prompt pins, as
    {state -> integer code}. Two general forms are supported:

      ONE-HOT   `y[6:1] = 000001, 000010, ... for states A, B, ..., F`
      BINARY    `y[3:1] = 000, 001, ..., 101 for states A, B, ..., F`

    The codes are listed left-to-right against the states in declared order.
    Returns None when no explicit assignment is found (SKIP — never guess an
    encoding).

    Two list shapes are accepted:
      (a) a FULL run of N binary literals (one per state) — used verbatim; or
      (b) an ELLIPSIS run `c0, c1, ..., cLAST` (the `...` abbreviates a
          consecutive enumeration). It is filled ONLY when the leading codes are
          consecutive integers AND the explicit last code equals
          (first + N - 1) — i.e. the abbreviation is an unambiguous arithmetic
          sequence; any other ellipsis shape SKIPs (never guess)."""
    # find an `= <codelist> [...] [<lastcode>] ... for ... states ...` assignment.
    # capture a leading run of binary literals, then an optional `... , lastcode`.
    m = re.search(
        r"=\s*((?:[01]{2,}\s*,\s*)+[01]{2,})"          # leading run (>=2 codes)
        r"(?:\s*,?\s*\.\.\.\s*,?\s*([01]{2,}))?",       # optional `... , lastcode`
        text or "")
    if not m:
        return None
    lead = [c.strip() for c in m.group(1).split(",") if c.strip()]
    last_code = m.group(2)
    try:
        lead_vals = [int(c, 2) for c in lead]
    except ValueError:
        return None
    N = len(states)
    codes_vals: List[int]
    if last_code is not None:
        # ELLIPSIS form — only fill an unambiguous consecutive run.
        if len(lead_vals) < 2:
            return None
        if any(lead_vals[i + 1] - lead_vals[i] != 1 for i in range(len(lead_vals) - 1)):
            return None  # leading codes not consecutive — can't fill safely
        first = lead_vals[0]
        try:
            last_val = int(last_code, 2)
        except ValueError:
            return None
        if last_val != first + N - 1:
            return None  # the stated last code disagrees with a +1 fill — SKIP
        codes_vals = [first + i for i in range(N)]
    else:
        # FULL-list form — must list at least one code per state.
        if len(lead_vals) < N:
            return None
        codes_vals = lead_vals[:N]
    return {st: codes_vals[i] for i, st in enumerate(states)}


def _emit_fsm_next_state_bit(prob: dict) -> Optional[Tuple[str, str]]:
    """    Fires ONLY when: the interface is exactly (input y[..], input w, output Y..)
    with no clock (this is the COMBINATIONAL by-inspection sub-question, not the
    sequential FSM), AND the table + encoding both parse. SKIP otherwise."""
    parsed = _iface_of(prob)
    if parsed is None:
        return None
    name, ports = parsed
    # combinational by-inspection signature: a present-state vector `y`, an input
    # `w`, no clock, and one-or-more outputs named Y<k>.
    py = _port(ports, "y")
    pw = _port(ports, "w")
    if not (py and pw):
        return None
    if any(p["name"] == "clk" for p in ports):
        return None
    out_ports = [p for p in ports
                 if p["dir"] == "output" and re.fullmatch(r"Y(\d+)", p["name"])]
    if not out_ports:
        return None
    if py["hi"] is None or py["lo"] is None:
        return None
    text = prob.get("prompt") or ""
    fsm = _parse_arrow_fsm(text)
    if fsm is None:
        return None
    states, trans = fsm["states"], fsm["transitions"]
    enc = _parse_state_encoding(text, states)
    if enc is None:
        return None
    # bit index range of y
    y_lo, y_hi = min(py["lo"], py["hi"]), max(py["lo"], py["hi"])
    nbits = y_hi - y_lo + 1
    code_to_state = {enc[s]: s for s in states}
    # build, for each requested output bit k, the case rows keyed on {y, w}.
    # one-hot vs binary is irrelevant — we use the integer code from the encoding.
    body_lines: List[str] = []
    for op in out_ports:
        k = int(re.fullmatch(r"Y(\d+)", op["name"]).group(1))
        # the present-state bit position for y[k]: bit (k - y_lo) of the code.
        if not (y_lo <= k <= y_hi):
            return None  # asked for a bit outside the declared vector — SKIP
        bitpos = k - y_lo
        rows: List[Tuple[int, int, int]] = []  # (y_code, w, next_bit)
        for s in states:
            ycode = enc[s]
            for w in (0, 1):
                dst = trans[s][str(w)]
                if dst not in enc:
                    return None
                nbit = (enc[dst] >> bitpos) & 1
                rows.append((ycode, w, nbit))
        # emit a case over {y, w} (width nbits+1). default -> x (by-inspection
        # don't-care: unreachable present-state codes are never exercised).
        case_sel = f"{{y, w}}"
        lines = [f"  always @(*) begin",
                 f"    case ({case_sel})"]
        for ycode, w, nbit in rows:
            sel = (ycode << 1) | w
            lines.append(f"      {nbits+1}'b{sel:0{nbits+1}b}: {op['name']} = 1'b{nbit};")
        lines.append(f"      default: {op['name']} = 1'bx;")
        lines.append("    endcase")
        lines.append("  end")
        body_lines.extend(lines)
    # header: re-emit ports at exact widths.
    hdr_ports = []
    for p in ports:
        kw = p["dir"]
        if p["dir"] == "output":
            hdr_ports.append(_decl(p, "output reg") if re.fullmatch(r"Y\d+", p["name"])
                             else _decl(p, "output"))
        else:
            hdr_ports.append(_decl(p, kw))
    rtl = ("// program-SOLVED next-state bit(s) by inspection from the COMPLETE\n"
           "// arrow transition table + the EXPLICIT state encoding; deterministic.\n"
           f"module {name} (\n" + ",\n".join(hdr_ports) + "\n);\n"
           + "\n".join(body_lines) + "\nendmodule\n")
    return "fsm_next_state_bit_by_inspection", rtl


# ---------------------------------------------------------------------------- #
# emitter 3 — FULL sequential Moore FSM from a COMPLETE arrow transition table
# ---------------------------------------------------------------------------- #
def _emit_full_moore_fsm(prob: dict) -> Optional[Tuple[str, str]]:

    parsed = _iface_of(prob)
    if parsed is None:
        return None
    name, ports = parsed
    if not any(p["name"] == "clk" for p in ports):
        return None
    text = prob.get("prompt") or ""
    if "reset" not in text.lower():
        return None
    pclk = _port(ports, "clk")
    # find the reset port (named reset/resetn/areset) and its polarity/sync.
    reset_port = None
    for cand in ("reset", "resetn", "areset"):
        rp = _port(ports, cand)
        if rp:
            reset_port = rp
            break
    if reset_port is None:
        return None
    inputs = [p for p in ports if p["dir"] == "input"
              and p["name"] not in ("clk", reset_port["name"])]
    outputs = [p for p in ports if p["dir"] == "output"]
    # exactly one 1-bit input + one 1-bit Moore output (the canonical w -> z FSM).
    if len(inputs) != 1 or len(outputs) != 1:
        return None
    win, zout = inputs[0], outputs[0]
    if win["width"] != 1 or zout["width"] != 1:
        return None
    fsm = _parse_arrow_fsm(text)
    if fsm is None:
        return None
    states, trans, mout = fsm["states"], fsm["transitions"], fsm["moore_output"]
    for s in states:
        for w in ("0", "1"):
            if trans[s][w] not in states:
                return None
    reset = re.search(r"reset[s]?\s+(?:in)?to\s+state\s+(\w+)", text, re.I)
    if reset is None or reset[1] not in states:
        return None
    reset_state = reset[1]
    win_name, z_name, clk_name, rst_name = win["name"], zout["name"], "clk", reset_port["name"]
    # reset polarity / sync: resetn -> active-low; reset/areset default active-high.
    # synchronous unless the port is named areset OR the prose says asynchronous.
    from _specrtl_common import reset_traits
    asynchronous, high = reset_traits(text, rst_name, default_async=rst_name == "areset",
                                      default_high=rst_name != "resetn")
    if asynchronous is None or high is None:
        return None
    active_low = not high
    rst_expr = f"!{rst_name}" if active_low else rst_name
    nbits = max(1, (len(states) - 1).bit_length())
    codes = {s: i for i, s in enumerate(states)}
    lp = ",\n".join(f"    {s} = {nbits}'d{codes[s]}" for s in states)
    # next-state case
    ns_lines = ["    case (state)"]
    for s in states:
        d0, d1 = trans[s]["0"], trans[s]["1"]
        ns_lines.append(f"      {s}: next = {win_name} ? {d1} : {d0};")
    ns_lines.append(f"      default: next = {reset_state};")
    ns_lines.append("    endcase")
    # sequential block
    if asynchronous:
        edge = f"@(posedge {clk_name} or posedge {rst_name})" if not active_low \
               else f"@(posedge {clk_name} or negedge {rst_name})"
    else:
        edge = f"@(posedge {clk_name})"
    seq = [f"  always {edge} begin",
           f"    if ({rst_expr}) state <= {reset_state};",
           "    else state <= next;",
           "  end"]
    # Moore output
    out_assign = " | ".join(f"(state == {s})" for s in states if mout.get(s, 0) == 1) or "1'b0"
    hdr_ports = []
    for p in ports:
        hdr_ports.append(_decl(p, p["dir"]))
    rtl = ("// program-SOLVED full Moore FSM from the COMPLETE arrow transition\n"
           "// table; symbolic localparam encoding.\n"
           f"module {name} (\n" + ",\n".join(hdr_ports) + "\n);\n"
           f"  localparam [{nbits-1}:0]\n{lp};\n"
           f"  reg [{nbits-1}:0] state, next;\n"
           "  always @(*) begin\n"
           + "\n".join(ns_lines) + "\n  end\n"
           + "\n".join(seq) + "\n"
           f"  assign {z_name} = {out_assign};\n"
           "endmodule\n")
    return "full_moore_fsm_arrow_table", rtl


# ---------------------------------------------------------------------------- #
# dispatcher
# ---------------------------------------------------------------------------- #
_EMITTERS = (
    _emit_neighbour_vector,
    _emit_fsm_next_state_bit,
    _emit_full_moore_fsm,
)


def emit(prob: dict) -> Tuple[Optional[str], Optional[str]]:
    """Try each structural emitter; return (kind, rtl) of the first that fires, or
    (None, None). Pure-structural — the pipeline iverilog-verifies the emit before
    it counts as Tier1, so a mis-fire is caught, never shipped."""
    if not isinstance(prob, dict):
        return None, None
    for fn in _EMITTERS:
        try:
            res = fn(prob)
        except Exception:
            res = None
        if res:
            return res
    return None, None
