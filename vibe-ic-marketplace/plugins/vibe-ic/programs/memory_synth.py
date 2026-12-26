#!/usr/bin/env python3
"""Emit input-specified RAM and complete ROM structures, or return None."""
from __future__ import annotations

import os
import re
import sys
from typing import Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from dff_edge_synth import _clock_edge

Port = Tuple[str, int]  # (name, width)

_NOT_A_PORT_NAME = {
    "signed", "unsigned", "wire", "reg", "logic", "input", "output", "inout",
    "module", "endmodule", "parameter", "localparam",
}


# --------------------------------------------------------------------------- #
# module name — from input.prompt + input.context ONLY (via the bridge). The
# when the name is stated in neither the prompt nor the context, return None
# --------------------------------------------------------------------------- #
def _toplevel(record: dict) -> Optional[str]:
    try:
        import record_prompt_context_bridge as _bridge
        return _bridge.toplevel_name(record)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
#   - **`data_in`** (DATA_WIDTH bits): ...
#   - **`data_in`** (8-bits, [7:0]): ...
#   - **`full`** (1 bit): ...
#   - `clock` (1 bit): ...
#   - **`din`** (`DATA_WIDTH` bits, [DATA_WIDTH - 1:0]): ...
# A parameterized width (`DATA_WIDTH bits` / `[DATA_WIDTH-1:0]`) resolves to the
# STATED parameter default. A data port whose width is unresolved is DROPPED, which
# forces a §4.05 SKIP upstream rather than a phantom width.
# --------------------------------------------------------------------------- #
def _param_defaults(prompt: str) -> Dict[str, int]:
    """STATED parameter defaults: `DATA_WIDTH` (default = 8) / `Default value is 8
    bits.`. A definition line `- **`NAME`**: <desc>. Default value is N` ties NAME to
    N even across a sentence break, so the `default` scan is anchored per-LINE on the
    bullet that introduces NAME (the desc may contain a sentence period)."""
    out: Dict[str, int] = {}
    # per-line: a bullet introducing a parameter NAME whose SAME line states a default.
    for ln in prompt.splitlines():
        m = re.match(r"\s*[-*]\s*\*{0,2}`?([A-Za-z_][A-Za-z0-9_]*)`?\*{0,2}\b", ln)
        if not m:
            continue
        name = m.group(1)
        if name.lower() in _NOT_A_PORT_NAME:
            continue
        dm = re.search(r"default(?:\s+value)?(?:\s+of)?\s*(?:is\s+|=\s*)?`?(\d+)`?",
                       ln, re.I)
        if dm:
            out.setdefault(name, int(dm.group(1)))
    # inline `NAME (default = 8)` / `NAME, with a default value of 8`.
    for m in re.finditer(
        r"`?([A-Za-z_][A-Za-z0-9_]*)`?[^.\n]{0,60}?default(?:\s+value)?(?:\s+of)?\s*"
        r"(?:is\s+|=\s*)?`?(\d+)`?", prompt):
        out.setdefault(m.group(1), int(m.group(2)))
    for m in re.finditer(r"`?([A-Za-z_][A-Za-z0-9_]*)`?\s*\(\s*default\s*=\s*(\d+)\s*\)",
                         prompt):
        out.setdefault(m.group(1), int(m.group(2)))
    for m in re.finditer(r"parameter\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(\d+)", prompt):
        out.setdefault(m.group(1), int(m.group(2)))
    return out


