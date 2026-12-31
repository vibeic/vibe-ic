"""Step 70: the screen's linear network solved once for all aggressors, against its own ngspice deck."""
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import glitch_noise as glitch
from test_glitch_screen_speed import _setup

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
import glitch_linear_screen as linear

GUARDS = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15, "g_align_margin_fraction": 0.07}


def _deck_solution(lines, columns, times):
    """The deck's own element lines solved by the matrix exponential, each EXP source its own exact state."""
    from scipy.linalg import expm
    nodes, sources, parts = {}, [], []
    for line in lines[1:]:
        name, a, b, rest = line.split(maxsplit=3)
        if name[0] == "V":
            _, swing, start, tau = map(float, re.match(r"EXP\((\S+) (\S+) (\S+) (\S+) ", rest).groups())
            sources.append((a, swing, tau))
        else:
            parts.append((name[0], a, b, float(rest)))
    forced = {node: k for k, (node, *_) in enumerate(sources)}
    for _, a, b, _ in parts:
        for node in (a, b):
            if node != "0" and node not in forced:
                nodes.setdefault(node, len(nodes))
    n, m = len(nodes), len(sources)
    G, C = np.zeros((n, n + m)), np.zeros((n, n + m))
    for kind, a, b, value in parts:
        matrix, value = (G, 1 / value) if kind == "R" else (C, value)
        for x, y in ((a, b), (b, a)):
            if x in nodes:
                matrix[nodes[x], nodes[x]] += value
                if y != "0":
                    matrix[nodes[x], nodes[y] if y in nodes else n + forced[y]] -= value
    # v = swing - q, dq/dt = -q / tau. States: node voltages, q, 1. Nodes without a capacitor are not in these decks.
    swing, rate = np.array([s for _, s, _ in sources]), np.array([1 / t for *_, t in sources])
    inverse = np.linalg.inv(C[:, :n])
    A = np.zeros((n + m + 1, n + m + 1))
    A[:n, :n] = -inverse @ G[:, :n]
    A[:n, n:n + m] = inverse @ (G[:, n:] - C[:, n:] * rate)
    A[:n, -1] = -inverse @ (G[:, n:] @ swing)
    A[n:n + m, n:n + m] = -np.diag(rate)
    state = np.concatenate([np.zeros(n), swing, [1.0]])
    return (expm(A * np.asarray(times)[:, None, None]) @ state)[:, [nodes[node] for *_, node in columns]].T


def _expected(setup, elements, picked):
    """The table's rows at the grid times `picked` from the deck's own lines: the highest response until the next one."""
    lines, columns = glitch._screen_deck_lines(setup, elements)
    inside = np.union1d(np.linspace(0, 1, 41), np.geomspace(1e-3, 1, 50))  # a fast edge peaks early in the first step
    rows = []
    for k in range(len(setup["aggs"])):  # each copy is a circuit of its own
        own = [line for line in lines[1:] if re.match(rf"[A-Z]+a{k}_", line)]
        mine = [column for column in columns if column[2].startswith(f"a{k}_")]
        fine = _deck_solution([lines[0], *own], mine, ((picked[:, None] + inside) * setup["dt"]).ravel())
        rows.append(fine.reshape(len(mine), len(picked), len(inside)))
    return np.concatenate(rows).max(axis=2)


def _grounded(nets):
    """Every node of `nets` with a small capacitor: the matrix exponential needs a state at each."""
    return [(res, caps + [(90 + i, n, 1e-18) for i, n in enumerate({n for _, a, b, _ in res for n in (a, b)})], pins)
            for res, caps, pins in nets]


@pytest.mark.parametrize("kept", [False, True])
def test_every_response_is_the_one_of_the_decks_own_elements(tmp_path, kept):
    case, spef, libs, ports, setup, elements = _setup(tmp_path)
    if kept:  # a driver input that stays on its aggressor's net couples it into the held output
        elements = {**elements, "kept": [(0, elements["drivers"][0], 3e-15)]}
    elements = {**elements, "nets": _grounded(elements["nets"])}
    count = int(round((setup["end"] - setup["start"]) / setup["dt"]))
    table, apart = linear.responses(setup, elements, count)
    picked = np.unique(np.geomspace(1, count - 1, 12).astype(int)) - 1
    expected = _expected(setup, elements, picked)
    assert len(setup["aggs"]) == 2 and setup["stepped"] == {"padnet"}  # a wired and a stepped aggressor
    assert expected.max() > 0.05
    assert np.abs(table[:, picked] - expected).max() < 5e-5 * 1.8
    assert apart < linear.AGREE


