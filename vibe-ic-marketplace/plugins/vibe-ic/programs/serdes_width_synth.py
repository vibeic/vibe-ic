#!/usr/bin/env python3
"""Serial receive words from explicit sample validity, timing, reset and bit order."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

# --- shared port reader (bridge -> port_parser) --------------------------------
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    import prose_port_block_read as _bridge  # noqa: E402
    import port_parser as _pp  # noqa: E402
except Exception:  # pragma: no cover - import guard for standalone smoke
    _bridge = None
    _pp = None

_DEFAULT_TOP = "TopModule"

Port = Tuple[str, int]


# ============================================================ helpers / parsing
def _module_name(text: str) -> Optional[str]:
    m = re.search(r"Module\s*name\s*[:：]\s*\n?\s*([A-Za-z_]\w*)", text, re.I)
    return m.group(1) if m else None


def _ports(text: str) -> Tuple[List[Port], List[Port]]:
    if _bridge is None or _pp is None:
        return [], []
    return _pp.parse_ports(_bridge.bridge_prompt(text))


def _names(ports: List[Port]) -> List[str]:
    return [n for n, _ in ports]


def _width_of(ports: List[Port], name: str) -> Optional[int]:
    for n, w in ports:
        if n == name:
            return w
    return None


def _int_after(text: str, *patterns: str) -> Optional[int]:
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            return int(m.group(1))
    return None


def _has(text: str, *subs: str) -> bool:
    low = text.lower()
    return any(s.lower() in low for s in subs)


# --- STRUCTURAL role identification (chip-AGNOSTIC, name-free) ------------------
# A port is identified by DIRECTION + WIDTH role, never by a hard-coded name set.
# Renaming the ports does not change which structural role they fill.

_CLK_RE = re.compile(r"^(clk|clock|clk_in)$", re.I)
_RST_RE = re.compile(r"(rst|reset|clr|clear)", re.I)
# "valid" family: a 1-bit control/handshake port whose name advertises validity.
_VALID_RE = re.compile(r"(valid|vld|dout_valid|din_valid|ready|rdy)", re.I)


def _is_clk(name: str) -> bool:
    return bool(_CLK_RE.match(name))


def _is_rst(name: str) -> bool:
    return bool(_RST_RE.search(name))


def _is_valid(name: str) -> bool:
    return bool(_VALID_RE.search(name))


def _data_ports(ports: List[Port]) -> List[Port]:
    """Ports that carry DATA (not clk / reset / a 1-bit valid-handshake)."""
    out = []
    for n, w in ports:
        if _is_clk(n) or _is_rst(n):
            continue
        if _is_valid(n) and w == 1:
            continue
        out.append((n, w))
    return out


def _valid_ports(ports: List[Port]) -> List[Port]:
    return [(n, w) for n, w in ports if _is_valid(n) and w == 1]


def _pick_clk(ins: List[Port]) -> Optional[str]:
    for n, _ in ins:
        if _is_clk(n):
            return n
    return None


def _pick_rst(ins: List[Port]) -> Optional[str]:
    for n, _ in ins:
        if _is_rst(n):
            return n
    return None


def _single_data(ports: List[Port], want_width=None) -> Optional[Port]:
    """The sole data port (optionally of a given width predicate)."""
    cands = _data_ports(ports)
    if want_width is not None:
        cands = [(n, w) for n, w in cands if want_width(w)]
    if len(cands) == 1:
        return cands[0]
    return None


# --- DIRECTION parsers (PARSED from prose, never hard-coded) --------------------
def _parse_bit_order(text: str) -> Optional[str]:
    """Serialization / packing bit-order, PARSED from the prose.

    Returns "msb_first", "lsb_first", or None (unstated -> caller SKIPs).
    A real direction parser: it looks for an explicit ordering phrase, not a mere
    presence of the token "MSB". "MSB first" / "from MSB to LSB" / "most significant
    bit ... first" -> msb_first. "LSB first" / "from LSB to MSB" / "least
    significant bit ... first" -> lsb_first.
    """
    low = text.lower()
    msb = [
        r"msb\s*(?:[- ]?)\s*first",
        r"from\s+(?:the\s+)?(?:msb|most\s+significant\s+bit)\s+to\s+(?:the\s+)?(?:lsb|least\s+significant\s+bit)",
        r"most\s+significant\s+bit\b[^.]*\bfirst\b",
        r"starting\s+(?:from|with)\s+(?:the\s+)?(?:msb|most\s+significant\s+bit)",
        # "the most significant bit of d is output" THEN remaining bits follow ->
        # MSB leads the serial stream.
        r"most\s+significant\s+bit\b[^.]*\bis\s+output\b",
    ]
    lsb = [
        r"lsb\s*(?:[- ]?)\s*first",
        r"from\s+(?:the\s+)?(?:lsb|least\s+significant\s+bit)\s+to\s+(?:the\s+)?(?:msb|most\s+significant\s+bit)",
        r"least\s+significant\s+bit\b[^.]*\bfirst\b",
        r"starting\s+(?:from|with)\s+(?:the\s+)?(?:lsb|least\s+significant\s+bit)",
        r"least\s+significant\s+bit\b[^.]*\bis\s+output\b",
    ]
    is_msb = any(re.search(p, low) for p in msb)
    is_lsb = any(re.search(p, low) for p in lsb)
    if is_msb and is_lsb:
        return None  # contradictory -> SKIP
    if is_msb:
        return "msb_first"
    if is_lsb:
        return "lsb_first"
    return None


# ============================================================ serial2parallel
def _try_serial2parallel(text: str, top: str, ins, outs) -> Optional[str]:
    # STRUCTURE: a serial-to-parallel / series-parallel converter with a 1-bit
    # serial DATA input + a valid input, and a multi-bit parallel DATA output + a
    # valid output.
    if not _has(text, "series-parallel", "serial-to-parallel",
                "serial to parallel", "series parallel", "serial parallel"):
        return None
    # The fixed counter does not interpret additional reception-state contracts.
    if re.search(r"\b(?:partial|incomplete|invalid|consecutive|abort(?:s|ed|ing)?|"
                 r"cancel(?:s|led|ling|ed|ing)?)\b",
                 text, re.I):
        return None
    clk = _pick_clk(ins)
    rst = _pick_rst(ins)
    if clk is None or rst is None:
        return None
    in_data = _data_ports(ins)
    out_data = _data_ports(outs)
    if len(in_data) != 1 or len(out_data) != 1:
        return None
    din_name, din_w = in_data[0]
    if din_w != 1:  # serial input must be one bit wide
        return None
    dout_name, dout_w = out_data[0]
    vins = _valid_ports(ins)
    vouts = _valid_ports(outs)
    if len(vins) != 1 or len(vouts) != 1:
        return None
    dvin = vins[0][0]
    dvout = vouts[0][0]
    # parallel width from the output port; else from a stated "N-bit data" token.
    w = dout_w if dout_w > 1 else None
    if w is None:
        w = _int_after(text, r"(\d+)-bit data", r"(\d+) input data",
                       r"(\d+) bits wide")
    if w is None or w < 2:
        return None
    order = _parse_bit_order(text)
    if order is None:
        return None  # §4.05: bit-order unstated -> SKIP
    from _reset_input_semantics import event_declarations
    from serial_protocol_fsm_synth import _reset_kind
    edges = {e["edge"] for e in event_declarations(text, clock_name=clk) if e["name"] == clk}
    if len(ins) != 4 or len(outs) != 2 or edges != {"posedge"} or _reset_kind(text, rst) != (True, False):
        return None
    facts = [rf"accept[^.]*iff\s+{re.escape(dvin)}\s*=\s*1\b",
             rf"{re.escape(dvin)}\s*=\s*0[^.]*\bhold\w*\b",
             r"reset\s+clears?\s+all\s+receiver\s+state\s+and\s+outputs?\s+to\s+(?:zero|0)\b",
             rf"{re.escape(dvout)}\s*=\s*1\s+for\s+one\s+cycle\b",
             rf"clock\s+immediately\s+after\s+{w}\s+accepted\s+samples\b",
             r"output[- ]cycle\s+ignores?\s+input"]
    if not all(re.search(fact, text, re.I) for fact in facts):
        return None
    cntw = max(1, (w).bit_length())  # counts 0..w inclusive
    # MSB-first: shift new bit into LSB, first-received bit migrates to MSB ->
    #   {din_tmp[w-2:0], din_serial}. LSB-first: shift new bit into MSB ->
    #   {din_serial, din_tmp[w-1:1]}.
    if order == "msb_first":
        shift = f"        else if ({dvin} && cnt <= {w-1}) {din_name}_tmp <= {{{din_name}_tmp[{w-2}:0], {din_name}}};"
    else:  # lsb_first
        shift = f"        else if ({dvin} && cnt <= {w-1}) {din_name}_tmp <= {{{din_name}, {din_name}_tmp[{w-1}:1]}};"
    body = [f"module {top} (",
            f"    input              {clk},",
            f"    input              {rst},",
            f"    input              {din_name},",
            f"    input              {dvin},",
            f"    output reg [{w-1}:0]   {dout_name},",
            f"    output reg         {dvout}",
            ");",
            f"    reg [{w-1}:0] {din_name}_tmp;",
            f"    reg [{cntw-1}:0] cnt;",
            f"    always @(posedge {clk} or negedge {rst}) begin",
            f"        if (!{rst})        cnt <= 0;",
            f"        else if (cnt == {w}) cnt <= 0;",
            f"        else if ({dvin}) cnt <= cnt + 1;",
            "    end",
            f"    always @(posedge {clk} or negedge {rst}) begin",
            f"        if (!{rst})                       {din_name}_tmp <= 0;",
            shift,
            "    end",
            f"    always @(posedge {clk} or negedge {rst}) begin",
            f"        if (!{rst}) begin",
            f"            {dvout}    <= 0;",
            f"            {dout_name} <= 0;",
            f"        end else if (cnt == {w}) begin",
            f"            {dvout}    <= 1;",
            f"            {dout_name} <= {din_name}_tmp;",
            "        end else begin",
            f"            {dvout}    <= 0;",
            "        end",
            "    end",
            "endmodule"]
    return "\n".join(body) + "\n"


# ============================================================ dispatcher
_SHAPES = [_try_serial2parallel]


def synth(prompt_text: str, top: str = _DEFAULT_TOP) -> Optional[str]:
    """Parse the serdes / width-converter prompt and EMIT RTL, or None (SKIP).

    `top` is used verbatim; when it is the caller default ("TopModule") the
    prompt's 'Module name:' token is used instead. Returns None on any §4.05
    ambiguity (unstated width, unstated packing / bit-order, missing interface).
    """
    if not prompt_text or not prompt_text.strip():
        return None
    name = top
    if top == _DEFAULT_TOP:
        name = _module_name(prompt_text) or top
    ins, outs = _ports(prompt_text)
    for shape in _SHAPES:
        out = shape(prompt_text, name, ins, outs)
        if out:
            return out
    return None


# ============================================================ CLI
def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True, help="spec prompt text file")
    ap.add_argument("--top", default=_DEFAULT_TOP, help="override module name")
    a = ap.parse_args(argv)
    text = Path(a.prompt).read_text(errors="replace")
    out = synth(text, top=a.top)
    if out is None:
        print("// SKIP: serdes_width_synth declined (no matching shape / §4.05 ambiguity)",
              file=sys.stderr)
        return 2
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
