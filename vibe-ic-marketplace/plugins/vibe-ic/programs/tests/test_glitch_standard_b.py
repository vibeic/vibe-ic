"""Standard B for distributed multi-aggressor victims: inert without the owner's declaration."""
import json
import math
import threading

import pytest

import glitch_noise as glitch


def _deck(level):
    return {"receiver_max_v": level, "receivers_v": {"u_r/A": level}, "receivers_level_v": {"u_r/A": level},
            "shifts": {}, "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}]}

TEST_ONLY = {"authority": "TEST ONLY - not a declaration", "g_screen": 0.25, "g_align_v": 0.05}
SPANS = {"a": (1e-9, 2e-9), "b": (3e-9, 4e-9)}


def _declare(tmp_path, entry):
    path = tmp_path / "rtl_conventions.json"
    path.write_text(json.dumps({"other": {}, **({glitch.GUARD_CONVENTION: entry} if entry is not None else {})}))
    return path


def test_the_shipped_conventions_declare_usable_guards_with_their_authority():
    guards = glitch.declared_guards()
    assert guards is not None and guards["authority"].strip()
    assert guards["declaration"] == "flow/rtl_conventions.json#distributed_glitch_guard_bands"
    assert all(guards[k] >= 0 for k in guards if k not in ("authority", "declaration"))


@pytest.mark.parametrize("entry", [
    None, {}, {"g_screen": 0.1, "g_align_v": 0.01},  # no authority
    {"authority": "x", "g_screen": -0.1, "g_align_v": 0.01},
    {"authority": "x", "g_screen": 0.1},
    {"authority": "x", "g_screen": 0.1, "g_align_v": 0.01, "g_align_margin_fraction": 0.1},
    {"authority": "x", "g_screen": True, "g_align_v": 0.01},
    {"authority": "x", "g_screen": float("nan"), "g_align_v": 0.01},
    {"authority": "x", "g_screen": 0.1, "g_align_v": 0.01, "a_screen_v": 0.01, "a_screen_margin_fraction": 0.1},
    {"authority": "x", "g_screen": 0.1, "g_align_v": 0.01, "a_screen_v": -0.01}])
def test_an_absent_or_unusable_declaration_is_no_declaration(tmp_path, entry):
    assert glitch.declared_guards(_declare(tmp_path, entry)) is None


def test_a_declaration_names_its_source(tmp_path):
    guards = glitch.declared_guards(_declare(tmp_path, TEST_ONLY))
    assert guards["g_screen"] == 0.25 and guards["g_align_v"] == 0.05
    assert guards["declaration"] == "flow/rtl_conventions.json#distributed_glitch_guard_bands"
    assert glitch._align_guard({"g_align_margin_fraction": 0.1}, 0.5) == pytest.approx(0.05)
    assert glitch._screen_offset(guards, 0.5) == 0.0
    guards = glitch.declared_guards(_declare(tmp_path, {**TEST_ONLY, "a_screen_margin_fraction": 0.05}))
    assert guards["a_screen_margin_fraction"] == 0.05 and glitch._screen_offset(guards, 0.5) == pytest.approx(0.025)


def _case(margin=1.0):
    return {"net": "v", "state": "low", "endpoint_gaps": {"a": {}}, "aggressors": [{"net": "a"}, {"net": "b"}],
            "holding_ohm": 100, "wire_ohm": 10, "holding_basis": glitch.HOLDING_LABEL,
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "r", "margin_v": margin,
                           "bound_v": None, "state_changing_input": False}]}


def _windows():
    spef = {"nets": {net: {"driver": {"node": net}} for net in SPANS}}
    slews = {"_windows": {net: {"rise": span} for net, span in SPANS.items()},
             "_clocks": {"clk": 10e-9}, "_propagated": {"clk"}}
    return spef, slews


def _level(level, crossings):
    return {**_deck(level), "aggressor_crossings_s": crossings}


SCREEN = {"U_all_v": {"d": 0.2, "r": 2.0}, "U_win_v": {"d": 0.2, "r": 1.5},
          "offsets_all_s": {"a": 0.0, "b": 1e-10}, "offsets_win_s": {"a": 0.0, "b": 2.5e-9}}
LEGAL = {"a": 1.5e-9, "b": 3.5e-9}
ILLEGAL = {"a": 6e-9, "b": 6e-9}


def _decide(levels, legal=(True, True, True, True), guards=None, screen=SCREEN):
    """Main's _distributed_window, then the decision tier, with native levels per sample:
    all-aligned, window centres, linear worst (all-alignment), linear worst (window)."""
    spef, slews = _windows()
    case = _case()
    aligned = _level(levels[0], LEGAL if legal[0] else ILLEGAL)
    replies = iter([_level(level, LEGAL if ok else ILLEGAL) for level, ok in zip(levels[1:], legal[1:])])
    replay = lambda offsets, shifts: next(replies)
    unresolved = glitch.window_resolve(case, aligned, replay, spef, slews, waveforms=lambda _: {})
    if unresolved.get("reason") != "distributed_window_unresolved":
        glitch._decide(case, unresolved)
        return case
    result = glitch.standard_b_decision(case, aligned, unresolved, replay, spef, slews, screen,
                                        guards or {**TEST_ONLY, "declaration": "test"})
    glitch._decide(case, result)
    return case


def test_decision_tier_passes_only_with_the_guard_clear_of_every_margin():
    case = _decide([0.80, 0.85, 0.90, 0.94])
    assert (case["verdict"], case["reason"]) == ("PASS", "standard_b_decision")
    assert case["standard_b"]["max_level_v"] == {"u_r/A": 0.94}
    assert [s["sample"] for s in case["standard_b"]["samples"]] == [
        "all_aligned", "window_centres", "linear_worst_all", "linear_worst_window"]
    assert case["simulation"]["receivers_level_v"] == {"u_r/A": 0.94}


def test_inside_the_alignment_guard_is_not_measured():
    case = _decide([0.80, 0.85, 0.90, 0.96])
    assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "distributed_guard_band")


