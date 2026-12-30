import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import klayout_metal_topup as topup


def test_square_meets_minimum_width_and_area_on_grid():
    # 0.14um width, 0.083um2 area, 5nm grid, 1nm dbu: sqrt(83000) = 288.1 -> 290.
    assert topup.square_side(140, 83000, 5) == 290
    assert topup.square_side(400, 83000, 5) == 400


def test_window_boxes_follow_native_tile_origin_and_clip_to_extent():
    boxes = topup.window_boxes((10, 20, 1000, 900), [(0, 0), (3, 1)], (700, 700), 70)
    assert boxes == [(10, 20, 710, 720), (220, 90, 920, 790)]
    assert topup.window_boxes((0, 0, 750, 750), [(1, 1)], (700, 700), 70) == [(70, 70, 750, 750)]


def test_phases_stay_on_grid():
    assert topup.phases(435, 5) == [(0, 0), (220, 0), (0, 220), (220, 220)]


@pytest.mark.parametrize("left", [0, 5, None])
def test_fill_is_legal_at_minimum_rules_and_keeps_wide_metal_clearance(tmp_path, monkeypatch, left):
    pya = pytest.importorskip("pya")
    layout = pya.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("unit")
    # An unrelated shape below the die must not move the density windows.
    top.shapes(layout.layer(100, 0)).insert(pya.Box(0, -10000, 100, -9900))
    drawn = layout.layer(69, 20)
    old_fill = layout.layer(69, 99)
    for y in range(0, 60000, 1000):                      # narrow routes, 0.14um wide
        top.shapes(drawn).insert(pya.Box(0, y, 60000, y + 140))
    top.shapes(drawn).insert(pya.Box(30000, 0, 34000, 60000))   # 4um wide strap
    top.shapes(old_fill).insert(pya.Box(5000, 5300, 7000, 5700))
    config = {"mfg_grid_um": 0.005, "layers": [{
        "name": "met2", "layer": [69, 20], "fill_datatype": 99, "width_um": 0.14,
        "area_um2": 0.0676, "space_um": 0.14, "wide_spacing_um": [[3.0, 0.28]],
        "extent_um": [left, -8, 90, 80],
        "die_um": [0, 0, 60, 60], "tiles": [[0, 0]], "window_um": [70, 70], "step_um": 7,
        "keepout_boxes_um": [[40, 40, 50, 50]]}]}
    if left is None:
        config["layers"][0]["extent_um"] = None
        top.shapes(layout.layer(100, 0)).insert(pya.Box(-20000, 0, -19900, 100))
    paths = {name: tmp_path / name for name in ("in.gds", "cfg.json", "out.gds", "report.json")}
    layout.write(str(paths["in.gds"]))
    paths["cfg.json"].write_text(json.dumps(config))
    for key, name in (("TOPUP_GDS", "in.gds"), ("TOPUP_CONFIG", "cfg.json"),
                      ("TOPUP_OUT", "out.gds"), ("TOPUP_REPORT", "report.json")):
        monkeypatch.setenv(key, str(paths[name]))
    monkeypatch.setenv("TOPUP_CELL", "unit")
    topup.main()
    report = json.loads(paths["report.json"].read_text())["layers"][0]
    assert report["squares"] > 0 and report["zone_coverage_added"] > 0

    result = pya.Layout()
    result.read(str(paths["out.gds"]))
    cell = result.cell("unit")
    region = lambda dt: pya.Region(cell.begin_shapes_rec(result.find_layer(69, dt))).merged()
    circuit = region(20)
    added = region(99) - pya.Region(pya.Box(5000, 5300, 7000, 5700))
    existing = region(99) & pya.Region(pya.Box(5000, 5300, 7000, 5700))
    assert not added.is_empty() and added.bbox().bottom >= 0
    assert added.bbox().left >= (left or 0) * 1000
    assert added.bbox().right <= (50000 if left is None else 60000)
    assert added.width_check(140).is_empty()
    assert added.space_check(140).is_empty()
    assert all(polygon.area() >= 67600 for polygon in added.each())
    assert added.separation_check(circuit, 140).is_empty()
    assert added.separation_check(existing, 140).is_empty()
    wide = circuit.sized(-1999).sized(1999)
    assert added.separation_check(wide, 280).is_empty()
    assert (added & pya.Region(pya.Box(40000, 40000, 50000, 50000))).is_empty()
    assert all(point.x % 5 == 0 and point.y % 5 == 0
               for polygon in added.each() for point in polygon.each_point_hull())


def test_room_cuts_fall_in_the_lattice_gap():
    cuts = topup.cut_positions(-1000, 5000, 220, 435, 290, 4)
    # A square spans [220 + k*435, 510 + k*435]; every cut sits on a square's right edge.
    assert cuts[0] < -1000 + 435 * 4 and all((cut - 220) % 435 == 290 for cut in cuts)


