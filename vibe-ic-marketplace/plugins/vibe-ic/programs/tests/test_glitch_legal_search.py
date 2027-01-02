"""The search of the legal alignments behind standard B's decision tier: a made-up linear victim, no simulator."""
import json
import math
from functools import cache
from pathlib import Path

import numpy as np
from types import SimpleNamespace

import pytest

import glitch_legal_search as search
import glitch_noise as glitch

DT, PERIOD = 1e-12, 40e-9
NETS = ["a", "b", "c", "d", "e"]
SPANS = {"a": (3.0e-9, 3.3e-9), "b": (3.2e-9, 3.6e-9), "c": (20e-9, 20.4e-9), "d": (39.7e-9, 39.95e-9),
         "e": (3.1e-9, 3.15e-9)}
GUARDS = {"g_align_margin_fraction": 0.07, "g_screen": 0.0, "a_screen_margin_fraction": 0.15}
TIME = np.arange(3000) * DT
LAG = {net: 50e-12 * math.log(2) for net in NETS}
SPEF = {"nets": {net: {"driver": {"node": net}} for net in NETS}}


def _response(k, delay=0.0):
    return np.exp(-((TIME - (160 + 40 * k) * 1e-12 - delay) / 120e-12) ** 2) * (0.3 - 0.04 * k)


def _case(margin):
    return {"net": "v", "state": "low", "aggressors": [{"net": net, "ramp_s": 50e-12} for net in NETS],
            "receivers": [{"inst": "u1", "pin": "A", "node": "r", "margin_v": margin, "cell": "INV",
                           "bound_v": None, "state_changing_input": False}]}


def _slews(spans=SPANS, **more):
    return {"_windows": {net: {"rise": span} for net, span in spans.items()}, "_clocks": {"clk": PERIOD},
            "_propagated": {"clk"}, "_clock_uncertainty_s": 0.0, **more}


