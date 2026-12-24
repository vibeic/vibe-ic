"""IO-cell receiver capacitance for Step 70: measured with ngspice, least value taken, and used only where it makes the
step stricter (the tier-1 and tier-1.5 bounds at the steeper edges, extra legal decision samples). The pad exclusion,
the Liberty screen and every decision sample stay exactly as without it."""
import copy
import re
from pathlib import Path

import pytest

import glitch_deck_cache
import glitch_noise as glitch

VDD = 5.0
CELL = ".subckt PADIN A OE Y VDD VSS\nM1 Y A VSS VSS nfet\n.ends\n"


@pytest.fixture(autouse=True)
def _simulator(monkeypatch):
    monkeypatch.setattr(glitch_deck_cache, "simulator_id", lambda executable=None: "ngspice-test 1")


def _libs():
    pins = {"A": {"direction": "input", "capacitance_f": 38e-15, "arcs": []},
            "OE": {"direction": "input", "capacitance_f": 90e-15, "arcs": []},
            "Y": {"direction": "output", "capacitance_f": 0.0, "arcs": []}}
    return [{"voltage": VDD, "temperature": 25.0, "cap_f": 1e-12, "cells": {"PADIN": {"pins": pins, "state": {}}}}]


def _fake_ngspice(capacitance, leak=0.0):
    """Writes the wrdata a cell with incremental capacitance capacitance(k, v) takes on the deck's PWL ramp."""
    calls = []

    def run(argv, cwd):
        text = Path(argv[-1]).read_text()
        calls.append(text)
        points = [float(x) for x in re.search(r"^VIN in 0 PWL\(([^)]*)\)", text, re.M)[1].split()]
        times, volts = points[0::2], points[1::2]
        k = int(re.search(r"_(\d+)$", str(cwd))[1])  # one deck per static vector, numbered in its folder name
        wave = Path(re.search(r"wrdata (\S+)", text)[1])
        stop = times[-1]
        grid = sorted(set([stop * j / 4000 for j in range(4001)] + times))
        rows, before = [], None
        for n, t in enumerate(grid):
            j = min(max([i for i in range(len(times)) if times[i] <= t], default=0), len(times) - 2)
            v = volts[j] + (volts[j + 1] - volts[j]) * (t - times[j]) / (times[j + 1] - times[j])
            # Backward Euler: a step's current is the charge the capacitance takes over it, divided by its length.
            currents = [(capacitance(k, (v + before[1]) / 2) * (v - before[1]) / (t - before[0]) if before else 0.0)
                        + leak]
            before = (t, v)
            rows.append(" ".join(f"{x:.12g}" for x in [t, v, *currents, n]))
        wave.write_text("\n".join(rows) + "\n")

        class Done:
            returncode, stderr = 0, ""
            stdout = f"No. of Data Rows : {len(grid)}\n"
        return Done()
    return run, calls


def _measure(tmp_path, run):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cells = tmp_path / "cells.sp"
    cells.write_text(CELL)
    models = tmp_path / "models.sp"
    models.write_text("* models\n")
    devices = glitch.cell_devices(CELL, "VDD", "VSS")
    return glitch.receiver_capacitance(_libs(), cells, models, devices, {("PADIN", "A")}, "VDD", "VSS",
                                       tmp_path / "work", run)


def test_the_receiver_capacitance_is_the_least_incremental_capacitance_over_vectors_bias_and_steps(tmp_path,
                                                                                                  monkeypatch):
    # Vector 0 (OE = 0): 10 fF at 0 V rising to 15 fF at VDD, with a narrow 7 fF dip at 3.0-3.1 V that a tenth-of-the-
    # swing average would hide (it averages to 14.4 fF over its tenth); vector 1 (OE = 1) twice that.
    def cap(k, v):
        return (1 + k) * (7e-15 if 3.0 <= v < 3.1 else 10e-15 + 5e-15 * v / VDD)
    run, calls = _fake_ngspice(cap)
    found = _measure(tmp_path, run)[("PADIN", "A")]
    assert len(calls) == 8 and found["vectors"] == 2  # a fast and a quasi-static ramp, OE in both states
    assert abs(found["min_f"] - 7e-15) < 0.01e-15 and found["min_f"] == found["step_min_f"]  # per native step
    assert abs(found["max_f"] - 2 * 15e-15) < 0.05e-15
    assert found["liberty_f"] == 38e-15
    # One-time per content: a second call with the same models, cell and ngspice reads the cache, no deck.
    again, calls2 = _fake_ngspice(lambda k, v: 1e-12)
    assert _measure(tmp_path, again)[("PADIN", "A")]["min_f"] == found["min_f"] and not calls2
    # Another ngspice: measured again. No ngspice identity: measured, and nothing is cached.
    monkeypatch.setattr(glitch_deck_cache, "simulator_id", lambda executable=None: "ngspice-test 2")
    third, calls3 = _fake_ngspice(lambda k, v: 20e-15)
    assert abs(_measure(tmp_path, third)[("PADIN", "A")]["min_f"] - 20e-15) < 1e-18 and calls3

    def absent(executable=None):
        raise OSError("ngspice is not on PATH")
    monkeypatch.setattr(glitch_deck_cache, "simulator_id", absent)
    for value in (21e-15, 22e-15):
        run, calls = _fake_ngspice(lambda k, v, value=value: value)
        assert abs(_measure(tmp_path / "noid", run)[("PADIN", "A")]["min_f"] - value) < 1e-18 and calls


