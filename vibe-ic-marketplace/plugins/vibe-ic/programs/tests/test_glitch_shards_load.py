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


GUARDS = {"authority": "TEST ONLY", "g_screen": 0.0, "a_screen_margin_fraction": 0.15, "g_align_margin_fraction": 0.07}
TWO_STAGE = {"candidate": "C2", "tmax": "50p", "options": "", "candidate_error_v": 0.005, "base_error_v": 0.07,
             "decision_tier": True}


def _victim(net, margin, **more):
    return {"net": net, "state": "low", "aggressors": [{"net": "a"}], "verdict": "NOT_MEASURED", "reason": "pending",
            "driver_inst": "d", "sinks": [], "margin_v": margin, "receivers": [{"inst": "u", "pin": "A", "node": "n", "cell": "INV", "margin_v": margin,
                                               "bound_v": 2.0, "state_changing_input": True}], **more}


def _simulated(level, numerics="C2", **more):
    return {"receivers_level_v": {"u/A": level}, "receivers_v": {"u/A": level}, "receiver_max_v": level, "passes": [],
            "numerics": numerics, **more}


def _screened(level, measured, tier="screen"):
    return {"passes": [], "standard_b": {"tier": tier, "verdict": "PASS", "guards": GUARDS, "screen_v": {"u/A": level},
                                         "screen": {"measured_screen": {"U_all_v": {"n": measured}}}, "decks": 0}}


def _decided(level, verdict="PASS", numerics="C2"):
    return _simulated(level, numerics, standard_b={
        "tier": "decision", "verdict": verdict, "decided_by": numerics, "guards": GUARDS, "max_level_v": {"u/A": level}, "samples": []})


#: What victim_hold_scenarios() gives the victims named holds_*.
HOLDS = [({"static": {"A": 0, "B": 0}, "clock": None}, []), ({"static": {"A": 1, "B": 0}, "clock": None}, ["B"])]


def _holds(*results, decided=0, verdict="PASS", holds=HOLDS):
    records = [{"static": holds[i][0]["static"], "kept": holds[i][1], "verdict": verdict, "tier": None, "levels_v": {},
                **({"result": r} if i != decided and r else {})} for i, r in enumerate(results)]
    return {**results[decided], "hold_scenarios": records, "hold_scenario_decided": decided}


#: name: (stored result, margin it was decided under, decided from the record under 1.0 V)
STORED = {
    "clear": (_simulated(0.5), 1.1, True), "band": (_simulated(0.995), 1.1, False),
    "fail_stays": (_simulated(1.2, "original"), 1.1, True), "fail_no_more": (_simulated(0.98, "original"), 0.97, False),
    "new_fail": (_simulated(1.05, "original"), 1.2, False),
    "window": (_simulated(0.5, "original", alignment={"mode": "timing_window"}), 1.1, False),
    "simple_close": (_simulated(0.86), 1.1, False), "simple_room": (_simulated(0.84), 1.1, True),
    # Full-load records of a simple deck without room: only while today's simple deck lacks it too, and still passes.
    "full": (_simulated(0.9, "REF-B", simple_deck_level_v={"u/A": 0.88}), 1.02, True),
    "full_fail": (_simulated(1.05, "REF-B", simple_deck_level_v={"u/A": 0.88}), 1.02, True),
    "full_not_needed": (_simulated(0.9, "REF-B", simple_deck_level_v={"u/A": 0.84}), 0.98, False),
    "full_simple_fails": (_simulated(0.9, "REF-B", simple_deck_level_v={"u/A": 1.01}), 1.1, False),
    "full_simple_band": (_simulated(0.9, "REF-B", simple_deck_level_v={"u/A": 0.94}), 1.1, False),
    "full_decision": (_decided(0.925, numerics="REF-B") | {"simple_deck_level_v": {"u/A": 0.88}}, 1.02, True),
    "full_holds": (_holds(_decided(0.8), _screened(0.8, 0.8)) | {"simple_deck_level_v": {"u/A": 0.88}}, 1.02, True),
    "full_holds_one": (_decided(0.8) | {"simple_deck_level_v": {"u/A": 0.88}}, 1.02, False),
    "original": (_simulated(0.5, "original"), 1.1, True), "original_band": (_simulated(0.95, "original"), 1.1, False),
    "screen": (_screened(0.84, 0.80), 1.1, True), "screen_high": (_screened(0.86, 0.80), 1.1, False),
    "measured_high": (_screened(0.80, 0.86), 1.1, False),
    "decision": (_decided(0.91), 1.1, True), "decision_band": (_decided(0.925), 1.1, False),
    "reference": (_decided(0.925, numerics="REF-B"), 1.1, True),
    "reference_high": (_decided(0.935, numerics="REF-B"), 1.1, False),
    "unresolved": (_decided(0.5, "NOT_MEASURED"), 1.1, False), "error": ({"error": "x", "reason": "no_deck"}, 1.1, False),
    "holds": (_holds(_decided(0.8), _screened(0.8, 0.8)), 1.1, True),
    "holds_high": (_holds(_decided(0.8), _screened(0.86, 0.8)), 1.1, False),
    "holds_one": (_decided(0.8), 1.1, False), "holds_part": (_holds(_decided(0.8)), 1.1, False),
    "holds_other": (_holds(_decided(0.8), _screened(0.8, 0.8), holds=HOLDS[::-1]), 1.1, False),
    "holds_fail": (_holds(_decided(1.2, "FAIL"), verdict="FAIL"), 1.1, True),
    "no_holds": (_holds(_decided(0.8), _screened(0.8, 0.8)), 1.1, False),
    "holds_fail_single": (_holds(_simulated(1.05, "REF-B"), verdict="FAIL"), 1.01, True),
    "holds_first_fail": (_holds(_simulated(0.95, "REF-B"), verdict="FAIL"), 0.9, False),
    "holds_unknown": (_holds(_decided(0.8), None), 1.1, False),
    "no_record": (None, 1.1, False),
}


