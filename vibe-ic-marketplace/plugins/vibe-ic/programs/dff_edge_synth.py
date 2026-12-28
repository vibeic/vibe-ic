#!/usr/bin/env python3
"""Emit input-specified clocked register structures, or return None."""
from __future__ import annotations

import os
import re
import sys
from typing import List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _parse_ports(prompt: str) -> Tuple[List, List]:
    import port_parser   # bullet form OR Verilog module header (v2/human twins)
    return port_parser.parse_ports(prompt)


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _decl(width: int) -> str:
    return f"[{width-1}:0] " if width > 1 else ""


def _zero(width: int) -> str:
    return f"{width}'b0" if width > 1 else "1'b0"


def _find(ins, *names):
    """First input port whose lowercase name is in `names`."""
    low = {n.lower(): (n, w) for n, w in ins}
    for nm in names:
        if nm in low:
            return low[nm]
    return None


# --------------------------------------------------------------------------- #
# reset detection — returns (rst_name, active_high:bool, is_async:bool,
#                            reset_value_int_or_None) or None when no reset.
# Returns the SENTINEL "AMBIG" (a str) when a reset is mentioned but its
# polarity / sync-ness / value cannot be pinned down -> caller SKIPs.
# --------------------------------------------------------------------------- #
_AMBIG = "AMBIG"


def _detect_reset(prompt: str, ins) -> object:
    # candidate reset ports, by name convention
    cand = None
    for n, w in ins:
        ln = n.lower()
        if w != 1:
            continue
        if ln in ("reset", "rst", "areset", "ar", "resetn", "rst_n", "reset_n",
                  "arst", "arstn", "nreset", "sync_reset", "async_reset"):
            cand = (n, w)
            break
    if cand is None:
        if re.search(r"\breset\b", prompt, re.I):
            singles = [(n, w) for n, w in ins
                       if w == 1 and n.lower() in ("r", "rst", "rn", "n")]
            if len(singles) == 1:
                cand = singles[0]
    if cand is None:
        if re.search(r"\breset\b", prompt, re.I) and not re.search(
                r"\bno\s+reset\b|without\s+(a\s+)?reset|there\s+is\s+no\s+reset",
                prompt, re.I):
            # reset described but un-portable -> ambiguous
            # EXCEPT "active-?low reset" etc would have matched a resetn port;
            # a stray "reset" in prose with no port is a real ambiguity.
            return _AMBIG
        return None

    rst, _ = cand
    low = prompt.lower()

    from _specrtl_common import reset_traits
    is_async, active_high = reset_traits(prompt, rst)
    if active_high is None or is_async is None:
        return _AMBIG

    # ---- reset value ------------------------------------------------------- #
    rval: Optional[int] = 0
    # "reset to 0" / "reset output to zero" / "set the output to zero" => 0
    # "reset to 0x34" / "reset to 8'h34" => 0x34
    mhex = re.search(r"reset(?:\s+\w+){0,3}?\s+to\s+0x([0-9a-fA-F]+)", prompt)
    # a Verilog-sized hex literal `N'h..`; allow intervening words ("a reset THAT
    # RESETS to 12'h5a") so the indirect phrasing is read as hex, not as decimal N.
    mhex2 = re.search(r"reset(?:\s+\w+){0,3}?\s+to\s+(\d+)'\s*[hH]([0-9a-fA-F]+)", prompt)
    # plain decimal value — but NEVER the WIDTH PREFIX of a sized literal `N'h..`
    # (the negative lookahead stops `12'h5a` being misread as decimal 12).
    mdec = re.search(r"reset(?:\s+\w+){0,3}?\s+to\s+(\d+)\b(?!\s*'\s*[hbdHBD])", prompt)
    if mhex:
        rval = int(mhex.group(1), 16)
    elif mhex2:
        rval = int(mhex2.group(2), 16)
    elif re.search(r"reset(?:\s+\w+){0,3}?\s+to\s+(zero|0)\b", prompt, re.I) or \
            re.search(r"setting\s+the\s+output\s+to\s+zero", low) or \
            re.search(r"output\s+should\s+be\s+reset\s+to\s+0\b", low):
        rval = 0
    elif mdec:
        rval = int(mdec.group(1))
    else:
        return _AMBIG

    return (rst, active_high, is_async, rval)


