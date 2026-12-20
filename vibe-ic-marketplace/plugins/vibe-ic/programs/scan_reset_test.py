"""Static reset test of a full-scan design's asynchronous set/reset network.

The stuck-at production program holds the documented reset inactive in every capture, so a
stuck-inactive asynchronous clear/preset pin, reset branch or reset-tree stem is never exercised.
This module adds, for a scan design whose documented reset reaches asynchronous pins, one
pattern to the stuck-at program: scan-load each scan cell with the value opposite to what the
reset forces, then, with the clock idle and the scan enable at its capture level, assert the
reset for at least the documented minimum assertion time, release it and unload. A cell whose
reset path is stuck inactive keeps the loaded value and the unload shows it.

The test is an implementation decision of the IC expert, recorded with its reason in the
project (`DECISIONS`, key `reset_test`) after reading the documents against the pattern's plain
values; without one no test is built and the record lists the values the pattern would apply.
The program reads the documents only positively: an explicit prohibition in a test context, or a
hold of the reset outside scan shifting, refuses the test whatever the decision says; the active
level, the minimum assertion time (or the decision's, with its source; the largest is used),
release levels, quiet time and release margin it parses are obeyed. A sentence it does not read
neither blocks nor permits.

Everything else comes from the project: the reset signal and its level during shifting from the
L20 scan intent, the scan-enable capture level as the ATPG run derives it, the scan cells and pins
from the implementation (the same context the serial export uses), and the expected unload from a
zero-delay good-machine simulation of the implementation netlist with the cells' Liberty functions
and asynchronous clear/preset (unknowns propagate; a cell whose response is unknown is not
compared). The record (`RECORD`) is bound to the Fault test vectors of the same run.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import math
from pathlib import Path
import os
import re

RECORD = "phase2/stage2/dft/reset_test.json"
#: The IC expert's implementation decisions in the design project (the scan-insertion decision
#: lives there too, under "dft").
DECISIONS = "plugin_output/implementation_decisions.json"
DECISION_KEY = "reset_test"
TV = "phase2/stage2/dft/tv.json"
SCHEMA = 1

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "twelve": 12, "sixteen": 16}
_NUMBER = r"(\d+(?:\.\d+)?|" + "|".join(_WORDS) + r")"
_UNIT = (r"(ps|ns|us|µs|ms|(?:(?:system|functional|main)\s+)?(?:clock|clk)\s+(?:periods?|cycles?)"
         r"|(?:clock\s+)?cycles?|periods?)")
_TIME = {"ps": 1e-3, "ns": 1.0, "us": 1e3, "µs": 1e3, "ms": 1e6}
# Words that put a sentence in the test context, and words that restrict or forbid.
# A test word may stand alone or be part of a pin or mode name ("test_mode", "scan_rst").
_TEST = (r"(?<![A-Za-z])(?:test|tests|testing|tester|scan|shift|shifts|shifting|shifted|capture|captures|captured|"
         r"production|atpg|dft|bist|jtag)(?![A-Za-z])")
_HOLD = r"\b(?:hold|holds|held|keep|keeps|kept|tie|tied|ties|leave|left|maintain|maintains|maintained)\b"


def _restricts(sentence, signal):
    """A sentence that holds or restricts the reset itself: a hold verb with the reset as its
    object, or the reset as the subject of a modal or a state verb."""
    pin = r"(?:\breset\b|`?" + re.escape(signal) + r"`?)"
    return bool(re.search(_HOLD + r"\s+(?:the\s+)?(?:[\w-]+\s+){0,2}?" + pin, sentence, re.I)
                or re.search(pin + r"\s+(?:signal\s+|pin\s+|input\s+|line\s+)?(?:must|shall|should|may|cannot|can\s+not|"
                             r"is\s+(?:held|kept|tied|not|never|only|driven\s+only)|stays?|remains?|never|only)\b",
                             sentence, re.I))


def _names(sentence, signal):
    return bool(re.search(r"(?<![\w$])" + re.escape(signal) + r"(?![\w$])", sentence))


def _documents(project):
    folder = Path(project) / "input/docs"
    paths = sorted(path for path in folder.rglob("*") if path.is_file()
                   and path.suffix.lower() in (".md", ".txt", ".markdown")) if folder.is_dir() else []
    return [(str(path.relative_to(project)), path.read_text(errors="replace")) for path in paths]


def _quote(name, sentence):
    return f"{name}: {sentence.strip()[:240]}"


def _ns(number, unit, period_ns):
    value = float(_WORDS.get(number.lower(), number))
    scale = _TIME.get(unit.lower())
    if scale is None:
        return None if not period_ns else value * float(period_ns)
    return value * scale


def _minimum(sentence, signal, period_ns):
    """[(minimum assertion time, span)] a sentence states when its subject is the reset's assertion."""
    pin = r"(?:reset|`?" + re.escape(signal) + r"`?)"
    patterns = (
        pin + r"\s+(?:assertion|pulse)\s+(?:lasts|must\s+last|shall\s+last|is|of|width\s+is|width\s+of)?\s*"
              r"(?:at\s+least|a\s+minimum\s+of|no\s+less\s+than)\s+" + _NUMBER + r"\s*" + _UNIT + r"\b",
        r"\b(?:assert|hold|holds|held|drive|drives|driven|pull|pulls|keep|keeps)\s+(?:the\s+)?(?:[\w-]+\s+){0,3}?"
        + pin + r"\s+(?:low|high|active|asserted)\b[^.;]{0,60}?\bfor\s+at\s+least\s+" + _NUMBER + r"\s*" + _UNIT + r"\b",
        r"(?<![\w$])" + pin + r"\s+(?:must\s+|shall\s+|should\s+)?(?:be\s+|is\s+)?(?:held\s+|driven\s+|asserted\s+|kept\s+)?"
        r"(?:low|high|asserted|active)\s+for\s+at\s+least\s+" + _NUMBER + r"\s*" + _UNIT + r"\b",
        r"\bminimum\s+(?:reset\s+)?(?:assertion|pulse)\s+(?:width|duration|length|time)\s*(?:is|of|=|:)?\s*"
        + _NUMBER + r"\s*" + _UNIT + r"\b",
    )
    found = []
    for index, pattern in enumerate(patterns):
        if index == 3 and not re.search(pin, sentence, re.I):
            continue
        for match in re.finditer(pattern, sentence, re.I):
            value = _ns(match.group(1), match.group(2), period_ns)
            if value is not None:
                found.append((value, match.span()))
    return found


def _pin_cores(name):
    """The exact spellings a document may use for an input pin: the name, the name without one
    leading interface prefix ("spi_"), each with or without an active-low suffix (_n, _b, _l)."""
    lower = name.lower()
    bases = {lower} | ({lower.split("_", 1)[1]} if "_" in lower else set())
    return bases | {re.sub(r"_(?:n|b|l)$", "", base) for base in bases}


_NEGATIVE = r"\b(?:never|only|must\s+not|shall\s+not|may\s+not|cannot|can\s+not|do\s+not|does\s+not)\b"


