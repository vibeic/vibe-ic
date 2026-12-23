#!/usr/bin/env python3
"""Native SDC input drive and design-declared input transitions."""

from __future__ import annotations
import math
import re
import sys
from pathlib import Path
from typing import Optional, Tuple

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import _path_layout as _pl

_DESIGN_TIER = "design doc "


def _design_input_transition(project: Path) -> Optional[Tuple[str, str]]:
    """A design-declared off-chip input transition (ns): a strict L9 key/value
    row `set_input_transition | <ns>`, the same grammar as every R8 key."""
    for root in (project / "input" / "docs", _pl.generated_docs_dir(project)):
        if not root.is_dir():
            continue
        for path in sorted(root.glob("L9*")):
            try:
                lines = path.read_text(errors="replace").splitlines()
            except OSError:
                continue
            for lineno, line in enumerate(lines, 1):
                m = re.match(r"\s*\|\s*`?set_input_transition`?\s*\|"
                             r"\s*\*{0,2}\s*([^|]+?)\s*\*{0,2}\s*\|", line)
                if not m:
                    continue
                try:
                    number = float(m.group(1).strip().strip("*` "))
                except ValueError:
                    continue
                if math.isfinite(number) and number > 0:
                    return f"{number:g}", f"{_DESIGN_TIER}{path}:{lineno}"
    return None


def reset_release_window(project: Path, inputs, clocks, period_ns: float, generic_ns: float) -> dict:
    """When the documents let an asynchronous reset be released, as input delays after the
    rising clock edge: {"port", "edge", "max_ns" and/or "min_ns", "sources"}.

    Read as a whole sentence: "reset release is [stable] at least <time> before and after (or before,
    or after) a rising clock edge", for the one input the documents call the asynchronous reset with
    its active level. The window only tightens: a max delay not above, or a min delay not below, the
    generic input delay `generic_ns` stays generic and is listed in "not_applied". With nothing to
    write, {"not_written": reason}.
    """
    from scan_reset_test import _NUMBER, _TEST, _documents, _ns, _quote, _units

    names = [name for name in inputs if name not in clocks]
    units = [(name, unit) for name, text in _documents(project) for unit in _units(text)]
    levels: dict = {}
    for _, unit in units:
        level = re.search(r"\bactive[- ](low|high)\b", unit, re.I)
        if not level or not re.search(r"\basynchronous\b|非同步", unit, re.I) or not re.search(r"\breset\b", unit, re.I):
            continue
        # A port-table row describes its first cell; prose must name one input only.
        text = unit.strip().strip("|").split("|")[0] if unit.lstrip().startswith("|") else unit
        named = [name for name in names if re.search(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])", text)]
        if len(named) == 1:
            levels.setdefault(named[0], set()).add(level[1].lower())
    spelled = {name.lower(): name for name in levels}
    clock = "|".join([r"(?:(?:system|functional|main)\s+)?(?:clock|clk)", *map(re.escape, clocks)])
    # The whole sentence: "software reset", "not required that ..." or "... of the flash clock" does not match.
    pattern = re.compile(
        rf"(?:[-*]\s+)?(?:the\s+)?`?({'|'.join(['reset', *map(re.escape, spelled)])})`?\s+"
        r"(?:release|de-?assertion|(?:is|must\s+be|shall\s+be)\s+(?:released|de-?asserted))\s+"
        rf"(?:(?:is|must\s+be|shall\s+be)\s+)?(?:stable\s+)?(?:for\s+)?at\s+least\s+{_NUMBER}\s*(ps|ns|us|µs)\s+"
        r"(before\s+and\s+after|before|after)\s+(?:(?:a|the|any|each|every)\s+)?(?:next\s+)?rising\s+"
        rf"`?(?:{clock})`?\s+edges?\s*[.;]?", re.I)
    found = [(match, _quote(name, unit)) for name, unit in units if not re.search(_TEST, unit, re.I)
             for match in [pattern.fullmatch(unit.strip())] if match]
    if not found:
        return {"not_written": "no input document sentence the program reads states when the reset may be released "
                               "relative to the clock edge; recovery and removal are checked at the generic input delay"}
    sources = sorted({quote for _, quote in found})
    ports = {spelled[match[1].lower()] for match, _ in found if match[1].lower() in spelled} or set(levels)
    if len(ports) != 1 or len(levels[next(iter(ports))]) != 1:
        return {"not_written": f"the documents do not give one asynchronous reset input and its active level "
                               f"({sorted(ports)})", "sources": sources}
    if len(clocks) != 1:
        return {"not_written": f"the release time is not bound to one of the clocks {list(clocks)}", "sources": sources}
    before = [_ns(m[2], m[3], None) for m, _ in found if m[4].lower().startswith("before")]
    after = [_ns(m[2], m[3], None) for m, _ in found if m[4].lower().endswith("after")]
    stated = {**({"max_ns": period_ns - max(before)} if before else {}), **({"min_ns": max(after)} if after else {})}
    tighter = {side: value for side, value in stated.items()
               if (value > generic_ns if side == "max_ns" else value < generic_ns)}
    kept = {side: value for side, value in stated.items() if side not in tighter}
    port = ports.pop()
    return {**({"port": port, "edge": "rise" if levels[port] == {"low"} else "fall", **tighter} if tighter else
               {"not_written": f"the stated window is not tighter than the generic {generic_ns:g} ns input delay"}),
            **({"not_applied": {**kept, "generic_ns": generic_ns}} if kept else {}), "sources": sources}


