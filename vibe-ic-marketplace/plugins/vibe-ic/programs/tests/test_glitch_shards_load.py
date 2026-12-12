"""Loading a prepared Step 70 round (millions of long-lived objects) does not collect garbage while it loads."""
import gc
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_shards


def test_merge_reopens_the_design_sources_after_preparation_cleanup(tmp_path, monkeypatch):
    work = tmp_path / "prepare"
    sources = [work / "b/cell.spice", work / "a/cell.spice", work / "pad_cdl_cells.spice"]
    decks = [b".subckt inv A Y\n.ends\n", b".subckt inv B Y\n.ends\n", b".subckt pad A Y\n.ends\n"]
    for path, deck in zip(sources, decks):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(deck)
    tech = tmp_path / "pdk/libs.tech/ngspice"
    tech.mkdir(parents=True)
    settings = {"tech_dir": str(tech), "cell_sources": list(map(str, sources))}
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    shards.save({"settings": settings, "spice_available": True})
    work.rename(tmp_path / "gone")
    # A former path may already belong to another job, including the pad path.
    work.mkdir()
    sources[2].write_bytes(decks[0])
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "other"))
    restored = shards.load_for_merge()["settings"]
    assert restored["tech_dir"] == str(tech)
    assert [Path(p).read_bytes() for p in restored["cell_sources"]] == decks
    assert sources[2].read_bytes() == decks[0]
    assert not sources[0].exists()
    assert shards.load()["settings"] == settings


@pytest.mark.parametrize("replacement", ["", ".subckt other A Y\n.ends\n", ".subckt inv A"],
                         ids=["empty", "foreign", "partial"])
def test_merge_keeps_available_sources_and_does_not_guess_missing_files(tmp_path, monkeypatch, replacement):
    original = tmp_path / "gone/pdk/libs.ref/cell.spice"
    tech = tmp_path / "gone/pdk/libs.tech/ngspice"
    active = tmp_path / "other"
    monkeypatch.setenv("PDK_ROOT", str(active))
    cell = active / "pdk/libs.ref/cell.spice"
    cell.parent.mkdir(parents=True)
    cell.write_text(replacement)
    pad = tmp_path / "pad_cdl_cells.spice"
    pad.write_text(".subckt pad A Y\n.ends\n")
    settings = {"tech_dir": str(tech), "cell_sources": [str(original), str(pad)]}
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    shards.save({"settings": settings, "spice_available": True})  # a declared source is absent
    loaded = shards.load_for_merge()["settings"]
    assert loaded == settings
    with pytest.raises(FileNotFoundError) as error:
        glitch_shards.glitch.spice_views([{"supplies": {"VDD": 1.8, "VSS": 0}}],
                                        loaded["cell_sources"], tech, "VDD", "VSS", tmp_path)
    assert error.value.filename == str(original)


def test_a_prepared_round_loads_with_collection_paused_and_restores_it(tmp_path, monkeypatch):
    shards = glitch_shards.GlitchShards(tmp_path)
    shards.save({"analysed": [[1, 2, 3]], "settings": {"a": (1, 2)}})
    seen = []
    original = glitch_shards._PreparedData.load
    monkeypatch.setattr(glitch_shards._PreparedData, "load", lambda self: seen.append(gc.isenabled()) or original(self))
    assert gc.isenabled()
    assert shards.load() == {"analysed": [[1, 2, 3]], "settings": {"a": (1, 2)}}
    assert seen == [False] and gc.isenabled()
    gc.disable()
    try:
        shards.load()
        assert not gc.isenabled()  # a caller that had collection off keeps it off
    finally:
        gc.enable()


def test_pack_keeps_corner_number_and_shared_view_only(tmp_path):
    shards = glitch_shards.GlitchShards(tmp_path / "prepared")
    common = ("nominal",)
    data = {
        "analysed": [
            ("first", {}, [{"net": "ignored"}], [], common, None, {}),
            ("second", {}, [{"net": "requested"}, {"net": "holding_chord"}], [], common, None, {}),
        ],
        "settings": {"power": "vdd"},
    }
    shards.save(data)
    tier = shards.root / "tier2"
    tier.mkdir()
    selection = [[[0, 2]], [[0, 7]]]
    (tier / "cases.json").write_text(json.dumps(selection))
    place = shards.root / "views" / "0"
    place.mkdir(parents=True)
    (place / "files.json").write_text(json.dumps({"paths": ["cells.sp", "models.sp"], "ports": {}}))
    for name in ("cells.sp", "models.sp", ".spiceinit"):
        (place / name).write_text(name)

    shards.pack(tmp_path / "worker", [1])
    worker = glitch_shards.GlitchShards(tmp_path / "worker" / "1")
    loaded = worker.load()
    assert loaded["settings"] == data["settings"]
    assert loaded["analysed"][1] == data["analysed"][1]
    assert loaded["analysed"][0][2] == ()
    assert json.loads((worker.root / "tier2" / "cases.json").read_text()) == [[], [[0, 7]]]
    copied = worker._views(loaded["analysed"], common)[common][0]
    assert copied == worker.root / "views" / "0"
    assert (copied / ".spiceinit").read_text() == ".spiceinit"
    assert shards.load() == data
    assert json.loads((tier / "cases.json").read_text()) == selection