class Circuit:
    """Superposition with every response later than the linear screen knows: the start is not the maximum."""

    def __init__(self, error=0.0, fail=None):
        self.decks, self.error, self.fail = [], error, fail

    def __call__(self, offsets, shifts):
        self.decks.append(dict(offsets))
        if self.fail and self.fail(len(self.decks)):
            return {"error": "ngspice aligned did not complete", "passes": []}
        crossings = {net: 6e-9 + offsets[net] + (self.error if net == "a" else 0.0) for net in NETS}
        total = np.zeros(100000)
        for k, net in enumerate(NETS):
            start = int(round((crossings[net] - LAG[net]) / DT)) + 30000
            response = _response(k, 9e-12 * k)
            total[start:start + len(response)] += response
        level = {"u1/A": float(total.max())}
        return {"receivers_level_v": level, "receivers_v": dict(level), "aggressor_crossings_s": crossings,
                "receiver_max_v": level["u1/A"],
                "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}]}


def _run(margin, circuit=None, legal=None, slews=None, journal=None, samples=(), band=None,
         charge=False):
    case, slews = _case(margin), slews or _slews()
    spans, why = search.box(case, SPEF, slews)
    assert spans, why
    h = {net: {"r": _response(k)} for k, net in enumerate(NETS)}
    begin, _ = search.starts(case, SPEF, *spans, (h, DT, LAG), GUARDS)
    legal = legal or glitch._legality(case, SPEF, slews)[0]
    return search.decide(case, *spans, begin, circuit or Circuit(), {}, legal, GUARDS, samples, journal,
                         band=band, droop=(lambda start, targets: search.droops(start, targets, (h, DT, LAG),
                                                                                case["receivers"])) if charge else None)


def _exhaustive():
    """The highest level over the legal alignments of a, b, e (c and d are nanoseconds away), on a 10 ps grid."""
    best = 0.0
    for a in np.arange(3.0e-9, 3.3001e-9, 10e-12):
        for b in np.arange(3.2e-9, 3.6001e-9, 10e-12):
            for e in (3.1e-9, 3.125e-9, 3.15e-9):
                total = np.zeros(6000)
                for k, at in ((0, a), (1, b), (4, e)):
                    start = int(round((at - 3e-9) / DT))
                    total[start:start + 3000] += _response(k, 9e-12 * k)
                best = max(best, float(total.max()))
    return best


def test_the_search_reaches_the_highest_legal_level_and_passes_only_clear_of_guard_and_residual():
    top = _exhaustive()
    found = _run(10.0)
    level, residual = found["level_v"]["u1/A"], found["residual_v"]["u1/A"]
    assert found["verdict"] == "PASS" and level >= top - residual - 1e-3
    assert found["result"]["receivers_level_v"] == found["level_v"]
    edge = (level + residual) / 0.93
    assert _run(edge * 1.001)["verdict"] == "PASS"
    close = _run(edge * 0.999)
    assert close["verdict"] == "NOT_MEASURED" and close["result"] is None and "residual" in close["why"]


def test_a_violation_found_only_by_the_search_fails():
    first = Circuit()
    level = _run(10.0, first)["level_v"]["u1/A"]
    start = max(Circuit()(offsets, {})["receivers_level_v"]["u1/A"] for offsets in first.decks[:2])
    assert level > start + 1e-3  # the ascent, not a start, gets there
    found = _run((level + start) / 2)
    assert found["verdict"] == "FAIL"
    assert found["result"]["receivers_level_v"]["u1/A"] > (level + start) / 2


def test_of_starts_one_step_apart_the_highest_is_climbed(monkeypatch):
    begin = search.starts(_case(10.0), SPEF, *search.box(_case(10.0), SPEF, _slews())[0],
                          ({net: {"r": _response(k)} for k, net in enumerate(NETS)}, DT, LAG), GUARDS)[0][:1]
    a, b = begin[0]["targets"]["a"], begin[0]["targets"]["b"]
    results = []
    for moved, height in ((12e-12, 0.0), (20e-12, 0.0), (12e-12, 9.0)):
        twin = {**begin[0], "targets": {**begin[0]["targets"], "a": a - moved, "b": b}}
        circuit = Circuit()

        def deck(offsets, shifts, circuit=circuit, twin=twin, height=height):
            result = circuit(offsets, shifts)
            if offsets == twin["targets"]:
                result["receivers_level_v"] = {"u1/A": result["receivers_level_v"]["u1/A"] + height}
            return result
        monkeypatch.setattr(search, "starts", lambda *args, twin=twin: ([*begin, twin], []))
        found = _run(100.0, deck)
        results.append((found["climbs"], [s["start"] for s in found["skipped_starts"]], found["level_v"]["u1/A"] > 9))
    assert results == [(1, [1], False), (2, [], False), (1, [0], True)]


def test_a_violation_only_in_the_widened_part_of_the_box_is_not_a_failure_and_never_a_pass():
    found = _run(0.4, legal=lambda result: False)
    assert found["verdict"] == "NOT_MEASURED" and found["legal"] == 0


def test_a_decision_sample_inside_the_box_counts_and_one_outside_does_not():
    high = {**Circuit()(dict.fromkeys(NETS, 0.0), {}), "receivers_level_v": {"u1/A": 9.9}}
    inside = {**high, "aggressor_crossings_s": {net: sum(span) / 2 for net, span in SPANS.items()}}
    assert _run(10.0, samples=[({}, high)])["verdict"] == "PASS"
    found = _run(10.0, samples=[({}, inside)], legal=lambda result: False)
    assert found["verdict"] == "NOT_MEASURED" and found["level_v"] == {"u1/A": 9.9}


def test_a_search_that_does_not_converge_is_not_measured():
    total = _run(10.0)["decks"]
    for broken in (1, 8, total):  # a start deck, a deck of the first sweep, a deck of the last one
        found = _run(10.0, Circuit(fail=lambda n, broken=broken: n == broken))
        assert found["verdict"] == "NOT_MEASURED" and "did not complete" in found["why"]
    plain = Circuit()

    def slips(offsets, shifts):  # one neighbour of the last sweep never lands inside the box
        result = plain(offsets, shifts)
        if len(plain.decks) >= total:
            result["aggressor_crossings_s"]["b"] += 3e-9
        return result
    found = _run(10.0, slips)
    assert found["verdict"] == "NOT_MEASURED" and "did not land" in found["why"]


def test_a_crossing_error_is_removed_before_a_deck_counts():
    found = _run(10.0, Circuit(error=20e-12))
    assert found["verdict"] == "PASS" and found["inside_box"] > 0
    lost = _run(10.0, Circuit(error=2e-9))  # never inside: the start alignment was not searched
    assert lost["verdict"] == "NOT_MEASURED" and "off their aim" in lost["why"]


@cache
def _grid():
    return json.loads((Path(__file__).parent / "fixtures/legal_alignment_grid.json").read_text())


def _on_the_grid(margin, begin=None, band=None):
    """decide() over levels a transistor deck gave at every legal distance of two aggressors (d1 of the review)."""
    grid = _grid()
    spans = {net: tuple(span) for net, span in grid["windows_s"].items()}

    def circuit(offsets, shifts):
        crossings = {net: 1e-8 + value + grid["error_s"][net] for net, value in offsets.items()}
        level = float(np.interp((crossings["a"] - crossings["b"]) * 1e15, grid["distance_fs"], grid["level_1e-7_v"]))
        return {"receivers_level_v": {"u1/A": level * 1e-7}, "receivers_v": {}, "aggressor_crossings_s": crossings,
                "passes": []}

    def legal(result):
        return glitch._windows_admit(spans, grid["period_s"], result["aggressor_crossings_s"])
    return search.decide({"receivers": _case(margin)["receivers"]}, spans, grid["period_s"], begin or grid["starts"],
                         circuit, {}, legal, GUARDS, band=band)


def test_a_start_inside_the_box_is_climbed_from_where_it_was_aimed():
    """Its 42 ps crossing error made the start higher than all its corrected neighbours: the climb stopped at once,
    18 % below the highest legal level."""
    top = max(_grid()["level_1e-7_v"]) * 1e-7
    found = _on_the_grid(1.06875)
    assert found["verdict"] == "PASS" and found["level_v"]["u1/A"] >= top - found["residual_v"]["u1/A"] - 1e-5
    assert _on_the_grid(0.0405)["verdict"] == "FAIL"  # the highest legal level is 1.028 of this margin


def test_every_linear_peak_the_screen_does_not_clear_is_a_start_and_what_is_left_out_is_recorded():
    spans = {**dict.fromkeys("abe", (3e-9, 3.4e-9)), "c": (20e-9, 20.5e-9), "d": (20.4e-9, 20.9e-9)}
    amplitude = {"a": 0.40, "b": 0.40, "c": 0.36, "d": 0.36, "e": 0.01}  # the later pair: 89 % of the first, linear
    pulse = np.exp(-((TIME - 160e-12) / 120e-12) ** 2)
    h = {net: {"r": amplitude[net] * pulse} for net in NETS}

    def circuit(offsets, shifts):  # the transistors couple the later pair by 1.23 more than the screen
        crossings, total = {net: 6e-9 + offsets[net] for net in NETS}, np.zeros(100000)
        for net in NETS:
            start = int(round((crossings[net] - LAG[net]) / DT)) + 30000
            total[start:start + len(pulse)] += amplitude[net] * pulse * (1.23 if net in "cd" else 1)
        return {"receivers_level_v": {"u1/A": float(total.max())}, "receivers_v": {}, "passes": [],
                "aggressor_crossings_s": crossings}

    def run(margin):
        case, slews = _case(margin), _slews(spans)
        box, _ = search.box(case, SPEF, slews)
        begin, left_out = search.starts(case, SPEF, *box, (h, DT, LAG), GUARDS)
        legal, _ = glitch._legality(case, SPEF, slews)
        return begin, left_out, search.decide(case, *box, begin, circuit, {}, legal, GUARDS)
    begin, left_out, found = run(0.845)
    assert found["verdict"] == "FAIL" and found["level_v"]["u1/A"] > 0.845  # 0.72 x 1.23, not the first pair's 0.81
    begin, left_out, found = run(0.90)
    assert not any("c" in s["range"] for s in begin if not s["always"])
    cleared, = left_out
    assert cleared["why"] == "cleared by the screen's own limit" and cleared["linear_v"] == pytest.approx(0.72, abs=2e-3)
    begin, left_out, found = run(0.80)
    assert any("c" in s["range"] for s in begin if not s["always"]) and not left_out


def test_a_start_is_left_out_only_when_its_deck_is_the_guard_below_a_climb_and_that_is_recorded():
    low = _grid()["starts"][0]
    high = {**low, "always": False}
    level = _on_the_grid(10.0)["level_v"]["u1/A"]
    far = {**high, "targets": {**low["targets"], "a": low["range"]["a"][0]}}
    kept = _on_the_grid(10.0, [low, far])  # both far below 7 % of the margin apart
    assert not [s for s in kept["skipped_starts"] if "guard" in s["why"]]
    left = _on_the_grid(level * 1.2, [low, far])
    skipped, = left["skipped_starts"]
    assert skipped["start"] == 1 and skipped["level_v"]["u1/A"] < level * (1 - 1.2 * 0.07)


def _on_a_line(level, error, begin, samples=(), band=None, journal=None, each=None):
    """decide() on two aggressors where only x = crossing of a - crossing of b counts: level(x in ps), a's crossing
    error(offset of a, deck number), starts (x in ps, always), margin 1 V."""
    spans, count = {"a": (1e-9, 3e-9), "b": (1.9e-9, 2.1e-9)}, []

    def deck(offsets, shifts):
        count.append(offsets)
        crossings = {"a": 5e-9 + offsets["a"] + error(offsets["a"], len(count)), "b": 5e-9 + offsets["b"]}
        return {"receivers_level_v": {"u/A": level((crossings["a"] - crossings["b"]) * 1e12)}, "receivers_v": {},
                "aggressor_crossings_s": crossings,
                "passes": [{"attempt": "aligned", "offset_s": offsets["a"], "retry": False}]}
    case = {"receivers": [{"inst": "u", "pin": "A", "margin_v": 1.0}]}
    starts = [{"targets": {"a": x * 1e-12, "b": 0.0}, "range": {"a": (-900e-12, 900e-12)}, "always": always}
              for x, always in begin]
    return search.decide(case, spans, PERIOD, starts, deck, {}, lambda result: glitch._windows_admit(
        spans, PERIOD, result["aggressor_crossings_s"]), GUARDS, samples, journal, each, band=band)


def _second_hill(x):
    return 0.80 - 1e-5 * abs(x) if abs(x) < 60 else min(1.02, 0.80 + 0.003 * (abs(x) - 60)) if x > 0 else 0.7


def test_a_deck_off_its_aim_that_is_higher_than_every_climb_is_climbed_too():
    # The first deck lands 90 ps away on the hill to 1.02 V; its corrected rerun climbs the 0.80 V one.
    found = _on_a_line(_second_hill, lambda offset, number: 90e-12 if number == 1 else 0.0, [(0, True)])
    assert found["verdict"] == "FAIL" and found["level_v"]["u/A"] > 1.0
    low = _on_a_line(lambda x: 0.5 * _second_hill(x), lambda offset, number: 90e-12 if number == 1 else 0.0,
                     [(0, True)])
    assert low["verdict"] == "PASS" and low["climbs"] == 2 and low["level_v"]["u/A"] == pytest.approx(0.51)


def test_a_decision_sample_higher_than_every_climb_never_decides_a_pass():
    def run(at):
        crossings = {"a": 5e-9 + at, "b": 5e-9}
        sample = {"receivers_level_v": {"u/A": _second_hill(at * 1e12)}, "receivers_v": {}, "passes": [],
                  "aggressor_crossings_s": crossings}
        return _on_a_line(_second_hill, lambda offset, number: 0.0, [(0, True)], [({"a": at, "b": 0.0}, sample)])
    assert run(20e-12)["verdict"] == "PASS"
    found = run(100e-12)
    assert found["verdict"] == "NOT_MEASURED" and "decision sample" in found["why"]


def test_a_start_that_never_landed_is_not_skipped_as_low():
    def level(x):
        return 0.80 - 1e-5 * abs(x) if x < 300 else 1.02 - 0.004 * abs(x - 500) if abs(x - 500) < 110 else 0.5

    def run(miss):
        return _on_a_line(level, lambda offset, number: miss * (-1) ** number if offset > 3e-10 else 0.0,
                          [(0, True), (500, False)])
    assert run(0.0)["verdict"] == "FAIL"
    found = run(140e-12)
    assert found["verdict"] == "NOT_MEASURED" and "off their aim" in found["why"]


def test_a_low_start_whose_first_deck_misses_the_box_is_corrected_and_left_out():
    # Every crossing error is known only after a start's first deck: 1.5 ns + 60 ps lies outside a's window.
    def run(miss):
        return _on_a_line(lambda x: 0.6 if abs(x) < 300 else 0.2, lambda offset, number: miss if offset > 1e-9 else 0.0,
                          [(0, True), (1090, False)])
    found = run(70e-12)
    assert found["verdict"] == "PASS" and [s["start"] for s in found["skipped_starts"]] == [1]
    assert run(700e-12)["verdict"] == "NOT_MEASURED"  # beyond START_SEPARATION_S it is another alignment


@pytest.mark.parametrize("keep, tries, verdict", [(0.4, 6, "PASS"), (0.8, 4, "NOT_MEASURED"), (1.0, 4, "NOT_MEASURED")])
def test_a_start_that_gets_nearer_with_every_correction_runs_until_it_lands(keep, tries, verdict):
    # Aimed 1 ps inside its window's edge. Moving the edge of a by d changes its crossing error by -keep x d, so every
    # try misses by keep times the last one: 60, 24, 9.6, 3.8, 1.5 and 0.6 ps. One that keeps more than half of its
    # miss ends after the usual corrections, as before.
    spans, aim, decks = {"a": (1e-9, 3e-9), "b": (1.9e-9, 2.1e-9), "c": (1.9e-9, 2.1e-9)}, 1.099e-9, []

    def deck(offsets, shifts):
        far = offsets["a"] > 0.7e-9
        decks.append(far)
        a = offsets["a"] + (60e-12 - keep * (offsets["a"] - aim) if far else 0.0)
        return {"receivers_level_v": {"u/A": 0.2 if far else 0.6}, "receivers_v": {}, "passes": [],
                "aggressor_crossings_s": {"a": 5e-9 + a, "b": 5e-9 + offsets["b"], "c": 5e-9 + offsets["c"]}}
    starts = [{"targets": {"a": x, "b": 0.0, "c": 0.0}, "range": {"a": (-900e-12, aim)}, "always": always}
              for x, always in ((aim, False), (0.0, True))]
    # b and c at the early end of their windows: a may be at most 1.1 ns after them.
    found = search.decide({"receivers": [{"inst": "u", "pin": "A", "margin_v": 1.0}]}, spans, PERIOD, starts, deck, {},
                          lambda result: glitch._windows_admit(spans, PERIOD, result["aggressor_crossings_s"]), GUARDS)
    assert (sum(decks), found["verdict"]) == (tries, verdict)
    assert [s["start"] for s in found["skipped_starts"]] == ([0] if verdict == "PASS" else [])


def test_no_linear_peak_is_cleared_where_an_io_pad_cell_keeps_the_screen_from_clearing():
    case = _case(10.0)
    box, _ = search.box(case, SPEF, _slews())
    responses = {net: {"r": _response(k)} for k, net in enumerate(NETS)}, DT, LAG
    begin, left_out = search.starts(case, SPEF, *box, responses, GUARDS)
    assert [(s["always"], set(s["range"])) for s in begin[:1]] == [(False, {"a", "b", "e"})] and len(begin) == 2
    assert left_out[0]["peaks"] == 2  # c and d; the highest is a start all the same
    begin, left_out = search.starts(case, SPEF, *box, responses, GUARDS, may_clear=False)
    assert [set(s["range"]) for s in begin if not s["always"]] == [{"a", "b", "e"}, {"c"}, {"d"}] and not left_out


@pytest.mark.parametrize("seen", [1.0, 0.7, 0.5])
def test_a_far_peak_is_searched_although_the_screen_clears_it(seen):
    """Pulses a and b start together on their own; the legal maximum is with pulse c, 250 ps before them. The screen
    sees `seen` of the native response: at 0.5 its own limit clears every linear peak, and a search from the
    edges-together start alone ended early with a PASS."""
    pulses = {"a": (0.33, 85, 0.0), "b": (0.32, 86, 0.0), "c": (0.44, 84, -250.0)}
    spans = {"a": (3e-9, 7e-9), "b": (3e-9, 7e-9), "c": (3e-9, 5e-9)}

    def level(at):
        time = np.arange(-900, 600)
        return float(sum(v * np.exp(-((time - at[net] * 1e12 - x) / w) ** 2)
                         for net, (v, w, x) in pulses.items()).max())
    margin = level(dict.fromkeys(pulses, 0.0)) / 0.84
    assert level({"a": -250e-12, "b": -250e-12, "c": 0.0}) > margin
    grid = np.arange(0, 2400) - 1200
    responses = {net: {"r": seen * v * np.exp(-((grid - x) / w) ** 2)} for net, (v, w, x) in pulses.items()}
    case = {**_case(margin), "aggressors": [{"net": net, "ramp_s": 50e-12} for net in pulses]}
    begin, _ = search.starts(case, SPEF, spans, PERIOD, (responses, DT, dict.fromkeys(pulses, 1200e-12)), GUARDS)

    def deck(offsets, shifts):
        return {"receivers_level_v": {"u1/A": level(offsets)}, "receivers_v": {}, "passes": [],
                "aggressor_crossings_s": {net: 5e-9 + value for net, value in offsets.items()}}
    found = search.decide(case, spans, PERIOD, begin, deck, {}, lambda result: glitch._windows_admit(
        spans, PERIOD, result["aggressor_crossings_s"]), GUARDS, band=BAND)
    assert found["verdict"] == "FAIL"


@pytest.mark.parametrize("key", ["_measured", "_io_measured"])
def test_box_refuses_a_union_covering_the_whole_launch_period(key):
    # The current main contract admits one propagated launch clock.  A
    # measured union that covers the entire period is unbounded, not absent.
    case = _case(1.0)
    case["aggressors"] = case["aggressors"][:2]

    def run(start):
        return _slews({"a": (start, start + 1), "b": (start + 2, start + 3)},
                      _clocks={"clk": 4})

    primary = run(3)
    primary[key] = run(1)
    assert search.box(case, SPEF, primary) == (({"a": (1, 4), "b": (3, 6)}, 4), None)
    primary[key] = run(0)
    assert search.box(case, SPEF, primary) == (None, "no aggressor has a bounded switching window")


@pytest.mark.parametrize("key", ["_measured", "_io_measured"])
def test_box_refuses_a_measured_union_with_no_arrival_windows(key):
    primary = _slews()
    primary[key] = {**_slews(), "_windows": None}
    assert search.box(_case(1.0), SPEF, primary) == (None, "no OpenSTA arrival windows")


def test_the_box_holds_every_window_the_decision_counts_as_legal():
    case = _case(1.0)
    wide = {**SPANS, "a": (2.5e-9, 3.1e-9)}
    (spans, period), _ = search.box(case, SPEF, _slews(_measured=_slews(wide), _clock_uncertainty_s=0.25e-9))
    assert period == PERIOD and spans["a"] == pytest.approx((2.25e-9, 3.55e-9))
    assert spans["b"] == pytest.approx((2.95e-9, 3.85e-9))
    for slews in (_slews({**SPANS, "a": None}), _slews(_measured=_slews({**SPANS, "c": None})),
                  _slews({**SPANS, "c": (0.0, PERIOD)}), {},
                  _slews({**SPANS, "c": (0.0, 39.7e-9)}, _clock_uncertainty_s=0.25e-9),  # widened, it is the period
                  _slews(_clock_uncertainty_s=None)):
        assert search.box(case, SPEF, slews)[0] is None


def BAND(margin):
    return 0.01 * margin


EARLY = "within the margin after a coarse sweep"


def _rules(found):
    return [end["rule"] == EARLY for end in found.get("climb_ends", ())]


def test_a_climb_with_a_near_peak_far_below_the_margin_ends_after_a_coarse_sweep():
    top, whole, found = _exhaustive(), _run(10.0), _run(10.0, band=BAND)
    assert found["verdict"] == "PASS" and all(_rules(found)) and not any(_rules(whole))
    assert found["decks"] < whole["decks"] * 2 / 3
    level, allowed = found["level_v"]["u1/A"], found["residual_v"]["u1/A"]
    assert level + allowed >= max(top, whole["level_v"]["u1/A"])
    end = found["climb_ends"][0]
    assert allowed == max(e["allowance_v"]["u1/A"] for e in found["climb_ends"])
    assert end["sweep"] and all(d["level_v"]["u1/A"] <= level for d in end["sweep"]) and end["joint"]["moves_s"]


def test_an_early_end_never_passes_what_the_whole_search_does_not():
    passed = 0
    for run, reference in ((_run, _run(10.0)["level_v"]["u1/A"]),
                           (_on_the_grid, max(_grid()["level_1e-7_v"]) * 1e-7)):
        for share in (0.7, 0.8, 0.85, 0.88, 0.9, 0.91, 0.92, 0.925, 0.93, 0.95, 0.99, 1.01, 1.05):
            found, whole = run(reference / share, band=BAND), run(reference / share)
            assert found["verdict"] == whole["verdict"]
            if any(_rules(found)):
                level, allowed = found["level_v"]["u1/A"], found["residual_v"]["u1/A"]
                assert level + allowed >= reference and level + allowed <= 0.92 * reference / share + 1e-12
                passed += 1
    assert passed > 6


@pytest.mark.parametrize("level", [
    lambda x: 0.6 + 0.45 * math.exp(-((x - 60) / 30) ** 2),  # the start is in the foot of the higher peak
    lambda x: 0.7 + 0.35 * math.exp(-((x - 100) / 30) ** 2) - 2e-7 * x * x,  # at another peak, one step gains 0.1 mV
    lambda x: 0.5 + 0.001 * x if x < 850 else 0.0])  # it rises all the way to the window's edge
def test_a_higher_peak_some_steps_away_is_still_found(level):
    for band in (None, BAND):
        found = _on_a_line(level, lambda offset, number: 0.0, [(0, True)], band=band)
        assert found["verdict"] == "FAIL"


def _two_moved(level, high=900e-12, band=BAND, slip=0.0):
    """decide() on two moved aggressors: level(x of a, x of b in ps), margin 1 V, both windows up to `high`. A
    moved b lands `slip` to one side or the other of its aim."""
    spans, count = {"a": (1e-9, 3e-9), "b": (1e-9, 2e-9 + high), "c": (1.9e-9, 2.1e-9)}, []

    def deck(offsets, shifts):
        count.append(offsets)
        crossings = {net: 5e-9 + value for net, value in offsets.items()}
        crossings["b"] += slip * (-1) ** len(count) if abs(offsets["b"]) > 8e-12 else 0.0
        x, y = (1e12 * (crossings[net] - crossings["c"]) for net in "ab")
        return {"receivers_level_v": {"u/A": level(x, y)}, "receivers_v": {}, "aggressor_crossings_s": crossings,
                "passes": []}
    case = {"receivers": [{"inst": "u", "pin": "A", "margin_v": 1.0}]}
    start = {"targets": {"a": 0.0, "b": 0.0, "c": 0.0}, "range": {"a": (-900e-12, 900e-12), "b": (-900e-12, high)},
             "always": True}
    return search.decide(case, spans, PERIOD, [start], deck, {}, lambda result: glitch._windows_admit(
        spans, PERIOD, result["aggressor_crossings_s"]), GUARDS, band=band)


@pytest.mark.parametrize("weak", [
    lambda y: 0.35 * math.exp(-((y - 100) / 28) ** 2),  # one step gains 0.05 mV
    lambda y: 4e-4 * (y + 900)  - 0.36,  # a steady rise up to the window's edge
    lambda y: 4e-4 * min(abs(y), 880)])  # up on both sides
def test_a_strong_aggressor_at_its_peak_does_not_hide_what_a_weak_one_gains_far_away(weak):
    for band in (None, BAND):
        assert _two_moved(lambda x, y: 0.70 - 1e-4 * x * x + weak(y), band=band)["verdict"] == "FAIL"


def test_an_aggressor_at_its_windows_edge():
    """What it gains only outside its window does not count; what it gains inwards counts over its whole window."""
    outward = _two_moved(lambda x, y: 0.70 - 1e-4 * x * x + 1e-3 * y, high=0.0)
    assert outward["verdict"] == "PASS" and _rules(outward) == [True]
    assert outward["residual_v"]["u/A"] == pytest.approx(1e-4 * 16 ** 2)  # the sweep's largest change
    inward = _two_moved(lambda x, y: 0.70 - 1e-4 * x * x - 1e-4 * y, high=0.0)
    assert _rules(inward) == [True] and inward["residual_v"]["u/A"] == pytest.approx(0.09)
    assert _two_moved(lambda x, y: 0.70 - 1e-4 * x * x - 4e-4 * y, high=0.0)["verdict"] == "FAIL"


def test_a_side_without_a_peak_in_sight_is_moved_farther_when_it_alone_holds_the_climb():
    def level(x, y):  # one step of b shows a rise bending upwards; its peak is 50 ps away and 13 mV high
        return 0.88 - 2e-5 * x * x + 0.013 * math.exp(-((y - 50) / 30) ** 2)
    found = _two_moved(level)
    end = found["climb_ends"][0]
    assert found["verdict"] == "PASS" and any(d["move_s"] == pytest.approx(64e-12) for d in end["sweep"])
    assert found["level_v"]["u/A"] + found["residual_v"]["u/A"] >= 0.893
    assert found["decks"] < _two_moved(level, band=None)["decks"]


def test_an_early_end_goes_on_when_a_later_climb_went_higher():
    def level(x):  # a peak at 0.80 and, from a lower start, one at 0.913
        return 0.80 - 4e-5 * x * x if x < 200 else 0.913 - 2e-5 * (x - 560) ** 2
    begin = [(0, True), (460, True)]
    found = _on_a_line(level, lambda offset, number: 0.0, begin, band=BAND)
    assert found["verdict"] == "PASS" and found["level_v"]["u/A"] == pytest.approx(0.913, abs=1e-3)
    assert found["level_v"]["u/A"] + 0.07 + BAND(1.0) + found["residual_v"]["u/A"] <= 1.0
    assert found["climbs"] > 2  # the first climb was taken up again


def test_no_early_end_on_an_incomplete_sweep():
    whole = _run(10.0, band=BAND)["decks"]
    for broken in range(1, whole + 1):
        found = _run(10.0, Circuit(fail=lambda n, broken=broken: n == broken), band=BAND)
        assert found["verdict"] == "NOT_MEASURED" and "did not complete" in found["why"]
    plain = Circuit()

    def slips(offsets, shifts):  # aggressor b never lands where it is moved to
        result = plain(offsets, shifts)
        if len(plain.decks) > 2 and offsets["b"] != plain.decks[0]["b"]:
            result["aggressor_crossings_s"]["b"] += 3e-9
        return result
    assert not any(_rules(found) if (found := _run(10.0, slips, band=BAND)).get("climb_ends") else [])


def _journal(tmp_path, case=None, **numerics):
    return search.Journal(tmp_path, case or _case(10.0), [{"voltage": 5.5, "temperature": 125}],
                          {"tmax": "50p", "options": "x", **numerics}, "0000")


def test_a_finished_search_is_replayed_from_its_journal_and_the_deciding_deck_simulated_again(tmp_path):
    fresh, again = Circuit(), Circuit()
    first = _run(10.0, fresh, journal=_journal(tmp_path))
    second = _run(10.0, again, journal=_journal(tmp_path))
    assert again.decks == [second["offsets_s"]] and second["journal_decks"] == second["decks"] == len(fresh.decks)
    assert first["journal_decks"] == 0
    assert [second[k] for k in ("verdict", "level_v", "residual_v")] == [first[k] for k in (
        "verdict", "level_v", "residual_v")]
    path, = tmp_path.iterdir()  # one deck lost and the last line half written: they are simulated, the rest is read
    lines = path.read_text().splitlines()
    lost = [json.loads(lines[k])["offsets_s"] for k in (5, 9)]
    kept = [line for line in lines[1:] if json.loads(line).get("offsets_s") not in lost]
    path.write_text("\n".join([lines[0], *kept, lines[5][:40]]))
    third = Circuit()
    assert _run(10.0, third, journal=_journal(tmp_path))["level_v"] == first["level_v"]
    assert len(third.decks) < 8 and all(offsets in third.decks for offsets in lost)
    fourth = Circuit()
    _run(10.0, fourth, journal=_journal(tmp_path))  # the resumed run completed the journal
    assert len(fourth.decks) == 1


def test_a_journal_is_read_only_for_the_same_pad_model(tmp_path):
    make = lambda place, pads: search.Journal(place, _case(10.0), [{"voltage": 5.5, "temperature": 125}],  # noqa: E731
                                              {"tmax": "50p"}, "0000", pads)
    for k, (written, read, found) in enumerate([(None, "circuit", False), ("circuit", glitch.PAD_STEP, False),
                                                ("circuit", "circuit", True), (None, None, True)]):
        place = tmp_path / str(k)  # None: a case without a pad, or a line of the version before the pad model was named
        make(place, written).add({"b": 0.0}, {}, {"receivers_level_v": {"r/A": 0.1}, "aggressor_crossings_s": {"b": 0.0}})
        assert (make(place, read).find({"b": 0.0}, {}) is not None) == found


def test_a_replayed_deck_keeps_the_mark_of_a_modelled_pad(tmp_path):
    marked = _journal(tmp_path)
    levels = {"receivers_level_v": {"r/A": 0.1}, "aggressor_crossings_s": {"b": 0.0}}
    marked.add({"b": 0.0}, {}, {**levels, "passes": [{"attempt": "aligned", "pad_models": ["b"]}]})
    marked.add({"b": 1e-12}, {}, {**levels, "passes": [{"attempt": "aligned"}]})
    again = _journal(tmp_path)
    assert glitch.modelled_pads(again.find({"b": 0.0}, {})) == ["b"]
    assert again.find({"b": 1e-12}, {})["passes"] == []


@pytest.mark.parametrize("change", ["net", "vectors", "numerics", "corner", "offsets", "shifts"])
def test_a_journal_of_other_inputs_is_not_taken(tmp_path, change):
    fresh, again = Circuit(), Circuit()
    first = _run(10.0, fresh, journal=_journal(tmp_path))
    case = _case(10.0)
    path, = tmp_path.iterdir()
    if change == "net":
        case["net"] = "w"
    elif change == "vectors":
        case["holding_vectors"] = [{"A": 1}]
    elif change == "corner":
        path.write_text(path.read_text().replace('[5.5, 125]', '[5.5, -40]'))
    elif change in ("offsets", "shifts"):
        lines = [json.loads(line) for line in path.read_text().splitlines()]
        for entry in lines[1:]:
            entry[change if change == "shifts" else "offsets_s"] = {
                net: value + (1e-12 if net == "b" else 0.0) for net, value in entry["offsets_s"].items()}
        path.write_text("\n".join(map(json.dumps, lines)))
    journal = _journal(tmp_path, case, **({"tmax": "2p"} if change == "numerics" else {}))
    second = _run(10.0, again, journal=journal)
    assert second["journal_decks"] == 0 or change == "offsets" and second["journal_decks"] < len(fresh.decks)
    assert second["level_v"] == first["level_v"] and len(again.decks) > 1


@pytest.mark.parametrize("raised", [0.0, 0.2])
def test_a_journal_whose_deciding_deck_does_not_reproduce_decides_nothing(tmp_path, raised):
    _run(10.0, journal=_journal(tmp_path))
    path, = tmp_path.iterdir()
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    for entry in lines[1:]:
        entry["levels_v"] = {"u1/A": entry["levels_v"]["u1/A"] * 0.5 + raised * 100}
    path.write_text("\n".join(map(json.dumps, lines)))
    found = _run(10.0, journal=_journal(tmp_path))
    assert found["verdict"] == "NOT_MEASURED" and "does not reproduce" in found["why"]


@pytest.mark.parametrize("band", [None, lambda margin: 0.01 * margin])
@pytest.mark.parametrize("scale, x, tmax, verdict, level", [
    (0.5, 90, "50p", "PASS", 0.51),            # the climb goes on from the saved deck to the top of its hill
    (0.93, 90, "50p", "NOT_MEASURED", 0.9486),  # that top + guard is above the margin; the lower hill's is not
    (1.0, 140, "50p", "FAIL", 1.02),           # a legal saved deck above the margin
    (0.5, 1500, "50p", "PASS", 0.40),          # outside the box
    (0.5, 90, "2p", "PASS", 0.40)])            # of other inputs
def test_a_saved_deck_no_climb_asks_for_counts_and_is_climbed_from(tmp_path, band, scale, x, tmax, verdict, level):
    def height(at):
        return scale * _second_hill(at)
    offsets = {"a": x * 1e-12, "b": 0.0}
    _journal(tmp_path, tmax=tmax).add(offsets, {}, {
        "receivers_level_v": {"u/A": height(x)}, "aggressor_crossings_s": {a: 5e-9 + v for a, v in offsets.items()}})
    found = _on_a_line(height, lambda offset, number: 0.0, [(0, True)], band=band, journal=_journal(tmp_path))
    assert found["verdict"] == verdict and found["level_v"]["u/A"] == pytest.approx(level)
    assert _on_a_line(height, lambda offset, number: 0.0, [(0, True)], band=band)["verdict"] == "PASS"


def test_the_start_at_a_saved_deck_stays_in_the_windows_of_its_own_cycle():
    targets = {"a": 0.0, "b": 0.2e-9, "c": 17e-9, "d": -3.3e-9, "e": 0.0}
    start = search._start_at(targets, SPANS, PERIOD, ["a", "b", "c", "d"])
    assert start["targets"] == pytest.approx(targets) and set(start["range"]) == set("abcd")
    for net, (low, high) in start["range"].items():
        assert low <= targets[net] <= high and high - low == pytest.approx(SPANS[net][1] - SPANS[net][0] - 2e-12)
        for edge in (low, high):  # against e, which stays
            assert search._miss({"e": 0.0, net: edge}, {k: SPANS[k] for k in ("e", net)}, PERIOD) < 1e-15


GUARD = {**GUARDS, "authority": "test", "declaration": "test"}


def _decision(levels, outcome, slews=None, band=None):
    """standard_b_decision on four samples (level, legal) and a search that returns `outcome`."""
    case, slews = {**_case(1.0), "endpoint_gaps": {"a": {}}}, slews or _slews()
    centre = {net: sum(span) / 2 for net, span in SPANS.items()}
    replies = [{"receivers_level_v": {"u1/A": level}, "receivers_v": {"u1/A": level}, "receiver_max_v": level,
                "aggressor_crossings_s": centre if ok else dict.fromkeys(NETS, 0.0), "shifts": {}, "passes": []}
               if level is not None else {"error": "x", "passes": []} for level, ok in levels]
    calls = []

    def run(legal, shifts, samples):
        calls.append(samples)
        return dict(outcome)
    screen = {"U_all_v": {"r": 2.0}, "offsets_all_s": {"a": 0.0, "b": 1e-10}, "offsets_win_s": {"a": 0.0, "b": 2e-9}}
    samples = iter(replies[2:])
    unresolved = {"alignment": {"timed_sample": replies[1]}, "reason": "distributed_window_unresolved"}
    result = glitch.standard_b_decision(case, replies[0], unresolved, lambda *_: next(samples), SPEF, slews, screen,
                                        GUARD, search=run, band=band)
    glitch._decide(case, result)
    return case, calls


def _outcome(verdict, level, residual=0.0):
    return {"verdict": verdict, "why": "why", "level_v": {"u1/A": level}, "residual_v": {"u1/A": residual},
            "offsets_s": {}, "retried": 0, "violation": verdict == "FAIL",
            "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}],
            "result": {"receivers_level_v": {"u1/A": level}, "receivers_v": {"u1/A": level}, "receiver_max_v": level}
            if verdict != "NOT_MEASURED" else None}


ILLEGAL_HIGH = [(1.2, False), (0.6, True), (1.1, False), (0.7, True)]


@pytest.mark.parametrize("verdict, level", [("PASS", 0.8), ("FAIL", 1.05), ("NOT_MEASURED", 0.95)])
def test_the_search_decides_a_case_only_samples_outside_the_windows_hold_back(verdict, level):
    case, calls = _decision(ILLEGAL_HIGH, _outcome(verdict, level))
    assert len(calls) == 1 and case["verdict"] == verdict
    record = case["standard_b"]
    assert "result" not in record["legal_search"]
    assert [s["legal"] for s in record["samples"]] == [False, True, False, True]
    if verdict == "PASS":
        assert record["max_level_v"] == {"u1/A": 0.8} and "arrival windows" in case["verdict_basis"]
    if verdict == "FAIL":
        assert record["decided_by"] == "legal_search"


@pytest.mark.parametrize("levels, verdict", [
    ([(1.2, False), (0.6, True), (1.1, False), (0.95, True)], "NOT_MEASURED"),  # a legal sample inside its guard
    ([(1.2, False), (0.6, True), (1.1, False), (1.05, True)], "FAIL"),  # a legal sample above the margin
    ([(1.2, False), (0.6, True), (None, False), (0.7, True)], "NOT_MEASURED"),  # an incomplete sample
    ([(0.8, False), (0.6, True), (0.9, False), (0.7, True)], "PASS")])  # today's PASS keeps its route
def test_every_other_case_keeps_its_decision_without_a_search(levels, verdict):
    case, calls = _decision(levels, _outcome("PASS", 0.1))
    assert case["verdict"] == verdict and not calls


@pytest.mark.parametrize("room, searched", [(0.02, 0), (0.15, 1)])
def test_illegal_samples_inside_the_band_leave_a_pass_to_the_search(room, searched):
    levels = [(0.8, False), (0.6, True), (0.9, False), (0.7, True)]
    case, calls = _decision(levels, _outcome("PASS", 0.72), band=lambda margin: room * margin)
    assert case["verdict"] == "PASS" and len(calls) == searched
    assert case["standard_b"]["max_level_v"] == {"u1/A": 0.72 if searched else 0.9}


def test_the_candidate_numerics_count_the_search_residual_in_their_band():
    two_stage = glitch.TWO_STAGE["gf180mcuD"]
    band = max(2 * two_stage["candidate_error_v"], 0.01)
    for residual, decides in ((0.0, True), (0.02, False)):
        case, _ = _decision(ILLEGAL_HIGH, _outcome("PASS", 0.93 - band - 0.01, residual))
        assert glitch.candidate_standard_b_decides(case, case["simulation"], two_stage, GUARD) is decides


@pytest.mark.parametrize("bounded,pads", [(True, None), (False, None), (True, ["a"])])
@pytest.mark.parametrize("whole", [False, True])
def test_settle_searches_with_its_own_decks_and_keeps_their_journal(tmp_path, monkeypatch, bounded, pads, whole):
    spans = SPANS if bounded else {**SPANS, "c": None}
    circuit, numerics_seen, admitted = Circuit(), set(), []
    (tmp_path / "deck.sp").write_text("* deck\n")
    h = {net: {"r": _response(k)} for k, net in enumerate(NETS)}

    def simulate(case, *args, offsets=None, shifts=None, numerics=None, **kw):
        numerics_seen.add(numerics["tmax"])
        args[8](["ngspice", "-b", tmp_path / "deck.sp"], tmp_path)
        together = {net: 0.0 for net in NETS}
        result = circuit(offsets or together, shifts)
        result["shifts"] = {}
        result["passes"] = [{"attempt": "aligned", "retry": False, "reused_probe": False, "ngspice_seconds": 1.0,
                             "parse_seconds": 0.0, "rows": 1, "columns": 1, "waveform_bytes": 1}]
        return result

    def screen(*args, responses=None, **kw):
        responses.append((h, DT, LAG))
        return {"io_sink_nets": pads} if pads else {}
    margin = 0.85  # every edge at once is above it, the windows keep them apart
    case = {**_case(margin), "bound_v": 2.0, "margin_v": margin, "endpoint_gaps": {"a": {}},
            "holding_ohm": 100, "holding_basis": glitch.HOLDING_LABEL}
    monkeypatch.setattr(glitch, "declared_guards", lambda: GUARD)
    monkeypatch.setattr(glitch, "shared_screen_tier", lambda *args: ({"U_all_v": {"r": 2.0}}, False))
    monkeypatch.setattr(glitch, "full_network_screen", screen)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "simulate_case", simulate)
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers, peaks: admitted.append(peaks) or True)

    def run():
        settled = []
        if whole:
            monkeypatch.setattr(glitch, "spice_views", lambda *args: (None, None, {}))
        options = ({"on_settled": lambda case, result: settled.append(result)} if whole else
                   {"prepared_views": {"key": (tmp_path, None, None, {})}, "collect_records": list})
        records = glitch.settle([(case, ("key", SPEF, [{"voltage": 5.5}], _slews(spans)))], cell_sources=[],
                                tech_dir=tmp_path, power="VDD", ground="VSS", folder=tmp_path / "work",
                                run=lambda argv, cwd: SimpleNamespace(peak_rss_bytes=230 << 20),
                                seconds=None, workers=3, two_stage=glitch.TWO_STAGE["gf180mcuD"],
                                legal_journal=tmp_path / "journal", **options)
        if whole:
            return settled[0]
        result = records[0][1]
        glitch.reduce_simulations([(case, None)], records, None, 3)
        return result
    result = run()
    if not bounded:
        assert case["verdict"] == "NOT_MEASURED" and not (tmp_path / "journal").exists()
        return
    assert case["verdict"] == "PASS" and result["numerics"] == "C2" and numerics_seen == {"50p"}
    # The search's decks are sized by their own peak once one has run, never by the largest child of the process.
    assert set(admitted[-1]) == {230 << 20}
    found = result["standard_b"]["legal_search"]  # with a pad cell the peaks of c and d are searched, not cleared
    assert (found["starts"], bool(found["peaks_left_out"])) == ((4, False) if pads else (2, True))
    assert "C2 candidate band" in case["verdict_basis"]
    assert not list((tmp_path / "work").iterdir())
    done = len(circuit.decks)
    again = run()
    assert again["standard_b"]["max_level_v"] == result["standard_b"]["max_level_v"]
    assert len(circuit.decks) - done <= 5  # the samples and the deciding deck


