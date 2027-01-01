"""A cell noise model for Step 70: clears the positions that are far from their limit without a transistor deck of the
whole victim.

The industry judges crosstalk glitches on library noise models and keeps circuit simulation for samples. Open libraries
carry such models for a few corners at most, so the same quantities are measured here on the PDK's own transistor cells:

* the cell that holds the victim is its DC output current over its output voltage, the weakest of the input levels it can
  have while the aggressors switch, with the output charge beyond that table;
* an aggressor is its own transistor cell, simulated once, alone into its own wire with its neighbours quiet;
* what a switching net passes through a cell is the current measured on that cell: an aggressor on another input of the
  holding cell, on inputs of a cell the victim drives, or the victim on an input of an aggressor's cell;
* other loads are the measured capacitance of the pin for a small excursion.

The wires are the RC of the transistor deck. The circuit is read back from glitch_noise.deck(), so connections, edges,
split pins and input levels are the deck's own. The network is linear except for the holding cell. Its responses to every
aggressor are solved once; an alignment is then a shifted sum and one scalar equation per time step at the holding node.

The model replaces the deck in the samples of the decision tier (numerics {"noise_model": Model()}), never its rules. It
may only clear a position, and only with the calibrated error MARGIN_FRACTION to spare; glitch_noise.settle() gives every
other position to the transistor decks as before."""
import hashlib
import itertools
import math
from pathlib import Path
import re
import threading

#: Time step of the network solution and of the holding node.
STEP = 4e-12
#: The cell decks: small circuits, so the accurate Gear settings cost little.
OPTIONS = "trtol=1 reltol=1e-4 chgtol=1e-16"
LONGEST_STEP = "20p"
#: Output deviations (of VDD) at which the current of a holding cell with a switching input is measured.
DEVIATIONS = (0.0, 0.1, 0.25)
#: {PDK: the room, as a fraction of a receiver's margin, the model must leave besides the alignment guard}. No entry: no
#: calibration, and the transistor decks decide everything.
MARGIN_FRACTION = {"sky130A": 0.15}


class Model:
    """What one victim scenario keeps between its samples: the network, its responses and the measured cells."""
    def __init__(self):
        self.lock = threading.RLock()
        self.network = None
        self.waves = {}


class Unsupported(RuntimeError):
    """The model does not describe this position."""


_TABLES, _CAPACITANCES, _shared = {}, {}, threading.RLock()


# ------------------------------------------------------------------- cell decks
def _transient(run, folder, text, columns, end, longest=None):
    """(times, one column per saved vector) of a cell deck."""
    import numpy as np
    folder = Path(folder)
    source, wave = folder / "cell.sp", folder / "cell.txt"
    wave.unlink(missing_ok=True)
    vectors = " ".join(c if "(" in c else f"v({c})" for c in columns)
    source.write_text(f"{text}\n.save {vectors}\n.control\nset num_threads=1\nset wr_singlescale\nset numdgt=7\n"
                      f"tran 2p {end:.9g} 0 {longest or LONGEST_STEP}\nwrdata {wave} {vectors}\n.endc\n.end\n")
    run(["ngspice", "-b", source], folder)
    if not wave.is_file():
        raise Unsupported("a cell deck left no waveform")
    data = np.loadtxt(wave, ndmin=2)
    source.unlink()
    wave.unlink()
    if not len(data) or data[-1, 0] < end * 0.999:
        raise Unsupported("a cell deck did not complete")
    return data[:, 0], data[:, 1:]


def _pwl(start, edge, low, vdd, quiet):
    """A source that leaves `quiet` along the swing `edge` (times, 0..1), its 50 % crossing at `start`."""
    points = "".join(f"\n+ {start + t:.10g} {(s if low else 1 - s) * vdd:.6g}" for t, s in zip(*edge))
    return f"PWL(0 {quiet}{points})"