# --------------------------------------------------------------------------- #
# clock edge polarity
# --------------------------------------------------------------------------- #
def _clock_edge(prompt: str) -> Optional[str]:
    low = prompt.lower()
    pos = bool(re.search(r"positive\s+edge|posedge|positive[\s-]*edge[\s-]*trigger", low))
    neg = bool(re.search(r"negative\s+edge|negedge|negative[\s-]*edge[\s-]*trigger", low))
    if pos and neg:
        return None     # contradictory / dual — handled elsewhere or SKIP
    if pos:
        return "posedge"
    if neg:
        return "negedge"
    return None         # unstated -> SKIP (caller decides)


# Source-stated four-state startup for a named output. The closed clause
# accepts an affirmative temporal observation, not a bare waveform X (which
# can mean don't-care), permission, hypothetical text, or a different signal.
_UNKNOWN_VALUE = r"(?i:unknown|x)"
_UNKNOWN_VERB = r"(?i:must\s+(?:be|remain)|shall\s+(?:be|remain)|is|remains)"
_FIRST_EDGE = (r"(?i:(?:the\s+)?first\s+(?:(?:rising|positive|falling|negative)\s+"
               r"(?:clock\s+)?edge|posedge|negedge|clock\s+edge))"
               r"(?:\s+(?:(?i:of)\s+)?(?P<clock>[A-Za-z_]\w*))?")
_TEMPORAL_START = r"(?i:before|until|prior\s+to|at|upon|during)"
# Explicit startup-state language, including verbal power-on/start/begin, is
# source authority even when it does not identify a provable first trigger.
_STARTUP_CONTEXT = (r"(?i:initial(?:ly|ization)?|startup|start(?:s|ing)?|"
                    r"begin(?:s|ning)?|power(?:s|ing)?[ -]?(?:on|up)|"
                    r"time\s+(?:zero|0))")
_SOURCE_SENTENCE = re.compile(r"(?:^|(?<=[.!?;])\s*|(?<=\n))([^.!?;\n]+)[.!?;]?(?=\s|$)")


def declared_unknown_startup(prompt: str) -> dict:
    """Return exact named-output clauses; unsupported forms remain for authoring."""
    _, outs = _parse_ports(prompt)
    result = {}
    for name, _width in outs:
        signal = r"(?i:(?:the\s+)?(?:output(?:\s+signal)?|register)\s+)?`?" + re.escape(name) + r"`?"
        affirmative = signal + r"\s+" + _UNKNOWN_VERB + r"\s+" + _UNKNOWN_VALUE
        patterns = [
            affirmative + r"\s+(?i:before|until|prior\s+to)\s+" + _FIRST_EDGE,
            r"(?i:before|until|prior\s+to)\s+" + _FIRST_EDGE + r"\s*,\s*" + affirmative,
        ]
        # An affirmative named temporal unknown may use an unsupported trigger
        # expression. It cannot authorize a zero default: retain that clause
        # as unresolved, with no invented clock/edge.
        possible = [
            affirmative + r"\s+" + _TEMPORAL_START + r"\b.*",
            _TEMPORAL_START + r"\b[^,]+,\s*" + affirmative + r"(?:\s+.*)?",
            affirmative + r"\s+(?i:on)\s+" + _STARTUP_CONTEXT + r"\b.*",
            signal + r"\s+" + _UNKNOWN_VERB + r"\s+" + _STARTUP_CONTEXT + r"\s+" + _UNKNOWN_VALUE + r"\b.*",
            _STARTUP_CONTEXT + r"\s*,?\s+" + affirmative + r"(?:\s+.*)?",
            signal + r"\s+(?i:(?:(?:must|shall)\s+)?(?:starts?|begins?|powers?\s+(?:on|up)))"
                     r"\s+(?i:as\s+)?" + _UNKNOWN_VALUE + r"\b.*",
        ]
        found = []
        for match in _SOURCE_SENTENCE.finditer(prompt):
            if match.group(0).rstrip().endswith("?"):
                continue  # question is not an affirmative source declaration
            clause = match.group(1).strip()
            for pattern in patterns:
                parsed = re.fullmatch(pattern, clause)
                if parsed:
                    found.append((clause, parsed.group("clock")))
                    break
            else:
                if any(re.fullmatch(pattern, clause) for pattern in possible):
                    found.append((clause, "<unresolved-trigger>"))
        if found:
            result[name] = found
    return result


