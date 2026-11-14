#!/usr/bin/env python3
"""Emit a gshare predictor from explicit indexing and state-update facts."""
from __future__ import annotations

import os
import json
from pathlib import Path
import re
import sys


def _parse_ports(prompt):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import port_parser   # bullet form OR Verilog module header (the v2/human twins)
    return port_parser.parse_ports(prompt)


def _find(ports, *names):
    """First port whose lower-cased name is one of `names`; (name,width) | None."""
    low = {n.lower(): (n, w) for n, w in ports}
    for nm in names:
        if nm in low:
            return low[nm]
    return None


def _decl(port_kind, name, width):
    if width == 1:
        return f"{port_kind} {name}"
    return f"{port_kind} [{width-1}:0] {name}"


# --------------------------------------------------------------------------- #
# Shape gate — STRUCTURE words only, never a module/problem name. A gshare
# predictor is identified by the conjunction of (gshare | branch predictor with
# global history XOR-hashed into an index) + a pattern history table of
# saturating counters + the predict/train two-interface split.
# --------------------------------------------------------------------------- #
def _is_gshare_family(text: str) -> bool:
    t = text.lower()
    has_gshare = "gshare" in t or (
        "branch predict" in t
        and "global" in t and "history" in t
        and re.search(r"xor|hash", t) is not None)
    has_pht = bool(re.search(r"pattern\s+history\s+table|\bpht\b|"
                             r"table\s+of\s+(?:two|2|\w+)[\s-]*bit\s+saturat", t))
    has_two_iface = ("predict" in t and "train" in t)
    return has_gshare and has_pht and has_two_iface


# --------------------------------------------------------------------------- #
# Structural parameter extraction. Each returns the parsed value or None.
# --------------------------------------------------------------------------- #
def _history_width(text: str, ins, outs):
    """H = the global-history width. Must be stated AND match the history-bearing
    ports (predict_history out / train_history in)."""
    ph = _find(outs, "predict_history")
    th = _find(ins, "train_history")
    # the prompt also states it ("7-bit global history" / "H-bit global branch history").
    m = re.search(r"(\d+)\s*-?\s*bit\s+global\s+(?:branch\s+)?history", text, re.I)
    stated = int(m.group(1)) if m else None
    cands = {w for w in (ph[1] if ph else None, th[1] if th else None, stated)
             if w is not None}
    if len(cands) != 1:
        return None          # ports + prose disagree, or history not present
    return next(iter(cands))


def _pc_width(text: str, ins):
    pc = _find(ins, "predict_pc")
    tpc = _find(ins, "train_pc")
    cands = {w for w in (pc[1] if pc else None, tpc[1] if tpc else None)
             if w is not None}
    if len(cands) != 1:
        return None
    return next(iter(cands))


def _counter_bits(text: str):

    m = re.search(r"(two|three|four|\d+)\s*-?\s*bit\s+saturat", text, re.I)
    if not m:
        return None
    word = m.group(1).lower()
    return {"two": 2, "three": 3, "four": 4}.get(word,
                                                int(word) if word.isdigit() else None)


def _pht_entries(text: str, h):
    """Number of PHT entries; must be the stated value AND == 2**H."""
    m = re.search(r"(\d+)\s*-?\s*entry\s+(?:table|pht|pattern\s+history)", text, re.I)
    if not m:
        return None
    n = int(m.group(1))
    return n if n == (1 << h) else None


def _index_is_history_xor_pc(text: str, h: int) -> bool:
    return all(re.search(rf"\b{lane}_index\s*=\s*{history}\s*(?:xor|\^)\s*{lane}_pc\[{h-1}:0\]", text, re.I)
               for lane, history in (("predict", "history"), ("train", "train_history")))


def _predict_taken_is_msb(text: str, k: int) -> bool:
    return bool(re.search(rf"predict_taken\s*=\s*pht\[predict_index\]\[{k-1}\]", text, re.I)
                and re.search(r"predict_valid=0: outputs are unspecified", text, re.I))


