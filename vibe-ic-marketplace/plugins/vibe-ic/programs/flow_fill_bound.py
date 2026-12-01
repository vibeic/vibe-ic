"""Two-sided fill bound for the final extraction and timing rows (leader ruling 2026-12-02).

metal_density_fill adds its dummy metal to the GDS only; OpenRCX extracts the routed DEF. Until
floating fill can be extracted, a layout that received fill is extracted twice by Step 93
(final_geometry_rc_and_pex): the routed DEF as before (no fill: fastest wires, the bound for hold)
and a copy of it that carries every routing-layer shape metal_density_fill added, as rectangles of a
ground special net (OpenRCX counts coupling to a supply net to ground: slowest wires, the bound for
setup, max-cap and max-slew). Step 94 (final_electrical_analysis) runs its own native steps and its
own checks, with the same limits, on both sets of parasitics; the row passes only if both pass.

The chain's State keeps the no-fill views, so every later row (SDF for gate-level and pattern replay,
release Liberty) is unchanged. Nothing here runs when no fill was added (hard IP, density met without
fill) or on the analog adapter.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

EXTRACTION_ROW = "final_geometry_rc_and_pex"
TIMING_ROW = "final_electrical_analysis"
ARM_DIRECTORY = "grounded_fill"
ARM = "grounded_fill"
METRIC_PREFIX = "fill_bound:"
STEP_SUFFIX = " (grounded fill)"
NET_PREFIX = "__vibeic_fill_gnd_"
SENTENCE = ("Grounded-fill bound: this row was also measured on the layout with the dummy metal fill that "
            "metal_density_fill added, as grounded metal (coupling to fill counted to ground: the slow-wire "
            "bound for setup, max-cap and max-slew; the no-fill extraction is the fast-wire bound for hold). "
            "The same checks and limits apply to both; the row passes only if both pass. Metrics of the fill "
            "arm carry the prefix fill_bound:. Coupling noise through floating fill is not measured by any row.")


def fill_added(state) -> bool:
    """True when the State's GDS is the layout metal_density_fill wrote (fill was added)."""
    if state is None:
        return False
    try:
        gds = state.get("gds")
    except (AttributeError, KeyError, TypeError):
        return False
    return bool(gds) and "metal_density_fill" in Path(str(gds)).parts


def applies(row_name: str, tool: dict, state) -> bool:
    if row_name not in {EXTRACTION_ROW, TIMING_ROW} or (tool or {}).get("kind") != "librelane":
        return False
    steps = tool.get("steps", [])
    wanted = "OpenROAD.RCX" if row_name == EXTRACTION_ROW else "OpenROAD.STAPostPNR"
    return wanted in steps and fill_added(state)


def routing_layers(tech_lef_text: str) -> list[str]:
    return [name for name, body in re.findall(r"^\s*LAYER\s+(\S+)\s*$(.*?)^\s*END\s+\1\b",
                                              tech_lef_text, re.M | re.S)
            if re.search(r"\bTYPE\s+ROUTING\b", body)]


def gds_layer_numbers(layer_map_text: str, routing: list[str]) -> dict[int, str]:
    """GDS layer number -> DEF routing layer, from a LEF/DEF layer map (name purpose layer datatype)."""
    numbers: dict[int, str] = {}
    for line in layer_map_text.splitlines():
        token = line.split()
        if len(token) >= 4 and token[0] in routing and token[-1].isdigit() and token[-2].isdigit():
            numbers.setdefault(int(token[-2]), token[0])
    return numbers


def def_with_ground_fill(def_text: str, rects) -> tuple[str, dict]:
    """The routed DEF plus one USE GROUND special net per layer holding the fill rectangles (microns)."""
    units = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", def_text).group(1))
    by_layer: dict[str, list[str]] = {}
    for layer, x1, y1, x2, y2 in rects:
        by_layer.setdefault(layer, []).append(
            f"  + RECT {layer} ( {round(x1 * units)} {round(y1 * units)} ) ( {round(x2 * units)} {round(y2 * units)} )")
    nets = [f"- {NET_PREFIX}{layer}\n" + "\n".join(lines) + "\n  + USE GROUND ;"
            for layer, lines in by_layer.items()]
    if not nets:
        return def_text, {}
    header = re.search(r"^SPECIALNETS (\d+) ;", def_text, re.M)
    if header is None:
        end = def_text.rindex("END DESIGN")
        text = def_text[:end] + f"SPECIALNETS {len(nets)} ;\n" + "\n".join(nets) + "\nEND SPECIALNETS\n\n" + def_text[end:]
    else:
        text = (def_text[:header.start()] + f"SPECIALNETS {int(header.group(1)) + len(nets)} ;"
                + def_text[header.end():])
        end = text.index("END SPECIALNETS")
        text = text[:end] + "\n".join(nets) + "\n" + text[end:]
    return text, {layer: len(lines) for layer, lines in by_layer.items()}


