"""Step 70 screen tier: the deck builder shared by every ngspice call, and the vectorised post-processing."""
import math
import random
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch

np = pytest.importorskip("numpy")


@pytest.mark.parametrize("seed", range(6))
def test_sliding_window_max_is_the_circular_window_max(seed):
    rnd = random.Random(seed)
    for _ in range(40):
        n = rnd.randint(1, 60)
        values = [rnd.random() for _ in range(n)]
        high = rnd.randint(0, n - 1)
        assert list(glitch._sliding_window_max(np.array(values), high)) == glitch._circular_window_max(values, 0, high)


# --- the deck builder (one network description for every ngspice call) ----------------------------------------------
SPEF = """*SPEF "ieee 1481-1999"
*DESIGN "probe"
*DIVIDER /
*DELIMITER :
*T_UNIT 1 NS
*C_UNIT 1 FF
*R_UNIT 1 OHM
*NAME_MAP
*1 victim
*2 aggr
*3 padnet
*4 u_drv
*5 u_rcv
*6 u_agg
*7 u_pad
*8 u_far

*D_NET *1 20
*CONN
*I *4:Y O *D INV
*I *5:A I *D INV
*I *8:A I *D INV
*CAP
1 *4:Y 1
2 *1:1 12
3 *5:A 1
4 *1:2 3
5 *1:1 *2:1 4
6 *1:2 *3:1 3
7 *1:2 *9:1 2
*RES
1 *4:Y *1:1 100
2 *1:1 *5:A 50
3 *1:1 *1:2 80
4 *1:2 *8:A 40
*END

*D_NET *2 12
*CONN
*I *6:Y O *D INV
*CAP
1 *2:1 6
2 *2:1 *1:1 4
3 *2:2 2
*RES
1 *6:Y *2:1 10
2 *2:1 *2:2 25
*END

*D_NET *3 10
*CONN
*I *7:Y O *D PAD
*CAP
1 *3:1 5
2 *3:1 *1:2 3
*RES
1 *7:Y *3:1 10
*END
"""


def _libs():
    pins = {"A": {"direction": "input", "capacitance_f": 2e-15, "function": None, "arcs": []},
            "Y": {"direction": "output", "capacitance_f": 0.0, "function": "!A", "arcs": []}}
    cell = {"pins": pins, "state": {}}
    return [{"cells": {"INV": cell, "PAD": cell}, "voltage": 1.8, "time_s": 1e-9}]


def _case(spef):
    return {"net": "victim", "state": "low", "endpoint_gaps": {"a": {}}, "holding_ohm": 160.0, "wire_ohm": 60.0,
            "holding_basis": glitch.HOLDING_LABEL,
            "aggressors": [{"net": "aggr", "ramp_s": 8e-11, "swing_v": 1.8}, {"net": "padnet", "ramp_s": 0.0, "swing_v": 1.8}],
            "receivers": [{"cell": "INV", "inst": "u_rcv", "pin": "A", "node": "u_rcv:A", "margin_v": 0.9}]}


def _setup(tmp_path):
    path = tmp_path / "probe.spef"
    path.write_text(SPEF)
    spef, libs = glitch.read_spef(path), _libs()
    case, ports = _case(spef), {"inv": ["A", "Y", "VDD", "VSS"]}  # no PDK subcircuit for PAD: a stepped aggressor
    setup = glitch._screen_setup(case, spef, libs, ports, {"aggr": {"low": 40.0, "high": 30.0}})
    return case, spef, libs, ports, setup, glitch._screen_elements(setup)


def test_the_element_count_is_the_decks_line_count_and_names_every_column(tmp_path):
    _, _, _, _, setup, elements = _setup(tmp_path)
    assert setup["stepped"] == {"padnet"}
    lines, columns = glitch._screen_deck_lines(setup, elements)
    assert glitch._screen_element_count(setup, elements) == len(lines) - 1
    assert len(columns) == len(setup["aggs"]) * len(setup["watch"])
    assert sum(1 for line in lines if line.startswith("V")) == 2  # aggr's clamp, padnet's source node
    assert any(line.startswith("CCa1_") and " a1_src " in line for line in lines)  # the stepped copy's coupling


