#!/usr/bin/env python3
"""Emit stated combinational addition and construction."""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

Port = Tuple[str, int]

_OUT_OF_SCOPE = re.compile(
    r"""(?xi)
      \bbcd\b | \bbinary[-\s]coded[-\s]decimal\b |
      two'?s[-\s]?complement | 2'?s[-\s]?complement | signed\s+overflow |
      \bpipelined?\b | \bposedge\b | \bnegedge\b | \bclock\b | \bclk\b |
      \bsubtract(?:ion|or)?\b | \bborrow\b |
      \bmultipl(?:y|i\w*)\b | \bdivide\b | \bdivision\b | \bdivider\b |
      \bmodulo\b | \bmodulus\b |
      \bshift\w* | \bbarrel\b | \baccumulat\w* | \bfloat\w* | \bfixed[-\s]point\b
    """,
)

_CIN_NAMES = {"cin", "carry_in", "carryin", "ci", "c_in"}
_COUT_NAMES = {"cout", "carry_out", "carryout", "co", "c_out", "c32", "c33", "c"}
# a carry-out can also be a single short name like Co/C32; we additionally accept a
# 1-bit output whose name STARTS with 'c' and is not a data word, as a fallback.


def _is_cout(name: str, width: int) -> bool:
    if width != 1:
        return False
    n = name.lower()
    if n in _COUT_NAMES:
        return True
    # fallback: a 1-bit output named like a carry (c<digits> e.g. C32) — only when
    # it is a SINGLE leading-c token, never a data word.
    return bool(re.fullmatch(r"c(arry)?\d*", n))


def _emit_full_adder_chain(top, a, b, cin, s, co, width):
    fa = f"{top}_full_adder"
    cin_decl = f"input {cin}," if cin != "1'b0" else ""
    return f"""module {fa}(input a, input b, input cin, output sum, output cout);
    assign sum = a ^ b ^ cin;
    assign cout = (a & b) | (a & cin) | (b & cin);
endmodule

module {top} (
    input [{width-1}:0] {a}, input [{width-1}:0] {b}, {cin_decl}
    output [{width-1}:0] {s}, output {co}
);
    wire [{width}:0] carry;
    assign carry[0] = {cin};
    genvar i;
    generate for (i=0; i<{width}; i=i+1) begin : gen_full_adder
        {fa} u_fa(.a({a}[i]),.b({b}[i]),.cin(carry[i]),
                  .sum({s}[i]),.cout(carry[i+1]));
    end endgenerate
    assign {co} = carry[{width}];
endmodule
"""


def _emit_block_adder(top, a, b, cin, s, co, width, block_width):
    if width % block_width:
        return None
    fa = f"{top}_full_adder"
    block = f"{top}_block{block_width}"
    blocks = width // block_width
    cin_decl = f"input {cin}," if cin != "1'b0" else ""
    return f"""module {fa}(input a, input b, input cin, output sum, output cout);
    assign sum = a ^ b ^ cin;
    assign cout = (a & b) | (a & cin) | (b & cin);
endmodule

module {block}(input [{block_width-1}:0] a, input [{block_width-1}:0] b,
    input cin, output [{block_width-1}:0] sum, output cout);
    wire [{block_width}:0] carry; assign carry[0] = cin;
    genvar i;
    generate for (i=0; i<{block_width}; i=i+1) begin : gen_fa
        {fa} u_fa(.a(a[i]),.b(b[i]),.cin(carry[i]),
                  .sum(sum[i]),.cout(carry[i+1]));
    end endgenerate
    assign cout = carry[{block_width}];
endmodule

module {top} (input [{width-1}:0] {a}, input [{width-1}:0] {b}, {cin_decl}
    output [{width-1}:0] {s}, output {co});
    wire [{blocks}:0] carry; assign carry[0] = {cin};
    genvar j;
    generate for (j=0; j<{blocks}; j=j+1) begin : gen_blocks
        {block} u_block(
          .a({a}[j*{block_width} +: {block_width}]),
          .b({b}[j*{block_width} +: {block_width}]), .cin(carry[j]),
          .sum({s}[j*{block_width} +: {block_width}]), .cout(carry[j+1]));
    end endgenerate
    assign {co} = carry[{blocks}];
endmodule
"""


def synth(prompt_text: str, ins: List[Port], outs: List[Port],
          top: str = "TopModule") -> Optional[str]:
    if not prompt_text or not ins or not outs:
        return None
    # an "adder" cue must be present (avoid firing on an unrelated 2-operand block).
    if not re.search(r"(?i)\badder\b|\badd\b", prompt_text):
        return None
    if _OUT_OF_SCOPE.search(prompt_text) or re.search(r"saturat|clamp", prompt_text, re.I):
        return None

    cin = [(n, w) for n, w in ins if n.lower() in _CIN_NAMES]
    data_in = [(n, w) for n, w in ins if n.lower() not in _CIN_NAMES]
    if len(data_in) != 2:
        return None
    (a, aw), (b, bw) = data_in
    if aw != bw or aw < 2:
        return None
    if len(cin) > 1 or any(w != 1 for _, w in cin):
        return None

    cout = [(n, w) for n, w in outs if _is_cout(n, w)]
    summ = [(n, w) for n, w in outs if not _is_cout(n, w)]
    if len(summ) != 1 or len(cout) != 1:
        return None
    s, sw = summ[0]
    if sw != aw:
        return None
    co = cout[0][0]

    if re.search(r"carry[-\s]*lookahead|\bCLA\b", prompt_text, re.I):
        return None

    block = re.search(r"small\s+bit[-\s]*width\s+adder\s*\(\s*(\d+)\s*-?bit",
                      prompt_text, re.I)
    if block and re.search(r"instantiat(?:e|ed|ion).*multiple", prompt_text,
                           re.I | re.S):
        return _emit_block_adder(top, a, b, cin[0][0] if cin else "1'b0",
                                 s, co, aw, int(block.group(1)))

    if re.search(r"bit[-\s]*level\s+adders?|full\s+adders?|series\s+of.*adders?",
                 prompt_text, re.I | re.S):
        return _emit_full_adder_chain(top, a, b,
                                      cin[0][0] if cin else "1'b0", s, co, aw)

    cin_term = f" + {cin[0][0]}" if cin else ""
    in_decls = [(f"    input [{w-1}:0] {n}" if w > 1 else f"    input {n}")
                for n, w in ins]
    out_decls = [f"    output [{sw-1}:0] {s}", f"    output {co}"]
    body = f"    assign {{{co}, {s}}} = {a} + {b}{cin_term};"
    return ("// program-SOLVED N-bit adder (carry-in + separate carry-out); "
            "deterministic.\n"
            f"module {top} (\n" + ",\n".join(in_decls + out_decls) + "\n);\n"
            + body + "\nendmodule\n")


def main(argv=None) -> int:
    import argparse
    import json
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import prose_port_block_read as bridge  # noqa: E402
    import port_parser as pp            # noqa: E402
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args(argv)
    text = Path(a.prompt).read_text(errors="replace")
    ins, outs = pp.parse_ports(bridge.bridge_prompt(text))
    rtl = synth(text, ins, outs, a.top)
    print(rtl if rtl else json.dumps({"result": "SKIP"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
