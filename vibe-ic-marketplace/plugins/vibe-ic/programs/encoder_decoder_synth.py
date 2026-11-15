#!/usr/bin/env python3
"""Emit input-specified priority encoder structures, or return None."""
from __future__ import annotations

import math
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
def _is_priority_encoder_prose(text: str) -> bool:
    """True iff the prose describes a priority encoder / first-set-bit position.

    Requires an explicit priority-encoder signature. We do NOT fire on a bare
    'encoder' / 'select' / 'position' token, which can describe other functions.
    """
    t = text.lower()
    if re.search(r"\bpriority\s+encoder\b", t):
        return True
    # "report/output the position of the first 1 bit" style, without the words
    # "priority encoder" — still a priority encoder if it asks for the position
    # of the first/first-set bit in a vector.
    if re.search(
        r"\bposition\s+of\s+the\s+(?:lowest|least[-\s]significant)\b.{0,40}\bbit\b",
        t,
    ) and re.search(r"\bbit\b.{0,30}\b(?:that\s+is\s+)?(?:1|one|high|set)\b", t):
        return True
    return False


def _has_disqualifying_function(text: str) -> bool:
    """True iff the prose is a DIFFERENT (non-priority-encoder) function => SKIP.

    Catches the near-miss families that also speak about bits/positions/select
    but are not an LSB-first priority encoder: multiplexers, decoders, demuxes,
    arbiters, barrel shifters, generic lookup tables, etc.
    """
    t = text.lower()
    return bool(
        re.search(
            r"\b(multiplexer|demultiplex|demux|arbiter|round[-\s]?robin|"
            r"barrel\s+shift|decoder|scancode|scan\s*code|shift\s+register|"
            r"state\s+machine|memory)\b",
            t,
        )
    )


def _direction_is_lsb_first(text: str):
    """Return True (LSB-first), False (MSB-first), or None (unstated/ambiguous)."""
    t = text.lower()
    lsb = bool(
        re.search(
            r"\b(?:lowest|least[-\s]significant)\b.{0,40}\bbit\b", t
        )
        or re.search(r"\bleast[-\s]significant\b", t)
    )
    msb = bool(
        re.search(
            r"\b(?:last|highest|most[-\s]significant)\b.{0,40}\bbit\b", t
        )
        or re.search(r"\bmost[-\s]significant\b", t)
        or re.search(r"\bhighest\s+(?:set\s+)?bit\b", t)
    )
    if lsb and not msb:
        return True
    if msb and not lsb:
        return False
    return None  # neither stated, or BOTH appear (contradictory) -> ambiguous


def _zero_default_is_zero(text: str):
    """Return True iff the all-zero input default is unambiguously stated as 0.

    Returns True  : an explicit "if no bits set / input is zero -> output zero".
    Returns False : an explicit zero-input default that is NOT zero (e.g. a
                    separate valid flag is the actual signal, or all-ones).
    Returns None  : the zero-input behavior is not stated at all -> ambiguous.

    The output value ("zero") may appear EITHER BEFORE the condition ("report
    zero if the input has no bits high") OR AFTER it ("if none of the bits are
    high, output zero"), so we scan a window on BOTH sides of the matched
    all-zero condition rather than only the trailing sentence.
    """
    t = text.lower()
    # Find the all-zero / no-bits-set input condition (the trigger).
    zero_cond = re.search(
        r"(?:input\s+(?:vector\s+)?(?:is\s+)?(?:all\s+)?(?:zero|0)\b"
        r"|none\s+of\s+the\s+input\s+bits?\s+are\s+(?:high|1|set)"
        r"|no\s+bits?\s+(?:that\s+are\s+)?(?:high|set|1)"
        r"|(?:vector|input)\s+has\s+no\s+bits?\s+(?:that\s+are\s+)?(?:high|set|1))",
        t,
    )
    if not zero_cond:
        return None
    # Window spanning ~90 chars on each side of the condition — wide enough to
    # catch a "report zero ..." that precedes it or an "output zero" that
    # follows it, but narrow enough not to scoop in unrelated prose.
    lo = max(0, zero_cond.start() - 90)
    hi = min(len(t), zero_cond.end() + 90)
    window = t[lo:hi]
    # A competing NON-zero default explicitly stated for the all-zero input:
    #   - a separate validity flag is the real signal, or all-ones output.
    if re.search(r"\ball\s+(?:1s|ones)\b", window) and not re.search(
        r"\b(?:report|output|outputs?)\s+(?:0|zero)\b", window
    ):
        return False
    # Did the prose name "zero" / "0" as the OUTPUT for the all-zero input?
    says_zero = bool(
        re.search(r"\b(?:report|output|outputs?|return|set\s+.{0,20}?to)\s+"
                  r"(?:a\s+)?(?:0|zero)\b", window)
        or re.search(r"\b(?:0|zero)\b.{0,40}?\bif\b", window)  # "report zero if..."
    )
    if says_zero:
        return True
    return None


