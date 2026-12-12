"""Loading a prepared Step 70 round (millions of long-lived objects) does not collect garbage while it loads."""
import gc
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_shards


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
