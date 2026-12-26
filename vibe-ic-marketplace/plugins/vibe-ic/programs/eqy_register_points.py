#!/usr/bin/env python3
"""Compare two netlists register by register when they have several independent clocks.

`clk2fflogic` replaces each flip-flop by samplers whose names differ on the two
sides, so EQY loses its match points and one partition grows to the whole design.
Here every flip-flop keeps one named output net and becomes one state bit of a common
step: it loads its data in a step in which its clock input is 1, and takes its
asynchronous reset value while its reset is active. A step with a clock input at 1 is
one active edge of that clock. As in clk2fflogic, D is sampled before the edge:
the current reset masks the visible output now and the stored value in the next step.
The clock inputs stay free and separate, so every order
of edges, simultaneous edges included, is a trace of this model, and a flip-flop on the
wrong clock is a difference. The state bits are `$_FF_` cells without a clock pin: a
prover that sees a clock pin assumes the level of that clock before the edge, and the
clock is an ordinary input here. The model applies only where that holds: every clock and asynchronous reset
is a module input, the clocks drive nothing but flip-flop clocks, each clock has
one active edge, and there is no latch.

The names of the registers are proposals and never evidence. A register whose name
synthesis lost is paired with the register of the other side that computes the same
next state in simulated induction (random states, equal registers held equal). EQY
then proves the next state of every pair; a wrong pair is a failed partition, not a
proof.
"""
from __future__ import annotations

import collections
import json
import random
import re
from pathlib import Path

_LOGIC = {
    "$_BUF_": lambda a: a, "$_NOT_": lambda a: ~a,
    "$_AND_": lambda a, b: a & b, "$_NAND_": lambda a, b: ~(a & b),
    "$_OR_": lambda a, b: a | b, "$_NOR_": lambda a, b: ~(a | b),
    "$_XOR_": lambda a, b: a ^ b, "$_XNOR_": lambda a, b: ~(a ^ b),
    "$_ANDNOT_": lambda a, b: a & ~b, "$_ORNOT_": lambda a, b: a | ~b,
    "$_MUX_": lambda a, b, s: (b & s) | (a & ~s),
}
_GENERATED = re.compile(r"_\d+_(?:\..*)?")


def clock_step_map() -> str:
    """Yosys techmap: every flip-flop as one state bit of a common step, with a marked output net."""
    modules = []
    for edge in "PN":
        for reset in ("", *(sign + value for sign in "PN" for value in "01")):
            hold, load = ("q", "D") if edge == "P" else ("D", "q")
            body = [f'  (* vibeic_edge = "{edge}" *) \\$_MUX_ enable (.A({hold}), .B({load}), .S(C), .Y(e));']
            if reset:
                value = f"1'b{reset[1]}"
                pins = lambda data: f".A({value}), .B({data})" if reset[0] == "N" else f".A({data}), .B({value})"
                body += ["  (* vibeic_register *) wire q;\n  wire s;\n  wire d;",
                         f'  (* vibeic_reset = "{reset}" *) \\$_MUX_ clear ({pins("e")}, .S(R), .Y(d));',
                         f"  (* vibeic_visible *) \\$_MUX_ visible ({pins('s')}, .S(R), .Y(q));",
                         "  \\$_FF_ state (.D(d), .Q(s));"]
            else:
                body += ["  (* vibeic_register *) wire q;", "  \\$_FF_ state (.D(e), .Q(q));"]
            body.sort(key=lambda line: " wire " not in line)
            modules.append(f"module \\$_DFF_{edge}{reset}_ (input D, C{', R' if reset else ''}, output Q);\n"
                           # Explicit power-up state must survive. Leave initialized cells to clk2fflogic.
                           "  parameter _TECHMAP_WIREINIT_Q_ = 1'bx;\n"
                           "  wire _TECHMAP_FAIL_ = _TECHMAP_WIREINIT_Q_ !== 1'bx;\n"
                           "  wire e, n;\n" + "\n".join(body) + "\n"
                           "  \\$_NOT_ first (.A(q), .Y(n));\n  \\$_NOT_ second (.A(n), .Y(Q));\nendmodule\n")
    return "".join(modules)


def lowering(side: str, techmap: Path) -> list[str]:
    """Commands that replace the clock lowering on one side of the EQY script."""
    return ["simplemap t:$not t:$logic_not", "opt_expr -keepdc", "opt_clean",
            "dffunmap", "simplemap t:$*dff*", f"techmap -map {techmap} t:$_DFF_*", "opt_clean",
            "rename -hide a:vibeic_register", f"rename -enumerate -pattern vibeic_{side}_% a:vibeic_register"]


