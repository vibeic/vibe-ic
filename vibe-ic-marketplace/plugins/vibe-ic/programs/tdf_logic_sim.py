"""Zero-delay LOC stem fault simulation on a scalarized Yosys cut core.

The Boolean evaluator comes from the Step 73 compaction experiment. Each bit
of the faulty capture simulation represents an independently injected fault.
"""
from graphlib import TopologicalSorter
from operator import and_, invert, or_, xor

from atpg_pattern_replay import _wave_values


_GATES = {
    "$_BUF_": lambda a: a,
    "$_NOT_": invert,
    "$_AND_": and_,
    "$_NAND_": lambda a, b: ~(a & b),
    "$_OR_": or_,
    "$_NOR_": lambda a, b: ~(a | b),
    "$_XOR_": xor,
    "$_XNOR_": lambda a, b: ~(a ^ b),
    "$_ANDNOT_": lambda a, b: a & ~b,
    "$_ORNOT_": lambda a, b: a | ~b,
    "$_MUX_": lambda a, b, s: (a & ~s) | (b & s),
    "$_NMUX_": lambda a, b, s: ~((a & ~s) | (b & s)),
}


class LocFaultSimulation:
    def __init__(self, core, model_ports, faults):
        ports = core["ports"]
        self.inputs = {item["name"]: ports[item["name"]]["bits"]
                       for item in model_ports["primary_inputs"]}
        self.scan = [(item["initial"], ports[item["input"]]["bits"][0],
                      ports[item["output"]]["bits"][0]) for item in model_ports["scan_state"]]
        self.observed = {bit for port in model_ports["primary_outputs"]
                         for bit in ports[port["name"]]["bits"]}
        self.observed.update(d for _, _, d in self.scan)
        self.widths = {name: len(bits) for name, bits in self.inputs.items()}
        self.widths.update({name: 1 for name, _, _ in self.scan})

        self.sites = []
        for net, kind, _, _ in faults:
            bit, = core["netnames"][net.removeprefix("\\")]["bits"]
            if not isinstance(bit, int):
                raise ValueError(f"LOC fault site {net} has no scalar driver")
            self.sites.append((bit, kind == "STF"))

        gates = {}
        for cell in core["cells"].values():
            kind = cell["type"]
            if kind == "$scopeinfo":
                continue
            pins = {pin: bit for pin, (bit,) in cell["connections"].items()}
            output = pins.pop("Y")
            if kind not in _GATES or output in gates:
                raise ValueError(f"Unsupported LOC logic simulation cell {kind} on bit {output}")
            gates[output] = (_GATES[kind], tuple(pins[pin] for pin in sorted(pins)))
        order = TopologicalSorter({out: [bit for bit in pins if bit in gates]
                                   for out, (_, pins) in gates.items()}).static_order()
        self.gates = [(out, *gates[out]) for out in order]

    def _simulate(self, inputs, flips):
        for out, gate, pins in self.gates:
            inputs[out] = gate(*(inputs[pin] for pin in pins)) ^ flips.get(out, 0)
        return inputs

    def hits(self, path, candidates):
        values = _wave_values(path, self.widths)
        # Scalar Boolean values use 0 and -1 so complement works in both the
        # good machine and every packed lane of the faulty machine.
        primary = {"0": 0, "1": -1}
        for name, bits in self.inputs.items():
            for index, bit in enumerate(bits):
                if isinstance(bit, int):
                    primary[bit] = -(values[name] >> index & 1)
        launch = self._simulate({**primary, **{q: -values[name] for name, q, _ in self.scan}}, {})
        capture_inputs = {**primary, **{q: launch[d] for _, q, d in self.scan}}
        capture = self._simulate(capture_inputs.copy(), {})
        active = []
        flips = {}
        for index in candidates:
            bit, initial_high = self.sites[index]
            if launch[bit] == -initial_high and capture[bit] != launch[bit]:
                flips[bit] = flips.get(bit, 0) | (1 << len(active))
                active.append(index)
        faulty = self._simulate(capture_inputs, flips)
        detected = 0
        for bit in self.observed:
            detected |= faulty[bit] ^ capture[bit]
        return [index for lane, index in enumerate(active) if detected >> lane & 1]
