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

WHEN REMOVING A DELAY CANNOT CHANGE A RESULT. Stuck-at grading compares
settled values. In a module whose primitives form a network WITHOUT feedback
(every net is a function of the module's inputs through the primitives), the
settled value of every net, with its drive strength, is the same whatever the
delays are: strength resolution (strong/pull/weak, rnmos/rpmos strength
reduction, pull devices) does not depend on time. Delays only shape the
transient. So delays are removed ONLY in such modules. A module is left
exactly as it is when it holds anything whose settled state can depend on
timing: a feedback loop through primitives or assignments (latch, bus keeper,
ring oscillator), a sequential user-defined primitive, or a bidirectional
switch (tran/rtran/tranif*, which makes the network undirected). Specify
blocks, `timescale, drive strengths and parameter overrides are never touched,
and a library without primitive delays comes back byte for byte.
"""
import json
import re
import sys
from pathlib import Path

GATES = ("and", "nand", "or", "nor", "xor", "xnor")
BUFS = ("buf", "not")                       # n outputs then 1 input
CONTROLLED = ("bufif0", "bufif1", "notif0", "notif1",
              "nmos", "pmos", "rnmos", "rpmos", "cmos", "rcmos")
SWITCHES = ("tran", "rtran", "tranif0", "tranif1", "rtranif0", "rtranif1")
PRIMITIVES = GATES + BUFS + CONTROLLED + SWITCHES
_NUMBER = r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
_DELAY = rf"#\s*(?:{_NUMBER}|\([^()]*\)|[A-Za-z_]\w*)"
_STRENGTH = r"\(\s*(?:supply|strong|pull|weak|highz)[01]\s*,\s*(?:supply|strong|pull|weak|highz)[01]\s*\)"
_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_IDENT = re.compile(r"\\\S+|[A-Za-z_][\w$]*(?:\s*\[[^\]]*\])?")
_KEYWORDS = {f"{s}{v}" for s in ("supply", "strong", "pull", "weak", "highz") for v in "01"}


def _mask(text):
    """Comments blanked to the same length, so offsets stay valid for the real text."""
    return _COMMENTS.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def _nets(expr):
    return [n.replace(" ", "") for n in _IDENT.findall(expr) if n not in _KEYWORDS]


def _sequential_udps(masked):
    """UDP names whose table has a current-state column (two ':' in an entry)."""
    seq = set()
    for m in re.finditer(r"\bprimitive\s+([A-Za-z_]\w*)(.*?)\bendprimitive\b", masked, re.S):
        table = re.search(r"\btable\b(.*?)\bendtable\b", m.group(2), re.S)
        if table and any(row.count(":") >= 2 for row in table.group(1).split(";")):
            seq.add(m.group(1))
    return seq


def _instances(body, names):
    """(keyword, [terminal expressions], span start, span end) of each primitive instance."""
    pattern = re.compile(
        rf"(?:^|(?<=;))\s*(?P<kw>{'|'.join(map(re.escape, names))})\b\s*(?:{_STRENGTH}\s*)?(?:{_DELAY}\s*)?"
        r"(?:[A-Za-z_][\w$]*\s*)?\((?P<terms>[^;]*)\)\s*;", re.M)
    for m in pattern.finditer(body):
        terms, depth, cur = [], 0, ""
        for ch in m.group("terms"):
            if ch == "," and depth == 0:
                terms.append(cur)
                cur = ""
                continue
            depth += ch == "("
            depth -= ch == ")"
            cur += ch
        terms.append(cur)
        yield m.group("kw"), terms


def combinational_reason(body, udps, seq_udps):
    """None if the module's primitive network has no feedback, no sequential UDP
    and no bidirectional switch; else the reason it is left untouched."""
    edges = {}
    for kw, terms in _instances(body, PRIMITIVES + tuple(sorted(udps))):
        if kw in SWITCHES:
            return f"bidirectional switch {kw}"
        if kw in seq_udps:
            return f"sequential primitive {kw}"
        if kw in BUFS:
            outs, ins = terms[:-1], terms[-1:]
        else:
            outs, ins = terms[:1], terms[1:]
        for o in outs:
            for net in _nets(o):
                edges.setdefault(net, set()).update(n for i in ins for n in _nets(i))
    for lhs, rhs in re.findall(r"(?:^|(?<=;))\s*assign\b([^=;]*)=([^;]*);", body, re.M):
        for net in _nets(lhs):
            edges.setdefault(net, set()).update(_nets(rhs))
    state, stack = {}, []
    for start in edges:
        if state.get(start):
            continue
        stack.append((start, iter(edges.get(start, ()))))
        state[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
            elif state.get(nxt) == 1:
                return f"feedback through net {nxt}"
            elif not state.get(nxt):
                state[nxt] = 1
                stack.append((nxt, iter(edges.get(nxt, ()))))
    return None


def zero_delay(text, report=None):
    """Return (text without primitive delays in feedback-free combinational
    modules, number of delays removed). `report`, a dict, receives the modules
    left untouched and why."""
    masked = _mask(text)
    udps = set(re.findall(r"^\s*primitive\s+([A-Za-z_]\w*)", masked, re.M))
    seq_udps = _sequential_udps(masked)
    gate = "|".join(PRIMITIVES)
    patterns = [
        re.compile(rf"(?P<head>(?:^|(?<=;))\s*(?:{gate})\b\s*(?:{_STRENGTH}\s*)?){_DELAY}\s*", re.M),
        re.compile(rf"(?P<head>(?:^|(?<=;))\s*assign\b\s*(?:{_STRENGTH}\s*)?){_DELAY}\s*", re.M),
    ]
    if udps:
        names = "|".join(map(re.escape, sorted(udps)))
        # numeric delays only, so a module parameter override `name #(.P(v))` is never touched
        patterns.append(re.compile(
            rf"(?P<head>(?:^|(?<=;))\s*(?:{names})\b\s*)#\s*(?:{_NUMBER}|\(\s*{_NUMBER}(?:\s*[,:]\s*{_NUMBER})*\s*\))\s*",
            re.M))
    spans = []
    for module in re.finditer(r"\bmodule\s+(\\?\S+?)\b.*?\bendmodule\b", masked, re.S):
        body = module.group(0)
        found = [(module.start() + m.start(), module.start() + m.end(), len(m.group("head")))
                 for pattern in patterns for m in pattern.finditer(body)]
        if not found:
            continue
        reason = combinational_reason(body, udps, seq_udps)
        if reason:
            if report is not None:
                report.setdefault("modules_left_with_delays", {})[module.group(1)] = reason
            continue
        spans.extend(found)
    out, last = [], 0
    for start, end, head in sorted(spans):
        out.append(text[last:start + head])
        out.append(" ")
        last = end
    out.append(text[last:])
    return "".join(out), len(spans)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: cell_model_zero_delay.py MODEL.v REPORT.json", file=sys.stderr)
        return 2
    model, report_path = Path(argv[0]), Path(argv[1])
    text = model.read_text(errors="replace")
    report = {"model": str(model)}
    stripped, removed = zero_delay(text, report)
    if removed:
        model.write_text(stripped)
    report["primitive_delays_removed"] = removed
    report_path.write_text(json.dumps(report) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
