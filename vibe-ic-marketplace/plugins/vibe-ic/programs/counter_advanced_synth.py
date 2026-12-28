#!/usr/bin/env python3
"""Emit supported counters from explicit input facts."""
from __future__ import annotations

import os
import re
import sys


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def _parse_ports(prompt):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import port_parser  # bullet form OR Verilog module header (v2/human twins)
    return port_parser.parse_ports(prompt)


def _emit(top, ports_decl, body):
    return (
        f"module {top} (\n"
        + ",\n".join("  " + p for p in ports_decl)
        + "\n);\n\n"
        + body
        + "\nendmodule\n"
    )


def _decl(direction, name, width, reg=False):
    kw = f"{direction} reg" if reg else direction
    return f"{kw} [{width-1}:0] {name}" if width > 1 else f"{kw} {name}"


def _find(names, lows, *cands):
    """First port whose lower-cased name is one of *cands."""
    return next((n for n, l in zip(names, lows) if l in cands), None)


# --------------------------------------------------------------------------- #
# (a) multi-digit BCD up counter (ripple carry + per-upper-digit enable out)
# --------------------------------------------------------------------------- #
def _try_bcd_counter(prompt, ins, outs, top):
    low = prompt.lower()
    # STATED structure: an N-digit BCD / binary-coded-decimal counter.
    if not re.search(r"\bbcd\b|binary[- ]coded[- ]decimal", low):
        return None
    if "counter" not in low:
        return None
    # A time-of-day clock (hh/mm/ss, 12-hour, am/pm) is a DIFFERENT shape ->
    # let _try_clock own it. (Note: NOT the clock *signal* — "clock" alone, as in
    # "positive edge of the clock", is the clk input, not a wall clock.)
    if re.search(r"\bhours?\b|\bminutes?\b|\bseconds?\b|12-hour|am/pm", low):
        return None
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    rst = _find(in_names, in_low, "reset", "rst")
    if clk is None or rst is None:
        return None
    # sync active-high reset only (async needs different RTL).
    from _specrtl_common import reset_traits
    if reset_traits(prompt, rst) != (False, True):
        return None

    # the digit bus 'q' (width multiple of 4) — exactly the wide output.
    q = next(((n, w) for (n, w) in outs if w >= 4 and w % 4 == 0), None)
    if q is None:
        return None
    q_name, q_w = q
    from canonical_primitive_synth import stated_clock_edge
    clock_edge = stated_clock_edge(prompt, clk)
    if clock_edge is None:
        return None
    if not re.search(r"reset\w*[^.\n]{0,80}?(?:" + re.escape(q_name.lower())
                     + r"|counter|digits)[^.\n]{0,30}?\bto\s+(?:0|zero)\b", low):
        return None
    ndig = q_w // 4
    if ndig < 2:
        return None  # single digit is the plain modulo-10 counter (other module)

    # The number of digits must be STATED and agree with the bus width.
    md = re.search(r"(\d+)[- ]digit", low)
    if not md or int(md.group(1)) != ndig:
        return None

    # The enable output (one bit per UPPER digit: digits [ndig-1 .. 1]).
    ena = next(((n, w) for (n, w) in outs if (n, w) != q), None)
    ena_name = ena_w = None
    if ena is not None:
        ena_name, ena_w = ena
        if ena_w != ndig - 1:
            return None  # an enable bus that isn't exactly the upper digits -> SKIP
        # and the prompt must describe it as a per-digit increment-enable.
        if not re.search(r"enable[^.]{0,160}increment|increment[^.]{0,160}enable",
                         low, re.S):
            return None
    if len(outs) != (2 if ena is not None else 1):
        return None  # extra unexplained outputs -> SKIP

    # No extra control inputs beyond clk / reset (the BCD counter free-runs).
    extra = [n for n in in_names if n not in (clk, rst)]
    if extra:
        return None

    import port_parser
    declared = []
    port_parser._bullet_ports(prompt, declared)
    port_parser._header_ports(prompt, declared)
    ranges = {}
    for name, left, right in declared:
        if name not in (q_name, ena_name):
            continue
        span = (left, right)
        if name in ranges and ranges[name] != span:
            return None
        if abs(left - right) + 1 != (q_w if name == q_name else ena_w):
            return None
        if name == q_name and span != (q_w - 1, 0):
            return None
        ranges[name] = span
    if any(width != 1 for _, width in ins):
        return None

    # ---- emit (general N-digit ripple BCD; reset to all-zero) ----
    # enable[i] = all lower digits are 9 (digit 0 always enabled). The ena port,
    # if present, exposes enable[ndig-1 : 1] -> bits [3:1] for 4 digits.
    enable_terms = ["1'b1"]  # digit 0 always counts
    for i in range(1, ndig):
        # lower i digits (i*4 bits) all == 9...9
        nines = "9" * i
        enable_terms.append(f"{q_name}[{i*4-1}:0] == {i*4}'h{nines}")
    enable_concat = "{" + ", ".join(reversed(enable_terms)) + "}"

    ports = [f"input {clk}", f"input {rst}"]
    if ena_name is not None:
        span = ranges.get(ena_name)
        ports.append(f"output [{span[0]}:{span[1]}] {ena_name}" if span
                     else _decl("output", ena_name, ena_w))
    ports.append(_decl("output", q_name, q_w, reg=True))

    body = [f"  wire [{ndig-1}:0] enable = {enable_concat};\n"]
    if ena_name is not None:
        body.append(f"  assign {ena_name} = enable[{ndig-1}:1];\n")
    body.append(f"  integer i;\n")
    body.append(f"  always @({clock_edge} {clk}) begin\n")
    body.append(f"    if ({rst}) begin\n")
    body.append(f"      {q_name} <= 0;\n")
    body.append(f"    end else begin\n")
    body.append(f"      for (i = 0; i < {ndig}; i = i + 1) begin\n")
    body.append(f"        if (enable[i]) begin\n")
    body.append(f"          if ({q_name}[i*4 +: 4] == 9)\n")
    body.append(f"            {q_name}[i*4 +: 4] <= 0;\n")
    body.append(f"          else\n")
    body.append(f"            {q_name}[i*4 +: 4] <= {q_name}[i*4 +: 4] + 1;\n")
    body.append(f"        end\n")
    body.append(f"      end\n")
    body.append(f"    end\n")
    body.append(f"  end\n")
    return _emit(top, ports, "".join(body))


