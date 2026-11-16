import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pya = pytest.importorskip("pya")
pytest.importorskip("librelane")
from librelane.state import DesignFormat
from sealring.latchup_abstract import matching_views


@pytest.mark.parametrize("change,expected", [
    ("none", True), ("outside", True), ("inside", False),
    ("layer", False), ("abstract_collision", False),
])
def test_only_identical_vendor_hierarchy_selects_native_views(tmp_path, change, expected):
    helper = tmp_path / "pdk/process/libs.tech/magic/seal_ring_generator"
    helper.mkdir(parents=True)
    (helper / "native_sealring.py").write_text("# installed PDK provider\n")
    reference = pya.Layout()
    reference.dbu = 0.001
    top = reference.create_cell("vendor_seal")
    leaf = reference.create_cell("raw_mask")
    leaf.shapes(reference.layer(11, 20)).insert(pya.Box(0, 0, 100, 100))
    top.insert(pya.CellInstArray(leaf.cell_index(), pya.Trans()))
    layout = pya.Layout()
    layout.dbu = reference.dbu
    seal = layout.create_cell(top.name)
    seal.copy_tree(top)
    chip = layout.create_cell("chip")
    chip.insert(pya.CellInstArray(seal.cell_index(), pya.Trans()))
    if change == "inside":
        layout.cell("raw_mask").shapes(layout.layer(11, 20)).insert(pya.Box(100, 0, 101, 100))
    elif change == "layer":
        seal.shapes(layout.layer(12, 20)).insert(pya.Box(0, 0, 1, 1))
    elif change == "outside":
        chip.shapes(layout.layer(12, 20)).insert(pya.Box(500, 500, 510, 510))
    elif change == "abstract_collision":
        own = layout.create_cell("vendor_seal_abstract")
        own.shapes(layout.layer(12, 20)).insert(pya.Box(500, 500, 510, 510))
        chip.insert(pya.CellInstArray(own.cell_index(), pya.Trans()))
    source = tmp_path / "chip.gds"
    layout.write(str(source))
    original = source.read_bytes()

    def provider(argv, *, cwd, log_to):
        target = Path(argv[4])
        target.mkdir()
        reference.write(str(target / "vendor.gds"))
        for name in ("vendor_seal", "vendor_seal_abstract"):
            (target / (name + ".mag")).write_text("PDK supplied view\n")

    step = SimpleNamespace(step_dir=str(tmp_path), run_subprocess=provider,
                           config={"PDK_ROOT": str(tmp_path / "pdk"), "PDK": "process",
                                   "DIE_AREA": [0, 0, 10, 10]})
    views = matching_views(step, {DesignFormat.GDS: str(source)})
    assert bool(views) is expected
    receipt = json.loads((tmp_path / "seal_identity.json").read_text())
    assert receipt["identical"] is expected
    assert source.read_bytes() == original
    if expected:
        assert [Path(p).stem for p in views] == ["vendor_seal_abstract", "vendor_seal"]
        assert all(Path(p).read_text() == "PDK supplied view\n" for p in views)


def test_no_declared_size_keeps_full_checking(tmp_path):
    step = SimpleNamespace(step_dir=str(tmp_path), config={"PDK_ROOT": str(tmp_path), "PDK": "process"})
    assert matching_views(step, {}) == []
