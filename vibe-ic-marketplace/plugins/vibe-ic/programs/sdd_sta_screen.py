"""Measure data-site slack on the tester's capture and shift timing with OpenSTA."""

from collections import defaultdict
import math
from pathlib import Path
import re
import subprocess

from native_stil_readback import _name
from serial_scan_stil import _cycle_events
from sdf_gate_sim import fill_sdf_triples

_RESERVE_NS = 0.5
_NUMBER = r"\s*(?:-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)?\s*"
_TRIPLES = re.compile(rf"\(({_NUMBER}):({_NUMBER}):({_NUMBER})\)")

_PATHS = """foreach site $sites {
    set pin [get_ports -quiet [list $site]]
    if {[llength $pin] != 1} {
        set pin [get_pins -quiet [list $site]]
    }
    set slack UNRESOLVED
    if {[llength $pin] == 1} {
        set slack NO_PATH
        set paths [find_timing_paths -through $pin -path_delay max -group_path_count 1 -sort_by_slack]
        if {[llength $paths]} {
            set slack [format %.9f [get_property [lindex $paths 0] slack]]
        }
    }
    puts $out "$site\t$slack"
}
close $out
"""


def _quoted(value):
    word = str(value)
    if any(character in word for character in "{}\\\r\n"):
        raise ValueError(f"Cannot use {word!r} as a Tcl name")
    return "{" + word + "}"


def _tester_constraints(native, scan, reset):
    controls, shift = scan["controls"], scan["shift_value"]
    clock, enable = controls["clock"], controls["scan_enable"]
    roles = {_name(signal["name"]): signal["role"] for signal in native["signals"]}
    intervals, edges, levels = defaultdict(set), defaultdict(set), {}
    inputs = defaultdict(lambda: defaultdict(set))
    outputs = defaultdict(lambda: defaultdict(set))
    last_mode, last_edge, last_fall = None, None, None
    reset_levels = set()
    for _, _, events, duplicates, _ in _cycle_events(native, roles):
        if duplicates:
            raise ValueError("Duplicate tester events")
        for time_ns, name, event, _ in events:
            time_ps = time_ns * 1000
            if roles[name] == "In" and event in ("D", "U"):
                if name == clock and event == "U":
                    mode = "shift" if levels[enable] == ("D", "U")[shift] else "capture"
                    if mode == last_mode:
                        intervals[mode].add(time_ps - last_edge)
                    last_mode, last_edge, last_fall = mode, time_ps, None
                elif name == clock and last_edge is not None and last_fall is None and time_ps > last_edge:
                    last_fall = time_ps - last_edge
                    edges[last_mode].add(last_fall)
                elif name == reset:
                    reset_levels.add(event)
                elif last_mode is not None and name not in (clock, enable):
                    inputs[last_mode][name].add(time_ps - last_edge)
                levels[name] = event
            elif last_mode is not None and roles[name] == "Out" and event in ("L", "H"):
                outputs[last_mode][name].add(time_ps - last_edge)

    constraints = {}
    for mode in ("capture", "shift"):
        if len(intervals[mode]) != 1 or len(edges[mode]) != 1:
            raise ValueError(f"Nonuniform tester clock in {mode}")
        period, falling = next(iter(intervals[mode])), next(iter(edges[mode]))
        if not 0 < falling < period or not outputs[mode]:
            raise ValueError(f"Incomplete tester clock or observations in {mode}")
        port = lambda name: f"[get_ports [list {_quoted(name)}]]"
        lines = [
            f"create_clock -name tester -period {period / 1000} -waveform {{0 {falling / 1000}}} {port(clock)}",
            "set_propagated_clock [get_clocks tester]",
            f"set_case_analysis {shift if mode == 'shift' else 1 - shift} {port(enable)}",
        ]
        if len(reset_levels) != 1:
            raise ValueError("The tester reset is not fixed")
        lines.append(f"set_case_analysis {int(reset_levels == {'U'})} {port(reset)}")
        for name, offsets in inputs[mode].items():
            latest = max(offset % period for offset in offsets)
            lines.append(f"set_input_delay -clock tester -max {latest / 1000} {port(name)}")
        for name, offsets in outputs[mode].items():
            earliest = min(offset % period for offset in offsets)
            lines.append(f"set_output_delay -clock tester -max {(period - earliest) / 1000} {port(name)}")
        constraints[mode] = lines
    return constraints


def screened_faults(directory, netlist, top, libraries, native, sites, classes, unmodeled,
                    sdf, delay_ps, scan, reset):
    """Return original fault IDs whose reported setup slack clears both tester modes."""
    directory = Path(directory)
    data = [site for site in sites if classes[site]["class"] == "data" and site not in unmodeled]
    if not data:
        return []
    if sdf["mtm"] != "TYPICAL":
        raise ValueError("The tester STA projection is qualified for TYPICAL")
    constraints = _tester_constraints(native, scan, reset)
    source = fill_sdf_triples(Path(sdf["path"]).read_text(), sdf["mtm"])

    def typical(match):
        value = match[2].strip()
        return f"({value}:{value}:{value})" if value else match[0]

    projection = directory / "sta-typical.sdf"
    projection.write_text(_TRIPLES.sub(typical, source))
    pins = {site: site.replace(".", "/", 1) for site in data}
    slacks = {}
    for mode, commands in constraints.items():
        script = directory / f"sta-{mode}.tcl"
        result = directory / f"sta-{mode}.tsv"
        result.unlink(missing_ok=True)
        script.write_text("\n".join([
            *(f"read_liberty {_quoted(path)}" for path in libraries),
            "set_cmd_units -time ns",
            f"read_verilog {_quoted(netlist)}",
            f"link_design {_quoted(top)}",
            f"read_sdf {_quoted(projection)}",
            *commands,
            "report_annotated_delay -cell -net",
            "check_setup -verbose",
            "report_checks -path_delay max -format full_clock_expanded",
            "set sites [list " + " ".join(map(_quoted, pins.values())) + "]",
            f"set out [open {_quoted(result)} w]",
            _PATHS,
        ]))
        with (directory / f"sta-{mode}.log").open("w+") as log:
            subprocess.run(["sta", "-no_init", "-exit", str(script)], stdout=log,
                           stderr=subprocess.STDOUT, check=True)
            log.seek(0)
            transcript = log.read()
        if re.search(r"^Error:|unconstrained endpoint|missing set_input_delay", transcript, re.M | re.I):
            raise ValueError(f"Incomplete OpenSTA {mode} constraints or annotation")
        by_pin = dict(line.split("\t") for line in result.read_text().splitlines())
        slacks[mode] = {site: by_pin[pin] for site, pin in pins.items()}

    screened = []
    for index, site in enumerate(sites):
        if site not in pins:
            continue
        through = [mode[site] for mode in slacks.values()]
        if "UNRESOLVED" in through:
            continue
        slack = [float(value) for value in through if value != "NO_PATH"]
        if slack and all(math.isfinite(value) and value > delay_ps / 1000 + _RESERVE_NS for value in slack):
            screened.extend((2 * index, 2 * index + 1))
    return screened
