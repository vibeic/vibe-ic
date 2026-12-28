#!/usr/bin/env python3
"""firstbit_synth.py — emit a registered lowest-set-bit decoder.

The supported function returns the lowest set bit's index, a found flag and
a valid handshake. Only an input-declared interface and matching explicit registered timing
contract are supported for literal zero-based vector declarations; missing facts
and unsupported interface shapes are declined. Modify/complete tasks,
highest-bit searches and other unsupported variants are declined."""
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


def _port(prompt: str, *names) -> Optional[str]:
    for n in names:
        if re.search(rf"`?{n}`?\b", prompt):
            return n
    return None


def _reset_test(text: str, rst: str) -> Optional[str]:
    """Accept only explicit, consistent modifiers of this synchronous reset."""
    signal = rf"\b(?:reset|{re.escape(rst.lower())})\b"
    qualifier = r"\b(?:a?synchronous|active[-\s]+(?:low|high))\b"
    # Adjectives immediately before the reset, or a declaration about it.
    # "Reset all outputs" is an instruction, not a signal declaration.
    before = rf"({qualifier}(?:\s+{qualifier})?)\s+`?{signal}(?!\s+all\s+outputs\b)"
    after = (rf"{signal}`?\s*(?:is\s+|shall\s+be\s+|must\s+be\s+|[:,(]\s*)?"
             rf"({qualifier}(?:(?:\s*,\s*|\s+(?:and\s+)?){qualifier})?)"
             rf"(?=\s*(?:$|[.,;:)\n]|\band\b))")
    values = {word.split()[-1] for pattern in (before, after)
              for phrase in re.findall(pattern, text)
              for word in re.findall(qualifier, phrase.replace("-", " "))}
    if values == {"synchronous", "low"}:
        return f"!{rst}"
    if values == {"synchronous", "high"}:
        return rst
    return None


def solve(record: dict) -> Optional[str]:
    if not isinstance(record, dict):
        return None
    prompt = (record.get("input") or {}).get("prompt") or ""
    low = prompt.lower()
    if not prompt.strip():
        return None
    # the lowest-set-bit / first-bit decoder family. Require an explicit
    # set-BIT-of-a-VECTOR phrasing — NOT a bare "index of the first <entry>" which
    # appears in unrelated designs (e.g. an MSHR's "index of the first mshr entry").
    if not (re.search(r"first[-\s]?bit\s+decoder", low) or
            re.search(r"(?:first|lowest)\s+set\s+bit", low) or
            re.search(r"lowest\s+bit\s+set", low) or
            re.search(r"index\s+of\s+the\s+(?:first|lowest)\s+(?:set\s+)?bit", low)):
        return None
    # composite / non-atomic structures that may mention "first ... bit" in passing
    if re.search(r"\bmshr\b|\bcache\b|\bfifo\b|\barbiter\b|\baxi\b|\bapb\b|"
                 r"miss[-\s]?status", low):
        return None
    if (record.get("input") or {}).get("context"):
        return None
    if re.search(r"\bmodify\b|complete the (?:given|partial)|\bretain\b|"
                 r"already written|partial (?:system)?verilog", low):
        return None
    # a HIGHEST-bit / leading-zero / one-hot-priority variant is a different function
    if re.search(r"highest\s+(?:set\s+)?bit|last\s+set\s+bit|leading[-\s]?zero|"
                 r"most[-\s]?significant\s+set", low):
        return None

    top = _toplevel(record)
    if not top:
        return None
    # This renderer implements one explicit synchronous contract. Other forms
    # remain for the general author instead of receiving invented defaults.
    import port_parser
    ins, outs = port_parser.parse_ports(prompt)
    if re.search(r"\bmodule\s+" + re.escape(top) + r"\b", prompt):
        header = re.search(r"\bmodule\s+" + re.escape(top) + r"\s*\((.*?)\)\s*;", prompt, re.S)
        if not header:
            return None
        for field in header.group(1).split(","):
            declaration = re.fullmatch(
                r"\s*(input|output)\s+(?:(?:wire|reg|logic)\s+)?"
                r"(?:\[\s*(\d+)\s*:\s*0\s*\]\s*)?([A-Za-z_]\w*)\s*", field)
            if not declaration:
                return None  # signed, indexed or array shapes need another renderer
    if re.search(r"\bparameters?\b", prompt, re.I):
        return None  # public configurable parameters must not become fixed literals
    inputs, outputs = dict(ins), dict(outs)
    clk = _port(prompt, "Clk", "clk", "clock")
    rst = _port(prompt, "Rst", "rst", "reset")
    din = _port(prompt, "In_Data", "in_data", "data_in")
    invld = _port(prompt, "In_Valid", "in_valid", "valid_in")
    ofirst = _port(prompt, "Out_FirstBit", "out_firstbit", "first_bit", "index")
    ofound = _port(prompt, "Out_Found", "out_found", "found")
    ovld = _port(prompt, "Out_Valid", "out_valid", "valid_out")
    if (None in (clk, rst, din, invld, ofirst, ofound, ovld)
            or set(inputs) != {clk, rst, din, invld}
            or set(outputs) != {ofirst, ofound, ovld}):
        return None
    W, OW = inputs[din], outputs[ofirst]
    if (not isinstance(W, int) or W < 1 or not isinstance(OW, int)
            or OW < max(1, (W - 1).bit_length())
            or any(inputs[n] != 1 for n in (clk, rst, invld))
            or any(outputs[n] != 1 for n in (ofound, ovld))):
        return None
    if not (re.search(r"(?:one|1)[- ]cycle (?:registered |output )?latency", low)
            and re.search(r"(?:posedge|rising edge).*" + re.escape(clk.lower()), low)
            and re.search(r"reset[^.]*all outputs[^.]*(?:zero|0)", low)
            and re.search(re.escape(ovld.lower()) + r"[^.]*(?:follows|equals)\s+" + re.escape(invld.lower()), low)
            and re.search(re.escape(ofound.lower()) + r"[^.]*high[^.]*any bit[^.]*set", low)
            and re.search(r"(?:no bits? (?:is |are )?set|zero input)[^.]*(?:index|firstbit)[^.]*(?:zero|0)", low)):
        return None
    # A direct valid copy cannot also implement an explicit inversion.
    if re.search(rf"\b{ovld}\b\s+(?:(?:must|shall)\s+)?inverts?\s+{invld}\b", prompt, re.I):
        return None
    rst_test = _reset_test(low, rst)
    if rst_test is None:
        return None

    return f"""// program-SOLVED first-bit decoder: index of the LOWEST set bit in {din}.
// 1-cycle registered output; {ofound} high if any bit set; {ovld} follows {invld}.
module {top} (
    input {clk},
    input {rst},
    input [{W}-1:0] {din},
    input {invld},
    output reg [{OW}-1:0] {ofirst},
    output reg {ofound},
    output reg {ovld}
);
    integer i;
    reg found_tmp;
    reg [{OW}-1:0] idx_tmp;
    always @(posedge {clk}) begin
        if ({rst_test}) begin
            {ofirst} <= {{{OW}{{1'b0}}}};
            {ofound} <= 1'b0;
            {ovld} <= 1'b0;
        end else begin
            found_tmp = 1'b0;
            idx_tmp = {{{OW}{{1'b0}}}};
            for (i = {W}-1; i >= 0; i = i - 1) begin
                if ({din}[i]) begin
                    found_tmp = 1'b1;
                    idx_tmp = i[{OW}-1:0];
                end
            end
            {ofirst} <= idx_tmp;
            {ofound} <= found_tmp;
            {ovld} <= {invld};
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
