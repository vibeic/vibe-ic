#!/usr/bin/env python3
"""ate_pattern_gen.py — ATE patterns from the Step-5 full-stack traces (Step 38).

ENFORCEMENT: producer — writes the patterns, decides no step. The Step-38 gate
`foundry_handoff_package_check` reads the kit member that lists them and
re-hashes every file it names.

WHY (U18, IC_BLOCKER_AUDIT 2026-09-29)
======================================
The Step-38 kit carried `PENDING_FOUNDRY_test_patterns` with `owner:
this_flow` — "conversion of the L10 seeds already listed in this member into
ATE patterns from the cocotb / Verilator traces this flow produced" — and the
gate passed over it as if it were a foundry item. It is ours: the flow owns the
simulation that knows what every pin should do. This program is the conversion.

WHAT A PATTERN IS HERE
======================
The trace is the one Step 5 (`full_stack_functional_tb`) records for each L10
case it executed and PASSED: a VCD of the device-under-test scope at depth 1,
hashed in the Step-5 record. On a DIE route that DUT is the pad-ring chip top,
so the columns are the die's own pins.

Format `event_timed_vcd_replay`: one vector per VCD timestamp at which a PORT
changed, carrying the state of every port AFTER the changes at that timestamp — inputs as the drive
column, outputs as the expect column (strobe at that timestamp; the RTL/gate
simulation is zero-delay at the pins), bidirectional ports as observed. Values
are 0/1/x/z per bit, MSB first. `x` in an expect column is a mask (the
simulation did not define the pin there), never a compare against X.
Per case: `<case>.vec.gz` (the rows, gzip with mtime 0 so equal traces give
equal bytes) and `<case>.json` (columns, timescale, row count, and the sha256
of the vector file and of the source trace).

Tester input timing: given the design's declared SDC, every input drive
change after the trace's first timestamp is placed at its SDC
`set_input_delay` after the change the bench made (the same arrival
`sdf_gate_sim.bench_input_delays` gives the GLS bench bridge). A Step-5 bench
drives the DUT pins directly, so a register launched by the clock edge changes
in the same instant as that edge; a gate-level zero-delay replay of that
instant is a hold race the chip never sees. The arrival comes only from the
SDC: an input that changes without one single declared arrival, a pulse
narrower than its arrival (the pin would never see it), or an arrival that is
not a whole number of trace time units refuses the pattern. Clocks are not
moved. The pattern header names the SDC and each port's arrival.

Tester clock: given the same SDC, the pattern runs at the SDC's clock period,
not at the Step-5 bench's own clock number. The bench clock is measured from
the trace (it must be strictly periodic) and every trace timestamp is scaled
by declared period / bench period before the input arrivals are added, so one
bench cycle is one declared cycle, the cycle-by-cycle sequence of the
zero-delay trace is unchanged and each arrival stays its declared time after
its clock edge. A pattern faster than the declared period can fail a good
chip; compares off the declared cycle can hide a bad one. Refused: no or more
than one declared port clock, a declared clock that is not a one-bit drive
column, a bench clock with fewer than two rising edges or unequal intervals,
and a declared period or scaled timestamp that is not a whole number of trace
time units. Stimulus that is not synchronous to that clock is scaled with it.
The header names the SDC, the clock port and both periods. When the SDC
gives the clock a `-waveform`, each bench cycle is mapped piecewise so the
falling edge sits at the declared high time (the rise offset only shifts the
whole pattern and is not applied); the bench's high time must then be
constant. An input whose declared arrival reaches the next rising edge is
refused: the pin would change in the following cycle.

Asynchronous inputs: an input the design declares asynchronous (its L9 port
`timing_class`, read by `flow_native_adapters.declared_async_input_ports`, the
reader Step 67 judges synchronisers with) has no arrival relative to the clock.
Its tester change is placed at the bench time without the SDC input arrival,
and refused only when it falls on a capturing (rising) clock edge. The header
records the class and its sources. An input whose class cannot be read keeps
the synchronous rule above.

Asynchronous resets: the SDC input arrival of a reset constrains its release
(recovery and removal); an asynchronous reset asserts without a clock. For an
input the design's documents declare as a reset (its L9 `timing_class`), as
asynchronous and with its active level (its L9 reset record, explicit source
lines only, never the port name), the asserting change is placed at the bench
time without the arrival and the releasing change keeps it. An assertion the
bench made exactly on a capturing clock edge was launched by that edge and
keeps the arrival too. The header records the level and the source lines.

Output strobe: given the same SDC, each output is compared at its declared
deadline after every rising edge of the tester clock, the capturing edge
minus its `set_output_delay` (`sdc_constraints.bench_output_deadline`, the
deadline the GLS bench samples at; an output without one is compared one
tick before the edge). The header names each output's offset and basis.

Response to a moved input: moving an input change to its arrival also delays
what the outputs do because of it (a reset asserted between two clock edges
clears them only once the tester drives it). When a strobe falls while a moved
change is not driven yet, the compare expects what the pin can show then. If
nothing the bench did since that change has reached the chip, that is the value
from before it. If something else has (a clock edge, an unmoved input, another
input with an earlier arrival) or an output changed with no stimulus of its
own, the trace cannot tell what an output answered: a bit that changed since
then is masked and every other bit is still compared. The header counts both
per output under `moved_input_response`.

Refusals are never silent: a port the trace does not carry, a scope the VCD
does not declare, or a trace whose bytes no longer match the Step-5 record
yields NO pattern for that case and a named reason.

chip-AGNOSTIC: port names and directions come from the DUT's own source (via
the Step-5 record), widths from the VCD the simulator wrote.
"""
from __future__ import annotations