def _input_delay_coverage(text):
    """Read the edge/side and reference of each port delay from OpenSTA write_sdc."""
    from glitch_noise import _plain

    coverage = {}
    for line in text.splitlines():
        row = re.fullmatch(r"set_input_delay \S+(.*?) -add_delay (.*?)"
                           r"\[get_ports \{([^}]+)\}\]", line)
        if row is None:
            continue
        options, reference_pin, port = row.groups()
        # OpenSTA compresses equal values into one record. Expand its flags
        # before comparing coverage so different delay values don't matter.
        flags = re.search(r"( -rise| -fall)?( -min| -max)?$", options)
        edge, side = flags.groups()
        reference = (options[:flags.start()], reference_pin)
        slots = coverage.setdefault(_plain(port), set())
        slots.update((reference, e, m)
                     for e in ((edge,) if edge else (" -rise", " -fall"))
                     for m in ((side,) if side else (" -min", " -max")))
    return coverage


def _input_false_paths(text):
    """Read port-wide false paths from OpenSTA write_sdc, including port lists."""
    from glitch_noise import _plain

    port = r"\[get_ports \{[^}]+\}\]"
    paths = set()
    for line in re.sub(r"\\\n\s*", " ", text).splitlines():
        match = re.fullmatch(
            rf"set_false_path(?: -(setup|hold))? -(rise_|fall_)?from "
            rf"({port}|\[list {port}(?: {port})*\])(?: -comment \{{[^}}]*\}})?", line)
        if match is None:
            continue
        check, edge, ports = match.groups()
        edges = {"rise_": (" -rise",), "fall_": (" -fall",)}.get(edge, (" -rise", " -fall"))
        sides = {"setup": (" -max",), "hold": (" -min",)}.get(check, (" -min", " -max"))
        paths.update((_plain(name), e, side) for name in re.findall(r"\{([^}]+)\}", ports)
                     for e in edges for side in sides)
    return paths


def _declared_input_timing(sdc, config, directory, commands, link):
    """Resolve the configured PnR constraints on a fresh OpenSTA link."""
    from librelane.common import TclUtils
    from librelane.steps.tclstep import TclStep

    source = config.get("PNR_SDC_FILE") or config.get("FALLBACK_SDC")
    # LibreLane dir:: expansion can leave a single match in a list.
    if isinstance(source, list) and len(source) == 1:
        source = source[0]
    if not source or not Path(source).is_file() or Path(source).samefile(sdc):
        return ""
    script = directory / "declared_input_delays.tcl"
    resolved = directory / "declared_input_delays.sdc"
    quote = TclUtils.escape
    settings = [f"set ::env({key}) {quote(TclStep.value_to_tcl(value))}"
                for key, value in config.items() if value is not None and key.isidentifier()]
    script.write_text("\n".join([
        *link, *settings,
        f"if {{[catch {{read_sdc {quote(str(source))}}} message]}} {{puts stderr $message; exit 1}}",
        f"write_sdc -no_timestamp {quote(str(resolved))}",
        "exit",
    ]) + "\n")
    process = commands.run(["sta", "-no_init", "-no_splash", "-exit", script])
    if (process is None or process.returncode or not resolved.is_file()
            or re.search(r"^(?:Error(?: \d+)?|Warning (?:347|366)):",
                         f"{process.stdout}\n{process.stderr}", re.M)):
        return ""
    return resolved.read_text()