def _fake_ngspice(calls):
    """A stand-in for ngspice: writes the deck's wrdata file with a smooth edge response that depends only on the
    column's own name, on ngspice's own (non-uniform, repeated-time) rows."""
    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        calls.append((Path(argv[-1]).name, deck))
        wave = re.search(r"^wrdata (\S+) (.*)$", deck, re.M)
        columns = wave[2].split()
        tran = re.search(r"^tran (\S+) (\S+) ", deck, re.M)
        dt, end = float(tran[1]), float(tran[2])
        rng = random.Random(7)
        times = sorted({0.0, end, *(rng.uniform(0, end) for _ in range(400)), *(i * dt for i in range(0, 3000, 7))})
        times.insert(5, times[5])  # a repeated time, as at a breakpoint
        with open(wave[1], "w") as out:
            for t in times:
                values = []
                for name in columns:
                    seed = sum(map(ord, name)) % 17 + 1
                    values.append(0.01 * seed * math.exp(-(t - 1e-9) / (seed * 3e-11)) * (t > 1e-9) if t > 1e-9 else 0.0)
                out.write(" ".join(f"{x:.9g}" for x in (t, *values)) + "\n")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def test_a_split_screen_runs_one_ngspice_deck_per_copy_with_the_same_values(tmp_path, monkeypatch):
    case, spef, libs, ports, setup, elements = _setup(tmp_path)
    chords = {"aggr": {"low": 40.0, "high": 30.0}}
    monkeypatch.setattr(glitch, "SCREEN_SPLIT_COPIES", 2)
    results = {}
    for name, split in (("one", False), ("per_copy", True)):
        calls = []
        results[name] = (glitch.full_network_screen(case, spef, libs, ports, chords, tmp_path / name,
                                                    _fake_ngspice(calls), {}, split=split), calls)
    (one, one_calls), (many, many_calls) = results["one"], results["per_copy"]
    assert len(one_calls) == 1 and len(many_calls) == 2
    assert (tmp_path / "one" / "screen.sp").exists()
    for index, (_, deck) in enumerate(many_calls):  # each deck holds its own copy only
        assert f"a{index}_" in deck and f"a{1 - index}_" not in deck
    for key in ("U_all_v", "U_win_v", "offsets_all_s", "elements", "columns", "stepped", "dt_s"):
        assert many[key] == one[key]
    assert one["U_all_v"]["u_rcv:A"] > 0


def test_the_shipped_threshold_splits_ten_or_more_copies_only():
    assert glitch.SCREEN_DECK_COPIES == 1 and glitch.SCREEN_SPLIT_COPIES == 10
    assert 0 < glitch.SCREEN_SPLIT_BAND < 1


def test_a_deck_that_does_not_complete_is_a_screen_error_in_every_mode(tmp_path, monkeypatch):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    monkeypatch.setattr(glitch, "SCREEN_SPLIT_COPIES", 2)
    for split in (False, True):
        screen = glitch.full_network_screen(case, spef, libs, ports, {"aggr": {"low": 40.0}}, tmp_path / f"s{split}",
                                            lambda argv, cwd: SimpleNamespace(returncode=1, stdout="", stderr=""),
                                            {}, split=split)
        assert screen == {"error": "screen: the screen deck did not complete"}


GUARDS = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15, "g_align_margin_fraction": 0.07}


def _policy_case(copies):
    return {"net": "v", "holding_basis": glitch.HOLDING_LABEL, "receivers": [{"node": "r", "margin_v": 1.0}],
            "aggressors": [{"net": f"a{i}"} for i in range(copies)]}


def _screen_of(value):
    return {"U_all_v": {"d": 0.1, "r": value}, "U_win_v": {"d": 0.1, "r": value}}


@pytest.mark.parametrize("value, copies, quick_decides", [
    (0.60, 12, True),    # 0.60 x 1.05 + 0.15 = 0.78 <= 1
    (0.80, 12, True),    # 0.80 x 1.05 + 0.15 = 0.99 <= 1
    (0.82, 12, False),   # clears as it is (0.82 + 0.15 = 0.97) but not with the band (0.82 x 1.05 + 0.15 = 1.011)
    (0.90, 12, False),   # does not clear: the one-deck screen decides
    (0.30, 4, False)])   # too few copies to split