# --------------------------------------------------------------------------- #
# (b) saturating up/down counter (clamp at both ends, no wrap)
# --------------------------------------------------------------------------- #
def _try_saturating(prompt, ins, outs, top):
    low = prompt.lower()
    if not re.search(r"saturat", low):
        return None
    if len(outs) != 1:
        return None
    q_name, q_w = outs[0]
    if q_w < 1:
        return None
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    if clk is None:
        return None

    from canonical_primitive_synth import stated_clock_edge
    clock_edge = stated_clock_edge(prompt, clk)
    if clock_edge is None:
        return None

    # reset must be STATED. Support BOTH sync active-high AND async active-high.
    # Detect the reset port (named *reset / *rst / areset).
    rst = next((n for n in in_names
                if re.search(r"reset|rst", n, re.I)), None)
    if rst is None:
        return None
    from _specrtl_common import reset_traits
    is_async, high = reset_traits(prompt, rst, edge_level=True)
    if is_async is None or not high:
        return None

    # reset VALUE must be STATED (e.g. "resets ... to 2'b01" / "to weakly ...").
    mrv = re.search(r"reset[^.]{0,120}?to\s+"
                    r"(?:(\d+)'b([01]+)|(?:weak\w*\s+\w+[- ]?\w*\s*\()?"
                    r"(\d+)'b([01]+)\)?|(\d+))", low)
    reset_val = None
    if mrv:
        if mrv.group(2) is not None:
            reset_val = int(mrv.group(2), 2)
        elif mrv.group(4) is not None:
            reset_val = int(mrv.group(4), 2)
        elif mrv.group(5) is not None:
            reset_val = int(mrv.group(5))
    if reset_val is None:
        return None

    # clamp bounds must be STATED ("up to a maximum of MAX", "down to a minimum
    # of MIN").
    mmax = re.search(r"max(?:imum)?\s+of\s+(\d+)", low)
    mmin = re.search(r"min(?:imum)?\s+of\s+(\d+)", low)
    if not mmax or not mmin:
        return None
    cmax, cmin = int(mmax.group(1)), int(mmin.group(1))
    if cmax <= cmin:
        return None
    if (1 << q_w) <= cmax:
        return None  # width can't hold the stated max
    if not (cmin <= reset_val <= cmax):
        return None

    # the two control inputs: a "valid"/enable that GATES training, and a
    # direction bit. Both must be STATED with the inc/dec condition.
    others = [n for n in in_names if n not in (clk, rst)]
    if len(others) != 2:
        return None
    # increment when (gate=1 and dir=1); decrement when (gate=1 and dir=0). Find
    # the gate (the one whose ==1 appears in BOTH the inc and dec conditions) and
    # the direction (the one that is 1 for inc, 0 for dec).
    # Parse the stated condition: "increments ... when A = 1 and B = 1" /
    # "decrements ... when A = 1 and B = 0".
    inc = re.search(r"increment\w*[^.]{0,200}?(\w+)\s*=\s*1\s+and\s+(\w+)\s*=\s*1",
                    low, re.S)
    dec = re.search(r"decrement\w*[^.]{0,200}?(\w+)\s*=\s*1\s+and\s+(\w+)\s*=\s*0",
                    low, re.S)
    if not inc or not dec:
        return None
    inc_a, inc_b = inc.group(1), inc.group(2)
    dec_a, dec_b = dec.group(1), dec.group(2)
    # The common term (present in both, ==1 in both) is the gate; the term that
    # is 1 in inc and 0 in dec is the direction.
    gate = None
    direction = None
    if inc_a == dec_a and inc_b == dec_b:
        gate, direction = inc_a, inc_b           # A==1 both; B 1 vs 0
    elif inc_a == dec_b and inc_b == dec_a:
        gate, direction = inc_a, inc_b           # A gate; B dir (dec lists B first)
    else:
        return None
    # both must be real ports.
    others_low = {n.lower(): n for n in others}
    if gate.lower() not in others_low or direction.lower() not in others_low:
        return None
    gate = others_low[gate.lower()]
    direction = others_low[direction.lower()]
    if gate == direction:
        return None

    inactive = None
    if re.search(r"\b" + re.escape(gate.lower()) + r"\s*=\s*0\b", low):
        clear = re.search(r"\b" + re.escape(gate.lower()) + r"\s*=\s*0[^.\n]{0,80}?\b"
                          + re.escape(q_name.lower()) + r"\s+(?:clears?|resets?)\s+to\s+(\d+)\b", low)
        if clear is None or not cmin <= int(clear[1]) <= cmax:
            return None
        inactive = f" else {q_name} <= {int(clear[1])};"

    # ---- emit ----
    ports = [f"input {clk}"]
    sens = f"{clock_edge} {clk}"
    if is_async:
        sens += f", posedge {rst}"
    ports.append(f"input {rst}")
    ports.append(f"input {gate}")
    ports.append(f"input {direction}")
    ports.append(_decl("output", q_name, q_w, reg=True))

    body = (
        f"  always @({sens}) begin\n"
        f"    if ({rst})\n"
        f"      {q_name} <= {reset_val};\n"
        f"    else if ({gate}) begin\n"
        f"      if ({q_name} < {cmax} && {direction})\n"
        f"        {q_name} <= {q_name} + 1;\n"
        f"      else if ({q_name} > {cmin} && !{direction})\n"
        f"        {q_name} <= {q_name} - 1;\n"
        f"    end{inactive or ''}\n"
        f"  end\n"
    )
    return _emit(top, ports, body)


