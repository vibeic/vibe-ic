"""Standard B's linear_worst_window sample is a legal alignment, judged periodically in the clock period.

Arrival windows repeat every clock period, so an alignment is legal when one shift T puts every aggressor's crossing
inside its own window in some cycle: (crossing + T - lo) mod period <= hi - lo for every aggressor. The window sample
places every windowed aggressor inside its window; one whose window lies further from the worst instant than its
response is long is placed at an allowed position (never at the instant), by the nearest equivalent placement."""
import math
import random

import pytest

import glitch_noise as glitch

DT = 1e-12


def _case(nets, margin=1.0):
    return {"net": "v", "state": "low", "endpoint_gaps": {nets[0]: {}}, "aggressors": [{"net": n} for n in nets],
            "holding_ohm": 100, "wire_ohm": 10, "holding_basis": glitch.HOLDING_LABEL,
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "r", "margin_v": margin,
                           "bound_v": None, "state_changing_input": False}]}


def _views(spans, period):
    """spans {net: (lo, hi) or None}: None leaves the net without an arrival window (unbounded)."""
    spef = {"nets": {net: {"driver": {"node": net}} for net in spans}}
    slews = {"_windows": {net: {"rise": span} for net, span in spans.items() if span is not None},
             "_clocks": {"clk": period}, "_propagated": {"clk"}}
    return spef, slews


def _pulse(peak_at, length, height, tail=0.0):
    """A response at the receiver: rises to `height` at `peak_at` samples, falls to `tail` by the end."""
    return [height * min(i / peak_at, max(0.0, 1 - (i - peak_at) / (length - peak_at - 1))) + tail * (i >= peak_at)
            if i else 0.0 for i in range(length)]


def _screen(case, spans, period, responses, lag=None):
    spef, slews = _views(spans, period)
    h = {net: {"d": [0.0] * len(series), "r": series} for net, series in responses.items()}
    return glitch._screen_values(case, spef, slews, h, DT, lag or {net: 0.0 for net in responses}, "d", {})


def _inside(offsets, spans, period):
    """True when one common shift puts every offset inside its window modulo the period (independent of the code)."""
    nets = [n for n in offsets if spans.get(n) is not None]
    for anchor in nets:
        shift = spans[anchor][0] - offsets[anchor]
        if all(n == anchor or (offsets[n] + shift - spans[n][0]) % period <= spans[n][1] - spans[n][0] + 1e-18
               for n in nets):
            return True
    return False


# ------------------------------------------------------------------ the placement
def test_a_window_beyond_the_response_is_placed_inside_it_not_at_the_instant():
    """The PWM4-DFT IP shape (net148 at 9.63-9.80 ns, the others at 2.0-2.9 ns): main put the far aggressor at the
    worst instant (age 0), 37 ps outside its window here; it belongs inside its window, by the shortest placement."""
    period = 100 * DT
    spans = {"a": (20 * DT, 22 * DT), "b": (60 * DT, 62 * DT)}
    case = _case(["a", "b"])
    out = _screen(case, spans, period, {"a": _pulse(2, 10, 0.5), "b": _pulse(3, 10, 0.3, tail=0.01)})
    offsets = out["offsets_win_s"]
    assert _inside(offsets, spans, period)
    # b is one period earlier or later than its response could reach a's peak: the nearer of the two, not 60 ps away
    assert max(offsets.values()) - min(offsets.values()) <= period / 2


def test_a_contributing_aggressor_keeps_its_worst_age_inside_the_window():
    period = 100 * DT
    spans = {"a": (19.5 * DT, 22.5 * DT), "b": (14.5 * DT, 30.5 * DT)}
    case = _case(["a", "b"])
    out = _screen(case, spans, period, {"a": _pulse(2, 40, 0.5), "b": _pulse(6, 40, 0.4)})
    offsets = out["offsets_win_s"]
    assert _inside(offsets, spans, period)
    # both peaks meet: b's edge leads a's by 4 steps, which b's window allows
    assert offsets["a"] - offsets["b"] == pytest.approx(4 * DT)


def test_an_unbounded_aggressor_stays_at_its_peak_and_legality_stays_unknown():
    period = 100 * DT
    spans = {"a": (19.5 * DT, 22.5 * DT), "b": (59.5 * DT, 62.5 * DT), "c": None}
    case = _case(["a", "b", "c"])
    out = _screen(case, spans, period, {"a": _pulse(2, 10, 0.5), "b": _pulse(3, 10, 0.3), "c": _pulse(4, 10, 0.2)})
    offsets = out["offsets_win_s"]
    assert _inside({n: offsets[n] for n in ("a", "b")}, spans, period)
    assert offsets["a"] - offsets["c"] == pytest.approx(2 * DT)  # c at its own peak, with a's
    spef, slews = _views(spans, period)
    legal, mode = glitch._legality(case, spef, slews)
    assert legal({"aggressor_crossings_s": {n: 1e-9 + o for n, o in offsets.items()}}) is None
    assert mode == "arrival windows incomplete: legality unknown"