def _width_from_cell(cell: str, params: Dict[str, int]) -> Optional[int]:
    """Resolve a declared width from a `(...)` interface cell."""
    # explicit [hi:lo]
    m = re.search(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]", cell)
    if m:
        return abs(int(m.group(1)) - int(m.group(2))) + 1
    # parameterized [`P`-1:0] / [P-1:0]
    m = re.search(r"\[\s*`?([A-Za-z_]\w*)`?\s*-\s*1\s*:\s*0\s*\]", cell)
    if m and m.group(1) in params:
        return params[m.group(1)]
    # a parameter token used as the width itself: `DATA_WIDTH bits`
    m = re.search(r"`?([A-Za-z_][A-Za-z0-9_]*)`?\s*-?\s*bits?\b", cell, re.I)
    if m and m.group(1) in params:
        return params[m.group(1)]
    # an `N-bit(s)` literal token
    m = re.search(r"\b(\d+)\s*-?\s*bits?\b", cell, re.I)
    if m:
        return int(m.group(1))
    if re.search(r"\b1\s*-?\s*bit\b", cell, re.I) or re.search(r"\(\s*1\s*\)", cell):
        return 1
    return None


_PORT_LINE_RE = re.compile(
    r"""^\s*(?:\d+\.\s*)?[-*]?\s*\*{0,2}`?([A-Za-z_]\w*)`?\*{0,2}\s*   # **`name`**
        \(([^)]*)\)""",                                              # (...)
    re.X)

_PORT_LINE_NOWIDTH_RE = re.compile(
    r"^\s*(?:\d+\.\s*)?[-*]\s*\*{0,2}`?([A-Za-z_]\w*)`?\*{0,2}\s*[:—\-]\s*(.+)$")


def _section_ports(prompt: str, header_words, params) -> List[Port]:
    """Ports listed under an `### Inputs`/`### Outputs`-style heading."""
    lines = prompt.splitlines()
    ports: List[Port] = []
    in_sec = False
    for ln in lines:
        h = re.match(r"^\s*#{1,6}\s*(.+?)\s*$", ln) or re.match(
            r"^\s*\d*\.?\s*\*\*(.+?)\*\*\s*:?\s*$", ln)
        if h:
            label = h.group(1).strip().lower().rstrip(":")
            label = re.sub(r"[`*]", "", label)
            in_sec = any(w == label or label.startswith(w) or label.endswith(w)
                         for w in header_words)
            continue
        if not in_sec:
            continue
        m = _PORT_LINE_RE.match(ln)
        if m:
            name, cell = m.group(1), m.group(2)
        else:
            m2 = _PORT_LINE_NOWIDTH_RE.match(ln)
            if not m2:
                continue
            name, cell = m2.group(1), m2.group(2)
        if name.lower() in _NOT_A_PORT_NAME:
            continue
        w = _width_from_cell(cell, params)
        if w is None:
            if re.search(r"(?i)(clk|clock|rst|reset|_n$|_en$|enable|valid|ready|"
                         r"full|empty|push|pop|write|read|wen|ren|inc|overflow|"
                         r"underflow|count_?en|stop|start|load)", name):
                w = 1
            else:
                continue
        ports.append((name, w))
    return ports


def _interface(prompt: str) -> Optional[Tuple[List[Port], List[Port], Dict[str, int]]]:
    params = _param_defaults(prompt)
    ins = _section_ports(
        prompt, ("inputs", "input ports", "input port", "input"), params)
    outs = _section_ports(
        prompt, ("outputs", "output ports", "output port", "output"), params)
    # Identical declarations may repeat, but two widths or two directions
    # for the same name require clarification, independent of source order.
    ins, outs = list(dict.fromkeys(ins)), list(dict.fromkeys(outs))
    if ins and outs and len({n for n, _ in ins + outs}) == len(ins) + len(outs):
        return ins, outs, params
    return None


# --------------------------------------------------------------------------- #
# role resolution helpers (chip-AGNOSTIC: by name CONVENTION, never a design name)
# --------------------------------------------------------------------------- #
def _find(ports: List[Port], *names) -> Optional[Port]:
    low = {n.lower(): (n, w) for n, w in ports}
    for nm in names:
        if nm in low:
            return low[nm]
    return None


def _find_re(ports: List[Port], pattern: str,
             width=None) -> Optional[Port]:
    rx = re.compile(pattern, re.I)
    for n, w in ports:
        if width is not None and not width(w):
            continue
        if rx.search(n):
            return (n, w)
    return None


