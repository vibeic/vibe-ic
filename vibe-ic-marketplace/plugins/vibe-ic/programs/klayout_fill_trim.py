"""Take fill back out of the density windows that fill pushed over the maximum.

Run by ``flow_density_topup.DensityTopUp`` through KLayout's Python module:

    TRIM_GDS=<in.gds> TRIM_CONFIG=<cfg.json> TRIM_OUT=<out.gds>
    TRIM_REPORT=<report.json> TRIM_CELL=<top> python3 klayout_fill_trim.py

The config names, per metal layer, the windows the native density check
reported above its maximum, the density the check measured there and the
maximum it printed. Only fill is removed: shapes of the fill datatype under
the fill cells the step itself placed at the top (the PDK generator's
``<top>_fill_pattern``, the top-up's ``<top>_topup_<layer>`` and an earlier
trim's ``<top>_filltrim_<layer>``). Circuit
metal, pad and macro geometry are never touched. Each window gives up the
least fill that brings the measured density down to the printed maximum; the
native check run afterwards decides the result.
"""
from __future__ import annotations

import json
import os

from klayout_metal_topup import window_boxes


class Refused(ValueError):
    pass


def fill_roots(layout, top):
    """Fill cells the step placed directly under the top, each once at the origin."""
    import pya

    prefixes = (f"{top.name}_fill_pattern", f"{top.name}_topup_", f"{top.name}_filltrim_")
    roots = {}
    for instance in top.each_inst():
        cell = layout.cell(instance.cell_index)
        if not cell.name.startswith(prefixes):
            continue
        array = instance.cell_inst
        if (instance.cell_index in roots or array.is_regular_array() or array.is_complex()
                or array.trans != pya.Trans()):
            raise Refused(f"fill cell {cell.name} is not placed once at the origin")
        roots[instance.cell_index] = cell.name
    return roots


def fill_tree(layout, top, roots):
    """Every cell under the fill roots; refused when a circuit cell shares one."""
    tree = set(roots)
    for index in roots:
        tree.update(layout.cell(index).called_cells())
    for index in tree:
        for parent in layout.cell(index).each_parent_cell():
            if parent not in tree and parent != top.cell_index():
                raise Refused(f"fill cell {layout.cell(index).name} is also used by circuit cell "
                              f"{layout.cell(parent).name}")
            if parent == top.cell_index() and index not in roots:
                raise Refused(f"fill cell {layout.cell(index).name} is also placed outside the fill cells")
    return tree


def choose(candidates, needed, weight):
    """Fill polygons to remove: the fewest, in a fixed order, whose area meets `needed`.

    `weight` counts how many over-maximum windows hold a polygon; polygons
    that relieve more of them go first."""
    chosen, removed = [], 0
    ordered = sorted(candidates, key=lambda p: (-weight(p), p.bbox().bottom, p.bbox().left,
                                                p.bbox().top, p.bbox().right))
    for polygon in ordered:
        if removed >= needed:
            break
        chosen.append(polygon)
        removed += polygon.area()
    return chosen, removed


def trim_layer(layout, top, spec, roots, tree, *, extent_um=None, density_rounding=0.0):
    import pya

    dbu = layout.dbu
    to_dbu = lambda um: int(round(float(um) / dbu))
    number, fill_datatype = int(spec["layer"][0]), int(spec["fill_datatype"])
    index = layout.find_layer(number, fill_datatype)
    if index is None:
        raise Refused(f"{spec['name']}: no fill on {number}/{fill_datatype}")
    fill = pya.Region()
    for cell in roots:
        # Each root sits once at the origin, so its coordinates are the top's.
        fill.insert(pya.RecursiveShapeIterator(layout, layout.cell(cell), index))
    fill.merged_semantics = False
    if extent_um is None:
        bbox = top.bbox()
        extent = (bbox.left, bbox.bottom, bbox.right, bbox.top)
    else:
        extent = tuple(to_dbu(value) for value in extent_um)
    windows = []
    for window in spec["windows"]:
        if window.get("tile") is None:
            box = extent
        else:
            (box,) = window_boxes(extent, [window["tile"]], [to_dbu(v) for v in spec["window_um"]],
                                  to_dbu(spec["step_um"]))
        box = pya.Box(*box)
        density, maximum = float(window["density"]), float(window["max_pct"]) / 100.0
        windows.append({"tile": window.get("tile"), "box": box, "density": density,
                        "max_pct": window["max_pct"],
                        "excess": (density + density_rounding - maximum) * box.area()})
    boxes = [window["box"] for window in windows]
    key = lambda polygon: (polygon.bbox().left, polygon.bbox().bottom, polygon.bbox().right,
                           polygon.bbox().top, polygon.area())
    weight = lambda polygon: sum(polygon.bbox().inside(box) for box in boxes)
    removed, gone = pya.Region(), {}
    rows = []
    for window in sorted(windows, key=lambda item: -item["excess"]):
        box = window["box"]
        already = sum(area for bounds, area in gone.values() if bounds.inside(box))
        needed = window["excess"] - already
        inside = []
        if needed > 0:
            inside = [polygon for polygon in fill.inside(pya.Region(box)).each()
                      if key(polygon) not in gone]
        chosen, area = choose(inside, needed, weight) if needed > 0 else ([], 0)
        for polygon in chosen:
            removed.insert(polygon)
            gone[key(polygon)] = (polygon.bbox(), polygon.area())
        rows.append({"tile": window["tile"], "density": window["density"], "max_pct": window["max_pct"],
                     "needed_um2": max(needed, 0) * dbu * dbu, "removed_um2": area * dbu * dbu,
                     "removed_polygons": len(chosen), "fill_available": len(inside),
                     "enough": area >= needed})
    kept = fill - removed
    for cell in tree:
        layout.cell(cell).shapes(index).clear()
    trimmed = layout.create_cell(f"{top.name}_filltrim_{spec['name']}")
    trimmed.shapes(index).insert(kept)
    top.insert(pya.CellInstArray(trimmed.cell_index(), pya.Trans()))
    return {"name": spec["name"], "layer": [number, fill_datatype], "fill_polygons": fill.count(),
            "removed_polygons": removed.count(), "removed_um2": removed.area() * dbu * dbu,
            "windows": rows}


def main():
    import pya

    config = json.loads(open(os.environ["TRIM_CONFIG"]).read())
    layout = pya.Layout()
    layout.read(os.environ["TRIM_GDS"])
    name = os.environ.get("TRIM_CELL")
    top = layout.cell(name) if name else layout.top_cell()
    report = {"layers": []}
    try:
        if top is None:
            raise Refused("the top cell is absent")
        roots = fill_roots(layout, top)
        if not roots:
            raise Refused("no fill cells are placed under the top")
        tree = fill_tree(layout, top, roots)
        report["fill_cells"] = sorted(roots.values())
        report["layers"] = [
            trim_layer(layout, top, spec, roots, tree, extent_um=config.get("extent_um"),
                       density_rounding=config.get("density_rounding", 0.0))
            for spec in config["layers"]
        ]
    except Refused as exc:
        report["refused"] = str(exc)
    else:
        layout.write(os.environ["TRIM_OUT"])
    with open(os.environ["TRIM_REPORT"], "w") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
