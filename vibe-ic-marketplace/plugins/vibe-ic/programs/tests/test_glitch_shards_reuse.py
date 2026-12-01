"""Range-path reuse between repair rounds (glitch_shards.py, step-70 plan D3). No EDA tool runs:
a stand-in simulation result is written per case, as a range job's result.json holds it."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_deck_cache
import glitch_noise as glitch
import glitch_shards
from glitch_shards import GlitchShards, IncompleteRound

SIM = "a" * 64
CELL = "sky130_fd_sc_hd__buf_1"


def design(drive_ohm=10.0):
    """One corner: victims v0..v3 held low, each coupled to its own aggressor a0..a3."""
    nets, cases = {}, []
    for k in range(4):
        nets[f"v{k}"] = {"res": [["v{k}:1", "r:A", drive_ohm if k == 0 else 10.0]], "caps": [["r:A", 1e-15]],
                         "pairs": [["r:A", f"a{k}:1", f"a{k}", 2e-15]],
                         "driver": {"cell": CELL, "pin": "X", "inst": f"d{k}", "node": f"d{k}:X"}, "sinks": []}
        nets[f"a{k}"] = {"res": [], "caps": [], "pairs": [],
                         "driver": {"cell": CELL, "pin": "X", "inst": f"g{k}", "node": f"g{k}:X"}, "sinks": []}
        cases.append({"net": f"v{k}", "state": "low", "reason": "pending", "bound_v": 1.0, "margin_v": 0.5,
                      "aggressors": [{"net": f"a{k}", "ramp_s": 1e-10, "swing_v": 1.8}],
                      "receivers": [{"inst": f"r{k}", "pin": "A", "node": "r:A", "cell": CELL, "margin_v": 0.5,
                                     "bound_v": 1.0, "state_changing_input": False}]})
    slews = {f"g{k}/A": (1e-10, 1e-10) for k in range(4)}
    slews["_windows"] = {f"g{k}/X": {"rise": (0.0, 1e-9)} for k in range(4)}
    return {"nets": nets}, cases, slews


def simulated(case, spef):
    """The stand-in ngspice: a bump that depends on the victim's own wire."""
    level = 0.1 * spef["nets"][case["net"]]["res"][0][2]
    key = f"{case['receivers'][0]['inst']}/A"
    return {"receiver_max_v": level, "receivers_v": {key: level}, "receivers_level_v": {key: level},
            "passes": [{"attempt": "probe", "retry": False, "reused_probe": False, "ngspice_seconds": 1.5,
                        "parse_seconds": 0.1, "rows": 10, "columns": 3, "waveform_bytes": 100}],
            "stage_seconds": {"ngspice": 1.5}}


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(glitch_shards, "_simulator", lambda: SIM)
    monkeypatch.setattr(GlitchShards, "_prepare_views", lambda *_: None)

    def build(name, drive_ohm=10.0, **options):
        spef, cases, slews = design(drive_ohm)
        libs = [{"voltage": 1.8, "cells": {CELL: {"pins": {}}}}]
        analysed = [("tt", spef, cases, libs, ("tt.lib",), {}, slews)]
        shards = GlitchShards(tmp_path / name, **options)
        view = shards.root / "views" / "0"
        view.mkdir(parents=True)
        (view / "cells.sp").write_text(".subckt buf A X VGND VPWR\n.ends\n")
        (view / "models.sp").write_text(".model n nmos\n")
        (view / "files.json").write_text(json.dumps({"paths": ["cells.sp", "models.sp"],
                                                     "ports": {CELL: ["A", "VGND", "VPWR", "X"]}}))
        pending = [(case, (("tt.lib",), spef, libs, slews)) for case in cases]
        return shards, analysed, pending

    return build