# --------------------------------------------------------------------------- #
# (c) down-counter timer: synchronous load + terminal count, stop at 0
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# (d) 12-hour BCD clock (hh/mm/ss two BCD digits each + pm + ena + sync reset)
# --------------------------------------------------------------------------- #
def _try_timer(prompt, ins, outs, top):
    low = prompt.lower()
    if "timer" not in low and not re.search(r"down[- ]?counter", low):
        return None
    # STATED structure: counts DOWN, asserts a terminal-count when it hits 0,
    # and is LOADED with a reload value.
    if not re.search(r"count\w*\s+down|down[- ]?counter|decrement", low):
        return None
    if not re.search(r"terminal\s+count|reach(?:es|ed)?\s+0|becomes?\s+0|"
                     r"reaches?\s+zero", low):
        return None
    if not re.search(r"\bload\s*=\s*1\s*[,,:]?\s*(?:load\w*|cop(?:y|ies))", low):
        return None
    if not re.search(r"\b(?:stops?|stays?|remains?)\b[^.\n]{0,30}?\b(?:0|zero)\b", low):
        return None

    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    load = _find(in_names, in_low, "load")
    if clk is None or load is None:
        return None
    from canonical_primitive_synth import stated_clock_edge
    edge = stated_clock_edge(prompt, clk)
    if edge is None:
        return None
    # async reset / extra reset would change the RTL -> SKIP if any reset present.
    if _find(in_names, in_low, "reset", "rst", "areset"):
        return None

    # the reload data bus: the one multi-bit input that is neither clk nor load.
    data = next(((n, w) for (n, w) in ins if n not in (clk, load) and w > 1), None)
    if data is None:
        return None
    data_name, data_w = data
    # there must be no OTHER unexplained input.
    extra = [n for (n, w) in ins if n not in (clk, load, data_name)]
    if extra:
        return None

    # exactly one 1-bit terminal-count output.
    if len(outs) != 1:
        return None
    tc_name, tc_w = outs[0]
    if tc_w != 1:
        return None

    # ---- emit ----
    ports = [f"input {clk}", f"input {load}", _decl("input", data_name, data_w),
             f"output {tc_name}"]
    body = (
        f"  reg [{data_w-1}:0] count_value;\n"
        f"  always @({edge} {clk}) begin\n"
        f"    if ({load})\n"
        f"      count_value <= {data_name};\n"
        f"    else if (count_value != 0)\n"
        f"      count_value <= count_value - 1;\n"
        f"  end\n"
        f"  assign {tc_name} = (count_value == 0);\n"
    )
    return _emit(top, ports, body)