def _shift_only_hold(sentence, signal, inactive):
    """The documented hold of the reset at its inactive level during scan shifting, read as the
    whole sentence ("During scan shifting, hold rst_n at 1.", "Hold rst_n high during shifting.").
    Any other words (a second scope, a condition) leave it a hold the program does not accept."""
    pin = r"(?:the\s+)?(?:active[- ](?:low|high)\s+)?(?:a?synchronous\s+)?(?:functional\s+)?(?:reset\s+)?(?:pin\s+)?`?" \
          + re.escape(signal) + r"`?"
    level = r"(?:(?:at|to)\s+(?:logic\s+)?" + str(inactive) + r"|(?:at\s+)?" + ("high" if inactive else "low") \
            + r"|inactive|de-?asserted)"
    during = r"(?:during|while|when)\s+(?:the\s+)?(?:scan\s+)?(?:shift|shifting)"
    hold = r"(?:hold|keep|tie)"
    shapes = (during + r"\s*,?\s+" + hold + r"\s+" + pin + r"\s+" + level,
              hold + r"\s+" + pin + r"\s+" + level + r"\s+" + during,
              pin + r"\s+(?:is|must\s+be|shall\s+be)\s+(?:held|kept|tied)\s+" + level + r"\s+" + during)
    return any(re.fullmatch(r"\s*" + shape + r"\s*[.;]?\s*", sentence, re.I) for shape in shapes)


def _forbids(sentence, signal, inactive, named, testing):
    """A sentence the program positively reads as forbidding the pattern: in a test context, a
    negation, a hold or a restriction of the reset; anywhere, a negation of asserting, pulsing or
    driving the reset, a hold or restriction of the reset at its inactive level, or a tie of it."""
    pin = r"(?:\breset\b|`?" + re.escape(signal) + r"`?)"
    negative = re.search(_NEGATIVE, sentence, re.I)
    hold = _restricts(sentence, signal) or (named and re.search(_HOLD, sentence, re.I))
    if testing and (negative or hold):
        return True
    cells = [cell.strip(" `*") for cell in sentence.strip().strip("|").split("|")] if sentence.lstrip().startswith("|") else []
    if testing and cells and re.fullmatch(pin, cells[0], re.I) and re.search(_HOLD, sentence, re.I):
        return True      # a pin-table row of the reset that holds it in test
    act = r"\b(?:assert\w*|toggl\w*|puls\w*|driv\w*|use|used)\b"
    if negative and re.search(pin, sentence, re.I) and re.search(act, sentence, re.I):
        return True
    idle = (r"\b(?:inactive|de-?asserted|" + ("high" if inactive else "low") + r")\b|\b(?:at|to)\s+(?:logic\s+)?"
            + str(inactive) + r"\b")
    return bool(hold and (re.search(idle, sentence, re.I) or re.search(r"\bti(?:e|es|ed)\b", sentence, re.I)))


def _units(text):
    """Every sentence of a document (block by block; a table row is a sentence)."""
    for block in re.split(r"\n\s*\n|\n(?=\s*[|#*-])", text):
        block = re.sub(r"\s+", " ", block).strip()
        for part in re.split(r"(?<=[.;!?])\s+(?=[A-Z`*|(-])", block):
            if part:
                yield part


def classify(project, signal, inactive, controls=(), period_ns=None, inputs=()):
    """What the program positively reads in the document sentences that mention the reset (its pin
    name or the word). The program does not decide from prose that the test is permitted (that is
    the IC expert's recorded decision); it reads only:
    - "forbids the test": an explicit prohibition in a test context (a negation such as never,
      only, must not), or a hold or restriction of the reset in a test context that is not the
      whole-sentence hold at the inactive level during scan shifting; these refuse the test;
    - "shift-only hold": that whole-sentence hold during scan shifting;
    - "functional reset rule": the active level, a minimum assertion, release levels, quiet time
      and release margin, each extracted with the words it came from.
    A sentence the program does not read is not listed: it neither blocks nor permits.
    Returns (sentences, facts): facts holds the active levels, minimum assertion times, release
    input levels, release margin and quiet time, and the words no pin binds to."""
    control = r"\b(?:" + "|".join(re.escape(name) for name in controls if name) + r")\b" if any(controls) else None
    others = [name for name in inputs if name != signal]
    cores = {name: _pin_cores(name) for name in others}
    facts = {"polarity": {}, "minimum": [], "levels": {}, "margin": [], "quiet": [], "unbound": [], "conflict": []}
    found = []
    polarity = re.compile(r"\b(?:active[- ](low|high)|(low|high)[- ]active|asserted[- ](low|high))\b", re.I)
    for name, text in _documents(project):
        for sentence in _units(text):
            named = _names(sentence, signal)
            if not named and not re.search(r"\breset\b", sentence, re.I):
                continue
            testing = bool(re.search(_TEST, sentence, re.I) or (control and re.search(control, sentence)))
            quote, uses = _quote(name, sentence), []
            if named and _shift_only_hold(sentence, signal, inactive):
                found.append({"source": quote, "class": "shift-only hold"})
                continue
            if _forbids(sentence, signal, inactive, named, testing):
                found.append({"source": quote, "class": "forbids the test"})
                continue
            pin_polarity = named or re.search(r"\bactive[- ](?:low|high)\s+(?:a?synchronous\s+)?reset\b", sentence, re.I)
            for match in polarity.finditer(sentence) if pin_polarity else ():
                level = 0 if next(group for group in match.groups() if group).lower() == "low" else 1
                facts["polarity"].setdefault(level, []).append(quote)
                uses.append("active level")
            for value, _span in _minimum(sentence, signal, period_ns):
                facts["minimum"].append((value, quote))
                uses.append(f"minimum assertion {value:g} ns")
            if re.search(r"\breleas", sentence, re.I):
                for match in re.finditer(r"\bwith\s+((?:`?[A-Za-z_]\w*`?\s+(?:high|low)\b(?:\s*,\s*(?:and\s+)?|\s+and\s+)?)+)",
                                         sentence, re.I):
                    for word, level in re.findall(r"`?([A-Za-z_]\w*)`?\s+(high|low)\b", match[1], re.I):
                        if word == signal:
                            continue
                        hits = [pin for pin in others if word.lower() in cores[pin]]
                        if len(hits) != 1:
                            facts["unbound"].append((word, hits, quote))
                            uses.append(f"release condition on '{word}' (no single pin)")
                            continue
                        value = "1" if level.lower() == "high" else "0"
                        if facts["levels"].get(hits[0], (value,))[0] != value:
                            facts["conflict"].append((hits[0], quote))
                        facts["levels"][hits[0]] = (value, word)
                        uses.append(f"{hits[0]}={value} at release ({word})")
                for match in re.finditer(r"\bstable\s+(?:for\s+)?at\s+least\s+" + _NUMBER + r"\s*(ps|ns|us)\s+before\s+"
                                         r"and\s+after\s+(?:a|the|any|each)?\s*(?:rising\s+)?(?:(?:system|functional|"
                                         r"main)\s+)?(?:clock|clk)?\s*edges?\b", sentence, re.I):
                    facts["margin"].append((_ns(match[1], match[2], period_ns), quote))
                    uses.append("release margin to a clock edge")
                for match in re.finditer(r"\breleas\w*[^.;]*?\bat\s+least\s+" + _NUMBER + r"\s*(ps|ns|us|µs|ms)\s+"
                                         r"before\b(?!\s+and\s+after)", sentence, re.I):
                    facts["quiet"].append((_ns(match[1], match[2], period_ns), quote))
                    uses.append("quiet time after release")
            if uses:
                found.append({"source": quote, "class": "functional reset rule", "uses": uses})
    return found, facts