def _pwl_times(source):
    """The times of a PWL source, in seconds."""
    return [float(t[:-1]) * 1e-9 if t.endswith("n") else float(t) for t in source[4:-1].split()[::2]]


class Cell:
    """The holding cell on its own: its output on a source, its inputs on levels."""
    def __init__(self, name, ports, output, static, loose, vdd, low, files, rails, loading=None):
        self.name, self.ports, self.output, self.static = name, ports, output, static
        self.loose, self.vdd, self.low, self.files, self.rails = loose, vdd, low, files, rails
        #: a register or latch: the edges of the transistor deck that load its state, {pin: source}
        self.loading = loading or {}
        times = [float(t) for source in self.loading.values() for t in _pwl_times(source)]
        self.ready = max(times) + 3e-9 if times else 0.0
        self.key = (name, output, tuple(sorted(static.items())), tuple(sorted(loose)), vdd, *map(str, files),
                    *sorted(self.loading.items()))

    def deck(self, levels, output, sources=None):
        import glitch_noise
        cells, models = self.files
        power, ground = self.rails
        nodes = ["vdd" if p == power else "0" if p == ground else "o" if p == self.output else f"p_{p}"
                 for p in self.ports]
        pins = [p for p in self.ports if p not in (power, ground, self.output)]
        return "\n".join([
            "* holding cell", f".option method=gear {OPTIONS}", f".include {models}", f".include {cells}",
            glitch_noise.BINNING, f"VSUP vdd 0 {self.vdd}", f"VO o 0 {output}",
            *(f"V_{p} p_{p} 0 {self.loading.get(p) or (sources or {}).get(p, levels.get(p, 0) * self.vdd)}"
              for p in pins),
            f"Xd {' '.join(nodes)} {self.name}"])

    def rail(self, deviation=0.0):
        return deviation * self.vdd if self.low else (1 - deviation) * self.vdd

    def tables(self, run, folder):
        """[(levels, voltages, output current)] over every level of the loose inputs that holds the rail."""
        import numpy as np
        with _shared:
            known = _TABLES.get(self.key)
        if known is None and self.loading:
            known = [self._loaded_table(run, folder)]
            with _shared:
                _TABLES[self.key] = known
        if known is None:
            known = []
            for bits in itertools.product((0, 1), repeat=len(self.loose)):
                levels = {**self.static, **dict(zip(self.loose, bits))}
                source, curve = Path(folder) / "table.sp", Path(folder) / "table.txt"
                curve.unlink(missing_ok=True)
                source.write_text(f"{self.deck(levels, 0)}\n.control\nset num_threads=1\nset wr_singlescale\n"
                                  f"dc VO -0.4 {self.vdd + 0.4:.3f} 0.01\nwrdata {curve} i(VO)\n.endc\n.end\n")
                run(["ngspice", "-b", source], folder)
                if not curve.is_file():
                    raise Unsupported("no output current table")
                data = np.loadtxt(curve, ndmin=2)
                known.append((levels, data[:, 0], data[:, 1]))
            with _shared:
                _TABLES[self.key] = known
        # Levels that pull the output to the other rail are no state of a held victim.
        held = [(levels, v, i) for levels, v, i in known if (np.interp(self.rail(0.1), v, i) < 0) == self.low]
        if not held:
            raise Unsupported("no input levels hold the victim")
        return held

    def _loaded_table(self, run, folder):
        """The output current of a loaded register, its output swept slowly up and back. The mean of both directions is
        free of the charging current; a register that the sweep upsets does not retrace."""
        import numpy as np
        low, high, sweep, t0 = -0.4, self.vdd + 0.4, 5e-8, self.ready + 1e-9
        t, y = _transient(run, folder, self.deck(
            self.static, f"PWL(0 {self.rail()} {self.ready:.9g} {self.rail()} {t0:.9g} {low} {t0 + sweep:.9g} {high} "
                         f"{t0 + 2 * sweep:.9g} {low})"), ["o", "i(VO)"], t0 + 2 * sweep, longest="100p")
        at = np.linspace(0, 1, 281)
        up, back = (np.interp(t0 + sweep * x, t, y[:, 1]) for x in (at, 2 - at))
        if np.abs(up - back).max() > 0.03 * max(np.abs(up).max(), np.abs(back).max()):
            raise Unsupported("the register does not keep its state")
        return dict(self.static), low + (high - low) * at, (up + back) / 2

    def weakest(self, run, folder):
        """(voltages, the least current back to the rail at each) over the held levels."""
        import numpy as np
        held = self.tables(run, folder)
        currents = np.array([i for _, _, i in held])
        return held[0][1], currents.max(0) if self.low else currents.min(0)

    def capacitance(self, run, folder):
        """The least charge per volt its output takes beyond the DC table over the first 0.2 VDD in 100 ps."""
        import numpy as np
        key = (*self.key, self.low)
        with _shared:
            if key in _CAPACITANCES:
                return _CAPACITANCES[key]
        charges, start = [], self.ready + 1e-9
        for levels, v, i in self.tables(run, folder):
            t, y = _transient(run, folder, self.deck(
                levels, f"PWL(0 {self.rail()} {start:.9g} {self.rail()} {start + 1e-10:.9g} {self.rail(0.2)})"),
                ["o", "i(VO)"], start + 1e-10)
            extra, moving = y[:, 1] - np.interp(y[:, 0], v, i), t >= start - 1e-12
            extra, t = extra[moving], t[moving]
            charges.append(abs(float(np.sum((extra[1:] + extra[:-1]) / 2 * np.diff(t)))))
        with _shared:
            _CAPACITANCES[key] = min(charges) / (0.2 * self.vdd)
            return _CAPACITANCES[key]

    def disturbed(self, pin, edge, run, folder):
        """(times, currents[time, DEVIATIONS]): what the output drives away from the rail beyond the weaker of its two DC
        states while the loose input `pin` moves along `edge`, the worst over the other loose inputs."""
        import numpy as np
        held = {tuple(sorted(levels.items())): (v, i) for levels, v, i in self.tables(run, folder)}
        others, worst, sign = [p for p in self.loose if p != pin], None, 1 if self.low else -1
        start, quiet = 2e-9, self.rail()
        times = np.arange(edge[0][0] - 2e-12, edge[0][-1] + 3e-10, 2e-12)
        for bits in itertools.product((0, 1), repeat=len(others)):
            levels = {**self.static, **dict(zip(others, bits))}
            states = [held.get(tuple(sorted({**levels, pin: level}.items()))) for level in (0, 1)]
            if None in states:
                continue
            currents = []
            for deviation in DEVIATIONS:
                at = self.rail(deviation)
                t, y = _transient(run, folder, self.deck(
                    levels, f"{at:.6g}", {pin: _pwl(start, edge, self.low, self.vdd, quiet)}), ["i(VO)"],
                    start + times[-1] + 1e-12)
                weaker = max(sign * np.interp(at, v, i) for v, i in states)
                found = sign * np.interp(start + times, t, y[:, 0]) - weaker
                currents.append(np.maximum(found, 0) if others else found)
            currents = np.array(currents).T
            size = float(np.maximum(currents, 0).sum())
            if worst is None or size > worst[0]:
                worst = size, currents
        if worst is None:
            raise Unsupported("a switching input of the holding cell releases the victim")
        return times, worst[1]