def _bit_index(net, position):
    """Yosys JSON bits are LSB-first, even when the HDL range ascends."""
    return net.get("offset", 0) + (len(net["bits"]) - 1 - position if net.get("upto") else position)


class _Side:
    def __init__(self, path: Path, top: str, side: str):
        module = json.loads(Path(path).read_text())["modules"][top]
        self.side, self.names = side, collections.defaultdict(list)
        for name, net in module["netnames"].items():
            for index, bit in enumerate(net["bits"]):
                index = _bit_index(net, index)
                self.names[bit].append((bool(net.get("hide_name")), f"{name}[{index}]" if len(net["bits"]) > 1 else name))
        self.ports = set(module["ports"])
        self.cell_names = set(module["cells"])
        self.marked = {name for name, net in module["netnames"].items()
                       if "vibeic_register" in net.get("attributes", {})}
        self.occupied = self.ports | set(module["netnames"]) | self.cell_names
        self.inputs = {bit: f"{name}[{_bit_index(port, index)}]" for name, port in module["ports"].items()
                       if port["direction"] in {"input", "inout"}
                       for index, bit in enumerate(port["bits"]) if type(bit) is int}
        self.flops, self.unknown, logic, inverted = [], set(), {}, collections.defaultdict(list)
        self.enables, driver, visible, readers = {}, {}, {}, collections.defaultdict(set)
        for name, cell in module["cells"].items():
            pins = {pin: bits[0] for pin, bits in cell["connections"].items() if len(bits) == 1}
            for pin, bit in pins.items():
                if pin not in "YQ":
                    readers[bit].add((name, pin))
            if cell["type"] in _LOGIC and "Y" in pins:
                driver[pins["Y"]] = name, pins, cell["attributes"]
                if "vibeic_visible" in cell["attributes"]:
                    visible.update({pins["A"]: pins["Y"], pins["B"]: pins["Y"]})
                logic[pins["Y"]] = (_LOGIC[cell["type"]], [pins[pin] for pin in "ABS" if pin in pins])
                if cell["type"] in {"$_NOT_", "$_BUF_"}:
                    inverted[pins["A"]].append((pins["Y"], cell["type"] == "$_NOT_"))
            elif cell["type"] == "$scopeinfo" and not cell["connections"]:
                continue  # Flattening metadata with no signal pins.
            elif cell["type"] != "$_FF_":
                self.unknown.add(cell["type"])
        for cell in module["cells"].values():
            if cell["type"] != "$_FF_":
                continue
            data, state = cell["connections"]["D"][0], cell["connections"]["Q"][0]
            flop = {"D": data, "Q": state, "reset": None, "level": "", "value": 0, "seen": state}
            name, pins, marks = driver.get(data, (None, {}, {}))
            if "vibeic_reset" in marks:
                flop.update(reset=pins["S"], level=marks["vibeic_reset"][0], value=int(marks["vibeic_reset"][1]))
                flop["seen"] = visible.get(state, state)
                name, pins, marks = driver.get(pins["B" if flop["level"] == "N" else "A"], (None, {}, {}))
                # Compare reset domains at the input. Keep the actual inverter
                # and both muxes in the next-state logic and in EQY.
                reset = flop["reset"]
                if reset not in self.inputs and reset in driver:
                    source, ports, _ = driver[reset]
                    if module["cells"][source]["type"] == "$_NOT_" and ports["A"] in self.inputs:
                        flop.update(reset=ports["A"], level="N" if flop["level"] == "P" else "P")
            flop.update(clock=pins.get("S"), edge=marks.get("vibeic_edge"))
            self.enables[name] = flop["clock"]
            self.flops.append(flop)
        self.logic, self.order = logic, self._order(logic)
        self.point = [next((name for _, name in self.names[flop["seen"]] if name.startswith(f"vibeic_{side}_")), None)
                      for flop in self.flops]
        self.known = [self._public(flop["seen"], inverted) for flop in self.flops]
        self.readers = readers

    def _order(self, logic):
        order, state = [], {}
        for flop in self.flops:
            stack = [flop["D"]]
            while stack:
                bit = stack[-1]
                if bit not in logic or state.get(bit) == 2:
                    stack.pop()
                elif bit not in state:
                    state[bit] = 1
                    stack.extend(source for source in logic[bit][1] if source in logic and source not in state)
                else:
                    state[bit] = 2
                    order.append((bit, *logic[bit]))
                    stack.pop()
        return order

    def _public(self, bit, inverted):
        """Names of a register output, read through pairs of inverters."""
        seen, pending, names = {(bit, False)}, [(bit, False)], set()
        while pending:
            net, odd = pending.pop()
            if not odd:
                names.update(name for hidden, name in self.names[net]
                             if not hidden and not _GENERATED.fullmatch(name)
                             and not name.startswith(f"vibeic_{self.side}_"))
            for output, inverts in inverted[net]:
                if (output, odd ^ inverts) not in seen:
                    seen.add((output, odd ^ inverts))
                    pending.append((output, odd ^ inverts))
        return names

    def domain(self, flop):
        return (self.inputs.get(flop["clock"]), flop["edge"], self.inputs.get(flop["reset"]), flop["level"])

    def independent_clocks(self):
        """Clock inputs of this side, or None where the clock model does not apply."""
        edges = collections.defaultdict(set)
        for flop in self.flops:
            clock, edge, reset, level = self.domain(flop)
            if clock is None or edge is None or (level and reset is None):
                return None
            edges[flop["clock"]].add(edge)
        if (self.unknown or None in self.point or any(len(edge) != 1 for edge in edges.values())
                or any(self.enables.get(name) != clock or pin != "S"
                       for clock in edges for name, pin in self.readers[clock])):
            return None
        return {self.inputs[clock]: edge for clock, edge in edges.items()}

    def active(self, name, draw):
        """Random values of one input: a clock mostly loads and a reset is mostly inactive."""
        high = {self.domain(flop)[0] for flop in self.flops if flop["edge"] == "P"}
        high |= {self.domain(flop)[2] for flop in self.flops if flop["level"] == "N"}
        low = {self.domain(flop)[0] for flop in self.flops if flop["edge"] == "N"}
        low |= {self.domain(flop)[2] for flop in self.flops if flop["level"] == "P"}
        return draw() | draw() | draw() if name in high else draw() & draw() & draw() if name in low else draw()

    def next_state(self, state, inputs, mask):
        value = {"0": 0, "1": mask, "x": 0, "z": 0}
        value.update((bit, inputs[name]) for bit, name in self.inputs.items())
        value.update((flop["Q"], bits) for flop, bits in zip(self.flops, state))
        for bit, function, sources in self.order:
            value[bit] = function(*(value.get(source, 0) for source in sources)) & mask
        return [value.get(flop["D"], 0) for flop in self.flops]

    def support(self, index):
        registers = {flop["Q"]: number for number, flop in enumerate(self.flops)}
        seen, pending, found = set(), [self.flops[index]["D"]], set()
        while pending:
            bit = pending.pop()
            if bit in seen:
                continue
            seen.add(bit)
            if bit in registers:
                found.add(registers[bit])
            elif bit in self.logic:
                pending.extend(self.logic[bit][1])
        return found