def test_the_split_screen_is_the_screen_only_where_it_clears_with_the_band(monkeypatch, tmp_path, value, copies,
                                                                         quick_decides):
    calls = []

    def screen(*args, **options):
        calls.append(options.get("split", False))
        return _screen_of(value if options.get("split") else 0.9)
    monkeypatch.setattr(glitch, "full_network_screen", screen)
    got, cleared = glitch._liberty_screen(_policy_case(copies), {}, [], {}, {}, tmp_path, None, {}, None, GUARDS, 3.0)
    assert calls == ([True] if quick_decides else ([True, False] if copies >= glitch.SCREEN_SPLIT_COPIES else [False]))
    assert cleared == quick_decides and (got.get("screen_decks") is not None) == quick_decides


@pytest.mark.parametrize("pad_net, expected", [("aggr", ["screen.sp"]), ("padnet", ["screen_0.sp", "screen.sp"])])
def test_only_a_wired_pad_sink_skips_the_split_screen(tmp_path, pad_net, expected):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    case["pad_sink_nets"] = [pad_net]
    for i in range(len(case["aggressors"]), glitch.SCREEN_SPLIT_COPIES):
        net = f"extra{i}"
        spef["nets"][net] = spef["nets"]["aggr"]
        case["aggressors"].append({**case["aggressors"][0], "net": net})
    calls = []

    def missing_wave(argv, cwd):
        calls.append(Path(argv[-1]).name)

    screen, cleared = glitch.screen_tier(case, spef, libs, ports, {}, tmp_path, missing_wave, {}, None, GUARDS, 3.0)
    assert calls == expected
    assert screen.get("error") and not cleared


def test_a_split_screen_error_takes_the_one_deck_screen(monkeypatch, tmp_path):
    calls = []

    def screen(*args, **options):
        calls.append(options.get("split", False))
        return {"error": "screen: x"} if options.get("split") else _screen_of(0.3)
    monkeypatch.setattr(glitch, "full_network_screen", screen)
    got, cleared = glitch._liberty_screen(_policy_case(12), {}, [], {}, {}, tmp_path, None, {}, None, GUARDS, 3.0)
    assert calls == [True, False] and cleared and "screen_decks" not in got


def _old_grid(rows, start, dt, count):
    """The pure-Python interpolation the screen used before it was vectorised."""
    series, j = [[] for _ in rows[0][1:]], 0
    for i in range(count):
        t = start + i * dt
        while j + 1 < len(rows) - 1 and rows[j + 1][0] <= t:
            j += 1
        (t0, *v0), (t1, *v1) = rows[j], rows[j + 1]
        x = 0.0 if t <= t0 or t1 <= t0 else min(1.0, (t - t0) / (t1 - t0))
        for c in range(len(v0)):
            series[c].append(v0[c] + (v1[c] - v0[c]) * x)
    return series


@pytest.mark.parametrize("seed", range(6))
def test_the_vectorised_wave_reader_equals_the_pure_python_interpolation(tmp_path, seed):
    rnd = random.Random(seed)
    dt, start, count = 1e-12, 1e-9, 300
    end = start + count * dt
    times = sorted({0.0, end, *(rnd.uniform(0, end) for _ in range(rnd.randint(20, 200)))})
    at = rnd.randint(1, len(times) - 2)
    times.insert(at, times[at])  # a repeated time
    rows = [[t, *(rnd.uniform(-0.1, 0.5) for _ in range(3))] for t in times]
    path = tmp_path / "wave.txt"
    path.write_text("\n".join(" ".join(f"{x!r}" for x in row) for row in rows) + "\n")
    got = glitch._read_screen_wave(path, 3, start, dt, count, end)
    at = _old_grid(rows, start, dt, count + 1)
    inside = [[row for row in rows if start + i * dt <= row[0] < start + (i + 1) * dt] for i in range(count)]
    assert got.tolist() == [[max(line[i], line[i + 1], *(row[c + 1] for row in inside[i])) for i in range(count)]
                            for c, line in enumerate(at)]
    short = tmp_path / "short.txt"
    short.write_text("\n".join(" ".join(f"{x!r}" for x in row) for row in rows[:-5]) + "\n")
    with pytest.raises(ValueError, match="ended early"):
        glitch._read_screen_wave(short, 3, start, dt, count, end)
    with pytest.raises(ValueError, match="wrong width"):
        glitch._read_screen_wave(path, 2, start, dt, count, end)