def _network():
    """Four wired and three stepped aggressors in mixed order, each with its own edge and swing, on a grid that steps
    over the fast ones; doubled couplings, couplings between aggressors, a loop, a pin, a kept input."""
    wired = ["vic", "w0", "w1", "w2", "w3"]
    nets = [([(0, f"{n}_a", f"{n}_b", 40.0 * (w + 1)), (1, f"{n}_b", f"{n}_c", 90.0), (2, f"{n}_a", f"{n}_c", 700.0)],
             [(0, f"{n}_b", 2e-15 * (w + 1))], [(0, f"{n}_c", 1.5e-15)]) for w, n in enumerate(wired)]
    pairs = [(k, "vic_b", n, f"{n}_c", 1e-15 * (k + 1)) for k, n in enumerate(wired[1:])]
    pairs += [(10, "vic_b", "w1", "w1_c", 2e-15), (11, "w0_a", "w2", "w2_b", 3e-15), (12, "vic_c", "quiet", None, 1e-15)]
    pairs += [(20 + k, "vic_c", n, None, 1e-15 * (k + 1)) for k, n in enumerate(("s0", "s1", "s2"))]
    pairs += [(30, "vic_c", "s1", None, 4e-15), (31, "w3_b", "s2", None, 2e-15)]
    aggs = ["s0", "w0", "w1", "s1", "w2", "w3", "s2"]
    window = 4e-8
    setup = {"aggs": [{"net": n} for n in aggs], "stepped": {"s0", "s1", "s2"}, "wired": wired,
             "quiet": {n: (150.0 * (k + 1), "case") for k, n in enumerate(wired[1:])}, "hold": 300.0, "start": 1e-9,
             "tau": {n: 1e-12 * 3 ** k for k, n in enumerate(aggs)}, "swing": {n: 1.0 + 0.6 * k for k, n in enumerate(aggs)},
             "watch": ["vic_a", "vic_c"], "dt": window / 3000, "end": 1e-9 + window}
    elements = {"nets": _grounded(nets), "pairs": pairs, "root": "vic_a", "kept": [(0, "w2_c", 2e-15)],
                "drivers": [f"{n}_a" for n in wired[1:]], "watch": ["vic_a", "vic_c"]}
    return setup, elements


def test_many_aggressors_each_get_their_own_edge_driver_and_couplings():
    setup, elements = _network()
    table, _ = linear.responses(setup, elements, 3000)
    picked = np.array([0, 1, 2, 3, 6, 20, 60, 300, 2998])
    assert len(setup["aggs"]) > linear.COLUMNS
    assert np.abs(table[:, picked] - _expected(setup, elements, picked)).max() < 5e-5 * max(setup["swing"].values())


def test_a_peak_between_two_grid_times_is_in_the_screen(tmp_path):
    """A slow aggressor stretches the grid to 10 ps and the pad's 2 ps edge peaks inside one step."""
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    case["aggressors"][0]["ramp_s"], case["holding_ohm"] = 1e-9, 200 + case["wire_ohm"]
    setup = glitch._screen_setup(case, spef, libs, ports, {})
    elements = glitch._screen_elements(setup)
    elements = {**elements, "nets": _grounded(elements["nets"])}
    lines, columns = glitch._screen_deck_lines(setup, elements)
    own = [lines[0]] + [line for line in lines[1:] if re.match(r"[A-Z]+a1_", line)]
    column = next(c for c in columns if c[0] == "padnet" and c[1] == "u_rcv:A")
    grid, fine = (_deck_solution(own, [column], times).max()
                  for times in (np.arange(1, 40) * setup["dt"], np.arange(1, 400) * setup["dt"] / 100))
    screen = glitch.full_network_screen(case, spef, libs, ports, {}, tmp_path / "screen", None, {}, shared=True)
    assert fine > 1.2 * grid  # what the grid alone would lose
    peak = linear.responses(setup, elements, 3000)[0][len(setup["watch"]) + setup["watch"].index("u_rcv:A")].max()
    assert peak == pytest.approx(fine, rel=2e-3) and screen["U_all_v"]["u_rcv:A"] > peak