def test_a_legal_sample_above_the_margin_fails_and_an_illegal_one_does_not():
    case = _decide([0.80, 0.85, 1.20, 0.90])
    assert (case["verdict"], case["reason"]) == ("FAIL", "simulated")
    assert case["standard_b"]["decided_by"] == "linear_worst_all"
    case = _decide([0.80, 0.85, 1.20, 0.90], legal=(True, True, False, True))
    assert case["verdict"] == "NOT_MEASURED"  # never PASS with a sample above the margin


def test_main_failures_are_untouched():
    case = _decide([1.20, 0.5, 0.5, 0.5])  # legal all-aligned failure: main's FAIL
    assert (case["verdict"], case["reason"]) == ("FAIL", "simulated") and "standard_b" not in case


def test_only_finished_victims_lend_their_slot(monkeypatch):
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: True)
    busy = threading.Barrier(2)
    tail = threading.Event()

    def simulate(case, i, submit_idle):
        extra = submit_idle(lambda: None)
        busy.wait()
        if i == 1:
            tail.wait()
            return extra is None and submit_idle(threading.get_ident).result() != threading.get_ident()
        return extra

    pending = [({"bound_v": 1, "margin_v": 1}, i) for i in range(2)]
    records = glitch.simulation_records(pending, simulate, 2, share_pool=True)
    first = next(records)
    tail.set()
    assert first[:2] == (0, None)
    assert [(i, result) for i, result, *_ in records] == [(1, True)]


@pytest.mark.parametrize("limit_gib, peak_mib, lent", [
    (24, None, 3),   # five decks of the largest child fit: all four workers run one
    (14, None, 2),   # three fit: two beside the caller's own, not none
    (8, None, 0),    # one fits
    (8, 230, 3)])    # the largest child was a screen; these decks are small
def test_memory_admits_the_decks_that_fit(tmp_path, monkeypatch, limit_gib, peak_mib, lent):
    import resource
    from pathlib import Path
    from types import SimpleNamespace

    (tmp_path / "cpu.max").write_text("400000 100000\n")
    (tmp_path / "memory.max").write_text(f"{limit_gib << 30}\n")
    (tmp_path / "memory.current").write_text(f"{1 << 30}\n")
    monkeypatch.setattr(glitch, "Path", lambda path: tmp_path if path == "/sys/fs/cgroup" else Path(path))
    monkeypatch.setattr(resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=int(4.3 * (1 << 20))))
    release = threading.Event()

    def simulate(case, i, submit_idle):
        futures = [submit_idle(release.wait, peak_mib and peak_mib << 20) for _ in range(4)]
        release.set()
        return sum(future is not None for future in futures)

    pending = [({"bound_v": 1, "margin_v": 1}, 0)]
    assert [r[1] for r in glitch.simulation_records(pending, simulate, 4, share_pool=True)] == [lent]


def test_idle_workers_lend_their_threads_to_decks_that_run_alone(monkeypatch):
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: True)

    def simulate(case, i, submit_idle):
        seen = []
        for decks in (1, 2, 3, 4, 7, 8, 9):
            with submit_idle.threads(decks) as threads:
                futures = [submit_idle(lambda: None) for _ in range(min(decks, 8) - 1)]
                assert None not in futures  # threads never keep a deck of the same batch waiting
                seen.append((decks, threads))
                [future.result() for future in futures]
        with submit_idle.threads() as first, submit_idle.threads() as second, submit_idle.threads() as third:
            return seen, (first, second, third)  # 7 idle workers: 3, 3 and 1 more

    pending = [({"bound_v": 1, "margin_v": 1}, 0)]
    lent = [r[1] for r in glitch.simulation_records(pending, simulate, 8, share_pool=True)]
    assert lent == [([(1, 4), (2, 4), (3, 2), (4, 2), (7, 1), (8, 1), (9, 1)], (4, 4, 2))]

    def busy(case, i, submit_idle):
        with submit_idle.threads() as threads:
            return threads
    lent = [r[1] for r in glitch.simulation_records(pending, busy, 1, share_pool=True)]
    assert lent == [1]  # one worker has nothing to lend


def test_a_deck_is_only_given_more_threads(tmp_path):
    deck, seen = tmp_path / "aligned.sp", []
    text = "* c\n.control\nset num_threads=1\nset numdgt=7\n.endc\n"
    for threads in (1, 4):
        deck.write_text(text)
        run = glitch._threaded_run(lambda argv, cwd: seen.append(deck.read_text()), threads)
        run(["ngspice", "-b", deck], tmp_path)
    assert seen == [text, text.replace("num_threads=1", "num_threads=4")]


@pytest.mark.parametrize("mode", ["parallel", "one_worker", "low_memory", "same", "incomplete", "illegal", "error"])
def test_shard_final_offsets_keep_native_order_and_failures(tmp_path, monkeypatch, mode):
    spef, slews = _windows()
    screen = dict(SCREEN)
    if mode == "same":
        screen["offsets_win_s"] = {"a": 0., "b": 1e-10 + 1e-17}
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: mode != "low_memory")
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: (screen, False))
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    calls = {}

    def sample(*args, offsets=None, shifts=None, timing, **kwargs):
        directory = args[8]
        if offsets is None:
            return _level(0.1, LEGAL)
        assert shifts == {}
        b = offsets["b"]
        assert b not in calls
        calls[b] = (directory.name, threading.get_ident(), id(timing))
        timing["waveform_read"] += 1
        if b == 1e-10:
            if mode == "incomplete":
                return {"error": "missing waveform", "reason": "deck_incomplete"}
            result = _level(1.1, ILLEGAL if mode == "illegal" else LEGAL)
            result["passes"].append({**result["passes"][0], "retry": True})
            return result
        if b == 2.5e-9 and mode == "error":
            raise OSError("window error")
        return _level(0.1, LEGAL)

    monkeypatch.setattr(glitch, "simulate_case", sample)
    pending = [({**_case(), "bound_v": 1, "margin_v": 1}, ("key", spef, [{"voltage": 1.8}], slews))]

    def run():
        return glitch.settle(pending, cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                             folder=tmp_path, run=None, seconds=None, workers=1 if mode == "one_worker" else 2,
                             prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)

    if mode == "error":
        with pytest.raises(OSError, match="window error"):
            run()
        assert len(calls) == 3 and not list(tmp_path.iterdir())
        return
    (_, result, _, _), = run()
    record = result["standard_b"]
    assert record["verdict"] == ("NOT_MEASURED" if mode in ("incomplete", "illegal") else "FAIL")
    expected = ["all_aligned", "window_centres", "linear_worst_all", "linear_worst_window"]
    assert [s["sample"] for s in record["samples"]] == (expected[:-1] if mode == "same" else expected)
    assert result["stage_seconds"]["waveform_read"] == len(calls) == (2 if mode == "same" else 3)
    if mode == "incomplete":
        assert record["samples"][2]["error"] == "missing waveform"
    else:
        assert [p["retry"] for p in result["passes"]] == [False, False, False, True] + [False] * (mode != "same")
    if mode in ("one_worker", "low_memory", "same"):
        assert len(set(calls.values())) == 1
    else:
        assert calls[2.5e-9][0] == "window"
        assert all(a != b for a, b in zip(calls[1e-10], calls[2.5e-9]))