def test_a_peak_between_two_grid_times_reaches_the_screen(tmp_path):
    path = tmp_path / "wave.txt"
    path.write_text("0 0\n1 0\n1.4 0\n1.5 0.5\n1.6 0\n2 0\n4 0\n")
    assert glitch._read_screen_wave(path, 1, 0.0, 1.0, 3, 4.0).tolist() == [[0.0, 0.5, 0.0]]


# --- the screen's post-processing -------------------------------------------------------------------------------
def _frozen_screen_values(case, spef, slews, h, dt, lag, root, facts):
    """The pure-Python screen post-processing of v1.49.42, kept as the reference of the vectorised one."""
    aggs = [a["net"] for a in case["aggressors"]]
    receivers = [r for r in case["receivers"] if r.get("margin_v")]
    nodes = list(dict.fromkeys([root] + [r["node"] for r in case["receivers"]]))
    u_all = {node: sum(max(max(h[a][node]), 0.0) for a in aggs) for node in nodes}
    out = {**facts, "dt_s": dt, "U_all_v": u_all, "U_win_v": None}
    worst = max(receivers, key=lambda r: u_all[r["node"]] / r["margin_v"])
    peak = {a: max(range(len(h[a][worst["node"]])), key=h[a][worst["node"]].__getitem__) * dt for a in aggs}
    offsets = {a: lag[a] - peak[a] for a in aggs}
    base = min(offsets.values())
    out["offsets_all_s"] = {a: offsets[a] - base for a in aggs}
    out["worst_all"] = f"{worst['inst']}/{worst['pin']}"
    found, why = glitch._window_spans(case, spef, slews)
    out["window_reason"] = why
    if found is None:
        return out
    spans, period = found
    n = int(round(period / dt))
    totals, out["U_win_v"] = {}, {}
    for node in nodes:
        total, older = [0.0] * n, 0.0
        for a in aggs:
            positive = [max(v, 0.0) for v in h[a][node]]
            positive = positive[:n] if len(positive) >= n else positive + [positive[-1]] * (n - len(positive))
            older += abs(h[a][node][min(n, len(h[a][node])) - 1])
            span = spans[a]
            if span is None:
                term = [max(positive)] * n
            else:
                low = int(math.floor(((span[0] - lag[a]) % period) / dt))
                width = int(math.ceil((span[1] - span[0]) / dt)) + 1
                best = glitch._circular_window_max(positive, 0, min(width, n - 1))
                term = [best[(i - low) % n] for i in range(n)]
            total = [x + y for x, y in zip(total, term)]
        totals[node] = total
        out["U_win_v"][node] = max(total) + older
    worst = max(receivers, key=lambda r: out["U_win_v"][r["node"]] / r["margin_v"])
    total = totals[worst["node"]]
    index = total.index(max(total))
    offsets = {}
    for a in aggs:
        positive = [max(v, 0.0) for v in h[a][worst["node"]]][:n]
        span = spans[a]
        if span is None:
            age = positive.index(max(positive))
        else:
            first = int(math.floor(((span[0] - lag[a]) % period) / dt))
            width = int(math.ceil((span[1] - span[0]) / dt)) + 1
            allowed = [x for x in ((index - first - k) % n for k in range(width + 1)) if x < len(positive)] or [0]
            age = max(allowed, key=lambda x: positive[x])
        offsets[a] = lag[a] - age * dt
    base = min(offsets.values())
    out["offsets_win_s"] = {a: offsets[a] - base for a in aggs}
    out["worst_win"] = f"{worst['inst']}/{worst['pin']}"
    return out