def test_the_deck_that_decides_does_not_depend_on_which_deck_ends_first():
    def last_first(calls):
        return [call() for call in calls[::-1]][::-1]
    found = [_on_a_line(lambda x: 1.2 + x / 1000, lambda offset, number: 0.0, [(0, True), (100, True)], each=each)
             for each in (None, last_first)]
    serial, reversed_ = ({key: f[key] for key in ("verdict", "offsets_s", "result", "level_v", "passes")} for f in found)
    assert serial == reversed_ and serial["verdict"] == "FAIL"
    assert [p["offset_s"] for p in serial["passes"]] == [0.0, 100e-12]


def test_saved_violations_outside_the_new_climbs_ignore_completion_order(tmp_path):
    def replay(directory, each):
        def height(x):
            return 1.2 if x > 50 else 0.2

        def run(starts, order=None):
            return _on_a_line(height, lambda *_: 0.0, starts, journal=_journal(directory), each=order)
        run([(100, True), (200, True)], each)
        return run([(0, True)])

    serial = replay(tmp_path / "serial", None)
    reversed_ = replay(tmp_path / "reversed", lambda calls: [call() for call in reversed(calls)][::-1])
    assert serial["verdict"] == reversed_["verdict"] == "FAIL"
    assert serial["offsets_s"] == reversed_["offsets_s"] == {"a": 100e-12, "b": 0.0}