@pytest.mark.parametrize("g_screen", [0.0, 0.5])
@pytest.mark.parametrize("g_align", [0.0, 0.05])
@pytest.mark.parametrize("legal", [True, False])
def test_the_v1_49_22_public_cases_never_pass(g_screen, g_align, legal):
    """574.07492 / 641.38690 mV against a 390 mV margin: no non-negative guard lets the decision tier pass
    either (the screen's U_lin on the real fixture is checked against its native level by the queue run)."""
    guards = {"authority": "TEST ONLY", "g_screen": g_screen, "g_align_v": g_align, "declaration": "test"}
    for level in (0.57407492, 0.64138690):
        spef, slews = _windows()
        case = _case(0.390)
        aligned = _level(level, LEGAL if legal else ILLEGAL)
        replay = lambda offsets, shifts: _level(0.2, LEGAL)
        unresolved = glitch.window_resolve(case, aligned, replay, spef, slews, waveforms=lambda _: {})
        result = (glitch.standard_b_decision(case, aligned, unresolved, replay, spef, slews, SCREEN, guards)
                  if unresolved.get("reason") == "distributed_window_unresolved" else unresolved)
        glitch._decide(case, result)
        assert case["verdict"] in ("FAIL", "NOT_MEASURED")


def test_screen_clears_on_the_tighter_linear_bound_and_a_valid_holding_model():
    case = _case()
    guards = {**TEST_ONLY, "g_screen": 0.25}
    assert not glitch.screen_clears(case, SCREEN, guards, 3.0)  # 1.5 x 1.25 > 1.0
    low = {"U_all_v": {"d": 0.2, "r": 0.9}, "U_win_v": {"d": 0.2, "r": 0.7}}
    assert glitch.screen_value(low, "r") == 0.7
    assert glitch.screen_clears(case, low, guards, 3.0)  # 0.7 x 1.25 <= 1.0
    assert not glitch.screen_clears(case, low, guards, 0.2)  # driver node beyond the chord's reach
    assert not glitch.screen_clears({**case, "holding_basis": "liberty"}, low, guards, 3.0)
    assert not glitch.screen_clears(case, {"error": "screen: failed"}, guards, 3.0)
    # the additive term: 0.7 x 1.25 + 0.2 x 1.0 > 1.0, + 0.1 V <= 1.0
    assert not glitch.screen_clears(case, low, {**guards, "a_screen_margin_fraction": 0.2}, 3.0)
    assert glitch.screen_clears(case, low, {**guards, "a_screen_v": 0.1}, 3.0)
    assert glitch.declared_guards.__doc__ and "a_screen" in glitch.declared_guards.__doc__


def test_screen_and_guard_verdicts_name_the_tier():
    case = _case()
    glitch._decide(case, {"standard_b": {"tier": "screen", "verdict": "PASS", "guards": TEST_ONLY}, "passes": []})
    assert (case["verdict"], case["reason"]) == ("PASS", "standard_b_screen")
    summary = glitch._standard_b_summary([{**case, "scope": "core", "aggressors": []}])
    assert summary["standard_b"]["by_tier_and_verdict"] == {"screen:PASS": 1}
    assert summary["standard_b"]["guards"] == TEST_ONLY
    assert glitch._standard_b_summary([_case()]) == {}


def test_screen_values_sum_each_aggressor_peak_and_find_its_worst_offset():
    dt = 1e-12
    h = {"a": {"d": [0.0] * 10, "r": [0.0, 0.1, 0.3, 0.2, 0.1, 0, 0, 0, 0, 0]},
         "b": {"d": [0.0] * 10, "r": [0.0, 0.0, 0.0, 0.0, 0.2, 0.4, 0.1, 0, 0, -0.1]}}
    case = {**_case(), "aggressors": [{"net": "a"}, {"net": "b"}]}
    out = glitch._screen_values(case, {"nets": {}}, None, h, dt, {"a": 0.0, "b": 0.0}, "d", {})
    assert out["U_all_v"]["r"] == pytest.approx(0.7) and out["U_win_v"] is None
    # the peaks at 2 and 5 steps after each edge coincide when b's edge leads a's by 3 steps
    assert out["offsets_all_s"]["a"] - out["offsets_all_s"]["b"] == pytest.approx(3 * dt)


@pytest.mark.parametrize("state, kept", [("high", ["B"]), ("low", [])])
def test_victim_kept_inputs_is_the_deck_kept_set(tmp_path, state, kept):
    """victim_kept_inputs() (used by the screen) is exactly deck()'s kept set (NAND2 driver, B on the aggressor)."""
    from test_glitch_noise import SPEF, engine, library, pdk_holding
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:B 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:B I *D NAND2")
    text = text.replace("*I *3:Y O *D INV", "*I *3:Y O *D NAND2")
    path = tmp_path / "nand_driver.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == state)
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"],
             "nand2": ["A", "B", "Y", "VDD", "VSS"]}
    assert glitch.victim_kept_inputs(case, spef, libs, ports) == kept
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    note = next(r for r in deck.splitlines() if r.startswith("* driver_inputs u_drv"))
    assert ("real B" in note) == bool(kept)