def test_a_node_without_a_path_to_ground_is_an_error_not_a_result(tmp_path):
    case, spef, libs, ports, setup, elements = _setup(tmp_path)
    elements = {**elements, "nets": elements["nets"] + [([(0, "lost_a", "lost_b", 5.0)], [], [])]}
    with pytest.raises(ValueError):
        linear.responses(setup, elements, 300)


def test_contours_that_disagree_are_an_error(tmp_path, monkeypatch):
    *_, setup, elements = _setup(tmp_path)
    monkeypatch.setattr(linear, "ERROR", -3)
    with pytest.raises(ValueError, match="two contours differ"):
        linear.responses(setup, elements, 3000)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")
def test_the_screen_values_are_those_of_ngspice_at_tight_tolerances(tmp_path):
    case, spef, libs, ports, _, _ = _setup(tmp_path)

    def run(argv, cwd):
        path = Path(argv[-1])
        path.write_text(path.read_text().replace(".option method=gear", ".option method=gear reltol=1e-6 trtol=0.1 "
                                                 "vntol=1e-9 abstol=1e-15 chgtol=1e-19"))
        return subprocess.run([str(a) for a in argv], cwd=cwd, capture_output=True, text=True)
    arguments = case, spef, libs, ports, {"aggr": {"low": 40.0}}, tmp_path / "screen", run, {}
    native, shared = glitch.full_network_screen(*arguments), glitch.full_network_screen(*arguments, shared=True)
    for node, value in native["U_all_v"].items():
        assert shared["U_all_v"][node] == pytest.approx(value, abs=2e-4)
    for net, value in native["offsets_all_s"].items():
        assert shared["offsets_all_s"][net] == pytest.approx(value, abs=3 * native["dt_s"])


def _tier(tmp_path, monkeypatch, margin):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    case["receivers"][0]["margin_v"] = margin
    libs[0]["receiver_capacitance"] = {"measured": True}
    caps = {(net, j): glitch._pin_capacitance(libs, sink) for net, entry in spef["nets"].items()
            for j, sink in enumerate(entry["sinks"])}
    monkeypatch.setattr(glitch, "_receiver_screen_caps", lambda *args: caps)
    decks, responses = [], []

    def run(argv, cwd):
        decks.append(argv[-1])
        return None
    screen, cleared = glitch.shared_screen_tier(case, spef, libs, ports, {"aggr": {"low": 40.0}}, tmp_path / "screen",
                                                run, {"_measured": {"aggr/Y": (1, 1)}}, {"deck_generation": 0.0},
                                                GUARDS, 2.0, responses)
    return screen, cleared, decks, responses


def test_a_value_just_within_its_limit_goes_to_the_transistor_decks(tmp_path, monkeypatch):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    value = glitch.full_network_screen(case, spef, libs, ports, {"aggr": {"low": 40.0}}, tmp_path, None, {},
                                       shared=True)["U_all_v"]["u_rcv:A"]
    limit = value / 0.85  # the margin whose declared limit is exactly this value
    for factor, near in ((1.10, False), (1.03, True), (1.001, True), (0.999, False), (0.90, False)):
        screen, cleared, decks, responses = _tier(tmp_path, monkeypatch, limit * factor)
        assert not decks and cleared == (factor == 1.10) and bool(screen.get("near_limit")) == near
        (h, dt, lag), = responses  # the legal search starts from the same solution
        assert set(h) == set(lag) == {"aggr", "padnet"} and dt == screen["dt_s"]
        assert screen["screen_decks"] == "none: one shared factorisation" and screen["offsets_all_s"]
        assert screen["split_band"] == glitch.SCREEN_SPLIT_BAND  # a later rejudge applies it again
        assert ("measured_screen" in screen) == (cleared or near)


