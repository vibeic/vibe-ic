#!/usr/bin/env python3
"""Bond-pad rules and the bonding diagram, measured on the final layout.

Rules: the selected PDK's own bond-pad and probe-pad clauses
(``pdk_registry.json`` ``bond_pad_rules``: rule id, design-manual section,
value), checked with KLayout's region checks on the final GDS. A clause whose
value depends on a bond type the design does not declare is measured and
reported as observed, not judged. A PDK with no declared clauses is
NOT_MEASURED.

Diagram: one row per bond opening (pad layer, outside the seal-ring guard ring)
with its pad instance and bonded net from the final DEF (the pad master's bond
terminal named in ``PAD_PLACE_IO_TERMINALS``), the label the layout carries
inside the opening, side, order on the side, centre, size, distance to the die
edge and pitch to the previous pad. Written as JSON, CSV and SVG.

Check: the diagram against the layout (same net on the same pad; a label inside
the opening that names another net is a swap), against the declared top-level
pin list (missing, duplicated or undeclared pads), every supply net bonded, and
against the pad-ring step's per-side order (``PAD_SOUTH``/``PAD_NORTH`` west to
east, ``PAD_WEST``/``PAD_EAST`` south to north).
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

WIRE_BONDS = {"wedge", "ball"}
SIDE_AXIS = {"S": 0, "N": 0, "W": 1, "E": 1}
PAD_ORDER_KEYS = {"S": "PAD_SOUTH", "E": "PAD_EAST", "N": "PAD_NORTH", "W": "PAD_WEST"}
MARKERS = 20


def pdk_rules(pdk, registry=None):
    """The selected PDK's declared bond-pad clauses, or None."""
    path = Path(registry) if registry else HERE / "pdk_registry.json"
    for entry in json.loads(path.read_text()).get("pdks", []):
        if entry.get("name") == pdk:
            return entry.get("bond_pad_rules")
    return None


def _um(layout, value):
    return round(value * layout.dbu, 4)


def _box(layout, box):
    return [_um(layout, box.left), _um(layout, box.bottom), _um(layout, box.right), _um(layout, box.top)]


def _pairs(layout, pairs, subject=None):
    found, nearest = [], None
    for pair in pairs.each():
        distance = _um(layout, pair.distance())
        nearest = distance if nearest is None else min(nearest, distance)
        if len(found) < MARKERS:
            found.append({"distance_um": distance,
                          "first": _box(layout, pair.first.bbox()), "second": _box(layout, pair.second.bbox())})
    if subject is not None and found:
        found[0]["subjects"] = subject.interacting(pairs.first_edges()).count()
        found[0]["nearest_um"] = nearest
    return pairs.count(), found


def _judged(rule, bond, assembly=None):
    """Mandatory clauses are judged; guidelines only once the design declares who bonds it."""
    covered = set(rule.get("bond") or WIRE_BONDS)
    if rule.get("kind") == "guideline" and not assembly:
        return False, "guideline, not judged: no assembly rule set declared"
    if bond:
        return bond in covered, f"declared bond type {bond!r}"
    if WIRE_BONDS <= covered:
        return True, "same value for wedge and ball wire bonding"
    return False, ("value given for " + "/".join(sorted(covered))
                   + " bonding only; the bond type is not declared")


