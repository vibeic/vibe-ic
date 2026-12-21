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
transient.

CLOSED-WORLD ADMISSION. A module is changed only when EVERY item in it is one
this program models, and the modelled items then form a network without
feedback:
  - port and net declarations (input/output/inout, wire/tri/supply0/supply1)
    with no initializer, no net delay and no array dimension;
  - single gate, switch-free primitive or combinational user-defined primitive
    instances, without attribute, instance array or macro, whose delay is a
    number, an identifier, or one parenthesised list of (min:typ:max) values;
  - single-target continuous assignments whose right side is a plain
    expression (nets, constants, operators, concatenation);
  - specify blocks and conditional/timescale/cell compiler directives.
Anything else - trireg and the other charge or wired net types, net
declaration assignments, comma lists of assignments or instances, instances of
other modules, always/initial/generate blocks, parameters, functions, a macro
or a delay it cannot parse, a sequential user-defined primitive, a
bidirectional switch, feedback - keeps the module byte for byte, and the
report names it with the reason. Specify blocks, `timescale, drive strengths
and parameter overrides are never touched, and a library without primitive
delays comes back byte for byte.
"""
import json
import re
import sys
from pathlib import Path

GATES = ("and", "nand", "or", "nor", "xor", "xnor")      # 1 output, inputs
BUFS = ("buf", "not")                                    # outputs, 1 input
CONTROLLED = ("bufif0", "bufif1", "notif0", "notif1",
              "nmos", "pmos", "rnmos", "rpmos")          # output, data, control
CMOS = ("cmos", "rcmos")                                 # output, data, n-control, p-control
PULLS = ("pullup", "pulldown")                           # outputs only, no delay
SWITCHES = ("tran", "rtran", "tranif0", "tranif1", "rtranif0", "rtranif1")
PRIMITIVES = GATES + BUFS + CONTROLLED + CMOS + PULLS + SWITCHES
NET_TYPES = ("wire", "tri", "supply0", "supply1")
DIRECTIONS = ("input", "output", "inout")
# directives that neither define text nor change a value; conditionals keep
# both branches in the analysis, which can only add edges
DIRECTIVES = {"timescale", "celldefine", "endcelldefine", "default_nettype", "resetall",
              "ifdef", "ifndef", "elsif", "else", "endif", "suppress_faults", "nosuppress_faults",
              "enable_portfaults", "disable_portfaults", "delay_mode_distributed", "delay_mode_path",
              "delay_mode_unit", "delay_mode_zero"}

_WORD = r"(?<![\w$\\])"                                  # keyword start, not inside an identifier
_ID = r"(?:\\\S+|[A-Za-z_][\w$]*)"
_NUMBER = r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
_VALUE = rf"(?:{_NUMBER}|[A-Za-z_][\w$]*)"
_MTM = rf"{_VALUE}(?:\s*:\s*{_VALUE}\s*:\s*{_VALUE})?"
_DELAY = re.compile(rf"#\s*(?:{_VALUE}|\(\s*{_MTM}(?:\s*,\s*{_MTM}){{0,2}}\s*\))")
_NMTM = rf"{_NUMBER}(?:\s*:\s*{_NUMBER}\s*:\s*{_NUMBER})?"
# numeric only, so a module parameter override `name #(.P(v))` never reads as a delay
_UDP_DELAY = re.compile(rf"#\s*(?:{_NUMBER}|\(\s*{_NMTM}(?:\s*,\s*{_NMTM})?\s*\))")
_S = r"(?:supply|strong|pull|weak|highz)[01]"
_STRENGTH = re.compile(rf"\(\s*{_S}\s*,\s*{_S}\s*\)")
_PULL_STRENGTH = re.compile(rf"\(\s*{_S}\s*(?:,\s*{_S}\s*)?\)")
_RANGE = r"\[\s*\d+\s*:\s*\d+\s*\]"
_IDLIST = rf"{_ID}(?:\s*,\s*{_ID})*"
_PORT_DECL = re.compile(rf"(?:{'|'.join(DIRECTIONS)})(?:\s+(?:{'|'.join(NET_TYPES)}))?(?:\s+signed)?\s*(?:{_RANGE})?\s*{_IDLIST}\s*\Z")
_NET_DECL = re.compile(rf"(?:{'|'.join(NET_TYPES)})(?:\s+signed)?\s*(?:{_RANGE})?\s*{_IDLIST}\s*\Z")
_TARGET = re.compile(rf"({_ID})\s*(?:\[\s*\d+\s*(?::\s*\d+\s*)?\])?\s*\Z")
_HEADER = re.compile(rf"(?:macro)?module\s+({_ID})\s*(?:\((?P<ports>[^()]*)\))?\s*\Z")
_HEADER_PORT = re.compile(rf"\s*(?:(?:{'|'.join(DIRECTIONS)})(?:\s+(?:{'|'.join(NET_TYPES)}))?(?:\s+signed)?\s*(?:{_RANGE})?\s*)?{_ID}\s*\Z")
_TOKEN = re.compile(r"\s+|(?P<lit>(?:\d+\s*)?'[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ?_]+|" + _NUMBER + r")"
                    rf"|(?P<id>{_ID})|(?P<op>===|!==|==|!=|&&|\|\||<<|>>|<=|>=|~&|~\||~\^|\^~|[~!&|^?:+\-*/%<>(){{}}\[\],])")
