import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import klayout_fill_trim as trim

pya = pytest.importorskip("pya")

DRAWN, FILL = (71, 20), (71, 28)
WINDOW, STEP = 70.0, 7.0          # um; one window covers the whole 70 um test die


def build(path, *, fill_rows=20, circuit_um2=1400.0, shared=False, extra_topup=False):
    """A 70 x 70 um die: circuit metal, a generator-style fill tree and optional top-up array."""
    layout = pya.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("unit")
    drawn, fill = layout.layer(*DRAWN), layout.layer(*FILL)
    top.shapes(layout.layer(235, 4)).insert(pya.Box(0, 0, 70000, 70000))   # die boundary
    top.shapes(drawn).insert(pya.Box(0, 0, 70000, int(circuit_um2 / 70 * 1000)))   # circuit strap
    pattern = layout.create_cell("unit_fill_pattern")
    tile = layout.create_cell("unit_fill_pattern_0_0")
    for row in range(fill_rows):
        for column in range(20):
            x, y = 1000 + column * 3400, 25000 + row * 2200
            tile.shapes(fill).insert(pya.Box(x, y, x + 2000, y + 1000))
    pattern.insert(pya.CellInstArray(tile.cell_index(), pya.Trans()))
    top.insert(pya.CellInstArray(pattern.cell_index(), pya.Trans()))
    if extra_topup:
        cell = layout.create_cell("unit_topup_met4")
        square = layout.create_cell("unit_topup_met4_square")
        square.shapes(fill).insert(pya.Box(0, 0, 500, 500))
        # Clear of the strap (y < 20 um) and of the pattern rows (y >= 25 um).
        cell.insert(pya.CellInstArray(square.cell_index(), pya.Trans(pya.Vector(1000, 21000)),
                                      pya.Vector(1000, 0), pya.Vector(0, 1000), 10, 3))
        top.insert(pya.CellInstArray(cell.cell_index(), pya.Trans()))
    if shared:
        circuit = layout.create_cell("unit_core")
        circuit.insert(pya.CellInstArray(tile.cell_index(), pya.Trans()))
        top.insert(pya.CellInstArray(circuit.cell_index(), pya.Trans()))
    layout.write(str(path))


def region(path, layer, cell_name="unit"):
    layout = pya.Layout()
    layout.read(str(path))
    index = layout.find_layer(*layer)
    if index is None:
        return pya.Region()
    return pya.Region(layout.cell(cell_name).begin_shapes_rec(index)).merged()


def density(path):
    metal = region(path, DRAWN) + region(path, FILL)
    return metal.merged().area() / (70000 * 70000)


def run(tmp_path, monkeypatch, measured, *, max_pct=60, gds="in.gds", tile=(0, 0),
        extent_um=None, density_rounding=0.0):
    config = {"layers": [{"name": "met4", "layer": list(DRAWN), "fill_datatype": FILL[1],
                          "window_um": [WINDOW, WINDOW], "step_um": STEP,
                          "windows": [{"tile": list(tile) if tile is not None else None,
                                       "density": measured, "max_pct": max_pct}]}]}
    if extent_um is not None:
        config["extent_um"] = extent_um
        config["density_rounding"] = density_rounding
    paths = {"cfg": tmp_path / "cfg.json", "out": tmp_path / "out.gds", "rep": tmp_path / "rep.json"}
    paths["cfg"].write_text(json.dumps(config))
    for key, value in (("TRIM_GDS", tmp_path / gds), ("TRIM_CONFIG", paths["cfg"]),
                       ("TRIM_OUT", paths["out"]), ("TRIM_REPORT", paths["rep"])):
        monkeypatch.setenv(key, str(value))
    monkeypatch.setenv("TRIM_CELL", "unit")
    trim.main()
    return paths["out"], json.loads(paths["rep"].read_text())


@pytest.mark.parametrize("tile", [(0, 0), None])
def test_trim_gives_back_only_fill_until_the_window_meets_its_maximum(tmp_path, monkeypatch, tile):
    build(tmp_path / "in.gds", extra_topup=True)
    before = density(tmp_path / "in.gds")
    assert before > 0.40
    # The native check measured this window 3 points over a maximum set just below it.
    maximum = round(before * 100) - 3
    out, report = run(tmp_path, monkeypatch, before, max_pct=maximum, tile=tile)
    after = density(out)
    assert after <= maximum / 100 and after > maximum / 100 - 0.01
    # Circuit metal is untouched; only fill was removed.
    assert (region(out, DRAWN) ^ region(tmp_path / "in.gds", DRAWN)).is_empty()
    removed = region(tmp_path / "in.gds", FILL) - region(out, FILL)
    assert not removed.is_empty() and (region(out, FILL) - region(tmp_path / "in.gds", FILL)).is_empty()
    (layer,) = report["layers"]
    assert layer["windows"][0]["enough"] is True and layer["removed_polygons"] > 0
    assert report["fill_cells"] == ["unit_fill_pattern", "unit_topup_met4"]