# ----------------------------------------------------------------------------- Liberty functions
def _tokens(expression):
    return re.findall(r"[A-Za-z_][\w\[\].]*|[01]|[()!'&|+^*]", expression)


def parse_function(expression):
    """A Liberty Boolean function as a tree. Precedence (Liberty reference): inversion, then XOR,
    then AND (&, * or adjacency), then OR (|, +)."""
    tokens, position = _tokens(expression), [0]

    def peek():
        return tokens[position[0]] if position[0] < len(tokens) else None

    def take():
        position[0] += 1
        return tokens[position[0] - 1]

    def primary():
        token = take() if peek() is not None else None
        if token == "!":
            node = ("not", primary())
        elif token == "(":
            node = alternative()
            if take() != ")":
                raise ValueError(f"unbalanced Liberty function {expression!r}")
        elif token in ("0", "1"):
            node = ("const", int(token))
        elif token is not None and re.fullmatch(r"[A-Za-z_][\w\[\].]*", token):
            node = ("var", token)
        else:
            raise ValueError(f"unreadable Liberty function {expression!r}")
        while peek() == "'":
            take()
            node = ("not", node)
        return node

    def exclusive():
        items = [primary()]
        while peek() == "^":
            take()
            items.append(primary())
        return items[0] if len(items) == 1 else ("xor", items)

    def conjunction():
        items = [exclusive()]
        while peek() not in (None, ")", "|", "+"):
            if peek() in ("&", "*"):
                take()
            items.append(exclusive())
        return items[0] if len(items) == 1 else ("and", items)

    def alternative():
        items = [conjunction()]
        while peek() in ("|", "+"):
            take()
            items.append(conjunction())
        return items[0] if len(items) == 1 else ("or", items)

    tree = alternative()
    if peek() is not None:
        raise ValueError(f"unreadable Liberty function {expression!r}")
    return tree


def evaluate(tree, values):
    """Three-valued evaluation: 0, 1 or None (unknown)."""
    kind = tree[0]
    if kind == "const":
        return tree[1]
    if kind == "var":
        return values.get(tree[1])
    if kind == "not":
        value = evaluate(tree[1], values)
        return None if value is None else 1 - value
    results = [evaluate(item, values) for item in tree[1]]
    if kind == "and":
        return 0 if 0 in results else None if None in results else 1
    if kind == "or":
        return 1 if 1 in results else None if None in results else 0
    if None in results:
        return None
    return sum(results) % 2


def _table_numbers(group):
    """Every number of the `values` tables under a Liberty group."""
    numbers, stack = [], [group]
    while stack:
        node = stack.pop()
        stack += list(getattr(node, "children", ()) or ())
        if getattr(node, "id", None) == "values":
            for item in [*(getattr(node, "args", ()) or ()), getattr(node, "value", "")]:
                numbers += re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", str(item))
    return numbers


def _reset_width(cell, model, unit):
    """Worst active pulse required on a clear or preset pin, in ns."""
    widths = []
    for term in _async_terms(model):
        names = set(re.findall(r"[A-Za-z_]\w*", term))
        if len(names) != 1:
            return None
        name = names.pop()
        low = evaluate(parse_function(term), {name: 0}) == 1
        attribute = "min_pulse_width_low" if low else "min_pulse_width_high"
        constraint = "fall_constraint" if low else "rise_constraint"
        values = []
        for pin in cell.children:
            if pin.id != "pin" or str(pin.args[0]).strip('"') != name:
                continue
            for child in pin.children:
                if child.id == attribute:
                    values.append(float(child.value))
                if child.id == "timing" and any(a.id == "timing_type" and str(a.value).strip('"') == "min_pulse_width"
                                                for a in child.children):
                    values.extend(float(n) for table in child.children if table.id == constraint
                                  for n in _table_numbers(table))
        if not values:
            return None
        widths.append(max(values) * unit)
    return max(widths, default=None)


def liberty_models(liberty_paths):
    """Per Liberty cell: input pins, output pins with their function / three_state trees, and the
    flip-flop or latch group (state variables, clocked_on, clear, preset, clear_preset_var1/2,
    enable, data_in), and the largest recovery and removal constraint (ns) of its timing arcs
    ("async_arcs"). A statetable or bus cell is kept without functions (its outputs unknown)."""
    from libparse import LibertyParser

    def text(value):
        return str(value).strip().strip('"').strip()

    cells = {}
    for path in map(Path, liberty_paths):
        with path.open(encoding="utf8") as stream:
            library = LibertyParser(stream).ast
        unit = 1.0
        for attr in getattr(library, "children", ()):
            if attr.id == "time_unit" and hasattr(attr, "value"):
                match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ps|ns|us)\s*", text(attr.value))
                if not match:
                    raise ValueError(f"unreadable Liberty time_unit {attr.value!r} in {path}")
                unit = float(match[1]) * _TIME[match[2]]
        for cell in ([library] if library.id == "cell" else library.children):
            if cell.id != "cell":
                continue
            model = {"inputs": set(), "outputs": {}, "state": None, "opaque": False}
            arcs = model["async_arcs"] = {}
            for node in cell.children:
                if node.id in ("ff", "latch"):
                    names = [part.strip().strip('"') for arg in node.args for part in str(arg).split(",")]
                    attrs = {attr.id: text(attr.value) for attr in node.children if hasattr(attr, "value")}
                    model["state"] = {"kind": node.id, "vars": tuple(name for name in names if name)[:2], **attrs}
                elif node.id in ("statetable", "bus", "bundle", "ff_bank", "latch_bank"):
                    model["opaque"] = True
                elif node.id == "pin":
                    attrs = {attr.id: text(attr.value) for attr in node.children if hasattr(attr, "value")}
                    for timing in (child for child in node.children if child.id == "timing"):
                        kind = next((text(attr.value) for attr in timing.children
                                     if attr.id == "timing_type" and hasattr(attr, "value")), "")
                        if kind.startswith(("recovery", "removal")):
                            numbers = [float(number) * unit for number in _table_numbers(timing)]
                            if numbers:
                                key = kind.split("_")[0]
                                arcs[key] = max(arcs.get(key, numbers[0]), *numbers)
                    for name in (part.strip().strip('"') for arg in node.args for part in str(arg).split(",")):
                        direction = attrs.get("direction")
                        if direction == "input":
                            model["inputs"].add(name)
                        elif direction in ("output", "inout"):
                            model["outputs"][name] = {key: attrs[key] for key in ("function", "three_state")
                                                      if key in attrs}
                            if direction == "inout":
                                model["inputs"].add(name)
            model["reset_width_ns"] = _reset_width(cell, model, unit)
            cells[text(cell.args[0])] = model
    return cells


def corner_libraries(config):
    """Every Liberty file the project declares, for every corner (CELL_LIBS or LIB, and EXTRA_LIBS),
    each once, in declaration order."""
    found = {}

    def add(value):
        if isinstance(value, dict):
            for group in value.values():
                add(group)
        elif isinstance(value, (list, tuple)):
            for item in value:
                add(item)
        elif value:
            found.setdefault(os.path.realpath(str(value)), str(value))

    add(config.get("CELL_LIBS") or config.get("LIB"))
    add(config.get("EXTRA_LIBS"))
    return list(found.values())