@pytest.mark.parametrize("state, coupled", [("high", True), ("low", False)])
def test_the_screen_couples_a_kept_victim_driver_input_into_the_held_output(tmp_path, state, coupled):
    """U_weak: a victim-driver input that the native deck keeps on its aggressor net (NAND2 B, held high) couples that
    net into the held output through the gate; the screen bounds it with B's whole Liberty capacitance from B's node to
    the driver output. A split input (held low) adds nothing."""
    from test_glitch_noise import SPEF, engine, library, pdk_holding
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:B 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:B I *D NAND2")
    text = text.replace("*I *3:Y O *D INV", "*I *3:Y O *D NAND2")
    path = tmp_path / "nand_driver.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == state)
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"],
             "nand2": ["A", "B", "Y", "VDD", "VSS"]}
    glitch.full_network_screen(case, spef, libs, ports, {}, tmp_path / "screen", lambda argv, cwd: None, {})
    rows = [r.split() for r in (tmp_path / "screen" / "screen.sp").read_text().splitlines() if r.startswith("CKa0_")]
    if coupled:
        cap = libs[0]["cells"]["NAND2"]["pins"]["B"]["capacitance_f"]
        assert len(rows) == 1 and rows[0][1] == "a0_n_u_drv_B" and rows[0][2] == "a0_n_u_drv_Y"
        assert float(rows[0][3]) == pytest.approx(cap)
    else:
        assert rows == []


def test_a_netlist_tie_on_the_victim_driver_reaches_the_screen_kept_set(tmp_path):
    """Review probe: victim driver OR2 with A on a tie-high net and B on the aggressor net, victim held high. With the
    tie, A = 1 holds the output whatever B does, so deck() keeps B wired; the screen must see the same kept set (and
    add B's coupling). Without the tie the plan would hold A = 0, B = 1 and B would be split."""
    import copy
    from test_glitch_noise import SPEF, engine, library, pdk_holding
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000\n3 *2:2 *3:B 1")
    text = text.replace("*I *5:Y O *D INV", "*I *5:Y O *D INV\n*I *3:B I *D OR2")
    text = text.replace("*I *3:Y O *D INV", "*I *3:Y O *D OR2")
    path = tmp_path / "or_driver.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    or2 = copy.deepcopy(libs[0]["cells"]["NAND2"])
    or2["pins"]["Y"] = {**or2["pins"]["Y"], "function": "(A+B)"}
    libs[0]["cells"]["OR2"] = or2
    tieh = copy.deepcopy(libs[0]["cells"]["TIEL"])
    tieh["pins"]["Y"] = {**tieh["pins"]["Y"], "function": "1"}
    libs[0]["cells"]["TIEH"] = tieh
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "high")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"],
             "or2": ["A", "B", "Y", "VDD", "VSS"]}
    # No tie: the default plan holds A = 0, B = 1 (B split, it can change the output); the scenario A = 1 holds it
    # whatever B does, so B also switches with its net there (hold_scenarios).
    assert [kept for _, kept in glitch.victim_hold_scenarios(case, spef, libs, ports)] == [[], ["B"]]
    assert glitch.victim_kept_inputs(case, spef, libs, ports) == []
    variant = {**case, "hold_scenario": {"static": {"A": 1}, "kept": ["B"]}}
    assert glitch.victim_kept_inputs(variant, spef, libs, ports) == ["B"]
    spef["nets"]["one"] = {"driver": {"cell": "TIEH", "pin": "Y", "inst": "u_tie"}, "sinks": [], "res": [], "caps": [],
                           "pairs": [], "ports": []}
    spef["node_net"][f"u_drv{spef.get('divider', ':')}A"] = "one"
    assert glitch.netlist_ties(spef, libs, spef["nets"]["victim"]["driver"]) == {"A": 1}
    assert glitch.victim_kept_inputs(case, spef, libs, ports) == ["B"]
    assert [kept for _, kept in glitch.victim_hold_scenarios(case, spef, libs, ports)] == [["B"]]  # the tie: one way
    deck, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", ports, shifts={}, t_switch=6e-9)
    assert "real B" in next(r for r in deck.splitlines() if r.startswith("* driver_inputs u_drv"))


def test_a_pad_sink_on_a_screened_net_never_takes_the_screen_tier(tmp_path):
    """An IO pad cell's Liberty pin capacitance (bi_24t A: 38 fF) is far above its transistor input loading (8-13 fF);
    on a screened net it shrinks the linear bump, so a case with a pad sink on its victim or a screened aggressor net
    goes to the decision tier (native decks model the pad transistors), and the record says why."""
    from test_glitch_noise import SPEF, engine, library, pdk_holding
    text = SPEF.replace("*6 u_ff\n", "*6 u_ff\n*7 u_pad\n")
    text = text.replace("*I *5:Y O *D INV\n", "*I *5:Y O *D INV\n*I *7:A I *D PADIN\n")
    text = text.replace("1 *5:Y *2:1 10\n", "1 *5:Y *2:1 10\n2 *2:1 *7:A 5\n")
    path = tmp_path / "pad_load.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100), pads=frozenset({"PADIN"}))
    victim = next(c for c in cases if c["net"] == "victim")
    assert victim["pad_sink_nets"] == ["aggr"]
    reach = glitch.HOLD_DEVIATION * 5
    clearing = {**SCREEN, "U_all_v": {"d": 0.1, "r": 0.3}, "U_win_v": {"d": 0.1, "r": 0.3}}
    assert glitch.screen_clears(_case(), clearing, TEST_ONLY, reach)
    assert not glitch.screen_clears(_case(), {**clearing, "io_sink_nets": ["a"]}, TEST_ONLY, reach)
    case = _decide([0.80, 0.85, 0.90, 0.94], screen={**SCREEN, "io_sink_nets": ["a"]})
    assert case["reason"] != "standard_b_screen" and "IO pad cell sink on screened net(s) a" in case["standard_b"]["screen_excluded"]