def measure(gds, top, rules, *, assembly=None):
    """KLayout region checks of the declared clauses on the final GDS.

    ``assembly``: a declared assembly-house rule set {name, source, bond,
    limits: {rule id: value}}; its values replace the PDK defaults, as the
    design manual directs, and the report names the set used.
    """
    import klayout.db as k

    layout = k.Layout()
    layout.read(str(gds))
    cell = layout.cell(top) if top else None
    if cell is None:
        tops = layout.top_cells()
        cell = tops[0] if len(tops) == 1 else None
    if cell is None:
        raise ValueError("final GDS top cell is missing or ambiguous")
    layers = rules["layers"]

    def region(name):
        index = layout.find_layer(*layers[name]) if name in layers else None
        return k.Region(cell.begin_shapes_rec(index)).merged() if index is not None else k.Region()

    pads, metal_top, guard, probe = (region(n) for n in ("pad", "metal_top", "guard_ring_mk", "probe_mk"))
    assembly = assembly or {}
    bond = assembly.get("bond")
    guard_source = "guard-ring marker"
    if guard.is_empty():
        # No marker: the seal ring the flow placed is the ring-shaped pad-layer
        # polygon that encloses the die centre without covering it.
        centre = cell.bbox().center()
        dot = k.Region(k.Box(centre.x, centre.y, centre.x + 1, centre.y + 1))
        guard = k.Region([p for p in pads.each() if p.holes() and p.bbox().contains(centre)
                          and k.Region(p).interacting(dot).is_empty()])
        guard_source = "seal-ring pad-layer polygon (no guard-ring marker)" if not guard.is_empty() else None
    seal = pads.interacting(guard)
    probes = pads.not_interacting(guard).interacting(probe)
    bonds = pads.not_interacting(guard).not_interacting(probe)
    d = lambda um: int(round(um / layout.dbu))
    report = {"tool": "KLayout " + k.__version__ if hasattr(k, "__version__") else "KLayout",
              "top": cell.name, "die_um": _box(layout, cell.bbox()), "dbu_um": layout.dbu,
              "layers": layers, "counts": {"bond_openings": bonds.count(), "probe_openings": probes.count(),
                                           "seal_ring_openings": seal.count(),
                                           "guard_ring_shapes": guard.count(), "probe_mk_shapes": probe.count()},
              "bond_type": bond, "guard_ring_source": guard_source,
              "limit_set": ({"name": assembly["name"], "source": assembly.get("source"),
                             "values": "declared limits over the manual defaults" if assembly.get("limits")
                             else "manual defaults"} if assembly.get("name")
                            else {"name": "none declared: design-manual guidelines observed only",
                                  "source": rules.get("source")}),
              "rules": [], "observed_below_default": []}
    pad_metal = metal_top.interacting(pads)
    checks = {
        "pad_opening_min_um": lambda v: _pairs(layout, bonds.width_check(d(v)), bonds),
        "pad_opening_space_min_um": lambda v: _pairs(layout, bonds.space_check(d(v)), bonds),
        "metal_top_enclosure_of_pad_min_um": lambda v: _enclosure(layout, metal_top, bonds, d(v)),
        "pad_opening_to_guard_ring_min_um": lambda v: _pairs(layout, bonds.separation_check(guard, d(v)), bonds),
        "pad_opening_to_guard_ring_max_um": lambda v: (
            lambda far: (far.count(), [{"opening": _box(layout, p.bbox())} for p in list(far.each())[:MARKERS]])
        )(bonds.not_interacting(guard.sized(d(v)))),
        "pad_opening_to_non_pad_metal_top_min_um": lambda v: _pairs(
            layout, bonds.separation_check(metal_top.not_interacting(pads), d(v)), bonds),
        "pad_metal_space_min_um": lambda v: _pairs(layout, pad_metal.space_check(d(v)), pad_metal),
        "probe_opening_min_um": lambda v: _pairs(layout, probes.width_check(d(v)), probes),
        "probe_pitch_min_um": lambda v: _pitch(layout, probes, v),
        "probe_metal_top_enclosure_min_um": lambda v: _enclosure(layout, metal_top, probes, d(v)),
    }
    needs = {"pad_opening_to_guard_ring_min_um": guard, "pad_opening_to_guard_ring_max_um": guard}
    for rule in rules["rules"]:
        row = {key: rule.get(key) for key in ("id", "what", "section", "kind", "check", "value")}
        if rule["id"] in (assembly.get("limits") or {}):
            rule = {**rule, "value": assembly["limits"][rule["id"]], "bond": [bond] if bond else rule.get("bond")}
            row.update(value=rule["value"], pdk_default=row["value"], limit_from=assembly["name"])
        judged, why = _judged(rule, bond, assembly.get("name"))
        row["judged"] = judged
        if rule["check"].startswith("probe_") and probes.is_empty():
            row.update(status="NOT_APPLICABLE", reason="no pad opening is covered by the probe-pad marker")
        elif rule["check"] not in checks:
            row.update(status="NOT_MEASURED", reason="no measurement for this clause")
        elif rule["check"] in needs and needs[rule["check"]].is_empty():
            row.update(status="NOT_MEASURED",
                       reason="the final GDS carries no guard-ring marker and no ring-shaped seal-ring polygon")
        elif bonds.is_empty() and not rule["check"].startswith("probe_"):
            row.update(status="NOT_MEASURED", reason="the final GDS has no bond opening")
        else:
            count, markers = checks[rule["check"]](rule["value"])
            row.update(violations=count, markers=markers, basis=why,
                       status=("FAIL" if count else "PASS") if judged else "OBSERVED")
            if not judged and count:
                report["observed_below_default"].append(_observation(row, report["counts"]))
        report["rules"].append(row)
    report["openings"] = [{"box_um": _box(layout, polygon.bbox()), "probe": False}
                          for polygon in bonds.each()]
    report["openings"] += [{"box_um": _box(layout, polygon.bbox()), "probe": True}
                           for polygon in probes.each()]
    label_index = layout.find_layer(*layers["metal_top_label"]) if "metal_top_label" in layers else None
    labels = []
    if label_index is not None:
        shapes = cell.begin_shapes_rec(label_index)
        while not shapes.at_end():
            if shapes.shape().is_text():
                text = shapes.trans() * shapes.shape().text
                labels.append((text.string, text.x * layout.dbu, text.y * layout.dbu))
            shapes.next()
    for opening in report["openings"]:
        x0, y0, x1, y1 = opening["box_um"]
        opening["labels"] = sorted({name for name, x, y in labels if x0 <= x <= x1 and y0 <= y <= y1})
    statuses = [row["status"] for row in report["rules"] if row["judged"]]
    report["verdict"] = ("OBSERVED" if not statuses else "FAIL" if "FAIL" in statuses
                         else "NOT_MEASURED" if "NOT_MEASURED" in statuses else "PASS")
    return report