def _rounds(tmp_path, monkeypatch, *, change=lambda name, case: case, slews=None):
    # The neutral view fixture must not inherit the test host's simulator startup.
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.delenv("SPICE_USERINIT_DIR", raising=False)
    monkeypatch.delenv("USERPROFILE", raising=False)
    import glitch_deck_cache
    monkeypatch.setattr(glitch_deck_cache, "simulator_id", lambda: "neutral simulator")
    monkeypatch.setattr(glitch_shards.glitch, "declared_guards", lambda: GUARDS)
    monkeypatch.setattr(glitch_shards.glitch, "holding_chords", lambda cases: {})
    monkeypatch.setattr(glitch_shards.glitch, "_receiver_screen_caps", lambda *a: {})
    monkeypatch.setattr(glitch_shards.glitch, "victim_hold_scenarios",
                        lambda case, *a: HOLDS if case["net"].startswith("holds") or (
                            case["net"].startswith("full_holds") and case.get("endpoint_gaps")) else [])
    rounds = []
    for kind in ("old", "new"):
        shards = glitch_shards.GlitchShards(tmp_path / kind)
        cases = [_victim(name, margin if kind == "old" else 1.0) for name, (_, margin, _) in STORED.items()]
        order = list(range(len(cases)))
        if kind == "new":  # other case numbers, as in a round prepared again
            cases, order = [change(c["net"], c) for c in cases[::-1]], order[::-1]
        shards.save({"analysed": [["tt", {"nets": {}}, cases, [], ("lib",), None,
                                   slews if kind == "new" else {"_clock_uncertainty_s": 1e-10}]],
                     "settings": {"two_stage": TWO_STAGE, "power": "VDD", "ground": "VSS"}})
        (shards.root / "views/0").mkdir(parents=True)
        for f in ("cells", "models"):
            (shards.root / "views/0" / f).write_text(f)
        (shards.root / "views/0/files.json").write_text(json.dumps({"paths": ["cells", "models"], "ports": {}}))
        (shards.root / "tier2/results").mkdir(parents=True)
        (shards.root / "tier2/cases.json").write_text(json.dumps([[[i, 100 + i] for i in range(len(cases))]]))
        rounds.append((shards, cases))
    old, new = rounds
    identity = old[0]._corner_inputs(old[0].load(), 0)[1][5]
    assert identity is not None
    for i, (result, *_) in enumerate(STORED.values()):
        if result is not None:
            (old[0].root / f"tier2/results/{i}.json").write_text(
                json.dumps(["tier2", 0, i, i + 1, 4, [[100 + i, {**result, "native_view_identity": identity}, 1.0, 0.0]]]))
    return old, new


def test_a_new_margin_is_decided_from_the_stored_results_where_they_tell(tmp_path, monkeypatch):
    (old, _), (new, cases) = _rounds(tmp_path, monkeypatch)
    taken, left = new.rejudge(old.root)
    assert {c["net"] for c in left} == {name for name, (*_, again) in STORED.items() if not again}
    assert taken == len(STORED) - len(left) and all(c["why"] for c in left)
    assert json.loads((new.root / "tier2/to_simulate.json").read_text()) == left
    # The merge reads them with the cases simulated later, and gives the verdicts.
    pending = [(case, None) for case in cases]
    plan = json.loads((new.root / "tier2/cases.json").read_text())
    (new.root / "tier2/cases.json").write_text(json.dumps([[[i, i] for i, _ in plan[0]]]))
    for path in (new.root / "tier2/results").glob("*.json"):
        data = json.loads(path.read_text())
        path.write_text(json.dumps([*data[:5], [[r[0] - 100, *r[1:]] for r in data[5]]]))
    analysed = [["tt", None, cases, [], ("lib",), None, None]]
    with pytest.raises(glitch_shards.IncompleteRound, match=f"{taken}/{len(STORED)} case results"):
        new.merge("tier2", analysed, pending, {}, 1)
    seen = []

    def simulate(missing, collect_records):
        seen.extend(case["net"] for case, _ in missing)
        collect_records([(i, {"error": "x"}, 0.0, 0.0) for i in range(len(missing))])
    new.merge("tier2", analysed, pending, {}, 1, simulate_missing=simulate)
    assert sorted(seen) == sorted(c["net"] for c in left)
    assert {c["net"]: c["verdict"] for c in cases if c["net"] not in seen} == {
        name: "FAIL" if name in ("fail_stays", "full_fail", "holds_fail", "holds_fail_single") else "PASS" for name, (*_, again) in STORED.items() if again}


def test_nothing_is_taken_over_from_another_circuit_or_a_damaged_round(tmp_path, monkeypatch):
    (old, _), (new, _) = _rounds(tmp_path / "case", monkeypatch, change=lambda name, case: {
        **case, "total_f": 1e-15} if name == "clear" else case)
    assert {c["net"]: c["why"] for c in new.rejudge(old.root)[1]}["clear"] == "the prepared case differs"
    (old, _), (new, _) = _rounds(tmp_path / "corner", monkeypatch, slews={"n/Z": (1e-10, 1e-10)})
    taken, left = new.rejudge(old.root)
    assert not taken and {c["why"] for c in left} == {"the corner's inputs differ"}
    (old, _), (new, _) = _rounds(tmp_path / "damaged", monkeypatch)
    (old.root / "tier2/results/0.json").write_text(json.dumps(["tier2", 0, 0, 2, 4, [[100, _simulated(0.5), 1, 0]]]))
    with pytest.raises(glitch_shards.IncompleteRound, match="invalid range"):
        new.rejudge(old.root)
    assert not any((new.root / "tier2/results").iterdir())


@pytest.mark.parametrize("nets", [
    {"a": {"driver": {"inst": "u"}, "sinks": []}},                                      # driven by a receiver of the victim
    {"a": {"driver": {"inst": "x"}, "sinks": [{"inst": "u", "pin": "B", "node": "u:B"}]}},  # another input of a receiver
    {"a": {"driver": {"inst": "x"}, "sinks": [{"inst": "d", "pin": "B", "node": "d:B"}]}},  # an input of the held driver
])
@pytest.mark.parametrize("prepared_today", [True, False])
def test_a_simple_deck_is_not_taken_where_a_neighbour_has_a_gate_path(tmp_path, monkeypatch, nets, prepared_today):
    """Such a case gets the full-load deck today: a new round has the gap, and one prepared earlier is named."""
    gate = [{"inst": "u", "node": "u:A"}]
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch, change=lambda name, case: {**case, "endpoint_gaps": {"a": {}}}
                                 if name == "clear" and prepared_today else case)
    spef = {"nets": {**nets, "clear": {"driver": {"inst": "d", "pin": "Y", "cell": "UNKNOWN"}, "sinks": gate}}}
    for shards in (old, new):
        data = shards.load()
        for case in data["analysed"][0][2]:
            case["sinks"] = gate if case["net"] == "clear" else []
            case["driver_inst"] = "d" if case["net"] == "clear" else None
        data["analysed"][0][1].update(spef)
        shards.save(data)
    why = {c["net"]: c["why"] for c in new.rejudge(old.root)[1]}
    assert why["clear"] == ("the prepared case differs" if prepared_today else
                            "the round was prepared without a gate path the case has: prepare it again")
    assert "simple_room" not in why


def test_a_second_pass_keeps_the_results_already_there(tmp_path, monkeypatch):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    _, left = new.rejudge(old.root)
    before = {p.name: p.read_text() for p in (new.root / "tier2/results").iterdir()}
    assert new.rejudge(old.root) == (0, left)
    assert before == {p.name: p.read_text() for p in (new.root / "tier2/results").iterdir()}


