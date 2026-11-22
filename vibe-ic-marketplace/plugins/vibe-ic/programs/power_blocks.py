"""Per-block power table from OpenSTA's own per-instance power.

The power step already writes OpenSTA's `report_power -instances ... -format json`.
This module adds the netlist facts needed to say where that power goes, and groups
it into blocks:

  clock network     buffers, inverters and clock gates found by walking back from
                    every register clock pin through buffer/inverter/clock-gate cells
  macros and pads   instances OpenSTA reports as macros (sky130/gf180/IHP I/O pads)
  register <name>   register cells, grouped by the bus name of their first output net
                    (bit indices removed)
  combinational     everything else

The numbers are OpenSTA's; the grouping only sums them. Report only, never a verdict.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

TABLE_JSON = "power-blocks.json"
TABLE_MD = "power-blocks.md"


def tcl(instances_tsv) -> list[str]:
    """OpenSTA Tcl that writes one line per leaf instance: name, cell, kind, first output net."""
    out = str(instances_tsv).replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return [
        # Own catch: a failure here must never touch the power row's verdict.
        "if {[catch {",
        "set vibeic_registers {}",
        "foreach inst [all_registers -cells] {dict set vibeic_registers [get_full_name $inst] 1}",
        "set vibeic_clock {}",
        'set vibeic_frontier [get_nets -quiet -of_objects [get_pins -quiet -hierarchical -filter "is_register_clock==1"]]',
        "while {[llength $vibeic_frontier]} {",
        "  set vibeic_next {}",
        "  foreach net $vibeic_frontier {",
        '    foreach driver [get_pins -quiet -of_objects $net -filter "direction==output"] {',
        "      set inst [get_cells -of_objects $driver]",
        "      set name [get_full_name $inst]",
        "      if {[dict exists $vibeic_clock $name]} {continue}",
        "      if {![get_property $inst is_buffer] && ![get_property $inst is_inverter] && ![get_property $inst is_clock_gate]} {continue}",
        "      dict set vibeic_clock $name 1",
        '      foreach pin [get_pins -quiet -of_objects $inst -filter "direction==input"] {',
        "        lappend vibeic_next {*}[get_nets -quiet -of_objects $pin]",
        "      }",
        "    }",
        "  }",
        "  set vibeic_frontier $vibeic_next",
        "}",
        "set vibeic_blocks [open {" + out + "} w]",
        "foreach inst [sta::network_leaf_instances] {",
        "  set name [get_full_name $inst]",
        "  if {[dict exists $vibeic_clock $name]} {set kind clock} elseif {[get_property $inst is_macro]} {set kind macro} "
        "elseif {[dict exists $vibeic_registers $name]} {set kind register} else {set kind other}",
        "  set net {}",
        '  foreach pin [get_pins -quiet -of_objects $inst -filter "direction==output"] {',
        "    set found [get_nets -quiet -of_objects $pin]",
        "    if {[llength $found]} {set net [get_full_name $found]; break}",
        "  }",
        '  puts $vibeic_blocks "$name\\t[get_property $inst ref_name]\\t$kind\\t$net"',
        "}",
        "close $vibeic_blocks",
        "} vibeic_blocks_error]} {puts \"POWER_BLOCKS_NOT_WRITTEN: $vibeic_blocks_error\"}",
    ]


def _register_name(net: str) -> str:
    return re.sub(r"\s*(\[\d+\])+(?=[./]|$)", "", net.strip()).strip() or net


def table(instance_json, instances_tsv) -> dict:
    """{blocks: [{block, cells, total_w, share}], total_w} from OpenSTA's per-instance JSON."""
    power = {row["name"]: row for row in json.loads(Path(instance_json).read_text())}
    blocks: dict[str, list] = {}
    for line in Path(instances_tsv).read_text().splitlines():
        fields = line.split("\t")
        if len(fields) < 3 or fields[0] not in power:
            continue
        name, _cell, kind = fields[:3]
        net = fields[3] if len(fields) > 3 else ""
        block = {"clock": "clock network", "macro": "macros and pads",
                 "register": "register " + _register_name(net or name)}.get(kind, "combinational")
        entry = blocks.setdefault(block, [0, 0.0])
        entry[0] += 1
        entry[1] += float(power[name]["total"])
    total = sum(watts for _, watts in blocks.values())
    rows = [{"block": block, "cells": cells, "total_w": watts, "share": watts / total if total else 0.0}
            for block, (cells, watts) in sorted(blocks.items(), key=lambda item: -item[1][1])]
    return {"blocks": rows, "total_w": total,
            "basis": "OpenSTA report_power -instances, grouped by power_blocks.py (report only)"}


def write(directory, instance_json, instances_tsv) -> list[Path]:
    """Write power-blocks.json and power-blocks.md next to the power report; return them."""
    if not (Path(instance_json).is_file() and Path(instances_tsv).is_file()):
        return []
    result = table(instance_json, instances_tsv)
    directory = Path(directory)
    (directory / TABLE_JSON).write_text(json.dumps(result, indent=2) + "\n")
    lines = ["| block | cells | mW | % |", "|---|---|---|---|"]
    lines += [f"| {row['block']} | {row['cells']} | {row['total_w'] * 1e3:.3f} | {row['share'] * 100:.1f} |"
              for row in result["blocks"]]
    lines.append(f"| total | | {result['total_w'] * 1e3:.3f} | 100.0 |")
    (directory / TABLE_MD).write_text("\n".join(lines) + "\n")
    return [directory / TABLE_JSON, directory / TABLE_MD]