def _observation(row, counts):
    """One line for a clause measured below its manual value but not judged."""
    first = (row.get("markers") or [{}])[0]
    measured = f"{first['nearest_um']} um" if "nearest_um" in first else f"{row['violations']} markers"
    total = counts["probe_openings"] if row["check"].startswith("probe_") else counts["bond_openings"]
    where = f" on {first['subjects']} of {total} pads" if "subjects" in first else ""
    bound = "manual default maximum" if row["check"].endswith("_max_um") else "manual default"
    return (f"{row['id']} {row.get('what') or row['check']} {measured}{where}; "
            f"{bound} {row['value']} um ({row['basis']})")


def _enclosure(layout, outer, inner, distance):
    count, markers = _pairs(layout, outer.enclosing_check(inner, distance))
    uncovered = inner.not_inside(outer)
    markers += [{"not_covered": _box(layout, p.bbox())} for p in list(uncovered.each())[:MARKERS]]
    return count + uncovered.count(), markers


def _pitch(layout, region, value):
    centres = [polygon.bbox().center() for polygon in region.each()]
    close = []
    for i, a in enumerate(centres):
        for b in centres[i + 1:]:
            if a.distance(b) * layout.dbu < value:
                close.append({"distance_um": round(a.distance(b) * layout.dbu, 4)})
    return len(close), close[:MARKERS]