def test_a_record_without_a_hold_state_of_today_is_named(tmp_path, monkeypatch):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    why = {c["net"]: c["why"] for c in new.rejudge(old.root)[1]}
    assert {name for name, reason in why.items() if reason == "the record's hold states are not today's"} == {
        "holds_one", "holds_part", "holds_other", "no_holds", "full_holds_one"}


def test_the_loads_of_the_stored_screen_are_those_of_its_own_guard_bands(tmp_path, monkeypatch):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    monkeypatch.setattr(glitch_shards.glitch, "_receiver_screen_caps",
                        lambda case, spef, libs, ports, guards: guards["a_screen_margin_fraction"])
    monkeypatch.setattr(glitch_shards.glitch, "declared_guards", lambda: {**GUARDS, "a_screen_margin_fraction": 0.10})
    why = {c["net"]: c["why"] for c in new.rejudge(old.root)[1]}
    assert why["screen"] == "the screen's own inputs differ" and "decision" not in why


def test_a_screen_keeps_the_guard_it_ran_with_when_taken_over_twice():
    case, strict, loose = _victim("n", 1.0), {**GUARDS, "g_screen": 0.1}, GUARDS

    def again(result, guards):
        return glitch_shards.glitch.decided_again(case, case, result, TWO_STAGE, guards, lambda then: True)
    ran = _screened(0.7, 0.7)
    ran["standard_b"]["guards"] = strict
    lower, _ = again(ran, loose)
    assert lower["standard_b"]["guards"] == loose
    assert again(lower, strict) == again(ran, strict) and again(ran, strict)[0]
    assert again(lower, {**GUARDS, "g_screen": 0.11}) == (None, "the screen's own inputs differ")


def test_rejudge_prints_which_version_simulated_the_results(tmp_path, monkeypatch, capsys):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    path = old.root / "tier2/results/0.json"
    data = json.loads(path.read_text())
    data[5][0][1]["plugin_version"] = "1.2.3"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(sys, "argv", ["glitch_shards.py", "rejudge", str(old.root), str(new.root)])
    glitch_shards.main()
    printed = json.loads(capsys.readouterr().out)
    assert printed["simulated_by"] == {"1.2.3": 1, "version not recorded": printed["taken_over"] - 1}


@pytest.mark.parametrize("numerics, level, taken", [
    ("original", 0.968, False), ("REF-B", 0.968, False),  # C2 read 0.9905 V: today the full-load deck decides
    ("C2", 0.968, True), ("original", 0.940, True)])
def test_the_allowance_of_a_simple_deck_is_kept_for_the_candidate_numerics_too(numerics, level, taken):
    two_stage = {**TWO_STAGE, "base_error_v": 0.028}
    result, why = glitch_shards.glitch.decided_again(
        _victim("n", 1.14), _victim("n", 1.00), _simulated(level, numerics), two_stage, GUARDS, lambda then: True)
    assert bool(result) is taken
    assert why == ("" if taken else "the simple deck leaves less than the declared screen allowance")


@pytest.mark.parametrize("windows", [True, False])
def test_a_fail_of_the_aligned_deck_is_never_a_pass_under_a_larger_margin(windows):
    """It stopped at the all-aligned deck: none of the samples a PASS needs was simulated, and one of them fails."""
    import test_glitch_standard_b as standard

    glitch, guards = glitch_shards.glitch, glitch_shards.glitch.declared_guards()

    def flow(margin):
        case, (spef, slews) = standard._case(margin), standard._windows()
        decks = iter(standard._level(v, standard.LEGAL) for v in ([1.03, 1.30, 1.30] if windows else [1.30, 1.30]))

        def replay(offsets, shifts):
            return next(decks)
        aligned, slews = standard._level(1.02, standard.LEGAL), slews if windows else {}
        result = glitch.window_resolve(case, aligned, replay, spef, slews, waveforms=lambda _: {})
        if result.get("reason") == "distributed_window_unresolved":
            result = glitch.standard_b_decision(case, aligned, result, replay, spef, slews, standard.SCREEN, guards)
        result = {**result, "numerics": "REF-B"}
        glitch._decide(case, result)
        return case["verdict"], result
    verdict, stored = flow(1.00)
    assert verdict == "FAIL" and "standard_b" not in stored and flow(1.05)[0] == "FAIL"

    def again(margin):
        return glitch.decided_again(standard._case(margin), standard._case(1.00), stored, TWO_STAGE, guards, lambda g: True)
    assert again(1.05) == (None, "a stored FAIL is no longer above a margin")
    assert again(1.01) == (stored, "")


def test_whole_round_interrupted_after_one_case(tmp_path):
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    cases = [{"net": n, "state": "low", "reason": "pending"} for n in ("a", "b")]
    analysed = [("tt", {}, cases, [], (), {}, {})]
    pending = [(case, None) for case in cases]

    def interrupt(cases, *, collect_records):
        def records():
            yield 1, {"standard_b": {"tier": "screen"}}, 1, 0
            yield 0, {"error": "simulator unavailable"}, 1, 0
            raise InterruptedError
        collect_records(records())

    def restart(missing, *, collect_records):
        assert missing == pending[:1]
        collect_records([(0, {"standard_b": {"tier": "screen"}}, 1, 0)])

    def run(simulate):
        shards.merge("tier2", analysed, pending, {}, 1, simulate_missing=simulate, checkpoint=True)

    with pytest.raises(InterruptedError):
        run(interrupt)
    run(restart)
    assert [case["verdict"] for case in cases] == ["PASS", "PASS"]
    result = next(shards.root.glob("tier2/results/*.json"))
    result.write_text(result.read_text().replace("screen", "other"))
    with pytest.raises(glitch_shards.IncompleteRound):
        run(restart)


def test_whole_round_binds_simulator_models_and_prepared_inputs(tmp_path, monkeypatch):
    import glitch_deck_cache as cache

    monkeypatch.setattr(cache, "simulator_id", lambda: "one")
    cells = tmp_path / "cells"
    models = tmp_path / "models"
    cells.write_text("* cells")
    models.write_text("* models")
    views = {"key": (tmp_path, cells, models, {})}
    cases = [{"net": "a", "margin_v": 0.3}]
    settings = {"two_stage": {"candidate": "a"}}
    analysed = [("tt", {}, cases, [], "key", {}, {})]

    def root():
        return glitch_shards.GlitchShards.whole(tmp_path, analysed, settings, views).root

    original = root()
    assert original == root()
    cases[0]["margin_v"] = 0.4
    assert original != root()
    cases[0]["margin_v"] = 0.3
    settings["two_stage"]["candidate"] = "b"
    assert original != root()
    settings["two_stage"]["candidate"] = "a"
    models.write_text("* changed")
    assert original != root()
    models.write_text("* models")
    assert original == root()
    monkeypatch.setattr(cache, "simulator_id", lambda: "two")
    assert original != root()
    # A fresh deck directory is empty. The user init directory precedes
    # the view (working directory) even if the view has its own startup.
    (tmp_path / ".spiceinit").write_text("set num_threads=1")
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("SPICE_USERINIT_DIR", str(user))
    (user / ".spiceinit").write_text("option reltol=1e-3")
    loose = root()
    (user / ".spiceinit").write_text("option reltol=1e-5")
    assert loose != root()