def _try_clock(prompt, ins, outs, top):
    low = prompt.lower()
    if not re.search(r"12-hour|12 hour|am/pm|am / pm", low):
        return None
    if not re.search(r"hours?\b", low) or not re.search(r"minutes?\b", low) \
            or not re.search(r"seconds?\b", low):
        return None
    out_names = [n for n, _ in outs]
    out_map = {n.lower(): (n, w) for n, w in outs}
    if not all(k in out_map for k in ("hh", "mm", "ss", "pm")):
        return None
    hh = out_map["hh"]; mm = out_map["mm"]; ss = out_map["ss"]; pm = out_map["pm"]
    if hh[1] != 8 or mm[1] != 8 or ss[1] != 8 or pm[1] != 1:
        return None  # two BCD digits each (8 bits) + 1-bit pm; else SKIP
    if len(outs) != 4:
        return None

    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    rst = _find(in_names, in_low, "reset", "rst")
    ena = _find(in_names, in_low, "ena", "enable")
    if clk is None or rst is None or ena is None:
        return None
    from _specrtl_common import reset_traits
    if reset_traits(prompt, rst, default_high=True) != (False, True):
        return None
    # reset target must be stated 12:00 AM.
    if not re.search(r"12:00\s*am|12:00", low):
        return None
    # reset > enable priority must be stated.
    if not re.search(r"reset[^.]{0,80}(?:higher priority|priority over|than enable|"
                     r"even when not enabled)", low, re.S):
        return None
    # no extra control inputs.
    extra = [n for n in in_names if n not in (clk, rst, ena)]
    if extra:
        return None

    hh_n, mm_n, ss_n, pm_n = hh[0], mm[0], ss[0], pm[0]
    ports = [f"input {clk}", f"input {rst}", f"input {ena}",
             f"output reg {pm_n}",
             _decl("output", hh_n, 8, reg=True),
             _decl("output", mm_n, 8, reg=True),
             _decl("output", ss_n, 8, reg=True)]

    # Ripple-enable chain (canonical 12-hour BCD clock):
    #   e0: ss ones always (when ena)
    #   e1: ss tens (ss ones == 9)
    #   e2: mm ones (ss == 59)
    #   e3: mm tens (mm ones == 9 && ss == 59)
    #   e4: hh roll  (mm == 59 && ss == 59)
    #   e6: pm flip  (hh == 11 && mm == 59 && ss == 59)
    body = (
        f"  always @(posedge {clk}) begin\n"
        f"    if ({rst}) begin\n"
        f"      {pm_n} <= 1'b0;\n"
        f"      {hh_n} <= 8'h12;\n"
        f"      {mm_n} <= 8'h00;\n"
        f"      {ss_n} <= 8'h00;\n"
        f"    end else if ({ena}) begin\n"
        f"      // pm toggles at 11:59:59 -> 12:00:00\n"
        f"      if ({hh_n} == 8'h11 && {mm_n} == 8'h59 && {ss_n} == 8'h59)\n"
        f"        {pm_n} <= ~{pm_n};\n"
        f"      // hours: 12 -> 01 ; else +1 (BCD) on minute+second rollover\n"
        f"      if ({mm_n} == 8'h59 && {ss_n} == 8'h59) begin\n"
        f"        if ({hh_n} == 8'h12)\n"
        f"          {hh_n} <= 8'h01;\n"
        f"        else if ({hh_n}[3:0] == 4'h9)\n"
        f"          {hh_n} <= {hh_n} + 8'h07;   // x9 -> (x+1)0 in BCD\n"
        f"        else\n"
        f"          {hh_n} <= {hh_n} + 8'h01;\n"
        f"      end\n"
        f"      // minutes: 00..59 BCD\n"
        f"      if ({ss_n} == 8'h59) begin\n"
        f"        if ({mm_n} == 8'h59)\n"
        f"          {mm_n} <= 8'h00;\n"
        f"        else if ({mm_n}[3:0] == 4'h9)\n"
        f"          {mm_n} <= {mm_n} + 8'h07;\n"
        f"        else\n"
        f"          {mm_n} <= {mm_n} + 8'h01;\n"
        f"      end\n"
        f"      // seconds: 00..59 BCD\n"
        f"      if ({ss_n} == 8'h59)\n"
        f"        {ss_n} <= 8'h00;\n"
        f"      else if ({ss_n}[3:0] == 4'h9)\n"
        f"        {ss_n} <= {ss_n} + 8'h07;\n"
        f"      else\n"
        f"        {ss_n} <= {ss_n} + 8'h01;\n"
        f"    end\n"
        f"  end\n"
    )
    return _emit(top, ports, body)