def worst_corner_arcs(models, paths):
    """Set each modelled cell's recovery and removal ("async_arcs") to the largest value over every
    Liberty file in `paths` that defines it. A cell with a set/reset that one of those files gives no
    recovery or removal arc keeps no arcs, and "async_arcs_missing" names the files."""
    seen = {}
    for path in paths:
        for kind, model in liberty_models([path]).items():
            if kind not in models:
                continue
            entry = seen.setdefault(kind, {"arcs": {}, "missing": [], "widths": []})
            entry["widths"].append(model.get("reset_width_ns"))
            arcs = model.get("async_arcs") or {}
            if _async_terms(model) and not {"recovery", "removal"} <= set(arcs):
                entry["missing"].append(Path(path).name)
            for key, value in arcs.items():
                entry["arcs"][key] = max(entry["arcs"].get(key, value), value)
    for kind, entry in seen.items():
        widths = entry["widths"]
        models[kind]["reset_width_ns"] = None if None in widths else max(widths)
        models[kind]["async_arcs"] = {} if entry["missing"] else entry["arcs"]
        models[kind]["async_arcs_missing"] = entry["missing"]
    return models


# ----------------------------------------------------------------------------- good machine
def _norm(net):
    return str(net).lstrip("\\").strip()


_CONSTANT = re.compile(r"^(?:\d+)?'[bB]([01])$")


class GoodMachine:
    """Zero-delay three-valued simulation of a flat gate netlist with the clock idle: combinational
    cells from their Liberty functions, flip-flop and latch state from the asynchronous
    clear/preset (and a transparent latch from its data). Clock edges are never applied."""

    def __init__(self, netlist_text, top, models):
        import production_test_fault_grade as grader

        self.models = models
        outputs_only = {name: {"outputs": set(model["outputs"]) - model["inputs"]} for name, model in models.items()}
        ports, self.cells, _drivers, _assigned, _tied = grader._cell_graph(netlist_text, top, outputs_only)
        self.ports = {port["name"] for port in ports if port["direction"] == "input"}
        _ports, body = grader.top_ports(netlist_text, top)
        self.assigns = [(_norm(left), _norm(right)) for left, right in
                        re.findall(r"assign\s+(\\\S+|[\w\[\]$.']+)\s*=\s*(\\\S+|[\w\[\]$.']+)\s*;", body)]
        self.trees, self.readers, self.drivers, self.unmodelled = {}, {}, {}, {}
        for name, (cell, pins) in self.cells.items():
            model = models.get(cell)
            if model is None:     # no Liberty model: every net on its pins may be read or driven by it
                for net in pins.values():
                    self.unmodelled.setdefault(_norm(net), set()).add(name)
                continue
            for pin, net in pins.items():
                net = _norm(net)
                if pin in model["inputs"]:
                    self.readers.setdefault(net, set()).add(name)
                if pin in model["outputs"] and pin not in model["inputs"]:
                    self.drivers.setdefault(net, []).append((name, pin))
        for index, (left, right) in enumerate(self.assigns):
            self.readers.setdefault(right, set()).add(("assign", index))
            self.drivers.setdefault(left, []).append((("assign", index), None))
        self.sequential = {name for name, (cell, _) in self.cells.items()
                           if (models.get(cell) or {}).get("state") is not None}
        self.state = {name: [None, None] for name in self.sequential}
        self.inputs, self.values, self.contribution = {}, {}, {}

    def _tree(self, expression):
        if expression not in self.trees:
            self.trees[expression] = parse_function(expression)
        return self.trees[expression]

    def net(self, net):
        net = _norm(net)
        constant = _CONSTANT.match(net)
        if constant:
            return int(constant[1])
        if net in self.inputs:
            return self.inputs[net]
        return self.values.get(net)

    def _pin_values(self, name):
        cell, pins = self.cells[name]
        model = self.models[cell]
        values = {pin: self.net(net) for pin, net in pins.items() if pin in model["inputs"]}
        if name in self.state and model["state"]["vars"]:
            names = model["state"]["vars"]
            values[names[0]] = self.state[name][0]
            if len(names) > 1:
                values[names[1]] = self.state[name][1]
        return model, pins, values

    def _outputs(self, item):
        if isinstance(item, tuple):
            left, right = self.assigns[item[1]]
            return [(left, (item, None), self.net(right))]
        model, pins, values = self._pin_values(item)
        if model["opaque"]:
            return [(_norm(pins[pin]), (item, pin), None) for pin in model["outputs"] if pin in pins]
        found = []
        for pin, attrs in model["outputs"].items():
            if pin not in pins or pin in model["inputs"]:
                continue
            value = evaluate(self._tree(attrs["function"]), values) if "function" in attrs else None
            if "three_state" in attrs:
                disabled = evaluate(self._tree(attrs["three_state"]), values)
                value = None if disabled != 0 else value
            found.append((_norm(pins[pin]), (item, pin), value))
        return found

    def _settle_combinational(self, queue):
        pending, limit, steps = set(queue), 200 * (len(self.cells) + len(self.assigns) + 1), 0
        queue = deque(queue)
        while queue:
            item = queue.popleft()
            pending.discard(item)
            steps += 1
            if steps > limit:
                raise ValueError("the netlist does not settle in zero-delay simulation")
            for net, driver, value in self._outputs(item):
                self.contribution[driver] = value
                # A net with several drivers is known only where they all agree.
                levels = {self.contribution.get(key) for key in self.drivers.get(net, [driver])}
                merged = levels.pop() if len(levels) == 1 else None
                if net in self.inputs or self.values.get(net, "unset") == merged:
                    continue
                self.values[net] = merged
                for reader in self.readers.get(net, ()):
                    if reader not in pending:
                        pending.add(reader)
                        queue.append(reader)

    def _next_state(self, name):
        model, pins, values = self._pin_values(name)
        group = model["state"]
        current = tuple(self.state[name])
        terms = {key: self._tree(group[key]) for key in ("clear", "preset", "enable", "data_in") if group.get(key)}
        unknown = [key for key in ("clear", "preset", "enable") if key in terms and evaluate(terms[key], values) is None]
        outcomes = set()
        for bits in range(1 << len(unknown)):
            forced = {key: bits >> index & 1 for index, key in enumerate(unknown)}
            level = {key: forced.get(key, evaluate(terms[key], values)) for key in ("clear", "preset", "enable")
                     if key in terms}
            clear, preset = level.get("clear", 0), level.get("preset", 0)
            if clear and preset:
                pick = {"L": 0, "H": 1}
                q = pick.get(group.get("clear_preset_var1", "X"), None)
                qn = pick.get(group.get("clear_preset_var2", "X"), None)
                if group.get("clear_preset_var1") == "N":
                    q = current[0]
                if group.get("clear_preset_var2") == "N":
                    qn = current[1]
                outcomes.add((q, qn))
            elif clear:
                outcomes.add((0, 1))
            elif preset:
                outcomes.add((1, 0))
            elif group["kind"] == "latch" and level.get("enable"):
                data = evaluate(terms["data_in"], values) if "data_in" in terms else None
                outcomes.add((data, None if data is None else 1 - data))
            else:
                outcomes.add(current)
        if len(outcomes) == 1:
            return list(outcomes.pop())
        merged = [None, None]
        for index in (0, 1):
            seen = {outcome[index] for outcome in outcomes}
            merged[index] = seen.pop() if len(seen) == 1 else None
        return merged

    def settle(self, inputs):
        """Apply the primary input levels and settle the netlist and the asynchronous state."""
        self.inputs = {_norm(name): value for name, value in inputs.items()}
        queue = [name for name in self.cells if self.cells[name][0] in self.models]
        queue += [("assign", index) for index in range(len(self.assigns))]
        for round_ in range(4 * len(self.sequential) + 8):
            self._settle_combinational(queue)
            changed = []
            for name in sorted(self.sequential):
                new = self._next_state(name)
                if new != self.state[name]:
                    self.state[name] = new
                    changed.append(name)
            if not changed:
                return
            queue = changed
        raise ValueError("the asynchronous state does not settle in zero-delay simulation")

    def clock_levels(self, name):
        """The levels of the clock pins (Liberty clocked_on / enable) of a sequential instance."""
        model, pins, values = self._pin_values(name)
        group = model["state"]
        names = set(re.findall(r"[A-Za-z_]\w*", group.get("clocked_on", "") + " " + group.get("enable", "")))
        return tuple(sorted((pin, values.get(pin)) for pin in names if pin in pins))


