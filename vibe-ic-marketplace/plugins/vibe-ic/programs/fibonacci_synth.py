#!/usr/bin/env python3
"""fibonacci_synth.py — DETERMINISTIC solver for the CVDP Fibonacci generator.

A width-W Fibonacci series generator: starts F(0)=0, F(1)=1, advances one number
per clock (fib_out = F(n)), detects overflow when the next number exceeds W bits
and on the following cycle sets overflow_flag + auto-restarts from F(0)/F(1).
GENERAL: the data width W is PARSED from the prompt / the fib_out port range; the
recurrence + overflow-restart behaviour is the Fibonacci invariant (no value
hardcoded beyond the F(0)=0/F(1)=1 seeds the spec fixes).

§4.05 PARSE-OR-SKIP: emit only for the plain free-running Fibonacci generator with
the clk/rst -> fib_out/overflow_flag interface. SKIP a modify/complete-partial
task, a seeded/loadable-start variant, a Fibonacci-LFSR, or a streaming/index-addressed
lookup.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _toplevel(record: dict) -> Optional[str]:
    try:
        import record_prompt_context_bridge as _bridge
        t = _bridge.toplevel_name(record)
        if t:
            return t
    except Exception:
        pass
    # The harness `.env` TOPLEVEL is an OFF-LIMITS oracle; the module name comes
    # ONLY from input.prompt + input.context (via the bridge). None -> honest SKIP.
    return None


def _width(prompt: str) -> int:
    """The Fibonacci data width. A stated `N-bit Fibonacci` / `fib_out` [W-1:0] /
    'exceeds W bits' all agree in the CVDP spec; default 32."""
    m = re.search(r"(\d+)\s*-?\s*bit\s+fibonacci", prompt, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"\[\s*(\d+)\s*:\s*0\s*\]\s*(?:`?fib_out`?|output)", prompt, re.I)
    if m:
        return int(m.group(1)) + 1
    m = re.search(r"\b(\d+)\s*-?\s*bit\b", prompt, re.I)
    if m:
        return int(m.group(1))
    return 32


def solve(record: dict) -> Optional[str]:
    if not isinstance(record, dict):
        return None
    prompt = (record.get("input") or {}).get("prompt") or ""
    low = prompt.lower()
    if not prompt.strip():
        return None
    if "fibonacci" not in low:
        return None
    if (record.get("input") or {}).get("context"):
        return None
    if re.search(r"\bmodify\b|complete the (?:given|partial)|\bretain\b|"
                 r"already written|partial (?:system)?verilog", low):
        return None
    # variants that are not the plain free-running generator -> SKIP
    if re.search(r"\blfsr\b|loadable|seed(?:ed|\s+input)|index|address|\brom\b|"
                 r"look[-\s]?up|nth\s+fibonacci\s+on\s+demand", low):
        return None
    # the overflow-and-restart free-runner must mention both an overflow flag and
    # the per-clock update (the shape the harness checks).
    if "overflow" not in low:
        return None

    top = _toplevel(record) or "fibonacci_series"
    from record_prompt_context_bridge import record_port_names
    ports = record_port_names(prompt, "clk clock", "rst_n reset_n rst reset",
                              "fib_out fibonacci_out fib data_out", "overflow_flag overflow ovf")
    if ports is None:
        return None
    clk, rst, fout, oflow = ports
    # A detection delay ("after one cycle") is not a flag duration.
    flag = r"\b(?:overflow(?:[ _-]flag)?|ovf)\b"
    cycle = r"\b(?:one|1|single)(?:[ -]clock)?[ -]cycle\b"
    target = rf"(?:the )?(?:{flag}|flag\b|it\b)"
    action = r"(?:clear|de-?assert)"
    clear_flag = (rf"(?:{action} {target}|{target} (?:(?:must|should|shall) )?"
                  rf"(?:(?:be|is) {action}ed|{action}s?|drops?|go(?:es)? low))")
    tick = r"(?:clock(?: cycle| edge)?|cycle|rising (?:clock )?edge)"
    following = (rf"(?:(?:(?:on|at|in) )?(?:the )?(?:next|following) {tick}|"
                 r"(?:after (?:one|1) (?:clock(?: cycle)?|cycle)|"
                 r"(?:one|1) (?:clock(?: cycle)?|cycle) (?:later|after overflow)))")
    pulse = sticky = False
    previous_flag = False
    # Only separate a clear from a known assertion. Splitting on every
    # "then" would drop the condition in "if enabled then clear ...".
    assertion = rf"(?:on overflow,? )?(?:set|assert|raise) (?:the )?{flag}(?: on overflow)?"
    boundary = rf"[.;!?]|\band (?=(?:rst|reset)\b(?! {target}))"
    # A reset continuation such as "It is low" does not clear the flag.
    from _specrtl_common import expand_reset_references, reset_traits
    prose = expand_reset_references(low.replace("`", ""), rst, reset_only=True)
    for clause in re.split(boundary, prose):
        text = " ".join(clause.split())
        prefix = re.match(rf"{assertion}(?:,? (?:and(?: then)?|then) |, )", text)
        if prefix and re.search(r"\b(?:clear|de-?assert|reset|hold|keep|drive)\b", text[prefix.end():]):
            previous_flag = True
            text = text[prefix.end():]
        named = bool(re.search(flag, text))
        refers = named or re.search(rf"\b(?:flag|it)\b|^{action} (?:on|when|after)\b", text)
        if refers and re.search(r"\b(?:clear\w*|de-?assert\w*|drop\w*|fall\w*|resets|(?<!active[ -])low|"
                                rf"until|(?:to|is|be) (?:zero|0)|reset {target}|"
                                r"(?:is|be|gets) reset|(?:hold|keep) it for)\b", text):
            # Require the whole clearing instruction. A condition or a different
            # reference event changes the contract even if it says "next clock".
            if not previous_flag and (not named or re.search(r"\bit\b", text)):
                return None
            if re.fullmatch(rf"{clear_flag} {following}|{following},? {clear_flag}", text):
                pulse = True
            elif re.fullmatch(rf"{clear_flag} (?:only )?(?:on|by|during) (?:reset|rst)|"
                              rf"(?:keep |hold )?{target}(?: (?:is |stays? )?(?:sticky|high|asserted))?"
                              r" until (?:reset|rst)", text):
                sticky = True
            else:
                return None
        previous_flag = bool(re.fullmatch(assertion, text))
        if not named:
            continue
        sticky |= bool(re.search(r"\bsticky\b|\buntil (?:rst|reset)\b", text))
        # Bind the pulse to its signal. A reset pulse can occur in the same sentence.
        if re.search(rf"{cycle} {flag} pulse\b|"
                     rf"{cycle} pulse (?:on |of |for )?(?:the )?{flag}|"
                     rf"{flag}[ (:,]+(?:(?:is|must|should|be|a|generate|emit|assert) ){{0,4}}{cycle} pulse\b|"
                     rf"{flag}(?: (?:must|should|is|be|go|goes|asserted|high|a|pulses?)){{0,4}}"
                     rf" for (?:only |exactly |a )?{cycle}", text):
            if re.search(r"\b(?:not|never|or|at least|at most)\b", text):
                return None
            pulse = True
        elif re.search(rf"\bpulse (?:the )?{flag}|{flag}[^,]{{0,48}}\b(?:pulses?|for (?:\w+[ -]){{1,4}}cycles?)\b|"
                       rf"\bcycles? (?:{flag} pulse|pulse on (?:the )?{flag})\b", text):
            return None
    if pulse and sticky:
        return None
    clear = f"\n                {oflow} <= 1'b0;" if pulse else ""
    W = _width(prompt)
    asynchronous, active_high = reset_traits(
        prompt, rst, default_async=False, default_high=not rst.lower().endswith("_n"))
    if asynchronous is not False or active_high is None:
        return None
    rst_test = rst if active_high else f"!{rst}"

    return f"""// program-SOLVED {W}-bit Fibonacci series generator with overflow detect + auto-restart.