def test_a_net_missing_from_the_spef_is_a_screen_error_that_never_clears(tmp_path):
    """Missing network data is a screen error result, not an exception that stops the step, and it never clears."""
    case = {**_case(), "net": "absent"}
    screen = glitch.full_network_screen(case, {"nets": {}}, [{"voltage": 1.8}], {}, {}, tmp_path / "screen",
                                        lambda argv, cwd: None, {})
    assert screen.get("error", "").startswith("screen: KeyError")
    assert not glitch.screen_clears(case, screen, TEST_ONLY, glitch.HOLD_DEVIATION * 1.8)


@pytest.mark.parametrize("mode", ["retry", "serial", "low_memory", "two_workers", "duplicate",
                                  "centre_fail", "missing", "exception"])
def test_full_pad_windows_preserve_the_deciding_retry(tmp_path, monkeypatch, mode):
    """Only the off-window peak needs a retry. A clean probe cannot predict it."""
    spef, slews = _windows()
    screen = dict(SCREEN, io_sink_nets=["a"])
    if mode == "duplicate":
        screen["offsets_win_s"] = {"a": 0., "b": 2e-9}
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: mode != "low_memory")
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: (screen, False))
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    case = dict(_case(), bound_v=1.8, margin_v=1., pad_sink_nets=["a"])
    calls = {}

    def sample(*args, offsets=None, shifts=None, timing, numerics, **kwargs):
        assert numerics == {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS}
        b = round(offsets["b"], 15) if offsets else 0.
        assert b not in calls
        calls[b] = (args[8], threading.get_ident())
        timing["waveform_read"] += 1
        if b == 1e-10:
            if mode == "exception":
                raise OSError("native window read failed")
            if mode == "missing":
                return {"error": "missing retry waveform", "reason": "deck_incomplete"}
        peak = {0.: 0.1, 2e-9: 1.1 if mode == "centre_fail" else 0.2, 1e-10: 0.8, 2.5e-9: 0.3}[b]
        result = _level(peak, LEGAL if b == 2e-9 else ILLEGAL)
        item, = result["passes"]
        item.update(ngspice_seconds=1., parse_seconds=0., rows=12, columns=4, waveform_bytes=128)
        if b == 1e-10:
            result["passes"] = [{**item, "rows": None}, {**item, "retry": True}]
        return result

    monkeypatch.setattr(glitch, "simulate_case", sample)
    pending = [(case, ("key", spef, [{"voltage": 1.8}], slews))]
    workers = {"serial": 1, "two_workers": 2}.get(mode, 3)

    def run():
        return glitch.settle(pending, cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                             folder=tmp_path, run=None, seconds=None, workers=workers,
                             prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)

    if mode == "exception":
        with pytest.raises(OSError, match="native window read failed"):
            run()
        assert not list(tmp_path.iterdir())
        return
    records = run()
    _, result, _, _ = records[0]
    assert result["stage_seconds"]["waveform_read"] == len(calls) == (3 if mode == "duplicate" else 4)
    if mode in ("serial", "low_memory"):
        assert len({thread for _, thread in calls.values()}) == 1
    else:
        assert calls[1e-10][1] != calls[2e-9][1]
        if mode == "retry":
            assert calls[2.5e-9][1] != calls[2e-9][1]
            assert len({folder for folder, _ in calls.values()}) == 4
    stats = glitch.reduce_simulations(pending, records, None, workers)
    if mode == "centre_fail":
        assert case["verdict"] == "FAIL" and result["alignment"]["mode"] == "timing_window"
        assert stats["passes"]["retries"] == 0
    elif mode == "missing":
        assert case["verdict"] == "NOT_MEASURED"
    else:
        assert case["verdict"] == "PASS"
        assert result["standard_b"]["max_level_v"] == {"u_r/A": 0.8}
        assert [p["rows"] for p in result["passes"]] == [12, 12, None, 12] + [12] * (mode != "duplicate")
        assert stats["passes"]["retries"] == 1
        assert stats["decided_by_numerics"] == {"reference_retry": 1}


CANDIDATE = {**glitch.TWO_STAGE["gf180mcuD"], "decision_tier": True}


def _standard_b_pass(level, retry=False):
    return {"standard_b": {"tier": "decision", "verdict": "PASS", "max_level_v": {"u_r/A": level}},
            "passes": [{"attempt": "window", "retry": retry, "reused_probe": False}]}


def test_the_candidate_decides_only_a_standard_b_pass_clear_of_guard_and_band():
    band = max(2 * CANDIDATE["candidate_error_v"], 0.01)  # margin 1.0
    edge = 1.0 - TEST_ONLY["g_align_v"] - band
    assert glitch.candidate_standard_b_decides(_case(), _standard_b_pass(edge - 1e-6), CANDIDATE, TEST_ONLY)
    assert not glitch.candidate_standard_b_decides(_case(), _standard_b_pass(edge + 1e-6), CANDIDATE, TEST_ONLY)
    assert not glitch.candidate_standard_b_decides(_case(), _standard_b_pass(0.1, retry=True), CANDIDATE, TEST_ONLY)
    for verdict in ("FAIL", "NOT_MEASURED"):
        result = _standard_b_pass(0.1)
        result["standard_b"]["verdict"] = verdict
        assert not glitch.candidate_standard_b_decides(_case(), result, CANDIDATE, TEST_ONLY)
    screen_pass = _standard_b_pass(0.1)
    screen_pass["standard_b"]["tier"] = "screen"
    assert not glitch.candidate_standard_b_decides(_case(), screen_pass, CANDIDATE, TEST_ONLY)


