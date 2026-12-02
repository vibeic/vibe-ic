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
    _, libs, _, _ = toolbox.get_timing_files_categorized(config, corner)
    if not libs:
        raise ValueError(f"No timing libraries for input drivers at {corner}")
    pad_libs = {str(path) for paths in (config.get("PAD_LIBS") or {}).values() for path in paths}
    resolved = directory / "input_driver_resolved.sdc"
    script = directory / "input_drivers.tcl"
    lines = [f"read_liberty {_tcl_word(path)}" for path in libs]
    lines.extend((
        f"read_verilog {_tcl_word(netlist)}",
        f"if {{![link_design {_tcl_word(config['DESIGN_NAME'])}]}} {{exit 1}}",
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
    ))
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
    drivers = resolved_sdc_drivers(resolved.read_text())
    clock_ports = config.get("CLOCK_PORT") or []
    if isinstance(clock_ports, str):
        clock_ports = [clock_ports]
    additions = []
    for port in re.findall(r"^INPUT_DRIVER_PORT (.+)$", process.stdout, re.M):
        entry = drivers.get(_plain(port), {})
        if entry.get("cell") or any(value != 0 for value in entry.get("ohm", {}).values()):
            continue
        # Preserve the native unresolved noise case if a driver alone would
        # leave this port without the timing OpenSTA expects.
        if _plain(port) in missing_timing:
            continue
        setting = config.get("SYNTH_DRIVING_CELL")
        if port in clock_ports:
            setting = config.get("SYNTH_CLK_DRIVING_CELL") or setting
        if not setting:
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