def glitch_input_driver(config, directory):
    """Resolve a holding cell without overriding a design's STA input transition."""
    from librelane.config import Config, universal_flow_config_variables

    def driver(settings, source):
        cell, _, pin = (settings.get("SYNTH_DRIVING_CELL") or "").partition("/")
        pin = pin or settings.get("SYNTH_DRIVING_CELL_PIN")
        if cell and (pin or source == "design_config"):
            return {"cell": cell, "pin": pin, "source": source}

    configured = driver(config, "design_config")
    if not all(config.get(k) for k in ("PDK_ROOT", "PDK", "STD_CELL_LIBRARY")):
        return configured
    # The native flow can already have merged the SCL default into the State.
    # A project override remains explicit even when equal to that default.
    if configured and config.get("DESIGN_DIR"):
        from flow_config import _load
        if _load(Path(config["DESIGN_DIR"]) / "work/flow/native_overrides.json").get("SYNTH_DRIVING_CELL"):
            return configured
    try:
        pdk, _ = Config.load({"DESIGN_NAME": config["DESIGN_NAME"]}, universal_flow_config_variables,
                             design_dir=str(directory), pdk_root=str(config["PDK_ROOT"]),
                             pdk=config["PDK"], scl=config["STD_CELL_LIBRARY"])
    except (OSError, ValueError, KeyError):
        return configured
    default = driver(pdk, "librelane_pdk_default")
    if configured and (not default or any(configured[k] != default[k] for k in ("cell", "pin"))):
        return configured
    return default


