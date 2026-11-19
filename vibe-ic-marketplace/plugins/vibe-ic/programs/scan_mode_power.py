"""Test-mode power and dynamic IR from the production test patterns' own replay.

The serial STIL timed replay dumps the chip's switching at the default corner.
That trace goes through the same transient IR step as functional activity
(`Vibeic.TransientIR`: OpenSTA window power per instance, on-die capacitance,
the PSM fork's transient solve). The per-window OpenSTA power is then split
by the scan-enable pin into shift and capture time, and the worst droop is
labelled with the mode it falls in. Nothing here is a limit: the declared
power budget and supply range judge it where they are declared.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def _tick_seconds(vcd, scope):
    from ate_pattern_gen import vcd_header

    timescale, _ = vcd_header(Path(vcd), scope)
    match = re.fullmatch(r"(\d+)\s*(s|ms|us|ns|ps|fs)", timescale.strip())
    if not match:
        raise ValueError(f"replay trace has no native timescale: {timescale!r}")
    return int(match[1]) * {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}[match[2]]


def mode_intervals(vcd, scope, pin, shift_level):
    """[(begin_s, end_s, "shift"|"capture")] from the scan-enable pin in the trace."""
    from ate_pattern_gen import vcd_changes
    from psm_native_capacitance import _normal, _vcd_slots

    tick = _tick_seconds(vcd, scope)
    slot = _vcd_slots(Path(vcd), scope).get(_normal(pin))
    if slot is None or slot[2] != 1:
        raise ValueError(f"scan enable {pin} is not a scalar in the replay trace")
    intervals, level, start, last = [], None, 0, 0
    for time, updates in vcd_changes(Path(vcd), {slot[0]}):
        last = time
        if slot[0] not in updates:
            continue
        value = updates[slot[0]]
        if level is not None and value != level:
            intervals.append((start * tick, time * tick, "shift" if level == str(shift_level) else "capture"))
            start = time
        if level is None:
            start = time
        level = value
    if level is not None and last > start:
        intervals.append((start * tick, last * tick, "shift" if level == str(shift_level) else "capture"))
    return intervals


# Clock cycles kept on each side of the analysed capture: an execution budget (the
# per-window power read grows with trace length), not a limit.
SPAN_CYCLES = 48


def capture_span(intervals, period_s, events=None, cycles=SPAN_CYCLES):
    """(begin_s, end_s) around a capture that follows a shift, or None.

    Rule: of every capture that follows a shift, the one whose span carries the most
    signal changes in the replay trace (`events`: sorted change times in seconds, one per
    changed signal); without `events`, the first such capture."""
    import bisect
    best, best_count = None, -1
    for previous, current in zip(intervals, intervals[1:]):
        if previous[2] != "shift" or current[2] != "capture":
            continue
        span = (max(intervals[0][0], current[0] - cycles * period_s),
                min(intervals[-1][1], current[1] + cycles * period_s))
        if events is None:
            return span
        count = bisect.bisect_right(events, span[1]) - bisect.bisect_left(events, span[0])
        if count > best_count:
            best, best_count = span, count
    return best


def change_times(vcd, scope):
    """Sorted times (seconds) of every signal change in the scope, one entry per change."""
    from ate_pattern_gen import vcd_changes, vcd_header

    tick = _tick_seconds(vcd, scope)
    _, names = vcd_header(Path(vcd), scope)
    ids = {tag for tag, _ in names.values()}
    return [time * tick for time, updates in vcd_changes(Path(vcd), ids) for _ in updates]


def mode_power(current_file, intervals, voltage):
    """Average and peak supply power per mode, from the per-instance OpenSTA window currents."""
    edges = {}
    for line in Path(current_file).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        _, begin, end, amps = line.split()
        begin, end, amps = float(begin), float(end), float(amps)
        edges[begin] = edges.get(begin, 0.0) + amps
        edges[end] = edges.get(end, 0.0) - amps
    times = sorted(edges)
    totals, current = [], 0.0
    for left, right in zip(times, times[1:]):
        current += edges[left]
        totals.append((left, right, current * voltage))
    out = {}
    for mode in ("shift", "capture"):
        spans = [(b, e) for b, e, m in intervals if m == mode]
        energy = duration = peak = 0.0
        for left, right, watts in totals:
            for begin, end in spans:
                overlap = min(right, end) - max(left, begin)
                if overlap > 0:
                    energy += watts * overlap
                    duration += overlap
                    peak = max(peak, watts)
        if duration > 0:
            out[mode] = {"average_w": energy / duration, "peak_window_w": peak, "seconds": duration}
    return out


def mode_at(intervals, time_s):
    return next((mode for begin, end, mode in intervals if begin <= time_s <= end), None)


def scan_mode_ir(project, directory, *, state, config, activity):
    """Solve test-mode dynamic IR on the replay trace and split its power by mode."""
    from librelane.config import Config
    from librelane.state import State
    from librelane.steps import StepError
    from librelane_plugins.librelane_plugin_vibeic.ir_drop import TransientIR
    from flow_ir_corners import chip_pad_locations

    from psm_activity_interval import rebase

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    enable = activity["scan_enable"]
    try:
        whole = mode_intervals(activity["vcd"], activity["scope"], enable["pin"], enable["shift_level"])
    except ValueError as exc:
        return {"status": "NOT_MEASURED", "detail": f"shift and capture time not separable: {exc}"}
    period_s = float(config.get("CLOCK_PERIOD") or 0) * 1e-9
    span = capture_span(whole, period_s, change_times(activity["vcd"], activity["scope"])) if period_s > 0 else None
    if span is None:
        return {"status": "NOT_MEASURED", "detail": "the replay has no capture after a shift, or no clock period"}
    tick = _tick_seconds(activity["vcd"], activity["scope"])
    begin, end = round(span[0] / tick), round(span[1] / tick)
    cut = directory / "scan_span.vcd"
    rebase(activity["vcd"], begin, end, cut)
    intervals = [(max(b, span[0]) - span[0], min(e, span[1]) - span[0], m) for b, e, m in whole
                 if e > span[0] and b < span[1]]
    activity = dict(activity, vcd=str(cut), analysis_interval={
        "kind": "scan_capture_span", "source_vcd": str(activity["vcd"]),
        "begin_s": span[0], "end_s": span[1], "cycles_each_side": SPAN_CYCLES,
        "rule": "the capture after a shift whose span has the most signal changes in the replay"})
    manifest = directory / "activity.json"
    manifest.write_text(json.dumps(activity, indent=2) + "\n")
    settings = dict(config, VIBEIC_ACTIVITY_MANIFEST=str(manifest), DEFAULT_CORNER=activity["corner"])

    class Pads(TransientIR):
        def run(self, state_in, **kwargs):
            locations = chip_pad_locations(self, state_in, Path(self.step_dir))
            libs = self.toolbox.filter_views(self.config, self.config["LIB"])
            voltage = self.toolbox.get_lib_voltage(str(libs[0]))
            grounds = self.config.get("GND_NETS") or []
            sources = dict(self.config.get("VSRC_LOC_FILES") or {})
            for index, (net, boxes) in enumerate(locations.items()):
                source = Path(self.step_dir) / f"pad_source_{index}.csv"
                source.write_text("".join(f"{x},{y},{size},{0 if net in grounds else voltage}\n"
                                          for x, y, size in boxes))
                sources[net] = str(source)
            self.config = self.config.copy(VSRC_LOC_FILES=sources)
            return super().run(state_in, **kwargs)

    solved = directory / "transient"
    try:
        native = state if isinstance(state, State) else State.load(dict(state), validate_path=False)
        output = Pads(Config(settings), native).start(step_dir=str(solved))
    except (StepError, KeyError, ValueError, OSError) as exc:  # StepError: a native tool error (StepException is one)
        return {"status": "NOT_MEASURED", "detail": f"Test-mode dynamic IR not measured: {exc}"}
    doc = json.loads((solved / "transient_ir.json").read_text())
    voltage = float(output.metrics["vibeic__ir_dynamic__pad_supply_v"])

    power = mode_power(solved / "instance-current.txt", intervals, voltage)
    report = (solved / "transient_ir.rpt").read_text()
    worst_net = doc.get("worst_net") or max(doc["per_net"], key=lambda n: doc["per_net"][n]["dynamic_drop_v"])
    block = report.split(f"=== VIBEIC_TRANSIENT_NET {worst_net}", 1)[-1]
    time = re.search(r"Worst\s+droop\s+time\s*:\s*([0-9.eE+-]+)\s*s", block)
    worst_time = float(time.group(1)) if time else None
    result = {"status": "MEASURED", "corner": activity["corner"], "power": power,
              "span": activity["analysis_interval"],
              "dynamic_ir": {net: row["dynamic_drop_v"] for net, row in doc["per_net"].items()},
              "worst_net": worst_net, "worst_drop_v": doc["worst_dynamic_drop_v"],
              "worst_time_s": worst_time,
              "worst_mode": mode_at(intervals, worst_time) if worst_time is not None else None,
              "vectorless_bound": doc.get("vectorless_bound"), "supply_v": voltage}
    (directory / "scan_mode_ir.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
    return result