def verified_unknown_startup(prompt: str, top: str, rtl: str, declarations: dict) -> dict:
    """Bind only the plain DFF emitter's single actual owned output and trigger.

    Other producers, extra state/output, async reset or ambiguous claims use
    the existing author fallback, not a guessed exception to the default.
    """
    ins, outs = _parse_ports(prompt)
    if len(outs) != 1 or len(declarations) != 1:
        return {}
    name, width = outs[0]
    if name not in declarations:
        return {}
    clk = _find(ins, "clk", "clock")
    if not clk or clk[1] != 1:
        return {}
    clk = clk[0]
    edge = _clock_edge(prompt)
    reset = _detect_reset(prompt, ins)
    if edge is None or reset == _AMBIG or (isinstance(reset, tuple) and reset[2]):
        return {}
    reset_name = reset[0] if isinstance(reset, tuple) else None
    other = [(n, w) for n,w in ins if n not in (clk,reset_name)]
    if len(other) != 1 or other[0][1] != width:
        return {}
    # Exact current emitter shape proves no extra state, initializer or driver.
    expected = _synth_dff(prompt, top, ins, outs, clk)
    if not expected or rtl != expected:
        return {}
    if reset is None:
        direct = _emit_header(top, ins, outs) + "\n" + (
            f"  always @({edge} {clk})\n    {name} <= {other[0][0]};\n") + "\nendmodule\n"
        if rtl != direct:
            return {}
    for clause, specified_clock in declarations[name]:
        if specified_clock is not None and specified_clock != clk:
            return {}
        positive = bool(re.search(r"\brising\b|\bpositive\b|\bposedge\b", clause, re.I))
        negative = bool(re.search(r"\bfalling\b|\bnegative\b|\bnegedge\b", clause, re.I))
        if (positive and edge != "posedge") or (negative and edge != "negedge"):
            return {}
    if unknown_startup_conflict(prompt, name, {clause for clause,_ in declarations[name]}):
        return {}
    return {name: {"register": name, "value": "unknown", "mechanism": "no_initial_assignment",
                   "source": declarations[name][0][0], "clock": clk, "edge": edge}}


def unknown_startup_conflict(prompt, name, accepted):
    """Shared existing startup refusal plus competing temporal source clauses.

    Only exact approved clauses may be excluded; no semantic rewriting of
    unrecognized declarations or inferred ownership.
    """
    for match in _SOURCE_SENTENCE.finditer(prompt):
        clause = match.group(1).strip()
        if clause in accepted:
            continue
        if re.search(r"\binitial\w*|\bstart(?:up|s)?\b|\bpower[ -]?up|\bt\s*=\s*0", clause, re.I):
            return True
        if (re.search(r"(?<![A-Za-z0-9_$])" + re.escape(name) + r"(?![A-Za-z0-9_$])", clause)
                and (re.search(r"\b(?:before|until|prior\s+to|upon|whenever|when|while|during|always|"
                               r"as\s+long\s+as)\b", clause, re.I)
                     or re.search(r"\b" + _STARTUP_CONTEXT + r"\b", clause))):
            return True
    return False