class _Random:
    """Random steps of both sides, as many at a time as fit in about half a gigabyte."""

    def __init__(self, gold, gate, seed):
        self.gold, self.gate, self.source = gold, gate, random.Random(seed)
        self.width = max(256, min(1 << 14, (1 << 32) // (1 + len(gold.logic) + len(gate.logic))))
        self.names = sorted({*gold.inputs.values(), *gate.inputs.values()})

    def draw(self):
        return self.source.getrandbits(self.width)

    def step(self, state):
        inputs = {name: self.gold.active(name, self.draw) for name in self.names}
        return {side: side.next_state(state[side], inputs, (1 << self.width) - 1) for side in (self.gold, self.gate)}


def _by_name(gold, gate):
    """{gold index: gate index} of the registers that share a name."""
    owner = {}
    for number, names in enumerate(gate.known):
        for name in names:
            owner.setdefault(name, number)
    pairs, taken = {}, set()
    for number, names in enumerate(gold.known):
        for name in sorted(names):
            other = owner.get(name)
            if (other is not None and other not in taken
                    and gold.domain(gold.flops[number]) == gate.domain(gate.flops[other])
                    and gold.flops[number]["value"] == gate.flops[other]["value"]):
                pairs[number] = other
                taken.add(other)
                break
    return pairs


def _by_behavior(gold, gate, named, seed=1):
    """Pairs of registers without a common name that compute the same next state.

    Named pairs take independent random values. All other registers start equal and
    are separated until no random step separates them any further."""
    steps = _Random(gold, gate, seed)
    draw = steps.draw
    taken = set(named.values())
    free = [(gold, number) for number in range(len(gold.flops)) if number not in named]
    free += [(gate, number) for number in range(len(gate.flops)) if number not in taken]
    group = {entry: hash((entry[0].domain(entry[0].flops[entry[1]]), entry[0].flops[entry[1]]["value"]))
             for entry in free}
    quiet = 0
    while free and quiet < 16:
        values = collections.defaultdict(draw)
        state = {gold: [0] * len(gold.flops), gate: [0] * len(gate.flops)}
        for number, other in named.items():
            state[gold][number] = state[gate][other] = draw()
        for entry in free:
            state[entry[0]][entry[1]] = values[group[entry]]
        following = steps.step(state)
        split = {entry: hash((group[entry], following[entry[0]][entry[1]])) for entry in free}
        quiet = quiet + 1 if len(set(split.values())) == len(set(group.values())) else 0
        if not quiet:
            group = split
    members = collections.defaultdict(lambda: {gold: [], gate: []})
    for entry in free:
        members[group[entry]][entry[0]].append(entry[1])
    return {sides[gold][0]: sides[gate][0] for sides in members.values()
            if len(sides[gold]) == len(sides[gate]) == 1}


def _disagreeing(gold, gate, pairs, seed=2):
    """Pairs whose next states differ in some random state, reachable or not."""
    steps, found = _Random(gold, gate, seed), set()
    draw = steps.draw
    for _ in range(16):
        state = {gold: [draw() for _ in gold.flops], gate: [draw() for _ in gate.flops]}
        for number, other in pairs.items():
            state[gate][other] = state[gold][number]
        following = steps.step(state)
        found.update(number for number, other in pairs.items() if following[gold][number] != following[gate][other])
    return found


def register_points(gold_json: Path, gate_json: Path, top: str, recoded=()):
    """Match lines for the EQY script, or (None, reason).

    `recoded` holds the state words synthesis recoded. One of them is not a match
    point where a reader relies on its code being valid: EQY then proves its readers
    together with the register instead of over codes that never occur."""
    gold, gate = _Side(gold_json, top, "gold"), _Side(gate_json, top, "gate")
    clocks = gold.independent_clocks(), gate.independent_clocks()
    if None in clocks or clocks[0] != clocks[1]:
        return None, "its clocks are not the same independent module inputs on both sides"
    pairs = _by_name(gold, gate)
    named = len(pairs)
    pairs.update(_by_behavior(gold, gate, pairs))

    def word(name):
        base = re.sub(r"\[\d+\]$", "", name)
        return next((item for item in recoded if base == item or base.endswith("." + item)), None)

    held = set()
    for number in _disagreeing(gold, gate, pairs):
        for side, index in ((gold, number), (gate, pairs[number])):
            held.update(filter(None, (word(name) for item in side.support(index) for name in side.known[item])))
    # Ordinary wire aliases are deliberately hidden before issuing renames.
    # Ports, cells and marked state wires are not hidden, on either side.
    # Reserve them even when a normal public name would otherwise be preferred.
    lines, groups = {"gold": [], "gate": []}, collections.defaultdict(list)
    used = (gold.ports | gate.ports | gold.cell_names | gate.cell_names | gold.marked | gate.marked
            | set(gold.point) | set(gate.point))
    occupied = gold.occupied | gate.occupied
    fallback = 0
    for number, other in sorted(pairs.items()):
        names = gold.known[number] & gate.known[other] or gold.known[number]
        if any(word(name) in held for name in names if word(name)):
            continue
        name = next((name for name in sorted(names, key=lambda item: (len(item), item)) if name not in used
                     and re.sub(r"\[\d+\]$", "", name) not in used), None)
        if name is None:
            # Even an unrelated port, cell or a state point on the opposite
            # side may already have a legal name in our generated namespace.
            while True:
                name = f"vibeic_register_{fallback}"
                fallback += 1
                if name not in used and name not in occupied:
                    break
        used.add(name)
        lines["gold"].append(f"rename {gold.point[number]} {name}")
        lines["gate"].append(f"rename {gate.point[other]} {name}")
        # One output byte per partition: its bits share most of their logic.
        if bit := re.fullmatch(r"(.*)\[(\d+)\]", name):
            groups[bit[1], int(bit[2]) // 8].append(name)
    for side in lines:
        # Every other internal net of this side is hidden, so only registers and ports are compared.
        lines[side] = ["rename -hide w:* a:vibeic_register %d", f"cd {top}", *lines[side], "cd ..",
                       f"rename -hide w:vibeic_{side}_*"]
    unmatched = {side.side: len(side.flops) - len(pairs) for side in (gold, gate)}
    detail = (f"{len(pairs)} registers matched, {named} by name and {len(pairs) - named} by equal simulated next state; "
              f"left to the solvers: {unmatched['gold']} gold and {unmatched['gate']} gate register(s)"
              + (f", recoded state words {', '.join(sorted(held))}" if held else "") + ".")
    return {**lines, "groups": [names for names in groups.values() if len(names) > 1]}, detail