def publish_ranges(shards, analysed, pending, round_name="tier2", simulator=SIM):
    """What `glitch_shards run` writes for every planned case, one range per corner."""
    plan = json.loads((shards.root / round_name / "cases.json").read_text())
    _, spef, cases, libs, key, _, slews = analysed[0]
    view = shards._views(analysed, key)[key]
    digest = glitch_shards.corner_digest(libs, view, {})
    native = [[index, simulated(cases[case_index], spef), 1.5, 0.0] for case_index, index in plan[0]]
    meta = {"format": glitch_shards.REUSE_FORMAT, "simulator": simulator,
            "fingerprints": [glitch_shards.case_fingerprint(cases[case_index], spef, slews, view[3], digest)
                             for case_index, _ in plan[0]]}
    if native:
        path = shards.root / round_name / "results" / "r0.json"
        path.write_text(json.dumps([round_name, 0, 0, len(native), 4, native, meta]))
    return [index for _, index in plan[0]]


class Gate:
    """glitch_deck_cache.DeckCache's gate as an intermediate repair round opens it."""
    read = True

    def __init__(self):
        self.disabled = None

    def disable(self, reason):
        self.disabled = reason


def test_fingerprint_covers_what_the_case_simulation_reads():
    spef, cases, slews = design()
    ports = {CELL: ["A", "VGND", "VPWR", "X"]}
    base = glitch_shards.case_fingerprint(cases[0], spef, slews, ports, "corner")
    changed = []
    for mutate in (lambda s, c, w: c[0]["aggressors"][0].update(ramp_s=2e-10),
                   lambda s, c, w: s["nets"]["v0"]["caps"][0].__setitem__(1, 2e-15),
                   lambda s, c, w: s["nets"]["a0"]["driver"].update(cell="sky130_fd_sc_hd__buf_2"),
                   lambda s, c, w: w.__setitem__("g0/A", (3e-10, 3e-10)),
                   lambda s, c, w: w["_windows"].__setitem__("g0/X", {"rise": (0.0, 2e-9)}),
                   lambda s, c, w: c[0]["receivers"][0].update(margin_v=0.4)):
        s, c, w = copy.deepcopy((spef, cases, slews))
        mutate(s, c, w)
        changed.append(glitch_shards.case_fingerprint(c[0], s, w, ports, "corner"))
    assert base not in changed and len(set(changed)) == len(changed)
    assert glitch_shards.case_fingerprint(cases[0], spef, slews, ports, "other corner") != base
    s, c, w = copy.deepcopy((spef, cases, slews))
    s["nets"]["v3"]["caps"][0][1] = 9e-15  # another victim's wire
    w["g3/A"] = (9e-10, 9e-10)  # another aggressor's driver
    c[0].update(verdict="PASS", reason="bound", simulation={"x": 1})  # verdicts are not inputs
    assert glitch_shards.case_fingerprint(c[0], s, w, ports, "corner") == base


def test_repair_round_simulates_only_changed_cases_with_full_run_verdicts(make, monkeypatch):
    first, analysed, pending = make("round1")
    with pytest.raises(IncompleteRound, match="0/4"):
        first.merge("tier2", analysed, pending, {}, 4)
    publish_ranges(first, analysed, pending)
    first.merge("tier2", analysed, pending, {}, 4)

    # The repair touched victim v0's wire only.
    full, analysed_full, pending_full = make("full", drive_ohm=3.0)
    with pytest.raises(IncompleteRound):
        full.merge("tier2", analysed_full, pending_full, {}, 4)
    publish_ranges(full, analysed_full, pending_full)
    full.merge("tier2", analysed_full, pending_full, {}, 4)

    gate = Gate()
    monkeypatch.setattr(glitch_deck_cache, "AUDIT_FRACTION", 0.0)
    reuse, analysed_r, pending_r = make("reuse", drive_ohm=3.0, reuse_from=first.root, cache=gate)
    with pytest.raises(IncompleteRound, match="2/4"):
        reuse.merge("tier2", analysed_r, pending_r, {}, 4)
    reused = json.loads((reuse.root / "tier2" / "reused.json").read_text())
    assert [(r[0], r[3]) for r in reused["records"]] == [(1, True), (2, False), (3, False)]  # first hit audited
    assert publish_ranges(reuse, analysed_r, pending_r) == [0, 1]
    out = reuse.merge("tier2", analysed_r, pending_r, {}, 4)
    assert out["reused_results"] == 2 and out["simulated_decks"] == 2
    assert [c["verdict"] for c, _ in pending_r] == [c["verdict"] for c, _ in pending_full]
    assert [c["simulation"]["receiver_max_v"] for c, _ in pending_r] == [
        c["simulation"]["receiver_max_v"] for c, _ in pending_full]
    assert pending_r[2][0]["simulation"]["reused_from"]["source"] == "tier2/r0.json"
    assert "stage_seconds" not in pending_r[2][0]["simulation"]
    assert reuse.reuse_summary["hits"] == 2 and reuse.reuse_summary["self_audit"]["identical"] == 1
    assert not reuse.reuse_summary["disabled"] and gate.disabled is None

    # A pass that may not reuse (round 0, final, official) refuses a round planned with reuse.
    fresh = GlitchShards(reuse.root)
    with pytest.raises(IncompleteRound, match="may not use"):
        fresh.merge("tier2", analysed_r, pending_r, {}, 4)