def _clk(ins):
    return _find_re(ins, r"^(i_|w_|r_)?cl(?:k|ock)(_in)?$") or _find(ins, "clk", "clock")


def _rst(ins):
    return _find_re(ins, r"(rst|reset|areset|clr|clear)")


def _depth(prompt: str, params: Dict[str, int]) -> Optional[int]:
    """Resolve the array DEPTH (number of entries). Either a STATED literal DEPTH /
    FILO_DEPTH / 'depth of N' / '2^ADDR_WIDTH', or None (=> SKIP)."""
    # the *_DEPTH parameter default already resolved by _param_defaults wins first.
    for pkey in ("DEPTH", "FILO_DEPTH", "FIFO_DEPTH", "LIFO_DEPTH", "STACK_DEPTH",
                 "MEM_DEPTH", "RAM_DEPTH", "BUFFER_DEPTH", "NUM_ENTRIES", "ENTRIES"):
        if pkey in params:
            return params[pkey]
    low = prompt.lower()
    # `2^{ADDR_WIDTH}` / `2**ADDR_WIDTH` / "depth is 2^ADDR_WIDTH"
    m = re.search(r"2\s*[\^*]{1,2}\s*\{?\s*`?([A-Za-z_]\w*)`?\s*\}?", prompt)
    if m and m.group(1) in params:
        return 1 << params[m.group(1)]
    # an inline literal: `depth of N` / `DEPTH = N`
    m = re.search(r"\b(?:filo_|lifo_|fifo_|stack_|mem_|ram_|buffer_)?depth\b\s*"
                  r"(?:\([^)]*\)\s*)?(?:default\s*(?:value)?\s*(?:is|=|of)?\s*)?"
                  r"(?:of\s+|=\s*)?`?(\d+)`?", low)
    if m and m.group(1):
        return int(m.group(1))
    # an explicit "hold up to N entries" / "store up to N words" phrasing
    m = re.search(r"(?:hold\s+up\s+to|up\s+to|store\s+up\s+to)\s+(\d+)\s*"
                  r"(?:entries|elements|words|locations|data)", low)
    if m:
        return int(m.group(1))
    return None


def _addr_width(depth: int) -> int:
    return max(1, (depth - 1).bit_length()) if depth > 1 else 1


def _decl(direction: str, name: str, width: int, reg=False) -> str:
    kw = f"{direction} reg" if reg else direction
    return f"{kw} [{width-1}:0] {name}" if width > 1 else f"{kw} {name}"


_WIDTH_PARAM_RE = re.compile(r"(?:^|_)(?:DATA_)?WIDTH$|^WIDTH$|DWIDTH$|_DW$", re.I)
# Depth-by-entries vs depth-by-address-bits parameter names.
_DEPTH_PARAM_NAMES = ("DEPTH", "FILO_DEPTH", "FIFO_DEPTH", "LIFO_DEPTH",
                      "STACK_DEPTH", "MEM_DEPTH", "RAM_DEPTH", "BUFFER_DEPTH",
                      "NUM_ENTRIES", "ENTRIES")


