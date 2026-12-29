"""Two-stage tier-2 numerics of the glitch row (owner step-70 plan r2, D4 with WP5.6/5.7): the candidate
decides only a clear PASS, every other case is decided by the original `tran 2p` decks (REF-B near the margin)."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch


def test_candidate_model_pruning_preserves_complete_selected_cards(tmp_path):
    model = tmp_path / "models_used.sp"
    parameter = b".param p=1\r\n"
    selected = b".model fet.2 nmos\r\n* retained comment\r\n + level=54 vth0={p}\r\n"
    discarded = b".model fet.1 nmos\r\n* discarded bin comment\r\n + level=54\r\n"
    unbinned = b".model diode d is=1e-14\r\n"
    model.write_bytes(parameter + discarded + selected + unbinned)
    ports = {"inv": ["A", "Y", "VPWR", "VGND"], "unused": ["A", "Y"]}
    spef = {"nets": {"v": {"driver": {"cell": "INV"}, "sinks": []}}}

    def inventory(argv, cwd):
        assert cwd == tmp_path
        deck = argv[-1].read_text()
        assert "Xinventory_0 n0_0 n0_1 vdd 0 inv\n" in deck
        assert "unused" not in deck
        assert "show m : l" in deck
        return SimpleNamespace(returncode=0, stdout="    model      = xinventory_0.x0:fet.2\n", stderr="")

    glitch.prepare_candidate_models(tmp_path, tmp_path / "cells.sp", model, ports, [spef],
                                    [{"voltage": 1.8}], "VPWR", "VGND", inventory)
    assert (tmp_path / "candidate_models.sp").read_bytes() == parameter + selected + unbinned


def _settle(monkeypatch, tmp_path, outcomes, two_stage, case=None):
    """settle() with simulate_case standing in: `outcomes` maps the deck folder name to a result."""
    monkeypatch.setattr(glitch, "spice_views", lambda *a, **k: ("c.sp", "m.sp", {}))
    monkeypatch.setattr(glitch, "deck_gap", lambda *a, **k: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *a, **k: set())
    calls = []

    def simulate_case(case, *args, numerics=None, offsets=None, shifts=None, timing=None, start_delay=0.0):
        directory = args[7]
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "aligned.txt").write_text("scratch waveform")
        calls.append((directory.name, numerics, shifts))
        return dict(outcomes[directory.name])
    monkeypatch.setattr(glitch, "simulate_case", simulate_case)
    case = case or {"net": "v", "state": "low", "bound_v": 5.0, "margin_v": 1.0, "verdict": "NOT_MEASURED",
                    "reason": "pending", "aggressors": [],
                    "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": 1.0,
                                   "bound_v": 5.0, "state_changing_input": False}]}
    stats = glitch.settle([(case, ("corner", {"nets": {}}, [{"voltage": 5.0}], {}))], cell_sources=[],
                          tech_dir="t", power="VDD", ground="VSS", folder=tmp_path, run=None, seconds=None,
                          workers=1, two_stage=two_stage)
    assert not list(tmp_path.rglob("*.txt"))
    return case, stats, calls


def _deck(level, retry=False, attempt="aligned"):
    return {"receiver_max_v": level, "receivers_v": {"u_r/A": level}, "receivers_level_v": {"u_r/A": level},
            "shifts": {}, "passes": [{"attempt": attempt, "retry": retry, "reused_probe": False, "ngspice_seconds": 1.0,
                                      "parse_seconds": 0.1, "rows": 10, "columns": 3, "waveform_bytes": 100}]}


TS = {"candidate": "C1", "tmax": "50p", "options": "trtol=1 chgtol=1e-16",
      "candidate_error_v": 0.005, "base_error_v": 0.028}


def test_candidate_decides_only_a_pass_beyond_the_guard_band(monkeypatch, tmp_path):
    # guard band = max(2 x 5 mV, 1 % of 1 V) = 10 mV: 0.98 V is decided by the candidate
    case, stats, calls = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.98)}, TS)
    assert [c[0] for c in calls] == ["candidate"] and calls[0][1] is TS
    assert case["verdict"] == "PASS" and case["simulation"]["numerics"] == "C1"
    assert stats["decided_by_numerics"] == {"C1": 1}
    assert stats["passes"]["attempts"] == {"candidate_aligned": 1}


@pytest.mark.parametrize("candidate", [
    _deck(0.991),                    # inside the guard band
    _deck(1.2),                      # candidate FAIL: the original decides, never the candidate
    _deck(0.5, retry=True),          # a retried candidate deck is not a candidate result
    {"error": "x", "reason": "deck_incomplete", "passes": []},  # incomplete
    {**_deck(0.5), "receivers_v": {"u_r/A": 6.0}},  # bump above the receiver's bound
    {**_deck(0.5), "receivers_level_v": {}},          # a receiver not measured
])
def test_everything_else_is_decided_by_the_original_decks(monkeypatch, tmp_path, candidate):
    case, stats, calls = _settle(monkeypatch, tmp_path, {"candidate": candidate, "deck_0000": _deck(0.5)}, TS)
    assert [c[0] for c in calls] == ["candidate", "deck_0000"] and calls[1][1] is None
    assert case["verdict"] == "PASS" and case["simulation"]["numerics"] == "original"
    assert case["simulation"]["receivers_level_v"] == {"u_r/A": 0.5}
    assert stats["decided_by_numerics"] == {"original": 1}


def test_candidate_pass_never_hides_an_original_fail(monkeypatch, tmp_path):
    case, _, _ = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.995), "deck_0000": _deck(1.01)}, TS)
    assert case["verdict"] == "FAIL" and case["simulation"]["numerics"] == "original"


def test_window_traces_are_scratch_after_the_receiver_is_decided(monkeypatch, tmp_path):
    def linear_waveforms(case, spef, directory, run, period, *, timing):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "window_linear.txt").write_text("scratch linear waveform")

    def window_resolve(case, aligned, replay, spef, slews, *, waveforms, **options):
        waveforms(1e-9)
        return replay({}, aligned["shifts"])

    monkeypatch.setattr(glitch, "linear_waveforms", linear_waveforms)
    monkeypatch.setattr(glitch, "window_resolve", window_resolve)
    case, _, calls = _settle(monkeypatch, tmp_path, {"deck_0000": _deck(1.1), "window": _deck(0.9)}, None)

    assert [name for name, _, _ in calls] == ["deck_0000", "window"]
    assert case["verdict"] == "PASS"
    assert case["simulation"]["receivers_level_v"] == {"u_r/A": 0.9}


def test_original_pass_within_its_own_error_of_the_margin_is_decided_by_ref_b(monkeypatch, tmp_path):
    # base error 28 mV > 1 % of 1 V: an original 0.98 V PASS (20 mV from the margin) goes to REF-B
    case, stats, calls = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.995), "deck_0000": _deck(0.98),
                                                         "reference": _deck(1.002)}, TS)
    assert [c[0] for c in calls] == ["candidate", "deck_0000", "reference"]
    assert calls[2][1] == {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS} and calls[2][2] == {}
    assert case["verdict"] == "FAIL" and case["simulation"]["numerics"] == "REF-B"
    assert case["simulation"]["original_receivers_level_v"] == {"u_r/A": 0.98}
    # an incomplete REF-B deck leaves the case unresolved (fail closed), not the original PASS
    case, _, _ = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.995), "deck_0000": _deck(0.98),
                                                 "reference": {"error": "x", "reason": "deck_incomplete"}}, TS)
    assert case["verdict"] == "NOT_MEASURED" and case["simulation"]["numerics"] == "REF-B"
    # where the original's error is below 1 % of the margin, no REF-B deck runs
    case, _, calls = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.995), "deck_0000": _deck(0.995)},
                             {**TS, "base_error_v": 0.009})
    assert [c[0] for c in calls] == ["candidate", "deck_0000"] and case["simulation"]["numerics"] == "original"


def test_without_two_stage_only_the_original_decks_run(monkeypatch, tmp_path):
    case, stats, calls = _settle(monkeypatch, tmp_path, {"deck_0000": _deck(0.98)}, None)
    assert [c[0] for c in calls] == ["deck_0000"] and calls[0][1] is None
    assert "numerics" not in case["simulation"] and "decided_by_numerics" not in stats


def test_two_stage_is_listed_only_for_pdks_that_met_the_criteria():
    assert set(glitch.TWO_STAGE) == {"gf180mcuD", "sky130A"}  # each met WP5.6 and WP5.7 on its own measured sets
    sky = glitch.TWO_STAGE["sky130A"]
    assert sky["candidate"] == "C2" and sky["candidate_error_v"] < sky["base_error_v"]
    entry = glitch.TWO_STAGE["gf180mcuD"]
    assert entry["candidate"] == "C2" and "reltol=1e-4" in entry["options"]
    assert entry["candidate_error_v"] < entry["base_error_v"]  # WP5.6 (2): candidate no worse than the original


def test_guard_band_and_ref_b_rule_use_the_measured_maxima():
    entry = glitch.TWO_STAGE["gf180mcuD"]
    case = {"receivers": [{"inst": "u", "pin": "A", "margin_v": 1.5, "bound_v": None}]}
    ok = lambda level: {"receiver_max_v": level, "receivers_v": {"u/A": level}, "receivers_level_v": {"u/A": level},  # noqa: E731
                        "passes": []}
    guard = max(2 * entry["candidate_error_v"], 0.015)  # 1 % of a 1.5 V margin exceeds 2 x 5.75 mV
    assert glitch.candidate_decides(case, ok(1.5 - guard - 1e-3), entry)
    assert not glitch.candidate_decides(case, ok(1.5 - guard + 1e-3), entry)
    # tran 2p's own error (71.3 mV bound) exceeds 1 % of 1.5 V: an original PASS within it of the margin goes to REF-B
    assert glitch.reference_decides(case, ok(1.5 - 0.070), entry["base_error_v"])
    assert not glitch.reference_decides(case, ok(1.5 - 0.075), entry["base_error_v"])
    assert not glitch.reference_decides(case, ok(1.6), entry["base_error_v"])  # a FAIL stays the original's


# ------------- bad waveforms (plan §6 item 4): a candidate never decides on them, and the original fails closed
def _deck_text(case, *args, **kwargs):
    return "* fake\nVSUP vdd 0 5\n.option method=gear\n", ["n_u_r_A"], ["n_adrv0"]


def _wave_writer(kind):
    """ngspice standing in: `kind` is good, missing, damaged, zero, short or stale (writes nothing new)."""
    import re as _re
    from types import SimpleNamespace

    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        wave = Path(_re.search(r"wrdata (\S+)", deck)[1])
        end = float(_re.search(r"tran 2p (\S+)", deck)[1])
        count = 201
        rows = [f"{end * i / 200:.6g} {0.3 if 6e-9 < end * i / 200 < 7e-9 else 0.0:.6g} "
                f"{5.0 if end * i / 200 > 6e-9 else 0.0:.6g} {i}" for i in range(count)]
        if kind == "short":
            rows = rows[:120]
            count = 120
        if kind == "damaged":
            rows[150] = rows[150][:5]
        if kind == "zero":
            rows = []
        if kind not in ("missing", "stale"):
            wave.write_text("\n".join(rows) + ("\n" if rows else ""))
        return SimpleNamespace(returncode=0, stdout=f"No. of Data Rows : {count}\n", stderr="")
    return run


@pytest.mark.parametrize("kind", ["missing", "damaged", "stale", "zero", "short"])
def test_bad_waveforms_never_decide_and_the_original_stays_unresolved(monkeypatch, tmp_path, kind):
    monkeypatch.setattr(glitch, "deck", _deck_text)
    case = {"net": "v", "state": "low", "aggressors": [{"net": "a"}],
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": 1.0,
                           "bound_v": 5.0, "state_changing_input": False}]}
    spef = {"nets": {"v": {"sinks": [{"inst": "u_r", "pin": "A", "node": "u_r:A"}]}}}
    args = (spef, [{"voltage": 5.0}], "c.sp", "m.sp", "VDD", "VSS", {})
    good = glitch.simulate_case(case, *args, tmp_path / "good", _wave_writer("good"), tmp_path,
                                numerics=glitch.TWO_STAGE["gf180mcuD"])
    assert good["receivers_level_v"] == {"u_r/A": pytest.approx(0.3)}
    folder = tmp_path / kind
    if kind == "stale":  # a waveform left from an earlier run in the same place
        folder.mkdir()
        for name in ("probe.txt", "aligned.txt"):
            (folder / name).write_text((tmp_path / "good" / name).read_text() if (tmp_path / "good" / name).exists()
                                       else (tmp_path / "good" / "probe.txt").read_text())
    bad = glitch.simulate_case(case, *args, folder, _wave_writer(kind), tmp_path,
                               numerics=glitch.TWO_STAGE["gf180mcuD"])
    assert bad.get("receiver_max_v") is None and bad["reason"] == "deck_incomplete"
    assert not glitch.candidate_decides(case, bad, glitch.TWO_STAGE["gf180mcuD"])
    original = glitch.simulate_case(case, *args, tmp_path / f"{kind}_o", _wave_writer(kind), tmp_path)
    glitch._decide(case, original)
    assert case["verdict"] == "NOT_MEASURED"


@pytest.mark.parametrize("no_retry", [False, True])
def test_an_incomplete_candidate_decision_deck_is_not_retried(monkeypatch, tmp_path, no_retry):
    """Ruling: an unfinished candidate decision-tier deck goes to REF-B with no retry (numerics "no_retry")."""
    monkeypatch.setattr(glitch, "deck", _deck_text)
    case = {"net": "v", "state": "low", "aggressors": [{"net": "a"}],
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": 1.0,
                           "bound_v": 5.0, "state_changing_input": False}]}
    spef = {"nets": {"v": {"sinks": [{"inst": "u_r", "pin": "A", "node": "u_r:A"}]}}}
    args = (spef, [{"voltage": 5.0}], "c.sp", "m.sp", "VDD", "VSS", {})
    from types import SimpleNamespace
    ran = []

    def run(argv, cwd):  # ngspice standing in: every transient aborts
        ran.append(Path(argv[-1]).name)
        return SimpleNamespace(returncode=0, stdout="tran simulation(s) aborted\n", stderr="")
    numerics = {**glitch.TWO_STAGE["gf180mcuD"], **({"no_retry": True} if no_retry else {})}
    result = glitch.simulate_case(case, *args, tmp_path / "c", run, tmp_path, numerics=numerics)
    assert result.get("receiver_max_v") is None and result["reason"] == "deck_incomplete"
    retried = [name for name in ran if name.endswith(("_retry.sp", "_aids.sp"))]
    assert (retried == []) == no_retry and ran


# ------------- with the repair-loop deck cache (glitch_deck_cache, v1.47.92)
def _victim_case():
    return {"net": "v", "state": "low", "aggressors": [{"net": "a"}], "bound_v": 5.0, "margin_v": 1.0,
            "verdict": "NOT_MEASURED", "reason": "pending",
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": 1.0,
                           "bound_v": 5.0, "state_changing_input": False}]}


SPEF = {"nets": {"v": {"sinks": [{"inst": "u_r", "pin": "A", "node": "u_r:A"}]}}}


def test_candidate_reference_and_original_decks_never_share_a_cache_key(monkeypatch, tmp_path):
    import glitch_deck_cache as cache_mod
    monkeypatch.setattr(glitch, "deck", _deck_text)
    args = (SPEF, [{"voltage": 5.0}], "c.sp", "m.sp", "VDD", "VSS", {})
    settings = {"original": None, "original_again": None, "C2": glitch.TWO_STAGE["gf180mcuD"],
                "REF-B": {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS}}
    keys = {}
    for name, numerics in settings.items():
        folder = tmp_path / name
        glitch.simulate_case(_victim_case(), *args, folder, _wave_writer("good"), tmp_path, numerics=numerics)
        keys[name] = cache_mod.deck_key(folder / "probe.sp", "ngspice test", tmp_path)[0]
    assert keys["original"] == keys["original_again"]  # the key is the deck, not where it was written
    assert len({keys["original"], keys["C2"], keys["REF-B"]}) == 3


def test_a_candidate_pass_served_from_the_cache_in_a_repair_round_still_records_decided_by(monkeypatch, tmp_path):
    import glitch_deck_cache as cache_mod
    monkeypatch.setattr(glitch, "deck", _deck_text)
    monkeypatch.setattr(glitch, "spice_views", lambda *a, **k: ("c.sp", "m.sp", {}))
    monkeypatch.setattr(glitch, "deck_gap", lambda *a, **k: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *a, **k: set())
    ts = glitch.TWO_STAGE["gf180mcuD"]

    def round_(number, read):
        # audit_first off: the round has a single deck, which the first-hit self-audit would re-run
        cache = cache_mod.DeckCache(tmp_path / "cache", read=read, source={"round": number}, simulator="ngspice test",
                                    audit_first=False)
        case = _victim_case()
        stats = glitch.settle([(case, ("corner", SPEF, [{"voltage": 5.0}], {}))], cell_sources=[], tech_dir="t",
                              power="VDD", ground="VSS", folder=tmp_path / f"r{number}",
                              run=cache.runner(_wave_writer("good")), seconds=None, workers=1, two_stage=ts)
        return case, stats, cache.summary()
    case, stats, summary = round_(0, read=False)  # round 0 writes
    assert case["simulation"]["numerics"] == "C2" and summary["stored"] >= 1 and summary["hits"] == 0
    case, stats, summary = round_(1, read=True)  # intermediate repair round reads
    assert summary["hits"] >= 1 and summary["misses"] == 0
    assert case["verdict"] == "PASS" and case["simulation"]["numerics"] == "C2"
    assert stats["decided_by_numerics"] == {"C2": 1}


def test_a_candidate_bump_within_its_own_error_of_a_bound_goes_to_the_original_decks(monkeypatch, tmp_path):
    ts = {**TS, "candidate_error_v": 0.005}
    near = {**_deck(0.5), "receivers_v": {"u_r/A": 4.995}}  # bound 5.0 V: 4.995 + 2 x 5 mV > 5.0
    case, stats, calls = _settle(monkeypatch, tmp_path, {"candidate": near, "deck_0000": _deck(0.5)}, ts)
    assert [c[0] for c in calls] == ["candidate", "deck_0000"]
    assert case["simulation"]["numerics"] == "original"
    clear = {**_deck(0.5), "receivers_v": {"u_r/A": 4.985}}  # 4.985 + 0.010 < 5.0: the candidate may decide
    case, stats, calls = _settle(monkeypatch, tmp_path / "b", {"candidate": clear}, ts)
    assert case["simulation"]["numerics"] == "C1"


# ------------- the corner's reduced model file serves every numerics, not the candidate alone
def _settle_models(monkeypatch, tmp_path, outcomes, *, reduced, two_stage=None):
    """settle() over a prepared view: records the model file of each simulate_case call."""
    monkeypatch.setattr(glitch, "deck_gap", lambda *a, **k: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *a, **k: set())
    place = tmp_path / "view"
    place.mkdir()
    full = place / "models_used.sp"
    full.touch()
    if reduced:
        (place / "candidate_models.sp").touch()
    calls = []

    def simulate_case(case, spef, libs, cells, models, power, ground, ports, directory, *args, numerics=None,
                      offsets=None, shifts=None, timing=None, start_delay=0.0):
        calls.append((directory.name, Path(models).name))
        return dict(outcomes[len(calls) - 1] if isinstance(outcomes, list) else outcomes[directory.name])
    monkeypatch.setattr(glitch, "simulate_case", simulate_case)
    case = {"net": "v", "state": "low", "bound_v": 5.0, "margin_v": 1.0, "verdict": "NOT_MEASURED",
            "reason": "pending", "aggressors": [],
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": 1.0,
                           "bound_v": 5.0, "state_changing_input": False}]}
    glitch.settle([(case, ("corner", {"nets": {}}, [{"voltage": 5.0}], {}))], cell_sources=[], tech_dir="t",
                  power="VDD", ground="VSS", folder=tmp_path / "decks", run=None, seconds=None, workers=1,
                  two_stage=two_stage, prepared_views={"corner": (place, "c.sp", str(full), {})})
    return case, calls


def test_original_and_reference_decks_use_the_reduced_model_file(monkeypatch, tmp_path):
    case, calls = _settle_models(monkeypatch, tmp_path, {"candidate": _deck(0.995), "deck_0000": _deck(0.98),
                                                         "reference": _deck(1.002)}, reduced=True, two_stage=TS)
    assert calls == [("candidate", "candidate_models.sp"), ("deck_0000", "candidate_models.sp"),
                     ("reference", "candidate_models.sp")]
    assert case["verdict"] == "FAIL" and case["simulation"]["numerics"] == "REF-B"


def test_without_a_reduced_model_file_the_full_one_is_used(monkeypatch, tmp_path):
    _, calls = _settle_models(monkeypatch, tmp_path, {"deck_0000": _deck(0.98)}, reduced=False)
    assert calls == [("deck_0000", "models_used.sp")]


def test_an_original_deck_that_fails_on_the_reduced_file_runs_once_on_the_full_one(monkeypatch, tmp_path):
    failed = {"error": "x", "reason": "deck_incomplete", "passes": []}
    case, calls = _settle_models(monkeypatch, tmp_path, [failed, _deck(0.98)], reduced=True)
    assert calls == [("deck_0000", "candidate_models.sp"), ("deck_0000", "models_used.sp")]
    assert case["verdict"] == "PASS" and case["simulation"]["receivers_level_v"] == {"u_r/A": 0.98}


def test_the_window_deck_and_its_fallback_follow_the_model_file_of_the_aligned_deck(monkeypatch, tmp_path):
    def window_resolve(case, aligned, replay, spef, slews, **options):
        return replay({"a": 1e-9}, aligned["shifts"])
    monkeypatch.setattr(glitch, "window_resolve", window_resolve)
    failed = {"error": "x", "reason": "deck_incomplete", "passes": []}
    outcomes = [_deck(0.98), _deck(0.9)]
    _, calls = _settle_models(monkeypatch, tmp_path, outcomes, reduced=True)
    assert calls == [("deck_0000", "candidate_models.sp"), ("window", "candidate_models.sp")]
    # the aligned deck fell back to the full file: the window deck that follows stays on it
    (tmp_path / "second").mkdir()
    _, calls = _settle_models(monkeypatch, tmp_path / "second", [failed, _deck(0.98), _deck(0.9)], reduced=True)
    assert calls == [("deck_0000", "candidate_models.sp"), ("deck_0000", "models_used.sp"),
                     ("window", "models_used.sp")]


@pytest.mark.parametrize("source,expected", [
    ("aligned", "reference_retry"), ("probe-reused", "reference_retry"),
    ("discarded", "REF-B"), ("aids", "REF-B"), ("incomplete", "REF-B"),
])
def test_reference_retry_source(monkeypatch, tmp_path, source, expected):
    # Candidate and original retries never supply the reference reading.
    reference = _deck(1.002)
    aligned, = reference["passes"]
    failed = {**aligned, "rows": None, "columns": None, "parse_seconds": None}
    retry = {**aligned, "retry": True}
    if source == "aligned":
        reference["passes"] = [failed, retry]
    elif source == "probe-reused":
        reference["passes"] = [{**failed, "attempt": "probe"}, {**retry, "attempt": "probe"},
                               {**aligned, "reused_probe": True}]
    elif source == "discarded":
        reference["passes"] = [failed, retry, aligned]  # rejected read, then equivalent driver
    elif source == "aids":
        reference["passes"] = [failed, {**failed, "retry": True}, retry]
    else:
        reference = {"reason": "deck_incomplete", "error": "short read", "passes": [failed, retry]}
    case, stats, calls = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.5, retry=True),
                                                        "deck_0000": _deck(0.98, retry=True),
                                                        "reference": reference}, TS)
    assert calls[-1][1] == {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS}
    assert case["verdict"] == ("NOT_MEASURED" if source == "incomplete" else "FAIL")
    assert case["simulation"]["numerics"] == expected
    assert stats["decided_by_numerics"] == {expected: 1}


@pytest.mark.parametrize("peak,retried,expected", [
    (0.90, 2, "reference_retry"), (0.90, 3, "REF-B"),
    (1.10, 2, "reference_retry"), (1.10, 3, "REF-B"),
])
def test_distributed_reference_retry_source(monkeypatch, tmp_path, peak, retried, expected):
    from test_glitch_standard_b import LEGAL, SCREEN, TEST_ONLY, _case, _windows

    spef, slews = _windows()
    case = {**_case(), "bound_v": 1.8, "margin_v": 1.0}
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "shared_screen_tier", lambda *args: (SCREEN, False))
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    levels = iter(enumerate([0.1, 0.2, peak, 0.3]))

    def sample(*args, numerics, **kwargs):
        assert numerics == {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS}
        index, level = next(levels)
        result = _deck(level, retry=index == retried)
        if index == retried:
            result["passes"].insert(0, {**result["passes"][0], "retry": False, "rows": None})
        return {**result, "aggressor_crossings_s": LEGAL}

    monkeypatch.setattr(glitch, "simulate_case", sample)
    stats = glitch.settle([(case, ("key", spef, [{"voltage": 1.8}], slews))], cell_sources=[],
                          tech_dir=tmp_path, power="VDD", ground="VSS", folder=tmp_path, run=None,
                          seconds=None, workers=1, prepared_views={"key": (tmp_path, None, None, {})})
    assert case["standard_b"]["tier"] == "decision"
    assert case["verdict"] == ("FAIL" if peak > 1 else "PASS")
    assert case["simulation"]["receivers_level_v"] == {"u_r/A": peak}
    assert case["simulation"]["numerics"] == expected
    assert stats["decided_by_numerics"] == {expected: 1}


def _coupled(count=1):
    case = {"net": "v", "state": "low", "bound_v": 5.0, "margin_v": 1.0, "verdict": "NOT_MEASURED", "reason": "pending",
            "aggressors": [{"net": f"a{i}"} for i in range(count)],
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": 1.0,
                           "bound_v": 5.0, "state_changing_input": False}]}
    return case


ALLOWANCE = {"g_screen": 0, "a_screen_margin_fraction": 0.15, "g_align_margin_fraction": 0.07}


@pytest.mark.parametrize("simple, full, decks, verdict", [
    (0.84, None, ["candidate"], "PASS"),               # leaves the allowance: the simple deck decides, as before
    (0.86, 0.9, ["candidate", "full_load"], "PASS"),   # does not: the full-load deck decides
    (0.86, 1.05, ["candidate", "full_load"], "FAIL"),
])
def test_a_simple_deck_pass_needs_the_declared_screen_allowance(monkeypatch, tmp_path, simple, full, decks, verdict):
    monkeypatch.setattr(glitch, "declared_guards", lambda: ALLOWANCE)
    monkeypatch.setattr(glitch, "victim_hold_scenarios", lambda *a: [])
    case, _, calls = _settle(monkeypatch, tmp_path, {"candidate": _deck(simple), "full_load": _deck(full)}, TS, _coupled())
    assert [c[0] for c in calls] == decks and case["verdict"] == verdict
    if full:
        assert calls[1][1] == {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS}
        assert case["simulation"]["simple_deck_level_v"] == {"u_r/A": simple}


def test_an_incomplete_full_load_deck_never_leaves_the_simple_pass(monkeypatch, tmp_path):
    monkeypatch.setattr(glitch, "declared_guards", lambda: ALLOWANCE)
    monkeypatch.setattr(glitch, "victim_hold_scenarios", lambda *a: [])
    case, _, _ = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.9), "full_load": {
        "error": "x", "reason": "deck_incomplete", "passes": []}}, TS, _coupled())
    assert case["verdict"] == "NOT_MEASURED"


def test_a_simple_deck_fail_and_a_run_without_a_declaration_are_unchanged(monkeypatch, tmp_path):
    monkeypatch.setattr(glitch, "declared_guards", lambda: ALLOWANCE)
    case, _, calls = _settle(monkeypatch, tmp_path, {"candidate": _deck(1.2), "deck_0000": _deck(1.1)}, TS, _coupled())
    assert case["verdict"] == "FAIL" and "full_load" not in [c[0] for c in calls]  # never cleared by another deck
    monkeypatch.setattr(glitch, "declared_guards", lambda: None)
    case, _, calls = _settle(monkeypatch, tmp_path, {"candidate": _deck(0.9)}, TS, _coupled())
    assert case["verdict"] == "PASS" and [c[0] for c in calls] == ["candidate"]


def test_only_a_simple_deck_with_a_neighbour_is_asked_for_room():
    result = _deck(0.9)
    assert glitch.simple_deck_lacks_room(_coupled(), result, ALLOWANCE) == ["u_r/A"]
    assert glitch.simple_deck_lacks_room(_coupled(0), result, ALLOWANCE) == []
    assert glitch.simple_deck_lacks_room({**_coupled(), "endpoint_gaps": {"a0": {}}}, result, ALLOWANCE) == []