// Seeds F(0)=0, F(1)=1; one number per clock; on overflow (sum exceeds {W} bits) the
// next cycle sets {oflow} and restarts. Width PARSED; deterministic, no AI.
module {top} (
    input {clk},
    input {rst},
    output reg [{W-1}:0] {fout},
    output reg {oflow}
);
    reg [{W-1}:0] RegA, RegB;
    wire [{W}:0] next_fib = RegA + RegB;
    always @(posedge {clk}) begin
        if ({rst_test}) begin
            RegA <= {W}'d0;
            RegB <= {W}'d1;
            {fout} <= {W}'d0;
            {oflow} <= 1'b0;
        end else begin
            if (next_fib[{W}]) begin
                {oflow} <= 1'b1;
                RegA <= {W}'d0;
                RegB <= {W}'d1;
                {fout} <= {W}'d0;
            end else begin{clear}
                {fout} <= RegB;
                RegA <= RegB;
                RegB <= next_fib[{W-1}:0];
            end
        end
    end
endmodule
"""


def main(argv=None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser()
    ap.add_argument("--jsonl", required=True)
    ap.add_argument("--id")
    a = ap.parse_args(argv)
    n = 0
    for line in open(a.jsonl):
        r = json.loads(line)
        if a.id and r.get("id") != a.id:
            continue
        rtl = solve(r)
        if rtl:
            n += 1
            print(f"=== {r.get('id')} ===\n{rtl}")
    print(f"emitted={n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