# --------------------------------------------------------------------------- #
# module emit
# --------------------------------------------------------------------------- #
def _emit_header(top, ins, outs, out_is_reg=True, out_kind="reg") -> str:
    decls = []
    for n, w in ins:
        decls.append(f"  input {_decl(w)}{n}")
    for n, w in outs:
        kw = f"output {out_kind} " if out_is_reg else "output "
        decls.append(f"  {kw}{_decl(w)}{n}")
    return f"module {top} (\n" + ",\n".join(decls) + "\n);\n"


# --------------------------------------------------------------------------- #
# the synthesizer
# --------------------------------------------------------------------------- #
def synth(prompt_text: str, top: str = "TopModule") -> Optional[str]:
    if not prompt_text or not prompt_text.strip():
        return None
    low = prompt_text.lower()
    ins, outs = _parse_ports(prompt_text)
    if not ins or not outs:
        return None

    # Single clock input mandatory for this clocked family.
    clk_info = _find(ins, "clk", "clock")
    if clk_info is None:
        return None
    clk = clk_info[0]

    # ----- HARD scope gate: reject anything that is NOT a simple register ----- #
    # These keywords betray a DIFFERENT artifact (FSM, counter, shift, lfsr,
    # arithmetic, memory, mux-tree, etc). Conservative SKIP — §4.05.
    _OUT_OF_SCOPE = (
        r"\bcounter\b", r"\bcount\b", r"\bshift\s+register\b", r"\bbarrel\b",
        r"\brotat", r"\blfsr\b", r"\bstate\s+machine\b", r"\bfsm\b",
        r"\bnext[\s-]*state\b", r"\bone[\s-]*hot\b", r"\bmoore\b", r"\bmealy\b",
        r"\bk-?map\b", r"\bkarnaugh\b", r"\btruth\s+table\b", r"\bmultiplex",
        r"\bmux\b", r"\badder\b", r"\bsubtract", r"\bmultipl(y|ier)\b",
        r"\bdivider\b", r"\bmemory\b", r"\bregister\s+file\b", r"\bram\b",
        r"\bcellular\b", r"\brule\s*\d", r"\barithmetic\b", r"\bbcd\b",
        r"\bgray\b", r"\bjohnson\b", r"\bring\s+counter\b", r"\btimer\b",
        r"\bclock\s+divider\b", r"\bpriority\s+encoder\b", r"\bdecoder\b",
    )
    for pat in _OUT_OF_SCOPE:
        if re.search(pat, low):
            return None

    if re.search(r"dual[\s-]*edge", low):
        din = _find(ins, "d")
        if (clk_info[1] != 1 or len(ins) != 2 or len(outs) != 1
                or din is None or din[1] != outs[0][1]
                or not re.search(r"flip[\s-]*flop", low)
                or not re.search(r"both\s+edges?\s+of\s+the\s+clock", low)
                or not re.search(r"\bno\s+reset\b", low)
                or _detect_reset(prompt_text, ins) is not None):
            return None
        d, width = din
        q = outs[0][0]
        used = {name for name, _ in ins + outs}
        samples = []
        for name in ("sample_pos", "sample_neg"):
            while name in used:
                name += "_"
            used.add(name)
            samples.append(name)
        pos, neg = samples
        body = (f"  reg {_decl(width)}{pos};\n"
                f"  reg {_decl(width)}{neg};\n\n"
                f"  always @(posedge {clk})\n    {pos} <= {d};\n\n"
                f"  always @(negedge {clk})\n    {neg} <= {d};\n\n"
                f"  always @(*)\n    {q} = {clk} ? {pos} : {neg};\n")
        return _emit_header(top, ins, outs) + "\n" + body + "\nendmodule\n"

    # =========================================================================
    # 2) EDGE DETECT / EDGE CAPTURE
    #    "detect"/"capture" of a 0->1 / 1->0 / any transition across cycles
    # =========================================================================
    is_capture = bool(re.search(r"\bcapture\b", low))
    is_detect = bool(re.search(r"\bdetect\b|edge\s+detection|transition", low))
    if is_capture or is_detect or re.search(r"\bpulse\s+\w+\s+on\b", low):
        return _synth_edge(prompt_text, top, ins, outs, clk, is_capture)

    # =========================================================================
    # =========================================================================
    if re.search(r"flip[\s-]*flop|\bdff\b|d\s+flop|register", low):
        return _synth_dff(prompt_text, top, ins, outs, clk)

    return None


