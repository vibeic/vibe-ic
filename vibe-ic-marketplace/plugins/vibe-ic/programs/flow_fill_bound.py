"""Two-sided fill bound for the final extraction and timing rows (leader ruling 2026-12-02).

metal_density_fill adds its dummy metal to the GDS only; OpenRCX extracts the routed DEF. Until
floating fill can be extracted, a layout that received fill is extracted twice by Step 93
(final_geometry_rc_and_pex): the routed DEF as before (no fill) and a copy of it that carries every
routing-layer shape metal_density_fill added, as rectangles of a ground special net (OpenRCX counts
coupling to a supply net to ground). Step 94 (final_electrical_analysis) runs its own native steps, its
own timing report readers (every test-mode scene, every corner) and its own checks, with the same
limits, on both sets of parasitics; the row passes only if both pass.

The chain's State keeps the no-fill views, so every later row (SDF for gate-level and pattern replay,
release Liberty) is unchanged. Nothing here runs when no fill was added (hard IP, density met without
fill), on the analog adapter or on the assembly profile.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

EXTRACTION_ROW = "final_geometry_rc_and_pex"
TIMING_ROW = "final_electrical_analysis"
ARM_DIRECTORY = "grounded_fill"
ARM = "grounded_fill"
METRIC_PREFIX = "fill_bound:"
STEP_SUFFIX = " (grounded fill)"
NET_PREFIX = "__vibeic_fill_gnd_"
# Report readers whose numbers do not depend on parasitics: not repeated on the fill arm, and the
# checks fed by their metrics are judged once (the thermal report reads declared temperatures and power,
# not the extracted wires).
PARASITIC_INDEPENDENT_READERS = {"flow_thermal.report"}
SENTENCE = ("Grounded-fill bound: this row was also measured on the layout with the routing-layer dummy metal "
            "fill that metal_density_fill added, as grounded metal; the same native steps, timing scenes and "
            "checks with the same limits run on both parasitic sets (fill-arm metrics carry the prefix "
            "fill_bound:) and the row passes only if both pass. The two arms bound each net's capacitance in "
            "the flow's timing model (coupling to fill counted to ground), not every path's slack. Not covered: "
            "poly and diffusion fill (not modelled), crosstalk delay and noise through floating fill (no row "
            "measures them).")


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


def clear(row_directory: Path) -> None:
    """Remove an earlier run's fill arm, so nothing of another layout can be timed as this run's."""
    shutil.rmtree(Path(row_directory) / ARM_DIRECTORY, ignore_errors=True)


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


def storable_boxes(x1: int, y1: int, x2: int, y2: int) -> list[tuple[int, int, int, int]]:
    """Boxes OpenDB stores for this rectangle (database units), with exactly the same union.

    dbSBox::create refuses a box whose two sides are both odd. No partition into boxes with an even
    side exists for such a rectangle (odd area), so the cover overlaps by one database unit squared:
    (w-1) x h, 1 x (h-1) and a 2 x 1 (or 1 x 2) box over the remaining corner. Geometry is not moved,
    grown or shrunk. A 1 x 1 rectangle cannot be stored and returns []."""
    w, h = x2 - x1, y2 - y1
    if not (w % 2 and h % 2):
        return [(x1, y1, x2, y2)]
    if w == 1 and h == 1:
        return []
    boxes = []
    if w > 1:
        boxes.append((x1, y1, x2 - 1, y2))
    if h > 1:
        boxes.append((x2 - 1, y1, x2, y2 - 1))
    boxes.append((x2 - 2, y2 - 1, x2, y2) if w > 1 else (x2 - 1, y2 - 2, x2, y2))
    return boxes


def def_with_ground_fill(def_text: str, rects) -> tuple[str, dict]:
    """The routed DEF plus one USE GROUND special net per layer holding the fill rectangles (microns).

    Returns the text and a summary: rectangles read, boxes written per layer, rectangles that needed the
    overlapping cover, rectangles that cannot be stored, and rectangles outside the die area."""
    units = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", def_text).group(1))
    die = re.search(r"DIEAREA\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)", def_text)
    die = tuple(map(int, die.groups())) if die else None
    by_layer: dict[str, list[str]] = {}
    covered = unstorable = outside = 0
    for layer, x1, y1, x2, y2 in rects:
        box = tuple(round(value * units) for value in (x1, y1, x2, y2))
        if die and (box[0] < die[0] or box[1] < die[1] or box[2] > die[2] or box[3] > die[3]):
            outside += 1
        pieces = storable_boxes(*box)
        covered += len(pieces) > 1
        unstorable += not pieces
        by_layer.setdefault(layer, []).extend(
            f"  + RECT {layer} ( {a} {b} ) ( {c} {d} )" for a, b, c, d in pieces)
    summary = {"rectangles": len(rects), "boxes": {layer: len(lines) for layer, lines in by_layer.items()},
               "odd_by_odd_covered": covered, "unstorable": unstorable, "outside_die": outside}
    nets = [f"- {NET_PREFIX}{layer}\n" + "\n".join(lines) + "\n  + USE GROUND ;"
            for layer, lines in by_layer.items() if lines]
    if not nets:
        return def_text, summary
    header = re.search(r"^SPECIALNETS (\d+) ;", def_text, re.M)
    if header is None:
        anchor = re.search(r"^NETS \d+ ;", def_text, re.M)
        at = anchor.start() if anchor else def_text.rindex("END DESIGN")
        text = def_text[:at] + f"SPECIALNETS {len(nets)} ;\n" + "\n".join(nets) + "\nEND SPECIALNETS\n\n" + def_text[at:]
    else:
        text = (def_text[:header.start()] + f"SPECIALNETS {int(header.group(1)) + len(nets)} ;"
                + def_text[header.end():])
        end = text.index("END SPECIALNETS")
        text = text[:end] + "\n".join(nets) + "\n" + text[end:]
    return text, summary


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
               "-rd", f"out={directory}", "-rd", f"routed_def={state['def']}", "-rd", f"techlef={lefs[0]}",
               "-rd", f"defmap={layer_map}"]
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
    stats = json.loads((directory / "fill_stats.json").read_text())
    position_problem(rects, stats)
    text, summary = def_with_ground_fill(Path(str(state["def"])).read_text(), rects)
    if summary["unstorable"]:
        raise ValueError(f"{summary['unstorable']} fill rectangles are one database unit square and cannot be stored")
    if summary["outside_die"]:
        raise ValueError(f"{summary['outside_die']} fill rectangles lie outside the DEF die area "
                         "(GDS and DEF origins disagree)")
    summary["fill_on_routed_metal"] = stats.get("def_overlap", {})
    summary["unmapped_added"] = {key: value["added"] for key, value in stats.get("layers", {}).items()
                                 if value.get("def_layer") is None and value.get("added")}
    summary["removed"] = sum(value.get("removed", 0) for value in stats.get("layers", {}).values())
    target = directory / "grounded_fill.def"
    target.write_text(text)
    return target, {"before_gds": before, "after_gds": str(state["gds"]), **summary}


def position_problem(rects, stats: dict) -> None:
    """Raise ValueError unless the fill read from the GDS is complete per layer and lies off the routed metal.

    Measured, not assumed: every rectangle KLayout wrote per DEF layer was read back, and no fill shape
    overlaps routed metal of its own layer in the routed DEF's coordinates (real fill keeps its spacing
    to routing; an overlap means the GDS and DEF positions or layers disagree)."""
    read: dict[str, int] = {}
    for rect in rects:
        read[rect[0]] = read.get(rect[0], 0) + 1
    written = stats.get("rects_per_layer", {})
    if read != written:
        raise ValueError(f"fill rectangles per layer read back {read} differ from those KLayout wrote {written}")
    overlap = stats.get("def_overlap")
    if overlap is None:
        raise ValueError("the routed DEF was not read, so the fill position against routing is not measured")
    if not stats.get("def_shapes_read"):
        raise ValueError("the routed DEF gave no routed shape on the layers the layer map names")
    if any(overlap.values()):
        raise ValueError(f"fill shapes overlapping routed metal of the same layer in the DEF: {overlap}")


def describe(summary: dict) -> str:
    unmapped = summary.get("unmapped_added") or {}
    return (f"{summary['rectangles']} fill rectangles on routing layers written as {sum(summary['boxes'].values())} "
            f"boxes ({summary['odd_by_odd_covered']} odd-by-odd rectangles stored as an exact overlapping cover); "
            f"not modelled: {sum(unmapped.values())} added shapes on layers the DEF layer map does not name "
            f"({', '.join(sorted(unmapped)) or 'none'}); {summary.get('removed', 0)} shapes removed by the fill step; "
            f"fill shapes on routed metal of their layer in the DEF: {sum((summary.get('fill_on_routed_metal') or {}).values())}")


_WIRES = re.compile(r"RCX-0442\]\s+\d+% of (\d+) wires extracted")


def extracted_wires(log: Path) -> int | None:
    found = _WIRES.findall(log.read_text(errors="replace")) if log.is_file() else []
    return int(found[-1]) if found else None


def held_problem(row_directory: Path, written: int) -> str | None:
    """Compare the fill boxes written with what the extractor's database held, per corner.

    The extractor reports the wires it extracted; the fill arm's count minus the no-fill count is the number
    of fill boxes OpenDB kept. OpenDB drops a box it cannot store with ODB-0465."""
    problems = []
    arm_logs = sorted((Path(row_directory) / ARM_DIRECTORY / "openroad_rcx").glob("*/rcx.log"))
    if not arm_logs:
        return "the grounded-fill extraction left no log"
    for arm_log in arm_logs:
        corner = arm_log.parent.name
        ignored = arm_log.read_text(errors="replace").count("ODB-0465")
        with_fill = extracted_wires(arm_log)
        without = extracted_wires(Path(row_directory) / "openroad_rcx" / corner / "rcx.log")
        if with_fill is None or without is None:
            problems.append(f"{corner}: extracted wire count not reported")
            continue
        held = with_fill - without
        if ignored or held != written:
            problems.append(f"{corner}: {written} fill boxes written, {held} held by the extractor's database, "
                            f"{ignored} ignored (ODB-0465)")
    return "; ".join(problems) or None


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


def merge_report(native, report: dict, observations: list) -> None:
    """Fold a report reader's output for the fill arm into the row, under the arm's names."""
    native.metrics.update({METRIC_PREFIX + key: value for key, value in report.get("metrics", {}).items()})
    native.reports.extend(report.get("reports", []))
    if report.get("detail", "").strip():
        native.detail += f" Grounded-fill arm: {report['detail'].strip()}"
    observations.extend({**item, "metric": METRIC_PREFIX + str(item.get("metric")), "arm": ARM}
                        for item in report.get("observations", []))
    native.tool_seconds += report.get("tool_seconds", 0)
    native.native_steps.extend({**call, "name": f"{call.get('name', '')}{STEP_SUFFIX}", "arm": ARM}
                               for call in report.get("native_steps", []))


def arm_ran(native_steps) -> bool:
    return any(item.get("arm") == ARM for item in native_steps)


def arm_measured(native_steps) -> bool:
    calls = [item for item in native_steps if item.get("arm") == ARM
             and not (item.get("native_config_disabled") or item.get("native_no_change"))]
    return bool(calls) and all(item.get("ran") and item.get("status") != "NOT_MEASURED" for item in calls)


def _literal(name: str) -> str:
    return "".join(f"[{char}]" if char in "*?[" else char for char in name)


def arm_checks(observed: list, metrics: dict, independent=()) -> list:
    """The row's judged checks again for the fill arm: one per metric the no-fill arm measured.

    Each repeated check names the exact metric (every mode and every corner the no-fill arm has), so a
    mode or corner the fill arm did not produce is NOT_MEASURED by name. Same operator, limit and source."""
    repeated = []
    for item in observed:
        name = item.get("metric")
        if (not isinstance(name, str) or name.startswith(METRIC_PREFIX) or name not in metrics
                or name in independent or item.get("status") not in {"PASS", "FAIL"}):
            continue
        check = {key: value for key, value in item.items()
                 if key not in {"value", "status", "missing", "points", "reason"}}
        repeated.append({**check, "metric": METRIC_PREFIX + _literal(name), "arm": ARM})
    return repeated