@pytest.mark.parametrize("stage", ["linear", "search"])
def test_parallel_deck_errors_take_the_same_fallback_as_serial(tmp_path, monkeypatch, stage):
    together = dict.fromkeys(NETS, 0.0)
    first, last = {**together, "a": 1e-10}, {**together, "a": 2e-10}
    screen = {"U_all_v": {"r": 2.0}}
    if stage == "linear":
        screen.update(offsets_all_s=first, offsets_win_s=last)

    def simulate(case, *args, offsets=None, near_step=(), **kwargs):
        if not near_step:
            if offsets == first:
                raise glitch.NotSettled("receiver outside margin")
            if offsets == last:
                raise glitch.PadCircuitIncomplete({"a"}, {"error": "pad deck incomplete"})
        levels = {"u1/A": 1.2 if not near_step and offsets is None else 0.2}
        return {"receivers_level_v": levels, "receivers_v": levels, "receiver_max_v": levels["u1/A"],
                "aggressor_crossings_s": offsets or together, "shifts": {}, "passes": []}

    def screen_tier(*args):
        args[-1].append(())  # starts supplied below
        return screen, False

    starts = [{"targets": plan, "range": {}, "always": True} for plan in (together, first, last)]
    monkeypatch.setattr(search, "starts", lambda *a, **kw: (starts, []))
    monkeypatch.setattr(glitch, "declared_guards", lambda: GUARD)
    monkeypatch.setattr(glitch, "shared_screen_tier", screen_tier)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "io_pad_aggressors", lambda *args: {"a"})
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "simulate_case", simulate)
    monkeypatch.setattr(glitch, "_offset_headroom", lambda *args: True)

    def run(workers):
        case = {**_case(1.0), "bound_v": 2.0, "margin_v": 1.0, "endpoint_gaps": {"a": {}}}
        glitch.settle([(case, ("key", SPEF, [{"voltage": 5.5}], _slews()))], cell_sources=[], tech_dir=tmp_path,
                      power="VDD", ground="VSS", folder=tmp_path / "work", run=None, seconds=None, workers=workers,
                      prepared_views={"key": (tmp_path, None, None, {})})
        return case["verdict"], case["reason"]

    assert run(1) == run(3) == ("NOT_MEASURED", "not_settled")