# --------------------------------------------------------------------------- #
# edge detect / capture synthesizer
# --------------------------------------------------------------------------- #
def _synth_edge(prompt_text, top, ins, outs, clk, is_capture) -> Optional[str]:
    low = prompt_text.lower()
    # exactly one data input vector + one output vector of equal width
    data = [(n, w) for n, w in ins if n != clk and
            n.lower() not in ("reset", "rst", "resetn", "rst_n", "reset_n")]
    if len(data) != 1 or len(outs) != 1:
        return None
    din, dw = data[0]
    oname, ow = outs[0]
    if dw != ow or dict(ins)[clk] != 1 or len(ins) != 2 + int(is_capture):
        return None

    from parametric_spec_extractor import _CLOCK, _DETECT, _CHANGE, extract_edge_detector
    from _prose_polarity import is_denied

    # A positive phrase inside a condition or a longer instruction is not
    # proof. Consume whole sampling statements and plain port declarations.
    sample = re.compile(
        rf"(?:^|(?<=[.;]))\s*(?:(?:assume\s+)?(?:all\s+)?sequential\s+logic\s+is\s+)?"
        rf"(?:(?:sample(?:d)?|triggered)\s+)?(?:on|by)\s+(?:the\s+)?"
        rf"(?:(?:positive|rising)\s+edge\s+of\s+(?:the\s+)?|posedge\s+)"
        rf"(?:clock|(?-i:{re.escape(clk)}))\b(?=\s*(?:[.;]|$))", re.I)
    port = r"(?:input|output)\s+(?:(?:reg|wire|logic)\s+)?(?:\[\s*\d+\s*:\s*\d+\s*\]\s*)?\w+"
    prose = re.sub(rf"\bmodule\s+\w+\s*\(\s*{port}(?:\s*,\s*{port})*\s*\)\s*;\s*(?:endmodule\b)?",
                   "", prompt_text)
    prose = re.sub(r"(?im)^[ \t]*-[ \t]*(?:input|output)\s+\w+(?:[ \t]*\(\d+ bits?\))?[ \t]*$", "", prose)
    rest, stated = sample.subn("", prose)
    if _CLOCK.search(din) or re.search(r"\b(?:two|multiple|both|dual|2)\s+clocks?\b", low):
        return None
    edge = "posedge"
    detected = _DETECT.search(prompt_text)
    if detected and detected["signal"]:
        event = extract_edge_detector(prompt_text)
        if is_capture or not event or detected["signal"] != din or dw != 1:
            return None
        action = rf"\s+and\s+pulse\s+`?(?-i:{re.escape(oname)})`?"
        if re.match(rf"pulse\s+(?-i:{re.escape(oname)})\s+on\b", detected[0], re.I):
            action = ""
        duration = r"\s+for\s+(?:one|1)\s+(?:clock\s+)?cycle\b"
        pulse = re.compile(action + duration, re.I).match(prompt_text, detected.end())
        if not pulse:
            return None
        # Keep the existing author fallback for additional behavior or clocks.
        rest = rest.replace(prompt_text[detected.start():pulse.end()], "", 1)
        if rest.strip(" \t\r\n.,;"):
            return None
        kind = {"rising": "pos", "falling": "neg", "any": "any"}[event["edge"]]
    else:
        # Vector descriptions compare corresponding input bits across cycles.
        # A transition of a clock or a different signal cannot authorize them.
        if any(is_denied(line, ignore_bracketed=False) for line in re.split(r"[.;]", low)
               if re.search(r"\b(?:detect|capture|changes?|transitions?|triggered|edge)\b", line)):
            return None
        # Directional comparisons describe the data, not another clock.
        rest = re.sub(r"\b(?:positive|negative|rising|falling)\s+edge\s+detection\b|"
                      r"\bdetect\s+any\s+edge\b(?!\s+(?:of|on))", "", rest, flags=re.I)
        if re.search(r"\b(?:edges?|posedge|negedge|rises?|falls?|rising|falling)\b", rest, re.I):
            return None
        output = rf"\b(?:output(?:\s+bit)?(?:\s+of\s+{re.escape(oname.lower())})?|{re.escape(oname.lower())})\b"
        behavior = (r"\s+(?:will|must|shall)\s+remain\s+1\s+until\b" if is_capture else
                    r"\s+(?:(?:should|must|shall)\s+be|is)\s+set(?:\s+to\s+1)?\s+"
                    r"(?:the\s+(?:clock\s+)?cycle\s+after|for\s+(?:one|1)\s+cycle)\b")
        rest, outputs = re.subn(output + behavior, "", rest, flags=re.I)
        if outputs != 1:
            return None
        any_change = (r"\binput(?:\s+(?:signal|bit))?\s+changes?\s+from\s+one\s+"
                      r"clock\s+cycle\s+to\s+the\s+next\b")
        changes = list(_CHANGE.finditer(rest))
        if changes:
            if len(changes) != 1:
                return None
            change = changes[0]
            if (change["signal"] != din and change["signal"].lower() != "input"
                    and not (change["signal"].lower() in ("signal", "bit")
                             and change["input_role"])):
                return None
            kind = {("0", "1"): "pos", ("1", "0"): "neg"}.get(change.group("before", "after"))
            if not kind:
                return None
            rest = _CHANGE.sub("", rest)
        elif re.search(any_change, rest, re.I):
            kind = "any"
            rest = re.sub(any_change, "", rest, flags=re.I)
        else:
            return None

        # Only proven data comparisons and output durations may mention
        # clock cycles. Leave any other clock or unbound transition to the author.
        direction = {"pos": r"0\s+to\s+1", "neg": r"1\s+to\s+0",
                     "any": r"0\s+to\s+1\s+or\s+1\s+to\s+0"}[kind]
        rest = re.sub(rf"\b{direction}\s+transition\s+occurs\b", "", rest, flags=re.I)
        if re.search(r"(?:clk|clock)|"
                     r"\b(?:sampl\w*|trigger\w*|levels?|transitions?)\b", rest, re.I):
            return None

    if kind == "pos":
        expr = f"{din} & ~d_last"
    elif kind == "neg":
        expr = f"~{din} & d_last"
    else:
        expr = f"{din} ^ d_last"

    # reset: capture REQUIRES a reset (set-and-hold until reset). detect: no reset.
    r = _detect_reset(prompt_text, ins)
    if r == _AMBIG:
        return None

    body = [f"  reg {_decl(dw)}d_last;\n"]
    if not stated:
        body.append("  // Sampling edge unspecified in the source. Single-clock convention: posedge.\n")
    if is_capture:
        if not isinstance(r, tuple):
            return None   # capture must name a reset -> else SKIP
        rst, ah, is_async, rval = r
        if is_async or rval != 0:
            return None
        cond = rst if ah else f"!{rst}"
        body.append(f"\n  always @({edge} {clk}) begin\n")
        body.append(f"    d_last <= {din};\n")
        body.append(f"    if ({cond})\n")
        body.append(f"      {oname} <= {_zero(ow)};\n")
        body.append(f"    else\n")
        body.append(f"      {oname} <= {oname} | ({expr});\n")
        body.append(f"  end\n")
    else:
        # pure detect: register prev, output = transition expr; NO reset.
        if isinstance(r, tuple):
            return None   # a reset on a plain detect is outside proven envelope
        body.append(f"\n  always @({edge} {clk}) begin\n")
        body.append(f"    d_last <= {din};\n")
        body.append(f"    {oname} <= {expr};\n")
        body.append(f"  end\n")

    return _emit_header(top, ins, outs) + "\n" + "".join(body) + "\nendmodule\n"


