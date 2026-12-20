"""Static reset test of a full-scan design's asynchronous set/reset network.

The stuck-at production program holds the documented reset inactive in every capture, so a
stuck-inactive asynchronous clear/preset pin, reset branch or reset-tree stem is never exercised.
This module adds, for a scan design whose documented reset reaches asynchronous pins, one
pattern to the stuck-at program: scan-load each scan cell with the value opposite to what the
reset forces, then, with the clock idle and the scan enable at its capture level, assert the
reset for at least the documented minimum assertion time, release it and unload. A cell whose
reset path is stuck inactive keeps the loaded value and the unload shows it.

Everything comes from the project: the reset signal and its level during shifting from the L20
scan intent, the scan-enable capture level as the ATPG run derives it, the minimum assertion time
from the design documents, the scan cells and pins from the implementation (the same context the
serial export uses), and the expected unload from a zero-delay good-machine simulation of the
implementation netlist with the cells' Liberty functions and asynchronous clear/preset (unknowns
propagate; a cell whose response is unknown is not compared). When the documents give no minimum
assertion time, or hold the reset at a level outside shifting, no reset test is built and the
record says why. The record (`RECORD`) is bound to the Fault test vectors of the same run.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import math
from pathlib import Path
import re

RECORD = "phase2/stage2/dft/reset_test.json"
TV = "phase2/stage2/dft/tv.json"
SCHEMA = 1

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "twelve": 12, "sixteen": 16}
_NUMBER = r"(\d+(?:\.\d+)?|" + "|".join(_WORDS) + r")"
_UNIT = (r"(ps|ns|us|µs|ms|(?:(?:system|functional|main)\s+)?(?:clock|clk)\s+(?:periods?|cycles?)"
         r"|(?:clock\s+)?cycles?|periods?)")
_ASSERTION = (
    re.compile(r"\b(?:assert(?:ed|s|ing)?|low|high|active)\b[^.;:]*?\bfor\s+at\s+least\s+"
               + _NUMBER + r"\s*" + _UNIT + r"\b", re.I),
    re.compile(r"\bassertion\s+(?:lasts|must\s+last|shall\s+last|is|of)\s+at\s+least\s+"
               + _NUMBER + r"\s*" + _UNIT + r"\b", re.I),
    re.compile(r"\b(?:minimum|min\.?)\s+(?:reset\s+)?(?:assertion|pulse)\s+(?:width|duration|length|time)"
               r"\s*(?:is|of|=|:)?\s*" + _NUMBER + r"\s*" + _UNIT + r"\b", re.I),
)


def _sentences(text):
    """Sentences, with every table row, list item and heading its own unit."""
    units = []
    for block in re.split(r"\n\s*\n|\n(?=\s*[|#*-])", text):
        block = re.sub(r"\s+", " ", block).strip()
        units += [part for part in re.split(r"(?<=[.;!?])\s+(?=[A-Z`*|(-])", block) if part]
    return units


def _names(sentence, signal):
    return bool(re.search(r"(?<![\w$])" + re.escape(signal) + r"(?![\w$])", sentence))


def documented_polarity(project, signal):
    """({active level: [quotes]}) from the document sentences that name the reset with its active
    level (active-low / active-high, asserted low / high)."""
    pattern = re.compile(r"\b(?:active[- ](low|high)|(low|high)[- ]active|asserted[- ](low|high))\b", re.I)
    found = {}
    for name, text in _documents(project):
        for sentence in _sentences(text):
            if _names(sentence, signal):
                for match in pattern.finditer(sentence):
                    level = 0 if next(group for group in match.groups() if group).lower() == "low" else 1
                    found.setdefault(level, []).append(f"{name}: {sentence.strip()[:240]}")
    return found


def shift_constraints(project, signal):
    """The document sentences that constrain the reset during scan shifting."""
    return [f"{name}: {sentence.strip()[:240]}" for name, text in _documents(project) for sentence in _sentences(text)
            if _names(sentence, signal) and re.search(r"\bshift(?:s|ing|ed)?\b", sentence, re.I)]


def _documents(project):
    folder = Path(project) / "input/docs"
    paths = sorted(path for path in folder.rglob("*") if path.is_file()
                   and path.suffix.lower() in (".md", ".txt", ".markdown")) if folder.is_dir() else []
    return [(str(path.relative_to(project)), path.read_text(errors="replace")) for path in paths]


def _mentions(sentence, signal):
    return bool(re.search(r"\breset\b", sentence, re.I)
                or re.search(r"(?<![\w$])" + re.escape(signal) + r"(?![\w$])", sentence))


def documented_minimum_ns(project, signal, period_ns):
    """(longest documented minimum reset assertion time in ns, [quoted sources]) or (None, reason).

    A sentence counts when it names the reset (the word or the signal) and states an assertion
    lasting at least a time; clock periods and cycles are taken at the declared clock period."""
    found, quotes = [], []
    for name, text in _documents(project):
        for sentence in _sentences(text):
            if not _mentions(sentence, signal):
                continue
            for pattern in _ASSERTION:
                for match in pattern.finditer(sentence):
                    number = match.group(1).lower()
                    value = float(_WORDS.get(number, number))
                    unit = match.group(2).lower()
                    scale = {"ps": 1e-3, "ns": 1.0, "us": 1e3, "µs": 1e3, "ms": 1e6}.get(unit)
                    if scale is None:
                        if not period_ns:
                            continue    # stated in clock periods, and no clock period is declared
                        scale = float(period_ns)
                    found.append(value * scale)
                    quotes.append(f"{name}: {sentence.strip()[:240]}")
    if not found:
        return None, "the design documents state no minimum assertion time for the reset"
    return max(found), quotes


def documented_release(project, signal, inputs):
    """What the documents require around the reset: input levels while the reset is driven and
    released ("release occurs with CS high and SCLK low": each word before high/low that names
    exactly one input pin, by the whole name or one of its underscore parts), and the time the
    release must stay away from a rising clock edge ("stable at least 10 ns before and after a
    rising clock edge"). ({pin: "0"/"1"}, margin ns or None, [quotes]); ValueError on a word that
    names several pins or a pin given both levels."""
    others = [name for name in inputs if name != signal]
    parts = {name: {part for part in re.split(r"[_\W\d]+", name.lower()) if part} for name in others}
    levels, margins, quotes = {}, [], []
    for name, text in _documents(project):
        for sentence in _sentences(text):
            if not (_mentions(sentence, signal) and re.search(r"\breleas", sentence, re.I)):
                continue
            used = False
            for word, level in re.findall(r"\b([A-Za-z_][\w]*)\s+(high|low)\b", sentence, re.I):
                if _names(word, signal) or word.lower() in ("reset", "is", "be", "driven", "drive", "held", "stays"):
                    continue
                hits = [pin for pin in others if pin.lower() == word.lower() or word.lower() in parts[pin]]
                if len(hits) > 1:
                    raise ValueError(f"'{word}' in a reset sentence names several input pins {hits}: {sentence[:160]}")
                if hits:
                    value = "1" if level.lower() == "high" else "0"
                    if levels.get(hits[0], value) != value:
                        raise ValueError(f"the documents give {hits[0]} both levels around the reset")
                    levels[hits[0]] = value
                    used = True
            for number, unit in re.findall(r"stable\s+(?:for\s+)?at\s+least\s+(\d+(?:\.\d+)?)\s*(ps|ns|us)\s+before"
                                           r"\s+and\s+after\s+(?:a|the|any|each)?\s*rising", sentence, re.I):
                margins.append(float(number) * {"ps": 1e-3, "ns": 1.0, "us": 1e3}[unit.lower()])
                used = True
            if used:
                quotes.append(f"{name}: {sentence.strip()[:240]}")
    return levels, (max(margins) if margins else None), quotes


def reset_held_outside_shift(project, signal):
    """The first document sentence that holds the reset at a fixed level without restricting it
    to scan shifting, or None. The L20 scan intent records only the level during shifting."""
    held = re.compile(r"\b(?:hold|held|holds|tie|tied|ties|keep|kept|keeps)\b[^.;]*?(?<![\w$])`?" + re.escape(signal)
                      + r"`?(?![\w$])[^.;]*?\b(?:(?:at|to)\s+(?:logic\s+)?[01]|high|low|inactive|de-?asserted)\b",
                      re.I)
    for name, text in _documents(project):
        for sentence in _sentences(text):
            if held.search(sentence) and not re.search(r"\bshift(?:s|ing|ed)?\b", sentence, re.I):
                return f"{name}: {sentence.strip()[:240]}"
    return None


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


def liberty_models(liberty_paths):
    """Per Liberty cell: input pins, output pins with their function / three_state trees, and the
    flip-flop or latch group (state variables, clocked_on, clear, preset, clear_preset_var1/2,
    enable, data_in). A statetable or bus cell is kept without functions (its outputs unknown)."""
    from libparse import LibertyParser

    def text(value):
        return str(value).strip().strip('"').strip()

    cells = {}
    for path in map(Path, liberty_paths):
        with path.open(encoding="utf8") as stream:
            library = LibertyParser(stream).ast
        for cell in ([library] if library.id == "cell" else library.children):
            if cell.id != "cell":
                continue
            model = {"inputs": set(), "outputs": {}, "state": None, "opaque": False}
            for node in cell.children:
                if node.id in ("ff", "latch"):
                    names = [part.strip().strip('"') for arg in node.args for part in str(arg).split(",")]
                    attrs = {attr.id: text(attr.value) for attr in node.children if hasattr(attr, "value")}
                    model["state"] = {"kind": node.id, "vars": tuple(name for name in names if name)[:2], **attrs}
                elif node.id in ("statetable", "bus", "bundle", "ff_bank", "latch_bank"):
                    model["opaque"] = True
                elif node.id == "pin":
                    attrs = {attr.id: text(attr.value) for attr in node.children if hasattr(attr, "value")}
                    for name in (part.strip().strip('"') for arg in node.args for part in str(arg).split(",")):
                        direction = attrs.get("direction")
                        if direction == "input":
                            model["inputs"].add(name)
                        elif direction in ("output", "inout"):
                            model["outputs"][name] = {key: attrs[key] for key in ("function", "three_state")
                                                      if key in attrs}
                            if direction == "inout":
                                model["inputs"].add(name)
            cells[text(cell.args[0])] = model
    return cells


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
        _ports, self.cells, _drivers, _assigned, _tied = grader._cell_graph(netlist_text, top, outputs_only)
        _ports, body = grader.top_ports(netlist_text, top)
        self.assigns = [(_norm(left), _norm(right)) for left, right in
                        re.findall(r"assign\s+(\\\S+|[\w\[\]$.']+)\s*=\s*(\\\S+|[\w\[\]$.']+)\s*;", body)]
        self.trees, self.readers, self.drivers = {}, {}, {}
        for name, (cell, pins) in self.cells.items():
            model = models.get(cell)
            if model is None:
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


def _frames(inputs, enable, capture, reset, active, cycles, documented=None):
    """Per-cycle input levels: scan enable to capture with the reset inactive, `cycles` cycles
    with the reset asserted, release. Inputs the documents set around the reset take that level;
    the others keep the level the program holds them at while shifting (0)."""
    base = {name: "0" for name in inputs}
    base.update(documented or {})
    idle = {**base, enable: str(capture), reset: str(1 - active)}
    asserted = {**idle, reset: str(active)}
    return [idle] + [dict(asserted) for _ in range(cycles)] + [dict(idle)]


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


def decide(project, reset, period_ns):
    """The record's opening (dict) from the documents alone: the reset and its active level, and
    either the documented minimum assertion with the clock-idle cycles that cover it or, with
    `built` False, the reason no reset test may be built."""
    signal, inactive = reset["signal"], int(reset["shift_value"])
    record = {"schema": SCHEMA, "built": False, "reset": {"signal": signal, "active": 1 - inactive},
              "shift_level_source": f"L20 test_mode.reset: {signal} at {inactive} during scan shifting"}
    polarity = documented_polarity(project, signal)
    if set(polarity) != {1 - inactive}:
        record["reason"] = (f"no design document sentence states {signal}'s active level" if not polarity else
                            f"the documents' active level of {signal} ({polarity}) is not the opposite of its "
                            f"L20 shift level {inactive}")
        return record
    record["polarity_sources"] = polarity[1 - inactive]
    record["shift_constraint_sources"] = shift_constraints(project, signal)
    held = reset_held_outside_shift(project, signal)
    if held:
        record["reason"] = "a design document holds the reset outside scan shifting: " + held
        return record
    minimum, sources = documented_minimum_ns(project, signal, period_ns)
    if minimum is None:
        record["reason"] = sources
        return record
    if not period_ns:
        record["reason"] = "no clock period is declared to count the reset assertion in tester cycles"
        return record
    record.update(minimum_assertion_ns=minimum, minimum_sources=sources, period_ns=float(period_ns),
                  assert_cycles=max(1, math.ceil(minimum / float(period_ns) - 1e-9)))
    return record


def build(record, *, project, netlist_text, top, models, cells, inputs, clock, controls, capture_level):
    """Complete a `decide` record whose documents allow a reset test: the pattern and its expected
    unload from the good-machine simulation. `cells`: the scan cells in scan-in to scan-out order;
    `inputs`: the program's input pins (no clock). ValueError when the netlist cannot be simulated."""
    signal, active = record["reset"]["signal"], record["reset"]["active"]
    record = {**record, "netlist_sha256": hashlib.sha256(netlist_text.encode()).hexdigest(),
              "scan_enable": {"pin": controls["scan_enable"], "capture": int(capture_level)}}
    if signal not in inputs:
        return {**record, "reason": f"the reset {signal!r} is not an input pin of the program"}
    machine = GoodMachine(netlist_text, top, models)
    missing = [cell for cell in cells if cell not in machine.cells or machine.cells[cell][0] not in models
               or models[machine.cells[cell][0]].get("state") is None]
    if missing:
        raise ValueError(f"scan cells without a Liberty flip-flop in the netlist: {missing[:5]}")
    try:
        documented, margin, release_sources = documented_release(project, signal, inputs)
    except ValueError as exc:
        return {**record, "reason": str(exc)}
    if controls["scan_enable"] in documented:
        return {**record, "reason": "a document sets the scan enable around the reset"}
    record.update(release_levels=documented, release_margin_ns=margin, release_sources=release_sources)
    frames = _frames(inputs, controls["scan_enable"], capture_level, signal, active, record["assert_cycles"],
                     documented)
    clocked = [{**frame, clock: "0"} for frame in frames]
    shift = {**frames[-1], controls["scan_enable"]: str(1 - int(capture_level)), controls["scan_in"]: "X",
             signal: str(1 - active), clock: "0"}
    forced, _ = _simulate(machine, cells, {}, clocked, shift)
    load = {cell: str(1 - forced[cell]) if forced[cell] is not None else "0" for cell in cells}
    unload, unsteady = _simulate(machine, cells, {cell: int(value) for cell, value in load.items()}, clocked, shift)
    changed = [cell for cell in cells if unload[cell] is not None and str(unload[cell]) != load[cell]]
    record.update(cells_reset_to_0=sum(1 for cell in cells if forced[cell] == 0),
                  cells_reset_to_1=sum(1 for cell in cells if forced[cell] == 1),
                  cells_not_reset=sum(1 for cell in cells if forced[cell] is None),
                  cells_unknown=sum(1 for cell in cells if unload[cell] is None),
                  cells_changed_by_reset=len(changed), unsteady_clock_instances=len(unsteady))
    if not changed:
        return {**record, "reason": "the reset changes no scan cell in the good-machine simulation"}
    record.update(built=True, inputs=list(inputs), patterns=[{
        "load": load,
        "frames": frames,
        "unload": {cell: "X" if unload[cell] is None else "LH"[unload[cell]] for cell in cells}}])
    return record


STEP_NAME = "Static reset test (good-machine simulation)"


def generate(project, directory, *, state, config, reset, capture_level, libraries):
    """Step 74: decide from the documents, build, and write the reset-test record next to the Fault
    test vectors of this run. Returns (detail sentence, native step or None, report paths); the
    step is NOT_MEASURED when the documents allow the test and it cannot be built."""
    import atpg_pattern_replay
    import serial_scan_stil
    from librelane.steps import StepException

    project, directory = Path(project), Path(directory)
    path = project / RECORD
    path.unlink(missing_ok=True)
    if not isinstance(reset, dict) or not reset.get("signal") or reset.get("shift_value") not in (0, 1):
        return "", None, []      # no documented reset: the program stays as it was
    try:
        period = config.get("CLOCK_PERIOD")
        record = decide(project, reset, float(period) if period not in (None, "") else None)
        if record.get("assert_cycles"):
            context = atpg_pattern_replay._context(project, state, config)
            record = build(record, project=project, netlist_text=Path(str(state["nl"])).read_text(), top=config["DESIGN_NAME"],
                           models=liberty_models(libraries), cells=[_norm(cell) for cell in context.chain.cells],
                           inputs=serial_scan_stil.program_inputs(context), clock=context.controls["clock"],
                           controls=context.controls, capture_level=capture_level)
        if (project / TV).is_file():
            record["tv_sha256"] = _sha256(project / TV)
    except (StepException, OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError) as exc:
        detail = f"Static reset test not built: {type(exc).__name__}: {exc}."
        return detail, {"name": STEP_NAME, "ran": True, "exit_code": None, "status": "NOT_MEASURED",
                        "detail": detail}, []
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1) + "\n")
    copy = directory / "reset_test.json"
    copy.write_text(path.read_text())
    if not record["built"]:
        return f"Static reset test not built: {record['reason']}.", None, [str(copy)]
    detail = (f"Static reset test built: reset {record['reset']['signal']} asserted to {record['reset']['active']} for "
              f"{record['assert_cycles']} clock-idle cycles of {record['period_ns']:g} ns (documented minimum "
              f"{record['minimum_assertion_ns']:g} ns) between a scan load and an unload; good-machine simulation: "
              f"{record['cells_changed_by_reset']} of {len(record['patterns'][0]['load'])} scan cells changed by the "
              f"reset ({record['cells_reset_to_0']} cleared, {record['cells_reset_to_1']} preset, "
              f"{record['cells_unknown']} not predicted).")
    return detail, {"name": STEP_NAME, "ran": True, "exit_code": 0, "status": "PASS"}, [str(copy)]


def program_patterns(project, cells, inputs):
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
    tv = project / TV
    if not tv.is_file() or record.get("tv_sha256") != _sha256(tv):
        raise ValueError("the reset-test record belongs to another ATPG run than the test vectors")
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
        margin = record.get("release_margin_ns")
        if margin is not None and (type(margin) not in (int, float) or margin < 0):
            raise ValueError("the reset-test record has an unreadable release margin")
        built.append({"load": [load[cell] for cell in cells], "unload": [unload[cell] for cell in cells],
                      "frames": [{name: frame[name] for name in inputs} for frame in frames],
                      "hold": {"pin": reset["signal"], "level": str(reset["active"]), "cycles": asserted,
                               "minimum_ns": float(minimum), "release_frame": release,
                               "release_margin_ns": None if margin is None else float(margin)}})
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
