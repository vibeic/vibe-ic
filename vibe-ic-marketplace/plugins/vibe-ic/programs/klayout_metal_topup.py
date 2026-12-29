"""Add rule-legal metal fill inside the density windows a native check failed.

Run by ``flow_density_topup.DensityTopUp`` through KLayout's Python module:

    TOPUP_GDS=<in.gds> TOPUP_CONFIG=<cfg.json> TOPUP_OUT=<out.gds>
    TOPUP_REPORT=<report.json> TOPUP_CELL=<top> python3 klayout_metal_topup.py

Every number comes from the config, which the step derives from the PDK's
technology LEF (width, spacing table, minimum area, density window and step,
manufacturing grid) and from the native density report (which windows failed).

The fill is a lattice of squares. The square side is the smallest on-grid side
that meets both the minimum width and the minimum area, and it stays narrower
than the narrowest wide-metal row of the spacing table, so the squares only
need the table's base spacing between themselves. Every existing shape on the
layer number (circuit metal and earlier fill) is kept out by the base spacing,
and the parts of it that are at least as wide as a wide-metal row are kept out
by that row's spacing.
"""
from __future__ import annotations

import json
import math
import os
from fractions import Fraction


def snap_up(value, grid):
    """`value` raised to the next multiple of `grid` (integers, dbu)."""
    return value if grid <= 1 else -(-value // grid) * grid


def square_side(width, area, grid):
    """Smallest on-grid square side (dbu) meeting the minimum width and area."""
    return snap_up(max(int(width), int(math.ceil(math.sqrt(area)))), grid)


def window_boxes(bbox, tiles, window, step):
    """Native density windows as (l, b, r, t) dbu boxes, clipped to `bbox`.

    `bbox` is the layout extent the native check steps over; window (x, y)
    starts `x` and `y` steps from its lower-left corner.
    """
    left, bottom, right, top = bbox
    boxes = []
    for x, y in tiles:
        l, b = left + x * step, bottom + y * step
        boxes.append((l, b, min(l + window[0], right), min(b + window[1], top)))
    return boxes


def phases(pitch, grid):
    """Lattice origins for successive passes: the base grid, then half pitch."""
    half = max(snap_up(pitch // 2, grid), grid)
    return [(0, 0), (half, 0), (0, half), (half, half)]


def fill_origins(pitch, grid):
    """Refine the original lattice twice without displacing earlier squares."""
    origins = phases(pitch, grid)
    for parts in (4, 8):
        offsets = sorted({snap_up(i * pitch // parts, grid) % pitch for i in range(parts)})
        origins.extend((x, y) for y in offsets for x in offsets if (x, y) not in origins)
    return origins


def cut_positions(low, high, origin, pitch, side, period):
    """Coordinates that split the room every `period` lattice steps.

    Each cut lies in the gap after a square of the lattice anchored at
    `origin`, so splitting the room there loses no square; it only keeps
    each polygon the fill engine scans small."""
    start = origin + ((low - origin) // pitch) * pitch
    return list(range(start + side, high, pitch * period))



def die_region_boxes(spec, dbu):
    """Exact routed DIEAREA in GDS DBU, partitioned into disjoint rectangles.

    DEF's two opposite corners denote a rectangle. A longer DIEAREA is a
    closed rectilinear polygon: reject an unsupported/malformed boundary or
    one that cannot be represented exactly on the streamed layout grid.
    Do not round a boundary outwards or use its bounding rectangle as fill.
    """
    source = spec.get("die_polygon")
    if "die_polygon" not in spec:
        # The direct legacy caller may explicitly supply a rectangular die.
        # The production DEF path always supplies the original vertices.
        values = tuple(int(round(float(value) / dbu)) for value in spec["die_um"])
        if len(values) != 4 or values[0] >= values[2] or values[1] >= values[3]:
            raise ValueError("unsupported rectangular DIEAREA")
        return [values]
    if (not isinstance(source, dict) or type(source.get("units_per_um")) is not int
            or source["units_per_um"] <= 0 or not isinstance(source.get("points"), (list, tuple))):
        raise ValueError("invalid DEF DIEAREA points or units")
    units = source["units_per_um"]
    gds_grid = Fraction(str(dbu))
    if gds_grid <= 0:
        raise ValueError("invalid GDS grid for DIEAREA")
    vertices = []
    for point in source["points"]:
        if not isinstance(point, (list, tuple)) or len(point) != 2 or any(type(v) is not int for v in point):
            raise ValueError("invalid DEF DIEAREA vertex")
        coords = [Fraction(v, units) / gds_grid for v in point]
        if any(v.denominator != 1 for v in coords):
            raise ValueError("DEF DIEAREA is not representable on the streamed GDS grid")
        vertices.append(tuple(int(v) for v in coords))
    if len(vertices) == 2:
        a, b = vertices
        if a[0] == b[0] or a[1] == b[1]:
            raise ValueError("degenerate rectangular DIEAREA")
        return [(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))]
    if vertices and vertices[0] == vertices[-1]:
        vertices.pop()
    if len(vertices) < 4 or len(set(vertices)) != len(vertices):
        raise ValueError("invalid polygon DIEAREA")
    edges = list(zip(vertices, vertices[1:] + vertices[:1]))
    if any(a == b or (a[0] != b[0] and a[1] != b[1]) for a, b in edges):
        raise ValueError("non-rectilinear or degenerate polygon DIEAREA")
    # A simple rectilinear boundary may not touch or cross a
    # non-neighbour edge. Consecutive collinear edges may not backtrack.
    for i, (a, b) in enumerate(edges):
        c = edges[(i + 1) % len(edges)][1]
        if sum((b[k] - a[k]) * (c[k] - b[k]) for k in (0, 1)) < 0:
            raise ValueError("backtracking polygon DIEAREA")
        for j in range(i + 2, len(edges)):
            if i == 0 and j == len(edges) - 1:
                continue
            c, e = edges[j]
            if all(max(min(a[k], b[k]), min(c[k], e[k])) <=
                   min(max(a[k], b[k]), max(c[k], e[k])) for k in (0, 1)):
                raise ValueError("self-intersecting polygon DIEAREA")
    xs = sorted({x for x, _ in vertices})
    boxes = []
    for left, right in zip(xs, xs[1:]):
        ys = sorted(a[1] for a, b in edges if a[1] == b[1]
                    and min(a[0], b[0]) <= left < right <= max(a[0], b[0]))
        if len(ys) % 2 or any(low >= high for low, high in zip(ys[::2], ys[1::2])):
            raise ValueError("invalid polygon DIEAREA interior")
        boxes.extend((left, low, right, high) for low, high in zip(ys[::2], ys[1::2]))
    area2 = abs(sum(a[0]*b[1] - b[0]*a[1] for a, b in edges))
    if not boxes or 2*sum((r-l)*(t-b) for l,b,r,t in boxes) != area2:
        raise ValueError("invalid polygon DIEAREA coverage")
    return boxes


def fill_layer(layout, top, spec, grid):
    import pya

    dbu = layout.dbu
    to_dbu = lambda um: int(round(float(um) / dbu))
    number = int(spec["layer"][0])
    side = square_side(to_dbu(spec["width_um"]), float(spec["area_um2"]) / dbu / dbu, grid)
    space = to_dbu(spec["space_um"])
    wide = sorted((to_dbu(w), to_dbu(s)) for w, s in spec.get("wide_spacing_um", []))
    if wide and side >= wide[0][0]:
        return {"name": spec["name"], "skipped": "square would be wide metal"}
    pitch = snap_up(side + space, grid)

    shapes = pya.Region()
    for index in layout.layer_indexes():
        if layout.get_info(index).layer == number:
            shapes += pya.Region(top.begin_shapes_rec(index))
    # Locate native windows first. Only generate new fill inside the routed die.
    die_boxes = die_region_boxes(spec, dbu)
    die = pya.Region()
    for box in die_boxes:
        die.insert(pya.Box(*box))
    die.merge()
    if spec.get("whole_die"):
        bbox = die.bbox()
        boxes = [(bbox.left, bbox.bottom, bbox.right, bbox.top)]
    else:
        if spec["extent_um"] is None:
            bbox = top.bbox()
            extent = (bbox.left, bbox.bottom, bbox.right, bbox.top)
        else:
            extent = tuple(to_dbu(value) for value in spec["extent_um"])
        boxes = window_boxes(extent, spec["tiles"],
                             [to_dbu(v) for v in spec["window_um"]], to_dbu(spec["step_um"]))
    zone = pya.Region()
    for box in boxes:
        if box[0] < box[2] and box[1] < box[3]:
            zone.insert(pya.Box(*box))
    zone &= die
    zone.merge()
    reach = max([space, *(w + s for w, s in wide)])
    shapes = (shapes & zone.sized(reach)).merged()

    # Square-cornered growth: the clearance holds in every direction.
    blocked = shapes.sized(space, space, 5)
    for width, spacing in wide:
        # Keep parts whose width reaches the row's threshold, then clear them
        # by the row's spacing.
        half = max(width // 2 - 1, 1)
        blocked += shapes.sized(-half).sized(half).sized(spacing, spacing, 5)
    for box in spec.get("keepout_boxes_um", []):
        blocked.insert(pya.Box(*[to_dbu(v) for v in box]))
    blocked.merge()

    target = layout.layer(number, int(spec["fill_datatype"]))
    cell = layout.create_cell(f"{top.name}_topup_{spec['name']}")
    square = layout.create_cell(f"{top.name}_topup_{spec['name']}_square")
    square.shapes(target).insert(pya.Box(0, 0, side, side))
    footprint = pya.Box(0, 0, side, side)
    room = (zone - blocked).merged()
    # A square needs a centre with at least half a side free. Keep a dbu
    # of slack so exact fits survive erosion. Clip back to the legal room.
    inset = max(side // 2 - 1, 0)
    for i, (ox, oy) in enumerate(fill_origins(pitch, grid)):
        if i in (4, 16) and inset:
            room &= room.sized(-inset).sized(inset)
        if room.is_empty():
            break
        area = room.bbox()
        cuts = pya.Region()
        for x in cut_positions(area.left, area.right, ox, pitch, side, 32):
            cuts.insert(pya.Box(x, area.bottom, x + 1, area.top))
        for y in cut_positions(area.bottom, area.top, oy, pitch, side, 32):
            cuts.insert(pya.Box(area.left, y, area.right, y + 1))
        # Subtract only this pass. The cuts split a single lattice and
        # must not become keepouts for subsequent origins.
        batch = layout.create_cell(f"{cell.name}_p{i}")
        batch.fill_region(room - cuts, square.cell_index(), footprint, pya.Vector(pitch, 0),
                          pya.Vector(0, pitch), pya.Point(ox, oy))
        if not batch.child_instances():
            layout.delete_cell(batch.cell_index())
            continue
        added = pya.Region(batch.begin_shapes_rec(target))
        room -= added.sized(space, space, 5)
        cell.insert(pya.CellInstArray(batch.cell_index(), pya.Trans()))
    placed = pya.Region(cell.begin_shapes_rec(target)).merged()
    if not (placed - zone).is_empty():
        raise ValueError("native top-up fill left the permitted DIEAREA/window")
    top.insert(pya.CellInstArray(cell.cell_index(), pya.Trans()))

    area = float(zone.area())
    old = (shapes & zone).area() / area if area else 0.0
    return {"name": spec["name"], "layer": [number, int(spec["fill_datatype"])],
            "square_um": side * dbu, "pitch_um": pitch * dbu, "space_um": space * dbu,
            "wide_spacing_um": [[w * dbu, s * dbu] for w, s in wide],
            "windows": len(boxes), "squares": placed.count(),
            "zone_coverage_before": round(old, 4),
            "zone_coverage_added": round((placed & zone).area() / area if area else 0.0, 4)}


def main():
    import pya

    config = json.loads(open(os.environ["TOPUP_CONFIG"]).read())
    layout = pya.Layout()
    layout.read(os.environ["TOPUP_GDS"])
    name = os.environ.get("TOPUP_CELL")
    top = layout.cell(name) if name else layout.top_cell()
    grid = max(int(round(float(config["mfg_grid_um"]) / layout.dbu)), 1)
    for spec in config["layers"]:
        die_region_boxes(spec, layout.dbu)
    layers = [fill_layer(layout, top, spec, grid) for spec in config["layers"]]
    layout.write(os.environ["TOPUP_OUT"])
    with open(os.environ["TOPUP_REPORT"], "w") as stream:
        json.dump({"layers": layers}, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