# --------------------------------------------------------------------------- #
# §4.05 up-front SKIP cues (composite / extra-feature / async-CDC).
# --------------------------------------------------------------------------- #
# A memory that is one block inside a larger composite controller.
_COMPOSITE_RE = re.compile(
    r"""(?xi)
      \baxi\b | \baxi-?lite\b | \baxi-?stream\b | \baxis\b | \bapb\b | \bahb\b |
      \bwishbone\b | \bavalon\b | \btilelink\b | \buart\b | \bspi\b | \bi2c\b |
      \bjtag\b | \bpcie\b | \busb\b | \bsdram\b | \bddr\b |
      \bcache\b | \bmshr\b | \btlb\b | \bsequencer\b | \bmicrocode\b |
      \bprocessor\b | \bcpu\b | \bpipeline\s+stage | \bload[-\s]?store\b |
      \bping[-\s]?pong\b | \bskid\b | \bhuffman\b | \bperceptron\b | \bhebbian\b |
      \bsprite\b | \bvga\b | \brgb2ycbcr\b | \bbranch\s+predict
    """,
)
# Extra-feature variants the bare primitive does not cover.
_EXTRA_FEATURE_RE = re.compile(
    r"""(?xi)
      \bbist\b | \bbuilt[-\s]?in\s+self[-\s]?test\b |
      \bclock[-\s]?gat | \bgated[-\s]?clock\b | \bgated_clk\b |
      \bcollision\s+detect | \berror[-\s]?code\b | \bparity\b
    """,
)
# Async / dual-clock / gray-pointer FIFO cues — SKIP unless the gray-pointer CDC is
# explicitly + fully stated (gray-code conversion AND a multi-flop synchronizer).
# NOTE: a bare "asynchronous reset" is a single-clock design detail, NOT a dual-clock
# FIFO — the async cue must be tied to the CLOCK / domain / operation, never to the
# RESET. So `async(hronous)` only fires when it modifies clock/operation/read/write/
# FIFO/buffer, and an explicit asynchronous-RESET phrase is excluded.
_ASYNC_FIFO_RE = re.compile(
    r"""(?xi)
      dual[-\s]?clock | two\s+clock\s+domain | \bcdc\b |
      clock\s+domain\s+crossing |
      \basync(?:hronous)?\s+(?:fifo|filo|buffer|clock|operation|write|read|
        and\s+simultaneous|domain) |
      (?:fifo|filo|buffer)[^.\n]{0,30}\basync(?:hronous)? |
      (?:w_?clk|wr_?clk|wclk)\b[^.\n]{0,40}\b(?:r_?clk|rd_?clk|rclk)\b |
      (?:r_?clk|rd_?clk|rclk)\b[^.\n]{0,40}\b(?:w_?clk|wr_?clk|wclk)\b
    """,
)
# An asynchronous *reset* phrase that must NOT be read as an async-CDC FIFO cue.
_ASYNC_RESET_PHRASE_RE = re.compile(
    r"(?i)asynchronous(?:\s+active[-\s]?\w+)?\s+reset")


def _is_modify_task(record: dict) -> bool:
    ic = (record.get("input") or {}).get("context")
    return isinstance(ic, dict) and any(
        isinstance(v, str) and v.strip() for v in ic.values())


# =========================================================================== #
# FAMILY 1 — synchronous FIFO (single-clock circular buffer, full/empty)
# =========================================================================== #


# =========================================================================== #
# FAMILY 2 — LIFO / stack (push/pop, full/empty, combinational top read)
# =========================================================================== #