@pytest.mark.parametrize("mode", ["clear", "close", "fail", "inside_guard", "unfinished", "off"])
def test_the_decision_tier_runs_the_candidate_first_and_ref_b_decides_the_rest(tmp_path, monkeypatch, mode):
    spef, slews = _windows()
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: True)
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: (dict(SCREEN), False))
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    reference = {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS}
    two_stage = CANDIDATE if mode != "off" else {k: v for k, v in CANDIDATE.items() if k != "decision_tier"}
    calls = []

    def sample(*args, offsets=None, shifts=None, timing, numerics, **kwargs):
        candidate = bool(numerics.get("no_retry"))  # the candidate decks run without retries
        assert ({k: v for k, v in numerics.items() if k != "no_retry"} == two_stage) if candidate \
            else numerics == reference
        assert (args[8].name == "candidate" or args[8].parent.name == "candidate") == candidate
        b = round(offsets["b"], 15) if offsets else None
        calls.append(("candidate" if candidate else "ref_b", b))
        peak = 0.2
        if candidate and b == 1e-10:
            if mode == "unfinished":
                return {"passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}],
                        "error": "ngspice aligned did not complete: test", "reason": "deck_incomplete"}
            peak = {"close": 0.94, "fail": 1.2, "inside_guard": 0.97}.get(mode, 0.3)
        return _level(peak, LEGAL)

    monkeypatch.setattr(glitch, "simulate_case", sample)
    case = {**_case(), "bound_v": 1, "margin_v": 1}
    pending = [(case, ("key", spef, [{"voltage": 1.8}], slews))]
    (_, result, _, _), = glitch.settle(pending, cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                                       folder=tmp_path, run=None, seconds=None, workers=2, two_stage=two_stage,
                                       prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)
    tried = [b for arm, b in calls if arm == "candidate"]
    measured = [b for arm, b in calls if arm == "ref_b"]
    record = result["standard_b"]
    assert record["verdict"] == "PASS"
    assert [s["sample"] for s in record["samples"]] == [
        "all_aligned", "window_centres", "linear_worst_all", "linear_worst_window"]
    if mode == "clear":
        assert result["numerics"] == "C2" and not measured and sorted(tried, key=str) == sorted(
            [None, 2e-9, 1e-10, 2.5e-9], key=str)
        assert all(p["attempt"].startswith("candidate_") for p in result["passes"])
        assert record["max_level_v"] == {"u_r/A": 0.3}
        # disclosure: the candidate is named as the decider, with the level, band and clearance of every receiver
        assert record["decided_by"] == "C2"
        band = max(2 * CANDIDATE["candidate_error_v"], 0.01)
        assert record["candidate"] == {"u_r/A": {"level_v": 0.3, "guard_v": pytest.approx(TEST_ONLY["g_align_v"]),
                                                 "band_v": pytest.approx(band),
                                                 "clearance_v": pytest.approx(1 - 0.3 - TEST_ONLY["g_align_v"])}}
        glitch._decide(case, result)
        assert case["verdict"] == "PASS" and "decided by the C2 candidate numerics" in case["verdict_basis"]
    else:
        assert result["numerics"] == "REF-B" and len(measured) == 4
        assert len(tried) == (0 if mode == "off" else 4)
        assert record["max_level_v"] == {"u_r/A": 0.2}  # REF-B's own levels decide
        assert all(p["attempt"].startswith("reference_") for p in result["passes"])
        assert ("candidate_passes" in result) == (mode != "off")
        assert "candidate" not in record and record.get("decided_by") != "C2"
        if mode == "unfinished":  # the unfinished candidate deck ran once, then REF-B decided
            assert all(not p["retry"] for p in result["candidate_passes"])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("clears", [None, 0, 1, "both", "capacitor"])
def test_hold_scenarios_screen_and_place_samples_independently(tmp_path, monkeypatch, clears):
    spef, slews = _windows()
    scenarios = [({"static": {"A": 0, "B": 1}}, []), ({"static": {"A": 1, "B": 0}}, ["B"])]
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "victim_hold_scenarios", lambda *args: scenarios)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    screened, samples = [], [[], []]

    def screen(case, spef, libs, ports, *args):
        kept = glitch.victim_kept_inputs(case, spef, libs, ports)
        screened.append(kept)
        k = int(bool(kept))
        if clears == "capacitor":
            # Adding a gate capacitor can lower the summed peaks across aggressor copies.
            values = {"U_all_v": {"d": 0.0, "r": 0.52356 if kept else 0.52425}}
            cleared = glitch.screen_clears(_case(0.6164), values,
                                            {"g_screen": 0, "a_screen_margin_fraction": 0.15}, 1.0)
            assert cleared == bool(kept)
            return {**SCREEN, **values, "U_win_v": {}}, cleared
        return {**SCREEN, "offsets_all_s": {"a": 0., "b": (1+k)*1e-10}}, clears in (k, "both")

    def sample(case, *args, offsets=None, **kwargs):
        if offsets is not None:
            samples[int("hold_scenario" in case)].append(offsets["b"])
        return _level(0.1, LEGAL)

    monkeypatch.setattr(glitch, "screen_tier", screen)
    monkeypatch.setattr(glitch, "simulate_case", sample)
    pending = [({**_case(), "bound_v": 1, "margin_v": 1}, ("key", spef, [{"voltage": 1.8}], slews))]
    (_, result, _, _), = glitch.settle(pending, cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                                       folder=tmp_path, run=None, seconds=None, workers=1,
                                       prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)
    assert screened == [[], ["B"]]
    assert (result["standard_b"]["tier"] == "screen") == (clears == "both")
    for k in range(2):
        if clears in (k, "both") or (clears == "capacitor" and k):
            assert not samples[k]
        else:
            assert (1+k)*1e-10 in samples[k] and (2-k)*1e-10 not in samples[k]


def _pad_neighbour():
    """The case of _case() whose neighbour b is driven by an IO cell: (case, spef, libs, slews)."""
    spef, slews = _windows()
    spef["nets"]["b"]["driver"]["cell"] = "PAD"
    for net in spef["nets"].values():
        net["sinks"] = []
    spef["nets"]["v"] = {"driver": {"node": "d", "inst": "u_d", "cell": "INV"}, "sinks": []}
    libs = [{"voltage": 1.8, "cells": {}}, {"voltage": 1.65, "cells": {"PAD": {"pins": {
        "OE": {"direction": "input", "related_power": "VIO"}, "Y": {"direction": "output"}}}}}]
    case = {**_case(), "bound_v": 1, "margin_v": 1, "aggressors": [
        {"net": "a", "ramp_s": 5e-11, "swing_v": 1.8, "screen_ramp_s": 4e-11},
        {"net": "b", "ramp_s": 9e-10, "swing_v": 1.65, "measured_ramp_s": 8e-10, "screen_ramp_s": 7e-10}]}
    return case, spef, libs, slews