@pytest.mark.parametrize("seed", range(12))
def test_the_vectorised_screen_values_equal_the_pure_python_ones(seed):
    rnd = random.Random(seed)
    dt, length = 1e-12, rnd.choice([40, 120, 300])
    nets = ["a", "b", "c"][:rnd.randint(2, 3)]
    case = {"net": "v", "state": rnd.choice(["low", "high"]), "aggressors": [{"net": net} for net in nets],
            "receivers": [{"inst": "r1", "pin": "A", "node": "r1:A", "margin_v": 0.5},
                          {"inst": "r2", "pin": "A", "node": "r2:A", "margin_v": 0.8}]}
    spef = {"nets": {net: {"driver": {"inst": f"u_{net}", "pin": "Y", "node": f"u_{net}:Y"}} for net in nets}}
    period = rnd.choice([30, 90, 500]) * dt
    edge = "rise" if case["state"] == "low" else "fall"
    windows = {}
    for net in nets:
        if rnd.random() < 0.75:
            low = rnd.randint(0, 20) * dt
            windows[f"u_{net}/Y"] = {edge: (low, low + rnd.randint(1, 25) * dt)}
    slews = {"_windows": windows, "_clocks": {"clk": period}, "_propagated": {"clk"}}
    h = {net: {node: [rnd.uniform(-0.1, 0.6) * math.exp(-i / 30) for i in range(length)]
               for node in ("v:Y", "r1:A", "r2:A")} for net in nets}
    lag = {net: rnd.uniform(0, 5) * dt for net in nets}
    for kind in ("lists", "arrays"):
        series = h if kind == "lists" else {a: {n: np.array(s) for n, s in nodes.items()} for a, nodes in h.items()}
        old = _frozen_screen_values(case, spef, slews, h, dt, lag, "v:Y", {"x": 1})
        new = glitch._screen_values(case, spef, slews, series, dt, lag, "v:Y", {"x": 1})
        # The window sample's placement changed on purpose (inside every window, modulo the period:
        # test_glitch_window_sample_legal.py); everything else is the frozen reference's.
        assert new.keys() == old.keys()
        assert (new.get("offsets_win_s") or {}).keys() == (old.get("offsets_win_s") or {}).keys()
        drop = lambda out: {k: v for k, v in out.items() if k != "offsets_win_s"}
        assert drop(new) == drop(old)


def test_large_screen_batches_unique_saves_before_one_ordered_write(tmp_path, monkeypatch):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    names = [f"n{i}" for i in range(1092)]
    names.insert(128, names[0])
    names.append(names[127])
    columns = [(0, i, name) for i, name in enumerate(names)]
    monkeypatch.setattr(glitch, "_screen_deck_lines", lambda *_: (["RC"], columns))
    decks = []

    def capture(argv, cwd):
        decks.append(Path(argv[-1]).read_text())

    glitch.full_network_screen(case, spef, libs, ports, {"aggr": {"low": 40.0}}, tmp_path, capture, {})
    deck, = decks
    before, after = deck.split("\ntran ")
    saves = [line.split()[1:] for line in before.splitlines() if line.startswith("save ")]
    assert all(0 < len(batch) <= 128 for batch in saves)
    vectors = [f"v({name})" for name in names]
    assert [v for batch in saves for v in batch] == list(dict.fromkeys(vectors))
    assert [line.split()[2:] for line in after.splitlines() if line.startswith("wrdata ")] == [vectors]


@pytest.mark.parametrize("peak", [0.8499, 0.91])
@pytest.mark.parametrize("solver", ["sparse", "klu"])
def test_large_screen_keeps_combined_responses_for_legal_search(tmp_path, monkeypatch, peak, solver):
    case, spef, libs, ports, _, elements = _setup(tmp_path)
    case["receivers"][0]["margin_v"] = 1.0
    chords = {"aggr": {"low": 40.0, "high": 30.0}}
    nodes = {n for res, _, _ in elements["nets"] for _, a, b, _ in res for n in (a, b)}
    calls, responses = [], []
    monkeypatch.setattr(glitch, "SCREEN_SPLIT_COPIES", 2)
    monkeypatch.setattr(glitch, "SCREEN_LARGE_NODES", 2 * len(nodes))

    def waves(path, columns, start, dt, count, end):
        value = 0.8501 if path.name == "screen.txt" else peak
        return np.full((columns, count), value / 2)

    monkeypatch.setattr(glitch, "_read_screen_wave", waves)
    result, cleared = glitch._liberty_screen(case, spef, libs, ports, chords, tmp_path, _fake_ngspice(calls),
                                              {}, None, GUARDS, 3.0, responses, large_combined_solver=solver)
    assert not cleared
    assert len(calls) == 3
    expected = ".option method=gear klu\n" if solver == "klu" else ".option method=gear\n"
    assert expected in calls[-1][1]
    assert result.get("screen_solver_requested") == ("KLU" if solver == "klu" else None)
    assert all(".option method=gear\n" in deck for _, deck in calls[:-1])
    assert len(responses) == 1 and list(responses[0][0]) == ["aggr", "padnet"]
    assert result["U_all_v"]["u_rcv:A"] == 0.8501
    assert responses[0][0]["aggr"]["u_rcv:A"][0] == 0.8501 / 2
    assert set(result["offsets_all_s"]) == {"aggr", "padnet"}


