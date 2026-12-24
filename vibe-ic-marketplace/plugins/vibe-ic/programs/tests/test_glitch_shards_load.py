"""Loading a prepared Step 70 round (millions of long-lived objects) does not collect garbage while it loads."""
import gc
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_shards


def test_spot_sources_preserve_order_and_generated_pad_after_cleanup(tmp_path):
    work = tmp_path / "prepare"
    paths = [work / "b/cell.spice", work / "a/cell.spice", work / "pad_cdl_cells.spice"]
    decks = [b".subckt inv A Y\n.ends\n", b".subckt inv B Y\n.ends\n", b".subckt pad A Y\n.ends\n"]
    for path, deck in zip(paths, decks):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(deck)
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    shards.save({"spice_available": True, "settings": {"cell_sources": list(map(str, paths))}})
    work.rename(tmp_path / "gone")
    work.mkdir()
    paths[-1].write_bytes(decks[0])
    assert [Path(p).read_bytes() for p in shards.spot_sources(shards.load())] == decks
    assert paths[-1].read_bytes() == decks[0]


def test_missing_source_at_preparation_cannot_be_replaced_by_a_later_file(tmp_path):
    source = tmp_path / "cell.spice"
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    shards.save({"spice_available": True, "settings": {"cell_sources": [str(source)]}})
    source.write_text(".subckt other A Y\n.ends\n")
    with pytest.raises(OSError, match="cell.spice"):
        shards.spot_sources(shards.load())


def test_a_round_saved_again_without_the_pdk_keeps_its_cells(tmp_path):
    source = tmp_path / "cell.spice"
    source.write_text("prepared")
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    shards.save({"spice_available": True, "settings": {"cell_sources": [str(source)]}})
    source.unlink()
    shards.save(shards.load())
    assert "cell_spice_error" not in shards.load()
    source.write_text("later")
    shards.save(shards.load())
    assert [Path(p).read_text() for p in shards.spot_sources(shards.load())] == ["prepared"]


def test_saving_again_with_a_later_file_does_not_lift_a_preparation_error(tmp_path):
    source = tmp_path / "cell.spice"
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    shards.save({"spice_available": True, "settings": {"cell_sources": [str(source)]}})
    source.write_text("later")
    shards.save(shards.load())
    with pytest.raises(OSError, match="cell.spice"):
        shards.spot_sources(shards.load())


@pytest.mark.parametrize("cells,level,complete,status", [
    (True, 0.15, False, "PASS"), (False, 0.15, False, "NOT_MEASURED"), (False, 0.15, True, "NOT_MEASURED"),
    (True, None, False, "NOT_MEASURED"),
    (True, 0.30, False, "incomplete"), (True, 1.20, True, "FAIL"),
], ids=["cells", "no-cells-merge", "no-cells-step", "deck-failed", "above-bound-merge", "above-margin-step"])
def test_merge_runs_its_spot_check_despite_a_stored_error(tmp_path, monkeypatch, cells, level, complete, status):
    """A stored error beside the prepared cells (a round relayed by a host without the PDK) does not skip the check."""
    pytest.importorskip("librelane")
    from types import SimpleNamespace
    import glitch_noise as glitch
    from flow_ic_checks import GlitchNoise

    monkeypatch.delenv("VIBEIC_GLITCH_JUDGEMENT_SHADOW", raising=False)
    receiver = {"cell": "INV", "inst": "rx", "pin": "A", "node": "rx:A", "margin_v": 1.0, "bound_v": 0.2,
                "state_changing_input": False}
    case = {"scope": "core", "net": "v", "state": "low", "reason": "bound", "verdict": "PASS", "margin_v": 1.0,
            "margin_basis": "fixture", "bound_v": 0.2, "peak_v": 0.1, "holding_ohm": 1000, "wire_ohm": 20,
            "driver": "DRV", "driver_pin": "Y", "aggressors": [{"net": "a", "cc_f": 3e-15}],
            "receivers": [receiver]}
    spef = {"nets": {"v": {"driver": {"inst": "d", "cell": "DRV", "pin": "Y"}, "sinks": []},
                     "a": {"driver": {"inst": "x", "cell": "DRV", "pin": "Y"}, "sinks": []}}}
    data = {"analysed": [("tt", spef, [case], [{"voltage": 1.8, "cells": {}}], ("tt.lib",), {}, None)],
            "report": {"corners": {}, "stage_seconds": {}}, "extra": {}, "default": "tt",
            "spef_paths": {"tt": "tt.spef"}, "spice_available": True,
            "settings": {"cell_sources": ["/no/pdk/cell.spice"], "tech_dir": "tech", "power": "VPWR",
                         "ground": "VGND", "two_stage": None}, "cell_spice_error": "no PDK on the relay host"}
    if cells:
        data["cell_spice"] = [b"prepared cells"]
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    shards.save(data)
    checked = []

    def views(libs, sources, *_):
        checked.append([Path(p).read_bytes() for p in sources if Path(p).is_file()])
        return "cells", "models", {}

    monkeypatch.setattr(glitch, "spice_views", views)
    monkeypatch.setattr(glitch, "deck_gap", lambda *_: None)
    monkeypatch.setattr(glitch, "simulatable", lambda *_: True)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *_: set())
    monkeypatch.setattr(glitch, "simulate_case", lambda *a, **k: {"error": "deck failed"} if level is None else {
        "receiver_max_v": level, "receivers_v": {"rx/A": level}, "receivers_level_v": {"rx/A": level}})
    owner = SimpleNamespace(step_dir=tmp_path / "out", config={})
    owner.step_dir.mkdir()

    def merge():
        GlitchNoise.measure(owner, None, shard_directory=shards.root, complete_missing=complete)

    if status == "incomplete":  # the contradicted net must be simulated in a further round
        with pytest.raises(glitch_shards.IncompleteRound, match="tier2_reopen_1 has 0/1"):
            merge()
        assert not (owner.step_dir / "glitch_noise.json").exists()
        return
    merge()
    report = json.loads((owner.step_dir / "glitch_noise.json").read_text())
    assert report["verdict"]["status"] == status
    reasons = report["verdict"]["unresolved_by_reason"]
    if not cells:
        assert reasons == {"spot_check_missing": 1} and "relay host" in report["spice_correlation_error"]
    else:
        assert checked[0] == [b"prepared cells"] and report["spice_correlation"]["decks"] == 1
        assert reasons == {None: {"spot_check_incomplete": 1}, 0.15: {}, 1.20: {"bound_contradicted": 1}}[level]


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