def _settle_one(tmp_path, case, spef, libs, slews):
    (_, result, _, _), = glitch.settle([(case, ("key", spef, libs, slews))], cell_sources=[], tech_dir=tmp_path,
                                       power="VDD", ground="VSS", folder=tmp_path, run=None, seconds=None, workers=1,
                                       prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)
    return result


@pytest.mark.parametrize("pad, clears, screens, tier", [
    (True, ("library",), 2, "decision"), (True, ("library", "step"), 2, "screen"), (True, ("step",), 1, "decision"),
    ("listed", ("library",), 2, "decision"),  # a pad only the configured pad libraries name
    (True, ("library", "step", "windows only"), 2, "decision"), (True, ("library", "step", "band"), 2, "decision"),
    (False, ("library",), 1, "screen")])
def test_the_screen_clears_a_pad_neighbour_only_as_a_near_step(tmp_path, monkeypatch, pad, clears, screens, tier):
    """The pad's circuit can be steeper than its library edge, so a clearance at that edge is no strict one. The
    placement of the decks stays that of the library edges, which the pad's circuit follows."""
    case, spef, libs, slews = _pad_neighbour()
    if pad is not True:
        spef["nets"]["b"]["driver"]["cell"] = "INV"
    if pad == "listed":
        case["pad_aggressors"] = ["b"]
    seen, placed = [], []

    def screen(case, *args):
        edges = {a["net"]: (a["ramp_s"], a["swing_v"], a.get("screen_ramp_s"), a.get("measured_ramp_s"))
                 for a in case["aggressors"]}
        kind = "library" if edges["b"][0] else "step"
        seen.append((kind, edges))
        level = 0.1 if kind in clears else 2.0
        if kind == "step":  # a step may not clear on the windows, nor inside the band of a split screen
            level = 0.9 if "windows only" in clears else 0.78 if "band" in clears else level
        return ({"U_all_v": {"d": 0.1, "r": level}, "U_win_v": {"d": 0.1, "r": 0.05}, "split_band": 0.05,
                 "offsets_all_s": {"a": 0.0, "b": 1e-10 if kind == "library" else 7e-10}}, kind in clears)

    def sample(case, *args, offsets=None, **kwargs):
        placed.append((offsets or {}).get("b"))
        return _level(0.1, LEGAL)
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "victim_hold_scenarios", lambda *args: [])
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "screen_tier", screen)
    monkeypatch.setattr(glitch, "simulate_case", sample)
    result = _settle_one(tmp_path, case, spef, libs, slews)
    assert len(seen) == screens and seen[0][0] == "library" and result["standard_b"]["tier"] == tier
    if screens == 2:
        assert seen[1] == ("step", {"a": (5e-11, 1.8, 4e-11, None), "b": (0.0, 1.8, None, None)})
    if tier == "decision":
        assert 1e-10 in placed and 7e-10 not in placed
    else:
        assert result["standard_b"]["screen"].get("pad_steps") == (["b"] if pad else None)
        assert result["standard_b"]["screen_v"] == {"u_r/A": 0.1 if pad else 0.05}
    glitch._decide(case := {**case, "pad_aggressors": ["b"] if pad else []}, result)
    assert case["verdict"] == "PASS"


@pytest.mark.parametrize("pads, marked, verdict", [(["b"], False, "NOT_MEASURED"), (["b"], True, "PASS"), ([], False, "PASS")])
@pytest.mark.parametrize("tier", ["screen", "journal", "hold"])
def test_an_unmarked_record_of_a_case_beside_a_pad_decides_nothing_where_the_pads_edge_is_not_known(
        tier, pads, marked, verdict):
    """An earlier version screened a pad at its library edge, for the whole case or for one hold of its driver, and its
    search journal did not name the pad model of the decks it replayed."""
    case = {**_case(), "pad_aggressors": pads}
    record = {"tier": "screen", "verdict": "PASS", "guards": TEST_ONLY} if tier == "screen" else {
        "tier": "decision", "verdict": "PASS", "guards": TEST_ONLY, "legal_search": {"journal_decks": 3}}
    holds = [{"tier": "screen", "verdict": "PASS"}, {"tier": "decision", "verdict": "PASS"}]
    if tier == "hold":  # the decks decided one hold of the driver, the screen had cleared the other
        record = {"tier": "decision", "verdict": "PASS", "guards": TEST_ONLY}
    glitch._decide(case, {**_deck(0.2), "standard_b": record, **({"pads_marked": glitch.PADS_STRICT} if marked else {}),
                          **({"hold_scenarios": holds} if tier == "hold" else {})})
    assert case["verdict"] == verdict == case["standard_b"]["verdict"]
    assert case["reason"] == ("pad_model" if verdict == "NOT_MEASURED" else f"standard_b_{record['tier']}")


def test_a_pad_step_keeps_a_swing_above_the_core_supply():
    case = {"aggressors": [{"net": "b", "ramp_s": 1e-10, "swing_v": 3.3}, {"net": "a", "ramp_s": 1e-10, "swing_v": 1.8}]}
    assert glitch.pads_as_steps(case, {"b"}, 1.8)["aggressors"] == [
        {"net": "b", "ramp_s": 0.0, "swing_v": 3.3}, case["aggressors"][1]]


def test_an_earlier_mark_or_search_decides_no_pass_but_keeps_a_failure():
    """True marked only the decks; the earlier search left peaks and droops to the library edge of the pad."""
    searched = {"tier": "decision", "verdict": "PASS", "guards": TEST_ONLY}
    for level, extra, verdict in ((0.2, {"legal_search": {"journal_decks": 0}}, "NOT_MEASURED"), (0.2, {}, "PASS"),
                                  (1.2, {"legal_search": {"journal_decks": 0}, "verdict": "FAIL"}, "FAIL")):
        case = {**_case(), "pad_aggressors": ["b"]}
        glitch._decide(case, {**_deck(level), "standard_b": {**searched, **extra}, "pads_marked": True})
        assert case["verdict"] == verdict
    case = {**_case(), "pad_aggressors": ["b"]}  # the search ran in a hold that did not decide
    glitch._decide(case, {**_deck(0.2), "standard_b": searched, "passes": [
        {"attempt": "reference_legal_search", "retry": False, "reused_probe": False, "rows": 9}]})
    assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "pad_model")


