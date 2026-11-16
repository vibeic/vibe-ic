"""Native synthetic geometry must retain precision through fill promotion."""
import sys
from pathlib import Path

import pytest

pya = pytest.importorskip("pya")
PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
sys.path.insert(0, str(PROGRAMS / "metal_fill"))
import metal_fill as mf
import metal_fill_emit as emit


@pytest.mark.parametrize("width,windowed,promotes", [
    (299960, False, False),
    (300000, False, True),
    (300040, False, True),
    (299960, True, False),
    (300000, True, True),
])
def test_native_geometry_promotion(tmp_path, width, windowed, promotes):
    layout = pya.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    layer = layout.layer(1, 0)
    top.shapes(layer).insert(pya.Box(0, 0, width, 1000000))
    if windowed:
        top.shapes(layer).insert(pya.Box(1000000, 0, 1400000, 1000000))
    bbox = pya.Box(0, 0, 2000000 if windowed else 1000000, 1000000)
    layout.write(str(tmp_path / "fixture.gds"))
    spec = {"name": "metal1", "layer": [1, 0], "fill_datatype": 1,
            "target": 0.35, "max": 0.70, "space": 1.0, "width": 1.0,
            "_bbox": bbox, "_keepout": pya.Region(bbox), "_floor": 0.30}
    # Full keepout fixes the geometry; no placement or benchmark rerun occurs.
    report = mf.fill_layer(layout, top, spec,
                           1000000 if windowed else None, 0, None, 1)
    config = {"layers": [{"name": "metal1", "target": 0.35}],
              "_derivation": {"density_floor_pct": 30.0}}
    promotion = emit._clears_foundry_floor(
        {"verdict": "PARTIAL", "layers": [report]}, config)
    assert emit._is_monotone_improvement({"layers": [report]}) is None
    assert (promotion is not None) == promotes
    assert report["worst_window_after"] == width / 1000000
    assert report["density_after"] == ((width + 400000) / 2000000
                                        if windowed else width / 1000000)