# --------------------------------------------------------------------------- #
# (e) shift-OR-(decrement/rollback-load) dual-function register
# --------------------------------------------------------------------------- #
def _try_shift_dual(prompt, ins, outs, top):
    low = prompt.lower()
    if "shift" not in low:
        return None
    if len(outs) != 1:
        return None
    q_name, q_w = outs[0]
    if q_w < 2:
        return None
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    if clk is None:
        return None

    if re.search(r"down[- ]?count", low) and re.search(r"shift[_ ]?ena|shift\s+enable",
                                                       low):
        shift_en = next((n for n in in_names
                         if re.search(r"shift", n, re.I)), None)
        count_en = next((n for n in in_names
                         if re.search(r"count", n, re.I)), None)
        data = next((n for n in in_names
                     if re.search(r"\bdata\b", n, re.I)), None)
        if shift_en and count_en and data:
            dw = dict(ins).get(data)
            if dw == 1:
                # shift direction must be stated (MSB-first => shift left, new bit
                # into LSB position appended at right).
                if re.search(r"most[- ]significant[- ]bit\s+first|msb[- ]?first|"
                             r"shifted in most-significant", low):
                    # priority: "doesn't matter which case gets higher priority"
                    # is explicitly stated -> shift first is a SAFE deterministic
                    # choice the prompt sanctions.
                    if re.search(r"does\s*n.?t\s+matter|doesn't matter", low):
                        # no other unexplained inputs.
                        extra = [n for n in in_names
                                 if n not in (clk, shift_en, count_en, data)]
                        if not extra:
                            ports = [f"input {clk}", f"input {shift_en}",
                                     f"input {count_en}", f"input {data}",
                                     _decl("output", q_name, q_w, reg=True)]
                            body = (
                                f"  always @(posedge {clk}) begin\n"
                                f"    if ({shift_en})\n"
                                f"      {q_name} <= {{{q_name}[{q_w-2}:0], "
                                f"{data}}};\n"
                                f"    else if ({count_en})\n"
                                f"      {q_name} <= {q_name} - 1'b1;\n"
                                f"  end\n"
                            )
                            return _emit(top, ports, body)

    if re.search(r"history\s+(?:shift\s+)?register|history\s+register|"
                 r"global history", low) and re.search(r"shift\s+in", low):
        pv = next((n for n in in_names
                   if re.search(r"predict.*valid", n, re.I)), None)
        pt = next((n for n in in_names
                   if re.search(r"predict.*taken", n, re.I)), None)
        mis = next((n for n in in_names
                    if re.search(r"(?:train.*)?mispredict", n, re.I)), None)
        tt = next((n for n in in_names
                   if re.search(r"train.*taken", n, re.I)), None)
        th = next(((n, w) for (n, w) in ins
                   if re.search(r"train.*history", n, re.I)), None)
        rst = next((n for n in in_names
                    if re.search(r"areset|reset", n, re.I)), None)
        if all(x is not None for x in (pv, pt, mis, tt, th, rst)):
            th_n, th_w = th
            # the history bus and train_history must be the same width; new bit
            # enters from the LSB so {old, taken} keeps width by dropping the MSB.
            if th_w == q_w:
                # async positive-edge reset to zero must be stated; mispredict
                # precedence must be stated.
                from _specrtl_common import reset_traits
                if reset_traits(prompt, rst, default_async=rst.lower() == "areset",
                                default_high=True, edge_level=True) == (True, True) and \
                   re.search(r"shift in[^.]*lsb|lsb side|from the lsb", low) and \
                   re.search(r"mispredict\w*\s+takes?\s+precedence|"
                             r"misprediction takes precedence", low) and \
                   re.search(r"reset\w*[^.]{0,80}(?:to\s+)?(?:zero|0\b)", low):
                    # 1-bit serial / control bits.
                    iw = dict(ins)
                    if iw.get(pt) == 1 and iw.get(tt) == 1 and \
                       iw.get(pv) == 1 and iw.get(mis) == 1:
                        extra = [n for n in in_names
                                 if n not in (clk, pv, pt, mis, tt, th_n, rst)]
                        if not extra:
                            ports = [f"input {clk}",
                                     f"input {rst}",
                                     f"input {pv}",
                                     f"input {pt}",
                                     f"input {mis}",
                                     f"input {tt}",
                                     _decl("input", th_n, th_w),
                                     _decl("output", q_name, q_w, reg=True)]
                            body = (
                                f"  always @(posedge {clk}, posedge {rst}) "
                                f"begin\n"
                                f"    if ({rst})\n"
                                f"      {q_name} <= 0;\n"
                                f"    else if ({mis})\n"
                                f"      {q_name} <= {{{th_n}[{q_w-2}:0], "
                                f"{tt}}};\n"
                                f"    else if ({pv})\n"
                                f"      {q_name} <= {{{q_name}[{q_w-2}:0], "
                                f"{pt}}};\n"
                                f"  end\n"
                            )
                            return _emit(top, ports, body)
    return None


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
def synth(prompt_text: str, top: str = "TopModule"):
    """Emit RTL for a multi-digit BCD counter / saturating counter / down-counter
    timer / 12-hour BCD clock / shift-or-decrement dual register, or None (SKIP)
    on ANY ambiguity. chip-agnostic; keys on STATED structure only."""
    if not isinstance(prompt_text, str) or not prompt_text.strip():
        return None
    try:
        ins, outs = _parse_ports(prompt_text)
    except Exception:
        ins, outs = [], []

    if outs:
        for fn in (_try_clock, _try_bcd_counter, _try_saturating, _try_timer,
                   _try_shift_dual):
            try:
                rtl = fn(prompt_text, ins, outs, top)
            except Exception:
                rtl = None
            if rtl is not None:
                return rtl

    return _dia_synth(prompt_text, top)