def _checkpoint_inputs(tmp_path):
    shards = glitch_shards.GlitchShards(tmp_path / "round")
    cases = [{"net": n, "state": "low", "reason": "pending"} for n in ("a", "b")]
    analysed = [("tt", {}, cases, [], (), {}, {})]
    pending = [(case, None) for case in cases]
    return shards, analysed, pending


def test_whole_round_orphan_is_not_admitted_or_overwritten(tmp_path):
    shards, analysed, pending = _checkpoint_inputs(tmp_path)
    results = shards.root / "tier2/results"
    results.mkdir(parents=True)
    orphan = results / "preserve.json"
    orphan.write_bytes(b"old observations")
    calls = []
    options = dict(checkpoint=True, simulate_missing=lambda *_a, **_kw: pytest.fail("used orphan"))
    with pytest.raises(glitch_shards.IncompleteRound, match="no prepared case list"):
        shards.merge("tier2", analysed, pending, {}, 1, **options)
    assert shards.merge("tier2", analysed, pending, {}, 1,
                        checkpoint_fallback=lambda: calls.append("fresh"), **options) is None
    assert calls == ["fresh"] and orphan.read_bytes() == b"old observations"
    assert not (results.parent / "cases.json").exists()


def test_whole_round_concurrent_writer_cannot_publish_or_replace_results(tmp_path):
    shards, analysed, pending = _checkpoint_inputs(tmp_path)
    calls = []
    result = {"standard_b": {"tier": "screen"}}

    def first(cases, *, collect_records):
        collect_records([(0, result, 1, 0)])
        before = {p.name: p.read_bytes() for p in shards.root.glob("tier2/results/*.json")}
        # Separate file descriptor for the same round cannot acquire the live lock.
        contender = glitch_shards.GlitchShards(shards.root)
        out = contender.merge("tier2", analysed, pending, {}, 2, checkpoint=True,
                              simulate_missing=lambda *_a, **_kw: pytest.fail("second writer"),
                              checkpoint_fallback=lambda: calls.append("uncached"))
        assert out is None and before == {p.name: p.read_bytes() for p in shards.root.glob("tier2/results/*.json")}
        collect_records([(1, result, 2, 0)])

    shards.merge("tier2", analysed, pending, {}, 1, checkpoint=True, simulate_missing=first)
    before = {p.name: p.read_bytes() for p in shards.root.glob("tier2/results/*.json")}
    shards.merge("tier2", analysed, pending, {}, 2, checkpoint=True,
                 simulate_missing=lambda *_a, **_kw: pytest.fail("duplicate simulation"))
    assert len(before) == 2 and calls == ["uncached"]
    assert before == {p.name: p.read_bytes() for p in shards.root.glob("tier2/results/*.json")}


def test_whole_round_optional_record_io_does_not_change_native_verdict(tmp_path, monkeypatch):
    shards, analysed, pending = _checkpoint_inputs(tmp_path)
    for case, _ in pending:
        case.update(_victim(case["net"], 1.0, pad_aggressors=[]))
    publish = glitch_shards._publish
    def blocked(path, write):
        if path.parent.name == "results":
            raise OSError("cache unavailable")
        publish(path, write)
    monkeypatch.setattr(glitch_shards, "_publish", blocked)
    seen = []
    def simulate(cases, *, collect_records):
        collect_records([(0, _simulated(0.8), 1, 0), (1, _simulated(1.2), 1, 0)])
    shards.merge("tier2", analysed, pending, {}, 1, checkpoint=True,
                 simulate_missing=simulate, on_settled=lambda case, _: seen.append(case["net"]),
                 checkpoint_fallback=lambda: pytest.fail("must not repeat native simulation"))
    assert seen == ["a", "b"]
    assert [case["verdict"] for case, _ in pending] == ["PASS", "FAIL"]
    assert not list(shards.root.glob("tier2/results/*.json"))


def test_whole_round_optional_plan_io_falls_back_before_native_observations(tmp_path, monkeypatch):
    shards, analysed, pending = _checkpoint_inputs(tmp_path)
    monkeypatch.setattr(glitch_shards, "_publish", lambda *_: (_ for _ in ()).throw(OSError("cache unavailable")))
    result = shards.merge("tier2", analysed, pending, {}, 1, checkpoint=True,
                          simulate_missing=lambda *_a, **_kw: pytest.fail("partial simulation"),
                          on_settled=lambda *_: pytest.fail("replayed partial observations"),
                          checkpoint_fallback=lambda: "native fresh")
    assert result == "native fresh"
    assert not (shards.root / "tier2/cases.json").exists()


def test_whole_round_view_scratch_is_owned_and_cleans_on_native_exit(tmp_path, monkeypatch):
    shards, analysed, _ = _checkpoint_inputs(tmp_path)
    paths = []
    def prepare(self, analysed, corners, settings):
        paths.append(self.root)
    monkeypatch.setattr(glitch_shards.GlitchShards, "_prepare_views", prepare)
    monkeypatch.setattr(glitch_shards.GlitchShards, "_views", lambda *_: {})
    monkeypatch.setattr(glitch_shards.GlitchShards, "whole", lambda *_: shards)
    with pytest.raises(InterruptedError):
        with shards.whole_with_views(tmp_path, tmp_path, analysed, [0], {}) as (checkpoint, _):
            assert checkpoint is shards and paths[0].is_dir()
            raise InterruptedError("native must propagate")
    assert not paths[0].exists()
    def fail_prepare(self, *_):
        paths.append(self.root)
        raise OSError("optional cache preparation unavailable")
    monkeypatch.setattr(glitch_shards.GlitchShards, "_prepare_views", fail_prepare)
    with shards.whole_with_views(tmp_path, tmp_path, analysed, [0], {}) as (checkpoint, views):
        assert checkpoint is None and views == {} and not paths[-1].exists()


@pytest.mark.parametrize("kind", ["stalled", "interrupted", "keyboard"])
def test_whole_round_native_preparation_failure_never_authorizes_fallback(tmp_path, monkeypatch, kind):
    from _progress_run import Stalled

    failure = {"stalled": Stalled(["ngspice"], 3, 0.1, 0.3, {"cpu": True}),
               "interrupted": InterruptedError("interrupted native preparation"),
               "keyboard": KeyboardInterrupt()}[kind]
    shards, analysed, _ = _checkpoint_inputs(tmp_path)
    paths = []
    def fail_prepare(self, *_):
        paths.append(self.root)
        raise failure
    monkeypatch.setattr(glitch_shards.GlitchShards, "_prepare_views", fail_prepare)
    with pytest.raises(type(failure)) as seen:
        with shards.whole_with_views(tmp_path, tmp_path, analysed, [0], {}):
            pytest.fail("native preparation failure authorized fresh simulation")
    assert seen.value is failure
    assert len(paths) == 1 and not paths[0].exists()