# ------------------------------------------------------------------- the network of one victim
class Network:
    """The deck of one victim as linear equations, sources and the nonlinear holding cell."""
    def __init__(self, case, spef, libs, files, rails, ports, folder, run, slews, model):
        import glitch_noise
        import numpy as np
        self.case, self.libs, self.ports, self.rails, self.files = case, libs, ports, rails, files
        self.vdd, self.low, self.model = glitch_noise.core_supply(libs), case["state"] == "low", model
        self.quiet = "0" if self.low else f"{self.vdd}"
        self.measured = (libs[0] if libs else {}).get("receiver_capacitance") or {}
        margins = [r["margin_v"] for r in case["receivers"] if r.get("margin_v")]
        self.excursion = max(margins, default=0.25 * self.vdd)
        nets, held = spef["nets"], case["net"]
        if nets[held]["driver"].get("declared_ohm"):
            raise Unsupported("the victim has a declared drive instead of a cell")
        self.switch = 6e-9
        text, _, self.drivers = glitch_noise.deck(case, spef, libs, *files, *rails, ports, t_switch=self.switch,
                                                  shifts={}, slews=slews)
        self.lines = text.split("\n")
        self.head = [line for line in self.lines if line.startswith(("* glitch", ".include", "VSUP", ".option"))
                     or line == glitch_noise.BINNING]
        self.owner = {}
        for net in [held, *(a["net"] for a in case["aggressors"])]:
            entry = nets[net]
            for node in [entry["driver"]["node"], *(s["node"] for s in entry["sinks"]), *(n for n, _ in entry["caps"]),
                         *(n for a, b, _ in entry["res"] for n in (a, b))]:
                self.owner[glitch_noise._node(node)] = net
        self.resistors, self.capacitors, self.wired = [], [], set(self.owner)
        cells = {"victim": [], "loads": [], "aggressors": {}}
        edges = {}
        for line in self.lines:
            f = line.split()
            if line.startswith("R_"):
                self.resistors.append((f[1], f[2], float(f[3])))
                self.wired |= {f[1], f[2]}
            elif line.startswith(("C_", "CC_")):
                self.capacitors.append((f[1], f[2], float(f[3])))
                self.wired |= {f[1], f[2]}
            elif line.startswith("Xvdrv "):
                cells["victim"].append(f)
            elif re.match(r"Xload\d+ ", line):
                cells["loads"].append(line)
            elif re.match(r"Xadrv\d+ ", line):
                for node in f[1:-1]:
                    if node in self.drivers:
                        cells["aggressors"][node] = line
            elif match := re.match(r"VA\d+ (\S+) 0 EXP\(([^)]*)\)", line):
                edges[match[1]] = float(match[2].split()[3])
                self.wired.add(match[1])
        self.wired.discard("0")
        if len(cells["victim"]) != 1:
            raise Unsupported("the victim is not held by one cell")
        self._holding_cell(cells["victim"][0], nets[held]["driver"]["pin"], run, folder)
        for line in cells["loads"]:
            self._input_capacitances(line)
        for line in dict.fromkeys(cells["aggressors"].values()):
            self._input_capacitances(line, self.drivers)
        #: per aggressor: its swing 0..1 over the time from its own 50 % crossing
        self.edges, self.injected, self.joint = [], [], []
        for k, node in enumerate(self.drivers):
            if node in edges:
                tau = edges[node]
                t = np.linspace(0, 8 * tau, 400)
                self.edges.append((np.r_[-1e-12, t], np.r_[0.0, 1 - np.exp(-t / tau)]))
            elif node in cells["aggressors"]:
                edge, currents = self._aggressor(case["aggressors"][k]["net"], node, cells["aggressors"][node], run,
                                                 folder)
                self.edges.append(edge)
                self.injected += [(k, n, current) for n, current in currents if self.owner.get(n) == held]
            else:
                raise Unsupported("an aggressor has neither a cell nor an edge")
        index = {a["net"]: k for k, a in enumerate(case["aggressors"])}
        for line in cells["loads"]:
            self._through(line, index, run, folder)
        self.disturbed = [(index[self.owner[n]], self.cell.disturbed(pin, self.edges[index[self.owner[n]]], run, folder))
                          for pin, n in self.loose.items() if self.owner.get(n) in index]
        self._assemble()
        self._respond()

    def _pin_capacitance(self, cell, pin, node):
        import glitch_noise
        found = glitch_noise._cell(self.libs, cell)[1]
        attrs = (found or {"pins": {}})["pins"].get(pin)
        if not attrs or attrs["direction"] != "input":
            return 0.0
        least, measured = attrs["capacitance_f"], self.measured.get((cell, pin))
        if measured and self.owner.get(node) == self.case["net"] and measured.get("excursion_f"):
            table = measured["excursion_f"][self.case["state"]]
            reach = min(max(math.ceil(len(table) * self.excursion / measured["vdd"]), 1), len(table))
            return min([c for c in table[:reach] if c] + [least])
        return measured["min_f"] if measured and measured.get("min_f") else least

    def _input_capacitances(self, line, skip=()):
        f = line.split()
        for pin, node in zip(self.ports[f[-1].lower()], f[1:-1]):
            if node in self.wired and node not in skip and pin not in self.rails:
                self.capacitors.append((node, "0", self._pin_capacitance(f[-1], pin, node)))

    def _holding_cell(self, f, output, run, folder):
        ports = self.ports[f[-1].lower()]
        nodes = dict(zip(ports, f[1:-1]))
        self.root = nodes[output]
        inputs = [p for p in ports if p not in (*self.rails, output)]
        self.loose = {p: nodes[p] for p in inputs if nodes[p] in self.wired and self.owner.get(nodes[p]) != self.case["net"]}
        levels, loading = {}, {}
        for line in self.lines:
            if match := re.match(r"VS\d+ vdrv_(\S+) 0 ([\d.eE+-]+)$", line):
                levels[match[1]] = round(float(match[2]) / self.vdd)
            elif match := re.match(r"VS\w* vdrv_(\S+) 0 (PWL\(.*\))$", line):
                loading[match[1]] = match[2]
        if loading and self.loose:
            raise Unsupported("a switching net drives an input of the register that holds the victim")
        static = {p: levels.get(p, 0) for p in inputs if p not in self.loose}
        self.cell = Cell(f[-1], ports, output, static, list(self.loose), self.vdd, self.low, self.files, self.rails,
                         loading)
        self.table = self.cell.weakest(run, folder)
        self.capacitors.append((self.root, "0", self.cell.capacitance(run, folder)))
        for pin, node in self.loose.items():
            self.capacitors.append((node, "0", self._pin_capacitance(f[-1], pin, node)))

    def _measure(self, text, names, columns, end, run, folder):
        """A cell deck, once per circuit: `names` are the instance names its nodes carry."""
        canonical = text
        for name in names:
            canonical = re.sub(rf"\b{re.escape(name)}_", "cell_", canonical.replace(f"X{name} ", "Xcell "))
        key = hashlib.sha256((canonical + repr(columns)).encode()).hexdigest()
        if key not in self.model.waves:
            text = text.replace(".option method=gear", f".option method=gear {OPTIONS}", 1)
            self.model.waves[key] = _transient(run, folder, text, columns, end)
        return self.model.waves[key]

    def _of_cell(self, line):
        """The deck's other elements of the cell of this instance line: input levels, output loads, ties."""
        name = line.split()[0][1:]
        return name, [other for other in self.lines if other[:1] in ("V", "C", "R")
                      and re.match(rf"(\S+ {re.escape(name)}_|\S*_{re.escape(name)}_)", other)]

    def _aggressor(self, net, node, line, run, folder):
        """((times from the 50 % crossing, swing), [(held node, (times, current into it))]) of an aggressor's cell."""
        import numpy as np
        name, around = self._of_cell(line)
        pins = list(dict.fromkeys(line.split()[1:-1]))
        own = {n for n, o in self.owner.items() if o == net} | {n for n in pins if n not in self.owner}
        text = [*self.head, *around, line]
        text += [f"Rw{i} {a} {b} {r:.9g}" for i, (a, b, r) in enumerate(self.resistors) if a in own and b in own]
        text += [f"Cw{i} {a if a in own else '0'} {b if b in own else '0'} {c:.9g}"
                 for i, (a, b, c) in enumerate(self.capacitors) if a in own or b in own]
        others = [n for n in pins if n in self.owner and self.owner[n] != net]
        text += [f"Vheld{i} {n} 0 {self.quiet}" for i, n in enumerate(others)]
        t, y = self._measure("\n".join(text), [name], [node, *(f"i(Vheld{i})" for i in range(len(others)))], 20e-9, run,
                             folder)
        swing = (y[:, 0] if self.low else self.vdd - y[:, 0]) / self.vdd
        late = t >= self.switch - 1.5e-9
        t, swing, currents = t[late], swing[late], y[late, 1:]
        swing = swing - swing[0]
        cross = int(np.argmax(swing >= 0.5))
        if swing[cross] < 0.5:
            raise Unsupported("an aggressor does not switch alone")
        at = t[cross - 1] + (0.5 - swing[cross - 1]) * (t[cross] - t[cross - 1]) / (swing[cross] - swing[cross - 1])
        first = max(int(np.argmax(np.abs(swing) > 0.002)) - 1, 0)
        last = min(np.flatnonzero(np.abs(swing - swing[-1]) > 0.002)[-1] + 2, len(swing))
        near, sign = slice(max(first - 20, 0), last + 20), 1 if self.low else -1
        edge = np.r_[t[first] - at - 1e-12, t[first:last] - at], np.r_[0.0, swing[first:last]]
        return edge, [(n, ((t - at)[near], (sign * (currents[:, i] - currents[0, i]))[near]))
                      for i, n in enumerate(others)]

    def _through(self, line, index, run, folder):
        """The currents a cell driven by the victim passes on from aggressors on its other pins. Pins on several
        aggressors act together (an output switches only once all have), so those are measured per alignment."""
        nodes = [n for n in dict.fromkeys(line.split()[1:-1]) if n in self.owner]
        held = [n for n in nodes if self.owner[n] == self.case["net"]]
        moving = {n: index[self.owner[n]] for n in nodes if self.owner[n] in index}
        if not held or not moving:
            return
        quiet = [n for n in nodes if n not in held]
        if len(set(moving.values())) > 1:
            self.joint.append((line, held, quiet, moving))
            return
        for node, k in moving.items():
            self.injected += [(k, n, current) for n, current in
                              self._load_currents(line, held, quiet, {node: k}, {k: 0}, run, folder)]

    def _load_currents(self, line, held, quiet, moving, shifts, run, folder):
        name, around = self._of_cell(line)
        first, begin = min(shifts[k] for k in moving.values()), 3e-9
        text, end = [*self.head, line, *around], 0.0
        text += [f"Vheld{i} {n} 0 {self.quiet}" for i, n in enumerate(held)]
        for i, n in enumerate(quiet):
            if n not in moving:
                text.append(f"Vquiet{i} {n} 0 {self.quiet}")
                continue
            edge, at = self.edges[moving[n]], begin + (shifts[moving[n]] - first) * STEP
            text.append(f"Vmove{i} {n} 0 {_pwl(at, edge, self.low, self.vdd, self.quiet)}")
            end = max(end, at + edge[0][-1] + 3e-10)
        t, y = self._measure("\n".join(text), [name], [f"i(Vheld{i})" for i in range(len(held))], end, run, folder)
        late, sign = t >= 1.5e-9, 1 if self.low else -1
        t, y = t[late] - begin + first * STEP, y[late]
        return [(n, (t, sign * (y[:, i] - y[0, i]))) for i, n in enumerate(held)]

    def _assemble(self):
        """G x + C dx/dt over the free nodes, the driver nodes of the aggressors as sources. The holding cell stands in the
        matrix as its small-signal conductance; _sample() adds the difference to its real current."""
        import numpy as np
        from scipy.sparse import coo_matrix
        free = sorted(self.wired - set(self.drivers))
        self.index = {n: i for i, n in enumerate(free)}
        sources = {n: k for k, n in enumerate(self.drivers)}
        size = len(free)
        if self.root not in self.index:
            raise Unsupported("the victim's driver node is a source")

        def matrix(elements):
            rows, columns, values, driven = [], [], [], np.zeros((size, len(self.drivers)))
            for a, b, value in elements:
                for x, y in ((a, b), (b, a)):
                    if x not in self.index or a == b:
                        continue
                    i = self.index[x]
                    rows.append(i), columns.append(i), values.append(value)
                    if y in self.index:
                        rows.append(i), columns.append(self.index[y]), values.append(-value)
                    elif y in sources:
                        driven[i, sources[y]] += value
            return coo_matrix((values, (rows, columns)), shape=(size, size)).tocsc(), driven
        v, i = self.table
        away = v if self.low else self.vdd - v  # deviation from the rail, and the current back to it
        back, order = (-i if self.low else i), np.argsort(away)
        self.away, self.back = away[order], back[order]
        self.small = float(np.interp(0.02, self.away, self.back) / 0.02)
        if self.small <= 0:
            self.small = 1e-6
        self.G = matrix([*((a, b, 1 / r) for a, b, r in self.resistors), (self.root, "0", self.small)])
        self.C = matrix(self.capacitors)
        self.watched = [n for n in free if self.owner.get(n) == self.case["net"]]
        self.injected = [(k, self.index[n], current) for k, n, current in self.injected if n in self.index]

    def _respond(self):
        """Trapezoidal responses of the holding node and the victim's nodes to every aggressor, and to a unit current at
        the holding node and at each pin a joint load acts on."""
        import numpy as np
        from scipy.sparse.linalg import splu
        (G, driven_g), (C, driven_c), count = self.G, self.C, len(self.edges)
        begin = min(-50e-12, *(edge[0][0] for edge in self.edges))
        end = max([300e-12, *(edge[0][-1] for edge in self.edges), *(c[0][-1] for _, _, c in self.injected),
                   *(c[0][-1] for _, c in self.disturbed),
                   *(self.edges[k][0][-1] + 3e-10 for *_, moving in self.joint for k in moving.values())])
        steps = math.ceil((end - begin + 1.2e-9) / STEP)
        self.times = begin + np.arange(steps + 1) * STEP
        swing = np.array([np.interp(self.times, *edge) for edge in self.edges]) * self.vdd
        currents = [(k, i, np.interp(self.times, *current, left=0.0, right=0.0)) for k, i, current in self.injected]
        units = [self.index[self.root], *(self.index[n] for _, held, _, _ in self.joint for n in held)]
        nodes = [units[0], *(self.index[n] for n in self.watched)]
        solver, earlier = splu((G + C * (2 / STEP)).tocsc()), (C * (2 / STEP) - G).tocsr()
        x = np.zeros((G.shape[0], count + len(units)))
        self.response = np.zeros((steps + 1, len(nodes), count + len(units)))
        for s in range(steps):
            b = np.zeros_like(x)
            b[:, :count] = (driven_g * (swing[:, s] + swing[:, s + 1])
                            + driven_c * (2 * (swing[:, s + 1] - swing[:, s]) / STEP))
            for k, i, current in currents:
                b[i, k] += current[s] + current[s + 1]
            for c, i in enumerate(units):
                b[i, count + c] += 2.0 if s else 1.0  # switched on over the first step
            x = solver.solve(earlier @ x + b)
            self.response[s + 1] = x[nodes]

    def sample(self, offsets, run, folder):
        """{victim node: highest deviation} with each aggressor's crossing moved by `offsets` (s, one per aggressor)."""
        import numpy as np
        from scipy.signal import fftconvolve
        count, steps = len(self.edges), len(self.times)
        shifts = np.round((np.array(offsets) - min(offsets)) / STEP).astype(int)
        total = steps + int(shifts.max())
        clock = self.times[0] + np.arange(total) * STEP
        linear = np.zeros((total, self.response.shape[1]))
        for k, shift in enumerate(shifts):
            linear[shift:shift + steps] += self.response[:, :, k]
            linear[shift + steps:] += self.response[-1, :, k]
        pulses = np.diff(self.response[:, :, count:], axis=0)  # per step of a unit current
        unit = 1
        for line, held, quiet, moving in self.joint:
            with self.model.lock:
                found = self._load_currents(line, held, quiet, moving, {k: int(shifts[k]) for k in moving.values()}, run,
                                            folder)
            for _, current in found:
                added = np.interp(clock, *current, left=0.0, right=0.0)
                for node in range(linear.shape[1]):
                    linear[1:, node] += fftconvolve(added[1:], pulses[:, node, unit])[:total - 1]
                unit += 1
        disturbed = np.zeros((total, len(DEVIATIONS)))
        for k, (t, currents) in self.disturbed:
            for level in range(len(DEVIATIONS)):
                disturbed[:, level] += np.interp(clock - shifts[k] * STEP, t, currents[:, level])
        moving, levels = np.abs(disturbed).max(1) > 1e-9, np.array(DEVIATIONS) * self.vdd
        # x = linear + pulse * extra, extra = small x - back(x) + disturbed: what the real cell gives beyond its conductance
        pulse = pulses[:, 0, 0]
        now = pulse[0]
        grid = np.linspace(self.away[0], self.away[-1], 1201)
        known = np.maximum.accumulate(grid - now * (self.small * grid - np.interp(grid, self.away, self.back)))
        x, extra = np.zeros(total), np.zeros(total)
        for s in range(1, total):
            reach = min(s - 1, len(pulse) - 1)
            right = linear[s, 0] + (float(pulse[1:reach + 1] @ extra[s - 1:s - 1 - reach:-1]) if reach else 0.0)
            added = 0.0
            if moving[s]:
                value = x[s - 1]
                for _ in range(4):
                    added = np.interp(value, levels, disturbed[s])
                    value = np.interp(right + now * added, known, grid)
                x[s] = value
            else:
                x[s] = np.interp(right, known, grid)
            extra[s] = self.small * x[s] - np.interp(x[s], self.away, self.back) + added
        return {n: float((linear[:, i] + np.r_[0.0, fftconvolve(extra[1:], pulses[:, i, 0])[:total - 1]]).max())
                for i, n in enumerate(self.watched, 1)}


