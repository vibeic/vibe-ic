"""The search of the legal alignments behind standard B's decision tier: a made-up linear victim, no simulator."""
import json
import math

import numpy as np
import pytest

import glitch_legal_search as search
import glitch_noise as glitch

DT, PERIOD = 1e-12, 40e-9
NETS = ["a", "b", "c", "d", "e"]
SPANS = {"a": (3.0e-9, 3.3e-9), "b": (3.2e-9, 3.6e-9), "c": (20e-9, 20.4e-9), "d": (39.7e-9, 39.95e-9),
         "e": (3.1e-9, 3.15e-9)}
GUARDS = {"g_align_margin_fraction": 0.07}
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
            "_propagated": {"clk"}, **more}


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


def _run(margin, circuit=None, legal=None, slews=None, journal=None, samples=()):
    case, slews = _case(margin), slews or _slews()
    spans, why = search.box(case, SPEF, slews)
    assert spans, why
    h = {net: {"r": _response(k)} for k, net in enumerate(NETS)}
    begin = search.starts(case, SPEF, *spans, (h, DT, LAG))
    legal = legal or glitch._legality(case, SPEF, slews)[0]
    return search.decide(case, *spans, begin, circuit or Circuit(), {}, legal, GUARDS, samples, journal)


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


def test_starts_one_step_apart_are_climbed_once_unless_the_later_begins_higher(monkeypatch):
    begin = search.starts(_case(10.0), SPEF, *search.box(_case(10.0), SPEF, _slews())[0],
                          ({net: {"r": _response(k)} for k, net in enumerate(NETS)}, DT, LAG))[:1]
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
        monkeypatch.setattr(search, "starts", lambda *args, twin=twin: [*begin, twin])
        monkeypatch.setattr(search, "START_DECK_SHARE", 1.0)
        results.append(_run(100.0, deck)["climbs"])
    assert results == [1, 2, 2]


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
    total = len((full := Circuit()).decks) or _run(10.0, full)["decks"]
    for broken in (1, total):  # a start deck, then a deck of the last sweep
        found = _run(10.0, Circuit(fail=lambda n, broken=broken: n == broken))
        assert found["verdict"] == "NOT_MEASURED" and "did not complete" in found["why"]


def test_a_crossing_error_is_removed_before_a_deck_counts():
    found = _run(10.0, Circuit(error=20e-12))
    assert found["verdict"] == "PASS" and found["inside_box"] > 0
    lost = _run(10.0, Circuit(error=2e-9))  # never inside: the start alignment was not searched
    assert lost["verdict"] == "NOT_MEASURED" and "outside the arrival windows" in lost["why"]


def test_the_box_holds_every_window_the_decision_counts_as_legal():
    case = _case(1.0)
    wide = {**SPANS, "a": (2.5e-9, 3.1e-9)}
    (spans, period), _ = search.box(case, SPEF, _slews(_measured=_slews(wide), _clock_uncertainty_s=0.25e-9))
    assert period == PERIOD and spans["a"] == pytest.approx((2.25e-9, 3.55e-9))
    assert spans["b"] == pytest.approx((2.95e-9, 3.85e-9))
    for slews in (_slews({**SPANS, "a": None}), _slews(_measured=_slews({**SPANS, "c": None})),
                  _slews({**SPANS, "c": (0.0, PERIOD)}), {}):
        assert search.box(case, SPEF, slews)[0] is None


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


@pytest.mark.parametrize("change", ["net", "margin", "vectors", "numerics", "corner", "offsets", "shifts"])
def test_a_journal_of_other_inputs_is_not_taken(tmp_path, change):
    fresh, again = Circuit(), Circuit()
    first = _run(10.0, fresh, journal=_journal(tmp_path))
    case = _case(10.0)
    path, = tmp_path.iterdir()
    if change == "net":
        case["net"] = "w"
    elif change == "margin":
        case["receivers"][0]["margin_v"] = 9.0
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


GUARD = {**GUARDS, "authority": "test", "g_screen": 0.0, "declaration": "test"}


def _decision(levels, outcome, slews=None):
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
                                        GUARD, search=run)
    glitch._decide(case, result)
    return case, calls


def _outcome(verdict, level, residual=0.0):
    return {"verdict": verdict, "why": "why", "level_v": {"u1/A": level}, "residual_v": {"u1/A": residual},
            "offsets_s": {}, "retried": 0, "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}],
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


def test_the_candidate_numerics_count_the_search_residual_in_their_band():
    two_stage = glitch.TWO_STAGE["gf180mcuD"]
    band = max(2 * two_stage["candidate_error_v"], 0.01)
    for residual, decides in ((0.0, True), (0.02, False)):
        case, _ = _decision(ILLEGAL_HIGH, _outcome("PASS", 0.93 - band - 0.01, residual))
        assert glitch.candidate_standard_b_decides(case, case["simulation"], two_stage, GUARD) is decides


@pytest.mark.parametrize("bounded", [True, False])
def test_settle_searches_with_its_own_decks_and_keeps_their_journal(tmp_path, monkeypatch, bounded):
    spans = SPANS if bounded else {**SPANS, "c": None}
    circuit, numerics_seen = Circuit(), set()
    h = {net: {"r": _response(k)} for k, net in enumerate(NETS)}

    def simulate(case, *args, offsets=None, shifts=None, numerics=None, **kw):
        numerics_seen.add(numerics["tmax"])
        together = {net: 0.0 for net in NETS}
        result = circuit(offsets or together, shifts)
        result["shifts"] = {}
        result["passes"] = [{"attempt": "aligned", "retry": False, "reused_probe": False, "ngspice_seconds": 1.0,
                             "parse_seconds": 0.0, "rows": 1, "columns": 1, "waveform_bytes": 1}]
        return result

    def screen(*args, responses=None, **kw):
        responses.append((h, DT, LAG))
        return {}
    margin = 0.85  # every edge at once is above it, the windows keep them apart
    case = {**_case(margin), "bound_v": 2.0, "margin_v": margin, "endpoint_gaps": {"a": {}},
            "holding_ohm": 100, "holding_basis": glitch.HOLDING_LABEL}
    monkeypatch.setattr(glitch, "declared_guards", lambda: GUARD)
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: ({"U_all_v": {"r": 2.0}}, False))
    monkeypatch.setattr(glitch, "full_network_screen", screen)
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "simulate_case", simulate)
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers: True)

    def run():
        records = glitch.settle([(case, ("key", SPEF, [{"voltage": 5.5}], _slews(spans)))], cell_sources=[],
                                tech_dir=tmp_path, power="VDD", ground="VSS", folder=tmp_path / "work", run=None,
                                seconds=None, workers=3, two_stage=glitch.TWO_STAGE["gf180mcuD"],
                                prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list,
                                legal_journal=tmp_path / "journal")
        result = records[0][1]
        glitch.reduce_simulations([(case, None)], records, None, 3)
        return result
    result = run()
    if not bounded:
        assert case["verdict"] == "NOT_MEASURED" and not (tmp_path / "journal").exists()
        return
    assert case["verdict"] == "PASS" and result["numerics"] == "C2" and numerics_seen == {"50p"}
    assert "C2 candidate band" in case["verdict_basis"]
    assert not list((tmp_path / "work").iterdir())
    done = len(circuit.decks)
    again = run()
    assert again["standard_b"]["max_level_v"] == result["standard_b"]["max_level_v"]
    assert len(circuit.decks) - done <= 5  # the samples and the deciding deck