def test_the_receiver_capacitance_is_never_above_the_liberty_value(tmp_path):
    run, _ = _fake_ngspice(lambda k, v: 50e-15)
    found = _measure(tmp_path, run)[("PADIN", "A")]
    assert found["min_f"] == 38e-15 and abs(found["step_min_f"] - 50e-15) < 1e-18


def test_the_cache_key_covers_the_subcircuits_a_cell_instantiates():
    text = (".subckt PADIN A Y VDD VSS\nXI A Y VDD VSS INBUF\n.ends\n"
            ".subckt INBUF A Y VDD VSS\nM1 Y A VSS VSS nfet\n.ends\n")
    closure = glitch._subckt_closure(text, "PADIN")
    assert "M1 Y A VSS VSS nfet" in closure
    assert glitch._subckt_closure(text.replace("nfet", "nfet_hv"), "PADIN") != closure


def test_only_the_vectors_that_hold_the_three_state_outputs_off_are_measured(tmp_path):
    run, calls = _fake_ngspice(lambda k, v: 10e-15)
    libs = _libs()
    libs[0]["cells"]["PADIN"]["pins"]["Y"]["three_state"] = "!OE"
    cells = tmp_path / "cells.sp"
    cells.write_text(CELL)
    models = tmp_path / "models.sp"
    models.write_text("* models\n")
    found = glitch.receiver_capacitance(libs, cells, models, glitch.cell_devices(CELL, "VDD", "VSS"),
                                        {("PADIN", "A")}, "VDD", "VSS", tmp_path / "work", run)[("PADIN", "A")]
    assert found["vectors"] == 1 and len(calls) == 4
    assert all(re.search(r"^X1 p 0 x_Y vdd 0 PADIN$", text, re.M) for text in calls)  # OE = 0: PAD output off


def test_a_pin_that_draws_dc_current_or_an_incomplete_deck_is_not_characterized(tmp_path):
    run, _ = _fake_ngspice(lambda k, v: 10e-15, leak=1e-4)
    assert _measure(tmp_path / "leak", run) == {}
    assert _measure(tmp_path / "failed", lambda argv, cwd: None) == {}


@pytest.mark.parametrize("ends_at,measured", [(4e-10, True), (0.9e-9, True), (3e-9, True), (20.5e-9, False), (1.0, False)])
def test_a_transient_before_the_ramp_is_waited_out_and_a_lasting_current_is_refused(tmp_path, ends_at, measured):
    """A flop's latch flips `ends_at`; until then the pin of vector 1 draws current. Only a refused rail runs again."""
    clean = _measure(tmp_path / "clean", _fake_ngspice(lambda k, v: 10e-15 + k * 1e-15)[0])["PADIN", "A"]
    fake, calls = _fake_ngspice(lambda k, v: 10e-15 + k * 1e-15)

    def latch(argv, cwd):
        result, wave = fake(argv, cwd), cwd / "cap.txt"
        rows = [line.split() for line in wave.read_text().splitlines()]
        if str(cwd).endswith("_1"):
            for row in rows:
                if float(row[0]) < ends_at:
                    row[2] = f"{float(row[2]) + 1e-4:.12g}"
        wave.write_text("".join(" ".join(row) + "\n" for row in rows))
        return result
    found = _measure(tmp_path / "latch", latch).get(("PADIN", "A"))
    late = [deck for deck in calls if re.search(r"PWL\(0 \S+ 2e-08 ", deck)]
    early = [deck for deck in calls if deck not in late]
    assert len(early) == 8 and len(late) == (0 if ends_at < 4.9e-10 else 8)
    if not measured:
        assert found is None
        return
    for name, value in clean.items():
        assert found[name] == (value if isinstance(value, (str, int, list)) and name != "excursion_f" else
                               {k: pytest.approx(v, rel=1e-6) for k, v in value.items()} if name == "excursion_f"
                               else pytest.approx(value, rel=1e-6))