def test_window_at_or_below_its_maximum_keeps_all_fill(tmp_path, monkeypatch):
    build(tmp_path / "in.gds")
    before = density(tmp_path / "in.gds")
    out, report = run(tmp_path, monkeypatch, before, max_pct=100)
    assert report["layers"][0]["removed_polygons"] == 0
    assert (region(out, FILL) ^ region(tmp_path / "in.gds", FILL)).is_empty()


def test_circuit_metal_alone_over_the_maximum_cannot_be_trimmed_away(tmp_path, monkeypatch):
    build(tmp_path / "in.gds", fill_rows=1, circuit_um2=4200.0)    # 60 % strap + a little fill
    before = density(tmp_path / "in.gds")
    out, report = run(tmp_path, monkeypatch, before, max_pct=50)
    (window,) = report["layers"][0]["windows"]
    assert window["enough"] is False                       # all fill given back, still over
    assert region(out, FILL).is_empty()
    assert (region(out, DRAWN) ^ region(tmp_path / "in.gds", DRAWN)).is_empty()


def test_fill_cell_shared_with_circuit_is_refused_and_writes_no_layout(tmp_path, monkeypatch):
    build(tmp_path / "in.gds", shared=True)
    out, report = run(tmp_path, monkeypatch, 0.7, max_pct=50)
    assert "also used by circuit cell" in report["refused"] and not out.exists()


def test_layout_without_step_fill_is_refused(tmp_path, monkeypatch):
    layout = pya.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("unit")
    top.shapes(layout.layer(*DRAWN)).insert(pya.Box(0, 0, 70000, 70000))
    layout.write(str(tmp_path / "in.gds"))
    out, report = run(tmp_path, monkeypatch, 1.0, max_pct=60)
    assert report["refused"] == "no fill cells are placed under the top" and not out.exists()


def test_a_second_round_trims_the_earlier_trim_cell(tmp_path, monkeypatch):
    build(tmp_path / "in.gds")
    before = density(tmp_path / "in.gds")
    first, _ = run(tmp_path, monkeypatch, before, max_pct=round(before * 100) - 2)
    (tmp_path / "round1.gds").write_bytes(first.read_bytes())
    middle = density(tmp_path / "round1.gds")
    second, report = run(tmp_path, monkeypatch, middle, max_pct=round(middle * 100) - 2, gds="round1.gds")
    assert density(second) <= (round(middle * 100) - 2) / 100
    assert any(name.startswith("unit_filltrim_") for name in report["fill_cells"])


@pytest.mark.parametrize("rounded_to_limit", [False, True])
def test_trim_uses_native_extent_for_a_window_above_the_first_row(tmp_path, monkeypatch,
                                                                   rounded_to_limit):
    path = tmp_path / "in.gds"
    layout = pya.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("unit")
    # The stream includes geometry below and to the left of the checker extent.
    top.shapes(layout.layer(235, 4)).insert(pya.Box(-10000, -15000, 85000, 85000))
    strap_end = 61870 if rounded_to_limit else 62000
    top.shapes(layout.layer(*DRAWN)).insert(pya.Box(5000, 20000, 75000, strap_end))
    pattern = layout.create_cell("unit_fill_pattern")
    index = layout.layer(*FILL)
    outside = pya.Box(6000, 10000, 16000, 11000)
    inside = pya.Box(6000, 70000, 16000, 71000)
    for shape in (outside, inside):
        pattern.shapes(index).insert(shape)
    top.insert(pya.CellInstArray(pattern.cell_index(), pya.Trans()))
    layout.write(str(path))

    measured = 0.600 if rounded_to_limit else 2950 / 4900
    out, report = run(tmp_path, monkeypatch, measured, tile=(0, 1),
                      extent_um=[5, 5, 75, 85], density_rounding=0.0005)
    assert (region(out, FILL) ^ pya.Region(outside)).is_empty()
    assert (region(out, DRAWN) ^ region(path, DRAWN)).is_empty()
    assert report["layers"][0]["windows"][0]["enough"] is True