# =========================================================================== #
# FAMILY 3 — single- / dual-port RAM (depth/width parsed, sync or async read)
# =========================================================================== #
def _try_ram(prompt: str, ins, outs, params, top) -> Optional[str]:
    low = prompt.lower()
    if not re.search(r"\bram\b|random[-\s]access\s+memory|register\s+array|"
                     r"\bmemory\s+array\b", low):
        return None
    if re.search(r"read[-\s]?only|\brom\b", low) and not re.search(r"\bram\b", low):
        return None  # a pure ROM -> _try_rom
    # exclude register file (handled separately by name + multi-read-port shape)
    if re.search(r"register\s+file|regfile", low):
        return None

    clk = _clk(ins)
    if clk is None or clk[1] != 1:
        return None
    W = None
    for pkey in ("DATA_WIDTH", "WIDTH", "DWIDTH"):
        if pkey in params:
            W = params[pkey]
            break
    depth = _depth(prompt, params)
    wdata = _find_re(ins, r"(write_?data|wr_?data|w_?data|data_?in|din|wdata)",
                     width=lambda w: w >= 1)
    rdata = _find_re(outs, r"(read_?data|rd_?data|r_?data|data_?out|dout|rdata|q)",
                     width=lambda w: w >= 1)
    if wdata is None or rdata is None:
        return None
    if W is None:
        W = wdata[1]
    if wdata[1] != W or rdata[1] != W:
        return None
    if depth is None or depth < 2:
        return None
    aw = _addr_width(depth)

    wen = _find_re(ins, r"^(write_?en|wr_?en|wen|w_en|we|write)$",
                   width=lambda w: w == 1)
    # Exact role names: an unanchored r_?addr also matched wr_addr,
    # making a valid separate-read/write interface declare one port twice.
    waddr = _find_re(ins, r"^(write_?addr|wr_?addr|w_?addr|waddr)$")
    raddr = _find_re(ins, r"^(read_?addr|rd_?addr|r_?addr|raddr)$")
    addr = _find_re(ins, r"(^addr$|^address$|^a$)")
    ren = _find_re(ins, r"^(read_?en|rd_?en|ren|r_en|re|read)$",
                   width=lambda w: w == 1)
    rst = _rst(ins)

    # dual-port: distinct write_addr + read_addr; single-port: one shared addr.
    dual = waddr is not None and raddr is not None
    single = not dual and addr is not None
    if not (dual or single):
        return None
    if wen is None:
        return None
    addresses = (waddr, raddr) if dual else (addr,)
    expected = [clk, wen, wdata, *addresses]
    if len({port[0] for port in expected}) != len(expected) or set(expected) != set(ins):
        return None
    # Never infer a different port width from depth. An undersized address
    # cannot reach every stated entry. A wider explicit bus is supported only
    # with an explicit invalid-address contract we can implement.
    if any(port[1] < aw for port in addresses):
        return None
    oversized = any(port[1] > aw for port in addresses)
    # Recognize only the precise supplied zero-read/no-write contract.
    # A second, unsupported out-of-range clause cannot be silently ignored.
    # Match affirmative standalone clauses, not a phrase inside a negated,
    # conditional, or quoted statement. Also admit the explicit conjunction.
    clause_start = r"(?:^|(?<=[.;!?\n]))\s*"
    clause_end = r"(?=\s*(?:[.;!?\n]|$))"
    read_zero = r"out[-\s]+of[-\s]+range\s+reads?\s+(?:return|produce)\s+(?:zero|0)\b"
    write_ignored = r"out[-\s]+of[-\s]+range\s+writes?\s+(?:are\s+ignored|have\s+no\s+effect)\b"
    invalid_reads = re.findall(clause_start + read_zero + clause_end, low)
    invalid_writes = re.findall(clause_start + write_ignored + clause_end, low)
    combined = re.findall(clause_start + r"(?:" + read_zero + r"\s+and\s+" + write_ignored +
                          r"|" + write_ignored + r"\s+and\s+" + read_zero + r")" + clause_end, low)
    invalid_mentions = re.findall(r"\bout[-\s]+of[-\s]+range\b", low)
    # Do not silently pick a winner if the input also describes another
    # address/range mapping. Such behavior needs the existing fallback.
    address_subject = r"\b(?:address(?:es)?|access(?:es)?|indices|index|locations?)\b"
    alternate = (r"\b(?:wrap\w*|alias\w*|modulo|truncat\w*|clip\w*|saturat\w*|"
                 r"mirror\w*|fold\w*)\b")
    beyond = r"\b(?:above|beyond|outside|exceed\w*)\b"
    within_clause = r"[^.?!;\n]{0,120}"
    other_invalid = bool(re.search(r"\binvalid\s+address(?:es)?\b|" + address_subject +
                                   within_clause + r"(?:" + beyond + r"|" + alternate + r")|" +
                                   alternate + within_clause + address_subject, low))
    valid_only_mentions = re.findall(r"\bonly\s+address(?:es)?\b", low)
    valid_only_clauses = re.findall(clause_start +
        rf"only\s+address(?:es)?\s+0\s*(?:through|to|\.\.|-)\s*{depth-1}\b"
        r"\s+(?:are\s+(?:used|accessed)|may\s+be\s+accessed)\b" + clause_end, low)
    valid_only = bool(valid_only_clauses and len(valid_only_clauses) == len(valid_only_mentions))
    if (oversized or invalid_mentions or valid_only_mentions) and re.search(
            address_subject + within_clause + r"\bmap(?:s|ped|ping)?\b|" +
            r"\bmap(?:s|ped|ping)?\b" + within_clause + address_subject, low):
        other_invalid = True
    if valid_only_mentions and not valid_only:
        return None
    guard_invalid = bool((invalid_reads or combined) and (invalid_writes or combined) and not other_invalid
                         and len(invalid_mentions) == len(invalid_reads) + len(invalid_writes) + 2 * len(combined))
    if (invalid_mentions or other_invalid) and not guard_invalid:
        return None
    if oversized and not (guard_invalid or valid_only):
        return None

    sync_read = bool(re.search(
        r"\bsynchronous\s+read|registered\s+read|read\s+is\s+synchronous|"
        r"read\s+data\s+is\s+registered|on\s+(?:the\s+)?(?:rising|clock)\s+edge"
        r"[^.\n]{0,60}read", low))
    async_read = bool(re.search(
        r"asynchronous\s+read|combinational\s+read|read\s+is\s+(?:asynchronous|"
        r"combinational)|read\s+data\s+is\s+available\s+(?:immediately|"
        r"combinational)", low))
    # Only a continuously visible word updated by the write edge is
    # implemented. Do not silently turn hold/read-first into write-through.
    # Match the complete supported clause so a negation or condition cannot
    # accidentally authorize it. Leave other policies for the author.
    for clause in re.split(r"[.?!;\n]", low):
        if re.fullmatch(r"\s*on (?:a )?same[- ]address collision,? (?:the )?read "
                        r"returns (?:the )?new (?:word|data|value) after the write edge\s*", clause):
            continue
        if re.search(r"\b(?:read[- ]first|no[- ]change|read[- ]during[- ]write|"
                     r"collisions?|(?:previous|old)[- ](?:word|data|value|contents)|same[- ]address(?:es)?|"
                     r"matching addresses|simultaneous read/write|(?:holds?|retains?) (?:its |the )?"
                     r"(?:output|value|data))\b", clause):
            return None
        # An explicitly returned pre-write value is not the continuously
        # visible post-edge word implemented here. Recognize that requirement
        # independent of port names or whether the collision is spelled out.
        if re.search(r"\b(?:returns?|reads?)\s+(?:the\s+)?(?:stored\s+)?"
                     r"(?:contents|word|data|value)\s+(?:from\s+)?"
                     r"(?:before|prior\s+to)\s+(?:the\s+)?write\b", clause):
            return None
    if sync_read or not async_read:
        # Registered-read latency is not parsed by this emitter.
        return None

    edge_prompt = re.sub(r"\brising(?:\s+clock)?\s+edge\b", "posedge", prompt, flags=re.I)
    edge_prompt = re.sub(r"\bfalling(?:\s+clock)?\s+edge\b", "negedge", edge_prompt, flags=re.I)
    if rst or ren or _clock_edge(edge_prompt) != "posedge" or len(outs) != 1 or len(ins) != (5 if dual else 4):
        return None
    if not re.search(rf"\b{re.escape(wen[0])}\s*(?:=\s*1|is\s+high)\b", prompt) or re.search(r"initial|power.up", low):
        return None
    clk_n = clk[0]
    wdata_n, rdata_n = wdata[0], rdata[0]
    waddr_n = (waddr or addr)[0]
    raddr_n = (raddr or addr)[0]
    wen_n = wen[0]

    decls = [_decl("input", clk_n, 1)]
    if rst:
        decls.append(_decl("input", rst[0], 1))
    decls.append(_decl("input", wen_n, 1))
    if dual:
        decls.append(_decl("input", waddr_n, waddr[1]))
        decls.append(_decl("input", raddr_n, raddr[1]))
    else:
        decls.append(_decl("input", addr[0], addr[1]))
    decls.append(_decl("input", wdata_n, W))
    if ren:
        decls.append(_decl("input", ren[0], 1))
    decls.append(_decl("output", rdata_n, W, reg=sync_read))

    lines = [
        f"// program-SOLVED {'dual' if dual else 'single'}-port RAM "
        f"({'sync' if sync_read else 'async'} read, stated depth/width); "
        "deterministic, no AI.",
        f"module {top} (",
        "    " + ",\n    ".join(decls),
        ");",
        f"    localparam DEPTH = {depth};",
        f"    reg [{W-1}:0] mem [0:DEPTH-1];",
        f"    always @(posedge {clk_n}) begin",
        f"        if ({wen_n}" + (f" && {waddr_n} < DEPTH" if guard_invalid else "") +
        f") mem[{waddr_n}] <= {wdata_n};",
        "    end",
    ]
    read_expr = f"mem[{raddr_n}]"
    if guard_invalid:
        read_expr = f"({raddr_n} < DEPTH) ? {read_expr} : {W}'d0"
    lines += [f"    assign {rdata_n} = {read_expr};"]
    lines += ["endmodule", ""]
    return "\n".join(lines)