def _train_precedence_stated(text: str) -> bool:
    """(f) when train-mispredict + predict collide on the history register in the
    same cycle, TRAINING takes precedence — stated verbatim."""
    return bool(re.search(r"training\s+takes\s+precedence", text, re.I))


def _predict_sees_pretrain_pht(text: str) -> bool:
    """(f) predict of an entry being trained THIS cycle sees the PRE-train PHT,
    because training only writes the PHT at the next positive edge — stated
    verbatim. We require the PHT-SPECIFIC bypass wording (a bare "next positive
    clock edge" also appears in the predict-history-update sentence, so matching
    that alone would over-fire)."""
    t = text.lower()
    return bool(re.search(
        r"prediction\s+sees\s+the\s+pht\s+state\s+before\s+training", t)) or bool(
        re.search(r"training\s+only\s+modifies\s+the\s+pht\s+at\s+the\s+next\s+"
                  r"positive\s+clock\s+edge", t))


def _history_update_on_predict_stated(text: str) -> bool:
    return bool(re.search(r"predict_valid=1: history = \(history << 1\) \| predict_taken", text, re.I)
                and re.search(r"positive clock edge|posedge (?:clk|clock)\b", text, re.I))


def _misprediction_recovery_stated(text: str) -> bool:
    return bool(re.search(r"train_valid=1 and train_mispredicted=1: history = \(train_history << 1\) \| train_taken", text, re.I))


def _reset_timing(text: str):
    """(f) reset polarity + sync/async, stated. Returns (async:bool, active_high:bool)
    or None when ambiguous."""
    t = text.lower()
    is_async = "asynchronous" in t
    is_sync = bool(re.search(r"\bsynchronous\b", t))
    if is_async == is_sync:                       # neither or both -> ambiguous
        return None
    active_high = "active-high" in t or "active high" in t
    active_low = "active-low" in t or "active low" in t
    if active_high == active_low:                 # ambiguous polarity
        return None
    return (is_async, active_high)


def _reset_values(text: str, k, h, choices=None):
    """Read stated values first, then the table's class convention, then zero.

    The caller has established the predictor structure, unsigned saturation,
    increment-on-taken update and MSB prediction. Only a matching table width
    permits the registered class convention; unsupported declarations defer.
    """
    # PHT reset value: an explicit literal tied to the PHT/counter reset.
    pht_val = None
    for m in re.finditer(
            r"(?:pht|pattern\s+history\s+table|saturat\w*\s+counter[s]?|counter[s]?|"
            r"table)[^.\n]{0,80}?reset[^.\n]{0,40}?"
            r"(?:to\s+)?(\d+)\s*'\s*[bB]([01]+)",
            text, re.I):
        v = int(m.group(2), 2)
        if int(m.group(1)) != k or v >= (1 << k) or pht_val is not None and pht_val != v:
            return None
        pht_val = v
    # also accept "reset ... pht/counters to <decimal>" or "to <named>=<binary>".
    if pht_val is None:
        m = re.search(
            r"reset[^.\n]{0,40}?(?:pht|counter[s]?|table)[^.\n]{0,40}?"
            r"to\s+(\d+)\s*'\s*[bB]([01]+)", text, re.I)
        if m:
            v = int(m.group(2), 2)
            if int(m.group(1)) == k and v < (1 << k):
                pht_val = v

    # history reset value: an explicit literal tied to the history register reset.
    hist_val = None
    if len(re.findall(r"history\s+register[^.\n]{0,80}?reset", text, re.I)) > 1:
        return None
    m = re.search(
        r"(?:global\s+)?(?:branch\s+)?history\s+register[^.\n]{0,80}?reset"
        r"[^.\n]{0,40}?to\s+(?:(\d+)\s*'\s*[bBhH]([0-9a-fA-F]+)|(zero|0)\b)",
        text, re.I)
    if m:
        if m.group(3):
            hist_val = 0
        else:
            base = 16 if "'h" in m.group(0).lower() else 2
            try:
                hist_val = int(m.group(2), base)
            except ValueError:
                return None
            if int(m.group(1)) != h:
                return None
    # A failed value parse does not establish silence. Unknown startup wording
    # for either storage object stays with the author, in either word order.
    for value, subject in ((pht_val, r"pht|pattern\s+history\s+table|counters?|entr(?:y|ies)|table"),
                           (hist_val, r"history(?:_r)?")):
        if value is None and any(
                re.search(rf"\b(?:{subject})\b", clause, re.I)
                and re.search(r"\b(?:reset\w*|clear\w*|initial\w*|start\w*|power[ -]?(?:on|up))\b", clause, re.I)
                for clause in re.split(r"[.\n]", text)):
            return None
    if pht_val is None:
        rule = json.loads((Path(__file__).resolve().parent.parent /
                           "flow/rtl_conventions.json").read_text())["register_initial_value"]["class_conventions"]["two_bit_branch_direction_counter"]
        matched = k == rule["counter_bits"]
        pht_val = rule["value"] if matched else 0
        if choices is not None:
            choices.append({"register": "pht[*]", "value": pht_val, "mechanism": "reset",
                            "source": "two_bit_branch_direction_counter" if matched else "zero"})
    if hist_val is None:
        hist_val = 0
        if choices is not None:
            choices.append({"register": "history_r", "value": 0, "mechanism": "reset", "source": "zero"})
    if hist_val >= (1 << h):
        return None
    return (pht_val, hist_val)


