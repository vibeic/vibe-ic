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
    rising clock edge: {"port", "edge", "max_ns" and/or "min_ns", "sources"}, and
    "looser_than_generic_delay" for each check the window relaxes from `generic_ns`.

    Read only as a whole sentence, "reset release is [stable] at least <time> before and after (or
    before, or after) a rising clock edge", about the one input the documents call the asynchronous
    reset with its active level, and the one clock. "Reset" and "clock" without a name bind only in a
    paragraph that names that reset input and no other reset or clock. Otherwise {"not_written":
    reason}; the SDC then keeps its generic delay.
    """
    from scan_reset_test import _NEGATIVE, _NUMBER, _TEST, _documents, _ns, _quote, _units

    names = [name for name in inputs if name not in clocks]
    units, heading, lead = [], "", ""
    for document, text in _documents(project):
        heading = lead = ""
        for block in re.split(r"\n\s*\n|\n(?=\s*[|#*-])", text):
            block = block.strip()
            if block.startswith("#"):
                heading, lead = block, ""
            elif not re.match(r"[|*-]", block):
                lead = block if block.endswith(":") else ""
            units.extend((document, unit, block, heading + " " + lead) for unit in _units(block))
    levels: dict = {}
    for _, unit, _, _ in units:
        level = re.search(r"\bactive[- ](low|high)\b", unit, re.I)
        if not level or not re.search(r"\basynchronous\b|非同步", unit, re.I) or not re.search(r"\breset\b", unit, re.I):
            continue
        # A port-table row describes its first cell; prose must name one input only.
        text = unit.strip().strip("|").split("|")[0] if unit.lstrip().startswith("|") else unit
        named = [name for name in names if _port_named(name, text)]
        if len(named) == 1:
            levels.setdefault(named[0], set()).add(level[1].lower())
    # The document may write a port name in another case; two inputs that differ only in case stay unread.
    spelled = {name.lower(): name for name in levels
               if sum(other.lower() == name.lower() for other in inputs) == 1}
    reset = "|".join([r"reset", *(re.escape(name) for name in spelled)])
    clock = "|".join([r"(?:(?:system|functional|main)\s+)?(?:clock|clk)", *map(re.escape, clocks)])
    # The whole sentence: a lead-in, a qualifier ("software reset") or a trailing "of ..." is not read.
    pattern = re.compile(
        rf"\s*(?:[-*]\s+)?(?:the\s+)?(?:active[- ](?:low|high)\s+)?(?:asynchronous\s+)?`?(?P<reset>{reset})`?\s+"
        r"(?:release|de-?assertion|(?:is|must\s+be|shall\s+be)\s+(?:released|de-?asserted))\s+"
        rf"(?:(?:is|must\s+be|shall\s+be)\s+)?(?:stable\s+)?(?:for\s+)?at\s+least\s+(?P<time>{_NUMBER})\s*"
        r"(?P<unit>ps|ns|us|µs)\s+(?P<side>before\s+and\s+after|before|after)\s+(?:(?:a|the|any|each|every)\s+)?"
        rf"(?:next\s+)?rising\s+(?:`?(?P<clock>{clock})`?\s+edges?|edges?\s+of\s+(?:the\s+)?`?(?P<clock2>{clock})`?)"
        r"\s*[.;]?\s*", re.I)
    found = [(match, _quote(name, unit), block) for name, unit, block, context in units
             if not re.search(_TEST, unit + " " + context, re.I)
             and not re.search(_NEGATIVE + r"|\b(?:not|no|need\s+not)\b", context, re.I)
             for match in [pattern.fullmatch(unit)] if match]
    if not found:
        return {"not_written": "no input document sentence the program reads states when the reset may be released "
                               "relative to the clock edge; recovery and removal are checked at the generic input delay"}
    sources = sorted({quote for _, quote, _ in found})

    def refuse(reason):
        return {"not_written": reason, "sources": sources}
    ports = {spelled[m["reset"].lower()] for m, _, _ in found if m["reset"].lower() in spelled} or set(levels)
    if len(ports) != 1 or len(levels[next(iter(ports))]) != 1:
        return refuse(f"the documents do not give one asynchronous reset input and its active level ({sorted(ports)})")
    if len(clocks) != 1:
        return refuse(f"the release time is not bound to one of the clocks {list(clocks)}")
    port = ports.pop()
    for match, _, block in found:
        if match["reset"].lower() not in spelled and (not _port_named(port, block) or _other_named("reset", block)):
            return refuse(f"\"reset\" is not stated to be {port}: its paragraph does not name that input, or names another reset")
        word = (match["clock"] or match["clock2"]).lower()
        if word in ("clock", "clk") and word != clocks[0].lower() and (
                _other_named("clock", block) or any(re.search(r"clk|clock|sck", name, re.I) for name in names)):
            return refuse(f"\"clock\" is not stated to be {clocks[0]}: the paragraph or the ports name another clock")
    times = [(m["side"].lower(), _ns(m["time"], m["unit"], None)) for m, _, _ in found]
    before = max((value for side, value in times if side.startswith("before")), default=None)
    after = max((value for side, value in times if side.endswith("after")), default=None)
    if (before or 0) + (after or 0) >= period_ns:
        return refuse(f"the stated release times leave no window in the {period_ns:g} ns clock period")
    latest = generic_ns if before is None else period_ns - before
    earliest = generic_ns if after is None else after
    if earliest > latest:
        return refuse(f"only one side of the window is stated and the generic {generic_ns:g} ns input delay lies outside it")
    looser = {check: f"{side} input delay {generic_ns:g} ns -> {value:g} ns" for check, side, value, relaxed in
              (("recovery", "max", latest, latest < generic_ns), ("removal", "min", earliest, earliest > generic_ns))
              if relaxed}
    return {"port": port, "edge": "rise" if levels[port] == {"low"} else "fall",
            **({} if before is None else {"max_ns": latest}), **({} if after is None else {"min_ns": earliest}),
            **({"looser_than_generic_delay": looser} if looser else {}), "sources": sources}


def _port_named(name: str, text: str) -> bool:
    return bool(re.search(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])", text))


def _other_named(noun: str, text: str) -> bool:
    """A "<qualifier> reset" or "<qualifier> clock" in the text that may be another one than the chip's."""
    plain = {"a", "an", "the", "this", "that", "each", "every", "any", "one", "next", "and", "or", "of", "on", "to", "at",
             "in", "by", "from", "with", "for", "is", "if", "rising", "falling", "system", "functional", "main",
             "asynchronous", "active-low", "active-high", "assert", "asserted", "release", "during", "after", "before",
             "until", "while", "when", "hold"}
    return any(word.lower() not in plain for word in re.findall(rf"([\w$-]+)[`\s]+{noun}\b", text, re.I))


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
