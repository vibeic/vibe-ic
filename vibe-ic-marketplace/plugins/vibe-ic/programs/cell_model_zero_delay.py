#!/usr/bin/env python3
"""Remove the delays of Verilog gate and switch primitives from a cell model
handed to Fault's stuck-at fault simulation.

Fault's fault-simulation testbench is a zero-delay comparator: it forces one
fault, waits ONE time unit and compares the faulty copy with the good copy
(`force; #1; if (difference) ...`), and it compiles without `-gspecify`, so
specify-block delays are ignored. A cell model whose primitives carry their own
delays (`buf #1`, `bufif1 #1`, ...) moves a fault effect past that single
step: the comparison runs before the effect arrives and the fault is booked as
undetected although the vectors detect it. Standard-cell models normally keep
their delays in specify blocks; I/O pad models often put them on the
primitives (a `buf #1` input path, a `bufif1 #1` output driver). Every fault
seen only at a primary output behind such an output driver is then lost.

Only the delay is removed. The logic, the drive strengths, specify blocks,
`timescale directives and module parameter overrides are left as they are, so
a library without primitive delays comes back byte for byte.
"""
import json
import re
import sys
from pathlib import Path

PRIMITIVES = ("and", "nand", "or", "nor", "xor", "xnor", "buf", "not",
              "bufif0", "bufif1", "notif0", "notif1",
              "nmos", "pmos", "rnmos", "rpmos", "cmos", "rcmos",
              "tranif0", "tranif1", "rtranif0", "rtranif1")
_NUMBER = r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
_DELAY = rf"#\s*(?:{_NUMBER}|\([^()]*\)|[A-Za-z_]\w*)"
_STRENGTH = r"\(\s*(?:supply|strong|pull|weak|highz)[01]\s*,\s*(?:supply|strong|pull|weak|highz)[01]\s*\)"
_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def _strip(text, pattern):
    count = 0

    def repl(match):
        nonlocal count
        count += 1
        return match.group("head")

    return pattern.sub(repl, text), count


def zero_delay(text):
    """Return (text without primitive delays, number of delays removed)."""
    # Comments are blanked to the same length for matching, so a delay inside a
    # comment is never counted and offsets stay valid for the real text.
    masked = _COMMENTS.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    udps = set(re.findall(r"^\s*primitive\s+([A-Za-z_]\w*)", masked, re.M))
    gate = "|".join(PRIMITIVES)
    patterns = [
        # gate or switch primitive, optional drive strength, then the delay
        re.compile(rf"(?P<head>(?:^|(?<=;))\s*(?:{gate})\b\s*(?:{_STRENGTH}\s*)?){_DELAY}\s*", re.M),
        # continuous assignment delay
        re.compile(rf"(?P<head>(?:^|(?<=;))\s*assign\b\s*(?:{_STRENGTH}\s*)?){_DELAY}\s*", re.M),
    ]
    if udps:
        # user-defined primitive instance: numeric delays only, so a module
        # parameter override `name #(.P(v))` can never be touched
        names = "|".join(map(re.escape, sorted(udps)))
        patterns.append(re.compile(
            rf"(?P<head>(?:^|(?<=;))\s*(?:{names})\b\s*)#\s*(?:{_NUMBER}|\(\s*{_NUMBER}(?:\s*[,:]\s*{_NUMBER})*\s*\))\s*",
            re.M))
    total = 0
    for pattern in patterns:
        spans = [(m.start(), m.end(), m.group("head")) for m in pattern.finditer(masked)]
        if not spans:
            continue
        out, last = [], 0
        for start, end, head in spans:
            out.append(text[last:start])
            out.append(text[start:start + len(head)])
            out.append(" ")
            last = end
        out.append(text[last:])
        text = "".join(out)
        masked = _COMMENTS.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
        total += len(spans)
    return text, total


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: cell_model_zero_delay.py MODEL.v REPORT.json", file=sys.stderr)
        return 2
    model, report = Path(argv[0]), Path(argv[1])
    text = model.read_text(errors="replace")
    stripped, removed = zero_delay(text)
    if removed:
        model.write_text(stripped)
    report.write_text(json.dumps({"model": str(model), "primitive_delays_removed": removed}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