def test_a_refused_rail_is_measured_again_whole_and_the_other_rail_is_kept(tmp_path):
    """The latch of vector 1 flips at 0.9 ns when the pin starts high: refused in the 2 ns deck, and unnoticed inside
    the ramp of the fast one, whose load is then wrong."""
    fake, calls = _fake_ngspice(lambda k, v: 10e-15)

    def latch(argv, cwd):
        result, wave = fake(argv, cwd), cwd / "cap.txt"
        rows = [line.split() for line in wave.read_text().splitlines()]
        if "/high/" in str(cwd) and str(cwd).endswith("_1"):
            for row in rows:
                row[2] = f"{float(row[2]) * (0.5 if '2e_11' in str(cwd) else 1) + (1e-4 if '2e_09' in str(cwd) and float(row[0]) < 1e-9 else 0):.12g}"
        wave.write_text("".join(" ".join(row) + "\n" for row in rows))
        return result
    record = _measure(tmp_path, latch)["PADIN", "A"]
    assert len(calls) == 12 and sum("settled_high" in deck for deck in calls) == 4
    assert min(record["excursion_f"]["high"]) == pytest.approx(10e-15, rel=1e-6)
    assert min(record["excursion_f"]["low"]) == pytest.approx(10e-15, rel=1e-6)


def _pad_spef(tmp_path):
    from test_glitch_noise import SPEF
    text = SPEF.replace("*6 u_ff\n", "*6 u_ff\n*7 u_pad\n")
    text = text.replace("*I *5:Y O *D INV\n", "*I *5:Y O *D INV\n*I *7:A I *D PADIN\n")
    text = text.replace("1 *5:Y *2:1 10\n", "1 *5:Y *2:1 10\n2 *2:1 *7:A 5\n")
    path = tmp_path / "pad_load.spef"
    path.write_text(text)
    return path


def _pad_libs(tmp_path):
    from test_glitch_noise import library
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    pad = copy.deepcopy(libs[0]["cells"]["INV"])
    pad["pins"]["A"]["capacitance_f"] = 38e-15
    libs[0]["cells"]["PADIN"] = pad
    return libs


LIBERTY_RUN = {"u_agg/Y": (2e-10, 2e-10), "_unannotated": set()}
MEASURED_RUN = {**LIBERTY_RUN, "_measured": {"u_agg/Y": (5e-11, 5e-11)}}


def test_a_pad_pin_keeps_its_case_out_of_the_screen_measured_or_not(tmp_path):
    from test_glitch_noise import engine, pdk_holding
    path, libs = _pad_spef(tmp_path), _pad_libs(tmp_path)
    found = {}
    for name, slews in (("liberty", LIBERTY_RUN), ("measured", MEASURED_RUN)):
        _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / name, pdk_holding(100), slews,
                                            pads=frozenset({"PADIN"}))
        found[name] = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    for case in found.values():
        assert case["pad_sink_nets"] == ["aggr"] and "receiver_cap_nets" not in case  # main's exclusion, exactly
    liberty, measured = found["liberty"]["aggressors"][0], found["measured"]["aggressors"][0]
    assert measured["ramp_s"] == liberty["ramp_s"] and "measured_ramp_s" not in liberty  # the screen's edge: main's
    assert measured["measured_ramp_s"] < measured["ramp_s"]
    assert glitch._pin_capacitance(libs, {"cell": "PADIN", "pin": "A"}) == 38e-15  # the screen network: Liberty


def test_the_screen_never_clears_a_pad_case_and_keeps_the_tighter_of_its_two_bounds():
    screen = {"U_all_v": {"d": 0.1, "n": 0.9}, "U_win_v": {"d": 0.1, "n": 0.3}}
    assert glitch.screen_value(screen, "n") == 0.3
    assert glitch.screen_value({**screen, "u_all_only_nets": ["aggr"]}, "n") == 0.3  # no U_all-only route
    case = {"holding_basis": glitch.HOLDING_LABEL, "receivers": [{"node": "n", "margin_v": 1.0}]}
    guards = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15}
    assert glitch.screen_clears(case, screen, guards, 10.0)
    assert not glitch.screen_clears(case, {**screen, "io_sink_nets": ["aggr"]}, guards, 10.0)


def _linear_runner(level):
    from test_glitch_noise import engine

    def run(argv, cwd):
        if "ngspice" not in map(str, argv):
            return engine(argv, cwd)
        names = re.findall(r"^\.meas tran (\S+) MAX", Path(argv[-1]).read_text(), re.M)
        return type("Done", (), {"returncode": 0, "stderr": "",
                                 "stdout": "\n".join(f"{n} = {level} at= 6e-09" for n in names)})()
    return run


