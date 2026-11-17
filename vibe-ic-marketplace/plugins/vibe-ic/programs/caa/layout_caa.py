#!/usr/bin/env python3
"""Per-layer critical-area observations on KLayout geometry.

The defect is an axis-aligned square of diameter d. Shorts use the overlap of
square-expanded geometries of different metal/via-connected nets. Via blocks
must contain the whole bounding rectangle of cuts sharing a metal landing.
Metal opens use rectilinear minimal-break generators between facing edges,
following Papadopoulou, ISPD 2000, sections 2 and 5:
https://www.inf.usi.ch/faculty/papadopoulou/publications/ispd00.pdf
This geometric open model ignores redundant electrical paths and non-conducting
branches. Nonrectangular metal opens are disclosed as NOT_MEASURED: facing-edge
generators alone do not cover corner and branch generators.

CAA_GDS, CAA_CONFIG, CAA_OUT and optional CAA_CELL select the inputs/output.
Config supplies metals [{name,layer}], vias [{name,layer,bottom,top}], and
strictly increasing diameters_um. No defect density or acceptance limit is
assumed. The inverse-cube weighting is normalized over the reported finite
sweep, with piecewise-linear interpolation and no extrapolated tail.
"""
from __future__ import annotations

import json
import math
import os
import sys


def inverse_cube_average(samples):
    """Integrate the piecewise-linear area against normalized 1/d^3."""
    total = 0.0
    for (x1, y1), (x2, y2) in zip(samples, samples[1:]):
        slope = (y2 - y1) / (x2 - x1)
        intercept = y1 - slope * x1
        total += intercept * (1 / x1 ** 2 - 1 / x2 ** 2) / 2 + slope * (1 / x1 - 1 / x2)
    normalization = (1 / samples[0][0] ** 2 - 1 / samples[-1][0] ** 2) / 2
    return total / normalization


def _regions(pya, layout, top, layers):
    regions = {}
    for layer in layers:
        index = layout.find_layer(*layer['layer'])
        regions[layer['name']] = (pya.Region(top.begin_shapes_rec(index)).merged()
                                 if index is not None else pya.Region())
    return regions


def _net_regions(pya, regions, cfg, top_name, dbu):
    l2n = pya.LayoutToNetlist(top_name, dbu)
    for name, region in regions.items():
        l2n.register(region, name)
        l2n.connect(region)
    for via in cfg['vias']:
        l2n.connect(regions[via['bottom']], regions[via['name']])
        l2n.connect(regions[via['name']], regions[via['top']])
    l2n.extract_netlist()
    circuit = l2n.netlist().circuit_by_name(top_name)
    nets = list(circuit.each_net()) if circuit is not None else []
    out = {}
    for layer in cfg['metals']:
        region = regions[layer['name']]
        out[layer['name']] = [shapes for net in nets
                              if not (shapes := l2n.shapes_of_net(net, region)).is_empty()]
    return out


def _short_region(pya, nets, radius):
    grown = pya.Region()
    pen = pya.Box(-radius, -radius, radius, radius)
    for region in nets:
        grown.insert(region.minkowski_sum(pen).merged())
    return grown.merged(2)


def _break_generators(pya, region, max_diameter):
    edges = region.edges()
    non_rectilinear = sum(edge.dx() != 0 and edge.dy() != 0 for edge in edges.each())
    generators = []
    for pair in region.width_check(max_diameter + 1, True, pya.Region.Square).each():
        first, second = pair.first, pair.second
        horizontal = first.dy() == second.dy() == 0
        vertical = first.dx() == second.dx() == 0
        if not horizontal and not vertical:
            continue
        a, b = first.bbox(), second.bbox()
        if horizontal:
            width = abs(a.bottom - b.bottom)
            lo, hi = max(a.left, b.left), min(a.right, b.right)
            if width and hi - lo >= width:
                generators.append((True, lo + width / 2, hi - width / 2,
                                   (a.bottom + b.bottom) / 2, width))
        else:
            width = abs(a.left - b.left)
            lo, hi = max(a.bottom, b.bottom), min(a.top, b.top)
            if width and hi - lo >= width:
                generators.append((False, lo + width / 2, hi - width / 2,
                                   (a.left + b.left) / 2, width))
    return generators, non_rectilinear


def _open_region(pya, generators, diameter):
    result = pya.Region()
    for horizontal, lo, hi, mid, width in generators:
        delta = (diameter - width) / 2
        if delta <= 0:
            continue
        bounds = (lo - delta, mid - delta, hi + delta, mid + delta)
        if not horizontal:
            bounds = bounds[1], bounds[0], bounds[3], bounds[2]
        result.insert(pya.Box(*(int(round(value)) for value in bounds)))
    return result.merged()


def _via_groups(pya, regions, via):
    cuts = regions[via['name']]
    landing = (regions[via['bottom']] & regions[via['top']]).merged()
    index = pya.Layout()
    cell = index.create_cell('cuts')
    shapes = cell.shapes(index.layer(1, 0))
    shapes.insert(cuts)
    groups, used = [], set()
    for polygon in landing.each():
        local = pya.Region(polygon)
        selected = []
        for shape in shapes.each_overlapping(polygon.bbox()):
            cut = shape.polygon
            if not (pya.Region(cut) & local).is_empty():
                selected.append(cut.bbox())
                used.add(tuple((cut.bbox().left, cut.bbox().bottom, cut.bbox().right, cut.bbox().top)))
        if selected:
            box = selected[0].dup()
            for item in selected[1:]:
                box += item
            groups.append(box)
    return groups, cuts.count(), len(used)