def layout_pads(block, terminals):
    """Pad instance, master, bonded net and footprint from the final DEF."""
    units = block.getDbUnitsPerMicron()
    rows = []
    for inst in block.getInsts():
        master = inst.getMaster().getName()
        if master not in terminals:
            continue
        iterm = inst.findITerm(terminals[master])
        net = iterm.getNet() if iterm is not None else None
        box = inst.getBBox()
        rows.append({"instance": inst.getName(), "master": master, "terminal": terminals[master],
                     "net": net.getName() if net is not None else None,
                     "use": net.getSigType() if net is not None else None,
                     "box_um": [box.xMin() / units, box.yMin() / units, box.xMax() / units, box.yMax() / units]})
    area = block.getDieArea()
    return rows, [area.xMin() / units, area.yMin() / units, area.xMax() / units, area.yMax() / units]


def terminal_map(config):
    pairs = config.get("PAD_PLACE_IO_TERMINALS") or []
    if isinstance(pairs, str):
        pairs = pairs.split()
    return dict(str(pair).split("/", 1) for pair in pairs if "/" in str(pair))


def _side(cx, cy, die):
    from _pad_ring import nearest_side
    return nearest_side(cx, cy, die)


def diagram(openings, pads, die, gds_die):
    """Bonding diagram rows: one per bond opening, numbered per side."""
    rows = []
    for opening in openings:
        if opening["probe"]:
            continue
        x0, y0, x1, y1 = opening["box_um"]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        owners = [p for p in pads if p["box_um"][0] <= cx <= p["box_um"][2] and p["box_um"][1] <= cy <= p["box_um"][3]]
        owner = owners[0] if len(owners) == 1 else {}
        side = _side(cx, cy, die)
        edge = {"S": y0 - gds_die[1], "N": gds_die[3] - y1, "W": x0 - gds_die[0], "E": gds_die[2] - x1}[side]
        rows.append({"side": side, "instance": owner.get("instance"), "master": owner.get("master"),
                     "net": owner.get("net"), "use": owner.get("use"), "labels": opening.get("labels", []),
                     "cx_um": round(cx, 4), "cy_um": round(cy, 4), "w_um": round(x1 - x0, 4),
                     "h_um": round(y1 - y0, 4), "die_edge_um": round(edge, 4)})
    number = 0
    for side in ("S", "E", "N", "W"):
        axis = "cx_um" if SIDE_AXIS[side] == 0 else "cy_um"
        previous = None
        for index, row in enumerate(sorted((r for r in rows if r["side"] == side), key=lambda r: r[axis])):
            number += 1
            row.update(number=number, side_index=index + 1,
                       pitch_um=None if previous is None else round(row[axis] - previous[axis], 4))
            previous = row
    rows.sort(key=lambda r: r["number"])
    return {"die_um": die, "gds_die_um": gds_die, "pads": rows}


def _bits(ports):
    names = []
    for port in ports:
        width = int(port.get("width") or 1)
        if width == 1:
            names.append(str(port["name"]))
        else:
            lsb = int(port.get("lsb") or 0)
            names.extend(f"{port['name']}[{lsb + i}]" for i in range(width))
    return names


