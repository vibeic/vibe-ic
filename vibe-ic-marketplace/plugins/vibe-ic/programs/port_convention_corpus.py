#!/usr/bin/env python3
"""Input-derived optional-handshake and explicit interface-order helpers.

Named connections retain input identifiers; positional ordering requires an
explicit caller-provided policy. No class or consumer creates an interface.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

# ── Part 1: optional handshake corpus ───────────────────────────────────

# Conventional downstream-ready / result-consumed INPUT names. If any of these
# (or the *_ready / *ready pattern) is already a port, the handshake exists.
_DOWNSTREAM_READY_NAMES = frozenset({
    "ready", "out_ready", "res_ready", "result_ready", "downstream_ready",
    "output_ready", "tready", "m_ready", "consumed", "out_rdy", "rdy",
})

# Prose hints that a downstream-consume / back-pressure handshake is implied.
# UNAMBIGUOUS handshake / back-pressure terminology ONLY (ORGANIC #520 reopen
# rounds 2-3 / #511 no-leak). This inference is a Bucket-C judgement, so the
# precision/recall trade is deliberately biased HARD toward conservatism: an
# OVER-fire grafts a spurious port that breaks a clean POSITIONAL testbench
# (real harm), whereas an UNDER-fire merely declines to rescue one case (safe).
# Therefore NO bare verb (`consumes`, `accepts`), NO bare architectural noun
# (`flow control`, `downstream block`) — every pattern below names an explicit
# ready/consumed HANDSHAKE event, not mere data movement.
_DOWNSTREAM_FLOW_HINTS = (
    # "back-pressure" is the one word that is essentially always a flow-control
    # handshake mechanism (even "the design uses back-pressure" implies one).
    r"\bback[\s-]?pressure\b",
    # "ready to accept" ONLY in a downstream/consumer context, or about the
    # produced result — NOT the capability sense ("ready to accept commands /
    # input after power-up", which is module state, not a handshake).
    r"\b(?:downstream|consumer|sink|receiver)\b[^.\n]{0,25}\bready to accept\b",
    r"\bready to accept\b[^.\n]{0,12}\b(?:the\s+)?"
    r"(?:result|output|data|word|sample|token)\b",
    # COMPLETION handshake on the produced result — past-perfect "has been
    # consumed/taken/accepted" AND a downstream/consumer agent (so a benign
    # pipeline "result has been accepted into the pipeline" does NOT fire).
    r"\bresults?\s+(?:has|have)\s+been\s+(?:consumed|taken|accepted)\b"
    r"[^.\n]{0,25}\b(?:by\s+(?:the\s+)?)?(?:downstream|consumer|sink|receiver)\b",
    r"\bresults?\s+(?:has|have)\s+been\s+(?:consumed|taken|accepted)\s+downstream\b",
    # "awaits downstream readiness" — a BLOCKING wait on the downstream =
    # back-pressure ("awaits", not the ambiguous bare "is ready").
    r"\bawait(?:s|ing)?\s+(?:the\s+)?(?:downstream|consumer|sink)\s+"
    r"(?:to\s+be\s+)?read(?:y|iness)\b",
    # "stall until/when ... ready/back-pressure" — an explicit pipeline stall.
    r"\bstall(?:s|ed|ing)?\s+(?:until|when)\b[^.\n]{0,30}"
    r"\b(?:ready|not ready|back[\s-]?pressure)\b",
)
# DELIBERATELY EXCLUDED (ORGANIC #520 reopen rounds 4-5) — these read like a
# handshake but over-fire on common benign IC prose, and an OVER-fire grafts a
# spurious port that breaks a clean POSITIONAL testbench (an UNDER-fire is safe):
#   * bare "flow control"   — ambiguous timing/architectural vs back-pressure.
#   * "X is ready"          — capability/state ("the receiver is ready to
#                             capture on the rising edge"), not signal assertion.
#   * "result is read"      — passive data movement ("the result is read from
#                             the output port"), not a completion handshake.
# The conservative set above fires only on terms that essentially never appear
# in non-handshake prose.

# The single most conventional optional-ready spelling + its graceful default.
_CANONICAL_READY_NAME = "ready"
_GRACEFUL_READY_DEFAULT = "1'b1"   # unconnected → always ready


@dataclass
class HandshakePort:
    name: str
    direction: str        # "input"
    graceful_default: str  # value used when the port is left unconnected
    effective_wire: str   # internal name carrying the degraded value


def _has_ready_port(existing_ports: List[str]) -> bool:
    low = {p.lower() for p in existing_ports}
    if low & _DOWNSTREAM_READY_NAMES:
        return True
    return any(re.search(r"(?:^|_)r(?:ea)?dy$", p.lower()) for p in low)


def prose_has_downstream_flow(prose: str) -> bool:
    text = prose.lower()
    return any(re.search(pat, text) for pat in _DOWNSTREAM_FLOW_HINTS)


def infer_optional_handshake(prose: str,
                             existing_ports: List[str]
                             ) -> Optional[HandshakePort]:
    """Return a CANDIDATE conventional optional handshake input, or None.

    ADVISORY ONLY (ORGANIC #520 reopen — the binding "positional regress"
    guard). Detecting a handshake from PROSE is a Bucket-C judgement: no regex
    cleanly separates a real back-pressure handshake from capability/
    architectural prose ("the module is ready to accept commands after
    power-up"). Because an OVER-fire that AUTO-GRAFTS a port would break a clean
    POSITIONAL testbench (a clean N-port design suddenly has N+1 ports), the
    contract is: this function only SURFACES a candidate for the spec-to-rtl
    author's judgement — the runner must NOT auto-graft the returned port onto a
    design whose port set is already fully prose-specified. (It is deliberately
    NOT wired into any runner emit path, unlike the deterministic, collision-
    safe leaf-typo emitter.) The hint set is kept maximally conservative so the
    candidate is rarely spurious, but the final include/exclude decision is the
    author's, reading the actual design intent — not a keyword.

    Fires ONLY when the prose carries a strong downstream-consume / back-
    pressure hint AND no equivalent ready input already exists."""
    if _has_ready_port(existing_ports):
        return None
    if not prose_has_downstream_flow(prose):
        return None
    return HandshakePort(
        name=_CANONICAL_READY_NAME,
        direction="input",
        graceful_default=_GRACEFUL_READY_DEFAULT,
        effective_wire=f"{_CANONICAL_READY_NAME}_eff",
    )


def graceful_handshake_idiom(hs: HandshakePort) -> str:
    """RTL idiom giving the optional handshake input a graceful default when the
    TB leaves it unconnected (undriven → x/z → default). Use `<name>_eff`
    internally instead of the raw port."""
    return (f"    // Optional handshake (#520): graceful-degrade — an "
            f"unconnected {hs.name} defaults to {hs.graceful_default}.\n"
            f"    wire {hs.effective_wire} = "
            f"(({hs.name} === 1'bx) || ({hs.name} === 1'bz)) ? "
            f"{hs.graceful_default} : {hs.name};")


# ── Part 2: genre-conventional port ordering ────────────────────────────

# Per-IC-class positional ordering policy. Keys are ic_class names (or coarse
# genre tags); the value is a policy tag consumed by `order_ports`.
def _is_clock(name: str) -> bool:
    return name.lower() in {"clk", "clock", "clk_i", "clock_i", "clk_in"}


def _is_reset(name: str) -> bool:
    n = name.lower()
    return n in {"rst", "reset", "rst_n", "rstn", "reset_n", "resetn",
                 "arst", "areset", "arst_n", "nrst", "nreset", "resetb"}


def order_ports(ports: List[Tuple[str, str, str]],
                policy: str) -> List[Tuple[str, str, str]]:
    """Reorder (direction, width, name) tuples by an explicit input convention. PURE
    reorder — never adds / drops / renames a port; relative order is preserved
    within each group (stable)."""
    outs = [p for p in ports if p[0] == "output"]
    inouts = [p for p in ports if p[0] == "inout"]
    ins = [p for p in ports if p[0] == "input"]
    if policy == "outputs_clk_reset_inputs":
        clks = [p for p in ins if _is_clock(p[2])]
        rsts = [p for p in ins if _is_reset(p[2])]
        other_in = [p for p in ins
                    if not _is_clock(p[2]) and not _is_reset(p[2])]
        return outs + clks + rsts + other_in + inouts
    if policy == "outputs_first":
        return outs + ins + inouts
    return list(ports)


_PARAM_NOT_FOUND_RE = re.compile(
    r"parameter\s+[`'\"]?([A-Za-z_]\w*)[`'\"]?\s+not\s+found\s+in\b",
    re.IGNORECASE)

# A `// comment` or `/* */` block, and a "..." string — stripped before scanning
# a TB so a `parameter X` token inside a doc comment / $display string is never
# mis-parsed.
_PCC_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"')


def _strip_v(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"//[^\n]*", "", text)
    return _PCC_STRING_RE.sub('""', text)


def iverilog_param_not_found(error_text: str) -> List[str]:
    """Return the ordered, de-duplicated list of parameter names iverilog reports
    as `parameter `X' not found in `<inst>'` in `error_text`. Empty list when the
    error text carries no such line. chip-AGNOSTIC: keys on the iverilog error
    grammar only — never on a design/parameter SKU."""
    seen: List[str] = []
    for m in _PARAM_NOT_FOUND_RE.finditer(error_text or ""):
        nm = m.group(1)
        if nm not in seen:
            seen.append(nm)
    return seen


def error_is_only_param_not_found(error_text: str) -> bool:
    """True iff EVERY iverilog `error:` line in `error_text` is a
    `parameter `X' not found` line (and at least one such line exists). The §4.05
    gate that keeps the param-injection retry from firing when the candidate ALSO
    has a genuine compile bug: a mixed error set is NOT auto-normalized — the
    candidate's own error stays a model FAIL. chip-AGNOSTIC: error grammar only."""
    err_lines = [ln for ln in (error_text or "").splitlines()
                 if re.search(r"\berror\b\s*:", ln, re.IGNORECASE)]
    if not err_lines:
        return False
    return all(_PARAM_NOT_FOUND_RE.search(ln) for ln in err_lines)


def main(argv=None) -> int:  # pragma: no cover — thin CLI for manual use
    import argparse
    import json
    ap = argparse.ArgumentParser(
        description="Port interface helpers: input-derived optional-handshake inference.")
    ap.add_argument("--prose", default="", help="design prose (handshake hint)")
    ap.add_argument("--ports", nargs="*", default=[],
                    help="existing port names")
    args = ap.parse_args(argv)
    hs = infer_optional_handshake(args.prose, args.ports)
    print(json.dumps({
        "optional_handshake": (None if hs is None else hs.__dict__),
    }, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