@pytest.mark.parametrize("linear_v, verdict", [(1e-3, "PASS"), (2.0, "NOT_MEASURED")])
def test_a_tier_one_pass_also_needs_the_steeper_measured_edges(tmp_path, linear_v, verdict):
    # Margin 1.5 V. The Liberty-run edge keeps the resistive value (and the 1.25 V charge-sharing bound) within it: a
    # tier-1 pass on main. The measured run's 1 ps edge takes the resistive value to the swing, so the case leaves tier
    # 1; its linear bound at that edge then decides (1 mV per aggressor -> the 1.25 V charge-sharing floor: PASS;
    # 2 V per aggressor: pending for the decks). Main's numbers are untouched either way.
    from test_glitch_noise import library, pdk_holding, spef
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    run = _linear_runner(linear_v)
    base = {"u_agg/Y": (2e-10, 2e-10), "_unannotated": set()}
    _, stock, _ = glitch.analyze_corner(spef(tmp_path), libs, run, tmp_path / "stock", pdk_holding(10.0), base)
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, run, tmp_path / "head", pdk_holding(10.0),
                                             {**base, "_measured": {"u_agg/Y": (1e-12, 1e-12)}})
    stock = [c for c in stock if c["net"] == "victim"]
    head = [c for c in cases if c["net"] == "victim"]
    assert {c["reason"] for c in stock} == {"bound"}
    for before, after in zip(stock, head):
        assert after["rc_bound"] == before["rc_bound"] and after["bound_v"] == before["bound_v"]
        assert [r["bound_v"] for r in after["receivers"]] == [r["bound_v"] for r in before["receivers"]]
        assert after["measured_edge_bound"]["resistive_v"]["u_rcv:A"] > 1.5
        assert after["verdict"] == verdict
        if verdict == "PASS":
            assert after["reason"] == "linear_bound" and "liberty_edge_pass" not in after
        else:
            assert after["reason"] == "pending" and after["liberty_edge_pass"] == "bound"
            assert "steeper edges" in after["verdict_basis"]
    assert result["measured_edges"]["cases"] == len(cases) - sum(not c["aggressors"] for c in cases)
    assert result["linear"]["measured_edge_decks"] == 1
    # The spot check picks the same cases as main: a case held only by the measured edges is one of them.
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    parsed = glitch.read_spef(spef(tmp_path))
    names = [(c["net"], c["state"], why) for c, why in glitch.choose_samples(stock, parsed, libs, 10, ports)]
    assert [(c["net"], c["state"], why) for c, why in glitch.choose_samples(cases, parsed, libs, 10, ports)] == names


def test_a_linear_bound_pass_also_needs_the_steeper_measured_edges(tmp_path):
    from test_glitch_noise import library, pdk_holding, spef
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    base = {"u_agg/Y": (2e-10, 2e-10), "_unannotated": set()}
    calls = []

    def run(argv, cwd):  # main's Liberty-edge deck at 1 mV, the measured-edge deck at 2 V per aggressor
        if "ngspice" in map(str, argv):
            calls.append(Path(argv[-1]).parent.name)
            return _linear_runner(2.0 if "measured" in calls[-1] else 1e-3)(argv, cwd)
        return _linear_runner(0)(argv, cwd)
    _, stock, _ = glitch.analyze_corner(spef(tmp_path), libs, run, tmp_path / "stock", pdk_holding(1e6), base)
    _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, run, tmp_path / "head", pdk_holding(1e6),
                                        {**base, "_measured": {"u_agg/Y": (1e-12, 1e-12)}})
    stock = [c for c in stock if c["net"] == "victim"]
    head = [c for c in cases if c["net"] == "victim"]
    assert {c["reason"] for c in stock} == {"linear_bound"}
    for before, after in zip(stock, head):
        assert after["linear_bound"] == before["linear_bound"] and after["bound_v"] == before["bound_v"]
        assert (after["verdict"], after["liberty_edge_pass"]) == ("NOT_MEASURED", "linear_bound")
    assert calls.count("linear_0000") == 2 and "linear_measured_0000" in calls