def _dia_ports(prompt):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import prose_port_block_read as _bridge
    import port_parser
    return port_parser.parse_ports(_bridge.bridge_prompt(prompt))


def _dia_int_words(tok):
    return {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10}.get(tok.lower())


def _dia_prose_width(prompt, name):
    """Read a port's width from its prose port line's explicit `name [hi:lo]:`
    range. The bridge conservatively DROPS a port whose description carries two
    contradictory width tokens (e.g. a declaration such as `out [7:0]: 8-bit ... Only one
    bit ...` — '8-bit' vs 'one bit'); the explicit range is authoritative, so the
    builder recovers the width here without touching the bridge. None if no range."""
    m = re.search(rf"^\s*{re.escape(name)}\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*[:：]",
                  prompt, re.M)
    if not m:
        return None
    hi, lo = int(m.group(1)), int(m.group(2))
    return abs(hi - lo) + 1


# --- (1) Johnson counter (torsional/twisted ring) -------------------------- #
def _dia_johnson(prompt, ins, outs, top):
    low = prompt.lower()
    if not re.search(r"johnson\s+counter|torsional\s+ring|twisted\s+ring", low):
        return None
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    rst = _find(in_names, in_low, "rst_n", "reset", "rst", "resetn")
    if clk is None or rst is None or len(outs) != 1:
        return None
    q_name, q_w = outs[0]
    if q_w < 2:
        return None
    # width must be STATED and match the parsed bus.
    mw = re.search(r"(\d+)\s*-?\s*bit", low)
    if not mw or int(mw.group(1)) != q_w:
        return None
    # active-low reset (rst_n / "active-low") -> async negedge reset to 0; the
    # Johnson next state is FULLY pinned by the prose's Q[0] rule (no guess):
    #   Q[0]==0 -> shift right, append 1 at MSB; Q[0]==1 -> append 0 at MSB.
    from _specrtl_common import reset_traits
    asynchronous, high = reset_traits(
        prompt, rst, default_async=True, default_high=not rst.lower().endswith(("_n", "resetn")))
    if asynchronous is not True or high is not False:
        return None
    if not re.search(r"least\s+significant\s+bit|q\[0\]", low):
        return None
    rst_edge = f"negedge {rst}"
    rst_test = f"!{rst}"
    body = (
        f"  always @(posedge {clk} or {rst_edge}) begin\n"
        f"    if ({rst_test})\n"
        f"      {q_name} <= 0;\n"
        f"    else if (!{q_name}[0])\n"
        f"      {q_name} <= {{1'b1, {q_name}[{q_w-1}:1]}};\n"
        f"    else\n"
        f"      {q_name} <= {{1'b0, {q_name}[{q_w-1}:1]}};\n"
        f"  end\n"
    )
    ports = [f"input {clk}", f"input {rst}", _decl("output", q_name, q_w, reg=True)]
    return _emit(top, ports, body)