# ----------------------------------------------------------------------------- the pattern
def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _frames(inputs, enable, capture, reset, active, cycles, documented=None, quiet=1):
    """Per-cycle input levels: scan enable to capture with the reset inactive, `cycles` cycles
    with the reset asserted, the release, and `quiet` more clock-idle cycles before the unload. Inputs
    the documents set around the reset take that level; the others keep the level the program
    holds them at while shifting (0)."""
    base = {name: "0" for name in inputs}
    base.update(documented or {})
    idle = {**base, enable: str(capture), reset: str(1 - active)}
    asserted = {**idle, reset: str(active)}
    return [idle] + [dict(asserted) for _ in range(cycles)] + [dict(idle) for _ in range(1 + max(1, quiet))]


def _simulate(machine, cells, load, frames, shift_inputs):
    """Unload values (0/1/None per cell) after loading `load`, applying `frames` with the clock
    idle and returning to the shift levels; and the cells whose clock pins did not stay at one
    known level (their state is not predicted)."""
    for name in machine.state:
        machine.state[name] = [None, None]
    for cell in cells:
        value = load.get(cell)
        machine.state[cell] = [value, None if value is None else 1 - value]
    clocks, unsteady = {}, set()
    for levels in [*frames, shift_inputs]:
        machine.settle({name: (None if value in (None, "X") else int(value)) for name, value in levels.items()})
        for name in machine.sequential:
            seen = machine.clock_levels(name)
            if any(value is None for _, value in seen) or clocks.setdefault(name, seen) != seen:
                unsteady.add(name)
    return {cell: (None if cell in unsteady else machine.state[cell][0]) for cell in cells}, unsteady


def read_decision(project):
    """(decision, None) for the IC expert's recorded reset-test decision, else (None, why).

    The record is ``{"reset_test": {"reason": str, "minimum_assertion_ns": float (optional),
    "minimum_source": str (with a minimum)}}`` in ``DECISIONS``, under its own key next to other
    implementation decisions. The program does not decide from the documents that the test is
    permitted; the expert who read them does, and says what was read in the reason."""
    path = Path(project) / DECISIONS
    where = f"{DECISIONS}#/{DECISION_KEY}"
    if not path.is_file():
        return None, f"no reset-test implementation decision ({where})"
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        return None, f"the implementation decision record is unreadable ({type(exc).__name__}: {exc})"
    entry = record.get(DECISION_KEY) if isinstance(record, dict) else None
    if entry is None:
        return None, f"no reset-test implementation decision ({where})"
    if not isinstance(entry, dict) or not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
        return None, f"the reset-test implementation decision states no reason ({where})"
    minimum = entry.get("minimum_assertion_ns")
    if minimum is not None and (type(minimum) not in (int, float) or not minimum > 0
                                or not isinstance(entry.get("minimum_source"), str) or not entry["minimum_source"].strip()):
        return None, f"the decision's minimum assertion time needs a positive value in ns and its source ({where})"
    return entry, None


def decide(project, reset, period_ns, *, controls=(), inputs=(), decision=None):
    """The record's opening (dict) from the documents and the recorded decision. The sentences the
    program reads (classify) are listed as parsed rules. The test is refused, whatever the
    decision, when a sentence positively forbids it; otherwise it needs the documented active level
    to agree with the L20 shift level, a minimum assertion time (documented, or stated in the
    decision with its source; the largest is used) and every documented release condition bound
    to exactly one input pin. Then: the clock-idle assertion cycles, the documented input levels
    and the quiet cycles after the release (at least one whole clock-idle period). Otherwise
    `built` False and the reason, naming the sentence."""
    signal, inactive = reset["signal"], int(reset["shift_value"])
    record = {"schema": SCHEMA, "built": False, "reset": {"signal": signal, "active": 1 - inactive},
              "shift_level_source": f"L20 test_mode.reset: {signal} at {inactive} during scan shifting"}
    sentences, facts = classify(project, signal, inactive, controls, period_ns, inputs)
    record["parsed_rules"] = sentences
    if decision is not None:
        record["decision"] = {"source": f"{DECISIONS}#/{DECISION_KEY}", **decision}
        if decision.get("minimum_assertion_ns") is not None:
            facts["minimum"].append((float(decision["minimum_assertion_ns"]),
                                     f"{DECISIONS}#/{DECISION_KEY}: {decision['minimum_source'].strip()}"))
    forbidding = [item["source"] for item in sentences if item["class"] == "forbids the test"]
    if forbidding:
        record["refusal"] = forbidding[0]
        record["reason"] = f"a document sentence about {signal} in test, or restricting how it is driven, forbids the test: " \
                           + forbidding[0]
        return record
    if set(facts["polarity"]) != {1 - inactive}:
        record["reason"] = (f"no design document sentence states {signal}'s active level" if not facts["polarity"] else
                            f"the documents' active level of {signal} ({facts['polarity']}) is not the opposite of its "
                            f"L20 shift level {inactive}")
        return record
    if not period_ns:
        record["reason"] = "no clock period is declared to count the reset assertion in tester cycles"
        return record
    if not facts["minimum"]:
        record["reason"] = ("no design document sentence whose subject is the reset's assertion states a minimum "
                            "assertion time, and the decision states none")
        return record
    if facts["unbound"]:
        word, hits, quote = facts["unbound"][0]
        record["reason"] = (f"the release condition word '{word}' binds to {len(hits)} input pins {hits} (an exact "
                            f"spelling of one pin is required): {quote}")
        return record
    if facts["conflict"]:
        pin, quote = facts["conflict"][0]
        record["reason"] = f"the documents give {pin} both levels around the reset: {quote}"
        return record
    if any(pin in controls for pin in facts["levels"]):
        record["reason"] = "a release condition sets a scan control pin"
        return record
    minimum = max(value for value, _ in facts["minimum"])
    quiet = max([value for value, _ in facts["quiet"]] or [0.0])
    record.update(
        minimum_assertion_ns=minimum, minimum_sources=sorted({quote for _, quote in facts["minimum"]}),
        polarity_sources=facts["polarity"][1 - inactive], period_ns=float(period_ns),
        assert_cycles=max(1, math.ceil(minimum / float(period_ns) - 1e-9)),
        release_levels={pin: value for pin, (value, _) in facts["levels"].items()},
        release_bindings={pin: word for pin, (_, word) in facts["levels"].items()},
        release_margin_ns=max([value for value, _ in facts["margin"]] or [0.0]) or None,
        release_quiet_ns=quiet or None,
        release_sources=sorted({item["source"] for item in sentences if any(
            "release" in use for use in item.get("uses", ()))}),
        quiet_cycles=max(1, math.ceil(quiet / float(period_ns) - 1e-9)))
    return record


