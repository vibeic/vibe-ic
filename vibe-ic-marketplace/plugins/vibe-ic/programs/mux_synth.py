#!/usr/bin/env python3
"""Multiplexers with an explicit complete selector-to-source mapping."""
from __future__ import annotations

import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import port_parser as _pp  # noqa: E402  reuse the SHARED interface reader


# --------------------------------------------------------------------------- #
# prose helpers — all chip-AGNOSTIC, keyed on stated structure                #
# --------------------------------------------------------------------------- #
def _is_mux_prose(text: str) -> bool:
    """True iff the prose describes selecting ONE source of several (a multiplexer).

    Requires an explicit multiplexer signature. We do NOT fire on a bare 'select'
    token, which can describe non-mux functions (priority encoder, decoder, ...).
    """
    t = text.lower()
    if re.search(r"\bmultiplexer\b", t):
        return True
    # 'N-to-1' / 'N:1' / 'N-1' selecting form, with a choose/select verb nearby.
    if re.search(r"\b\d+\s*[-:]\s*(?:to\s*[-]?\s*)?1\b", t) and re.search(
        r"\b(choose|chooses|select|selects)\b", t
    ):
        return True
    return False


def _has_non_mux_select(text: str) -> bool:
    """True iff the prose is a DIFFERENT select-shaped function (must SKIP)."""
    t = text.lower()
    return bool(
        re.search(
            r"\b(priority\s+encoder|priority\s+mux|decoder|demultiplex|demux|"
            r"arbiter|round[-\s]?robin|barrel\s+shift|encoder)\b",
            t,
        )
    )




# --------------------------------------------------------------------------- #
# the solver                                                                  #
# --------------------------------------------------------------------------- #
def synth(prompt_text: str, top: str = "TopModule"):
    if not _is_mux_prose(prompt_text):
        return None
    if _has_non_mux_select(prompt_text):
        return None

    ins, outs = _pp.parse_ports(prompt_text)
    if not ins or len(outs) != 1:
        return None
    # No clock / reset / enable etc. — a pure combinational mux has none.
    if any(n.lower() in ("clk", "clock", "rst", "reset", "rstn", "rst_n", "en",
                          "enable", "load", "valid", "ready") for n, _ in ins):
        return None

    out_name, dwidth = outs[0]

    # --- identify the select port ------------------------------------------- #
    buses = [(n, w) for n, w in ins if w > 1]
    scalars = [(n, w) for n, w in ins if w == 1]

    sel = None
    sel_by_name = [(n, w) for n, w in ins if n.lower() in ("sel", "select", "s")]
    if len(sel_by_name) == 1:
        sel = sel_by_name[0]
    elif len(scalars) == 1 and not sel_by_name:
        # a lone 1-bit input among wider data ports could be the select; only
        # trust it when nothing is named sel and exactly one scalar exists.
        sel = scalars[0]
    if sel is None:
        return None
    sel_name, swidth = sel

    data = [(n, w) for n, w in ins if (n, w) != sel]
    if not data:
        return None

    # ===================================================================== #
    # FORM B: single packed data bus.                                       #
    # ===================================================================== #
    widths = {w for _, w in data}
    if len(widths) != 1:
        return None                       # inconsistent data width -> ambiguous
    if data[0][1] != dwidth:
        return None                       # data width must equal output width
    n_src = len(data)
    if n_src < 2:
        return None

    mapping = re.findall(rf"\b{re.escape(sel_name)}\s*=\s*(\d+)\s+(?:selects?|chooses?)\s+(\w+)", prompt_text, re.I)
    bound = {int(code): name for code, name in mapping}
    if (len(mapping) != n_src or (1 << swidth) != n_src
            or set(bound) != set(range(n_src)) or set(bound.values()) != {n for n, _ in data}):
        return None
    return _emit_individual(top, out_name, dwidth, sel_name, swidth,
                            [bound[code] for code in range(n_src)], None)



# --------------------------------------------------------------------------- #
# emitters                                                                    #
# --------------------------------------------------------------------------- #
def _decl(name: str, w: int, direction: str, reg: bool = False) -> str:
    kw = f"{direction} reg" if reg else direction
    if w == 1:
        return f"    {kw} {name}"
    return f"    {kw} [{w-1}:0] {name}"


def _emit_individual(top, out_name, dwidth, sel_name, swidth, data_names,
                     default_lit):
    lines = [
        "// program-SOLVED multiplexer (individual data ports); deterministic.",
        f"module {top} (",
    ]
    port_lines = [_decl(sel_name, swidth, "input")]
    for n in data_names:
        port_lines.append(_decl(n, dwidth, "input"))
    port_lines.append(_decl(out_name, dwidth, "output", reg=True))
    lines.append(",\n".join(port_lines))
    lines.append(");")
    lines.append("    always @(*) begin")
    lines.append(f"        case ({sel_name})")
    for k, n in enumerate(data_names):
        lines.append(f"            {swidth}'d{k}: {out_name} = {n};")
    dflt = default_lit if default_lit is not None else f"{dwidth}'b0"
    lines.append(f"            default: {out_name} = {dflt};")
    lines.append("        endcase")
    lines.append("    end")
    lines.append("endmodule")
    lines.append("")
    return "\n".join(lines)




if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not an unambiguously-specified multiplexer", file=sys.stderr)
        sys.exit(1)
    print(rtl)