_KEYWORDS = set(PRIMITIVES + NET_TYPES + DIRECTIONS) | {
    "assign", "module", "endmodule", "macromodule", "always", "initial", "reg", "integer", "real", "time",
    "event", "parameter", "localparam", "defparam", "specparam", "genvar", "generate", "endgenerate",
    "function", "task", "begin", "end", "if", "else", "case", "for", "while", "fork", "trireg", "tri0",
    "tri1", "triand", "trior", "wand", "wor", "signed", "specify", "endspecify", "primitive", "table"}
_LEX = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:[^"\\\n]|\\.)*"|\\\S+', re.S)


class NotModelled(Exception):
    """A module item outside the modelled set; the message is the reason."""


def _mask(text):
    """Same-length copy for parsing: comments and string contents blanked, escaped
    identifiers kept but with characters that would split a statement neutralised."""
    def blank(m):
        s = m.group(0)
        if s.startswith("\\"):
            return "\\" + re.sub(r"[^\w$]", "_", s[1:])
        if s.startswith('"'):
            return '"' + " " * (len(s) - 2) + '"'
        return re.sub(r"[^\n]", " ", s)
    return _LEX.sub(blank, text)


def _blank(text, start, end):
    return text[:start] + re.sub(r"[^\n]", " ", text[start:end]) + text[end:]


def _base(name):
    return name.split("[")[0].strip().removeprefix("\\")


def _expression(expr):
    """Nets read by a plain expression; NotModelled for anything else."""
    nets, pos, depth = set(), 0, []
    previous = None
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m or m.end() == pos:
            raise NotModelled(f"expression not modelled: {expr.strip()[:60]}")
        pos = m.end()
        if m.lastgroup is None:
            continue
        token = m.group(0)
        if m.lastgroup == "id":
            if token in _KEYWORDS:
                raise NotModelled(f"keyword {token} in an expression")
            nets.add(token)
        elif m.lastgroup == "op":
            if token == "(" and previous == "id":
                raise NotModelled(f"function call in an expression: {expr.strip()[:60]}")
            if token in "([{":
                depth.append(token)
            elif token in ")]}":
                if not depth or "([{"[")]}".index(token)] != depth.pop():
                    raise NotModelled(f"unbalanced expression: {expr.strip()[:60]}")
            elif token == "," and (not depth or depth[-1] != "{"):
                raise NotModelled(f"comma outside a concatenation: {expr.strip()[:60]}")
        previous = m.lastgroup
    if depth or not expr.strip():
        raise NotModelled(f"expression not modelled: {expr.strip()[:60] or 'empty'}")
    return nets


def _target(term, what):
    m = _TARGET.match(term.strip())
    if not m:
        raise NotModelled(f"{what} is not a single net: {term.strip()[:60]}")
    return m.group(1).removeprefix("\\")


def _terminals(text):
    """Split the text after an instance's '(' at depth-0 commas; return (terms, rest after ')')."""
    terms, depth, cur = [], 0, ""
    for i, ch in enumerate(text):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                if ch != ")":
                    break
                terms.append(cur)
                return terms, text[i + 1:]
            depth -= 1
        elif ch == "," and depth == 0:
            terms.append(cur)
            cur = ""
            continue
        cur += ch
    raise NotModelled("unbalanced terminal list")


def _instance(kw, stmt, offset, udps, seq_udps):
    """Edges (output -> inputs) and the delay span of one primitive/UDP instance."""
    if kw in SWITCHES:
        raise NotModelled(f"bidirectional switch {kw}")
    if kw in seq_udps:
        raise NotModelled(f"sequential primitive {kw}")
    pos = len(kw)
    skip = lambda p: p + len(stmt[p:]) - len(stmt[p:].lstrip())
    pos = skip(pos)
    m = (_PULL_STRENGTH if kw in PULLS else _STRENGTH).match(stmt, pos)
    if m:
        pos = skip(m.end())
    span = None
    if stmt.startswith("#", pos):
        if kw in PULLS:
            raise NotModelled(f"delay on {kw}")
        m = (_DELAY if kw in PRIMITIVES else _UDP_DELAY).match(stmt, pos)
        if not m or not re.match(r"[\s(\\]|\Z", stmt[m.end():m.end() + 1]):
            raise NotModelled(f"delay it cannot parse: {stmt[pos:pos + 40].strip()}")
        span = (offset + pos, offset + m.end())
        pos = skip(m.end())
    m = re.compile(_ID).match(stmt, pos)
    if m and not stmt.startswith("(", pos):
        pos = skip(m.end())
        if stmt.startswith("[", pos):
            raise NotModelled(f"primitive instance array {kw} {m.group(0)}")
    if not stmt.startswith("(", pos):
        raise NotModelled(f"{kw} instance not modelled: {stmt.strip()[:60]}")
    terms, rest = _terminals(stmt[pos + 1:])
    if rest.strip().startswith(","):
        raise NotModelled(f"list of {kw} instances in one statement")
    if rest.strip():
        raise NotModelled(f"{kw} instance not modelled: {stmt.strip()[:60]}")
    if any(not t.strip() for t in terms):
        raise NotModelled(f"{kw} terminal list not modelled: {stmt.strip()[:60]}")
    n = len(terms)
    if kw in BUFS:
        ok, outs, ins = n >= 2, terms[:-1], terms[-1:]
    elif kw in PULLS:
        ok, outs, ins = n >= 1, terms, []
    elif kw in CONTROLLED:
        ok, outs, ins = n == 3, terms[:1], terms[1:]
    elif kw in CMOS:
        ok, outs, ins = n == 4, terms[:1], terms[1:]
    else:                                     # gates and combinational UDPs
        ok, outs, ins = n >= 2, terms[:1], terms[1:]
    if not ok:
        raise NotModelled(f"{kw} with {n} terminals")
    sources = set()
    for term in ins:
        sources |= {_base(net) for net in _expression(term)}
    return [(_target(o, f"{kw} output"), sources) for o in outs], span


def _assign(stmt, offset):
    pos = len("assign")
    skip = lambda p: p + len(stmt[p:]) - len(stmt[p:].lstrip())
    pos = skip(pos)
    m = _STRENGTH.match(stmt, pos)
    if m:
        pos = skip(m.end())
    span = None
    if stmt.startswith("#", pos):
        m = _DELAY.match(stmt, pos)
        if not m:
            raise NotModelled(f"delay it cannot parse: {stmt[pos:pos + 40].strip()}")
        span = (offset + pos, offset + m.end())
        pos = skip(m.end())
    lhs, eq, rhs = stmt[pos:].partition("=")
    if not eq or rhs.startswith("="):
        raise NotModelled(f"assign not modelled: {stmt.strip()[:60]}")
    depth = 0
    for ch in rhs:
        depth += ch in "([{"
        depth -= ch in ")]}"
        if ch == "," and depth == 0:
            raise NotModelled("comma list in one assign")
    sources = {_base(net) for net in _expression(rhs)}
    return [(_target(lhs, "assign target"), sources)], span


def _item_reason(stmt):
    """Why a statement that fits no modelled form is not modelled."""
    word = re.match(r"[A-Za-z_][\w$]*", stmt)
    word = word.group(0) if word else ""
    if word in ("trireg", "tri0", "tri1", "triand", "trior", "wand", "wor"):
        return f"construct not modelled: {word} net"
    if word in NET_TYPES + DIRECTIONS:
        if "=" in stmt:
            return "construct not modelled: net declaration assignment"
        if "#" in stmt:
            return "construct not modelled: net delay"
        return f"construct not modelled: declaration {stmt.strip()[:60]}"
    if word in ("always", "initial", "generate", "function", "task", "reg", "integer", "real", "time",
                "event", "parameter", "localparam", "defparam", "specparam", "genvar"):
        return f"construct not modelled: {word}"
    if word and word not in _KEYWORDS:
        return f"construct not modelled: instance of module {word}"
    return f"construct not modelled: {stmt.strip()[:60]}"


def _analyse(header, body, body_offset, udps, seq_udps):
    """(None, delay spans) if every item is modelled and there is no feedback,
    else (reason, [])."""
    if "#" in header or "`" in header or "(*" in header:
        return "construct not modelled: module header with parameters, attribute or macro", []
    h = _HEADER.match(header.strip())
    ports = h.group("ports") if h else None
    if not h or "=" in header or (ports is not None and ports.strip() and not all(
            _HEADER_PORT.match(item) and not _KEYWORDS & set(re.findall(r"[A-Za-z_][\w$]*", item)[-1:])
            for item in ports.split(","))):
        return f"construct not modelled: module header {header.strip()[:60]}", []
    edges, spans = {}, []
    statements = body.split(";")
    if statements[-1].strip():
        return f"construct not modelled: {statements[-1].strip()[:60]}", []
    offset = body_offset
    for raw in statements[:-1]:
        stmt = raw.lstrip()
        at = offset + len(raw) - len(stmt)
        offset += len(raw) + 1
        stmt = stmt.rstrip()
        if not stmt:
            continue
        try:
            if re.search(r"\(\s*\*(?!\s*\))", stmt):
                raise NotModelled("construct not modelled: attribute")
            if "`" in stmt:
                raise NotModelled("construct not modelled: macro")
            word = re.match(_ID, stmt)
            word = word.group(0) if word else ""
            if word in DIRECTIONS:
                if not _PORT_DECL.match(stmt):
                    raise NotModelled(_item_reason(stmt))
                continue
            if word in NET_TYPES:
                if not _NET_DECL.match(stmt):
                    raise NotModelled(_item_reason(stmt))
                continue
            if word == "assign":
                found, span = _assign(stmt, at)
            elif word in PRIMITIVES or word in udps:
                found, span = _instance(word, stmt, at, udps, seq_udps)
            else:
                raise NotModelled(_item_reason(stmt))
        except NotModelled as exc:
            reason = str(exc)
            if not reason.startswith(("construct not modelled", "bidirectional", "sequential")):
                reason = "construct not modelled: " + reason
            return reason, []
        for out, sources in found:
            edges.setdefault(out, set()).update(sources)
        if span:
            spans.append(span)
    cycle = _feedback(edges)
    if cycle:
        return f"feedback through net {cycle}", []
    return None, spans


def _feedback(edges):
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
                return nxt
            elif not state.get(nxt):
                state[nxt] = 1
                stack.append((nxt, iter(edges.get(nxt, ()))))
    return None


def _sequential_udps(masked):
    """UDP names whose table has a current-state column (two ':' in an entry)."""
    seq = set()
    for m in re.finditer(rf"{_WORD}primitive\s+([A-Za-z_][\w$]*)(.*?){_WORD}endprimitive\b", masked, re.S):
        table = re.search(r"\btable\b(.*?)\bendtable\b", m.group(2), re.S)
        if table and any(row.count(":") >= 2 for row in table.group(1).split(";")):
            seq.add(m.group(1))
    return seq


def zero_delay(text, report=None):
    """Return (text without primitive delays in modules that pass closed-world
    admission, number of delays removed). `report`, a dict, receives
    `modules_stripped` {module: delays removed} and `modules_kept`
    {module: reason} for every module that has a delay, a macro or a parameter
    list and was left exactly as it is."""
    masked = _mask(text)
    udps = set(re.findall(rf"(?m)^\s*primitive\s+([A-Za-z_][\w$]*)", masked))
    seq_udps = _sequential_udps(masked)
    stripped, kept, spans = {}, {}, []
    # an implicit net of another type (trireg stores charge) reaches every module after it
    nettype = next((m.group(1) for m in re.finditer(r"`default_nettype\s+(\w+)", masked)
                    if m.group(1) not in ("wire", "tri", "none")), None)
    for module in re.finditer(rf"{_WORD}(?:macro)?module(?![\w$]).*?{_WORD}endmodule(?![\w$])", masked, re.S):
        whole = module.group(0)
        semi = whole.find(";")
        if semi < 0:
            continue
        header = whole[:semi]
        body = whole[semi + 1:len(whole) - len("endmodule")]
        name = re.match(rf"(?:macro)?module\s+({_ID})", header)
        name = text[module.start() + name.start(1):module.start() + name.end(1)] if name else "?"
        for block in reversed(list(re.finditer(rf"{_WORD}specify(?![\w$]).*?{_WORD}endspecify(?![\w$])", body, re.S))):
            body = _blank(body, block.start(), block.end())
        bad_directive = None
        for line in reversed(list(re.finditer(r"(?m)^[ \t]*`([A-Za-z_]\w*)[^\n]*", body))):
            if line.group(1) in DIRECTIVES:
                body = _blank(body, line.start(), line.end())
            else:
                bad_directive = bad_directive or line.group(1)
        if "#" not in header + body and "`" not in header + body:
            continue                          # nothing that can carry a delay: untouched
        if nettype:
            reason, found = f"construct not modelled: `default_nettype {nettype} in the model", []
        elif bad_directive:
            reason, found = f"construct not modelled: compiler directive `{bad_directive}", []
        else:
            reason, found = _analyse(header, body, module.start() + semi + 1, udps, seq_udps)
        if reason:
            kept[name] = reason
            continue
        if found:
            stripped[name] = len(found)
            spans.extend(found)
    if report is not None:
        report["modules_stripped"] = stripped
        report["modules_kept"] = kept
    out, last = [], 0
    for start, end in sorted(spans):
        while end < len(text) and text[end] in " \t":
            end += 1
        out.append(text[last:start])
        out.append(" ")
        last = end
    out.append(text[last:])
    return "".join(out), len(spans)


def read_report(path):
    """The zero-delay report as written by main(), or None if missing or damaged."""
    try:
        data = json.loads(Path(path).read_text())
        removed = data["primitive_delays_removed"]
        if not isinstance(removed, int) or isinstance(removed, bool) or removed < 0:
            return None
        if not isinstance(data.get("modules_stripped"), dict) or not isinstance(data.get("modules_kept"), dict):
            return None
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def disclosure(summary, limit=12):
    """One sentence for Step 74's row: which model Fault's number was measured on."""
    if not isinstance(summary, dict):
        return ("Fault's zero-delay cell-model report is missing, so it is not known whether Fault "
                "simulated a modified cell model.")
    removed = summary.get("primitive_delays_removed") or 0
    stripped, kept = summary.get("modules_stripped") or {}, summary.get("modules_kept") or {}
    shown = lambda names: ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")
    parts = []
    if removed:
        parts.append(f"Fault's coverage above is measured on a zero-delay copy of the cell model: {removed} "
                     f"primitive delays removed from {shown(sorted(stripped))}; the original models stay listed "
                     f"in coverage.json and every other check uses them.")
    if kept:
        items = [f"{name} ({reason})" for name, reason in sorted(kept.items())]
        parts.append(("Modules left with their delays: " if removed else
                      "No primitive delay was removed; modules left as they are: ") + shown(items) + ".")
    return " ".join(parts)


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