def _async_terms(model):
    group = model["state"] or {}
    return [group[key] for key in ("clear", "preset") if group.get(key)]


def reset_reach(machine, signal, cells):
    """Why the reset may not be pulsed, or None: every scan cell's asynchronous clear/preset must be
    driven from the reset pin through combinational logic alone, and the reset must clear or
    preset no sequential element that is not a scan cell (a test controller, a synchronizer)."""
    cells = set(cells)
    for cell in sorted(cells):
        kind, pins = machine.cells[cell]
        model = machine.models[kind]
        names = {name for term in _async_terms(model) for name in re.findall(r"[A-Za-z_]\w*", term)}
        stack, seen = [_norm(pins[pin]) for pin in names if pin in pins], set()
        while stack:
            net = stack.pop()
            if net in seen or _CONSTANT.match(net) or net.split("[")[0] in machine.ports:
                continue
            seen.add(net)
            if net in machine.unmodelled:
                other = sorted(machine.unmodelled[net])[0]
                return (f"scan cell {cell}'s asynchronous set/reset net {net} touches {other} "
                        f"({machine.cells[other][0]}), a cell without a Liberty model")
            if not machine.drivers.get(net):
                return f"scan cell {cell}'s asynchronous set/reset net {net} has no driver and is not a port"
            for driver, _pin in machine.drivers.get(net, []):
                if isinstance(driver, tuple):
                    stack.append(machine.assigns[driver[1]][1])
                    continue
                dkind, dpins = machine.cells[driver]
                dmodel = machine.models.get(dkind)
                if dmodel is None or dmodel["opaque"] or dmodel["state"] is not None:
                    return (f"scan cell {cell}'s asynchronous set/reset is driven through {driver} ({dkind}), "
                            "not combinational logic alone")
                stack += [_norm(net) for pin, net in dpins.items() if pin in dmodel["inputs"]]
    stack, seen, cleared = [signal], set(), set()
    while stack:
        net = stack.pop()
        if net in seen:
            continue
        seen.add(net)
        if net in machine.unmodelled:
            other = sorted(machine.unmodelled[net])[0]
            return f"the reset reaches {other} ({machine.cells[other][0]}), a cell without a Liberty model"
        for reader in machine.readers.get(net, ()):
            if isinstance(reader, tuple):
                stack.append(machine.assigns[reader[1]][0])
                continue
            kind, pins = machine.cells[reader]
            model = machine.models[kind]
            if model["opaque"]:
                return f"the reset reaches {reader} ({kind}), a cell without a Liberty function"
            if model["state"] is not None:
                names = {name for term in _async_terms(model) for name in re.findall(r"[A-Za-z_]\w*", term)}
                if any(_norm(pins.get(pin, "")) == net for pin in names):
                    cleared.add(reader)
                continue
            stack += [_norm(pins[pin]) for pin in model["outputs"] if pin in pins and pin not in model["inputs"]]
    foreign = sorted(cleared - cells)
    if foreign:
        return f"the reset also sets or clears sequential elements that are not scan cells: {foreign[:5]}"
    return None


def pattern_values(record, frames, *, clock, controls, capture_level):
    """The plain values the reset pattern applies, for the IC expert to judge against the documents:
    the reset, the clock held idle, the scan enable at its capture level with no capture pulse, the
    level of every other input during the pattern, and the load and unload around it."""
    signal, active = record["reset"]["signal"], record["reset"]["active"]
    enable = controls["scan_enable"]
    others = sorted(name for name in frames[0] if name not in (signal, enable))
    return {
        "period_ns": float(record["period_ns"]),
        "reset": {"signal": signal, "active_level": active, "asserted_cycles": record["assert_cycles"],
                  "asserted_ns": record["assert_cycles"] * float(record["period_ns"]),
                  "minimum_assertion_ns": record["minimum_assertion_ns"],
                  "clock_idle_cycles_after_release": len(frames) - 1 - record["assert_cycles"]},
        "clock": {"pin": clock, "level": 0, "idle_cycles": len(frames), "pulses": 0},
        "scan_enable": {"pin": enable, "level": int(capture_level), "cycles": len(frames), "capture_pulses": 0},
        "other_inputs": {name: sorted({frame[name] for frame in frames}) for name in others},
        "load": "a scan load of every scan cell with the value opposite to the one the reset forces",
        "unload": "a scan unload after the release, with no capture pulse between load and unload",
    }


def build(record, *, project, netlist_text, top, models, cells, inputs, clock, controls, capture_level):
    """Complete a `decide` record whose documents allow a reset test: the pattern and its expected
    unload from the good-machine simulation. `cells`: the scan cells in scan-in to scan-out order;
    `inputs`: the program's input pins (no clock). Returns the record with `built` False and the
    reason when the design does not allow the test; ValueError when the netlist cannot be simulated."""
    signal, active = record["reset"]["signal"], record["reset"]["active"]
    record = {**record, "netlist_sha256": hashlib.sha256(netlist_text.encode()).hexdigest(),
              "scan_enable": {"pin": controls["scan_enable"], "capture": int(capture_level)}}
    if signal not in inputs:
        return {**record, "reason": f"the reset {signal!r} is not an input pin of the program"}
    machine = GoodMachine(netlist_text, top, models)
    missing = [cell for cell in cells if cell not in machine.cells or machine.cells[cell][0] not in models
               or models[machine.cells[cell][0]].get("state") is None]
    if missing:
        return {**record, "reason": f"scan cells without a Liberty flip-flop: {missing[:5]}"}
    why = reset_reach(machine, signal, cells)
    if why:
        return {**record, "reason": why}
    kinds = sorted({machine.cells[cell][0] for cell in cells})
    arcs = {kind: models[kind].get("async_arcs") or {} for kind in kinds}
    lacking = [kind for kind, arc in arcs.items() if _async_terms(models[kind]) and not {"recovery", "removal"} <= set(arc)]
    if lacking:
        files = sorted({name for kind in lacking for name in models[kind].get("async_arcs_missing") or ()})
        return {**record, "reason": f"no Liberty recovery/removal arc on the set/reset pins of {lacking[:5]}"
                                    + (f" in {files[:5]}" if files else "")}
    recovery = max([arc["recovery"] for arc in arcs.values() if "recovery" in arc] or [0.0])
    removal = max([arc["removal"] for arc in arcs.values() if "removal" in arc] or [0.0])
    period = float(record["period_ns"])
    widths = {kind: models[kind].get("reset_width_ns") for kind in kinds if _async_terms(models[kind])}
    if None in widths.values() or not widths:
        return {**record, "reason": f"missing Liberty minimum pulse width on set/reset pins: "
                                    f"{[kind for kind in widths if widths[kind] is None]}"}
    width = max(widths.values())
    record.update(liberty_reset_width_ns=width, minimum_assertion_ns=max(width, record["minimum_assertion_ns"]),
                  assert_cycles=max(record["assert_cycles"], math.ceil(width / period)))
    if recovery >= record["quiet_cycles"] * period or removal >= (record["assert_cycles"] + 1) * period:
        return {**record, "reason": f"the Liberty recovery {recovery:g} ns / removal {removal:g} ns of the scan cells' "
                                    "set/reset pins does not fit in the clock-idle cycles around the release"}
    record.update(liberty_recovery_ns=recovery, liberty_removal_ns=removal)
    frames = _frames(inputs, controls["scan_enable"], capture_level, signal, active, record["assert_cycles"],
                     record["release_levels"], record["quiet_cycles"])
    record["pattern_values"] = pattern_values(record, frames, clock=clock, controls=controls, capture_level=capture_level)
    clocked = [{**frame, clock: "0"} for frame in frames]
    shift = {**frames[-1], controls["scan_enable"]: str(1 - int(capture_level)), controls["scan_in"]: "X",
             signal: str(1 - active), clock: "0"}
    forced, _ = _simulate(machine, cells, {}, clocked, shift)
    load = {cell: str(1 - forced[cell]) if forced[cell] is not None else "0" for cell in cells}
    unload, unsteady = _simulate(machine, cells, {cell: int(value) for cell, value in load.items()}, clocked, shift)
    held = [cell for cell in cells if any(evaluate(machine._tree(term), machine._pin_values(cell)[2]) != 0
                                          for term in _async_terms(machine.models[machine.cells[cell][0]]))]
    changed = [cell for cell in cells if unload[cell] is not None and str(unload[cell]) != load[cell]]
    record.update(cells_reset_to_0=sum(1 for cell in cells if forced[cell] == 0),
                  cells_reset_to_1=sum(1 for cell in cells if forced[cell] == 1),
                  cells_not_reset=sum(1 for cell in cells if forced[cell] is None),
                  cells_unknown=sum(1 for cell in cells if unload[cell] is None),
                  cells_changed_by_reset=len(changed), unsteady_clock_instances=len(unsteady))
    if held:
        return {**record, "reason": f"after the release, at the shift levels, the set/reset of scan cells is not "
                                    f"inactive: {held[:5]}"}
    if record["cells_unknown"]:
        return {**record, "reason": f"{record['cells_unknown']} scan cells are not predicted after the reset"}
    if not changed:
        return {**record, "reason": "the reset changes no scan cell in the good-machine simulation"}
    record.update(built=True, inputs=list(inputs), patterns=[{
        "load": load,
        "frames": frames,
        "unload": {cell: "LH"[unload[cell]] for cell in cells}}])
    return record