def check(diagram_doc, pads, declared_ports, config):
    """Errors of a bonding diagram against the layout, the pin list and the pad order."""
    errors = []
    truth = {p["instance"]: p for p in pads}
    rows = diagram_doc["pads"]
    for row in rows:
        layout = truth.get(row.get("instance"))
        if layout is None:
            errors.append({"error": "no_pad_instance", "pad": row.get("number"), "net": row.get("net")})
            continue
        if row.get("net") != layout["net"]:
            errors.append({"error": "swapped", "pad": row["number"], "instance": row["instance"],
                           "diagram_net": row.get("net"), "layout_net": layout["net"]})
        named = [label for label in row.get("labels", []) if label in {p["net"] for p in pads}]
        if named and row.get("net") not in named:
            errors.append({"error": "swapped", "pad": row["number"], "instance": row["instance"],
                           "diagram_net": row.get("net"), "label_in_opening": named})
    supply = {"POWER", "GROUND"}
    signals = [row for row in rows if row.get("use") not in supply]
    count = {}
    for row in signals:
        count[row.get("net")] = count.get(row.get("net"), 0) + 1
    if declared_ports is not None:
        declared = _bits(declared_ports)
        for net in declared:
            if net not in count:
                errors.append({"error": "missing", "net": net})
        for net in sorted(n for n in count if n not in declared):
            errors.append({"error": "undeclared", "net": net})
    for net, n in sorted(count.items(), key=lambda item: str(item[0])):
        if n > 1:
            errors.append({"error": "duplicated", "net": net, "pads": n})
    for net in sorted({p["net"] for p in pads if p.get("use") in supply and p.get("net")}):
        if not any(row.get("net") == net for row in rows):
            errors.append({"error": "supply_not_bonded", "net": net})
    order_checked = []
    for side, key in PAD_ORDER_KEYS.items():
        assigned = config.get(key)
        if not isinstance(assigned, list):
            continue
        placed = [row["instance"] for row in rows if row["side"] == side]
        expected = [name for name in assigned if name in truth]
        order_checked.append(side)
        if placed != expected:
            errors.append({"error": "order", "side": side, "diagram": placed, "pad_ring_assignment": expected})
    return {"errors": errors, "declared_pins": None if declared_ports is None else len(_bits(declared_ports)),
            "pads": len(rows), "order_checked_sides": order_checked,
            "verdict": "FAIL" if errors else "PASS" if declared_ports is not None else "NOT_MEASURED"}


def write(diagram_doc, folder):
    """bonding_diagram.json, .csv and .svg."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "bonding_diagram.json").write_text(json.dumps(diagram_doc, indent=1) + "\n")
    fields = ["number", "side", "side_index", "instance", "master", "net", "use", "cx_um", "cy_um",
              "w_um", "h_um", "die_edge_um", "pitch_um", "labels"]
    with (folder / "bonding_diagram.csv").open("w", newline="") as handle:
        out = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        out.writeheader()
        for row in diagram_doc["pads"]:
            out.writerow({**row, "labels": " ".join(row.get("labels", []))})
    x0, y0, x1, y1 = diagram_doc["gds_die_um"]
    scale = 1000.0 / max(x1 - x0, y1 - y0, 1)
    sx = lambda x: round((x - x0) * scale + 60, 2)
    sy = lambda y: round((y1 - y) * scale + 60, 2)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{sx(x1) + 60}" height="{sy(y0) + 60}" '
             'font-family="monospace" font-size="9">',
             f'<rect x="{sx(x0)}" y="{sy(y1)}" width="{sx(x1) - sx(x0)}" height="{sy(y0) - sy(y1)}" '
             'fill="none" stroke="black"/>',
             f'<text x="{sx(x0)}" y="{sy(y1) - 20}">die {x1 - x0:.1f} x {y1 - y0:.1f} um, '
             f'{len(diagram_doc["pads"])} bond pads</text>']
    for row in diagram_doc["pads"]:
        w, h = row["w_um"] * scale, row["h_um"] * scale
        cx, cy = sx(row["cx_um"]), sy(row["cy_um"])
        parts.append(f'<rect x="{cx - w / 2:.2f}" y="{cy - h / 2:.2f}" width="{w:.2f}" height="{h:.2f}" '
                     'fill="#c86" stroke="black"/>')
        rotate = f' transform="rotate(-90 {cx} {cy})"' if row["side"] in ("S", "N") else ""
        parts.append(f'<text x="{cx}" y="{cy}" text-anchor="middle"{rotate}>{row["number"]} {row.get("net") or "?"}</text>')
    (folder / "bonding_diagram.svg").write_text("\n".join(parts + ["</svg>"]) + "\n")
    return [folder / name for name in ("bonding_diagram.json", "bonding_diagram.csv", "bonding_diagram.svg")]