def test_without_a_measured_run_tiers_one_and_one_and_a_half_are_mains(tmp_path):
    from test_glitch_noise import library, pdk_holding, spef
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    run = _linear_runner(1e-3)
    base = {"u_agg/Y": (2e-10, 2e-10), "_unannotated": set()}
    _, cases, result = glitch.analyze_corner(spef(tmp_path), libs, run, tmp_path / "a", pdk_holding(10.0), base)
    assert "measured_edges" not in result and not any("measured_edge_bound" in c for c in cases)
    assert result["linear"]["measured_edge_decks"] == 0
    # A measured run whose edges are not steeper changes nothing either.
    _, again, result = glitch.analyze_corner(spef(tmp_path), libs, run, tmp_path / "b", pdk_holding(10.0),
                                             {**base, "_measured": {"u_agg/Y": (3e-10, 3e-10)}})
    assert [(c["verdict"], c["reason"], c["bound_v"]) for c in again] == [
        (c["verdict"], c["reason"], c["bound_v"]) for c in cases]
    assert result["measured_edges"]["cases"] == 0


def _decision(levels, legal, measured=None, io=None):
    """Main's window tier, then the decision tier, with native levels per sample (all-aligned, window centres,
    linear worst all, linear worst window); `measured` adds the measured-capacitance run's windows."""
    from test_glitch_standard_b import ILLEGAL, LEGAL, SCREEN, TEST_ONLY, _case, _level, _windows
    spef, slews = _windows()
    if measured is not None:
        slews = {**slews, "_measured": {**slews, "_windows": measured}}
    if io is not None:
        slews = {**slews, "_io_measured": {**slews, "_windows": io}}
    case = _case()
    aligned = _level(levels[0], LEGAL if legal[0] else ILLEGAL)
    seen = []
    replies = iter([_level(level, LEGAL if ok else ILLEGAL) for level, ok in zip(levels[1:], legal[1:])])

    def replay(offsets, shifts):
        seen.append(dict(offsets))
        return next(replies)
    unresolved = glitch.window_resolve(case, aligned, replay, spef, slews, waveforms=lambda _: {})
    if unresolved.get("reason") != "distributed_window_unresolved":  # the window tier decided (main)
        glitch._decide(case, unresolved)
        return case, seen
    result = glitch.standard_b_decision(case, aligned, unresolved, replay, spef, slews, SCREEN,
                                        {**TEST_ONLY, "declaration": "test"})
    glitch._decide(case, result)
    return case, seen


# ILLEGAL crossings (6 ns, 6 ns) fall inside these measured windows: a then spans 1-7 ns and b 3-8 ns.
WIDER = {"a": {"rise": (5e-9, 7e-9)}, "b": {"rise": (3.5e-9, 8e-9)}}


def test_main_decision_samples_stay_and_the_measured_windows_only_add_legal_ones():
    # Main fails a legal window-centre sample (the window tier decides it): the head simulates the same sample, at
    # the same offsets, and fails it too, whatever the measured run's windows.
    stock, stock_seen = _decision([0.80, 1.20, 0.5, 0.5], (True,) * 4)
    assert stock["verdict"] == "FAIL" and stock["simulation"]["alignment"]["mode"] == "timing_window"
    for windows in (WIDER, {"a": {"rise": None}, "b": {"rise": (3e-9, 4e-9)}}):
        head, seen = _decision([0.80, 1.20, 0.5, 0.5], (True,) * 4, windows)
        assert seen == stock_seen and head["verdict"] == "FAIL"
        assert head["simulation"]["alignment"] == stock["simulation"]["alignment"]
    # Main fails a legal linear-offset sample in the decision tier: the same samples, the same FAIL.
    stock, stock_seen = _decision([0.80, 0.85, 1.20, 0.90], (True,) * 4)
    for windows in (WIDER, {"a": {"rise": None}, "b": {"rise": (3e-9, 4e-9)}}):
        head, seen = _decision([0.80, 0.85, 1.20, 0.90], (True,) * 4, windows)
        assert seen == stock_seen and head["verdict"] == stock["verdict"] == "FAIL"
        assert head["standard_b"]["decided_by"] == stock["standard_b"]["decided_by"] == "linear_worst_all"
        assert [s["offsets_s"] for s in head["standard_b"]["samples"]] == [
            s["offsets_s"] for s in stock["standard_b"]["samples"]]
    # A sample above the margin that main's windows rule out: legal within the union, so the head fails it.
    stock, stock_seen = _decision([0.80, 0.85, 1.20, 0.90], (True, True, False, True))
    head, seen = _decision([0.80, 0.85, 1.20, 0.90], (True, True, False, True), WIDER)
    assert stock["verdict"] == "NOT_MEASURED" and seen == stock_seen
    assert (head["verdict"], head["standard_b"]["decided_by"]) == ("FAIL", "linear_worst_all")
    assert "measured-capacitance run" in head["standard_b"]["legality"]
    # Below every margin the verdict is main's.
    stock, _ = _decision([0.80, 0.85, 0.90, 0.94], (True,) * 4)
    head, _ = _decision([0.80, 0.85, 0.90, 0.94], (True,) * 4, WIDER)
    assert head["verdict"] == stock["verdict"] == "PASS"