# --------------------------------------------------------------------------- #
# the solver                                                                  #
# --------------------------------------------------------------------------- #
def synth(prompt_text: str, top: str = "TopModule"):
    if not _is_priority_encoder_prose(prompt_text):
        return None
    if _has_disqualifying_function(prompt_text):
        return None

    ins, outs = _pp.parse_ports(prompt_text)
    if len(ins) != 1 or len(outs) != 1:
        return None

    in_name, n = ins[0]
    out_name, w = outs[0]

    # A pure combinational priority encoder has no sequential / handshake ports.
    seq = {"clk", "clock", "rst", "reset", "rstn", "rst_n", "en", "enable",
           "load", "valid", "ready", "ack"}
    if in_name.lower() in seq or out_name.lower() in seq:
        return None

    # Structural widths must be definite and consistent with the behavior.
    if n < 2:
        return None                       # not a vector -> not an encoder
    if w < 1:
        return None
    expected_w = max(1, math.ceil(math.log2(n)))
    if w != expected_w:
        return None                       # interface contradicts stated behavior

    # DIRECTION: must be stated AND LSB-first.
    direction = _direction_is_lsb_first(prompt_text)
    if direction is not True:
        return None                       # MSB-first or unstated -> SKIP

    # ZERO-INPUT DEFAULT: must be stated AND zero.
    if _zero_default_is_zero(prompt_text) is not True:
        return None                       # unstated / non-zero default -> SKIP

    return _emit_casez_priority_encoder(top, in_name, n, out_name, w)


# --------------------------------------------------------------------------- #
# emitter                                                                      #
# --------------------------------------------------------------------------- #
def _decl(name: str, width: int, direction: str, reg: bool = False) -> str:
    kw = f"{direction} reg" if reg else direction
    if width == 1:
        return f"    {kw} {name}"
    return f"    {kw} [{width-1}:0] {name}"


def _emit_casez_priority_encoder(top, in_name, n, out_name, w):
    """Emit a width-robust LSB-first casez priority encoder with zero default."""
    lines = [
        "// program-SOLVED priority encoder (LSB-first, zero default); deterministic.",
        f"module {top} (",
        _decl(in_name, n, "input") + ",",
        _decl(out_name, w, "output", reg=True),
        ");",
        "    always @(*) begin",
        f"        casez ({in_name})",
        f"            default    : {out_name} = {w}'h0;",
    ]
    for k in range(n):
        bits = ["z"] * n
        bits[n - 1 - k] = "1"           # index 0 == MSB in the string layout
        pattern = "".join(bits)
        lines.append(f"            {n}'b{pattern}: {out_name} = {w}'d{k};")
    lines += [
        "        endcase",
        "    end",
        "endmodule",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--top", default="TopModule")
    a = ap.parse_args()
    rtl = synth(Path(a.prompt).read_text(errors="replace"), a.top)
    if rtl is None:
        print("SKIP: not an unambiguously-specified priority encoder",
              file=sys.stderr)
        sys.exit(1)
    print(rtl)