@pytest.mark.parametrize("stage", ["cell_fold", "native_inventory"])
@pytest.mark.parametrize("kind", ["stalled", "interrupted", "keyboard", "optional_io"])
def test_whole_round_nested_native_preparation_preserves_terminal_error(tmp_path, monkeypatch, stage, kind):
    from _progress_run import Stalled
    from flow_native_adapters import Commands
    import path_spice_tool
    import glitch_deck_cache

    failure = {"stalled": Stalled(["ngspice"], 3, 0.1, 0.3, {"cpu": True}),
               "interrupted": InterruptedError("interrupted native preparation"),
               "keyboard": KeyboardInterrupt(), "optional_io": OSError("optional file unavailable")}[kind]
    shards, _, _ = _checkpoint_inputs(tmp_path)
    spef = {"nets": {"v": {"driver": {"cell": "INV"}, "sinks": []}}}
    libs = [{"voltage": 1.8, "supplies": {}, "path": "nominal.lib", "temperature": 25}]
    analysed = [("tt", spef, [], libs, "key", {}, {})]
    settings = {"cell_sources": [], "tech_dir": str(tmp_path / "sky130A/libs.tech/ngspice"),
                "power": "VPWR", "ground": "VGND", "two_stage": True}
    observed = []
    scratch = []

    def fold(sources, voltages, power, ground, destination):
        scratch.append(destination.parent.parent.parent)
        destination.parent.mkdir(parents=True)
        if stage == "cell_fold":
            observed.append("cell_fold")
            raise failure
        destination.write_text(".subckt INV A Y VPWR VGND\nM1 Y A VGND VGND fet L=1u W=1u\n.ends INV\n")
        return {"path": str(destination)}

    def model(*args):
        path = args[-1]
        path.write_text(".model fet.1 nmos\n.model fet.2 nmos\n")
        return {"path": str(path)}

    def command(self, argv, cwd=None, **_):
        assert stage == "native_inventory"
        assert argv[:2] == ["ngspice", "-b"] and argv[-1].is_file()
        assert "Xinventory_0" in argv[-1].read_text()
        observed.append("native_inventory")
        raise failure

    monkeypatch.setattr(path_spice_tool, "fold_subckts", fold)
    monkeypatch.setattr(path_spice_tool, "model_file", model)
    monkeypatch.setattr(Commands, "run", command)
    # Real whole_with_views -> _prepare_views -> spice_views and, where
    # applicable, prepare_candidate_models: only leaf IO/native call is neutral.
    if kind == "optional_io":
        monkeypatch.setattr(glitch_deck_cache, "simulator_id", lambda: "neutral simulator identity")
        with shards.whole_with_views(tmp_path, tmp_path, analysed, [0], settings) as (checkpoint, views):
            if stage == "cell_fold":
                assert checkpoint is None and views == {}
            else:
                assert checkpoint is not None and views["key"][0].is_dir()
                assert not (views["key"][0] / "candidate_models.sp").exists()
    else:
        with pytest.raises(type(failure)) as seen:
            with shards.whole_with_views(tmp_path, tmp_path, analysed, [0], settings):
                pytest.fail("native preparation was converted into optional fallback")
        assert seen.value is failure
    assert observed == [stage]
    assert len(scratch) == 1 and not scratch[0].exists()


def test_plan_priority_and_partial_round(tmp_path):
    shards = glitch_shards.GlitchShards(tmp_path)
    cases = [dict(net=str(i), state="low", margin_v=1, peak_v=0.9 if i == 1 else 0.1)
             for i in range(5)]
    shards.save({"analysed": [(None, None, cases)] * 3})
    folder = tmp_path / "tier2"
    (folder / "results").mkdir(parents=True)
    (folder / "cases.json").write_text(json.dumps([[[i, c * 5 + i] for i in range(5)] for c in range(3)]))
    (folder / "results/a.json").write_text(json.dumps(["tier2", 2, 3, 4, 1, [[13, {"error": "x"}, 1, 0]]]))
    plan = shards.plan("tier2", ["2"], [2, 1], 80)
    assert plan["done"] == 1 and plan["total"] == 15
    assert plan["non_pass"][0]["verdict"] == "NOT_MEASURED"
    ranges = [job["range"] for job in plan["jobs"]]
    assert ranges[:3] == [(c, 2, 3) for c in (2, 1, 0)]
    assert ranges[3:6] == [(c, 1, 2) for c in (2, 1, 0)]
    assert ranges[6:] == [(2, 0, 1), (2, 4, 5), (1, 0, 1), (1, 3, 5), (0, 0, 1), (0, 3, 5)]
    output = Path(plan["jobs"][0]["argv"][-1])
    assert not output.is_absolute()
    retry = shards.plan("tier2", ["2"], [2, 1], 80)
    assert retry["jobs"][0]["argv"][-1] != str(output)


def test_plan_preserves_range_record_with_colliding_filename(tmp_path):
    shards = glitch_shards.GlitchShards(tmp_path)
    cases = [dict(net=str(i), state="low", margin_v=1, peak_v=0.1) for i in range(2)]
    shards.save({"analysed": [(None, None, cases)]})
    folder = tmp_path / "tier2"
    results = folder / "results"
    results.mkdir(parents=True)
    selected = [[[0, 10], [1, 11]]]
    (folder / "cases.json").write_text(json.dumps(selected))
    # The reader identifies ranges by their contents, not the filename.
    # An arbitrary existing filename happens to look like the missing range.
    old = results / "0-1-2.json"
    old.write_text(json.dumps(["tier2", 0, 0, 1, 1, [[10, {"error": "first"}, 1, 0]]]))
    original = old.read_bytes()
    plan = shards.plan("tier2", [], [], 80)
    assert (plan["done"], plan["total"]) == (1, 2)
    assert [job["range"] for job in plan["jobs"]] == [(0, 1, 2)]
    destination = Path(plan["jobs"][0]["destination"])
    assert destination.parent == results
    assert destination != old and not destination.exists()
    # The coordinator can accept the new result without replacing any old data.
    source = tmp_path / "scratch.json"
    source.write_text(json.dumps(["tier2", 0, 1, 2, 1, [[11, {"error": "second"}, 1, 0]]]))
    shards.publish_result("tier2", source, destination)
    assert source.is_file()
    assert old.read_bytes() == original
    records, grants = shards._records("tier2", selected)
    assert set(records) == {10, 11} and grants == [1, 1]
    completed = shards.plan("tier2", [], [], 80)
    assert (completed["done"], completed["total"], completed["jobs"]) == (2, 2, [])
    assert len(completed["non_pass"]) == 2