# =========================================================================== #
# FAMILY 4 — ROM (stated contents table, address in, data out)
# =========================================================================== #
_HEX_LIT_RE = re.compile(r"(\d+)'h([0-9A-Fa-f_]+)")


def _try_rom(prompt: str, ins, outs, params, top) -> Optional[str]:
    low = prompt.lower()
    if not re.search(r"\brom\b|read[-\s]?only\s+memory", low):
        return None
    addr = _find_re(ins, r"(addr|address)")
    dout = _find_re(outs, r"(data_?out|dout|^q$|read_?data|rdata|data)",
                    width=lambda w: w > 1)
    if addr is None or dout is None:
        return None
    aw = addr[1]
    dw = dout[1]
    addr_n, dout_n = addr[0], dout[0]

    # Contents MUST be ENUMERATED. Two stated forms:
    #  (a) a "locations 0 through K" range + (K+1) hex literals of the data width;
    #  (b) an explicit "address A : value V" / "mem[A] = V" table.
    contents: Dict[int, int] = {}
    for m in re.finditer(r"(?:mem|rom|data)?\s*\[\s*(\d+)\s*\]\s*[:=]\s*"
                         r"(?:\d+'h)?([0-9A-Fa-f]+)", prompt):
        if int(m.group(1)) in contents:
            return None
        contents[int(m.group(1))] = int(m.group(2), 16)
    if not contents:
        for m in re.finditer(r"(?:address|addr|location)\s*`?(\d+)`?\s*[:=\-]\s*"
                             r"(?:\d+'h)?`?([0-9A-Fa-f]+)`?", prompt, re.I):
            if int(m.group(1)) in contents:
                return None
            contents[int(m.group(1))] = int(m.group(2), 16)
    if not contents:
        rng = re.search(r"locations?\s+(\d+)\s+through\s+(\d+)", prompt, re.I)
        lits = [(int(b), int(v.replace("_", ""), 16))
                for b, v in _HEX_LIT_RE.findall(prompt)]
        data_lits = [val for bits, val in lits if bits == dw]
        if rng and data_lits:
            lo, hi = int(rng.group(1)), int(rng.group(2))
            if hi - lo + 1 == len(data_lits):
                for i, val in enumerate(data_lits):
                    contents[lo + i] = val
    if not contents:
        return None  # §4.05: contents not enumerated -> never fabricate
    depth = 1 << aw
    if sorted(contents) != list(range(depth)) or any(value >= (1 << dw) for value in contents.values()):
        return None

    sync = bool(re.search(r"\bsynchronous|registered|clocked|on\s+(?:the\s+)?"
                          r"(?:rising|clock)\s+edge", low))
    clk = _clk(ins)
    if len(outs) != 1 or len(ins) != (2 if sync else 1) or (sync and (not clk or _clock_edge(prompt) != "posedge")):
        return None
    if not sync and not re.search(r"combinational|asynchronous\s+read", low):
        return None
    body = [f"// program-SOLVED ROM (stated contents table); deterministic, no AI.",
            f"module {top} ("]
    decls = []
    if sync and clk:
        decls.append(_decl("input", clk[0], 1))
    decls.append(_decl("input", addr_n, aw))
    decls.append(_decl("output", dout_n, dw, reg=True))
    body.append("    " + ",\n    ".join(decls))
    body.append(");")
    body.append(f"    reg [{dw-1}:0] mem [0:{depth-1}];")
    body.append("    initial begin")
    for a in sorted(contents):
        body.append(f"        mem[{a}] = {dw}'h{contents[a]:0{(dw+3)//4}X};")
    body.append("    end")
    if sync and clk:
        body.append(f"    always @(posedge {clk[0]}) {dout_n} <= mem[{addr_n}];")
    else:
        body.append(f"    always @(*) {dout_n} = mem[{addr_n}];")
    body.append("endmodule")
    body.append("")
    return "\n".join(body)