def test_reuse_fails_closed(make, monkeypatch):
    first, analysed, pending = make("round1")
    with pytest.raises(IncompleteRound):
        first.merge("tier2", analysed, pending, {}, 4)
    publish_ranges(first, analysed, pending)
    stored = first.root / "tier2" / "results" / "r0.json"
    data = json.loads(stored.read_text())
    data[5][3][1] = {"error": "deck did not complete"}  # a failed result is never reused
    stored.write_text(json.dumps(data))

    gate = Gate()
    reuse, analysed_r, pending_r = make("reuse", drive_ohm=3.0, reuse_from=first.root, cache=gate)
    with pytest.raises(IncompleteRound):
        reuse.merge("tier2", analysed_r, pending_r, {}, 4)
    reused = json.loads((reuse.root / "tier2" / "reused.json").read_text())
    assert [r[0] for r in reused["records"]] == [1, 2]
    # Another ngspice in a range: refused.
    publish_ranges(reuse, analysed_r, pending_r, simulator="b" * 64)
    with pytest.raises(IncompleteRound, match="another ngspice"):
        reuse.merge("tier2", analysed_r, pending_r, {}, 4)
    # The audited hit differs from its stored result: reported, and the gate's cache is disabled.
    publish_ranges(reuse, analysed_r, pending_r)
    path = reuse.root / "tier2" / "results" / "r0.json"
    data = json.loads(path.read_text())
    audited = [r[0] for r in reused["records"] if r[3]]
    for record in data[5]:
        if record[0] in audited:
            record[1]["receiver_max_v"] += 1e-9
    path.write_text(json.dumps(data))
    reuse.merge("tier2", analysed_r, pending_r, {}, 4)
    assert reuse.reuse_summary["disabled"] and reuse.reuse_summary["self_audit"]["different"]
    assert gate.disabled
    # A case's inputs changed after the round was planned: refused.
    again, analysed_a, pending_a = make("reuse-moved", drive_ohm=3.0, reuse_from=first.root, cache=Gate())
    with pytest.raises(IncompleteRound):
        again.merge("tier2", analysed_a, pending_a, {}, 4)
    analysed_a[0][6]["g2/A"] = (5e-10, 5e-10)
    with pytest.raises(IncompleteRound, match="changed since"):
        again.merge("tier2", analysed_a, pending_a, {}, 4)


def test_reuse_opens_only_in_an_intermediate_repair_round(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / glitch_deck_cache.CACHE_REL).mkdir(parents=True)
    request = project / glitch_deck_cache.REQUEST_REL
    for body, opens in (({}, False), ({"victims": {"v0": 1}}, True), ({"victims": {"v0": 1}, "final": True}, False)):
        request.write_text(json.dumps(body))
        cache = glitch_deck_cache.for_project(project)
        assert bool(cache and cache.read) is opens