STEP_NAME = "Icarus reset-test fault-free replay"


def native_replay(project, directory, *, state, config, context, patterns, reset, cells, libraries):
    """The native check of the expected unload before the pattern may reach Step 98: the chain test
    and the reset pattern written by the native serial STIL writer, read back natively (0 errors,
    every reset pattern recognised), then replayed fault-free by the production grader's own
    serial bench on the implementation netlist with the cells' Verilog models. Returns (None,
    facts) when every compare matches, else (reason, facts)."""
    import production_test_fault_grade as grader
    import sdf_gate_sim as native
    import serial_scan_stil
    from atpg_pattern_replay import Frame
    from flow_atpg import _pad_binding_project
    from flow_native_verification import hierarchy_netlist

    work = Path(directory) / "reset_test_replay"
    work.mkdir(parents=True, exist_ok=True)
    level = serial_scan_stil.scan_enable_level(project)
    data, facts = serial_scan_stil.build_data(context, [], (Frame((), ()),), 0, 0, scan_enable_level=level,
                                              leading=patterns)
    stil = serial_scan_stil._write(work, "reset_test", data)
    readback = serial_scan_stil.measure(expected(patterns, cells, reset), stil, context.controls, work / "readback",
                                        model="stuck_at", scan_enable_level=level,
                                        chain_expected=facts["chain_patterns"] * facts["cells"], reset_pulse=reset)
    result = {"readback_errors": readback.get("errors"), "reset_test_patterns": readback.get("reset_test_patterns"),
              "readback_measured": readback.get("measured")}
    if not readback.get("measured") or readback.get("errors") or readback.get("reset_test_patterns") != len(patterns):
        return f"the native read-back of the reset pattern does not match ({readback.get('reason') or result})", result
    netlist = Path(str(state["nl"]))
    simulated, _ = hierarchy_netlist(work, netlist, netlist.read_text(), config)
    declared = [Path(str(path)) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS") for path in config.get(key) or []]
    used = native.netlist_used_cells(simulated.read_text())
    closure = native.verilog_model_closure(declared, used)
    stubs = native.missing_empty_cell_stubs(simulated.read_text(), used,
                                            "\n".join(Path(path).read_text() for path in closure["files"]))
    stub_file = work / "physical_cells.v"
    stub_file.write_text("\n".join(f"module {name} (); endmodule" for name in stubs) + "\n")
    report = grader.grade(simulated, config["DESIGN_NAME"], [*closure["files"], stub_file],
                          work / "readback" / "native_stil_expanded.json", work / "replay", golden_only=True,
                          model="stuck_at", logic=grader.liberty_logic(libraries),
                          project=_pad_binding_project(simulated, config))
    result["fault_free"] = report.get("fault_free")
    fault_free = report.get("fault_free") or {}
    if report.get("status") != "PASS" or fault_free.get("mismatches") != 0 or not fault_free.get("checks"):
        return (f"the native fault-free replay does not confirm the expected unload "
                f"({report.get('status')}: {report.get('detail') or fault_free})"), result
    return None, result


def generate(project, directory, *, state, config, reset, capture_level, libraries):
    """Step 74: decide from the documents, build, confirm natively and write the reset-test record
    next to the Fault test vectors of this run. Returns (detail sentence, native step or None,
    report paths). The test is an addition: when it is not allowed or not confirmed the record
    says why, no step is added and the row's result is what it was."""
    import atpg_pattern_replay
    import serial_scan_stil

    project, directory = Path(project), Path(directory)
    path = project / RECORD
    path.unlink(missing_ok=True)
    if not isinstance(reset, dict) or not reset.get("signal") or reset.get("shift_value") not in (0, 1):
        return "", None, []      # no documented reset: the program stays as it was
    record = {"schema": SCHEMA, "built": False, "reset": {"signal": reset["signal"], "active": 1 - reset["shift_value"]}}
    replay = None
    try:
        period = config.get("CLOCK_PERIOD")
        context = atpg_pattern_replay._context(project, state, config)
        cells, inputs = [_norm(cell) for cell in context.chain.cells], serial_scan_stil.program_inputs(context)
        controls = context.controls
        decision, undecided = read_decision(project)
        record = decide(project, reset, float(period) if period not in (None, "") else None,
                        controls=[controls.get(key) for key in ("scan_enable", "scan_in", "scan_out")],
                        inputs=inputs, decision=decision)
        if record.get("assert_cycles"):
            netlist_text = Path(str(state["nl"])).read_text()
            corners = corner_libraries(config) or list(libraries)
            models = worst_corner_arcs(liberty_models(libraries), [*libraries, *corners])
            record = build(record, project=project, netlist_text=netlist_text, top=config["DESIGN_NAME"],
                           models=models, cells=cells, inputs=inputs, clock=controls["clock"],
                           controls=controls, capture_level=capture_level)
            record["liberty_arc_libraries"] = sorted({Path(path).name for path in [*libraries, *corners]})
        if record["built"] and (decision is None or decision.get("pattern_values") != record["pattern_values"]):
            undecided = undecided or "reset-test decision does not match the pattern values"
            # The program does not decide from the documents that the test is permitted.
            record.pop("patterns", None)
            record.update(built=False, reason=f"{undecided}; the pattern values it would apply are listed "
                                              "(pattern_values) for the IC expert to judge against the documents")
        if record["built"]:
            record["tv_sha256"] = _sha256(project / TV)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record, indent=1) + "\n")
            patterns, declared = program_patterns(project, cells, inputs, netlist_text=netlist_text)
            why, replay = native_replay(project, directory, state=state, config=config, context=context,
                                        patterns=patterns, reset=declared, cells=cells, libraries=libraries)
            record["native_replay"] = replay
            if why:
                record.update(built=False, reason=why)
    except Exception as exc:      # an addition: no failure of it may change the row (any cause is recorded)
        record.update(built=False, reason=f"{type(exc).__name__}: {exc}")
    path.unlink(missing_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1) + "\n")
    copy = directory / "reset_test.json"
    copy.write_text(path.read_text())
    if not record["built"]:
        return f"No reset test: {record['reason']}.", None, [str(copy)]
    fault_free = (replay or {}).get("fault_free") or {}
    detail = (f"Reset test built: {record['reset']['signal']} asserted to {record['reset']['active']} for "
              f"{record['assert_cycles']} clock-idle cycles of {record['period_ns']:g} ns (minimum "
              f"{record['minimum_assertion_ns']:g} ns), released and held {record['quiet_cycles']} clock-idle cycles "
              f"before the unload; {record['cells_changed_by_reset']} of {len(record['patterns'][0]['load'])} scan "
              f"cells changed by the reset ({record['cells_reset_to_0']} cleared, {record['cells_reset_to_1']} preset, "
              f"{record['cells_unknown']} not predicted); native read-back 0 errors, fault-free replay "
              f"{fault_free.get('checks')} compares, {fault_free.get('mismatches')} mismatches.")
    return detail, {"name": STEP_NAME, "ran": True, "exit_code": 0, "status": "PASS"}, [str(copy)]


