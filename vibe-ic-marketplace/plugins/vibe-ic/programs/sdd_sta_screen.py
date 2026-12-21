"""Measure small-delay fault-site slack on the tester's own timing with OpenSTA.

Timing modes, all from the tester program: capture and shift (scan enable held at each level by
case analysis) and, for scan-enable network sites, scan_enable (no case analysis on scan enable,
which arrives at its tester input delay). A delay smaller than every slack through a site cannot
change any captured value (Majhi and Agrawal: a defect is detectable only above Tc - Tpath)."""

from collections import defaultdict
import math
from pathlib import Path
import re
import subprocess

from native_stil_readback import _name
from serial_scan_stil import _cycle_events
from sdf_gate_sim import fill_sdf_triples

# Empirical screening reserve, not a tester limit. On the same nominal SDF shift path,
# the last 1 ps step before each hard mismatch gave X only. Use the larger absolute
# difference, rounded out to the simulator grid, for both polarities. Never credit
# a possible detection as a hard one. See the paired sweep in the change record.
_OBSERVED_SHIFT_PS = ((32725.002, 33313), (32707.008, 33399))
_RESERVE_NS = max(math.ceil(abs(hard - slack)) for slack, hard in _OBSERVED_SHIFT_PS) / 1000
_RESERVE_BASIS = ("Observed shift-path calibration only (nominal SDF, 1 ps resolution). "
                  "Maximum absolute OpenSTA slack vs Icarus hard mismatch, rounded up to ps. "
                  f"Pairs (slack ps, hard mismatch ps) in rise, fall order: {_OBSERVED_SHIFT_PS}. "
                  "No tester guarantee for other paths, modes or corners.")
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
    reset_levels, enable_changes, rises = set(), [], []
    changes, last_input = set(), {}
    for _, _, events, duplicates, _ in _cycle_events(native, roles):
        if duplicates:
            raise ValueError("Duplicate tester events")
        for time_ns, name, event, _ in events:
            time_ps = time_ns * 1000
            if roles[name] == "In" and event in ("D", "U"):
                if name == clock and event == "U":
                    rises.append(time_ps)
                    mode = "shift" if levels[enable] == ("D", "U")[shift] else "capture"
                    if mode == last_mode:
                        intervals[mode].add(time_ps - last_edge)
                    elif last_edge is not None:
                        # The launch and receive modes both have to fit the boundary interval.
                        changes.add(time_ps - last_edge)
                    for pin, driven in last_input.items():
                        inputs[mode][pin].add(time_ps - driven)
                    last_input.clear()
                    last_mode, last_edge, last_fall = mode, time_ps, None
                elif name == clock and last_edge is not None and last_fall is None and time_ps > last_edge:
                    last_fall = time_ps - last_edge
                    edges[last_mode].add(last_fall)
                elif name == reset:
                    reset_levels.add(event)
                elif name == enable and levels.get(enable) not in (None, event):
                    enable_changes.append(time_ps)
                elif name not in (clock, enable):
                    last_input[name] = time_ps
                levels[name] = event
            elif last_mode is not None and roles[name] == "Out" and event in ("L", "H"):
                outputs[last_mode][name].add(time_ps - last_edge)

    constraints = {}
    for mode in ("capture", "shift"):
        if len(intervals[mode]) != 1 or len(edges[mode]) != 1:
            raise ValueError(f"Nonuniform tester clock in {mode}")
        period, falling = min(intervals[mode] | changes), next(iter(edges[mode]))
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
        for name, windows in inputs[mode].items():
            latest = max(0, period - min(windows))
            lines.append(f"set_input_delay -clock tester -max {latest / 1000} {port(name)}")
        for name, offsets in outputs[mode].items():
            earliest = min(offset % period for offset in offsets)
            lines.append(f"set_output_delay -clock tester -max {(period - earliest) / 1000} {port(name)}")
        constraints[mode] = lines
    # Scan enable as a timed input: its tightest window from a change to the next clock edge,
    # on the capture clock, with the capture mode's other inputs and outputs.
    windows = [next(edge for edge in rises if edge > change) - change
               for change in enable_changes if rises and rises[-1] > change]
    if windows:
        period = min(intervals["capture"] | changes)
        enable_port = f"[get_ports [list {_quoted(enable)}]]"
        constraints["scan_enable"] = [
            f"set_input_delay -clock tester -max {max(0, period - min(windows)) / 1000} {enable_port}"
            if line.startswith("set_case_analysis") and line.endswith(enable_port) else line
            for line in constraints["capture"]]
    return constraints