def _via_open_region(pya, groups, radius):
    result = pya.Region()
    for group in groups:
        left, bottom = group.right - radius, group.top - radius
        right, top = group.left + radius, group.bottom + radius
        if right > left and top > bottom:
            result.insert(pya.Box(left, bottom, right, top))
    return result.merged()


def _observation(name, defect_type, samples, **details):
    return dict(layer=name, defect_type=defect_type, state='OBSERVED',
                per_diameter=[dict(diameter_um=d, critical_area_um2=a) for d, a in samples],
                weighted_critical_area_um2=inverse_cube_average(samples), **details)


def run(gds, cfg, cell_name=None):
    import pya

    diameters = [float(value) for value in cfg['diameters_um']]
    if len(diameters) < 2 or any(not math.isfinite(d) or d <= 0 for d in diameters) or any(
            b <= a for a, b in zip(diameters, diameters[1:])):
        raise ValueError('diameters_um must contain at least two increasing positive finite values')
    layout = pya.Layout()
    layout.read(str(gds))
    top = layout.cell(cell_name) if cell_name else layout.top_cell()
    if top is None:
        raise ValueError('top cell not found')
    dbu = layout.dbu
    regions = _regions(pya, layout, top, cfg['metals'] + cfg['vias'])
    nets = _net_regions(pya, regions, cfg, top.name, dbu)
    window = (pya.Region(pya.Box(*(int(round(value / dbu)) for value in cfg['window_um'])))
              if cfg.get('window_um') else pya.Region(top.bbox()))
    rows = []
    for layer in cfg['metals']:
        name = layer['name']
        generators, diagonal = _break_generators(pya, regions[name], math.ceil(diameters[-1] / dbu))
        nonrectangular = sum(not polygon.is_box() for polygon in regions[name].each())
        short, opened = [], []
        for diameter in diameters:
            radius = int(round(diameter / (2 * dbu)))
            short.append((diameter, (_short_region(pya, nets[name], radius) & window).area() * dbu ** 2))
            opened.append((diameter, (_open_region(pya, generators, 2 * radius) & window).area() * dbu ** 2))
        rows.append(_observation(name, 'short', short, connected_nets=len(nets[name])))
        if nonrectangular:
            rows.append(dict(layer=name, defect_type='open', state='NOT_MEASURED',
                             reason='nonrectangular corner and branch generators are outside the facing-edge model',
                             non_rectilinear_edges=diagonal, nonrectangular_polygons=nonrectangular,
                             weighted_critical_area_um2=None,
                             observed_partial_weighted_critical_area_um2=inverse_cube_average(opened),
                             per_diameter=[dict(diameter_um=d, critical_area_um2=None,
                                                observed_partial_critical_area_um2=a) for d, a in opened]))
        else:
            rows.append(_observation(name, 'open', opened, minimal_break_generators=len(generators)))
    for via in cfg['vias']:
        groups, cuts, grouped = _via_groups(pya, regions, via)
        samples = [(d, (_via_open_region(pya, groups, int(round(d / (2 * dbu)))) & window).area() * dbu ** 2)
                   for d in diameters]
        row = _observation(via['name'], 'via_open', samples, cut_polygons=cuts,
                           grouped_cuts=grouped, ungrouped_cuts=cuts - grouped, groups=len(groups))
        if cuts != grouped:
            row.update(state='NOT_MEASURED', weighted_critical_area_um2=None,
                       reason='some cuts have no common lower/upper metal landing; samples cover grouped cuts only')
        rows.append(row)
    return dict(state='OBSERVED', gds=str(gds), top=top.name, dbu_um=dbu,
                defect_model='axis-aligned square of reported diameter',
                weighting=dict(law='normalized inverse_cube', range_um=[diameters[0], diameters[-1]],
                               interpolation='piecewise linear', tail='not extrapolated'),
                defect_density=None, yield_estimate=None,
                reason='Open PDKs publish no defect density; no yield estimate or acceptance verdict.',
                model_limits=['metal opens use geometric minimal breaks, not terminal or redundant-path connectivity',
                              'via cuts are grouped by a common lower/upper metal landing island',
                              'short connectivity includes only the configured metal/via stack'],
                layers=rows)


def main():
    output = os.environ.get('CAA_OUT')
    try:
        with open(os.environ['CAA_CONFIG'], encoding='utf8') as stream:
            cfg = json.load(stream)
        report = run(os.environ['CAA_GDS'], cfg, os.environ.get('CAA_CELL') or None)
        rc = 0
    except (KeyError, ValueError, OSError, RuntimeError) as error:
        report, rc = dict(state='NOT_MEASURED', reason=str(error)), 2
    text = json.dumps(report, indent=2) + '\n'
    if output:
        with open(output, 'w', encoding='utf8') as stream:
            stream.write(text)
    print(text)
    return rc


if __name__ == '__main__':
    sys.exit(main())