def layout_before_fill(project: Path) -> str | None:
    """The GDS the metal_density_fill row started from (the seal-ring row's adopted layout)."""
    for row in ("seal_ring_and_die_identification", "stream_out"):
        try:
            gds = json.loads((project / "steps" / row / "state_out.json").read_text()).get("gds")
        except (OSError, ValueError):
            continue
        if gds and "metal_density_fill" not in Path(str(gds)).parts and Path(str(gds)).is_file():
            return str(gds)
    return None


def grounded_fill_def(project: Path, state, config: dict, directory: Path) -> tuple[Path, dict]:
    """Write <directory>/grounded_fill.def; raise FileNotFoundError/ValueError when it cannot be built."""
    directory.mkdir(parents=True, exist_ok=True)
    before = layout_before_fill(project)
    if before is None:
        raise FileNotFoundError("the layout before metal_density_fill is not in the project")
    layer_map = config.get("KLAYOUT_DEF_LAYER_MAP")
    tech = config.get("TECH_LEFS") or {}
    lefs = list(tech.values()) if isinstance(tech, dict) else list(tech)
    if not layer_map or not lefs:
        raise FileNotFoundError("KLAYOUT_DEF_LAYER_MAP and TECH_LEFS are required to place fill on DEF layers")
    routing = routing_layers(Path(str(lefs[0])).read_text())
    numbers = gds_layer_numbers(Path(str(layer_map)).read_text(), routing)
    if not numbers:
        raise ValueError("the layer map names no routing layer of the technology LEF")
    (directory / "routing_layers.json").write_text(json.dumps(numbers))
    script = Path(__file__).resolve().parent / "klayout_fill_shapes.py"
    command = ["klayout", "-b", "-r", str(script), "-rd", f"pre={before}", "-rd", f"post={state['gds']}",
               "-rd", f"cell={config.get('DESIGN_NAME', '')}", "-rd", f"routing={directory / 'routing_layers.json'}",
               "-rd", f"out={directory}"]
    with open(directory / "klayout_fill_shapes.log", "w") as log:
        code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode
    table = directory / "fill_rects.tsv"
    if code or not table.is_file():
        raise ValueError(f"KLayout fill-shape difference failed (exit {code}); see {directory / 'klayout_fill_shapes.log'}")
    rects = []
    for line in table.read_text().splitlines():
        layer, *numbers_um = line.split("\t")
        rects.append((layer, *map(float, numbers_um)))
    if not rects:
        raise ValueError("metal_density_fill added no shape on a routing layer")
    text, per_layer = def_with_ground_fill(Path(str(state["def"])).read_text(), rects)
    target = directory / "grounded_fill.def"
    target.write_text(text)
    return target, {"before_gds": before, "after_gds": str(state["gds"]), "rectangles": len(rects),
                    "per_layer": per_layer}


def bound_spefs(project: Path):
    """The grounded-fill SPEF views Step 93 produced, or None."""
    try:
        state = json.loads((project / "steps" / EXTRACTION_ROW / ARM_DIRECTORY / "state_out.json").read_text())
    except (OSError, ValueError):
        return None
    spef = state.get("spef")
    return spef if spef else None


def merge_arm(result, arm) -> None:
    """Fold the fill arm's native result into the row's result, every name marked with its arm."""
    for call in arm.native_steps:
        result.native_steps.append({**call, "name": f"{call.get('name', '')}{STEP_SUFFIX}", "arm": ARM})
    result.metrics.update({METRIC_PREFIX + key: value for key, value in arm.metrics.items()})
    result.tool_seconds += arm.tool_seconds
    result.ran = result.ran or arm.ran
    if arm.exit_code:
        result.exit_code = arm.exit_code
    if arm.detail.strip():
        result.detail = (result.detail + f" Grounded-fill arm: {arm.detail.strip()}").strip()


def arm_ran(native_steps) -> bool:
    return any(item.get("arm") == ARM for item in native_steps)


def arm_checks(checks: list, metrics: dict) -> list:
    """The row's own checks again, for the fill arm's metrics: same limits, metric prefixed, arm named.

    Only checks that the no-fill arm measured are repeated; a repeated check the fill arm did not
    measure stays NOT_MEASURED."""
    import fnmatch
    repeated = []
    for check in checks:
        metric = check.get("metric")
        if not isinstance(metric, str) or metric.startswith(METRIC_PREFIX):
            continue
        if not any(fnmatch.fnmatchcase(name, metric) for name in metrics if not name.startswith(METRIC_PREFIX)):
            continue
        repeated.append({**check, "metric": METRIC_PREFIX + metric, "arm": ARM})
    return repeated