@pytest.mark.parametrize("reference", ["agrees", "lower", "samples_clear"])
def test_the_reference_numerics_never_pass_a_violation_the_candidate_search_met(tmp_path, monkeypatch, reference):
    """d3 of the review: 0.4 mV per step, well inside the candidate's error, decides whether a climb meets a ridge
    above the margin. The reference search starts from the candidate's highest alignments."""
    margin, circuit, legal = 0.85, Circuit(), {"50p": [], "2p": []}

    def height(distance, numerics):
        if distance < -101 or 240 < distance < 260:
            return 0.64 if reference == "lower" else 0.3  # the window centres
        if abs(distance) < 1e-6:  # every edge at once, outside the windows, holds the case back
            return 0.7 if reference == "samples_clear" and numerics == "2p" else 0.9
        x = distance + 40
        if x <= 110:
            return 0.6 + (x * 1e-4 if x < 0 else x * 2.5e-5 * (1 if numerics == "50p" else -1))
        ridge = 0.6 + min(1.06 * margin - 0.6, (x - 110) * 0.004)
        return min(ridge, 0.65) if reference == "lower" and numerics == "2p" else ridge

    def simulate(case, *args, offsets=None, shifts=None, numerics=None, **kw):
        result = circuit(offsets or dict.fromkeys(NETS, 0.0), shifts)
        crossings = result["aggressor_crossings_s"]
        level = height((crossings["b"] - crossings["a"]) * 1e12, numerics["tmax"])
        if glitch._windows_admit(SPANS, PERIOD, crossings):
            legal[numerics["tmax"]].append(level)
        return {**result, "receivers_level_v": {"u1/A": level}, "receivers_v": {"u1/A": level}, "receiver_max_v": level,
                "shifts": {}, "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False,
                                          "ngspice_seconds": 1.0, "parse_seconds": 0.0, "rows": 1, "columns": 1,
                                          "waveform_bytes": 1}]}

    def screen(*args, responses=None, **kw):
        responses.append(({net: {"r": _response(k)} for k, net in enumerate(NETS)}, DT, LAG))
        return {}
    for name, value in (("declared_guards", lambda: GUARD), ("full_network_screen", screen),
                        ("deck_gap", lambda *a: None), ("simulate_case", simulate),
                        ("shared_screen_tier", lambda *a: ({"U_all_v": {"r": 2.0}}, False)),
                        ("stepped_aggressors", lambda *a: set())):
        monkeypatch.setattr(glitch, name, value)
    case = {**_case(margin), "bound_v": 2.0, "margin_v": margin, "endpoint_gaps": {"a": {}}, "holding_ohm": 100,
            "holding_basis": glitch.HOLDING_LABEL}
    records = glitch.settle([(case, ("key", SPEF, [{"voltage": 5.5}], _slews()))], cell_sources=[], tech_dir=tmp_path,
                            power="VDD", ground="VSS", folder=tmp_path / "work", run=None, seconds=None, workers=1,
                            two_stage=glitch.TWO_STAGE["gf180mcuD"], prepared_views={"key": (tmp_path, None, None, {})},
                            collect_records=list)
    glitch.reduce_simulations([(case, None)], records, None, 1)
    assert max(legal["50p"]) > margin  # the candidate search met the violation
    assert case["verdict"] == ("NOT_MEASURED" if reference == "lower" else "FAIL")