def test_a_case_near_the_limit_that_its_measured_loads_refuse_runs_no_deck(tmp_path, monkeypatch):
    solve = glitch.full_network_screen

    def heavier(case, *args, **options):
        found = solve(case, *args, **options)
        return {**found, "U_all_v": {k: 2 * v for k, v in found["U_all_v"].items()}} if "_screen_caps" in case else found
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    value = solve(case, spef, libs, ports, {"aggr": {"low": 40.0}}, tmp_path, None, {}, shared=True)["U_all_v"]["u_rcv:A"]
    monkeypatch.setattr(glitch, "full_network_screen", heavier)
    screen, cleared, decks, _ = _tier(tmp_path, monkeypatch, value / 0.85 * 1.03)
    assert not cleared and not decks and screen["measured_screen"]["U_all_v"]["u_rcv:A"] > value


def test_the_windowed_sum_is_not_below_the_networks(tmp_path):
    """Two edges as short as a step of the grid, each held to one instant: every sum of allowed ages is in the row."""
    setup, elements = _network()
    dt = setup["dt"]
    setup["tau"] = {**setup["tau"], "w0": 0.3 * dt, "s1": 0.2 * dt}
    table, _ = linear.responses(setup, elements, 3000)
    lines, _ = glitch._screen_deck_lines(setup, elements)
    ages = np.linspace(0.05, 6, 120)
    exact = {k: _deck_solution([lines[0]] + [x for x in lines[1:] if re.match(rf"[A-Z]+a{k}_", x)],
                               [("", "", f"a{k}_vic_c")], ages * dt)[0] for k in (1, 3)}
    for shift in (0.0, 0.35, 0.8, 1.6, 2.3):  # the second edge's delay after the first, a window of no width
        together = np.interp(ages + shift, ages, exact[1], right=0) + exact[3]
        rows = np.floor(shift).astype(int) + np.arange(2)  # what _screen_values() looks at: floor to ceil + 1 of the window
        held = max(max(table[2 * 1 + 1, i + r] for r in rows if i + r < 3000) + table[2 * 3 + 1, i] for i in range(8))
        assert held >= together[ages + shift <= ages[-1]].max() - 1e-4


@pytest.mark.parametrize("error", [ValueError, MemoryError, ImportError])
def test_a_solution_that_fails_leaves_the_case_to_the_ngspice_decks(tmp_path, monkeypatch, error):
    def fail(*args):
        raise error("no solution")
    monkeypatch.setattr(linear, "responses", fail)
    screen, cleared, decks, responses = _tier(tmp_path, monkeypatch, 1.7)
    assert decks and not cleared and not responses


def test_a_window_too_short_for_two_contours_is_an_error():
    with pytest.raises(ValueError, match="too short"):
        linear.responses(*_network(), 2)


NEAR = 0.83  # clears the limit of 0.85, but not with SCREEN_SPLIT_BAND to spare


@pytest.mark.parametrize("io", [False, True])
@pytest.mark.parametrize("liberty, measured, window, expected", [
    (0.5, 0.5, None, "clear"), (NEAR, 0.5, None, "near"), (0.5, NEAR, None, "near"), (NEAR, 0.9, None, "refuse"),
    (0.9, 0.5, None, "refuse"), (0.5, 0.9, None, "refuse"), (None, 0.5, None, "decks"), (0.5, None, None, "decks"),
    (0.9, 0.5, 0.5, "clear"), (0.9, 0.5, NEAR, "near"), (0.9, 0.5, 0.9, "refuse"),
    (0.5, 0.9, 0.1, "refuse"), (0.5, NEAR, 0.1, "near")])