@pytest.mark.parametrize("choice,large,split,expected", [
    ({}, True, False, False),
    ({"large_combined_solver": "sparse"}, True, False, False),
    ({"large_combined_solver": "klu"}, True, False, True),
    ({"large_combined_solver": "klu"}, False, False, False),
    ({"large_combined_solver": "klu"}, True, True, False),
])
def test_explicit_klu_only_large_combined(tmp_path, monkeypatch, choice, large, split, expected):
    case, spef, libs, ports, _, elements = _setup(tmp_path)
    chords = {"aggr": {"low": 40.0, "high": 30.0}}
    nodes = {n for res, _, _ in elements["nets"] for _, a, b, _ in res for n in (a, b)}
    monkeypatch.setattr(glitch, "SCREEN_SPLIT_COPIES", 2)
    monkeypatch.setattr(glitch, "SCREEN_LARGE_NODES", 2 * len(nodes) + (not large))
    calls = []
    result = glitch.full_network_screen(case, spef, libs, ports, chords, tmp_path, _fake_ngspice(calls), {},
                                        split=split, **choice)
    assert not result.get("error")
    assert len(calls) == (2 if split else 1)
    assert all((".option method=gear klu\n" in deck) is expected for _, deck in calls)
    assert result.get("screen_solver_requested") == ("KLU" if expected else None)


def test_unknown_solver_refused_before_native(tmp_path):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    calls = []
    result = glitch.full_network_screen(case, spef, libs, ports, {}, tmp_path, _fake_ngspice(calls), {},
                                        large_combined_solver="unknown")
    assert "unknown large combined screen solver" in result["error"]
    assert not calls


@pytest.mark.parametrize("choice", [None, "sparse", "klu"])
def test_standalone_cli_solver_choice_reaches_initial_and_reopened_settle(tmp_path, monkeypatch, choice):
    dummy_libs = [{"path": "neutral.lib", "cells": {}, "time_s": 1e-9}]
    cases = [{"reason": "pending"}]
    received, reopening = [], [cases, []]
    monkeypatch.setattr(glitch, "read_liberty", lambda _: dummy_libs[0])
    monkeypatch.setattr(glitch, "analyze_corner", lambda *a, **kw: ({}, cases, {}))
    monkeypatch.setattr(glitch, "holding_chords", lambda _: {})
    monkeypatch.setattr(glitch, "settle", lambda *a, **kw: received.append(kw["large_combined_solver"]) or {})
    monkeypatch.setattr(glitch, "summary", lambda *a: {})
    monkeypatch.setattr(glitch, "core_supply", lambda *a: 1.8)
    monkeypatch.setattr(glitch, "correlate", lambda *a, **kw: {})
    monkeypatch.setattr(glitch, "contradicted_nets", lambda *a: {"neutral"})
    monkeypatch.setattr(glitch, "reopen_bound_passes", lambda *a: reopening.pop(0))
    monkeypatch.setattr(glitch, "row_verdict", lambda *a: (None, {}))
    out = tmp_path / "output"
    args = ["--spef", "neutral.spef", "--lib", "neutral.lib", "--cell-spice", "neutral.sp",
            "--tech-dir", str(tmp_path), "--workers", "1", "--out", str(out)]
    if choice is not None:
        args += ["--large-combined-screen-solver", choice]
    assert glitch.main(args) == 0
    assert received == [choice or "sparse"] * 2
    import json
    report = json.loads((out / "glitch_noise.json").read_text())
    assert report.get("large_combined_screen_solver_requested") == ("klu" if choice == "klu" else None)
