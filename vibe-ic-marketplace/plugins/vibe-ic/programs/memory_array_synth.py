#!/usr/bin/env python3
"""Emit input-specified complete combinational ROM structures, or return None."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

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
    """(ins, outs) via the shared bridge->parser chain. ([],[]) if unreadable."""
    if _bridge is None or _pp is None:
        return [], []
    return _pp.parse_ports(_bridge.bridge_prompt(text))


def _width_of(ports: List[Port], name: str) -> Optional[int]:
    for n, w in ports:
        if n == name:
            return w
    return None


def _has(text: str, *subs: str) -> bool:
    low = text.lower()
    return any(s.lower() in low for s in subs)


# --- STRUCTURAL role identification (chip-AGNOSTIC, name-free) ------------------


def _find_role(ports: List[Port], *name_patterns: str,
               width=None) -> Optional[Port]:
    """First port whose name matches ANY of `name_patterns` (regex, case-insens)
    and (optionally) satisfies the width predicate. Role-based, not exact-set."""
    rx = [re.compile(p, re.I) for p in name_patterns]
    for n, w in ports:
        if width is not None and not width(w):
            continue
        if any(r.search(n) for r in rx):
            return (n, w)
    return None


# ============================================================ ROM
_HEX_LIT_RE = re.compile(r"(\d+)'h([0-9A-Fa-f_]+)")


def _try_rom(text: str, top: str, ins, outs) -> Optional[str]:
    if not _has(text, "ROM", "read-only memory"):
        return None
    # STRUCTURAL: a single address input + a single data output, contents enumerated.
    addr = _find_role(ins, r"addr", r"address")
    dout = _find_role(outs, r"dout", r"data_out", r"q\b", r"read_data")
    if addr is None or dout is None or len(ins) != 1 or len(outs) != 1:
        return None
    aw = _width_of(ins, addr[0])
    dw = _width_of(outs, dout[0])
    if aw is None or dw is None:
        return None
    addr_n, dout_n = addr[0], dout[0]
    # literals tied to a contiguous range "locations 0 through K". We require BOTH
    # the range phrase and exactly (K+1) data literals of the output width.
    rng = re.search(r"locations?\s+(\d+)\s+through\s+(\d+)", text, re.I)
    lits = [(int(b), int(v.replace("_", ""), 16))
            for b, v in _HEX_LIT_RE.findall(text)]
    data_lits = [val for bits, val in lits if bits == dw]
    if not rng or not data_lits:
        return None
    lo, hi = int(rng.group(1)), int(rng.group(2))
    if hi - lo + 1 != len(data_lits):
        return None  # contents under-/over-specified -> SKIP, never fabricate
    depth = 2 ** aw
    if lo != 0 or hi != depth - 1 or not re.search(r"combinational|asynchronous\s+read", text, re.I):
        return None
    body = [f"module {top} (",
            f"    input      [{aw-1}:0] {addr_n},",
            f"    output reg [{dw-1}:0] {dout_n}",
            ");",
            f"    reg [{dw-1}:0] mem [0:{depth-1}];",
            "    initial begin"]
    for i, val in enumerate(data_lits):
        body.append(f"        mem[{lo+i}] = {dw}'h{val:0{(dw+3)//4}X};")
    body.append("    end")
    body.append("    always @(*) begin")
    body.append(f"        {dout_n} = mem[{addr_n}];")
    body.append("    end")
    body.append("endmodule")
    return "\n".join(body) + "\n"


# ============================================================ dispatcher
_SHAPES = [_try_rom]


def synth(prompt_text: str, top: str = _DEFAULT_TOP) -> Optional[str]:
    """Parse the register-array memory prompt and EMIT RTL, or None (SKIP).

    `top` is used verbatim; when it is the caller default ("TopModule") the
    prompt's 'Module name:' token is used instead. Returns None on any §4.05
    ambiguity (unenumerated ROM contents, under-specified dims, unstated stack
    direction / field layout, missing interface) so the runner falls through to
    LLM authoring.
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
        print("// SKIP: memory_array_synth declined (no matching shape / §4.05 ambiguity)",
              file=sys.stderr)
        return 2
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