# --- sibling-import path (vibe-ic#2104) ------------------------------------
import os as _os                                                    # noqa: E402
import sys as _sys                                                  # noqa: E402

if _os.path.dirname(_os.path.abspath(__file__)) not in _sys.path:
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
# ---------------------------------------------------------------------------

import argparse
import gzip
import hashlib
import bisect
import heapq
from decimal import Decimal
from fractions import Fraction
from itertools import chain
import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import _atomic_artefact as _aa

PROGRAM = "ate_pattern_gen"
SCHEMA = "vibeic.ate_pattern.v1"
FORMAT = "event_timed_vcd_replay"
#: Where Step 38 puts the patterns, inside the hand-off kit.
PATTERN_SUBDIR = "ate_patterns"
#: The Step-5 record (the producer's own constant, read here as a path).
STEP5_RECORD_REL = ("phase2/stage1/sim_full_stack/functional/"
                    "functional_cases.json")
_DIRS = {"input": "drive", "output": "expect", "inout": "bidir"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def vcd_header(path: Path, scope: str) -> Tuple[str, Dict[str, Tuple[str, int]]]:
    """(timescale, {name: (id, width)}) for the vars declared DIRECTLY in
    `scope` (`a/b`; sub-scopes are not read)."""
    want = scope.split("/")
    stack: List[str] = []
    timescale: List[str] = []
    names: Dict[str, Tuple[str, int]] = {}
    in_ts = False
    with Path(path).open("r", errors="replace") as fh:
        for line in fh:
            words = line.split()
            if not words:
                continue
            if in_ts or words[0] == "$timescale":
                timescale += [w for w in words if w not in ("$timescale",
                                                            "$end")]
                in_ts = "$end" not in words
            elif words[0] == "$scope" and len(words) >= 3:
                stack.append(words[2])
            elif words[0] == "$upscope" and stack:
                stack.pop()
            elif words[0] == "$var" and len(words) >= 5 and stack == want:
                names[words[4]] = (words[3], int(words[2]))
            elif words[0] == "$enddefinitions":
                break
    return " ".join(timescale), names


def vcd_changes(path: Path, ids: set) -> Iterator[Tuple[int, Dict[str, str]]]:
    """(time, {id: value}) per VCD timestamp, for the ids in `ids` only.

    Streams: a trace of millions of timestamps is never held in memory. A
    timestamp at which none of `ids` changed yields an empty dict."""
    header = True
    t: Optional[int] = None
    cur: Dict[str, str] = {}
    with Path(path).open("r", errors="replace") as fh:
        for line in fh:
            if header:
                if line.lstrip().startswith("$enddefinitions"):
                    header = False
                continue
            s = line.strip()
            if not s:
                continue
            c = s[0]
            if c == "#":
                if t is not None:
                    yield t, cur
                t, cur = int(s[1:]), {}
            elif c in "01xzXZ":
                if s[1:] in ids:
                    cur[s[1:]] = c.lower()
            elif c in "bB":
                val, _sp, vid = s[1:].partition(" ")
                vid = vid.strip()
                if vid in ids:
                    cur[vid] = val.lower()
    if t is not None:
        yield t, cur


def _extend(val: str, width: int) -> str:
    if len(val) >= width:
        return val[-width:]
    fill = val[0] if val and val[0] in "xz" else "0"
    return fill * (width - len(val)) + val


CONVENTION = "flow/rtl_conventions.json#scan_data_input_low"


class UndrivenInput(ValueError):
    """A chip input the bench leaves undriven ('z') with no declared level."""

    def __init__(self, port: str, at: int, bus: bool = False):
        why = ("is a multi-bit input, and a declared functional value is tied only to a 1-bit input"
               if bus else "has no declared L20 test_mode functional value")
        super().__init__(f"input {port!r} is undriven ('z') at trace time {at} and {why}; "
                         f"a functional pattern never ships 'z' on a chip input")
        self.port = port


def undriven_input_levels(project: Path) -> Dict[str, Dict[str, Any]]:
    """{port: {"level": 0|1, "basis": ...}} for chip inputs a functional bench
    may leave undriven: the L20 test_mode functional_values first, then each
    L20 scan chain's scan_in at 0 by the recorded IC convention (scan data
    inputs are driven low while scan enable is inactive). Any other input has
    no level, and a pattern that leaves it 'z' is refused."""
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    _, document = load_l_doc(Path(project), "L20")
    fields = l_doc_fields(document) if isinstance(document, dict) else {}
    mode = fields.get("test_mode") if isinstance(fields.get("test_mode"), dict) else {}
    levels: Dict[str, Dict[str, Any]] = {}
    for chain in fields.get("scan_chains") or []:
        name = chain.get("scan_in") if isinstance(chain, dict) else None
        if isinstance(name, str) and name:
            levels[name] = {"level": 0, "basis": f"convention {CONVENTION}"}
    for name, value in (mode.get("functional_values") or {}).items():
        if type(value) is int and value in (0, 1):
            levels[str(name)] = {"level": value, "basis": "L20 test_mode.functional_values"}
    return levels


def columns_for(names: Dict[str, Tuple[str, int]], scope: str,
                ports: List[Dict[str, str]]
                ) -> Tuple[Optional[Dict[str, List[Tuple[str, str, int]]]], str]:
    """({drive|expect|bidir: [(name, id, width)]}, "") or (None, refusal)."""
    if not names:
        return None, f"the VCD declares no variable in scope {scope!r}"
    cols: Dict[str, List[Tuple[str, str, int]]] = {
        "drive": [], "expect": [], "bidir": []}
    absent = []
    for p in ports:
        kind = _DIRS.get(str(p.get("direction")))
        if kind is None:
            return None, (f"port {p.get('name')!r} has direction "
                          f"{p.get('direction')!r}")
        hit = names.get(str(p.get("name")))
        if hit is None:
            absent.append(p.get("name"))
            continue
        cols[kind].append((str(p["name"]), hit[0], hit[1]))
    if absent:
        return None, (f"the trace carries no value for DUT port(s) {absent} "
                      f"in scope {scope!r}")
    if not (cols["drive"] or cols["bidir"]) \
            or not (cols["expect"] or cols["bidir"]):
        return None, "the DUT has no drivable or no observable port"
    return cols, ""


def vector_rows(vcd: Path, cols: Dict[str, List[Tuple[str, str, int]]],
                delays: Optional[Dict[str, int]] = None,
                undeclared: Optional[Dict[str, str]] = None,
                timemap: Optional[Callable[[int], Fraction]] = None,
                edges: Optional[List[int]] = None,
                ties: Optional[Dict[str, Dict[str, Any]]] = None,
                asynchronous: Optional[Dict[str, str]] = None,
                resets: Optional[Dict[str, str]] = None
                ) -> Iterator[Tuple[int, List[str], Optional[str]]]:
    """(time, [time, drive, expect, bidir], pin) per timestamp at which a PORT
    changed, each column the ports' bit strings joined by `_` (MSB first, `-`
    for an empty column). `pin` is None, or while a delayed change is in flight
    the expect column the chip can show then (see the module docstring).

    `delays` {id: units} places every change of that id after the trace's
    first timestamp that much later; the first timestamp's level is the
    initial level. A change of an `undeclared` id after the first timestamp,
    or of a delayed id while its previous change is still in flight, raises
    ValueError. Each trace timestamp is first mapped by `timemap` (the delays
    are added after); ValueError when that is not a whole number, or when a
    delayed change would reach the next of the mapped rising clock `edges`.
    A change of an `asynchronous` id {id: port} is applied at its mapped time
    with no delay; ValueError when that time is one of the rising `edges`.
    A change of an asynchronous reset in `resets` {id: asserted level} to that
    level is applied at its mapped time too, unless that is a rising edge.

    A 1-bit drive column whose value is 'z' (the bench does not drive it) ships
    its `ties` {port: {"level"}} level instead, counted in that entry's "rows";
    without a level, or a multi-bit column carrying 'z' (a declared value is never
    replicated into every bit), UndrivenInput: a functional pattern never ships
    'z' on a chip input."""
    ids = {vid for v in cols.values() for _n, vid, _w in v}
    delays, undeclared = delays or {}, undeclared or {}
    asynchronous, resets = asynchronous or {}, resets or {}
    timemap = timemap or Fraction
    edges = edges or []
    state: Dict[str, str] = {}
    pending: List[Tuple[int, int, str, str]] = []
    in_flight: Dict[str, int] = {}  # id: the time its change was made, until it is driven
    # From the oldest change in flight on, per timestamp: [time, expect before it, has any of it reached the chip].
    since: List[List[Any]] = []
    stimuli = {vid for kind in ("drive", "bidir") for _n, vid, _w in cols[kind]}
    order = 0
    first = True

    ties = ties if ties is not None else {}

    def drive(name: str, value: str, t: int) -> str:
        if "z" not in value:
            return value
        tie = ties.get(name) if len(value) == 1 else None
        if tie is None:
            raise UndrivenInput(name, t, bus=len(value) > 1)
        tie["rows"] = tie.get("rows", 0) + 1
        return value.replace("z", str(tie["level"]))

    def expected() -> str:
        return "_".join(_extend(state.get(vid, "x"), w) for _n, vid, w in cols["expect"]) or "-"

    def row(t: int) -> Tuple[int, List[str], Optional[str]]:
        parts = [str(t)]
        for kind in ("drive", "expect", "bidir"):
            parts.append("_".join(
                drive(n, _extend(state.get(vid, "x"), w), t) if kind == "drive"
                else _extend(state.get(vid, "x"), w)
                for n, vid, w in cols[kind]) or "-")
        oldest = min(in_flight.values(), default=None)
        since[:] = [e for e in since if oldest is not None and e[0] >= oldest]
        if not since:
            return t, parts, None
        if not any(reached for _t, _before, reached in since):
            return t, parts, since[0][1]
        return t, parts, "".join(c if all(before[i] == c for _t, before, _r in since) else "x"
                                 for i, c in enumerate(parts[2]))

    def apply(vid: str, val: str, into: Dict[str, str]) -> None:
        into[vid] = val
        made = in_flight.pop(vid)
        for entry in since:
            entry[2] = entry[2] or entry[0] == made

    def due(before: Optional[int]) -> Iterator[Tuple[int, List[str], Optional[str]]]:
        while pending and (before is None or pending[0][0] < before):
            at = pending[0][0]
            while pending and pending[0][0] == at:
                _t, _n, vid, val = heapq.heappop(pending)
                apply(vid, val, state)
            yield row(at)

    for t, changes in vcd_changes(vcd, ids):
        if not changes and not first:
            continue
        scaled = Fraction(timemap(t))
        if scaled.denominator != 1:
            raise ValueError(f"timestamp {t} scaled to the declared clock is not a whole number of trace units")
        t = scaled.numerator
        yield from due(t)
        now: Dict[str, str] = {}
        for vid, val in changes.items():
            if not first and vid in asynchronous:
                if t in edges:
                    raise ValueError(f"asynchronous input {asynchronous[vid]!r} changes at {t}, on a "
                                     f"capturing clock edge")
                now[vid] = val
                continue
            if not first and val == resets.get(vid) and vid not in in_flight and t not in edges:
                now[vid] = val
                continue
            if not first and vid in undeclared:
                raise ValueError(f"input {undeclared[vid]!r} changes at {t} without one declared SDC input arrival")
            if delays.get(vid) and not first:
                if vid in in_flight:
                    raise ValueError(f"a pulse at {t} is narrower than the declared arrival of its input")
                following = bisect.bisect_right(edges, t)
                if following < len(edges) and t + delays[vid] >= edges[following]:
                    raise ValueError(f"the declared arrival of an input change at {t} reaches the next "
                                     f"clock edge at {edges[following]}")
                order += 1
                in_flight[vid] = t
                heapq.heappush(pending, (t + delays[vid], order, vid, val))
            else:
                now[vid] = val
        if in_flight:
            since.append([t, expected(), t not in in_flight.values() or not stimuli.isdisjoint(now)])
        while pending and pending[0][0] == t:
            _t, _n, vid, val = heapq.heappop(pending)
            apply(vid, val, now)
        if not now and not first:
            continue
        first = False
        state.update(now)
        yield row(t)
    yield from due(None)


def strobed_rows(rows: Iterator[Tuple[int, List[str], Optional[str]]], edges: List[int],
                 strobes: List[Optional[Tuple[str, int]]], responses: Dict[str, Dict[str, int]]) -> Iterator[str]:
    """The text rows `<time> <drive> <expect> <bidir>`: a bit of a `vector_rows`
    row that is compared before the next row shows its `pin` value.

    `strobes` gives (port, units after each rising edge) per character of the
    expect column. `responses` {port: {"held", "masked"}} counts the compares
    that differ from the trace's own value."""
    last = None
    for item in chain(rows, [None]):
        if last is not None:
            t, parts, pin = last
            if pin is not None and pin != parts[2]:
                shown = list(parts[2])
                for i, value in enumerate(pin):
                    if value == shown[i]:
                        continue
                    port, offset = strobes[i]
                    k = bisect.bisect_right(edges, t - offset)
                    if k == len(edges) or (item is not None and edges[k] + offset > item[0]):
                        continue
                    if value in "01" or shown[i] in "01":
                        count = responses.setdefault(port, {"held": 0, "masked": 0})
                        count["held" if value in "01" else "masked"] += 1
                    shown[i] = value
                parts[2] = "".join(shown)
            yield " ".join(parts) + "\n"
        last = item


_TIMESCALE_S = {"s": Decimal(1), "ms": Decimal("1e-3"), "us": Decimal("1e-6"),
                "ns": Decimal("1e-9"), "ps": Decimal("1e-12"), "fs": Decimal("1e-15")}


def declared_input_arrivals(sdc: Path, sdf_texts: List[str] = ()) -> Dict[str, Any]:
    """The design's declared tester input timing, read from its SDC by the
    derivation the GLS bench bridge uses: {sdc, unit_source,
    clocks, arrival_ns {port: ns}}. ValueError when the SDC cannot be read."""
    import sdf_gate_sim as _gls
    clocks = _gls.declared_sdc_clocks(Path(sdc), list(sdf_texts))
    arrivals = _gls.bench_input_delays("`timescale 1ns/1ps", clocks, Path(sdc).read_text()) \
        if clocks.get("unit_s") else {}
    return {"sdc": str(sdc),
            "unit_source": clocks.get("unit_source"), "clocks": sorted(clocks["clocks_s"]),
            "arrival_ns": dict(sorted(arrivals.items()))}


def tester_clock(vcd: Path, tick: Decimal, cols: Dict[str, List[Tuple[str, str, int]]],
                 sdc: Path, sdf_texts: List[str] = ()) -> Dict[str, Any]:
    """The declared tester clock of this trace: {sdc, unit_source, port,
    declared/bench periods in trace units, scale}. ValueError names why there
    is none."""
    import sdf_gate_sim as _gls
    clocks = _gls.declared_sdc_clocks(Path(sdc), list(sdf_texts))
    if not clocks.get("unit_s") or len(clocks["clocks_s"]) != 1:
        raise ValueError(f"the SDC declares {len(clocks['clocks_s'])} port clocks; a tester period needs exactly one")
    (port, period_s), = clocks["clocks_s"].items()
    vid = next((v for n, v, w in cols["drive"] if n == port and w == 1), None)
    if vid is None:
        raise ValueError(f"the declared clock {port!r} is not a one-bit drive column of the trace")
    declared = Decimal(str(period_s)) / tick
    if declared != declared.to_integral_value():
        raise ValueError(f"the declared period of {port!r} is not a whole number of trace units")
    rises, falls, level = [], [], None
    for t, changes in vcd_changes(vcd, {vid}):
        if vid in changes:
            if level == "0" and changes[vid] == "1":
                rises.append(t)
            if level == "1" and changes[vid] == "0" and rises:
                falls.append(t - rises[-1])
            level = changes[vid]
    intervals = {b - a for a, b in zip(rises, rises[1:])}
    if len(intervals) != 1:
        raise ValueError(f"the bench clock {port!r} is not strictly periodic "
                         f"({len(rises)} rising edges, {len(intervals)} distinct intervals)")
    bench = intervals.pop()
    import sdc_constraints as _sdcc
    period_ns, rise_ns, fall_ns, waveform = _sdcc.clock_waveform(Path(sdc).read_text(), port)
    if period_ns * _TIMESCALE_S["ns"] / tick != declared:
        raise ValueError(f"the SDC waveform of {port!r} is not in the declared clock's time unit")
    out = {"sdc": str(sdc), "unit_source": clocks.get("unit_source"), "port": port,
           "declared_period_trace_units": int(declared), "bench_period_trace_units": bench,
           "scale": f"{int(declared)}/{bench}"}
    if not waveform:
        return out, (lambda t: Fraction(t * int(declared), bench)), rises
    high = (fall_ns - rise_ns) * _TIMESCALE_S["ns"] / tick
    if high != high.to_integral_value():
        raise ValueError(f"the declared high time of {port!r} is not a whole number of trace units")
    if len(set(falls)) != 1:
        raise ValueError(f"the bench clock {port!r} has no constant high time to map onto the declared waveform")
    high, bench_high, period = int(high), falls[0], int(declared)
    out.update(waveform_ns=[str(rise_ns), str(fall_ns)], high_trace_units=high, bench_high_trace_units=bench_high)

    def timemap(t: int) -> Fraction:
        k = bisect.bisect_right(rises, t) - 1
        if k < 0:
            return Fraction(t * period, bench)
        start, offset = Fraction(rises[k] * period, bench), t - rises[k]
        if offset < bench_high:
            return start + Fraction(offset * high, bench_high)
        return start + high + Fraction((offset - bench_high) * (period - high), bench - bench_high)
    return out, timemap, rises


def output_strobes(sdc: Path, cols: Dict[str, List[Tuple[str, str, int]]], clock: Dict[str, Any],
                   tick: Decimal) -> Dict[str, Any]:
    """Each expect column's compare offset after the tester clock's rising edge,
    from the SDC (`sdc_constraints.bench_output_deadline`), in ns and trace units."""
    import sdc_constraints as _sdcc
    text = Path(sdc).read_text()
    period_ns = clock["declared_period_trace_units"] * tick / _TIMESCALE_S["ns"]

    def units(ns) -> int:
        value = Decimal(str(ns)) * _TIMESCALE_S["ns"] / tick
        if value != value.to_integral_value():
            raise ValueError(f"an output deadline of {ns} ns is not a whole number of trace units")
        return int(value)
    ports: Dict[str, Any] = {}
    for name, _vid, _w in cols["expect"]:
        schedule = _sdcc.bench_output_deadline(text, name, clock["port"], float(period_ns))
        if Decimal(str(schedule["clock_period_ns"])) != period_ns:
            raise ValueError(f"the output deadline of {name!r} is not in the declared clock's time unit")
        ports[name] = {"ns": schedule["sample_offset_ns"], "trace_units": units(schedule["sample_offset_ns"]),
                       "basis": schedule["basis"]}
        if schedule.get("bit_sample_offsets_ns"):
            ports[name]["bits"] = {bit: {"ns": ns, "trace_units": units(ns)}
                                   for bit, ns in schedule["bit_sample_offsets_ns"].items()}
    return {"clock": clock["port"], "edge": "rise", "ports": ports}


def write_pattern(vcd: Path, scope: str, ports: List[Dict[str, str]],
                  vec_path: Path, *, sdc: Optional[Path] = None,
                  sdf_texts: List[str] = (),
                  launched_ns: Optional[Dict[str, Any]] = None,
                  undriven_levels: Optional[Dict[str, Dict[str, Any]]] = None,
                  asynchronous_ports: Optional[Dict[str, Any]] = None,
                  asynchronous_resets: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Write the gzip vector file; return the header, or {"status": "REFUSED"}.

    `asynchronous_ports` {port: timing_class_sources} are the inputs the design
    declares asynchronous: with `sdc`, their changes are placed at the bench
    time without an arrival (see the module docstring).
    `asynchronous_resets` {port: {"asserted_level", "sources"}}
    (declared_asynchronous_resets) places only the asserting change that way.

    `launched_ns` {port: ns} is the arrival a bench already applied to an input
    (its Step-5 observation's input_delays_ns): that much of the declared
    arrival is already in the trace, so only the rest is added. A bench that
    applied more than the declared arrival, or whose applied arrival is not a
    whole number of trace units at the declared clock, is refused.

    With `sdc`, the rows run at the declared tester clock and the drive columns
    carry the declared input arrivals (see the module docstring); without it
    the rows are the trace's own timestamps.

    `undriven_levels` (undriven_input_levels) gives the level an input the bench
    leaves 'z' ships at; such an input without a level refuses the pattern with
    the pin named ("undriven_input"). The header's "undriven_inputs" records
    each level used, its basis and the rows it filled.

    gzip with mtime 0 so the same trace always gives the same bytes (and the
    same sha256)."""
    timescale, names = vcd_header(vcd, scope)
    cols, why = columns_for(names, scope, ports)
    if cols is None:
        return {"status": "REFUSED", "reason": why}
    delays: Dict[str, int] = {}
    undeclared: Dict[str, str] = {}
    asynchronous: Dict[str, str] = {}
    resets: Dict[str, str] = {}
    arrival = clock = strobe = None
    timemap, edges = None, []
    if sdc is not None:
        try:
            declared = declared_input_arrivals(Path(sdc), sdf_texts)
        except (OSError, ValueError) as exc:
            return {"status": "REFUSED", "reason": f"the declared SDC cannot be read: {exc}"}
        words = timescale.replace(" ", "")
        unit = next((u for u in sorted(_TIMESCALE_S, key=len, reverse=True) if words.endswith(u)), None)
        try:
            tick = Decimal(words[:-len(unit)]) * _TIMESCALE_S[unit]
        except (TypeError, ArithmeticError, KeyError):
            return {"status": "REFUSED", "reason": f"the trace timescale {timescale!r} is not a time"}
        try:
            clock, timemap, rises = tester_clock(vcd, tick, cols, Path(sdc), sdf_texts)
        except (OSError, ValueError) as exc:
            return {"status": "REFUSED", "reason": f"no declared tester clock: {exc}"}
        edges = [Fraction(timemap(t)) for t in rises]
        if any(e.denominator != 1 for e in edges):
            return {"status": "REFUSED", "reason": "a clock edge mapped to the declared clock is not a whole number of trace units"}
        edges = [int(e) for e in edges]
        try:
            strobe = output_strobes(Path(sdc), cols, clock, tick)
        except (OSError, ValueError) as exc:
            return {"status": "REFUSED", "reason": f"no declared output strobe: {exc}"}
        arrival = {k: declared[k] for k in ("sdc", "unit_source", "clocks")}
        arrival["ports"] = {}
        for name, vid, width in cols["drive"]:
            if name in declared["clocks"]:
                continue
            reset = (asynchronous_resets or {}).get(name) if width == 1 else None
            if reset:
                resets[vid] = reset["asserted_level"]
                arrival["ports"][name] = {"asynchronous_reset": {
                    **reset, "assertion": "bench time, no arrival", "release": "declared arrival"}}
            if name in (asynchronous_ports or {}):
                asynchronous[vid] = name
                arrival["ports"][name] = {"timing_class": "asynchronous", "placed": "bench time, no arrival",
                                          "timing_class_sources": asynchronous_ports[name]}
                continue
            if name not in declared["arrival_ns"]:
                undeclared[vid] = name
                continue
            units = Decimal(declared["arrival_ns"][name]) * _TIMESCALE_S["ns"] / tick
            if units != units.to_integral_value():
                return {"status": "REFUSED", "reason": (
                    f"the declared arrival of {name!r} is not a whole number of trace time units")}
            applied = (launched_ns or {}).get(name)
            entry = {"ns": declared["arrival_ns"][name], "trace_units": int(units)}
            if applied:
                if clock.get("waveform_ns"):
                    return {"status": "REFUSED", "reason": (
                        f"the bench applied an arrival to {name!r} and the declared clock has a waveform; "
                        "the applied arrival cannot be mapped onto it")}
                scaled = (Fraction(Decimal(str(applied)) * _TIMESCALE_S["ns"] / tick)
                          * clock["declared_period_trace_units"] / clock["bench_period_trace_units"])
                if scaled.denominator != 1 or scaled > int(units):
                    return {"status": "REFUSED", "reason": (
                        f"the bench applied {applied} ns to {name!r}, which is not a whole number of trace "
                        f"units at the declared clock or exceeds its declared arrival of "
                        f"{declared['arrival_ns'][name]} ns")}
                units = int(units) - int(scaled)
                entry.update(bench_applied_ns=applied, added_trace_units=int(units))
            delays[vid] = int(units)
            arrival["ports"][name] = {**entry, **arrival["ports"].get(name, {})}
        read = [vid for v in cols.values() for _n, vid, _w in v]
        if any(read.count(vid) > 1 for vid in [*delays, *undeclared, *asynchronous]):
            return {"status": "REFUSED", "reason": "an input's trace signal is read by more than one column"}
    strobes: List[Optional[Tuple[str, int]]] = []
    for name, _vid, w in cols["expect"] if strobe is not None else ():
        port = strobe["ports"][name]
        strobes += [None] if strobes else []
        strobes += [(name, (port.get("bits") or {}).get(str(w - 1 - i), port)["trace_units"]) for i in range(w)]
    responses: Dict[str, Dict[str, int]] = {}
    n = 0
    ties = {name: dict(level) for name, level in (undriven_levels or {}).items()}
    try:
        with _aa.writing(vec_path, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw,
                               mtime=0) as gz:
                rows = vector_rows(vcd, cols, delays, undeclared, timemap, edges, ties, asynchronous, resets)
                for row in strobed_rows(rows, edges, strobes, responses):
                    gz.write(row.encode())
                    n += 1
    except UndrivenInput as exc:
        vec_path.unlink(missing_ok=True)
        return {"status": "REFUSED", "reason": str(exc), "undriven_input": exc.port}
    except ValueError as exc:
        vec_path.unlink(missing_ok=True)
        return {"status": "REFUSED", "reason": str(exc)}
    if n == 0:
        vec_path.unlink(missing_ok=True)
        return {"status": "REFUSED", "reason": "the VCD records no timestamp"}
    return {
        "status": "WROTE",
        "schema": SCHEMA, "program": PROGRAM, "format": FORMAT,
        "timescale": timescale, "dut_scope": scope,
        **({"tester_clock": clock} if clock is not None else {}),
        **({"input_arrival": arrival} if arrival is not None else {}),
        **({"output_strobe": strobe} if strobe is not None else {}),
        "columns": {k: [{"name": nm, "width": w} for nm, _v, w in v]
                    for k, v in cols.items()},
        "row_layout": "<time> <drive> <expect> <bidir>",
        "strobe": (("each expect column is compared at its output_strobe offset after every "
                    "rising edge of the tester clock, on the value the rows hold then; 'x' masks "
                    "the compare") if strobe is not None else
                   ("expect columns are the settled pin state at the row's "
                    "timestamp in the zero-delay simulation; 'x' masks the "
                    "compare")),
        "vector_count": n,
        **({"moved_input_response": responses} if responses else {}),
        **({"undriven_inputs": {k: v for k, v in ties.items() if v.get("rows")}}
           if any(v.get("rows") for v in ties.values()) else {}),
    }


def _rel(project: Path, path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(project).resolve()))
    except ValueError:
        return str(path)


def load_step5(project: Path) -> Optional[dict]:
    try:
        record = json.loads((Path(project) / STEP5_RECORD_REL).read_text())
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _declared_inputs(project: Path, rec: dict, vcd: Path, scope: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(`declared_async_input_ports` record, the L9 it read) of the DUT, by the
    reader Step 67 uses (the chip publication of L9 for a pad-ring DUT, Phase-1
    L9 otherwise). ({}, {}) when it cannot be read or reports a problem."""
    from types import SimpleNamespace
    from flow_native_adapters import declared_async_input_ports
    from l_doc_consumer_contract import L9_INTERFACE, read_l9_interface
    top = rec.get("full_stack_top") or {}
    ports = rec.get("dut_ports")
    if not isinstance(top.get("module"), str) or not isinstance(ports, list):
        return {}, {}
    try:
        _ts, names = vcd_header(vcd, scope)
        chip_l9 = (read_l9_interface(Path(project) / "work/flow/chip" / L9_INTERFACE)
                   if top.get("pad_ring") else None)
        # The simulation model also carries its supply pins as inouts; the L9
        # interface lists logic ports only. A logic inout makes the shapes
        # differ, and the reader then reports a problem (synchronous rule kept).
        netlist = SimpleNamespace(top=top["module"], ports={
            str(p["name"]): (str(p.get("direction")), list(range(names[p["name"]][1])))
            for p in ports if isinstance(p, dict) and p.get("name") in names
            and p.get("direction") in ("input", "output")})
        declared = declared_async_input_ports(Path(project), netlist, chip_l9=chip_l9)
        if declared.get("problem"):
            return {}, {}
        return declared, chip_l9 or (read_l9_interface(Path(declared["file"])) if declared.get("file") else {})
    except (OSError, ValueError, KeyError, TypeError):
        return {}, {}


def declared_asynchronous_inputs(project: Path, rec: dict, vcd: Path, scope: str) -> Dict[str, Any]:
    """{port: timing_class_sources} of the DUT inputs the design declares
    asynchronous. {} when it cannot be read: such inputs keep the synchronous
    arrival rule."""
    return dict(_declared_inputs(project, rec, vcd, scope)[0].get("ports") or {})


def declared_asynchronous_resets(project: Path, rec: dict, vcd: Path, scope: str) -> Dict[str, Dict[str, Any]]:
    """{port: {"asserted_level", "sources"}} of the DUT inputs the design's
    documents declare as an asynchronous reset with an active level.

    The port's L9 `timing_class` is `reset`; Phase-1 L9's reset record (the
    pad-ring publication carries the ports only) gives `sync` and `polarity`.
    Both must be explicit there (a name convention or a conflict declares
    nothing), and `sync` must cite a line the port's own class cites. Anything
    else is left out and keeps the arrival on both edges."""
    from l_doc_consumer_contract import L9_INTERFACE, generated_docs_dir, read_l9_interface
    _declared, l9 = _declared_inputs(project, rec, vcd, scope)
    out: Dict[str, Dict[str, Any]] = {}
    try:
        rows = [p for p in l9.get("top_ports") or l9.get("ports") or []
                if p.get("timing_class") == "reset" and p.get("direction") == "input" and p.get("width") == 1]
        phase1 = read_l9_interface(generated_docs_dir(Path(project)) / L9_INTERFACE) if rows else {}
        for port in rows:
            cited = {(s["file"], s["line"]) for s in port.get("timing_class_sources") or []}
            facts = set()
            for record in [*(phase1.get("reset_domains") or []), *(phase1.get("resets") or [])]:
                if record.get("name") != port["name"]:
                    continue
                origin = record.get("semantic_provenance") or {}
                lines = {field: tuple((s["file"], s["line"]) for s in (origin.get(field) or {}).get("basis") or [])
                         for field in ("sync", "polarity")}
                explicit = all((origin.get(field) or {}).get("kind") == "explicit" and lines[field] for field in lines)
                level = {"active_low": "0", "active_high": "1"}.get(record.get("polarity"))
                own = tuple(line for line in lines["sync"] if line in cited)
                facts.add((level, tuple(dict.fromkeys(own + lines["polarity"])))
                          if explicit and level and own and record.get("sync") == "asynchronous" else None)
            if facts and None not in facts and len({level for level, _lines in facts}) == 1:
                level, lines = sorted(facts)[0]
                out[port["name"]] = {"asserted_level": level,
                                     "sources": [{"file": file, "line": line} for file, line in lines]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    return out


def emit(project: Path, out_dir: Path, seeds: List[str], *, sdc: Optional[Path] = None,
         sdf_texts: List[str] = ()) -> Dict[str, Any]:
    """Convert every seed's Step-5 trace into a pattern file under `out_dir`.

    Returns {"patterns": [...], "not_converted": [...], "excluded": [...],
    "step5_record": {...}}. A seed is converted only when Step 5 PASSED it and
    recorded a verified trace whose bytes still hash to the record. A seed Step
    5 EXCLUDED as a non-functional acceptance (a coverage figure) is listed with
    Step 5's reason; every other seed without a pattern is `not_converted`."""
    project = Path(project)
    res: Dict[str, Any] = {"patterns": [], "not_converted": [],
                           "excluded": [], "step5_record": None}
    rec = load_step5(project)
    if rec is None:
        res["not_converted"] = [{"case": s, "reason": (
            f"no Step-5 functional record at {STEP5_RECORD_REL}: no trace "
            f"this flow produced exists to convert")} for s in seeds]
        return res
    rpath = project / STEP5_RECORD_REL
    res["step5_record"] = {"path": STEP5_RECORD_REL,
                           "sha256": sha256_file(rpath),
                           "verdict": rec.get("verdict")}
    by_name = {}
    cases = rec.get("cases")
    if isinstance(cases, list):
        for case in cases:
            if isinstance(case, dict):
                by_name.setdefault(str(case.get("name")), []).append(case)
    ports = rec.get("dut_ports")
    levels = undriven_input_levels(project)
    for seed in seeds:
        cases = by_name.get(seed, [])
        if not cases:
            res["not_converted"].append({"case": seed, "reason": (
                "Step 5 recorded no row for this L10 case")})
            continue
        if len(cases) != 1:
            reason = "Step 5 recorded duplicate rows for this L10 case"
            if any(case.get("state") == "failed" for case in cases):
                reason += ", including a failed case"
            res["not_converted"].append({"case": seed, "reason": reason})
            continue
        case = cases[0]
        if case.get("state") == "excluded":
            res["excluded"].append({"case": seed, "reason": case.get("reason")})
            continue
        if case.get("state") != "passed":
            res["not_converted"].append({"case": seed, "reason": (
                f"Step 5 state {case.get('state')!r}: only a case the "
                f"design passed has an expected response to put on a tester")})
            continue
        tr = case.get("trace") or {}
        if not tr.get("scope_verified") or not tr.get("vcd"):
            res["not_converted"].append({"case": seed, "reason": (
                f"Step 5 recorded no verified trace for this case: "
                f"{tr.get('reason') or 'no trace entry'}")})
            continue
        if not isinstance(ports, list) or not ports:
            res["not_converted"].append({"case": seed, "reason": (
                "the Step-5 record carries no DUT port list")})
            continue
        vcd = project / str(tr["vcd"])
        if not vcd.is_file() or sha256_file(vcd) != tr.get("sha256"):
            res["not_converted"].append({"case": seed, "reason": (
                f"the trace {tr['vcd']} is absent or no longer hashes to the "
                f"Step-5 record")})
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        vec = out_dir / f"{seed}.vec.gz"
        launched = (case.get("observation") or {}).get("input_delays_ns") or {}
        doc = write_pattern(vcd, str(tr.get("scope")), ports, vec, sdc=sdc, sdf_texts=sdf_texts,
                            launched_ns=launched if isinstance(launched, dict) else {},
                            undriven_levels=levels,
                            asynchronous_ports=(declared_asynchronous_inputs(project, rec, vcd, str(tr.get("scope")))
                                                if sdc is not None else None),
                            asynchronous_resets=(declared_asynchronous_resets(project, rec, vcd, str(tr.get("scope")))
                                                 if sdc is not None else None))
        if doc.get("status") != "WROTE":
            res["not_converted"].append({"case": seed, "reason": doc.get("reason"),
                                         **({"undriven_input": doc["undriven_input"]}
                                            if doc.get("undriven_input") else {})})
            continue
        doc.pop("status", None)
        doc["case"] = seed
        doc["dut_module"] = case.get("instantiates")
        doc["vectors_file"] = {"path": _rel(project, vec),
                               "sha256": sha256_file(vec)}
        doc["source_trace"] = {"path": str(tr["vcd"]), "sha256": tr["sha256"]}
        doc["step5_record"] = res["step5_record"]
        out = out_dir / f"{seed}.json"
        _aa.write_text(out, json.dumps(doc, indent=2) + "\n")
        res["patterns"].append({
            "case": seed,
            "path": _rel(project, out),
            "sha256": sha256_file(out),
            "vector_count": doc["vector_count"],
            "source_trace": doc["source_trace"]})
    return res


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("project", type=Path)
    ap.add_argument("--case", action="append", default=[],
                    help="L10 case id to convert (repeatable)")
    ap.add_argument("--out-dir", type=Path, default=None)
    args = ap.parse_args(argv)
    project = args.project.resolve()
    out_dir = args.out_dir or (project / "phase3/stage4/foundry_handoff"
                               / PATTERN_SUBDIR)
    seeds = args.case
    if not seeds:
        rec = load_step5(project) or {}
        cases = rec.get("cases")
        if isinstance(cases, list):
            seeds = [str(case["name"]) for case in cases
                     if isinstance(case, dict) and case.get("name")]
    res = emit(project, out_dir, seeds)
    print(json.dumps({k: res[k] for k in ("patterns", "not_converted",
                                          "excluded")}, indent=2))
    if res["not_converted"] or not res["patterns"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
