#!/usr/bin/env python3
"""dfm_recommended.py - recommended-rule (DFM guideline) score on KLayout's
native Region engine.

A design manual's DFM guidelines are RECOMMENDED, not required, so this engine
reports a violation count per rule and never a verdict. The rules come from a
per-PDK table (``<pdk>.json`` next to this file); every rule names the manual
clause it codes and the value it uses. The engine itself is PDK-agnostic: it
only knows the rule KINDS below.

Rule kinds:
  off_angle        polygons with an edge that is neither orthogonal nor 45 deg
                   (arcs / circles); counts polygons.
  acute_corner     corners whose interior angle is below 90 deg (convex or
                   concave); counts corners.
  single_cut       cuts whose lower-conductor AND upper-conductor overlap region
                   holds exactly one cut of that layer; counts cuts, reports the
                   total cuts of the layer too.
  min_width_usage  facing edges (projection metric) closer than ``value``
                   inside a shape; counts distinct violation sites (merged
                   markers) and their run length (um).
  min_space_usage  the same between shapes.
  non_rect_gate    gate regions (poly AND active) that are not rectangles.

``exclude`` layers remove the shapes that interact with them (the manual's own
exceptions, e.g. an inductor or memory mark layer).

Invocation (KLayout has no argv; parameters come from the environment):
    DFMRR_GDS=<in.gds> DFMRR_RULES=<pdk.json> DFMRR_VARIANT=<letter> \
    DFMRR_OUT=<report.json> [DFMRR_CELL=<top>] [DFMRR_MODE=deep|flat] [DFMRR_THREADS=n] \
    klayout -b -r dfm_recommended.py

Deep (hierarchical) mode is the default, as in the PDK's own DRC deck; counts
are flat ("as if flattened") in both modes.

Report JSON: {"verdict": "MEASURED", "rules": [{"id", "clause", "count", ...}],
              "not_coded": [...], "layer_shapes": {...}}
"""
from __future__ import annotations

import json
import os
import sys
import time

SAMPLES = 20


def _pya():
    try:
        import pya
        return pya
    except Exception:  # noqa: BLE001
        sys.stderr.write("dfm_recommended: KLayout Python module 'pya' is not available "
                         "(run with `klayout -b -r`).\n")
        sys.exit(3)


class Engine:
    def __init__(self, pya, layout, top, table, deep=True, threads=1):
        self.pya, self.layout, self.top = pya, layout, top
        self.dbu = layout.dbu
        self.layers = table["layers"]
        self._cache = {}
        self.threads = threads
        self.dss = pya.DeepShapeStore() if deep else None
        if self.dss is not None:
            self.dss.threads = threads

    def region(self, names):
        if isinstance(names, str):
            names = [names]
        key = tuple(names)
        if key not in self._cache:
            region = self.pya.Region()
            for name in names:
                number, datatype = self.layers[name]
                index = self.layout.find_layer(number, datatype)
                if index is not None:
                    shapes = self.top.begin_shapes_rec(index)
                    region += self.pya.Region(shapes, self.dss) if self.dss else self.pya.Region(shapes)
            self._cache[key] = region.merged()
        return self._cache[key]

    def excluded(self, region, rule):
        for name in rule.get("exclude", []):
            region = region.not_interacting(self.region(name))
        return region

    @staticmethod
    def flat(collection):
        """A flat copy, so iteration sees every instance (a deep collection
        iterates its top cell only). Counts use count(), which is flat."""
        copy = collection.dup()
        copy.flatten()
        return copy

    def violation_sites(self, pairs):
        """Score a width/space check by its violation geometry, not by its edge
        pairs: how an engine fragments edges (and, in deep mode, which cells see
        the same edge) changes the pair count but not the layout. Sites are the
        merged marker polygons of the pairs; run length is half the merged
        length of the layout edges taking part (one facing run counted once)."""
        markers = self.flat(pairs.polygons())
        sites = self.pya.Region(list(markers.each())).merged()
        edges = self.flat(pairs.edges())
        merged = self.pya.Edges(list(edges.each())).merged()
        return sites, merged.length() / 2.0

    def um(self, value):
        return int(round(value / self.dbu))

    def box(self, box):
        return [round(v * self.dbu, 4) for v in (box.left, box.bottom, box.right, box.top)]

    def measure(self, rule):
        kind = rule["kind"]
        if kind == "off_angle":
            hits, count = [], 0
            for name in rule["layers"]:
                region = self.excluded(self.region(name), rule)
                off = region.edges().with_angle(self.pya.Edges.OrthoDiagonalEdges, True)
                found = region.interacting(off)
                count += found.count()
                hits += [(name, p.bbox()) for _, p in zip(range(SAMPLES), self.flat(found).each())]
            return {"count": count, "samples": [[n, self.box(b)] for n, b in hits[:SAMPLES]]}
        if kind == "acute_corner":
            hits, count = [], 0
            for name in rule["layers"]:
                region = self.excluded(self.region(name), rule)
                for lo, hi, inc_lo, inc_hi in ((-180.0, -90.0, True, False), (90.0, 180.0, False, True)):
                    dots = region.corners_dots(lo, hi, inc_lo, inc_hi)
                    count += dots.count()
                    hits += [(name, e.bbox()) for _, e in zip(range(SAMPLES), self.flat(dots).each())]
            return {"count": count, "samples": [[n, self.box(b)] for n, b in hits[:SAMPLES]]}
        if kind == "single_cut":
            cut = self.region(rule["cut"])
            pair = (self.region(rule["below"]) & self.region(rule["above"])).merged()
            single = cut.interacting(pair.interacting(cut, 1, 1))
            single = self.excluded(single, rule)
            boxes = [p.bbox() for _, p in zip(range(SAMPLES), self.flat(single).each())]
            # A deep merge only merges inside a cell: a cut drawn in more than
            # one cell (or twice) stays several shapes. Count the mask.
            started = time.perf_counter()
            # A fresh flat region: a flattened copy of a merged deep region keeps
            # its "merged" state, so merging the copy itself is a no-op.
            total = self.pya.Region(list(self.flat(cut).each())).merged().count() if self.dss else cut.count()
            return {"count": single.count(), "total_cuts": total,
                    "total_cuts_seconds": round(time.perf_counter() - started, 2),
                    "samples": [self.box(b) for b in boxes]}
        if kind in ("min_width_usage", "min_space_usage"):
            region = self.excluded(self.region(rule["layer"]), rule)
            check = region.width_check if kind == "min_width_usage" else region.space_check
            pairs = check(self.um(rule["value"]), False, self.pya.Region.Projection)
            sites, length = self.violation_sites(pairs)
            return {"count": sites.count(), "run_length_um": round(length * self.dbu, 3),
                    "samples": [self.box(p.bbox()) for _, p in zip(range(SAMPLES), sites.each())]}
        if kind == "non_rect_gate":
            gate = self.region(rule["poly"]) & self.region(rule["active"])
            gate = self.excluded(gate.merged(), rule)
            odd = gate.non_rectangles()
            boxes = [p.bbox() for _, p in zip(range(SAMPLES), self.flat(odd).each())]
            return {"count": odd.count(), "total_gates": gate.count(),
                    "samples": [self.box(b) for b in boxes]}
        raise ValueError(f"unknown rule kind: {kind}")