# --- (2) ring counter (one-hot, single set bit cycles) --------------------- #
def _dia_ring(prompt, ins, outs, top):
    low = prompt.lower()
    if not re.search(r"\bring\s+counter\b", low):
        return None
    if re.search(r"johnson|torsional|twisted", low):
        return None  # the Johnson sibling owns that shape
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    rst = _find(in_names, in_low, "reset", "rst", "rst_n", "resetn")
    if clk is None or rst is None:
        return None
    if len(outs) == 1:
        q_name, q_w = outs[0]
    else:
        # the bridge may have dropped the one-hot output ("8-bit ... Only one bit")
        # — recover the single state output from its explicit prose range.
        mo = re.search(r"^\s*([A-Za-z_]\w*)\s*\[\s*\d+\s*:\s*\d+\s*\]\s*[:：]"
                       r"[^.\n]*\b(?:output|state)\b", prompt, re.M | re.I)
        if not mo:
            return None
        q_name = mo.group(1)
        q_w = _dia_prose_width(prompt, q_name)
        if q_w is None or any(n == q_name for n, _ in ins):
            return None
    if q_w < 2:
        return None
    mw = re.search(r"(\d+)\s*-?\s*bit", low)
    if not mw or int(mw.group(1)) != q_w:
        return None
    # init/reset value must be STATED one-hot (LSB set): out = ...0001.
    if not re.search(r"0+_?0*1\b|least\s+significant\s+bit.*set\s+to\s+1|lsb.*set",
                     low):
        return None
    # direction: "shifts to the next bit ... wraps ... to the LSB" -> rotate left.
    if not re.search(r"shifts?\s+to\s+the\s+next|cycles?\s+through", low):
        return None
    # reset is stated active-high (reset is high) -> async posedge.
    from _specrtl_common import reset_traits
    if reset_traits(prompt, rst, default_async=True) != (True, True):
        return None
    body = (
        f"  always @(posedge {clk} or posedge {rst}) begin\n"
        f"    if ({rst})\n"
        f"      {q_name} <= {{{{{q_w-1}{{1'b0}}}}, 1'b1}};\n"
        f"    else\n"
        f"      {q_name} <= {{{q_name}[{q_w-2}:0], {q_name}[{q_w-1}]}};\n"
        f"  end\n"
    )
    ports = [f"input {clk}", f"input {rst}", _decl("output", q_name, q_w, reg=True)]
    return _emit(top, ports, body)


# --- (3) modulo-N up counter with a stated valid/enable -------------------- #
def _dia_modulo(prompt, ins, outs, top):
    low = prompt.lower()
    if "counter" not in low:
        return None
    if re.search(r"johnson|ring\s+counter|saturat|timer|down[- ]?counter|"
                 r"12-hour|shift", low):
        return None
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    rst = _find(in_names, in_low, "rst_n", "reset", "rst", "resetn")
    if clk is None or rst is None or len(outs) != 1:
        return None
    q_name, q_w = outs[0]
    if q_w < 1:
        return None
    # modulus/top value must be STATED: "counting from 0 to 11" / "to 4'd11".
    m = re.search(r"\bto\s+\d+\s*'?\s*[bdh]?\s*(\d+)\b", low) or \
        re.search(r"count\w*\s+(?:from\s+\d+\s+)?to\s+(\d+)\b", low) or \
        re.search(r"maximum\s+count\s+value[^.]{0,40}?(\d+)", low)
    if not m:
        return None
    top_val = int(m.group(1))
    if top_val < 1 or (1 << q_w) <= top_val:
        return None
    # the enable/valid gate must be STATED (count pauses when it is 0).
    gate = _find(in_names, in_low, "valid_count", "valid", "ena", "enable", "en")
    if gate is None:
        return None
    if not re.search(r"pause\w*|stop\w*|remains?\s+unchanged|valid", low):
        return None
    # no OTHER unexplained control input.
    extra = [n for n in in_names if n not in (clk, rst, gate)]
    if extra:
        return None
    from _specrtl_common import reset_traits
    asynchronous, high = reset_traits(
        prompt, rst, default_async=True, default_high=not rst.lower().endswith(("_n", "resetn")))
    if asynchronous is not True or high is None:
        return None
    active_low = not high
    rst_edge = f"negedge {rst}" if active_low else f"posedge {rst}"
    rst_test = f"!{rst}" if active_low else rst
    body = (
        f"  always @(posedge {clk} or {rst_edge}) begin\n"
        f"    if ({rst_test})\n"
        f"      {q_name} <= 0;\n"
        f"    else if ({gate}) begin\n"
        f"      if ({q_name} == {top_val})\n"
        f"        {q_name} <= 0;\n"
        f"      else\n"
        f"        {q_name} <= {q_name} + 1;\n"
        f"    end\n"
        f"  end\n"
    )
    ports = [f"input {clk}", f"input {rst}", f"input {gate}",
             _decl("output", q_name, q_w, reg=True)]
    return _emit(top, ports, body)