def simulate(case, spef, libs, cells_path, models_path, power, ground, ports, directory, run, slews, offsets, model):
    """The result record of glitch_noise._simulate_case() for one sample, from the model."""
    import glitch_noise
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with model.lock:
        if model.network is None:
            model.network = Network(case, spef, libs, (cells_path, models_path), (power, ground), ports, directory, run,
                                    slews, model)
    network, offsets = model.network, offsets or {}
    levels = network.sample([offsets.get(a["net"], 0.0) for a in case["aggressors"]], run, directory)
    receivers = {f"{s['inst']}/{s['pin']}": levels[node] for s in spef["nets"][case["net"]]["sinks"]
                 if (node := glitch_noise._node(s["node"])) in levels}
    crossings = {a["net"]: network.switch + offsets.get(a["net"], 0.0) for a in case["aggressors"]}
    return {"simulated_v": max(levels.values()), "held_v": 0.0 if network.low else network.vdd,
            "receivers_v": dict(receivers), "receivers_level_v": dict(receivers),
            "receiver_max_v": max(receivers.values(), default=None),
            "receiver_level_max_v": max(receivers.values(), default=None),
            "aggressor_edge_spread_s": max(crossings.values()) - min(crossings.values()),
            "shifts": {net: 0.0 for net in crossings}, "aggressor_crossings_s": crossings,
            "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False, "ngspice_seconds": 0.0,
                        "parse_seconds": 0.0, "rows": 0, "columns": 0, "waveform_bytes": 0}]}
