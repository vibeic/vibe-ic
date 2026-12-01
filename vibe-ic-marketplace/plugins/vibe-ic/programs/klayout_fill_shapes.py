"""The routing-layer shapes metal_density_fill added: (layout after fill) minus (layout before fill).

Run by ``flow_fill_bound.grounded_fill_def`` in KLayout batch mode:

    klayout -b -r klayout_fill_shapes.py -rd pre=<before.gds> -rd post=<after.gds> -rd cell=<top>
            -rd routing=<json {gds layer number: DEF routing layer}> -rd out=<dir>

Writes <out>/fill_rects.tsv (DEF layer, x1, y1, x2, y2 in microns, one box per line) and
<out>/fill_stats.json (per GDS layer/datatype: shapes before, after, added, removed, added area).
Every GDS datatype of a routing layer counts (PDK fill uses its own datatype on the metal).
"""
import json

import pya

routing_map = {int(key): value for key, value in json.loads(open(routing).read()).items()}  # noqa: F821


def load(path):
    layout = pya.Layout()
    layout.read(path)
    top = layout.cell(cell)  # noqa: F821
    return layout, top if top is not None else layout.top_cell()


pre_layout, pre_top = load(pre)  # noqa: F821
post_layout, post_top = load(post)  # noqa: F821
dbu = post_layout.dbu
pre_index = {(pre_layout.get_info(i).layer, pre_layout.get_info(i).datatype): i for i in pre_layout.layer_indexes()}
stats = {"dbu_um": dbu, "layers": {}}
boxes = 0
with open(out + "/fill_rects.tsv", "w") as rects:  # noqa: F821
    for index in post_layout.layer_indexes():
        info = post_layout.get_info(index)
        after = pya.Region(post_top.begin_shapes_rec(index))
        key = (info.layer, info.datatype)
        before = pya.Region(pre_top.begin_shapes_rec(pre_index[key])) if key in pre_index else pya.Region()
        added, removed = after - before, before - after
        if not added.count() and not removed.count():
            continue
        layer = routing_map.get(info.layer)
        stats["layers"][f"{info.layer}/{info.datatype}"] = {
            "def_layer": layer, "before": before.count(), "after": after.count(),
            "added": added.count(), "removed": removed.count(), "added_area_um2": added.area() * dbu * dbu}
        if layer is None:
            continue
        for polygon in added.each():
            parts = [polygon] if polygon.is_box() else polygon.decompose_trapezoids()
            for part in parts:
                box = part.bbox()
                rects.write("%s\t%.4f\t%.4f\t%.4f\t%.4f\n" % (layer, box.left * dbu, box.bottom * dbu,
                                                             box.right * dbu, box.top * dbu))
                boxes += 1
stats["routing_rects"] = boxes
with open(out + "/fill_stats.json", "w") as handle:  # noqa: F821
    json.dump(stats, handle, indent=1)
