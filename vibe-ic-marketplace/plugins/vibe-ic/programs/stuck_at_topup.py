#!/usr/bin/env python3
"""Deterministic stuck-at top-up of Fault's test vectors (Step 74).

Fault generates random vectors, drops the faults they detect and compacts what
is left. A fault that random vectors rarely excite or propagate stays without a
test. A production ATPG then targets every remaining fault deterministically:
it either finds a test for it or proves that none exists under the test's own
pin constraints. This program does that second phase on Fault's own result.

Model: the native fault universe (`production_test_fault_grade.fault_sites`, a
pin connection or port bit stuck at 0 and at 1; input pins are branch faults,
outputs and ports stem faults) on the single-frame full-scan view the native
parallel stage grades: every scan cell is loaded, the primary inputs take the
vector, the primary outputs are strobed, one capture edge, every cell's
captured value is unloaded. An asynchronous clear or preset holds its cell
while it is active. Cell functions come from the Liberty, never from names.
A three-state driver (a pad's bidirectional terminal included) is a buffer
when its Liberty enable is constant-on in the frame (netlist constants, tie
cells, held inputs), drives nothing when constant-off, and is otherwise an
unknown source for itself only. Unknown sources (that, x/z constants,
unconnected read pins, undriven nets) make every fault that reads one
undecided: never targeted with an assumed value, never dropped.

Constraints are Fault's own: the bypassed inputs keep their bypass values, the
reset keeps the level Fault held it at when Fault held it, the clock does not
toggle in the frame. Faults on the clock network are not targeted (one frame
cannot model a missing capture edge); the serial program decides them.

For every fault the vectors leave undetected a CNF miter (good and faulty
machine over the fault's cone, constants propagated, structurally hashed) is
given to the image's SAT solver. A model is a test: its free bits are filled,
the vector is fault-simulated against every remaining fault (fault dropping),
and only vectors that detect a fault no later vector detects are kept
(reverse-order compaction). Every kept vector's response comes from the same
simulation that reproduces Fault's goldens on Fault's own vectors first; a
mismatch there leaves Fault's file untouched. The caller (Step 74) publishes
the result only after a native replay of the appended vectors reproduces
those responses. UNSAT means no test under these constraints; it removes
nothing from any denominator. The output depends only on the inputs.

chip-AGNOSTIC: netlist, Liberty, Fault's TVInfo and the scan intent in; an
augmented TVInfo and a report out.
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

WORD = 64
TRUE = 1


# ---------------------------------------------------------------- Liberty
_TOKEN_RE = re.compile(r"\s*(?:([A-Za-z_][\w\[\]]*)|([01])|(.))")


def _function(text, names):
    """Python bitwise expression (over `names[i]` -> `v{i}`) of a Liberty function string.
    Operators: ! ' (not), & * and juxtaposition (and), | + (or), ^ (xor)."""
    tokens = []
    for name, const, other in _TOKEN_RE.findall(text.strip()):
        if name:
            if name not in names:
                raise ValueError(f"function {text!r} reads {name!r}")
            tokens.append(("v", f"v{names.index(name)}"))
        elif const:
            tokens.append(("v", "M" if const == "1" else "0"))
        elif other.strip():
            tokens.append(("op", other))
    pos = 0

    def peek():
        return tokens[pos] if pos < len(tokens) else (None, None)

    def primary():
        nonlocal pos
        kind, value = peek()
        if value == "!":
            pos += 1
            out = f"(M&~{primary()})"
        elif value == "(":
            pos += 1
            out = disjunction()
            if peek()[1] != ")":
                raise ValueError(f"unbalanced function {text!r}")
            pos += 1
        elif kind == "v":
            pos += 1
            out = value
        else:
            raise ValueError(f"unreadable function {text!r}")
        while peek()[1] == "'":
            pos += 1
            out = f"(M&~{out})"
        return out

    def conjunction():
        nonlocal pos
        out = primary()
        while True:
            kind, value = peek()
            if value in ("&", "*"):
                pos += 1
            elif not (kind == "v" or value in ("!", "(")):
                return out
            out = f"({out}&{primary()})"

    def exclusive():
        nonlocal pos
        out = conjunction()
        while peek()[1] == "^":
            pos += 1
            out = f"({out}^{conjunction()})"
        return out

    def disjunction():
        nonlocal pos
        out = exclusive()
        while peek()[1] in ("|", "+"):
            pos += 1
            out = f"({out}|{exclusive()})"
        return out

    out = disjunction()
    if pos != len(tokens):
        raise ValueError(f"unreadable function {text!r}")
    return out


def _compile(text, pins):
    """(names read, fn(M, *values)) of a Liberty function over `pins`; generated code holds only
    v<i>, M, 0 and the bitwise operators."""
    used = [name for name in pins if re.search(r"(?<![\w\[\]])" + re.escape(name) + r"(?![\w\[\]])", text)]
    body = _function(text, used)
    return used, eval("lambda M" + "".join(f", v{i}" for i in range(len(used))) + f": ({body}) & M",
                      {"__builtins__": {}})


def liberty_cells(paths):
    """{cell: {"inputs", "outputs": {pin: function or None}, "three_state": {pin: enable function},
    "inouts", "supplies", "ff": {...} or None, "unsupported": reason}}. An inout pin with a
    function is a three-state driver that its cell's other functions may also read; an inout pin
    without one (a supply or bond terminal) carries no logic."""
    from libparse import LibertyParser

    cells = {}
    for path in map(Path, paths):
        stream = path.open(encoding="utf8")
        try:
            library = LibertyParser(stream).ast
        finally:
            try:
                stream.close()
            except OSError:   # some libparse builds close the descriptor themselves
                pass
        for cell in ([library] if library.id == "cell" else library.children):
            if cell.id != "cell":
                continue
            info = {"inputs": [], "outputs": {}, "three_state": {}, "inouts": [], "supplies": [],
                    "ff": None, "unsupported": None}
            for node in cell.children:
                if node.id in ("bus", "bundle", "latch", "latch_bank", "ff_bank", "statetable"):
                    info["unsupported"] = f"Liberty {node.id} group"
                elif node.id == "ff":
                    attrs = {attr.id: str(attr.value).strip('"') for attr in node.children if hasattr(attr, "value")}
                    info["ff"] = {"state": [str(arg).strip('"') for arg in node.args], **attrs}
                elif node.id == "pin":
                    name = str(node.args[0]).strip('"')
                    attrs = {attr.id: str(attr.value).strip('"') for attr in node.children if hasattr(attr, "value")}
                    direction = attrs.get("direction")
                    if direction == "input":
                        info["inputs"].append(name)
                    elif direction == "output" or (direction == "inout" and "function" in attrs):
                        info["outputs"][name] = attrs.get("function")
                        if direction == "inout":
                            info["inouts"].append(name)
                    elif direction == "inout":
                        info["supplies"].append(name)
                    if "three_state" in attrs and name in info["outputs"]:
                        info["three_state"][name] = attrs["three_state"]
            cells[str(cell.args[0]).strip('"')] = info
    return cells