def test_the_screens_own_responses_serve_the_search(monkeypatch, tmp_path):
    calls = []

    def screen(*args, responses=None, split=False, **kw):
        calls.append(split)
        if responses is not None:
            responses.append("linear")
        return {"U_all_v": {"r": 2.0}}
    monkeypatch.setattr(glitch, "full_network_screen", screen)
    monkeypatch.setattr(glitch, "screen_clears", lambda *args: False)
    kept, copies = [], glitch.SCREEN_SPLIT_COPIES
    case = {**_case(1.0), "aggressors": [{"net": str(k)} for k in range(copies)]}
    glitch.screen_tier(case, SPEF, [], {}, {}, tmp_path, None, {}, None, GUARD, 1.0, kept)
    assert kept == ["linear"] and calls == [True, False]  # only the one-deck screen's


def test_no_early_end_when_a_neighbour_did_not_land():
    def level(x, y):
        return 0.70 - 1e-5 * (x * x + y * y)
    assert _rules(_two_moved(level)) == [True]
    assert not any(_rules(_two_moved(level, slip=6e-12)))


def test_a_farther_peak_never_makes_the_allowance_smaller():
    """Just beyond REACH_STEPS the peak of one aggressor used to stop bounding how far the others may still move."""
    def allowance(peak):
        found = _two_moved(lambda x, y: 0.70 - 2e-6 * x * (x - 2 * peak) - 4e-6 * (y - 12) ** 2)
        assert _rules(found) == [True]
        return found["residual_v"]["u/A"]
    sizes = [allowance(peak) for peak in (56, 60, 63, 65, 68, 72, 80)]
    assert sizes == sorted(sizes)


def test_a_sweep_that_bends_too_little_points_to_no_near_peak():
    sweep, edges = {"a": {-1.0: 0.6989, 1.0: 0.7009}}, {"a": (-50.0, 50.0)}  # its peak is 5 steps away
    assert search.allowance(0.7, sweep, edges, True) is None
    other = search.allowance(0.7, sweep, edges, False)
    assert other["open"] == {("a", 1)} and other["volts"] == pytest.approx(0.0025)


def _ridge(late, band, narrow=45, broad=200, away=160, side=1):
    """Two equal narrow pulses a, b that peak together and a broad one, c, `late` V high, `away` ps before them
    (side -1: after them), whose window ends there. Only a and b together can go to c: either alone loses the other
    within a fraction of a step."""
    def level(a, b, c):
        return max(0.3 * math.exp(-((t - a) / narrow) ** 2) + 0.3 * math.exp(-((t - b) / narrow) ** 2)
                   + late * math.exp(-((t - c + away) / broad) ** 2) for t in range(-400, 200))
    margin, count = level(0, 0, 0) / 0.85, []
    held = (-2e-9, 0.0) if side > 0 else (0.0, 2e-9)
    spans = {"a": (3e-9, 7e-9), "b": (3e-9, 7e-9), "c": (5e-9 + held[0], 5e-9 + held[1]), "r": (4.9e-9, 5.1e-9)}

    def deck(offsets, shifts):
        count.append(offsets)
        return {"receivers_level_v": {"u/A": level(*(side * 1e12 * offsets[net] for net in "abc"))}, "receivers_v": {},
                "aggressor_crossings_s": {net: 5e-9 + value for net, value in offsets.items()}, "passes": []}
    start = {"targets": dict.fromkeys(spans, 0.0), "always": True,
             "range": {"a": (-2e-9, 2e-9), "b": (-2e-9, 2e-9), "c": held}}
    found = search.decide({"receivers": [{"inst": "u", "pin": "A", "margin_v": margin}]}, spans, PERIOD, [start], deck,
                          {}, lambda result: glitch._windows_admit(spans, PERIOD, result["aggressor_crossings_s"]),
                          GUARDS, band=band)
    return found, max(level(x, x, 0) for x in range(-200, 1, 5)) / margin