# =========================================================================== #
# FAMILY 5 — register file (#regs + #read/#write ports parsed, combinational read)
# =========================================================================== #


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
_BUILDERS = (_try_ram, _try_rom)
_BUILDER_FAMILY = {
    "_try_ram": "ram",
    "_try_rom": "rom",
}


def solve(record: dict) -> Optional[str]:
    if not isinstance(record, dict):
        return None
    top = _toplevel(record)
    if not top:
        return None
    prompt = (record.get("input") or {}).get("prompt") or ""
    if not prompt.strip():
        return None
    # a "modify the existing RTL" task ships prior code in input['context'] -> SKIP.
    if _is_modify_task(record):
        return None
    # §4.05 up-front composite / extra-feature SKIP.
    if _COMPOSITE_RE.search(prompt) or _EXTRA_FEATURE_RE.search(prompt):
        return None

    iface = _interface(prompt)
    if not iface:
        return None
    ins, outs, params = iface
    for fn in _BUILDERS:
        try:
            rtl = fn(prompt, ins, outs, params, top)
        except Exception:
            rtl = None
        if rtl:
            return rtl
    return None


def family_of(record: dict) -> Optional[str]:
    """Reporting helper: the family name this record solves under, or None."""
    if not isinstance(record, dict):
        return None
    top = _toplevel(record) or "top"
    prompt = (record.get("input") or {}).get("prompt") or ""
    if _is_modify_task(record):
        return None
    if _COMPOSITE_RE.search(prompt) or _EXTRA_FEATURE_RE.search(prompt):
        return None
    iface = _interface(prompt)
    if not iface:
        return None
    ins, outs, params = iface
    for fn in _BUILDERS:
        try:
            if fn(prompt, ins, outs, params, top):
                return _BUILDER_FAMILY[fn.__name__]
        except Exception:
            continue
    return None


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--jsonl", required=True, help="Input records in JSONL")
    ap.add_argument("--id", help="solve only this record id")
    ap.add_argument("--emit", action="store_true", help="print emitted RTL")
    a = ap.parse_args(argv)
    recs = [json.loads(l) for l in open(a.jsonl)]
    n = 0
    fam: Dict[str, int] = {}
    ids: List[str] = []
    for r in recs:
        if a.id and r.get("id") != a.id:
            continue
        rtl = solve(r)
        if rtl:
            n += 1
            k = family_of(r)
            fam[k] = fam.get(k, 0) + 1
            ids.append(f"{r.get('id')}[{k}]")
            if a.emit or a.id:
                print(f"=== {r.get('id')}  family={k} ===")
                print(rtl)
    print(f"solved={n}/{len(recs)}  families={fam}")
    for i in ids:
        print("  ", i)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