# --- (4) up/down counter (direction bit, wrap) ----------------------------- #
def _dia_up_down(prompt, ins, outs, top):
    low = prompt.lower()
    if not re.search(r"up[\s/_-]*down\s+counter|up/down\s+counter", low) \
            and not (re.search(r"increment\w*\s+or\s+decrement", low)
                     and "counter" in low):
        return None
    if re.search(r"saturat|johnson|ring\s+counter", low):
        return None
    in_names = [n for n, _ in ins]
    in_low = [n.lower() for n in in_names]
    clk = _find(in_names, in_low, "clk", "clock")
    rst = _find(in_names, in_low, "reset", "rst", "rst_n", "resetn")
    if clk is None or rst is None or len(outs) != 1:
        return None
    q_name, q_w = outs[0]
    if q_w < 2:
        return None
    mw = re.search(r"(\d+)\s*-?\s*bit", low)
    if not mw or int(mw.group(1)) != q_w:
        return None
    # direction control: STATED as "if X = 1 ... increments; if X = 0 ... decrements".
    dirn = _find(in_names, in_low, "up_down", "updown", "dir", "direction")
    if dirn is None:
        return None
    if not re.search(rf"{re.escape(dirn.lower())}\s*=\s*1[^.]{{0,40}}?increment",
                     low) and not re.search(
                         r"if\s+up_down\s*=\s*1[^.]{0,40}?increment", low):
        return None
    extra = [n for n in in_names if n not in (clk, rst, dirn)]
    if extra:
        return None
    from _specrtl_common import reset_traits
    synchronous = bool(re.search(
        r"\bsynchronous\s+process|triggered\s+by\s+the\s+rising\s+edge", low))
    asynchronous, high = reset_traits(prompt, rst, default_async=not synchronous,
                                      default_high=not rst.lower().endswith(("_n", "resetn")))
    if high is None or asynchronous is None:
        return None
    active_low = not high
    rst_test = rst if high else f"!{rst}"
    sensitivity = (f"posedge {clk}" if not asynchronous else
                   f"posedge {clk} or "
                   f"{'negedge' if active_low else 'posedge'} {rst}")
    body = (
        f"  always @({sensitivity}) begin\n"
        f"    if ({rst_test})\n"
        f"      {q_name} <= 0;\n"
        f"    else if ({dirn})\n"
        f"      {q_name} <= {q_name} + 1;\n"
        f"    else\n"
        f"      {q_name} <= {q_name} - 1;\n"
        f"  end\n"
    )
    ports = [f"input {clk}", f"input {rst}", f"input {dirn}",
             _decl("output", q_name, q_w, reg=True)]
    return _emit(top, ports, body)


# --- (5) frequency dividers ------------------------------------------------- #
def _declared_counter_width(prompt: str) -> int | None:
    """Return a counter width the specification states explicitly."""
    text = prompt or ""
    patterns = (
        r"\b(?:with\s+the\s+|uses?\s+(?:a\s+)?)?(\d+)\s*[- ]\s*bit\s+counter\b",
        r"\bcounter\b[^.\n]{0,48}?\b(?:is|width(?:\s+is)?|of)\s+(\d+)\s*bits?\b",
    )
    for pattern in patterns:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            width = int(m.group(1))
            if 1 <= width <= 4096:
                return width
    return None


def _dia_freq_div(prompt, ins, outs, top):
    from canonical_primitive_synth import _odd_clock_contract, emit_rtl
    return emit_rtl("odd_clock_divider", prompt) if _odd_clock_contract(prompt) else None


_DIA_BUILDERS = (_dia_johnson, _dia_ring, _dia_modulo, _dia_up_down, _dia_freq_div)


def _dia_synth(prompt_text, top):
    try:
        ins, outs = _dia_ports(prompt_text)
    except Exception:
        return None
    if not ins:
        return None
    for fn in _DIA_BUILDERS:
        try:
            rtl = fn(prompt_text, ins, outs, top)
        except Exception:
            rtl = None
        if rtl is not None:
            return rtl
    return None


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not a determinate advanced-counter prompt", file=sys.stderr)
        sys.exit(1)
    print(rtl)