# --------------------------------------------------------------------------- #
# plain / reset / enable / byte-enable / xor-feedback DFF synthesizer
# --------------------------------------------------------------------------- #
def _synth_dff(prompt_text, top, ins, outs, clk) -> Optional[str]:
    low = prompt_text.lower()
    if re.search(r"\binitial|power.up", low):
        return None
    if len(outs) != 1:
        return None
    oname, ow = outs[0]

    edge = _clock_edge(prompt_text)
    if edge is None:
        return None

    # ---- reset ---- #
    r = _detect_reset(prompt_text, ins)
    if r == _AMBIG:
        return None
    reset = r if isinstance(r, tuple) else None
    rst_name = reset[0] if reset else None

    # ---- enumerate non-clk, non-reset inputs ---- #
    other = [(n, w) for n, w in ins if n != clk and (rst_name is None or n != rst_name)]

    if re.search(r"\bxor\b", low) and ow == 1 and reset is None:
        # need exactly one 1-bit data input that is the non-feedback XOR operand
        d1 = [(n, w) for n, w in other if w == 1]
        if len(d1) == 1 and re.search(
                r"xor.*output|output.*xor|takes?\s+as\s+input.*output|"
                r"along\s+with\s+the\s+output", low):
            dn = d1[0][0]
            body = (f"  always @({edge} {clk})\n"
                    f"    {oname} <= {dn} ^ {oname};\n")
            return _emit_header(top, ins, outs) + "\n" + body + "\nendmodule\n"
        return None

    if re.search(r"\bload\b|\benable\b|\bshift\b", low) and len(other) > 1:
        # multiple control inputs with load/enable semantics -> not a plain DFF
        return None

    # ======================================================================= #
    # PLAIN D flip-flop, width N, with optional sync/async reset to VAL.
    # Requires EXACTLY one data input `d` of the SAME width as the output.
    # ======================================================================= #
    d = _find(ins, "d")
    if d is None:
        # the single data input might be named otherwise; accept iff there is
        # EXACTLY one non-clk non-reset input of width == output width.
        same = [(n, w) for n, w in other if w == ow]
        if len(same) == 1 and len(other) == 1:
            d = same[0]
        else:
            return None
    dn, dw = d
    if dw != ow:
        return None
    # there must be no OTHER data/control input beyond d (else ambiguous)
    if len(other) != 1:
        return None

    # confirm count of DFFs (if "N D flip-flops" stated, must equal width)
    mcount = re.search(r"(\d+)\s+d\s+flip[\s-]*flops?", low)
    if mcount and int(mcount.group(1)) != ow:
        return None

    # ---- emit ---- #
    if reset is None:
        sens = f"{edge} {clk}"
        body = (f"  always @({sens})\n    {oname} <= {dn};\n")
        return _emit_header(top, ins, outs) + "\n" + body + "\nendmodule\n"

    rst, ah, is_async, rval = reset
    cond = rst if ah else f"!{rst}"
    if rval == 0:
        rstv = _zero(ow)
    else:
        rstv = f"{ow}'h{rval:x}"
    if is_async:
        rst_edge = "posedge" if ah else "negedge"
        sens = f"{edge} {clk}, {rst_edge} {rst}"
    else:
        sens = f"{edge} {clk}"
    body = (f"  always @({sens})\n"
            f"    if ({cond})\n"
            f"      {oname} <= {rstv};\n"
            f"    else\n"
            f"      {oname} <= {dn};\n")
    return _emit_header(top, ins, outs) + "\n" + body + "\nendmodule\n"




# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True, help="spec / prompt file")
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args(argv)
    from pathlib import Path
    text = Path(a.prompt).read_text(errors="replace")
    rtl = synth(text, a.top)
    if rtl is None:
        print("// SKIP: dff_edge_synth found no unambiguous register/edge spec",
              file=sys.stderr)
        return 2
    sys.stdout.write(rtl)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