def test_def_die_area_keeps_original_vertices_for_fill(tmp_path):
    from librelane_contract import _def_die_area, _def_die_points
    path = tmp_path / "neutral.def"
    points = [(0, 0), (10000, 0), (10000, 5000),
              (5000, 5000), (5000, 10000), (0, 10000)]
    path.write_text("UNITS DISTANCE MICRONS 1000 ;\nDIEAREA " +
                    " ".join(f"( {x} {y} )" for x, y in points) + " ;\n")
    # Legacy bbox consumers remain unchanged; a bbox alone wrongly admits (7,7).
    assert _def_die_area(path) == [0, 0, 10, 10]
    original, units = _def_die_points(path)
    assert original == points and units == 1000
    boxes = topup.die_region_boxes({"die_polygon": {"points": original, "units_per_um": units}}, .001)
    assert boxes == [(0, 0, 5000, 10000), (5000, 0, 10000, 5000)]
    assert not any(l <= 7000 < r and b <= 7000 < t for l,b,r,t in boxes)
    assert any(l <= 2000 < r and b <= 7000 < t for l,b,r,t in boxes)
    assert any(l <= 7000 < r and b <= 2000 < t for l,b,r,t in boxes)


@pytest.mark.parametrize("points,expected", [
    ([[-100, 200], [81000, 78000]], [(-100, 200, 81000, 78000)]),
    ([[81000, 78000], [-100, 200]], [(-100, 200, 81000, 78000)]),
    ([[0, 0], [0, 10000], [5000, 10000], [5000, 5000], [10000, 5000], [10000, 0]],
     [(0, 0, 5000, 10000), (5000, 0, 10000, 5000)]),
])
def test_exact_die_rectangle_and_reversed_polygon(points, expected):
    assert topup.die_region_boxes({"die_polygon": {"points": points, "units_per_um": 1000}}, .001) == expected


@pytest.mark.parametrize("points,scale,dbu", [
    ([[0, 0], [1000, 1000]], 1000, .003),  # one corner off the GDS grid
    ([[0, 0], [1000, 0], [500, 1000], [0, 1000]], 1000, .001),  # diagonal
    ([[0, 0], [1000, 0], [1000, 1000], [0, 1000], [0, 500],
      [1500, 500], [1500, 1500], [0, 1500]], 1000, .001),  # self-crossing
    ([[0, 0], [0, 1000]], 1000, .001),  # degenerate
    ([[0, 0], [1000, 1000]], 0, .001),  # invalid units
])
def test_unsupported_die_geometry_refuses_new_fill(points, scale, dbu):
    with pytest.raises(ValueError, match="DIEAREA"):
        topup.die_region_boxes({"die_polygon": {"points": points, "units_per_um": scale}}, dbu)


@pytest.mark.parametrize("whole_die", [False, True])
def test_native_fill_stays_in_l_shaped_die_not_bbox(whole_die):
    pya = pytest.importorskip("pya")
    layout = pya.Layout()
    layout.dbu = .001
    top = layout.create_cell("unit")
    # Deliberately put an unrelated original shape in the missing notch.
    extra = pya.Box(7000, 7000, 7100, 7100)
    top.shapes(layout.layer(100, 0)).insert(extra)
    points = [[0, 0], [10000, 0], [10000, 5000], [5000, 5000], [5000, 10000], [0, 10000]]
    spec = {"name":"met2", "layer":[69,20], "fill_datatype":99,
            "width_um":.14,"area_um2":.0676,"space_um":.14,
            "die_um":[0,0,10,10], "die_polygon":{"points":points,"units_per_um":1000},
            "extent_um":[0,0,10,10],"whole_die":whole_die,
            "tiles":[[0,0]],"window_um":[10,10],"step_um":10}
    report = topup.fill_layer(layout, top, spec, 5)
    added = pya.Region(top.begin_shapes_rec(layout.find_layer(69,99))).merged()
    die = pya.Region(pya.Polygon([pya.Point(*pt) for pt in points]))
    assert report["squares"] > 0 and not added.is_empty()
    assert (added - die).is_empty()
    assert not (added & pya.Region(pya.Box(0,5000,5000,10000))).is_empty()
    assert not (added & pya.Region(pya.Box(5000,0,10000,5000))).is_empty()
    assert (pya.Region(top.begin_shapes_rec(layout.find_layer(100,0))) ^
            pya.Region(extra)).is_empty()
    assert added.width_check(140).is_empty() and added.space_check(140).is_empty()


@pytest.mark.parametrize("x,y", [(100, 0), (0, 300), (300, 100), (50, 150), (350, 250)])
def test_off_phase_room_accepts_legal_square(x, y):
    pya = pytest.importorskip("pya")
    layout = pya.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("unit")
    # A narrow opening between keepouts fits one minimum square on grid.
    spec = {"name": "metal", "layer": [10, 20], "fill_datatype": 99,
            "width_um": .14, "area_um2": .0676, "space_um": .14,
            "die_um": [0, 0, 1, 1], "whole_die": True,
            "keepout_boxes_um": [[l / 1000, b / 1000, r / 1000, t / 1000]
                                 for l, b, r, t in [(0, 0, x, 1000), (0, 0, 1000, y),
                                                     (x + 260, 0, 1000, 1000),
                                                     (0, y + 260, 1000, 1000)]
                                 if l < r and b < t]}
    report = topup.fill_layer(layout, top, spec, 5)
    assert report["squares"] == 1
    placed = pya.Region(top.begin_shapes_rec(layout.find_layer(10, 99)))
    assert placed.bbox() == pya.Box(x, y, x + 260, y + 260)