def test_plan_refuses_when_both_destination_names_already_hold_records(tmp_path, monkeypatch):
    import uuid

    shards = glitch_shards.GlitchShards(tmp_path)
    cases = [dict(net=str(i), state="low", margin_v=1, peak_v=0.1) for i in range(3)]
    shards.save({"analysed": [(None, None, cases)]})
    folder = tmp_path / "tier2"
    results = folder / "results"
    results.mkdir(parents=True)
    (folder / "cases.json").write_text(json.dumps([[[0, 10], [1, 11], [2, 12]]]))
    attempt = uuid.UUID("9fd77fa3-2dd6-4d37-8bac-6ac624459c7a")
    monkeypatch.setattr(uuid, "uuid4", lambda: attempt)
    originals = {}
    for position, path in enumerate([results / "0-2-3.json", results / f"0-2-3-{attempt.hex}.json"]):
        path.write_text(json.dumps(["tier2", 0, position, position + 1, 1,
                                    [[10 + position, {"error": "record"}, 1, 0]]]))
        originals[path] = path.read_bytes()
    with pytest.raises(glitch_shards.IncompleteRound, match="result destination already occupied"):
        shards.plan("tier2", [], [], 80)
    assert {path: path.read_bytes() for path in results.glob("*.json")} == originals


def _publication_fixture(tmp_path):
    shards = glitch_shards.GlitchShards(tmp_path / "prepared")
    cases = [dict(net=str(i), state="low", margin_v=1, peak_v=0.1) for i in range(2)]
    shards.save({"analysed": [(None, None, cases)]})
    results = shards.root / "tier2/results"
    results.mkdir(parents=True)
    selected = [[[0, 10], [1, 11]]]
    (results.parent / "cases.json").write_text(json.dumps(selected))
    raw = json.dumps(["tier2", 0, 0, 2, 1, [[10, {"error": "first"}, 1, 0],
                                            [11, {"error": "second"}, 1, 0]]]).encode()
    return shards, results, selected, raw