@pytest.mark.parametrize("workers", [1, 3])
def test_every_sample_beside_a_pad_that_was_given_up_is_a_near_step(tmp_path, monkeypatch, workers):
    """The all-aligned deck, the window centres, the linear model's placements (also those run ahead by idle workers)."""
    case, spef, libs, slews = _pad_neighbour()
    kinds = []

    def simulate(case, *args, near_step=frozenset(), offsets=None, shifts=None, **options):
        kinds.append("step" if near_step else "circuit")
        if not near_step:
            return {"error": "x", "reason": "deck_incomplete", "passes": []}
        return _level(0.1, LEGAL)
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: True)
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "victim_hold_scenarios", lambda *args: [])
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: ({**SCREEN, "io_sink_nets": ["b"]}, False))
    monkeypatch.setattr(glitch, "_simulate_case", simulate)
    (_, result, _, _), = glitch.settle([(case, ("key", spef, libs, slews))], cell_sources=[], tech_dir=tmp_path,
                                       power="VDD", ground="VSS", folder=tmp_path, run=None, seconds=None,
                                       workers=workers, prepared_views={"key": (tmp_path, None, None, {})},
                                       collect_records=list)
    assert kinds == ["circuit"] + ["step"] * 4
    glitch._decide(case := {**case, "pad_aggressors": ["b"]}, result)
    assert case["verdict"] == "PASS" and result["aggressor_model"]["model"] == glitch.PAD_STEP


@pytest.mark.parametrize("pdk, held_by_pad", [("sky130A", False), ("gf180mcuD", False), ("sky130A", True)])
def test_ref_b_has_a_relaxed_setting_only_where_its_error_was_measured(tmp_path, monkeypatch, pdk, held_by_pad):
    """Measured on sky130A with the pad as a neighbour; not on a deck in which a pad holds the net."""
    case, spef, libs, slews = _pad_neighbour()
    if held_by_pad:
        case = {**case, "pad_driven": True}
    offered = pdk == "sky130A" and not held_by_pad
    seen = []

    def simulate(case, *args, numerics=None, **options):
        seen.append(numerics)
        item = {"attempt": "aligned", "retry": True, "reused_probe": False, "rows": 9, "ngspice_seconds": 1.0}
        return {**_level(0.1, LEGAL), "passes": [{**item, "relaxed": numerics["relaxed"]} if numerics.get("relaxed") else item]}
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: True)
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "victim_hold_scenarios", lambda *args: [])
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: ({**SCREEN, "io_sink_nets": ["b"]}, False))
    monkeypatch.setattr(glitch, "_simulate_case", simulate)
    (_, result, _, _), = glitch.settle([(case, ("key", spef, libs, slews))], cell_sources=[],
                                       tech_dir=tmp_path / pdk / "libs.tech" / "ngspice", power="VDD", ground="VSS",
                                       folder=tmp_path, run=None, seconds=None, workers=1,
                                       prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)
    assert len(seen) == 4 and {numerics["options"] for numerics in seen} == {glitch.REFERENCE_OPTIONS}
    assert [numerics.get("relaxed") for numerics in seen] == [glitch.PAD_RELAXED[pdk] if offered else None] * 4
    glitch._decide(case := {**case, "pad_aggressors": ["b"]}, result)
    assert case["verdict"] == "PASS" and glitch.relaxed_decks(result) == (4 if offered else 0)
    assert ("relaxed_decks" in case) == offered


def test_a_legal_search_clears_no_peak_of_a_pad_on_its_library_edge(tmp_path, monkeypatch):
    """Its starts left out what the linear limit cleared, and its climbs charged a pad's droop, at the library edge."""
    import glitch_legal_search as search
    case, spef, libs, slews = _pad_neighbour()
    seen = {}

    def decide(*args):
        args[-1]({}, {})
        return {"verdict": "NOT_MEASURED", "why": "test", "violation": False, "best": [], "retried": 0}
    monkeypatch.setattr(search, "box", lambda *args: ((SPANS, 10e-9), None))
    monkeypatch.setattr(search, "starts", lambda *args, may_clear: seen.update(may_clear=may_clear) or ([], []))
    monkeypatch.setattr(search, "droops", lambda *args: seen.update(own_decks=args[4]))
    monkeypatch.setattr(search, "decide", decide)
    monkeypatch.setattr(glitch, "full_network_screen", lambda *args, responses, **kwargs: responses.append(({}, 1, {})) or {})
    monkeypatch.setattr(glitch, "declared_guards", lambda: TEST_ONLY)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "victim_hold_scenarios", lambda *args: [])
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: (dict(SCREEN), False))
    monkeypatch.setattr(glitch, "simulate_case", lambda *args, offsets=None, **kwargs: _level(
        0.1 if offsets else 1.2, LEGAL if offsets else ILLEGAL))
    slews["_clock_uncertainty_s"] = 0.0
    _settle_one(tmp_path, case, spef, libs, slews)
    assert seen == {"may_clear": False, "own_decks": ("b",)}


def test_a_round_prepared_before_pad_neighbours_were_noted_gets_them_at_the_merge(tmp_path):
    import glitch_shards
    case, spef, libs, _ = _pad_neighbour()
    case["reason"] = "pending"
    core = {**case, "net": "a", "aggressors": case["aggressors"][:1], "reason": "pending"}
    shards = glitch_shards.GlitchShards(tmp_path)
    results = tmp_path / "tier2" / "results"
    results.mkdir(parents=True)
    (tmp_path / "tier2" / "cases.json").write_text(json.dumps([[[0, 0], [1, 1]]]))
    record = {"standard_b": {"tier": "screen", "verdict": "PASS", "guards": TEST_ONLY}, "passes": []}
    (results / "0.json").write_text(json.dumps(["tier2", 0, 0, 2, 1, [[0, record, 1.0, 0.0], [1, record, 1.0, 0.0]]]))
    shards.merge("tier2", [("ff", spef, [case, core], libs, "key", {}, None)],
                 [(case, None), (core, None)], {"power": "VDD", "ground": "VSS"}, 1)
    assert (case["verdict"], case["reason"], core["verdict"]) == ("NOT_MEASURED", "pad_model", "PASS")