def test_both_load_models_must_clear_with_the_band_to_spare(tmp_path, monkeypatch, io, liberty, measured, window, expected):
    """`window`: what both models' aligned-by-window values are: they count for the Liberty loads of a core case alone."""
    if io and window and liberty != 0.5:
        expected = "refuse"
    if io and expected == "near":  # a pad cell has no transistor decision
        expected = "decks"
    decks = []

    def screen(case, *args, shared=False, **options):
        if not shared:
            decks.append(case)
            return {"error": "not run"}
        value = measured if "_screen_caps" in case else liberty
        if value is None:
            return {"error": "no solution"}
        return {"U_all_v": {"root": 0.1, "in": value}, "U_win_v": window and {"root": 0.1, "in": window},
                **({"io_sink_nets": ["a"]} if io else {})}
    monkeypatch.setattr(glitch, "full_network_screen", screen)
    monkeypatch.setattr(glitch, "_receiver_screen_caps", lambda *args: {})
    monkeypatch.setattr(glitch, "_qualified_io_aggressors", lambda *args: True)
    case = {"net": "v", "holding_basis": glitch.HOLDING_LABEL, "aggressors": [{"net": "a", "ramp_s": 1e-10}],
            "receivers": [{"node": "in", "margin_v": 1.0, "inst": "u", "pin": "A"}]}
    found, cleared = glitch.shared_screen_tier(
        case, {"nets": {"v": {"driver": {"node": "root"}}}}, [{"receiver_capacitance": {"measured": True}}], {}, {},
        tmp_path, None, {"_measured": {"a": (1, 1)}}, {}, GUARDS, 2.0)
    assert (cleared, bool(decks)) == {"clear": (True, False), "decks": (False, True), "refuse": (False, False),
                                      "near": (False, False)}[expected]
    assert bool(found.get("near_limit")) == (expected == "near")
    if cleared:
        assert found["split_band"] == found["measured_screen"]["split_band"] == glitch.SCREEN_SPLIT_BAND


@pytest.mark.parametrize("decided, clears, verdict, asked", [
    ("PASS", True, "PASS", 0), ("above", True, "FAIL", 0), ("NOT_MEASURED", True, "PASS", 1),
    ("NOT_MEASURED", False, "NOT_MEASURED", 1), ("raises", True, "PASS", 1),
    ("unsettled", True, "NOT_MEASURED", 0)])
def test_a_near_case_its_transistor_decks_cannot_measure_asks_the_ngspice_screen(tmp_path, monkeypatch, decided, clears,
                                                                                 verdict, asked):
    calls, values = [], {"U_all_v": {"r": 0.5}}

    def ngspice(*args, **options):
        calls.append(args)
        return dict(values), clears
    level = {"PASS": 0.2, "above": 1.2}.get(decided)

    def simulate(case, *args, offsets=None, **options):
        if decided == "raises":
            raise KeyError("no model")
        if decided == "unsettled":
            raise glitch.NotSettled("the receiver is outside its margin")
        if level is None:
            return {"error": "no deck", "passes": []}
        return {"receivers_level_v": {"u1/A": level}, "receivers_v": {"u1/A": level}, "receiver_max_v": level,
                "aggressor_crossings_s": offsets or {"a": 0.0, "b": 0.0}, "shifts": {}, "passes": []}
    monkeypatch.setattr(glitch, "declared_guards", lambda: GUARDS)
    monkeypatch.setattr(glitch, "shared_screen_tier", lambda *args, **options: ({**values, "near_limit": True}, False))
    monkeypatch.setattr(glitch, "screen_tier", ngspice)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "io_pad_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "simulate_case", simulate)
    case = {"net": "v", "state": "low", "aggressors": [{"net": "a", "ramp_s": 1e-10}, {"net": "b", "ramp_s": 1e-10}],
            "bound_v": 2.0, "margin_v": 1.0, "endpoint_gaps": {"a": {}},
            "receivers": [{"node": "r", "margin_v": 1.0, "inst": "u1", "pin": "A", "cell": "x",
                           "state_changing_input": False}]}
    spef = {"nets": {"v": {"driver": {"node": "root", "cell": "x", "pin": "Y"}, "sinks": []}}}
    glitch.settle([(case, ("key", spef, [{"voltage": 5.0}], {}))], cell_sources=[], tech_dir=tmp_path, power="VDD",
                  ground="VSS", folder=tmp_path / "work", run=None, seconds=None, workers=1,
                  prepared_views={"key": (tmp_path, None, None, {})})
    assert (case["verdict"], bool(calls)) == (verdict, bool(asked)), case.get("reason")