# ------------------------------------------------------------------ the legality test
def test_a_pair_legal_across_the_period_boundary_is_legal():
    """a switches late in one cycle, b early in the next: one shift puts both inside their windows."""
    period = 40e-9
    spans = {"a": (38e-9, 39.5e-9), "b": (0.5e-9, 1.5e-9)}
    case = _case(["a", "b"])
    spef, slews = _views(spans, period)
    legal, mode = glitch._legality(case, spef, slews)
    assert "periodic" in mode
    assert legal({"aggressor_crossings_s": {"a": 39e-9, "b": 41e-9}}) is True
    assert legal({"aggressor_crossings_s": {"a": 7e-9, "b": 9e-9}}) is True  # the same placement, shifted
    assert legal({"aggressor_crossings_s": {"a": 39e-9, "b": 39e-9 - 0.5 * period}}) is False
    assert legal({"aggressor_crossings_s": {"a": 39e-9, "b": 43e-9}}) is False  # b 2 ns past its window
    assert legal({"aggressor_crossings_s": {"a": 39e-9}}) is False  # a missing crossing


def test_the_periodic_test_equals_a_search_over_every_common_shift_and_no_more():
    period = 10e-9
    spans = {"a": (1e-9, 2e-9), "b": (3e-9, 4e-9), "c": (5e-9, 5.5e-9)}
    case = _case(["a", "b", "c"])
    spef, slews = _views(spans, period)
    legal, _ = glitch._legality(case, spef, slews)
    assert legal({"aggressor_crossings_s": {"a": 1.5e-9, "b": 3.5e-9, "c": 5.2e-9}}) is True  # main's legal stays legal
    # each pair can be aligned, but no single shift fits all three
    assert legal({"aggressor_crossings_s": {"a": 1.0e-9, "b": 3.9e-9, "c": 4.0e-9}}) is False
    rnd = random.Random(7)
    for _ in range(2000):
        crossings = {n: rnd.uniform(-30e-9, 30e-9) for n in spans}
        shifts = [spans[n][0] - crossings[n] + k * period for n in spans for k in range(-8, 9)]
        brute = any(all((crossings[n] + t - spans[n][0]) % period <= spans[n][1] - spans[n][0] for n in spans)
                    for t in shifts)
        assert legal({"aggressor_crossings_s": crossings}) is brute


# ------------------------------------------------------------------ the recorded flag
def _decision(case, spans, period, screen, level=0.5):
    """Main's route then the decision tier; every deck's crossings are a common instant plus its offsets."""
    spef, slews = _views(spans, period)

    def deck(offsets, shifts=None):
        return {"receiver_max_v": level, "receivers_v": {"u_r/A": level}, "receivers_level_v": {"u_r/A": level},
                "shifts": {}, "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}],
                "aggressor_crossings_s": {n: 7e-9 + offsets.get(n, 0.0) for n in spans}}
    aligned = deck({})
    unresolved = glitch.window_resolve(case, aligned, deck, spef, slews, waveforms=lambda _: {})
    assert unresolved.get("reason") == "distributed_window_unresolved"
    guards = {"authority": "TEST ONLY", "g_screen": 0.25, "g_align_v": 0.05, "declaration": "test"}
    return glitch.standard_b_decision(case, aligned, unresolved, deck, spef, slews, screen, guards)["standard_b"]


@pytest.mark.parametrize("seed", range(60))
def test_the_recorded_window_sample_is_legal_whenever_every_window_is_bounded(seed):
    rnd = random.Random(seed)
    period = rnd.choice([60, 200, 1000]) * DT
    nets = ["a", "b", "c", "d"][:rnd.randint(2, 4)]
    spans = {}
    for k, net in enumerate(nets):
        # Some windows start past one period (arrivals later than a cycle); one may be a single instant (two cannot
        # both be met in floating point, by any placement), others narrower than the grid step.
        lo = rnd.uniform(0, 1.5 * period)
        spans[net] = (lo, lo + rnd.choice([0.0 if k == 0 else 0.3 * DT, 0.3 * DT, rnd.uniform(1, 0.4 * period / DT) * DT]))
    length = rnd.choice([20, 50, 80])
    responses = {net: [rnd.uniform(-0.05, 0.4) * math.exp(-i / rnd.uniform(3, 20)) * min(1, i / 3)
                       for i in range(length)] for net in nets}
    lag = {net: rnd.uniform(0, 4) * DT for net in nets}
    case = _case(nets)
    screen = _screen(case, spans, period, responses, lag)
    assert _inside(screen["offsets_win_s"], spans, period)
    record = _decision(case, spans, period, screen)
    flags = {s["sample"]: s["legal"] for s in record["samples"]}
    assert flags.get("linear_worst_window", True) is True  # absent only when it repeats an earlier sample
