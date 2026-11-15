#!/usr/bin/env python3
"""Signal generators with explicit initialization and complete counting or clock equations."""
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


# ============================================================ helpers / parsing
def _module_name(text: str) -> Optional[str]:
    m = re.search(r"Module\s*name\s*[:：]\s*\n?\s*([A-Za-z_]\w*)", text, re.I)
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


def _int_after(text: str, *patterns: str) -> Optional[int]:
    for pat in patterns:
        m = re.search(pat, text, re.I)
        if m:
            return int(m.group(1))
    return None


def _has(text: str, *subs: str) -> bool:
    low = text.lower()
    return any(s.lower() in low for s in subs)


# ============================================================ square_wave
def _try_square_wave(text: str, top: str, ins, outs) -> Optional[str]:
    if "square wave" not in text.lower() and "square_wave" not in text.lower():
        return None
    inames = _names(ins)
    onames = _names(outs)
    if "clk" not in inames:
        return None
    if set(inames) != {"clk", "freq"} or outs != [("wave_out", 1)]:
        return None
    fw = _width_of(ins, "freq")
    cm = re.search(r"\breg\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*count\b", text)
    from _reset_input_semantics import event_declarations
    if not fw or not cm or abs(int(cm[1]) - int(cm[2])) + 1 != fw:
        return None
    if {e["edge"] for e in event_declarations(text, clock_name="clk") if e["name"] == "clk"} != {"posedge"}:
        return None
    if any(set(re.findall(rf"\binitial\s+{name}\s*=\s*(\d+)\b", text, re.I)) != {"0"} for name in ("count", "wave_out")):
        return None
    if not re.search(r"count\s*==\s*freq\s*-\s*1\s*:\s*count\s*=\s*0\s*,\s*wave_out\s*=\s*~wave_out\s*;\s*otherwise\s*:\s*count\s*=\s*count\s*\+\s*1\s*,\s*wave_out\s+holds\b", text, re.I):
        return None
    body = [f"module {top} (",
            "    input            clk,",
            f"    input  [{fw-1}:0]     freq,",
            "    output reg       wave_out",
            ");",
            f"    reg [{fw-1}:0] count;",
            "    initial begin",
            "        count = 0;",
            "        wave_out = 0;",
            "    end",
            "    always @(posedge clk) begin",
            "        if (count == freq - 1) begin",
            "            count    <= 0;",
            "            wave_out <= ~wave_out;",
            "        end else begin",
            "            count <= count + 1;",
            "        end",
            "    end",
            "endmodule"]
    return "\n".join(body) + "\n"


# ============================================================ clock generator
def _try_clkgenerator(text: str, top: str, ins, outs) -> Optional[str]:
    if "clock generator" not in text.lower() and "clkgenerator" not in text.lower():
        return None
    if ins or outs != [("clk", 1)]:
        return None
    if re.search(r"\b(?:real|realtime)\s+PERIOD\b", text, re.I):
        return None
    period = _int_after(text, r"PERIOD\s*=\s*(\d+)(?=\s*(?:[;,)]|\.(?:\s|$)|$))")
    phases = set(re.findall(r"\binitial\s+clk\s*=\s*([01])\b", text, re.I))
    if period is None or period < 2 or len(phases) != 1 or not re.search(r"#\s*\(\s*PERIOD\s*/\s*2\s*\)\s*clk\s*=\s*~clk", text):
        return None
    phase = phases.pop()
    body = [f"module {top} (",
            "    output reg clk",
            ");",
            f"    parameter PERIOD = {period};",
            f"    initial clk = {phase};",
            "    always begin",
            "        #(PERIOD/2) clk = ~clk;",
            "    end",
            "endmodule"]
    return "\n".join(body) + "\n"


# ============================================================ dispatcher
_SHAPES = [_try_square_wave, _try_clkgenerator]


def synth(prompt_text: str, top: str = _DEFAULT_TOP) -> Optional[str]:
    """Parse the generator / synchronizer prompt and EMIT RTL, or None (SKIP).

    `top` is used verbatim; when it is the caller default ("TopModule") the
    prompt's 'Module name:' token is used instead. Returns None on any §4.05
    ambiguity (unstated waveform shape/period/toggle rule, under-specified
    CDC/FIFO protocol, missing interface) so the runner falls through to LLM
    authoring.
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
        print("// SKIP: signal_gen_synth declined (no matching shape / §4.05 ambiguity)",
              file=sys.stderr)
        return 2
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
