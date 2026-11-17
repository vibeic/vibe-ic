import json

import pytest

kdb = pytest.importorskip("klayout.db")
pytest.importorskip("librelane")

import handoff_lint


def _staircase(steps):
    """A closed staircase outline: every corner turns, so no point is collinear."""
    pts = [kdb.Point(0, 0)]
    for i in range(steps):
        pts += [kdb.Point(100 * i, 100 * (i + 1)), kdb.Point(100 * (i + 1), 100 * (i + 1))]
    pts.append(kdb.Point(100 * steps, 0))
    return kdb.Polygon(pts)


def _write(path, polygon):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(8, 0)).insert(polygon)
    options = kdb.SaveLayoutOptions()
    options.gds2_max_vertex_count = 8191
    options.write_context_info = False
    layout.write(str(path), options)
    back = kdb.Layout()
    back.read(str(path))
    return max(s.polygon.num_points() for s in back.top_cell().shapes(back.layer(8, 0)).each())


def test_ihp_vertex_limit_catches_a_polygon_over_8000_vertices(tmp_path):
    seeded, clean = tmp_path / "seeded.gds", tmp_path / "clean.gds"
    assert _write(seeded, _staircase(4050)) > 8000
    assert _write(clean, _staircase(100)) <= 8000
    limit = json.loads(handoff_lint.RULES.read_text())["providers"]["ihp"]["limits"]["max_vertices"]
    results = {}
    for name, gds in (("seeded", seeded), ("clean", clean)):
        out = handoff_lint.lint(gds, "IHP", None, None, tmp_path / name, top="TOP")
        results[name] = next(i for i in out["items"] if i["item"] == "max_vertices")
    assert results["seeded"]["status"] == "FAIL" and results["seeded"]["value"] > limit == results["seeded"]["limit"]
    assert results["clean"]["status"] == "PASS"