def test_mixed_sta_preserves_the_io_only_edge_at_the_bound(tmp_path):
    from test_glitch_noise import engine, library, pdk_holding, spef
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    stock = {"u_agg/Y": (2e-10, 2e-10), "_unannotated": set()}
    io = {"u_agg/Y": (132.710e-12, 132.710e-12)}
    full = {"u_agg/Y": (132.734e-12, 132.734e-12)}

    def check(name, **runs):
        # A failed linear deck cannot rescue an unresolved early bound.
        _, cases, _ = glitch.analyze_corner(spef(tmp_path), libs, engine, tmp_path / name, pdk_holding(5774),
                                            {**stock, **runs}, deck_run=lambda *_: None)
        return next(c for c in cases if c["net"] == "victim" and c["state"] == "low")

    old = check("old", _measured=io)
    all_pins = check("full", _measured=full)
    mixed = check("mixed", _measured=full, _io_measured=io)
    assert old["measured_edge_bound"]["nodes"]["u_rcv:A"] > 1.5
    assert all_pins["verdict"] == "PASS" and all_pins["reason"] == "bound"
    assert mixed["verdict"] == old["verdict"] == "NOT_MEASURED"
    assert mixed["measured_edge_bound"] == old["measured_edge_bound"]
    assert glitch._measured_edges(mixed, screen=True)["aggressors"][0]["ramp_s"] == (
        glitch._measured_edges(all_pins)["aggressors"][0]["ramp_s"])
    assert check("reversed", _measured=io, _io_measured=full)["measured_edge_bound"] == old["measured_edge_bound"]
    assert check("fallback", _io_measured=io)["measured_edge_bound"] == old["measured_edge_bound"]


def test_either_measured_union_preserves_a_legal_failure():
    args = [0.80, 0.85, 1.20, 0.90], (True, True, False, True)
    incomplete = {"a": {"rise": None}, "b": {"rise": (3e-9, 4e-9)}}
    only, offsets = _decision(*args, incomplete)
    assert only["verdict"] == "NOT_MEASURED"
    for full, io in ((incomplete, WIDER), (WIDER, incomplete), (None, WIDER)):
        case, seen = _decision(*args, full, io)
        assert seen == offsets and case["verdict"] == "FAIL"
        assert case["standard_b"]["decided_by"] == "linear_worst_all"


def test_the_sta_liberty_copy_is_all_or_nothing_and_names_what_it_could_not_write(tmp_path):
    lib = tmp_path / "io.lib"
    lib.write_text('library (io) {\n  capacitive_load_unit (1,pf);\n  cell ("PADIN") {\n    pin ("A") {\n'
                   '      direction : "input";\n      rise_capacitance : 0.038;\n'
                   '      rise_capacitance_range(0.036,0.039);\n      capacitance : 0.038;\n'
                   '      internal_power () {\n        capacitance : 0.5;\n      }\n    }\n'
                   '    pin ("OE") {\n      capacitance : 0.09;\n    }\n  }\n}\n')
    libs = _libs()
    parsed = copy.deepcopy(libs)
    paths, problem = glitch.receiver_libraries(libs, [lib], {("PADIN", "A"): 9e-15}, tmp_path / "out")
    text = Path(paths[0]).read_text()
    assert problem is None and paths[0] != str(lib)
    assert "rise_capacitance : 0.009000;" in text and "capacitance : 0.009000;" in text
    assert "rise_capacitance_range(0.009000,0.009000);" in text and "capacitance : 0.09;" in text
    assert "capacitance : 0.5;" in text  # a nested group keeps its own attribute
    assert libs == parsed  # the parsed Liberty is never changed
    # A pin the file does not hold: no copy, and the reason names the pins and the file.
    paths, problem = glitch.receiver_libraries(libs, [lib], {("PADIN", "A"): 9e-15, ("PADIN", "PD"): 9e-15},
                                               tmp_path / "out2")
    assert paths is None and "PADIN/A, PADIN/PD" in problem and "io.lib" in problem
    # A pin of a cell no Liberty file holds.
    paths, problem = glitch.receiver_libraries(libs, [lib], {("OTHER", "A"): 9e-15}, tmp_path / "out3")
    assert paths is None and "OTHER/A" in problem


