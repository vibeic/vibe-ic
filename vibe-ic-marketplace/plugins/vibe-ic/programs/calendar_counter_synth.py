#!/usr/bin/env python3
"""Emit a fully described cascade of modulo counters."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    import prose_port_block_read as _bridge  # noqa: E402  prose "Input ports:" -> bullets
    import port_parser as _pp  # noqa: E402  shared interface reader
except Exception:  # pragma: no cover - import guard for standalone smoke
    _bridge = None
    _pp = None

from behavioral_fsm_synth import _parse_reset_level


def module_name(text: str) -> Optional[str]:
    # Standard header: "Module name: Foo" or "**Module Name**:\n`foo`"
    m = re.search(r"Module\s*name\s*[:：]\s*\n?\s*[`']?([A-Za-z_]\w*)[`']?", text, re.I)
    if m:
        return m.group(1)
    # Fallback: "module named `Foo`"
    m = re.search(r"module\s+named?\s+[`']?([A-Za-z_]\w*)[`']?", text, re.I)
    return m.group(1) if m else None


def _ports(text: str) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    if _bridge is None or _pp is None:
        return [], []
    return _pp.parse_ports(_bridge.bridge_prompt(text))


def _names(ports: List[Tuple[str, int]]) -> List[str]:
    return [n for n, _ in ports]


def _width_of(ports: List[Tuple[str, int]], name: str) -> Optional[int]:
    for n, w in ports:
        if n == name:
            return w
    return None


def _find_clock(inames: List[str]) -> Optional[str]:
    for n in inames:
        if n.lower() in ("clk", "clock"):
            return n
    for n in inames:
        if "clk" in n.lower():
            return n
    return None


def _find_reset(inames: List[str]) -> Optional[str]:
    rr = re.compile(r"^(rst\w*|reset\w*|areset\w*|nreset\w*)$", re.I)
    for n in inames:
        if rr.match(n) or "rst" in n.lower() or "reset" in n.lower():
            return n
    return None


def _expand_name(name: str) -> str:
    """Expands shorthand port names (e.g., 'sec') to their full forms (e.g., 'seconds')."""
    if name.lower() == "sec":
        return "seconds"
    if name.lower() == "min":
        return "minutes"
    if name.lower() == "hr":
        return "hours"
    return name

def _name_pat(name: str) -> str:
    """A regex fragment matching a counter field NAME tolerant of singular/plural
    drift in the prose (the calendar prompt writes both 'Min' and 'Mins'). Builds
    `<stem>s?` from the name with any trailing 's' stripped."""
    # Expand name to full form first for better matching against prose
    expanded_name = _expand_name(name)
    stem = expanded_name
    if stem.endswith("s") or stem.endswith("S"):
        stem = stem[:-1] # Strip trailing 's' once
    return r"\b" + re.escape(stem) + r"s?\b"


def _field_modulo(text: str, name: str) -> Optional[int]:
    ranges = {(int(lo), int(hi)) for lo, hi in re.findall(
        _name_pat(name) + r"[^.\n]{0,40}?(?:from\s+)?(\d+)\s*(?:to|-|–|~|until)\s*(\d+)", text, re.I)}
    reaches = {int(hi) for hi in re.findall(
        _name_pat(name) + r"[^.\n]{0,40}?\breach(?:es)?\s+(\d+)", text, re.I)}
    ranges |= {(0, hi) for hi in reaches}
    if len(ranges) != 1:
        return None
    lo, hi = next(iter(ranges))
    return hi + 1 if lo == 0 and hi >= 1 else None


def _calendar_cascade_order(text: str, names: List[str]) -> Optional[List[str]]:
    """Order fields fastest->slowest from the stated dependency prose. A field is
    SLOWER (later) when its increment is gated on another field reaching its max.
    Returns None if the order cannot be uniquely resolved."""
    digits = [re.fullmatch(r"(ls|ms)_(\w+)", name, re.I) for name in names]
    if names and all(digits):
        groups = {}
        for name, match in zip(names, digits):
            groups.setdefault(match[2], {})[match[1].lower()] = name
        if all(set(pair) == {"ls", "ms"} for pair in groups.values()):
            units = _calendar_cascade_order(text, list(groups))
            if units is not None:
                return [groups[unit][digit] for unit in units for digit in ("ls", "ms")]
    depends: Dict[str, set] = {n: set() for n in names}
    if names and all(digits):
        for pair in groups.values():
            if set(pair) == {"ls", "ms"}:
                depends[pair["ms"]].add(pair["ls"])
    sentences = re.split(r"(?<=[.\n])", text)
    if any(re.search(r"\b(?:or|xor)\b|\|\||\^", sent, re.I)
           and re.search(r"\b(?:increment|increase)\w*\b", sent, re.I) for sent in sentences):
        return None
    for sent in sentences:
        for a in names:
            inc_re = re.compile(
                r"(?:increase|increment|increases|increments|increased|incremented|overflow|overflows|rolls\s*over)"
                r"(?P<gap>[^.\n]{0,24}?)"
                + _name_pat(a),
                re.I)
            for im in inc_re.finditer(sent):
                gap = im.group("gap")
                if any(re.search(_name_pat(n), gap, re.I) for n in names if n != a):
                    continue  # another field intervenes -> `a` is not the subject
                pre = sent[:im.start()]
                post = sent[im.end():]  # Also check text after the increment
                # Check for field b reaching a value in the surrounding text
                search_text = pre + " " + post  # Check both before and after
                for b in names:
                    if b == a:
                        continue
                    # Look for b reaching/specifying a value (expanded to catch more variants)
                    if re.search(_name_pat(b) + r"\s*(?:=|==|is|reach(?:es)?|reaching)\s*\d+", search_text, re.I):
                        depends[a].add(b)
    # CONDITION-FIRST cascade prose (the canonical calendar/clock form the earlier
    # verb-first `inc_re` misses): a sentence that BOTH gates field b at a numeric
    # max AND names field a next to an increase verb (EITHER order — "Min increases"
    # or "increment ... minutes") makes a depend on b. This reads the stated cascade
    # directly ("When Secs=59, Min increases"; "when Min=59 && Secs=59, Hours
    # increases") and generalises to any field-name order in the prose.
    _INCV = r"(?:increase|increment)(?:s|d|ed)?"
    for sent in sentences:
        for a in names:
            na = _name_pat(a)
            a_increments = bool(
                re.search(na + r"[^.\n]{0,20}?\b" + _INCV, sent, re.I)
                or re.search(r"\b" + _INCV + r"[^.\n]{0,24}?" + na, sent, re.I))
            if not a_increments:
                continue
            for b in names:
                if b == a:
                    continue
                if re.search(_name_pat(b) + r"\s*(?:=|==|is|reach(?:es)?|reaching)\s*\d+",
                             sent, re.I):
                    depends[a].add(b)
    for _ in names:
        depends = {n: ds | set().union(*(depends[d] for d in ds)) for n, ds in depends.items()}
    if any(n in ds for n, ds in depends.items()):
        return None
    deps_count = {n: len(depends[n]) for n in names}
    order = sorted(names, key=lambda n: deps_count[n])
    if any(depends[name] != set(order[:i]) for i, name in enumerate(order)):
        return None
    return order


def parse_calendar(text: str) -> Optional[dict]:
    """Structured JSON for a cascaded modulo-counter calendar/clock, or None (SKIP).

    {kind:'calendar', ports:{clk,reset,fields:[(name,width,modulo)]},
     reset_active_low: bool}  — fields ordered LSB..MSB (fastest first).
    The cascade is implicit: field[i] increments on the wrap of all faster fields.
    """
    ins, outs = _ports(text)
    if not ins or not outs:
        return None
    inames = _names(ins)
    clk = _find_clock(inames)
    rst = _find_reset(inames)
    if not clk or not rst:
        return None
    if len([n for n in inames if n not in (clk, rst)]) != 0:
        return None  # a pure free-running cascade has no data inputs
    name_to_mod: Dict[str, int] = {}
    for name, width in outs:
        mod = _field_modulo(text, name)
        if mod is None or mod > (1 << width):
            return None  # an unstated range -> SKIP (never guess a rollover bound)
        name_to_mod[name] = mod
    order = _calendar_cascade_order(text, [n for n, _ in outs])
    if order is None:
        return None
    if any(int(n) != 1 for n in re.findall(r"increments?\s+by\s+(\d+)", text, re.I)):
        return None
    fields: List[Tuple[str, int, int]] = []
    for name in order:
        width = _width_of(outs, name)
        fields.append((name, width, name_to_mod[name]))
    reset = _parse_reset_level(text, rst)
    edges = set(re.findall(r"\b(posedge|negedge)\s+" + re.escape(clk) + r"\b", text))
    for words, edge in (("rising|positive", "posedge"), ("falling|negative", "negedge")):
        if re.search(rf"\b(?:{words})[- ]edge(?:\s+of(?:\s+the)?)?\s+(?:clock|{re.escape(clk)})\b", text, re.I):
            edges.add(edge)
    for name, _, mod in fields:
        if any(int(v) != mod-1 for v in re.findall(_name_pat(name) + r"\s*(?:=|==|reach(?:es)?|reaching)\s*(\d+)", text, re.I)):
            return None
    active_low = not reset[1] if reset else None
    return {"kind": "calendar", "ports": {"clk": clk, "reset": rst, "fields": fields},
            "reset_active_low": active_low, "reset_async": reset[0] if reset else None,
            "clock_edge": next(iter(edges)) if len(edges) == 1 else None}


def _emit_calendar(rec: dict, top: str) -> str:
    p = rec["ports"]
    clk, rst = p["clk"], p["reset"]
    fields = p["fields"]  # fastest -> slowest
    active_low = rec["reset_active_low"]
    rst_name = rst
    rst_lvl = f"!{rst_name}" if active_low else rst_name
    edge = f"{rec['clock_edge']} {clk}"
    if rec["reset_async"]:
        edge += f" or {'negedge' if active_low else 'posedge'} {rst_name}"

    L = [
        "// program-EMITTED cascaded modulo-counter calendar/clock from the STATED",
        "//   per-field rollover ranges + cascade order; deterministic, no AI.",
        f"module {top}(",
        f"    input {clk},",
        f"    input {rst_name},",
    ]
    port_decls = []
    for name, width, _mod in fields:
        port_decls.append(f"    output reg [{width-1}:0] {name}")
    L.append(",\n".join(port_decls))
    L.append(");")
    # each field increments when all FASTER fields are at their max (about to wrap);
    # field[i] wraps at modulo-1.
    for i, (name, width, mod) in enumerate(fields):
        maxv = mod - 1
        faster = fields[:i]
        cond_terms = [f"{fn} == {fm-1}" for fn, _fw, fm in faster]
        all_faster_max = " && ".join(cond_terms) if cond_terms else None
        L.append(f"    always @({edge}) begin")
        L.append(f"        if ({rst_lvl}) {name} <= 0;")
        if all_faster_max is None:
            L.append(f"        else if ({name} == {maxv}) {name} <= 0;")
            L.append(f"        else {name} <= {name} + 1;")
        else:
            L.append(f"        else if ({name} == {maxv} && {all_faster_max}) {name} <= 0;")
            L.append(f"        else if ({all_faster_max}) {name} <= {name} + 1;")
            L.append(f"        else {name} <= {name};")
        L.append("    end")
    L += ["endmodule", ""]
    return "\n".join(L)


def synth(prompt_text: str, top: Optional[str] = None) -> Optional[str]:
    try:
        rec = parse_calendar(prompt_text)
    except Exception:
        rec = None
    if rec is None:
        return None
    first = rec["ports"]["fields"][0][0]
    if any(not re.search(_name_pat(name) + r"[^.\n]{0,40}?(?:from\s+)?0\s*(?:to|-|–|~)\s*" + str(mod-1) + r"\b", prompt_text, re.I)
           for name, _, mod in rec["ports"]["fields"]):
        return None
    if (rec["clock_edge"] is None or rec["reset_active_low"] is None
            or not re.search(r"reset[^.\n]*all (?:fields|counters)[^.\n]*(?:zero|0\b)", prompt_text, re.I)
            or not re.search(_name_pat(first) + r"[^.\n]*(?:increments?|increases?)[^.\n]*(?:every|each) clock", prompt_text, re.I)):
        return None
    if top is None or top == "TopModule":
        nm = module_name(prompt_text)
        if nm:
            top = nm
        elif top is None:
            return None
    return _emit_calendar(rec, top)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True, help="cascaded-counter spec prompt text file")
    ap.add_argument("--top", default=None,
                    help="module name (defaults to the prompt's 'Module name:' line)")
    a = ap.parse_args(argv)
    text = Path(a.prompt).read_text(errors="replace")
    rtl = synth(text, a.top)
    if rtl is None:
        print("SKIP: not a fully-stated cascaded modulo-counter "
              "(unstated rollover range / unresolvable cascade order)", file=sys.stderr)
        return 1
    print(rtl)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