def test_publish_concurrent_plans_never_replace_or_duplicate(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    shards, results, selected, raw = _publication_fixture(tmp_path)
    barrier = Barrier(2)
    def worker(number):
        plan = shards.plan("tier2", [], [], 80)
        job = plan["jobs"][0]
        destination = Path(job["destination"])
        assert job["publish_argv"][-1] == str(destination)
        source = tmp_path / f"scratch-{number}.json"
        source.write_bytes(raw)
        barrier.wait(timeout=5)
        try:
            shards.publish_result("tier2", source, destination)
            published = True
        except glitch_shards.IncompleteRound:
            published = False
        return published, source, destination

    with ThreadPoolExecutor(max_workers=2) as executor:
        a, b = executor.map(worker, (1, 2))
    assert a[2] == b[2]
    assert sorted((a[0], b[0])) == [False, True]
    assert a[1].read_bytes() == b[1].read_bytes() == a[2].read_bytes() == raw
    assert set(shards._records("tier2", selected)[0]) == {10, 11}
    with pytest.raises(glitch_shards.IncompleteRound, match="case range already occupied"):
        shards.publish_result("tier2", a[1], results / ("0-0-2-" + "a" * 32 + ".json"))
    assert list(results.glob("*.json")) == [a[2]]


def test_publisher_exposes_only_complete_file_and_refuses_link_race(tmp_path, monkeypatch):
    shards, results, selected, raw = _publication_fixture(tmp_path)
    source = tmp_path / "scratch.json"
    source.write_bytes(raw)
    destination = results / "0-0-2.json"
    original_link = glitch_shards.os.link
    def competing_link(temporary, final, **kwargs):
        # A reader sees no publication while the complete hidden temp exists.
        assert Path(temporary).read_bytes() == raw
        assert shards._records("tier2", selected)[0] == {}
        # A noncooperating writer wins after the locked existence check.
        Path(final).write_bytes(raw + b" ")
        return original_link(temporary, final, **kwargs)

    monkeypatch.setattr(glitch_shards.os, "link", competing_link)
    with pytest.raises(glitch_shards.IncompleteRound, match="destination already occupied"):
        shards.publish_result("tier2", source, destination)
    assert source.read_bytes() == raw
    assert destination.read_bytes() == raw + b" "
    assert set(shards._records("tier2", selected)[0]) == {10, 11}
    assert not list(results.glob(".publish-*"))


def test_publish_rejects_wrong_scope_missing_directory_and_links(tmp_path):
    shards, results, selected, raw = _publication_fixture(tmp_path)
    source = tmp_path / "scratch.json"
    source.write_bytes(raw)
    for destination in (tmp_path / "0-0-2.json", results / "0-0-1.json"):
        with pytest.raises(glitch_shards.IncompleteRound):
            shards.publish_result("tier2", source, destination)
    destination = results / "0-0-2.json"
    destination.symlink_to(tmp_path / "missing")
    with pytest.raises(glitch_shards.IncompleteRound):
        shards.publish_result("tier2", source, destination)
    with pytest.raises(glitch_shards.IncompleteRound, match="invalid result file"):
        shards.plan("tier2", [], [], 80)
    assert destination.is_symlink()
    destination.unlink()
    results.rmdir()
    with pytest.raises(glitch_shards.IncompleteRound, match="missing or linked"):
        shards.plan("tier2", [], [], 80)
    with pytest.raises(glitch_shards.IncompleteRound, match="missing or linked"):
        shards.publish_result("tier2", source, destination)
    assert source.read_bytes() == raw


def test_publish_rejects_wrong_case_identity(tmp_path):
    shards, results, selected, raw = _publication_fixture(tmp_path)
    source = tmp_path / "scratch.json"
    data = json.loads(raw)
    data[-1][0][0] = 999
    source.write_text(json.dumps(data))
    with pytest.raises(glitch_shards.IncompleteRound, match="invalid range"):
        shards.publish_result("tier2", source, results / "0-0-2.json")
    assert not list(results.glob("*.json"))


def test_publish_cli_reader_sees_only_complete_record(tmp_path, monkeypatch):
    shards, results, selected, raw = _publication_fixture(tmp_path)
    plan = shards.plan("tier2", [], [], 80)
    job = plan["jobs"][0]
    source = tmp_path / "scratch.json"
    source.write_bytes(raw)
    destination = Path(job["destination"])
    original_link = glitch_shards.os.link
    observations = []
    def observe_link(temporary, final, **kwargs):
        observations.append(set(shards._records("tier2", selected)[0]))
        assert Path(temporary).read_bytes() == raw
        original_link(temporary, final, **kwargs)
        observations.append(set(shards._records("tier2", selected)[0]))
    monkeypatch.setattr(glitch_shards.os, "link", observe_link)
    argv = job["publish_argv"][1:]
    argv[-2] = str(source)
    monkeypatch.setattr(sys, "argv", argv)
    glitch_shards.main()
    assert observations == [set(), {10, 11}]
    assert source.read_bytes() == destination.read_bytes() == raw
    assert not list(results.glob(".publish-*"))


@pytest.mark.parametrize('field,value', [
    (0, True), (0, 1.0), (0, '1'),
    (1, None), (1, 'native'), (1, ['NOT_MEASURED']), (1, 1),
    (2, None), (2, True), (2, '1'), (2, -0.1), (2, float('nan')), (2, float('inf')), (2, float('-inf')),
    (3, None), (3, False), (3, '0'), (3, -1), (3, float('nan')), (3, float('inf')),
])
def test_malformed_native_range_preserves_existing_record_and_source(tmp_path, field, value):
    shards, results, _, _ = _publication_fixture(tmp_path)
    selected = [[[0, 0], [1, 1]]]
    (results.parent / 'cases.json').write_text(json.dumps(selected))
    existing = results / '0-0-1.json'
    original = json.dumps(['tier2', 0, 0, 1, 1, [[0, {'error': 'prior native record'}, 1, 0]]]).encode()
    existing.write_bytes(original)
    data = ['tier2', 0, 1, 2, 1, [[1, {'status': 'NOT_MEASURED'}, 1.0, 0]]]
    data[-1][0][field] = value
    raw = json.dumps(data).encode()
    source = tmp_path / 'scratch.json'; source.write_bytes(raw)
    destination = results / '0-1-2.json'
    with pytest.raises(glitch_shards.IncompleteRound, match='invalid range'):
        shards.publish_result('tier2', source, destination)
    assert source.read_bytes() == raw
    assert existing.read_bytes() == original and not destination.exists()
    assert not list(results.glob('.publish-*'))
    # Existing historical malformed bytes are also refused without editing them.
    destination.write_bytes(raw)
    with pytest.raises(glitch_shards.IncompleteRound, match='invalid range'):
        shards._records('tier2', selected)
    assert existing.read_bytes() == original and destination.read_bytes() == raw


def test_valid_native_not_measured_record_remains_unmodified(tmp_path):
    shards, results, selected, _ = _publication_fixture(tmp_path)
    source = tmp_path / 'scratch.json'
    result = {'status': 'NOT_MEASURED', 'error': 'neutral native timeout'}
    raw = json.dumps(['tier2', 0, 0, 1, 1, [[10, result, 0, 0.25]]]).encode()
    source.write_bytes(raw)
    destination = results / '0-0-1.json'
    shards.publish_result('tier2', source, destination)
    records, grants = shards._records('tier2', selected)
    assert records == {10: (10, result, 0, 0.25)} and grants == [1]
    assert source.read_bytes() == destination.read_bytes() == raw


@pytest.mark.parametrize('selected', [
    [[[0, 10], [1, 10]]],                      # duplicate identity within one range
    [[[0, 10], [1, 11]], [[0, 10]]],            # duplicate identity in another corner
    [[[0, 10], [0, 11]]],                      # one prepared case selected twice
    [[{'0': 0, '1': 10}, [1, 11]]],             # malformed mapping instead of pair
    {'0': [[0, 10], [1, 11]]},                 # malformed mapping instead of corner list
], ids=['duplicate-in-range', 'duplicate-other-corner', 'duplicate-position', 'dict-pair', 'dict-round'])
def test_publish_invalid_prepared_plan_never_publishes(tmp_path, selected):
    shards, results, _, _ = _publication_fixture(tmp_path)
    original = results / 'earlier.json'
    original.write_bytes(json.dumps(['tier2', 0, 0, 1, 1, [[10, {'error': 'previous'}, 0, 0]]]).encode())
    original_bytes = original.read_bytes()
    (results.parent / 'cases.json').write_text(json.dumps(selected))
    source = tmp_path / 'scratch.json'
    raw = json.dumps(['tier2', 0, 1, 2, 1, [[11, {'status': 'NOT_MEASURED'}, 0, 0]]]).encode()
    source.write_bytes(raw)
    destination = results / '0-1-2.json'
    with pytest.raises(glitch_shards.IncompleteRound, match='prepared'):
        shards.publish_result('tier2', source, destination)
    with pytest.raises(glitch_shards.IncompleteRound, match='prepared'):
        shards.plan('tier2', [], [], 80)
    with pytest.raises(glitch_shards.IncompleteRound, match='prepared'):
        shards._records('tier2', selected)
    assert source.read_bytes() == raw and original.read_bytes() == original_bytes
    assert not destination.exists() and not list(results.glob('.publish-*'))


@pytest.mark.parametrize('selected', [[[[0, 10], [1, 10]]], [[{'zero': 0, 'one': 10}]]])
def test_range_record_duplicate_or_malformed_index_cannot_escape_reader(tmp_path, selected):
    raw = json.dumps(['tier2', 0, 0, len(selected[0]), 1,
                      [[10, {'status': 'NOT_MEASURED'}, 0, 0] for _ in selected[0]]]).encode()
    with pytest.raises(glitch_shards.IncompleteRound, match='invalid range'):
        glitch_shards.GlitchShards._range_record('tier2', selected, raw, 'neutral')


def test_explicit_publisher_cannot_admit_whole_round_checkpoint_directory(tmp_path):
    shards, analysed, pending = _checkpoint_inputs(tmp_path)
    def native(cases, *, collect_records):
        collect_records([(i, {'standard_b': {'tier': 'screen'}}, 1, 0) for i in range(len(cases))])
    shards.merge('tier2', analysed, pending, {}, 1, checkpoint=True, simulate_missing=native)
    results = shards.root / 'tier2/results'
    before = {p.name: p.read_bytes() for p in results.glob('*.json')}
    source = tmp_path / 'scratch.json'
    raw = json.dumps(['tier2', 0, 0, 1, 1, [[0, {'status': 'NOT_MEASURED'}, 0, 0]]]).encode()
    source.write_bytes(raw)
    with pytest.raises(glitch_shards.IncompleteRound, match='prepared round data'):
        shards.publish_result('tier2', source, results / '0-0-1.json')
    assert source.read_bytes() == raw
    assert before == {p.name: p.read_bytes() for p in results.glob('*.json')}


def test_duplicate_case_record_cannot_poison_empty_prepared_round(tmp_path):
    shards, results, _, _ = _publication_fixture(tmp_path)
    invalid = [[[0, 10], [1, 10]]]
    (results.parent / 'cases.json').write_text(json.dumps(invalid))
    source = tmp_path / 'scratch.json'
    raw = json.dumps(['tier2', 0, 0, 2, 1,
                      [[10, {'status': 'NOT_MEASURED'}, 0, 0],
                       [10, {'status': 'NOT_MEASURED'}, 0, 0]]]).encode()
    source.write_bytes(raw)
    with pytest.raises(glitch_shards.IncompleteRound, match='duplicate prepared'):
        shards.publish_result('tier2', source, results / '0-0-2.json')
    assert source.read_bytes() == raw and not list(results.glob('*.json'))


@pytest.mark.parametrize("view,old_value,new_value", [
    ("candidate_models.sp", "old reduced model\n", "new reduced model\n"),
    ("candidate_models.sp", None, "new reduced model\n"),
    (".spiceinit", "set num_threads=1\n", "set num_threads=2\n"),
    ("candidate_models.sp", "same reduced model\n", "same reduced model\n"),
    (".spiceinit", "set num_threads=1\n", "set num_threads=1\n"),
])
def test_rejudge_binds_actual_reduced_model_and_startup(tmp_path, monkeypatch, view, old_value, new_value):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    for shards, value in ((old, old_value), (new, new_value)):
        if value is not None:
            (shards.root / "views/0" / view).write_text(value)
    _bind_neutral_native_view(old)
    taken, left = new.rejudge(old.root)
    if old_value == new_value:
        assert taken and "clear" not in {case["net"] for case in left}
    else:
        assert taken == 0
        assert {case["why"] for case in left} == {"the corner's inputs differ"}
        assert not any((new.root / "tier2/results").iterdir())


def test_rejudge_refuses_unbound_startup_or_model_include(tmp_path, monkeypatch):
    for label, name, content in (
        ("startup", ".spiceinit", "source missing.rc\n"),
        ("include", "candidate_models.sp", ".include missing.sp\n"),
    ):
        (old, _), (new, _) = _rounds(tmp_path / label, monkeypatch)
        for shards in (old, new):
            (shards.root / "views/0" / name).write_text(content)
        taken, left = new.rejudge(old.root)
        assert taken == 0 and {case["why"] for case in left} == {"the corner's inputs differ"}
        assert not any((new.root / "tier2/results").iterdir())


@pytest.mark.parametrize("changed", [False, True])
def test_rejudge_binds_materialized_model_include_bytes(tmp_path, monkeypatch, changed):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    for shards, model in ((old, "old"), (new, "new" if changed else "old")):
        view = shards.root / "views/0"
        (view / "candidate_models.sp").write_text(".include child.sp\n")
        (view / "child.sp").write_text(model + "\n")
    _bind_neutral_native_view(old)
    taken, left = new.rejudge(old.root)
    assert bool(taken) is not changed
    if changed:
        assert {case["why"] for case in left} == {"the corner's inputs differ"}
        assert not any((new.root / "tier2/results").iterdir())


def _bind_neutral_native_view(shards):
    """Record the neutral fixture's simulated execution-time inputs, not at readmission."""
    identity = shards._corner_inputs(shards.load(), 0)[1][5]
    assert identity is not None
    for path in (shards.root / "tier2/results").glob("*.json"):
        data = json.loads(path.read_text())
        for record in data[5]:
            record[1]["native_view_identity"] = identity
        path.write_text(json.dumps(data))


@pytest.mark.parametrize("kind", ["home_startup", "shadowed_home_startup", "absolute_include", "legacy"])
@pytest.mark.parametrize("changed", [False, True])
def test_rejudge_requires_historical_native_identity(tmp_path, monkeypatch, kind, changed):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    if kind in ("home_startup", "shadowed_home_startup"):
        shared = tmp_path / "empty-home/.spiceinit"
        shared.parent.mkdir()
        shared.write_text("set num_threads=1\n")
        if kind == "shadowed_home_startup":
            for shards in (old, new):
                (shards.root / "views/0/.spiceinit").write_text("set num_threads=3\n")
    elif kind == "absolute_include":
        shared = tmp_path / "shared-model.sp"
        shared.write_text("* original model\n")
        for shards in (old, new):
            (shards.root / "views/0/candidate_models.sp").write_text(f".include {shared}\n")
    else:
        for path in (old.root / "tier2/results").glob("*.json"):
            raw = json.loads(path.read_text())
            for record in raw[5]:
                record[1].pop("native_view_identity")
            path.write_text(json.dumps(raw))
    if kind != "legacy":
        _bind_neutral_native_view(old)
        if changed:
            shared.write_text("set num_threads=2\n" if kind.endswith("home_startup") else "* changed model\n")
    # Both old and current paths resolve to the SAME current input, so the
    # historical recorded identity is the only thing that can prevent reuse.
    assert old._corner_inputs(old.load(), 0)[1][5] == new._corner_inputs(new.load(), 0)[1][5]
    taken, left = new.rejudge(old.root)
    if changed or kind == "legacy":
        assert taken == 0 and "clear" in {c["net"] for c in left}
        assert not list((new.root / "tier2/results").glob("*.json"))
        assert {c["why"] for c in left} <= {"the record lacks matching native view identity", "no stored result"}
    else:
        assert taken and "clear" not in {c["net"] for c in left}


@pytest.mark.parametrize("changed, external_journal", [(False, False), (True, False), (False, True)])
def test_run_range_records_only_stable_native_identity(tmp_path, monkeypatch, changed, external_journal):
    (old, _), _ = _rounds(tmp_path, monkeypatch)
    import flow_native_adapters
    import flow_ppa_record
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda **kwargs: 2)
    monkeypatch.setattr(flow_ppa_record, "plugin_version", lambda: "neutral")
    monkeypatch.setattr(glitch_shards.gc, "freeze", lambda: None)
    startup = tmp_path / "empty-home/.spiceinit"
    startup.parent.mkdir(exist_ok=True)
    startup.write_text("set num_threads=1\n")
    identity = old._corner_inputs(old.load(), 0)[1][5]

    def settled(pending, *, collect_records, **kwargs):
        assert len(pending) == 1
        if changed:
            startup.write_text("set num_threads=2\n")
        collect_records([(0, {"native_value": 0.4}, 1.0, 0.0)])

    monkeypatch.setattr(glitch_shards.glitch, "settle", settled)
    output = tmp_path / "actual"
    old.run_range("tier2", 0, 0, 1, output, journal=tmp_path / "old-journal" if external_journal else None)
    native = json.loads((output / "result.json").read_text())[5][0][1]
    assert native["native_value"] == 0.4
    assert native["native_view_identity"] == (None if changed or external_journal else identity)


def test_relative_ngspice_startup_search_refuses_cross_round_reuse(tmp_path, monkeypatch):
    (old, _), (new, _) = _rounds(tmp_path, monkeypatch)
    monkeypatch.setenv("SPICE_USERINIT_DIR", "../uncertain")
    taken, left = new.rejudge(old.root)
    assert taken == 0 and {case["why"] for case in left} == {"the corner's inputs differ"}