# ---------------------------------------------------------------- model
class Unsupported(ValueError):
    pass


class UnknownSource(Exception):
    """A fault's miter reads an unknown source: the fault is undecided."""


_CONSTANT_RE = re.compile(r"^(\d*)'[sS]?([bBhHoOdD])([0-9a-fA-FxXzZ?_]+)$")
_ASSIGN_RE = re.compile(r"^\s*assign\s+(\\\S+|\S+)\s*=\s*(\\\S+|[^;\s]+)\s*;", re.M)


def _constant_of(fn, nets, value, limit=10):
    """0 or 1 when fn(nets) is the same for every value of its nets not in `value`, else None."""
    free = [index for index, net in enumerate(nets) if net not in value]
    if len(free) > limit:
        return None
    seen = set()
    for row in range(1 << len(free)):
        args = [value.get(net, 0) for net in nets]
        for bit, index in enumerate(free):
            args[index] = (row >> bit) & 1
        seen.add(fn(1, *args) & 1)
        if len(seen) > 1:
            return None
    return seen.pop()


class Model:
    """Single-frame full-scan view. Nodes evaluate in one order: combinational outputs and the
    in-frame value of every cell with an asynchronous clear/preset (its loaded value while
    neither is active).

    A three-state driver (a pad's bidirectional terminal included) whose enable is constant in
    the frame, from netlist constants and the held inputs, is a buffer (enabled) or drives
    nothing (disabled). Any other one is refused for itself only: its output is an unknown
    source. So are x/z constants, unconnected inputs a function reads and undriven nets. A
    fault whose activation or propagation reads an unknown source is undecided: never
    targeted, never dropped (`unknown_reach`)."""

    def __init__(self, netlist_text, top, cells, clock, *, fixed=None, input_ports=None):
        import production_test_fault_grade as grade
        import sdf_gate_sim as native

        ports, self.sites = grade.fault_sites(netlist_text, top)
        if input_ports is not None:
            # the grader's bridge: an inout chip pin the declared binding names as an input is one
            ports = grade.logical_ports(ports, input_ports)
        _, body = grade.top_ports(netlist_text, top)
        self.inputs, self.outputs = [], []
        for port in ports:
            names = [port["name"]] if port["left"] is None else [
                f"{port['name']}[{bit}]" for bit in range(min(port["left"], port["right"]),
                                                          max(port["left"], port["right"]) + 1)]
            if port["direction"] not in ("input", "output"):
                raise Unsupported(f"port {port['name']} is {port['direction']}")
            (self.inputs if port["direction"] == "input" else self.outputs).extend(names)
        self.net, self.names = {}, []
        for name in self.inputs + self.outputs:
            self._id(name)
        self.nodes = []      # (out net, fn, [(net, branch site)], kind) kind: "g" or flop index
        self.flops = []
        self.inst_cell, self.pin_net = {}, {}
        self.unknown = {}    # net -> label of an unknown value source
        self.refused = {}    # instance -> reason its three-state output is an unknown source
        self.directions = {}  # instance -> "drives" / "high impedance" for proven three-state drivers
        self._pending = []
        for statement in native._INSTANCE_STMT_RE.finditer(body):
            if statement[1] in ("module", "input", "output", "inout", "wire", "assign", "reg"):
                continue
            inst, cell = statement[2].lstrip("\\").strip(), statement[1]
            info = cells.get(cell)
            if info is None:
                raise Unsupported(f"cell {cell} has no Liberty description")
            if info["unsupported"]:
                raise Unsupported(f"cell {cell}: {info['unsupported']}")
            self.inst_cell[inst] = cell
            pins = {}
            for pin, net in native._CONN_RE.findall(statement[3]):
                if net.strip():
                    pins[pin.lstrip("\\")] = self.pin_net[f"{inst}.{pin.lstrip(chr(92))}"] = \
                        self._net(net, f"{inst}.{pin.lstrip(chr(92))}")
            self._instance(inst, cell, info, pins)
        for left, right in _ASSIGN_RE.findall(body):
            self.nodes.append((self._id(left.lstrip("\\")), lambda M, a: a,
                               [(self._net(right, f"assign {left.lstrip(chr(92))}"), None)], "g"))
        self.clock = clock
        self._resolve(fixed or {})
        self._order()
        inputs = {self.net[name] for name in self.inputs}
        for net in sorted(inputs & set(self.driver)):
            raise Unsupported(f"a cell drives input port {self.names[net]}")
        defined = inputs | set(self.driver) | {flop["load"] for flop in self.flops}
        for net in sorted(set(self.readers) | {self.net[name] for name in self.outputs}
                          | {n for flop in self.flops for n in flop["ins"].values()}):
            if net not in defined and net not in self.unknown:
                self.unknown[net] = f"undriven net {self.names[net]}"
        self._taint()
        self.site_kind = []
        port_names = set(self.inputs) | set(self.outputs)
        for site in self.sites:
            if site in port_names:
                self.site_kind.append(("stem", self.net[site]))
                continue
            inst, pin = site.rsplit(".", 1)
            info = cells[self.inst_cell[inst]]
            self.site_kind.append(("stem", self.pin_net[site]) if pin in info["outputs"] else ("branch", site))
        self.clock_sites = self._clock_sites()

    def _id(self, name):
        if name not in self.net:
            self.net[name] = len(self.net)
            self.names.append(name)
        return self.net[name]

    def _source(self, name, label):
        net = self._id(name)
        self.unknown[net] = label
        return net

    def _net(self, text, where):
        """Net id of a connection: a named net, or a netlist constant."""
        text = text.strip()
        match = _CONSTANT_RE.match(text.replace(" ", ""))
        if match:
            width, base, digits = match.groups()
            digits = digits.replace("_", "").lower()
            if width and int(width) != 1:
                raise Unsupported(f"{where} connects the {width}-bit constant {text}")
            if digits in ("x", "z", "?"):
                return self._source("\0" + where + "=" + text, f"constant {text} at {where}")
            if digits not in ("0", "1"):
                raise Unsupported(f"{where} connects the constant {text}")
            name = "\0constant" + digits
            if name not in self.net:
                self.nodes.append((self._id(name), _compile(digits, [])[1], [], "g"))
            return self.net[name]
        if "{" in text or "," in text or "'" in text:
            raise Unsupported(f"{where} connects {text}")
        return self._id(text.lstrip("\\"))

    def _instance(self, inst, cell, info, pins):
        readable = list(info["inputs"]) + list(info["inouts"])

        def net_of(pin):
            if pin not in pins:
                pins[pin] = self._source("\0" + inst + "." + pin, f"unconnected input {inst}.{pin}")
            return pins[pin]
        outs = [pin for pin in info["outputs"] if pin in pins]
        if info["ff"] is None:
            for out in outs:
                if info["outputs"][out] is None:
                    raise Unsupported(f"{cell}.{out} has no function")
                names, fn = _compile(info["outputs"][out], readable)
                node = (pins[out], fn, [(net_of(name), f"{inst}.{name}") for name in names], "g")
                if out in info["three_state"]:
                    enable = _compile(info["three_state"][out], readable)
                    self._pending.append((inst, node, enable[1], [net_of(name) for name in enable[0]]))
                else:
                    self.nodes.append(node)
            return
        ff = info["ff"]
        state = ff["state"][0]
        q = [out for out in outs if (info["outputs"][out] or "").strip() == state]
        if len(q) != 1 or len(outs) != 1 or not ff.get("next_state") or not ff.get("clocked_on"):
            raise Unsupported(f"flip-flop {cell} is not one output pin equal to its state")
        if info["three_state"] or info["inouts"]:
            raise Unsupported(f"flip-flop {cell} has a three-state or bidirectional pin")
        clocked = ff["clocked_on"].strip()
        if clocked not in info["inputs"]:
            raise Unsupported(f"flip-flop {cell} is not clocked by one rising input pin")
        if ff.get("clear") and ff.get("preset") and not ff.get("clear_preset_var1"):
            raise Unsupported(f"flip-flop {cell} sets clear and preset without a resolution")
        functional = [pin for pin in info["inputs"] if pin != clocked]
        flop = {"inst": inst, "q": pins[q[0]], "clock": f"{inst}.{clocked}",
                "next": _compile(ff["next_state"], functional),
                "clear": _compile(ff["clear"], functional) if ff.get("clear") else None,
                "preset": _compile(ff["preset"], functional) if ff.get("preset") else None}
        flop["ins"] = {name: net_of(name) for key in ("next", "clear", "preset") if flop[key]
                       for name in flop[key][0]}
        flop["load"] = self._id(f"{inst}/load")
        index = len(self.flops)
        self.flops.append(flop)
        if flop["clear"] or flop["preset"]:
            names = sorted(set(flop["clear"][0] if flop["clear"] else ()) | set(flop["preset"][0] if flop["preset"] else ()))
            self.nodes.append((flop["q"], _held(flop, names), [(flop["load"], None)] +
                               [(flop["ins"][name], f"{inst}.{name}") for name in names], index))
        else:
            self.nodes.append((flop["q"], lambda M, a: a, [(flop["load"], None)], index))

    def _constants(self, known):
        """{net: 0/1} of every net constant in the frame (netlist constants, held inputs, and
        every cell output its constant inputs decide)."""
        value, readers = dict(known), {}
        for index, (_, _, ins, _) in enumerate(self.nodes):
            for net, _ in ins:
                readers.setdefault(net, []).append(index)
        work = [index for index, node in enumerate(self.nodes) if not node[2]]
        work += [index for net in known for index in readers.get(net, ())]
        while work:
            out, fn, ins, _ = self.nodes[work.pop()]
            if out in value or out in self.unknown:
                continue
            level = _constant_of(fn, [net for net, _ in ins], value)
            if level is not None:
                value[out] = level
                work.extend(readers.get(out, ()))
        return value

    def _resolve(self, fixed):
        """Decide each three-state driver's direction from the constants of the frame."""
        known = {self.net[name]: int(level) for name, level in fixed.items() if name in self.net}
        pending = self._pending
        while pending:
            constants = self._constants(known)
            left = []
            for item in pending:
                inst, node, enable, nets = item
                level = _constant_of(enable, nets, constants)
                if level is None:
                    left.append(item)
                elif level == 0:
                    self.nodes.append(node)
                    self.directions[inst] = "drives"
                else:
                    self.directions[inst] = "high impedance"
            if len(left) == len(pending):
                break
            pending = left
        for inst, node, _, _ in pending:
            # kept in the graph so that what reaches it is undecided, not unobservable
            self.refused[inst] = "three-state enable not constant in the capture frame"
            self.nodes.append(node)
            self.unknown.setdefault(node[0], f"three-state driver {inst}")
        self._pending = []

    def _taint(self):
        """{net: labels of the unknown sources its frame value depends on}; the same per capture."""
        taint = {net: {label} for net, label in self.unknown.items()}
        for index in self.order:
            out, _, ins, _ = self.nodes[index]
            labels = set().union(*[taint.get(net, ()) for net, _ in ins]) if ins else set()
            if out in self.unknown:
                labels.add(self.unknown[out])
            if labels:
                taint[out] = labels
        self.taint = taint
        self.capture_taint = [set().union(*[taint.get(net, set()) for net in flop["ins"].values()])
                              if flop["ins"] else set() for flop in self.flops]

    def unknown_reach(self, fault):
        """Labels of the unknown sources the fault's activation or propagation reads (empty: decided)."""
        kind, key = self.site_kind[fault // 2]
        labels = set(self.taint.get(key if kind == "stem" else self.pin_net[key], ()))
        nodes, flops, _ = self.cone(fault)
        for index in nodes:
            out, _, ins, _ = self.nodes[index]
            for net, _ in ins:
                labels |= self.taint.get(net, set())
            if out in self.unknown:
                labels.add(self.unknown[out])
        for index in flops:
            labels |= self.capture_taint[index]
        return labels

    def _order(self):
        driver = {}
        for index, node in enumerate(self.nodes):
            if node[0] in driver:
                raise Unsupported("a net has two drivers")
            driver[node[0]] = index
        order, mark = [], [0] * len(self.nodes)
        for start in range(len(self.nodes)):
            stack = [(start, False)]
            while stack:
                index, done = stack.pop()
                if done:
                    if mark[index] != 2:
                        mark[index] = 2
                        order.append(index)
                    continue
                if mark[index] == 2:
                    continue
                if mark[index] == 1:
                    raise Unsupported("combinational loop")
                mark[index] = 1
                stack.append((index, True))
                for net, _ in self.nodes[index][2]:
                    if net in driver and mark[driver[net]] != 2:
                        stack.append((driver[net], False))
        self.order, self.driver = order, driver
        self.rank = {index: position for position, index in enumerate(order)}
        self.readers = {}
        for index, node in enumerate(self.nodes):
            for net, _ in node[2]:
                self.readers.setdefault(net, set()).add(index)
        self.capture_readers = {}
        for index, flop in enumerate(self.flops):
            for net in flop["ins"].values():
                self.capture_readers.setdefault(net, set()).add(index)

    def _clock_sites(self):
        """Sites on nets from the clock port to the cells' clock pins, through one-input cells."""
        if self.clock not in self.net:
            return set()
        nets, frontier = {self.net[self.clock]}, [self.net[self.clock]]
        while frontier:
            net = frontier.pop()
            for index in self.readers.get(net, ()):
                out, _, ins, kind = self.nodes[index]
                if kind == "g" and len(ins) == 1 and out not in nets:
                    nets.add(out)
                    frontier.append(out)
        sites = set()
        for site, (kind, key) in zip(self.sites, self.site_kind):
            net = key if kind == "stem" else self.pin_net.get(site)
            if net in nets:
                sites.add(site)
        return sites

    # ---- simulation (values are pattern-parallel ints)
    def good(self, pi, load, M):
        value = [0] * len(self.net)
        for name, bits in pi.items():
            value[self.net[name]] = bits
        for flop in self.flops:
            value[flop["load"]] = load[flop["inst"]]
        for index in self.order:
            out, fn, ins, _ = self.nodes[index]
            value[out] = fn(M, *[value[net] for net, _ in ins])
        return value, [self._capture(flop, lambda net: value[net], None, 0, M) for flop in self.flops]

    @staticmethod
    def _capture(flop, get, branch, stuck, M):
        def pin(name):
            return stuck if branch == f"{flop['inst']}.{name}" else get(flop["ins"][name])
        names, fn = flop["next"]
        captured = fn(M, *map(pin, names))
        if flop["clear"]:
            names, fn = flop["clear"]
            captured &= ~fn(M, *map(pin, names)) & M
        if flop["preset"]:
            names, fn = flop["preset"]
            captured |= fn(M, *map(pin, names))
        return captured

    def cone(self, fault):
        """(node indices in order, capturing flops, observed output nets) the fault can reach."""
        cache = self.__dict__.setdefault("_cones", {})
        site = fault // 2
        if site in cache:
            return cache[site]
        kind, key = self.site_kind[site]
        nodes, flops, nets = set(), set(), set()
        if kind == "stem":
            frontier = [key]
            nets.add(key)
        else:
            frontier = []
            inst = key.rsplit(".", 1)[0]
            for index, node in enumerate(self.nodes):
                if any(branch == key for _, branch in node[2]):
                    nodes.add(index)
                    frontier.append(node[0])
                    nets.add(node[0])
            for index, flop in enumerate(self.flops):
                if flop["inst"] == inst:
                    flops.add(index)
        while frontier:
            net = frontier.pop()
            flops |= self.capture_readers.get(net, set())
            for index in self.readers.get(net, ()):
                if index not in nodes:
                    nodes.add(index)
                    out = self.nodes[index][0]
                    if out not in nets:
                        nets.add(out)
                        frontier.append(out)
        outputs = [self.net[name] for name in self.outputs if self.net[name] in nets]
        result = (sorted(nodes, key=self.rank.__getitem__), sorted(flops), outputs)
        cache[site] = result
        return result

    def detect(self, faults, good, captured, M):
        """{fault: detecting-pattern mask} against the good values of one word."""
        result = {}
        for fault in faults:
            kind, key = self.site_kind[fault // 2]
            stuck = M if fault % 2 else 0
            stem = key if kind == "stem" else None
            branch = key if kind == "branch" else None
            nodes, flops, outputs = self.cone(fault)
            bad = {}
            if stem is not None:
                bad[stem] = stuck

            def get(net):
                return bad[net] if net in bad else good[net]
            for index in nodes:
                out, fn, ins, _ = self.nodes[index]
                if out == stem:
                    continue
                bad[out] = fn(M, *[stuck if branch is not None and pin == branch else get(net) for net, pin in ins])
            mask = 0
            for net in outputs:
                mask |= get(net) ^ good[net]
            for index in flops:
                flop = self.flops[index]
                seen = stuck if flop["q"] == stem else self._capture(flop, get, branch, stuck, M)
                mask |= seen ^ captured[index]
            if stem is not None:
                # a stuck cell output is what that cell's unload shows
                for index, flop in enumerate(self.flops):
                    if flop["q"] == stem and index not in flops:
                        mask |= stuck ^ captured[index]
            result[fault] = mask
        return result


def _held(flop, names):
    clear, preset = flop["clear"], flop["preset"]

    def fn(M, load, *values):
        env = dict(zip(names, values))
        out = load
        if clear:
            out &= ~clear[1](M, *[env[name] for name in clear[0]]) & M
        if preset:
            out |= preset[1](M, *[env[name] for name in preset[0]])
        return out
    return fn


# ---------------------------------------------------------------- SAT
class _Cnf:
    def __init__(self):
        self.count, self.clauses, self.hash = 1, [[TRUE]], {}

    def new(self):
        self.count += 1
        return self.count

    def gate(self, fn, literals):
        """Literal of fn(literals): constants folded, buffers/inverters collapsed, structurally hashed."""
        variables = []
        for literal in literals:
            if abs(literal) != TRUE and abs(literal) not in variables:
                variables.append(abs(literal))
        width = len(variables)
        table = 0
        for row in range(1 << width):
            bits = [(1 if literal > 0 else 0) if abs(literal) == TRUE else
                    ((row >> variables.index(abs(literal))) & 1) ^ (literal < 0) for literal in literals]
            if fn(1, *bits) & 1:
                table |= 1 << row
        full = (1 << (1 << width)) - 1
        if table in (0, full):
            return TRUE if table else -TRUE
        for index, variable in enumerate(variables):
            positive = sum(1 << row for row in range(1 << width) if (row >> index) & 1)
            if table == positive:
                return variable
            if table == full ^ positive:
                return -variable
        key = (tuple(variables), table)
        if key in self.hash:
            return self.hash[key]
        if (tuple(variables), full ^ table) in self.hash:
            return -self.hash[(tuple(variables), full ^ table)]
        out = self.new()
        self.hash[key] = out
        for row in range(1 << width):
            clause = [-variable if (row >> index) & 1 else variable for index, variable in enumerate(variables)]
            self.clauses.append(clause + [out if (table >> row) & 1 else -out])
        return out


def _xor(M, a, b):
    return a ^ b


def miter(model, fault, fixed):
    """(clauses, variable count, {input: literal}, {cell: literal}) or None when no observation
    point can differ (no test under `fixed`)."""
    cnf = _Cnf()
    kind, key = model.site_kind[fault // 2]
    stuck = TRUE if fault % 2 else -TRUE
    stem = key if kind == "stem" else None
    branch = key if kind == "branch" else None
    nodes, flops, outputs = model.cone(fault)
    good, sources = {}, {}
    fixed_nets = {model.net[name]: (TRUE if value else -TRUE) for name, value in fixed.items() if name in model.net}

    def good_literal(net):
        stack = [net]
        while stack:
            current = stack[-1]
            if current in good:
                stack.pop()
                continue
            index = model.driver.get(current)
            if current in model.unknown and current not in fixed_nets:
                raise UnknownSource(model.unknown[current])
            if index is None:
                good[current] = fixed_nets.get(current) or cnf.new()
                sources[current] = good[current]
                stack.pop()
                continue
            ins = model.nodes[index][2]
            missing = [net_ for net_, _ in ins if net_ not in good]
            if missing:
                stack.extend(missing)
                continue
            good[current] = cnf.gate(model.nodes[index][1], [good[net_] for net_, _ in ins])
            stack.pop()
        return good[net]

    bad = {}
    if stem is not None:
        bad[stem] = stuck

    def faulty(net):
        return bad[net] if net in bad else good_literal(net)
    for index in nodes:
        out, fn, ins, _ = model.nodes[index]
        if out == stem:
            continue
        literal = cnf.gate(fn, [stuck if branch is not None and pin == branch else faulty(net) for net, pin in ins])
        if literal != good_literal(out):
            bad[out] = literal
    differences = []
    for net in outputs:
        if faulty(net) != good_literal(net):
            differences.append(cnf.gate(_xor, [good_literal(net), faulty(net)]))
    observed = set(flops) | {index for index, flop in enumerate(model.flops) if flop["q"] == stem}
    for index in sorted(observed):
        flop = model.flops[index]
        names = sorted(flop["ins"])
        function = _capture_function(flop, names)
        before = cnf.gate(function, [good_literal(flop["ins"][name]) for name in names])
        after = stuck if flop["q"] == stem else cnf.gate(function, [
            stuck if branch == f"{flop['inst']}.{name}" else faulty(flop["ins"][name]) for name in names])
        if before != after:
            differences.append(cnf.gate(_xor, [before, after]))
    differences = [literal for literal in differences if literal != -TRUE]
    if not differences:
        return None
    cnf.clauses.append([TRUE] if TRUE in differences else differences)
    inputs = {name: sources[model.net[name]] for name in model.inputs if model.net[name] in sources}
    loads = {flop["inst"]: sources[flop["load"]] for flop in model.flops if flop["load"] in sources}
    return cnf.clauses, cnf.count, inputs, loads


def _capture_function(flop, names):
    def fn(M, *values):
        return _captured(flop, dict(zip(names, values)), M)
    return fn


def _captured(flop, env, M):
    names, fn = flop["next"]
    out = fn(M, *[env[name] for name in names])
    if flop["clear"]:
        names, fn = flop["clear"]
        out &= ~fn(M, *[env[name] for name in names]) & M
    if flop["preset"]:
        names, fn = flop["preset"]
        out |= fn(M, *[env[name] for name in names])
    return out


def sat_solver():
    """Path of the image's CDCL solver (kissat, else cadical), or None."""
    for name in ("kissat", "cadical"):
        path = shutil.which(name)
        if path:
            return path
    return None


def solver_version(solver):
    """First line the solver prints for --version (recorded with every result)."""
    try:
        process = subprocess.run([solver, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"unknown ({type(exc).__name__})"
    lines = (process.stdout or process.stderr).strip().splitlines()
    return lines[0].strip() if lines else f"unknown (exit {process.returncode})"


def solve(solver, clauses, count, work):
    """('SAT', {variable: bool}) / ('UNSAT', None) / ('UNKNOWN', detail). A solver that cannot be
    started, crashes or answers anything else is UNKNOWN: the fault stays undecided."""
    path = Path(work) / "miter.cnf"
    with path.open("w") as stream:
        stream.write(f"p cnf {count} {len(clauses)}\n")
        stream.writelines(" ".join(map(str, clause)) + " 0\n" for clause in clauses)
    try:
        process = subprocess.run([solver, "-q", str(path)], capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError) as exc:
        return "UNKNOWN", f"{Path(solver).name} not run: {type(exc).__name__}"
    if process.returncode == 20:
        return "UNSAT", None
    if process.returncode != 10:
        return "UNKNOWN", f"{Path(solver).name} exited {process.returncode}"
    values = {}
    try:
        for line in process.stdout.splitlines():
            if line.startswith("v "):
                for literal in map(int, line[2:].split()):
                    if literal:
                        values[abs(literal)] = literal > 0
    except ValueError:
        return "UNKNOWN", f"{Path(solver).name} printed an unreadable model"
    if any(abs(literal) not in values and abs(literal) != TRUE for clause in clauses for literal in clause) \
            or not all(any(values.get(abs(literal), abs(literal) == TRUE) == (literal > 0) for literal in clause)
                       for clause in clauses):
        return "UNKNOWN", f"{Path(solver).name} model does not satisfy the miter"
    return "SAT", values


# ---------------------------------------------------------------- TVInfo
def _plain(name):
    return name.lstrip("\\")


def read_tv(document, model, cells_of_chain):
    """(patterns [(pi {input: bit}, load {cell: bit}, outputs {name: bit})], input order, output order)."""
    from native_stil_readback import _bits, _integer

    inputs = [_plain(bit) for port in document["inputs"] for bit in _bits(port)]
    outputs = [_plain(bit) for port in document["outputs"] for bit in _bits(port, output=True)]
    widths = [len(_bits(port)) for port in document["inputs"]]
    patterns = []
    for row in document["coverageList"]:
        values, offset = {}, 0
        for width, value in zip(widths, row["vector"]):
            number = _integer(value)
            for bit in range(width):
                values[inputs[offset + bit]] = (number >> bit) & 1
            offset += width
        golden = int(row["goldenOutput"], 16)
        observed = {name: (golden >> index) & 1 for index, name in enumerate(outputs)}
        pi = {name: bit for name, bit in values.items() if name not in cells_of_chain}
        load = {name: bit for name, bit in values.items() if name in cells_of_chain}
        patterns.append((pi, load, observed))
    return patterns, inputs, outputs


def _words(items):
    for start in range(0, len(items), WORD):
        yield start, items[start:start + WORD]


def _pack(model, chunk, fixed):
    M = (1 << len(chunk)) - 1
    pi = {name: (M if fixed[name] else 0) for name in fixed if name in model.net}
    for name in model.inputs:
        if name not in pi:
            pi[name] = sum((pattern[0].get(name, 0) & 1) << bit for bit, pattern in enumerate(chunk))
    load = {flop["inst"]: sum((pattern[1][flop["inst"]] & 1) << bit for bit, pattern in enumerate(chunk))
            for flop in model.flops}
    return pi, load, M


def _observe(model, value, captured, outputs, chunk_size):
    """{output name: int} as Fault's TVInfo orders them: primary outputs, then each cell's capture."""
    by_name = {}
    for index, flop in enumerate(model.flops):
        by_name[flop["inst"] + ".d"] = captured[index]
    for name in model.outputs:
        by_name[name] = value[model.net[name]]
    return {name: by_name.get(name) for name in outputs}


def _fault_name(model, fault):
    return model.sites[fault // 2] + (" sa1" if fault % 2 else " sa0")


def topup(netlist_text, top, liberty_paths, document, *, clock, fixed, work, seed=20261220, input_ports=None):
    """Run the deterministic phase on Fault's TVInfo `document` (dict). Returns (new document or
    None, report). The result depends only on its inputs: iteration follows the netlist and the
    TVInfo, free bits come from one seeded generator."""
    started = time.monotonic()
    report = {"method": "deterministic SAT top-up after Fault's random phase, fault dropping and "
                        "reverse-order compaction on the native fault universe",
              "fixed_inputs": dict(sorted(fixed.items())), "seed": seed}
    solver = sat_solver()
    if solver is None:
        return None, {**report, "status": "NOT_MEASURED", "detail": "no kissat or cadical on PATH"}
    report.update(solver=Path(solver).name, solver_version=solver_version(solver))
    try:
        model = Model(netlist_text, top, liberty_cells(liberty_paths), clock, fixed=fixed, input_ports=input_ports)
    except (Unsupported, ValueError, KeyError) as exc:
        return None, {**report, "status": "NOT_MEASURED", "detail": f"model not built: {exc}"}
    report.update(three_state_directions=dict(sorted(model.directions.items())),
                  refused_cells=dict(sorted(model.refused.items())),
                  unknown_sources=sorted(set(model.unknown.values())))
    chain = [flop["inst"] for flop in model.flops]
    try:
        if not document["coverageList"]:
            return None, {**report, "status": "NOT_MEASURED", "detail": "Fault's TVInfo has no vectors to extend"}
        patterns, inputs, outputs = read_tv(document, model, set(chain))
    except (KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
        return None, {**report, "status": "NOT_MEASURED", "detail": f"TVInfo unreadable: {type(exc).__name__}: {exc}"}
    free = [name for name in inputs if name not in chain and name not in fixed]
    missing = set(chain) - set(inputs)
    unknown = [name for name in free if name not in model.net]
    expected_out = [flop["inst"] + ".d" for flop in model.flops] + list(model.outputs)
    if missing or unknown or set(outputs) != set(expected_out) or len(outputs) != len(expected_out):
        return None, {**report, "status": "NOT_MEASURED",
                      "detail": "TVInfo ports do not match the netlist's inputs, outputs and scan cells"}
    moved = sorted(name for name in fixed if any(pattern[0].get(name, fixed[name]) != fixed[name]
                                                 for pattern in patterns))
    if moved:
        return None, {**report, "status": "NOT_MEASURED",
                      "detail": f"Fault's vectors move the held inputs {', '.join(moved)}"}
    held = dict(fixed)
    for name in model.inputs:
        if name not in free and name not in held and name != clock:
            return None, {**report, "status": "NOT_MEASURED", "detail": f"input {name} has no value in the frame"}
    held[clock] = 0
    # Observation points whose fault-free value reads an unknown source carry no comparable value.
    unknown_points = {flop["inst"] + ".d" for flop, labels in zip(model.flops, model.capture_taint) if labels}
    unknown_points |= {name for name in model.outputs if model.taint.get(model.net[name])}
    compared = [name for name in outputs if name not in unknown_points]
    # 1. Fault's own vectors: reproduce every golden, then drop what they detect.
    undecided = {}
    universe = []
    for fault in range(2 * len(model.sites)):
        if model.sites[fault // 2] in model.clock_sites:
            continue
        labels = model.unknown_reach(fault)
        if labels:
            undecided[fault] = labels
        else:
            universe.append(fault)
    remaining = set(universe)
    mismatches = 0
    for _, chunk in _words(patterns):
        pi, load, M = _pack(model, chunk, held)
        value, captured = model.good(pi, load, M)
        got = _observe(model, value, captured, outputs, len(chunk))
        for bit, pattern in enumerate(chunk):
            mismatches += sum(((got[name] >> bit) & 1) != pattern[2][name] for name in compared)
        detected = model.detect(sorted(remaining), value, captured, M)
        remaining -= {fault for fault, mask in detected.items() if mask}
    cost = {}
    for labels in undecided.values():
        for label in labels:
            cost[label] = cost.get(label, 0) + 1
    report.update(faults=2 * len(model.sites), clock_network_faults=2 * len(model.sites) - len(universe) - len(undecided),
                  undecided_unknown_source=len(undecided), undecided_faults_by_source=dict(sorted(cost.items())),
                  observation_points_unknown=sorted(unknown_points),
                  fault_vectors=len(patterns), golden_mismatches=mismatches,
                  undetected_by_fault_vectors=len(remaining))
    if mismatches:
        return None, {**report, "status": "NOT_MEASURED",
                      "detail": f"the frame model differs from Fault's goldens on {mismatches} bits"}
    # 2. Deterministic phase.
    rng = random.Random(seed)
    generated, untestable, aborted = [], [], []
    batch = []
    targets = sorted(remaining)
    with tempfile.TemporaryDirectory(dir=work) as scratch:
        def flush():
            nonlocal batch
            if not batch:
                return
            pi, load, M = _pack(model, batch, held)
            value, captured = model.good(pi, load, M)
            for fault, mask in model.detect(sorted(remaining), value, captured, M).items():
                if mask:
                    remaining.discard(fault)
            generated.extend(batch)
            batch = []
        for fault in targets:
            if fault not in remaining or any(item[3] == fault for item in batch):
                continue
            try:
                built = miter(model, fault, held)
            except UnknownSource:
                aborted.append(fault)
                continue
            if built is None:
                untestable.append(fault)
                remaining.discard(fault)
                continue
            clauses, count, lits, loads = built
            verdict, values = solve(solver, clauses, count, scratch)
            if verdict == "UNSAT":
                untestable.append(fault)
                remaining.discard(fault)
                continue
            if verdict != "SAT":
                aborted.append(fault)
                continue

            def bit(literal):
                return int(values.get(abs(literal), False) == (literal > 0))
            pi = {name: (bit(lits[name]) if name in lits else rng.getrandbits(1)) for name in free}
            load = {inst: (bit(loads[inst]) if inst in loads else rng.getrandbits(1)) for inst in chain}
            batch.append((pi, load, None, fault))
            if len(batch) == WORD:
                flush()
        flush()
    # 3. Reverse-order compaction against what Fault's vectors left.
    need = set(targets) - set(untestable)
    kept = []
    for start in reversed(range(0, len(generated), WORD)):
        chunk = generated[start:start + WORD]
        pi, load, M = _pack(model, chunk, held)
        value, captured = model.good(pi, load, M)
        masks = model.detect(sorted(need), value, captured, M)
        for bit in reversed(range(len(chunk))):
            hit = {fault for fault, mask in masks.items() if fault in need and (mask >> bit) & 1}
            if hit:
                need -= hit
                kept.append(chunk[bit])
    kept.reverse()
    new_rows = []
    for _, chunk in _words(kept):
        pi, load, M = _pack(model, chunk, held)
        value, captured = model.good(pi, load, M)
        got = _observe(model, value, captured, outputs, len(chunk))
        for bit, pattern in enumerate(chunk):
            values = {**held, **pattern[0], **pattern[1]}
            new_rows.append(_row(document, values,
                                 sum(((got[name] >> bit) & 1) << index for index, name in enumerate(outputs))))
    report.update(status="PASS", generated_vectors=len(generated), kept_vectors=len(kept),
                  targeted=len(targets), untestable_under_frame_constraints=len(untestable),
                  newly_detected=len(set(targets) - set(untestable) - need - set(aborted)),
                  aborted=len(aborted),
                  left_undetected_by_frame_model=sorted(_fault_name(model, f) for f in need | set(aborted)),
                  untestable_faults=sorted(_fault_name(model, f) for f in untestable),
                  undecided_faults=sorted(_fault_name(model, f) for f in undecided),
                  frame_model_detected=len(universe) - len(need) - len(untestable) - len(set(aborted) - need),
                  seconds=round(time.monotonic() - started, 1))
    out = dict(document)
    out["coverageList"] = list(document["coverageList"]) + new_rows
    return out, report


REDUNDANCY_METHOD = (
    "per-fault CNF miter on the single-frame full-scan view with NO input held: every primary input "
    "(reset, scan enable, scan in and clock included) and every cell's loaded value free; observed: every "
    "primary output and every cell's captured value. UNSAT, or no observation point able to differ, means "
    "no clock cycle of any tester sequence can tell the faulty machine from the good one (AEC-Q100-007 "
    "TYPE 1). A fault whose site or cone reaches a clock pin, an asynchronous set/reset pin, a pin no "
    "Liberty function reads (three-state enables, pad controls) or an unknown source is outside this "
    "model and stays in, as does every fault the solver does not answer UNSAT.")


_PLAIN_NET = r"(?:\\\S+|[A-Za-z_][\w$]*)"


def _unmodelled_statement(body):
    """The first statement of a top-module body (comments already removed) that the Model does not
    read exactly, or None. A statement the Model skipped would silently drop a reader, and a fault
    seen only through that reader would then come out redundant. Read are: a port, wire or reg
    declaration without "=", an assign of one plain net or bit (or a constant) to one plain net or bit,
    and a cell instance whose connections are all named."""
    import sdf_gate_sim as native

    conn = native._CONN_RE.pattern
    connections = re.compile(rf"\s*(?:{conn}(?:\s*,\s*{conn})*)?\s*", re.S)
    rest = list(body)
    vectors = {}
    references = []

    def account(match):
        rest[match.start():match.end()] = " " * (match.end() - match.start())

    for match in native._INSTANCE_STMT_RE.finditer(body):
        if match[1] not in ("module", "input", "output", "inout", "wire", "assign", "reg") \
                and connections.fullmatch(match[3]):
            references.extend(net.strip() for _, net in native._CONN_RE.findall(match[3])
                              if net.strip() and not _CONSTANT_RE.fullmatch(net.strip()))
            account(match)
    for match in _ASSIGN_RE.finditer(body):
        references.append(match[1])
        if not _CONSTANT_RE.fullmatch(match[2]):
            references.append(match[2])
        account(match)
    for statement in re.findall(r"(?:\\\S*\s|[^;\\])*;?", "".join(rest)):
        statement = " ".join(statement.split())
        if not statement:
            continue
        decl = re.fullmatch(r"(?:input|output|inout|wire|reg)\s+(?:\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*)?([^=;]+);",
                            statement)
        if not decl:
            return statement
        for name in decl[3].split(","):
            name = name.strip()
            if not re.fullmatch(_PLAIN_NET, name):
                return statement
            if decl[1] is not None:
                vectors[name.lstrip("\\")] = sorted((int(decl[1]), int(decl[2])))

    # Model indexes nets by their literal spelling, with a leading escape removed.
    # A whole vector or alternate bit spelling would silently create a separate net.
    for ref in references:
        if re.fullmatch(_PLAIN_NET, ref):
            name = ref.lstrip("\\")
            if name in vectors or ("[" in name and name.split("[")[0] in vectors):
                return ref
            continue
        bit = re.fullmatch(r"([A-Za-z_][\w$]*)\[(0|[1-9]\d*)\]", ref)
        if not bit or bit[1] not in vectors:
            return ref
        low, high = vectors[bit[1]]
        if not low <= int(bit[2]) <= high:
            return ref
    return None


def redundancy_proof(netlist_text, top, liberty_paths, faults, *, work, input_ports=None):
    """Prove stuck-at faults (names "site saV") redundant on the unconstrained frame. Returns a
    report: "redundant" {fault: reason}, "refused" {fault: reason it stays in}, "testable" count.
    Anything not proven, an unsupported design or a missing solver included, excludes nothing."""
    report = {"method": REDUNDANCY_METHOD, "redundant": {}, "refused": {}, "testable": 0}
    solver = sat_solver()
    if solver is None:
        return {**report, "status": "NOT_MEASURED", "detail": "no kissat or cadical on PATH"}
    report.update(solver=Path(solver).name, solver_version=solver_version(solver))
    import production_test_fault_grade as grade

    netlist_text = grade._uncommented(netlist_text)
    try:
        statement = _unmodelled_statement(grade.top_ports(netlist_text, top)[1])
    except ValueError as exc:
        return {**report, "status": "NOT_MEASURED", "detail": f"model not built: {exc}"}
    if statement is not None:
        return {**report, "status": "NOT_MEASURED", "detail": f"netlist statement not modelled: {statement}"}
    cells = liberty_cells(liberty_paths)
    try:
        model = Model(netlist_text, top, cells, None, fixed={}, input_ports=input_ports)
    except (Unsupported, ValueError, KeyError) as exc:
        return {**report, "status": "NOT_MEASURED", "detail": f"model not built: {exc}"}
    read = {branch for _, _, ins, _ in model.nodes for _, branch in ins if branch}
    clock_pins, clock_nets, async_pins, async_nets = set(), set(), set(), set()
    for flop in model.flops:
        clock_pins.add(flop["clock"])
        if flop["clock"] in model.pin_net:
            clock_nets.add(model.pin_net[flop["clock"]])
        read |= {f"{flop['inst']}.{name}" for name in flop["ins"]}
        for key in ("clear", "preset"):
            for name in (flop[key][0] if flop[key] else ()):
                async_pins.add(f"{flop['inst']}.{name}")
                async_nets.add(flop["ins"][name])
    outputs = {f"{inst}.{pin}" for inst, cell in model.inst_cell.items() for pin in cells[cell]["outputs"]}
    unmodelled = {label for label in model.pin_net if label not in read | outputs | clock_pins}
    unmodelled_nets = {model.pin_net[label] for label in unmodelled}
    index = {site: position for position, site in enumerate(model.sites)}
    with tempfile.TemporaryDirectory(dir=work) as scratch:
        for name in faults:
            site, _, polarity = name.rpartition(" sa")
            if site not in index or polarity not in ("0", "1"):
                report["refused"][name] = "not in the model's fault universe"
                continue
            fault = 2 * index[site] + int(polarity)
            kind, key = model.site_kind[fault // 2]
            nodes, _, _ = model.cone(fault)
            nets = {model.nodes[node][0] for node in nodes} | ({key} if kind == "stem" else set())
            pin = key if kind == "branch" else None
            if pin in clock_pins or nets & clock_nets:
                report["refused"][name] = "reaches a clock pin"
            elif pin in async_pins or nets & async_nets:
                report["refused"][name] = "reaches an asynchronous set/reset pin (no clock-free frame)"
            elif pin in unmodelled or nets & unmodelled_nets:
                report["refused"][name] = "reaches a pin no Liberty function reads"
            elif model.unknown_reach(fault):
                report["refused"][name] = "reads an unknown source: " + ", ".join(sorted(model.unknown_reach(fault)))
            else:
                try:
                    built = miter(model, fault, {})
                except UnknownSource as exc:
                    report["refused"][name] = f"reads an unknown source: {exc}"
                    continue
                if built is None:
                    report["redundant"][name] = "no observation point can differ"
                    continue
                verdict, detail = solve(solver, built[0], built[1], scratch)
                if verdict == "UNSAT":
                    report["redundant"][name] = "UNSAT with every input and every cell state free"
                elif verdict == "SAT":
                    report["testable"] += 1
                else:
                    report["refused"][name] = f"solver did not answer UNSAT: {detail}"
    return {**report, "status": "PASS"}


def _row(document, values, golden):
    from native_stil_readback import _bits

    vector = []
    template = document["coverageList"][0]["vector"]
    for port, example in zip(document["inputs"], template):
        bits = _bits(port)
        number = sum(values[_plain(name)] << index for index, name in enumerate(bits))
        if isinstance(example, list):
            words = []
            while True:
                words.insert(0, number & (2**64 - 1))
                number >>= 64
                if not number:
                    break
            vector.append(["+", *words])
        else:
            vector.append(number)
    return {"vector": vector, "coverage": {"sa0": [], "sa1": []}, "goldenOutput": f"{golden:x}"}
