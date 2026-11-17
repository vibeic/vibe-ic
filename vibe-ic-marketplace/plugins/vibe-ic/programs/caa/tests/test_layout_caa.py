"""Closed-form geometry and direction controls; execute on the stock image."""
import importlib.util
from pathlib import Path

import pytest

pya = pytest.importorskip('pya')
spec = importlib.util.spec_from_file_location('layout_caa', Path(__file__).parents[1] / 'layout_caa.py')
caa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(caa)


CFG = {'metals': [{'name': 'm1', 'layer': [1, 0]}, {'name': 'm2', 'layer': [3, 0]}],
       'vias': [{'name': 'v1', 'layer': [2, 0], 'bottom': 'm1', 'top': 'm2'}],
       'diameters_um': [.1, .5, 1., 1.5, 2.]}


def layout_file(tmp_path, name, m1=(), m2=(), cuts=()):
    layout = pya.Layout()
    layout.dbu = .001
    cell = layout.create_cell('top')
    for layer, boxes in [(1, m1), (2, cuts), (3, m2)]:
        for box in boxes:
            cell.shapes(layout.layer(layer, 0)).insert(pya.DBox(*box))
    path = tmp_path / f'{name}.gds'
    layout.write(str(path))
    return path


def row(report, layer, defect):
    return next(r for r in report['layers'] if r['layer'] == layer and r['defect_type'] == defect)


def area(report, layer, defect, diameter):
    return next(r['critical_area_um2'] for r in row(report, layer, defect)['per_diameter']
                if r['diameter_um'] == diameter)


def test_short_parallel_rails_closed_form_and_spacing_control(tmp_path):
    cfg = dict(CFG, window_um=[1, -3, 9, 3])
    close = caa.run(layout_file(tmp_path, 'close', [(0, -1, 10, 0), (0, 1, 10, 2)]), cfg)
    wide = caa.run(layout_file(tmp_path, 'wide', [(0, -1, 10, 0), (0, 1.5, 10, 2.5)]), cfg)
    assert area(close, 'm1', 'short', 1.) == 0
    assert area(close, 'm1', 'short', 1.5) == pytest.approx(8 * .5)
    assert area(wide, 'm1', 'short', 1.5) == 0
    assert row(wide, 'm1', 'short')['weighted_critical_area_um2'] < row(close, 'm1', 'short')['weighted_critical_area_um2']


def test_metal_break_closed_form_and_narrow_wire_control(tmp_path):
    cfg = dict(CFG, window_um=[-3, -3, 13, 3])
    wide = caa.run(layout_file(tmp_path, 'wire', [(0, 0, 10, 1)]), cfg)
    narrow = caa.run(layout_file(tmp_path, 'narrow', [(0, 0, 10, .5)]), cfg)
    # Core generator [w/2,L-w/2] swept by residual radius (d-w)/2.
    assert area(wide, 'm1', 'open', 1.) == 0
    assert area(wide, 'm1', 'open', 1.5) == pytest.approx((10 + 1.5 - 2) * .5)
    assert area(narrow, 'm1', 'open', 1.5) > area(wide, 'm1', 'open', 1.5)


def test_redundant_via_group_complete_coverage_and_direction(tmp_path):
    landing = [(0, 0, 3, 1)]
    cfg = dict(CFG, window_um=[-3, -3, 6, 4])
    single = caa.run(layout_file(tmp_path, 'single', landing, landing, [(1, .4, 1.2, .6)]), cfg)
    double = caa.run(layout_file(tmp_path, 'double', landing, landing,
                                  [(1, .4, 1.2, .6), (1.4, .4, 1.6, .6)]), cfg)
    assert area(single, 'v1', 'via_open', 1.) == pytest.approx(.8 * .8)
    assert area(double, 'v1', 'via_open', 1.) == pytest.approx(.4 * .8)
    assert row(double, 'v1', 'via_open')['groups'] == 1
    assert row(double, 'v1', 'via_open')['grouped_cuts'] == 2
    assert row(double, 'v1', 'via_open')['weighted_critical_area_um2'] < row(single, 'v1', 'via_open')['weighted_critical_area_um2']


def test_same_net_does_not_short_itself(tmp_path):
    report = caa.run(layout_file(tmp_path, 'same', [(0, 0, 10, 1), (0, 2, 10, 3)],
                                [(0, 0, 1, 3)], [(0, 0, .2, .2), (0, 2, .2, 2.2)]), CFG)
    assert row(report, 'm1', 'short')['connected_nets'] == 1
    assert all(r['critical_area_um2'] == 0 for r in row(report, 'm1', 'short')['per_diameter'])


def test_diagonal_metal_does_not_claim_unmeasured_open_is_zero(tmp_path):
    path = layout_file(tmp_path, 'diagonal')
    layout = pya.Layout()
    layout.read(str(path))
    cell = layout.top_cell()
    cell.shapes(layout.layer(1, 0)).insert(pya.DPolygon([pya.DPoint(0, 0), pya.DPoint(1, 0),
                                                     pya.DPoint(2, 1), pya.DPoint(1, 1)]))
    layout.write(str(path))
    opened = row(caa.run(path, CFG), 'm1', 'open')
    assert opened['state'] == 'NOT_MEASURED'
    assert opened['weighted_critical_area_um2'] is None
    assert opened['non_rectilinear_edges'] > 0
    assert all(r['critical_area_um2'] is None for r in opened['per_diameter'])


def test_unlanded_cut_is_explicitly_not_measured(tmp_path):
    report = caa.run(layout_file(tmp_path, 'unlanded', cuts=[(0, 0, .2, .2)]), CFG)
    via = row(report, 'v1', 'via_open')
    assert via['state'] == 'NOT_MEASURED'
    assert via['ungrouped_cuts'] == 1
    assert via['weighted_critical_area_um2'] is None


def test_rectilinear_bend_does_not_claim_missing_corner_generators(tmp_path):
    path = layout_file(tmp_path, 'bend', [(0, 0, 10, 1), (9, 0, 10, 10)])
    opened = row(caa.run(path, CFG), 'm1', 'open')
    assert opened['state'] == 'NOT_MEASURED'
    assert opened['non_rectilinear_edges'] == 0
    assert opened['nonrectangular_polygons'] == 1
    assert opened['weighted_critical_area_um2'] is None


def test_inverse_cube_is_normalized_on_finite_range():
    assert caa.inverse_cube_average([(1, 7), (2, 7), (3, 7)]) == pytest.approx(7)
    # A(d)=d gives integral(1/d^2)/integral(1/d^3)=1.5 on [1,3].
    assert caa.inverse_cube_average([(1, 1), (2, 2), (3, 3)]) == pytest.approx(1.5)