def test_a_pin_group_on_one_line_is_not_written_while_opensta_keeps_its_liberty_value(tmp_path):
    lib = tmp_path / "io.lib"
    lib.write_text('library (io) {\n  cell ("PADIN") {\n    pin("A") { direction : "input"; capacitance : 0.038; }\n'
                   '  }\n}\n')
    assert glitch.liberty_receiver_copy(lib, {("PADIN", "A"): 9e-15}, 1e-12, tmp_path / "copy.lib") is None
    paths, problem = glitch.receiver_libraries(_libs(), [lib], {("PADIN", "A"): 9e-15}, tmp_path / "out")
    assert paths is None and "PADIN/A" in problem


def test_the_arrival_windows_span_the_measured_and_the_liberty_run():
    measured = {"_windows": {"u1/Y": {"rise": (1.0e-9, 2.0e-9), "fall": (1.0e-9, 2.0e-9)}, "u2/Y": {"rise": None}},
                "_clocks": {"clk": 10e-9}, "_propagated": {"clk"}, "u1/A": (1e-10, 1e-10)}
    liberty = {"_windows": {"u1/Y": {"rise": (1.1e-9, 2.6e-9), "fall": None}, "u2/Y": {"rise": (1e-9, 2e-9)}},
               "_unbounded_arrival_pins": {"u3/Y"}}
    out = glitch.union_windows(measured, liberty)
    assert out["_windows"]["u1/Y"] == {"rise": (1.0e-9, 2.6e-9), "fall": None}  # only the Liberty run reaches 2.6 ns
    assert out["_windows"]["u2/Y"]["rise"] is None and out["_unbounded_arrival_pins"] == {"u3/Y"}
    spef = {"nets": {"aggr": {"driver": {"inst": "u1", "pin": "Y"}}}}
    case = {"state": "low", "aggressors": [{"net": "aggr"}]}
    assert glitch._window_spans(case, spef, out)[0][0]["aggr"] == (1.0e-9, 2.6e-9)
    # Without both runs' windows there is no union test: the decision tier keeps main's legality alone.
    assert glitch._measured_legality(case, spef, {**liberty, "_measured": {**measured, "_windows": None}}) is None
    assert glitch._measured_legality(case, spef, liberty) is None


def _flow_owner(tmp_path):
    lef = tmp_path / "io.lef"
    lef.write_text("MACRO PADIN\nEND PADIN\n")
    (tmp_path / "test_pdk" / "libs.tech" / "ngspice").mkdir(parents=True)
    netlist = tmp_path / "design.nl.v"
    netlist.write_text("module top;\n  PADIN u_pad (.A(a));\n  INV u1 (.Y(a));\nendmodule\n")
    owner = type("Owner", (), {})()
    owner.step_dir = tmp_path / "step"
    owner.step_dir.mkdir()
    owner.config = {"PDK_ROOT": tmp_path, "PDK": "test_pdk", "DEFAULT_CORNER": "nom", "STA_CORNERS": ["nom"],
                    "CELL_SPICE_MODELS": ["cells.sp"], "PAD_LEFS": [str(lef)], "DESIGN_NAME": "top",
                    "VDD_PIN": "VDD", "GND_PIN": "VSS"}
    owner.toolbox = type("Toolbox", (), {"get_timing_files_categorized": staticmethod(
        lambda *_: (None, ["cells.lib"], None, None)), "filter_views": staticmethod(lambda *_: ["design.spef"])})()
    return owner, netlist