# The timing modes that time each fault class. Clock-network sites are never screened: a late
# clock edge breaks hold as well as setup checks. Nor is a site that reaches an asynchronous set
# or reset pin: its recovery timing is not a setup path (a held one is not excited at all).
MODES = {"data": ("capture", "shift"), "scan_path": ("capture", "shift"),
         "control": ("capture", "shift", "scan_enable")}
_ASYNCHRONOUS = "reaches an asynchronous set or reset pin"


def _modes(item):
    return () if item["reason"] == _ASYNCHRONOUS else MODES.get(item["class"], ())


def _incomplete(transcript, constant):
    """Whether OpenSTA reports an error, a missing input delay, or an unconstrained endpoint that is
    not driven by constants alone (such an output, e.g. a tied-off pad, lies on no site's path)."""
    if re.search(r"^Error:|missing set_input_delay", transcript, re.M | re.I):
        return True
    for block in re.finditer(r"^Warning: There (?:is|are) \d+ unconstrained endpoints?\.\n((?:[ \t]+\S.*\n?)*)",
                             transcript, re.M):
        if not block[1].split() or set(block[1].split()) - set(constant):
            return True
    return bool(re.search(r"unconstrained endpoint", re.sub(
        r"^Warning: There (?:is|are) \d+ unconstrained endpoints?\.$", "", transcript, flags=re.M), re.I))


def screened_faults(directory, netlist, top, libraries, native, sites, classes, excluded,
                    sdf, delay_ps, scan, reset, *, constant=()):
    """(original fault IDs, {site: {mode: slack ns}}) of the sites whose worst setup slack in
    every timing mode of their class that times them exceeds the delay plus the reserve. A site a
    mode cannot resolve, or that no mode times, is left to simulation; `excluded` sites are too.
    `constant`: ports driven by constants alone, which OpenSTA may list as unconstrained endpoints."""
    directory = Path(directory)
    candidates = [site for site in sites if _modes(classes[site]) and site not in excluded]
    if not candidates:
        return [], {}
    if sdf["mtm"] != "TYPICAL":
        raise ValueError("The tester STA projection is qualified for TYPICAL")
    constraints = _tester_constraints(native, scan, reset)
    source = fill_sdf_triples(Path(sdf["path"]).read_text(), sdf["mtm"])

    def typical(match):
        value = match[2].strip()
        return f"({value}:{value}:{value})" if value else match[0]

    projection = directory / "sta-typical.sdf"
    projection.write_text(_TRIPLES.sub(typical, source))
    pins = {site: site.replace(".", "/", 1) for site in candidates}
    slacks = {}
    for mode, commands in constraints.items():
        timed = {site: pin for site, pin in pins.items() if mode in _modes(classes[site])}
        if not timed:
            continue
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
            "set sites [list " + " ".join(map(_quoted, timed.values())) + "]",
            f"set out [open {_quoted(result)} w]",
            _PATHS,
        ]))
        with (directory / f"sta-{mode}.log").open("w+") as log:
            subprocess.run(["sta", "-no_init", "-exit", str(script)], stdout=log,
                           stderr=subprocess.STDOUT, check=True)
            log.seek(0)
            transcript = log.read()
        if _incomplete(transcript, constant):
            raise ValueError(f"Incomplete OpenSTA {mode} constraints or annotation")
        by_pin = dict(line.split("\t") for line in result.read_text().splitlines())
        slacks[mode] = {site: by_pin[pin] for site, pin in timed.items()}

    screened, measured = [], {}
    for index, site in enumerate(sites):
        if site not in pins:
            continue
        # An empty through-query does not prove that a path is impossible.
        through = {mode: slacks.get(mode, {}).get(site) for mode in _modes(classes[site])}
        if any(value in (None, "UNRESOLVED", "NO_PATH") for value in through.values()):
            continue
        slack = {mode: float(value) for mode, value in through.items()}
        if slack and all(math.isfinite(value) and value > delay_ps / 1000 + _RESERVE_NS for value in slack.values()):
            screened.extend((2 * index, 2 * index + 1))
            measured[site] = slack
    return screened, measured