def test_aggressors_that_gain_only_together_towards_one_held_by_its_window():
    found, top = _ridge(0.4, BAND)
    assert top > 1.0 and found["verdict"] == "FAIL"
    # The same with a held pulse too weak to matter still ends early, and nothing legal is above what it allows.
    found, top = _ridge(0.02, BAND)
    whole, _ = _ridge(0.02, None)
    assert found["verdict"] == whole["verdict"] == "PASS" and _rules(found)[-1]
    assert found["level_v"]["u/A"] + found["residual_v"]["u/A"] >= whole["level_v"]["u/A"]
    held = [d for d in found["climb_ends"][-1]["sweep"] if d["past_window_s"]]
    assert [(d["aggressor"], d["past_window_s"]) for d in held][:1] == [("c", pytest.approx(16e-12))]


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("narrow, broad, away", [(15, 100, 100), (30, 100, 160), (15, 200, 160)])
def test_a_climb_to_the_finest_step_makes_the_common_move_too(narrow, broad, away, side):
    found, top = _ridge(0.4, None, narrow, broad, away, side)
    assert top > 1.0 and found["verdict"] == "FAIL"
    # Too weak a held pulse to reach the margin: the climb still converges and passes.
    found, top = _ridge(0.02, None, narrow, broad, away, side)
    assert found["verdict"] == "PASS" and not any(_rules(found)) and top < 1.0


def test_a_move_past_a_window_is_made_by_the_others_the_other_way():
    start = {"range": {"a": (-5.0, 9.0), "b": (-3.0, 9.0), "c": (-9.0, 2.0)}}
    at = {"a": 0.0, "b": 0.0, "c": 0.0, "still": 0.0}
    assert search._relative(start, at, {"c": 4.0}) == {"a": -2.0, "b": -2.0, "c": 2.0, "still": 0.0}
    assert search._relative(start, at, {"c": 9.0}) == {"a": -5.0, "b": -3.0, "c": 2.0, "still": 0.0}
    assert search._relative(start, at, {"a": -7.0}) == {"a": -5.0, "b": 2.0, "c": 2.0, "still": 0.0}
    assert search._relative(start, at, {"c": 1.0}) == {**at, "c": 1.0}
    # Past two opposite edges by the same amount: nothing to share, and still nobody leaves its window.
    assert search._relative(start, at, {"b": -4.0, "c": 3.0}) == {**at, "b": -3.0, "c": 2.0}
    edges, wide = search._reaches(start, at, 1.0)
    assert edges == start["range"]
    assert wide == {"a": (-14.0, 18.0), "b": (-12.0, 18.0), "c": (-18.0, 7.0)}  # own room and the most of another's


def test_a_droop_is_what_a_displaced_peak_can_cost_an_aggressor():
    responses = {net: {"r": _response(k)} for k, net in enumerate("ab")}, DT, LAG
    targets = {"a": LAG["a"] - 160e-12, "b": LAG["b"] - 200e-12}  # both responses peak at the same instant
    receivers, wide = _case(1.0)["receivers"], (-1e-9, 1e-9)
    found = search.droops({"range": {"a": wide, "b": wide}}, targets, responses, receivers)
    for net, peak in (("a", 0.3), ("b", 0.26)):
        assert found[net]["u1/A"] == pytest.approx(peak * (1 - math.exp(-(64 / 120) ** 2)), rel=0.01)
    # 100 ps from its peak it can win that back too, unless its window keeps it farther away than the others can move.
    late = {**targets, "a": targets["a"] + 100e-12}
    found = search.droops({"range": {"a": wide, "b": wide}}, late, responses, receivers)
    assert found["a"]["u1/A"] > 0.3 * (1 - math.exp(-(100 / 120) ** 2))
    held = search.droops({"range": {"a": (late["a"], 1e-9), "b": wide}}, late, responses, receivers)
    assert held["a"]["u1/A"] <= found["a"]["u1/A"]
    # An aggressor that drives an IO pad cell keeps its own decks: its linear response is no upper bound.
    assert search.droops({"range": {"a": wide, "b": wide}}, late, responses, receivers, ["a"]) == {"b": found["b"]}


def test_weak_aggressors_are_charged_their_droop_instead_of_being_moved():
    top, swept, found = _exhaustive(), _run(10.0, band=BAND), _run(10.0, band=BAND, charge=True)
    assert found["verdict"] == swept["verdict"] == "PASS" and all(_rules(found))
    assert found["decks"] < swept["decks"]
    assert found["level_v"]["u1/A"] + found["residual_v"]["u1/A"] >= max(top, swept["level_v"]["u1/A"])
    for end in found["climb_ends"]:
        moved = {d["aggressor"] for d in end["sweep"]}
        assert not moved & end["charged_v"].keys()
        if end["charged_v"]:
            assert search.TOGETHER in moved
            assert end["allowance_v"]["u1/A"] >= sum(v["u1/A"] for v in end["charged_v"].values())
    assert any(end["charged_v"] for end in found["climb_ends"])
    for share in (0.7, 0.8, 0.88, 0.91, 0.925, 0.95, 1.01):
        assert _run(top / share, band=BAND, charge=True)["verdict"] == _run(top / share, band=BAND)["verdict"]


def _charged(weak, droop, margin=1.0, slip=False, extra=False):
    """decide() on a strong aggressor s and four weak ones, 1 V margin, windows of 900 ps both ways; each weak one is
    charged `droop` V. weak(k, x): what weak k adds at x ps from its linear peak."""
    nets, count = ["s", "w0", "w1", "w2", "w3"], []
    spans = {**{net: (4.1e-9, 5.9e-9) for net in nets}, "r": (4.99e-9, 5.01e-9)}

    def deck(offsets, shifts):
        count.append(offsets)
        x = {net: 1e12 * offsets[net] for net in nets}
        crossings = {net: 5e-9 + value for net, value in offsets.items()}
        if slip and all(abs(x[f"w{k}"]) > 8 for k in range(4)):  # the common deck never lands
            crossings["w2"] += 6e-12 * (-1) ** len(count)
        level = 0.55 - 1e-5 * x["s"] ** 2 + sum(weak(k, x[f"w{k}"]) for k in range(4))
        levels = {"u/A": level}
        if extra:
            levels["probe/D"] = level
        return {"receivers_level_v": levels, "receivers_v": {}, "aggressor_crossings_s": crossings,
                "passes": []}
    start = {"targets": dict.fromkeys(spans, 0.0), "range": {net: (-899e-12, 899e-12) for net in nets}, "always": True}
    found = search.decide(
        {"receivers": [{"inst": "u", "pin": "A", "margin_v": margin}]}, spans, PERIOD, [start], deck, {},
        lambda result: glitch._windows_admit(spans, PERIOD, result["aggressor_crossings_s"]), GUARDS, band=BAND,
        droop=lambda start, targets: {net: {"u/A": 0.5 if net == "s" else droop} for net in start["range"]})
    return found


def test_charged_aggressors_at_their_peaks_are_moved_together():
    found = _charged(lambda k, x: 0.05 - 5e-6 * x * x, 0.02)
    end = found["climb_ends"][0]
    assert found["verdict"] == "PASS" and sorted(end["charged_v"]) == ["w0", "w1", "w2", "w3"]
    assert [d["aggressor"] for d in end["sweep"]] == ["s"] * 2 + [search.TOGETHER] * 4
    # start, s both ways, the four together a step and four steps both ways, the alignment again, the joint deck
    assert found["decks"] == 9 and found["residual_v"]["u/A"] >= 4 * 0.02


@pytest.mark.parametrize("far", [
    lambda x: 0.35 * math.exp(-((x - 100) / 60) ** 2),  # its native peak is 100 ps from the linear one
    lambda x: 0.35 * math.exp(-((x + 160) / 90) ** 2),  # one step shows less than the others' falls bend back
    lambda x: 0.35 * math.exp(-((x - 100) / 28) ** 2)])  # one step gains 0.05 mV, far below the others' falls
def test_a_charged_aggressor_whose_native_peak_is_far_from_the_linear_one_does_not_pass(far):
    found = _charged(lambda k, x: far(x) if k == 2 else 0.05 - 5e-6 * x * x, 0.02)
    assert found["verdict"] == "FAIL"


def test_where_the_charge_does_not_fit_or_its_deck_does_not_land_every_aggressor_is_moved():
    def weak(k, x):
        return 0.05 - 5e-6 * x * x
    for found in (_charged(weak, 0.2), _charged(weak, 0.02, slip=True)):
        end = found["climb_ends"][0]
        assert found["verdict"] == "PASS" and not end["charged_v"]
        assert {d["aggressor"] for d in end["sweep"]} == {"s", "w0", "w1", "w2", "w3"}


def test_a_journal_saved_under_another_margin_is_read(tmp_path):
    fresh, again = Circuit(), Circuit()
    first = _run(10.0, fresh, journal=_journal(tmp_path))
    second = _run(9.0, again, journal=_journal(tmp_path, _case(9.0)))
    assert second["level_v"] == first["level_v"] and len(again.decks) == 1 < len(fresh.decks)