def expand(table, variant):
    """The rule rows for one PDK variant. The variant names its metal stack
    (bottom to top) and top-metal option; ``"metals"`` in a rule's layer list
    stands for that stack, a ``minimum`` table gives the manual's minimum per
    routing metal and per top-metal option, and a ``single_cut`` rule is
    expanded to every cut layer of the stack."""
    stack = table["variants"].get(variant)
    if stack is None:
        raise ValueError(f"variant {variant!r} is not in the rule table "
                         f"(known: {sorted(table['variants'])})")
    metals = stack["metals"]
    rows = []
    for rule in table["rules"]:
        kind = rule["kind"]
        if kind in ("off_angle", "acute_corner"):
            layers = [n for name in rule["layers"] for n in (metals if name == "metals" else [name])]
            rows.append({**rule, "layers": layers})
        elif kind in ("min_width_usage", "min_space_usage"):
            for metal in metals:
                minimum = rule["minimum"]["top"][stack["top"]] if metal == metals[-1] \
                    else rule["minimum"][metal]
                rows.append({**rule, "id": f"{rule['id']}:{metal}", "layer": metal,
                             "manual_minimum": minimum,
                             "value": round(minimum * rule["factor"], 4)})
        elif kind == "single_cut":
            below = [rule["contact_below"]] + [[metal] for metal in metals[:-1]]
            for cut, lower, upper in zip(stack["cuts"], below, metals):
                rows.append({**rule, "id": f"{rule['id']}:{cut}", "cut": cut,
                             "below": lower, "above": upper})
        else:
            rows.append(dict(rule))
    return rows


def run(gds, table, variant, cell=None, mode="deep", threads=1):
    pya = _pya()
    layout = pya.Layout()
    layout.read(gds)
    tops = layout.top_cells()
    top = layout.cell(cell) if cell and layout.cell(cell) is not None else tops[0] if len(tops) == 1 else None
    if top is None:
        return {"verdict": "ERROR", "error": f"top cell {cell!r} not found among {[c.name for c in tops]}"}
    engine = Engine(pya, layout, top, table, deep=mode == "deep", threads=threads)
    rows = []
    for rule in expand(table, variant):
        started = time.perf_counter()
        measured = engine.measure(rule)
        measured["seconds"] = round(time.perf_counter() - started, 2)
        rows.append({key: rule[key] for key in ("id", "clause", "text", "kind", "layer", "cut", "below", "above",
                                                  "value", "manual_minimum")
                     if key in rule} | measured)
    shapes = {name: engine.region(name).count() for name in table.get("report_layers", [])}
    return {"verdict": "MEASURED", "gds": gds, "top_cell": top.name, "pdk": table["pdk"],
            "variant": variant, "mode": mode, "manual": table["manual"], "rules": rows,
            "not_coded": table.get("not_coded", []), "layer_shapes": shapes}


def main():
    gds, rules, out = (os.environ.get(k) for k in ("DFMRR_GDS", "DFMRR_RULES", "DFMRR_OUT"))
    if not gds or not rules or not out:
        sys.stderr.write("dfm_recommended: set DFMRR_GDS, DFMRR_RULES and DFMRR_OUT.\n")
        return 2
    with open(rules) as handle:
        table = json.load(handle)
    try:
        result = run(gds, table, os.environ.get("DFMRR_VARIANT", ""), os.environ.get("DFMRR_CELL") or None,
                     os.environ.get("DFMRR_MODE", "deep"), int(os.environ.get("DFMRR_THREADS", "1")))
    except ValueError as exc:
        result = {"verdict": "ERROR", "error": str(exc)}
    with open(out, "w") as handle:
        json.dump(result, handle, indent=2)
        handle.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "rules"}))
    for row in result.get("rules", []):
        print(f"{row['id']}: {row['count']}")
    return 0 if result["verdict"] == "MEASURED" else 3


if __name__ == "__main__":
    sys.exit(main())