# --------------------------------------------------------------------------- #
# The emitter. Builds the gshare datapath exactly per the stated structure and
# the (now-disclosed) reset values. Mirrors the canonical port set.
# --------------------------------------------------------------------------- #
def _emit(top, clk, areset, ports, h, pc_w, k, pht_n, async_reset,
          active_high, pht_reset, hist_reset):
    pv = _find(ports["ins"], "predict_valid")[0]
    ppc = _find(ports["ins"], "predict_pc")[0]
    pt = _find(ports["outs"], "predict_taken")[0]
    phist = _find(ports["outs"], "predict_history")[0]
    tv = _find(ports["ins"], "train_valid")[0]
    tt = _find(ports["ins"], "train_taken")[0]
    tm = _find(ports["ins"], "train_mispredicted")[0]
    th = _find(ports["ins"], "train_history")[0]
    tpc = _find(ports["ins"], "train_pc")[0]
    rst = areset[0]
    rst_edge = "posedge" if active_high else "negedge"
    rst_cond = rst if active_high else f"~{rst}"
    sens = f"posedge {clk[0]}"
    if async_reset:
        sens += f", {rst_edge} {rst}"
    msb = k - 1
    maxv = (1 << k) - 1
    lines = [
        "// program-SOLVED gshare branch predictor datapath; deterministic, no AI.",
        f"module {top}(",
        "    " + ",\n    ".join([
            _decl("input", clk[0], 1),
            _decl("input", rst, 1),
            _decl("input", pv, 1),
            _decl("input", ppc, pc_w),
            _decl("output", pt, 1),
            _decl("output", phist, h),
            _decl("input", tv, 1),
            _decl("input", tt, 1),
            _decl("input", tm, 1),
            _decl("input", th, h),
            _decl("input", tpc, pc_w),
        ]),
        ");",
        f"    reg [{k-1}:0] pht [0:{pht_n-1}];",
        f"    reg [{h-1}:0] history_r;",
        f"    wire [{h-1}:0] predict_index = history_r ^ {ppc}[{h-1}:0];",
        f"    wire [{h-1}:0] train_index   = {th} ^ {tpc}[{h-1}:0];",
        "    integer i;",
        f"    always @({sens}) begin",
        f"        if ({rst_cond}) begin",
        f"            for (i = 0; i < {pht_n}; i = i + 1)",
        f"                pht[i] <= {k}'d{pht_reset};",
        f"            history_r <= {h}'d{hist_reset};",
        "        end else begin",
        # (e) predict path updates the history (shift in the predicted outcome) ...
        f"            if ({pv})",
        f"                history_r <= (history_r << 1) | {pt};",
        # (e) train path: saturating up/down with clamp (no wrap) ...
        f"            if ({tv}) begin",
        f"                if (pht[train_index] < {k}'d{maxv} && {tt})",
        f"                    pht[train_index] <= pht[train_index] + {k}'d1;",
        f"                else if (pht[train_index] > {k}'d0 && !{tt})",
        f"                    pht[train_index] <= pht[train_index] - {k}'d1;",
        # (f) train-mispredict RECOVERS + takes PRECEDENCE over the predict update
        #     (this assignment is later in the block, so it wins the history reg).
        f"                if ({tm})",
        f"                    history_r <= ({th} << 1) | {tt};",
        "            end",
        "        end",
        "    end",
        f"    assign {pt}   = {pv} ? pht[predict_index][{msb}] : 1'bx;",
        f"    assign {phist} = {pv} ? history_r : {{{h}{{1'bx}}}};",
        "endmodule",
        "",
    ]
    return "\n".join(lines)