@pytest.mark.parametrize("band, charge", [(None, False), (BAND, False), (BAND, True)])
def test_a_finished_search_is_decided_again_from_its_record(band, charge):
    """Under its own margin the record gives its own residual; under another, a PASS only where a new search passes."""
    first = json.loads(json.dumps(_run(1.0, band=band, charge=charge), default=float))
    assert first["verdict"] == "PASS"
    first["peaks_left_out"] = []
    key, = first["level_v"]
    level, held = first["level_v"][key], []
    for margin in (1.0, *np.linspace(level * 0.98, level * 1.4, 40)):
        residual, why = search.holds_again(first, {key: 1.0}, {key: margin}, GUARDS, band or (lambda m: 0.0))
        if residual is None:
            assert why
            continue
        held.append(margin)
        assert residual[key] == pytest.approx(first["residual_v"][key], abs=1e-12)
        assert level + 0.07 * margin + residual[key] <= margin
        assert _run(margin, band=band, charge=charge)["verdict"] == "PASS"
    assert 1.0 in held and 1 < len(held) < 41


def test_a_record_that_does_not_tell_is_searched_again():
    first = json.loads(json.dumps(_run(1.0, band=BAND), default=float))
    first["peaks_left_out"] = []
    key, = first["level_v"]

    def again(margin=0.99, **change):
        return search.holds_again({**first, **change}, {key: 1.0}, {key: margin}, GUARDS, BAND)
    assert again()[0]
    without = [{k: v for k, v in e.items() if k != "edges"} for e in first["climb_ends"]]
    assert again(climb_ends=without) == (None, "the legal search's record does not hold its climbs")
    assert again(climb_ends=[]) == (None, "the legal search's record does not hold its climbs")
    low = {"start": 1, "level_v": {key: first["level_v"][key] - 0.071}, "why": "more than the alignment guard below a climbed level"}
    assert again(skipped_starts=[low])[0]
    assert again(1.05, skipped_starts=[low]) == (None, "a start left out as too low is no longer")
    peak = {"receiver": key, "linear_v": 0.845, "why": "cleared by the screen's own limit"}
    assert again(peaks_left_out=[peak]) == (None, "a linear peak left out is no longer cleared by the screen's limit")
    for shares in ({"skipped_starts": [{**low, "level_v": None}]}, {"peaks_left_out": [{**peak, "linear_v": None}]}):
        assert again(**shares) == (None, "the legal search's record does not hold its climbs")
    two = {key: 1.0, "u2/A": 1.0}
    both = lambda v: {key: v[key], "u2/A": v[key] - 0.01}
    record = {**first, "level_v": both(first["level_v"]), "climb_ends": [
        {"rule": "", "level_v": both(first["level_v"]), "residual_v": both({key: 0.02})}]}
    assert search.holds_again(record, two, {key: 0.99, "u2/A": 0.985}, GUARDS, BAND)[0]
    assert search.holds_again(record, two, {key: 0.99, "u2/A": 0.95}, GUARDS, BAND) == (
        None, "another receiver is nearest its margin than in the search")


@pytest.mark.parametrize("left, margins, told", [
    ({"peaks_left_out": [{"receiver": "u1/A", "peaks": 2, "linear_v": 0.84, "why": "cleared by the screen's own limit"}]},
     (1.0, 0.99, 0.982), False),
    ({"peaks_left_out": [{"receiver": "u1/A", "peaks": 2, "linear_v": 0.83, "why": "cleared by the screen's own limit"}]},
     (1.0, 0.99, 0.982), True),
    ({"skipped_starts": [{"start": 1, "level_v": {"u1/A": 0.5460}, "why": "more than the alignment guard below"}]},
     (1.0, 0.70, 0.80), False),
    ({"skipped_starts": [{"start": 1, "level_v": {"u1/A": 0.5430}, "why": "more than the alignment guard below"}]},
     (1.0, 0.70, 0.80), True),
])
def test_a_record_taken_over_twice_is_decided_as_when_taken_over_once(left, margins, told):
    level = {"u1/A": 0.60}
    found = {"level_v": level, "residual_v": {"u1/A": 0.01}, "skipped_starts": [], "peaks_left_out": [], "climb_ends": [
        {"rule": "", "level_v": level, "residual_v": {"u1/A": 0.01}}], **left}
    first, middle, last = (_case(m) for m in margins)
    record = {"receivers_level_v": level, "receivers_v": level, "receiver_max_v": 0.6, "numerics": "REF-B", "standard_b": {
        "tier": "decision", "verdict": "PASS", "guards": GUARDS, "max_level_v": level, "legal_search": found}}

    def again(case, before, result):
        return glitch.decided_again(case, before, result, None, GUARDS, lambda guards: True)
    once, why = again(last, first, record)
    assert bool(once) is told and bool(why) is not told
    between, _ = again(middle, first, record)
    assert between and again(last, middle, between) == (once, why)


def test_distinct_near_offsets_survive_parallel_journal_replay(tmp_path):
    """The search can request distinct sub-femtosecond offsets; do not merge their native witnesses."""
    def height(x):
        return 1.2 if x > 100.0001 else 0.2

    def replay(directory, each):
        _on_a_line(height, lambda *_: 0.0, [(100, True), (100.0002, True)],
                   journal=_journal(directory), each=each)
        journal = _journal(directory)
        levels = sorted(entry["levels_v"]["u/A"] for entry in journal.decks.values()
                        if abs(entry["offsets_s"]["a"] - 100e-12) < 1e-15)
        found = _on_a_line(height, lambda *_: 0.0, [(0, True)], journal=journal)
        return levels, found["verdict"], found["offsets_s"]

    serial = replay(tmp_path / "serial", None)
    reverse = replay(tmp_path / "reverse", lambda calls: [call() for call in reversed(calls)][::-1])
    assert serial == reverse == ([0.2, 1.2], "FAIL", {"a": 100.0002e-12, "b": 0.0})


@pytest.mark.parametrize("old,new,legal_now,expected", [
    (0.70, 1.10, True, "FAIL"),
    (1.10, 1.20, True, "FAIL"),
    (1.000001, 0.999999, True, "NOT_MEASURED"),
    (0.70, 1.10, False, "NOT_MEASURED"),
    (0.70, 0.700001, True, "PASS"),
    (0.70, 0.80, True, "NOT_MEASURED"),
])
def test_current_legal_replay_is_authoritative(tmp_path, old, new, legal_now, expected):
    case = {"net": "v", "state": "low", "receivers": [{"inst": "u", "pin": "A", "margin_v": 1.0}]}
    spans = {"a": (1e-9, 3e-9), "b": (1.9e-9, 2.1e-9)}
    begin = [{"targets": {"a": 0.0, "b": 0.0}, "range": {"a": (-900e-12, 900e-12)}, "always": True}]
    def deck(level, measured_legal):
        def run(offsets, shifts):
            return {"receivers_level_v": {"u/A": level}, "receivers_v": {"u/A": level},
                    "aggressor_crossings_s": {k: 5e-9 + v for k, v in offsets.items()},
                    "passes": [], "measured_legal": measured_legal}
        return run
    # A saved completed valid deck is legal for search purposes; actual deck legality is measured independently.
    legal = lambda r: r.get("measured_legal", True)
    search.decide(case, spans, PERIOD, begin, deck(old, True), {}, legal, GUARDS,
                  journal=_journal(tmp_path, case))
    found = search.decide(case, spans, PERIOD, begin, deck(new, legal_now), {}, legal, GUARDS,
                          journal=_journal(tmp_path, case))
    assert found["verdict"] == expected
    if expected == "FAIL":
        assert found["result"]["measured_legal"] is True
        assert found["level_v"]["u/A"] == new
    if old > 1:
        assert found["violation"]  # historical cross-tier veto must survive a nonreproducing witness.
    if expected == "PASS":
        assert found["level_v"]["u/A"] == new


def test_fresh_legal_violation_precedes_saved_witness(tmp_path):
    case = {"net": "v", "state": "low", "receivers": [{"inst": "u", "pin": "A", "margin_v": 1.0}]}
    spans = {"a": (1e-9, 3e-9), "b": (1.9e-9, 2.1e-9)}
    starts = [{"targets": {"a": x, "b": 0.0}, "range": {"a": (-900e-12, 900e-12)}, "always": True}
              for x in (0.0, 200e-12)]
    def measured(offsets, level):
        return {"receivers_level_v": {"u/A": level}, "receivers_v": {"u/A": level},
                "aggressor_crossings_s": {k: 5e-9 + v for k, v in offsets.items()}, "passes": []}
    _journal(tmp_path, case).add(starts[0]["targets"], {}, measured(starts[0]["targets"], 1.1))
    calls = []
    def run(offsets, shifts):
        calls.append(offsets)
        # The older witness no longer reproduces; the fresh second alignment is legal and above margin.
        return measured(offsets, 1.2 if offsets["a"] else 0.70)
    found = search.decide(case, spans, PERIOD, starts, run, {}, lambda _: True, GUARDS,
                          journal=_journal(tmp_path, case))
    assert found["verdict"] == "FAIL"
    assert found["offsets_s"] == starts[1]["targets"]
    assert found["result"]["receivers_level_v"] == {"u/A": 1.2}
    assert calls == [starts[1]["targets"]]

def test_charged_sweep_with_extra_deck_probe():
    def weak(k, x):
        return 0.05 - 5e-6 * x * x

    for margin in (1.0, 0.7):
        plain = _charged(weak, 0.02, margin)
        probed = _charged(weak, 0.02, margin, extra=True)
        assert probed["verdict"] == plain["verdict"]
        assert probed["level_v"]["u/A"] == plain["level_v"]["u/A"]