def complete_input_drivers(state, config, toolbox, directory, commands):
    """Supply LibreLane's port drivers to the shared post-route SI SDC."""
    from librelane.state import DesignFormat
    from flow_chip_inputs import _tcl_word
    from glitch_noise import _plain, resolved_sdc_drivers
    from librelane_prelayout import check_setup_sections

    sdc = state.get(DesignFormat.SDC)
    netlist = state.get(DesignFormat.NETLIST)
    if not sdc or not netlist or not Path(sdc).is_file() or not Path(netlist).is_file():
        raise ValueError("Signal integrity needs a routed netlist and its SDC to resolve input driving cells")
    original = Path(sdc).read_text()
    if not original.strip():
        raise ValueError("The routed SDC is empty")
    corner = config["DEFAULT_CORNER"]
    if config.get("MACROS"):
        # Saved State configs bypass Step initialization. Restore LibreLane's typed macro views.
        from librelane.common import GenericDict
        from librelane.config import universal_flow_config_variables

        variable = next(v for v in universal_flow_config_variables if v.name == "MACROS")
        _, macros = variable.compile(GenericDict(config), [])
        config = {**config, "MACROS": macros}
    _, libs, _, _ = toolbox.get_timing_files_categorized(config, corner)
    if not libs:
        raise ValueError(f"No timing libraries for input drivers at {corner}")
    pad_libs = {str(path) for paths in (config.get("PAD_LIBS") or {}).values() for path in paths}
    resolved = directory / "input_driver_resolved.sdc"
    script = directory / "input_drivers.tcl"
    link = [*(f"read_liberty {_tcl_word(path)}" for path in libs),
            f"read_verilog {_tcl_word(netlist)}",
            f"if {{![link_design {_tcl_word(config['DESIGN_NAME'])}]}} {{exit 1}}"]
    lines = [
        *link,
        f"if {{[catch {{read_sdc {_tcl_word(sdc)}}} message]}} {{puts stderr $message; exit 1}}",
        f"set pad_libs [list {' '.join(_tcl_word(path) for path in sorted(pad_libs))}]",
        "foreach port [all_inputs] {",
        "  set direct 0",
        "  set padded 0",
        "  set net [[[sta::get_port_pin $port] term] net]",
        "  if {$net ne \"NULL\" && $net ne \"\"} {",
        "    foreach pin [get_pins -of_objects $net] {",
        "      if {[$pin is_top_level_port] || [get_property $pin direction] ni {input bidirect}} {continue}",
        "      set lib_pin [$pin liberty_port]",
        '      if {$lib_pin ne "NULL" && $lib_pin ne "" && '
        '[get_property [get_property [get_property $lib_pin lib_cell] library] filename] in $pad_libs} {',
        "        set padded 1",
        "      } else {set direct 1}",
        "    }",
        "  }",
        '  if {!$padded || $direct} {puts "INPUT_DRIVER_PORT [get_full_name $port]"}',
        "}",
        'puts "check_setup -no_input_delay -verbose"',
        "check_setup -no_input_delay -verbose",
        f"write_sdc -no_timestamp {_tcl_word(resolved)}",
        'puts "INPUT_DRIVER_PORTS_COMPLETE"',
        "exit",
    ]
    script.write_text("\n".join(lines) + "\n")
    process = commands.run(["sta", "-no_init", "-no_splash", "-exit", script])
    diagnostics = f"{process.stdout}\n{process.stderr}" if process is not None else ""
    if (process is None or process.returncode or not resolved.is_file()
            or "INPUT_DRIVER_PORTS_COMPLETE" not in process.stdout.splitlines()
            or re.search(r"^Error(?: \d+)?:", diagnostics, re.M)):
        raise ValueError("OpenSTA could not resolve the routed SDC input drivers")
    if re.search(r"^Warning 347: .*current_design for other than top cell", diagnostics, re.M):
        raise ValueError("OpenSTA reported that the routed SDC names a different top design")
    if re.search(r"^Warning 366: .*port '.*' not found\.$", diagnostics, re.M):
        # Keep the original SDC available for native timing and noise results.
        return sdc
    sections = check_setup_sections(process.stdout)
    if sections is None or any(count != len(names) for _, count, names in sections):
        return sdc
    missing_timing = {_plain(name) for kind, _, names in sections
                      if kind == "no_input_delay" for name in names}
    applied = resolved.read_text()
    drivers = resolved_sdc_drivers(applied)
    # OpenSTA writes both constraints back, but a cell overrides the specified
    # port slew. A port-wide default would also replace a single edge or side.
    specified_slew = {_plain(name) for name in re.findall(
        r"^set_input_transition .*?\[get_ports \{([^}]+)\}\]", applied, re.M)}
    applied_delays = _input_delay_coverage(applied)
    declared_delays = None
    retained_exceptions = set()
    clock_ports = config.get("CLOCK_PORT") or []
    if isinstance(clock_ports, str):
        clock_ports = [clock_ports]
    additions = []
    for port in re.findall(r"^INPUT_DRIVER_PORT (.+)$", process.stdout, re.M):
        name = _plain(port)
        entry = drivers.get(name, {})
        if name in specified_slew or entry.get("cell") or any(value != 0 for value in entry.get("ohm", {}).values()):
            continue
        # Preserve the native unresolved noise case if a driver alone would
        # leave this port without the timing OpenSTA expects.
        if name in missing_timing:
            continue
        setting = config.get("SYNTH_DRIVING_CELL")
        if port in clock_ports:
            setting = config.get("SYNTH_CLK_DRIVING_CELL") or setting
        if not setting:
            continue
        if declared_delays is None:
            try:
                declared = _declared_input_timing(sdc, config, directory, commands, link)
            except OSError:
                declared = ""
            declared_delays = _input_delay_coverage(declared)
            retained_exceptions = _input_false_paths(declared) & _input_false_paths(applied)
        required = declared_delays.get(name)
        actual = applied_delays.get(name, set())
        if required:
            if not required <= actual:
                continue
            # Include edges with no delay at all. A missing slot needs a
            # port-wide exception in both OpenSTA readbacks.
            references = {reference for reference, _, _ in required}
            missing = {(reference, edge, side) for reference in references
                       for edge in (" -rise", " -fall") for side in (" -min", " -max")} - required
            if any((name, edge, side) not in retained_exceptions for _, edge, side in missing):
                continue
        elif port not in clock_ports or actual:
            continue
        cell, _, pin = str(setting).partition("/")
        output = f" -pin {_tcl_word(pin)}" if pin else ""
        additions.append(f"set_driving_cell -lib_cell {_tcl_word(cell)}{output} [get_ports {{{port}}}]")
    if not additions:
        return sdc
    completed = directory / "signal_integrity.sdc"
    completed.write_text(original + "\n# LibreLane default driving cells\n"
                         + "\n".join(additions) + "\n")
    return str(completed)