def synth(prompt_text: str, top: str = "TopModule", *, reset_choices=None):
    if not _is_gshare_family(prompt_text):
        return None
    ins, outs = _parse_ports(prompt_text)
    if not ins or not outs:
        return None
    ports = {"ins": ins, "outs": outs}

    # --- the canonical port set must be present (the two-interface split). ---
    clk = _find(ins, "clk", "clock")
    areset = _find(ins, "areset", "arst", "reset", "rst")
    needed_in = ["predict_valid", "predict_pc", "train_valid", "train_taken",
                 "train_mispredicted", "train_history", "train_pc"]
    needed_out = ["predict_taken", "predict_history"]
    if not clk or not areset:
        return None
    if any(_find(ins, n) is None for n in needed_in):
        return None
    if any(_find(outs, n) is None for n in needed_out):
        return None

    if len(ins) != 9 or len(outs) != 2:
        return None
    if any(w != 1 for n, w in ins + outs if n.lower() not in {"predict_pc", "train_pc", "predict_history", "train_history"}):
        return None
    if not re.search(r"train_taken=1 increments; train_taken=0 decrements", prompt_text, re.I):
        return None

    # --- (a)/(b)/(c) widths + index ---
    h = _history_width(prompt_text, ins, outs)
    if h is None or h < 1:
        return None
    pc_w = _pc_width(prompt_text, ins)
    if pc_w is None or pc_w < h:                  # need pc[H-1:0] for the XOR
        return None
    k = _counter_bits(prompt_text)
    if k is None or k < 2:
        return None
    pht_n = _pht_entries(prompt_text, h)
    if pht_n is None:
        return None
    if not _index_is_history_xor_pc(prompt_text, h):
        return None

    # --- (d) predict path ---
    if not _predict_taken_is_msb(prompt_text, k):
        return None

    # --- (e) train/update + history shift + misprediction recovery ---
    if not _history_update_on_predict_stated(prompt_text):
        return None
    if not _misprediction_recovery_stated(prompt_text):
        return None

    # --- (f) precedence + bypass + reset timing ---
    if not _train_precedence_stated(prompt_text):
        return None
    if not _predict_sees_pretrain_pht(prompt_text):
        return None
    rt = _reset_timing(prompt_text)
    if rt is None:
        return None
    async_reset, active_high = rt

    choices = []
    rv = _reset_values(prompt_text, k, h, choices)
    if rv is None:
        return None
    # A separate startup request is outside this reset-value reader's envelope.
    if choices and re.search(r"\binitial\w*|\bstart(?:up|s)?\b|\bpower[ -]?(?:on|up)|\bt\s*=\s*0", prompt_text, re.I):
        return None
    pht_reset, hist_reset = rv

    rtl = _emit(top, clk, areset, ports, h, pc_w, k, pht_n,
                async_reset, active_high, pht_reset, hist_reset)
    if reset_choices is not None:
        reset_choices.extend(choices)
    comments = "".join(f"// flow/rtl_conventions.json: {c['register']} reset = {c['value']} ({c['source']}; input silent).\n"
                       for c in choices)
    return comments + rtl


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not an unambiguously-stated gshare predictor "
              "(structure or reset VALUES unstated — §4.05 FLOOR)", file=sys.stderr)
        sys.exit(1)
    print(rtl)