def program_patterns(project, cells, inputs, *, netlist_text=None):
    """Step 98: the reset-test patterns for the serial stuck-at program, in the program's scan-cell
    order, and the reset declaration the read-back needs; ([], None) when Step 74 recorded none.
    ValueError when the record is unreadable, from another ATPG run, empty or incomplete."""
    project = Path(project)
    path = project / RECORD
    if not path.is_file():
        return [], None
    record = json.loads(path.read_text())
    if not isinstance(record, dict) or record.get("schema") != SCHEMA or not isinstance(record.get("built"), bool):
        raise ValueError("the reset-test record is not a reset-test record of this version")
    if not record["built"]:
        return [], None
    decision, _ = read_decision(project)
    if decision is None or not record.get("pattern_values") or decision.get("pattern_values") != record["pattern_values"]:
        return [], None
    tv = project / TV
    if not tv.is_file() or record.get("tv_sha256") != _sha256(tv):
        raise ValueError("the reset-test record belongs to another ATPG run than the test vectors")
    if netlist_text is not None and record.get("netlist_sha256") != hashlib.sha256(netlist_text.encode()).hexdigest():
        raise ValueError("the reset-test record was built on another netlist than this program's")
    reset = record.get("reset") or {}
    patterns = record.get("patterns")
    if (not isinstance(patterns, list) or not patterns or reset.get("active") not in (0, 1)
            or not isinstance(reset.get("signal"), str) or reset["signal"] not in inputs):
        raise ValueError("the reset-test record has no pattern or no usable reset declaration")
    minimum = record.get("minimum_assertion_ns")
    if type(minimum) not in (int, float) or not minimum > 0:
        raise ValueError("the reset-test record has no documented minimum assertion time")
    built = []
    for pattern in patterns:
        if not isinstance(pattern, dict):
            raise ValueError("the reset-test record has a pattern that is not a pattern")
        load, unload, frames = pattern.get("load") or {}, pattern.get("unload") or {}, pattern.get("frames") or []
        absent = [cell for cell in cells if load.get(cell) not in ("0", "1") or unload.get(cell) not in ("L", "H", "X")]
        if absent or not frames or any(not isinstance(frame, dict) for frame in frames):
            raise ValueError(f"the reset-test record misses scan cells or cycles: {absent[:5]}")
        lacking = [name for frame in frames for name in inputs if frame.get(name) not in ("0", "1")]
        if lacking:
            raise ValueError(f"the reset-test record misses input levels: {sorted(set(lacking))[:5]}")
        if not any(frame[reset["signal"]] == str(reset["active"]) for frame in frames):
            raise ValueError("the reset-test record never asserts the reset")
        asserted = sum(1 for frame in frames if frame[reset["signal"]] == str(reset["active"]))
        levels = [frame[reset["signal"]] for frame in frames]
        release = max(index for index, level in enumerate(levels) if level == str(reset["active"])) + 1
        if release >= len(frames):
            raise ValueError("the reset-test record never releases the reset with the clock idle")
        values = record["pattern_values"]
        enable = record["scan_enable"]
        if (frames != _frames(inputs, enable["pin"], enable["capture"], reset["signal"], reset["active"],
                              asserted, record["release_levels"], record["quiet_cycles"])
                or pattern_values({**record, "assert_cycles": asserted}, frames, clock=values["clock"]["pin"],
                                  controls={"scan_enable": enable["pin"]}, capture_level=enable["capture"]) != values):
            raise ValueError("the reset-test frames differ from the approved pattern values")
        margin = record.get("release_margin_ns")
        if margin is not None and (type(margin) not in (int, float) or margin < 0):
            raise ValueError("the reset-test record has an unreadable release margin")
        arcs = [record.get(key) for key in ("release_quiet_ns", "liberty_recovery_ns", "liberty_removal_ns")]
        if any(value is not None and type(value) not in (int, float) for value in arcs):
            raise ValueError("the reset-test record has an unreadable release timing")
        built.append({"load": [load[cell] for cell in cells], "unload": [unload[cell] for cell in cells],
                      "frames": [{name: frame[name] for name in inputs} for frame in frames],
                      "hold": {"pin": reset["signal"], "level": str(reset["active"]), "cycles": asserted,
                               "minimum_ns": float(minimum), "release_frame": release,
                               "release_margin_ns": None if margin is None else float(margin),
                               "quiet_ns": float(arcs[0] or 0), "recovery_ns": float(arcs[1] or 0),
                               "removal_ns": float(arcs[2] or 0)}})
    return built, {"signal": reset["signal"], "active": int(reset["active"])}


def expected(patterns, cells, reset):
    """The read-back's expected view of each reset-test pattern: load, the frame at the reset
    assertion (every input level, no output strobe) and the unload (an unpredicted cell has none)."""
    found = []
    for pattern in patterns:
        frame = next(frame for frame in pattern["frames"] if frame[reset["signal"]] == str(reset["active"]))
        found.append({"load": dict(zip(cells, pattern["load"])),
                      "unload": {cell: (None if value == "X" else value) for cell, value in zip(cells, pattern["unload"])},
                      "frames": [{"inputs": dict(frame), "outputs": {}}]})
    return found