@pytest.mark.parametrize("mode", ["measured", "run_failed", "not_written", "nothing_measured", "mixed", "mixed_failed"])
def test_the_step_falls_back_to_the_liberty_run_alone_and_says_why(tmp_path, monkeypatch, mode):
    pytest.importorskip("librelane")
    from flow_ic_checks import DesignFormat, GlitchNoise
    owner, netlist = _flow_owner(tmp_path)
    views = tmp_path / "views.sp"
    views.write_text(CELL)
    runs, seen = [], {}
    liberty_run = {"u1/Y": (2e-10, 2e-10), "_windows": {}, "_unannotated": set()}

    def sta_slews(paths, *args):
        runs.append(list(paths))
        if list(paths) == ["cells.lib"]:
            return dict(liberty_run)
        if list(paths) == ["io.lib"]:
            return {"u1/Y": (4e-11, 4e-11), "_windows": {}}
        return {} if mode in ("run_failed", "mixed_failed") else {"u1/Y": (5e-11, 5e-11), "_windows": {}}

    def analyze(path, libraries, run, directory, characterization, slews, **kwargs):
        seen["slews"] = slews
        assert characterization(set(), {}) == ({}, {}, {})
        return {}, [], {"stage_seconds": {"openroad": 0}, "linear": {"seconds": 0}}
    monkeypatch.setattr(glitch, "read_liberty", lambda path: {"path": str(path), "cells": {"PADIN": {}},
                                                               "voltage": 5.0, "time_s": 1e-9, "cap_f": 1e-12})
    monkeypatch.setattr(glitch, "characterizer", lambda *args: (lambda receivers, drivers: ({}, {}, {})))
    monkeypatch.setattr(glitch, "read_spef", lambda path: {"nets": {}})
    monkeypatch.setattr(glitch, "switching_receiver_pins", lambda *args: {("PADIN", "A")})
    monkeypatch.setattr(glitch, "spice_views", lambda *args: (str(views), str(views), {}))
    monkeypatch.setattr(glitch, "receiver_capacitance", lambda *args: (
        {} if mode == "nothing_measured" else {("PADIN", "A"): {"min_f": 6e-15}}))
    monkeypatch.setattr(glitch, "receiver_libraries", lambda libs, key, caps, directory: (
        (None, "the Liberty copy could not state PADIN/A in cells.lib") if mode == "not_written"
        else (["measured.lib"], None)))
    if mode.startswith("mixed"):
        caps = {("PADIN", "A"): {"min_f": 6e-15}, ("INV", "A"): {"min_f": 2e-15}}
        monkeypatch.setattr(glitch, "switching_receiver_pins", lambda *args: set(caps))
        monkeypatch.setattr(glitch, "receiver_capacitance", lambda *args: caps)
        monkeypatch.setattr(glitch, "receiver_libraries", lambda libs, key, values, directory: (
            ["io.lib" if set(values) == {("PADIN", "A")} else "measured.lib"], None))
    monkeypatch.setattr(glitch, "sta_slews", sta_slews)
    monkeypatch.setattr(glitch, "analyze_corner", analyze)
    import sdc_environment
    monkeypatch.setattr(sdc_environment, "glitch_input_driver", lambda *args: None)
    prepared = GlitchNoise.prepare(owner, {DesignFormat.SPEF: {"nom": "design.spef"}, DesignFormat.NETLIST: str(netlist)},
                                   tmp_path / "root", 1, lambda argv, cwd: None)
    report = prepared["report"]
    assert runs[0] == ["cells.lib"]  # main's OpenSTA run, first and unchanged
    if mode.startswith("mixed"):
        assert runs == [["cells.lib"], ["io.lib"], ["measured.lib"]]
        assert seen["slews"]["_io_measured"]["u1/Y"] == (4e-11, 4e-11)
        assert ("_measured" in seen["slews"]) == (mode == "mixed")
        assert seen["slews"]["u1/Y"] == liberty_run["u1/Y"]
        return
    assert {k: v for k, v in seen["slews"].items() if k != "_measured"} == liberty_run
    if mode == "measured":
        assert runs == [["cells.lib"], ["measured.lib"]] and seen["slews"]["_measured"]["u1/Y"] == (5e-11, 5e-11)
        assert "receiver_capacitance_fallback" not in report
        return
    assert "_measured" not in seen["slews"]
    reason = " ".join(report["receiver_capacitance_fallback"].values())
    assert {"run_failed": "did not complete", "not_written": "PADIN/A in cells.lib",
            "nothing_measured": "no IO-cell input pin was measured"}[mode] in reason
    assert runs == ([["cells.lib"], ["measured.lib"]] if mode == "run_failed" else [["cells.lib"]])


def test_rail_measurements_ignore_settling_and_keep_the_two_ramp_sta_minimum(tmp_path):
    fake, calls = _fake_ngspice(lambda k, v: 8e-15 if v < 2 else 12e-15)

    def settling(argv, cwd):
        result = fake(argv, cwd)
        wave = cwd / "cap.txt"
        rows = wave.read_text().splitlines()
        # A tail after the ramp is not the pin's DC current at either rail.
        for i in range(len(rows) - 50, len(rows)):
            fields = rows[i].split()
            fields[2] = "1e-4"
            rows[i] = " ".join(fields)
        wave.write_text("\n".join(rows) + "\n")
        return result

    record = _measure(tmp_path, settling)["PADIN", "A"]
    assert len(calls) == 8 and sum("PWL(0 5" in deck for deck in calls) == 4
    assert record["min_f"] == pytest.approx(8e-15, abs=1e-18)
    assert record["excursion_f"]["low"][0] == pytest.approx(8e-15, abs=1e-18)
    assert record["excursion_f"]["high"][0] == pytest.approx(12e-15, abs=1e-18)
    assert record["excursion_f"]["high"][-1] == pytest.approx(8e-15, abs=1e-18)
