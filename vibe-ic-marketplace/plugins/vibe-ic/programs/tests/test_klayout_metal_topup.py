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
