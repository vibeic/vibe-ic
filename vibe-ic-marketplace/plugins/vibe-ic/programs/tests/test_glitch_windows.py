"""Timing-window-constrained aggressor alignment of the glitch row (glitch_noise.window_*)."""
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch

NS = 1e-9


def _spef(*aggressors):
    nets = {"v": {"driver": {"inst": "u_v", "pin": "Q", "node": "u_v:Q"}}}
    for name in aggressors:
        nets[name] = {"driver": {"inst": f"u_{name}", "pin": "Z", "node": f"u_{name}:Z"}}
    nets["port_agg"] = {"driver": {"node": "rst_n", "cell": None, "pin": None}}
    return {"nets": nets}


def _case(peaks, state="low", margin=1.0):
    return {"net": "v", "state": state,
            "aggressors": [{"net": n} for n in peaks],
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": margin,
                           "bound_v": None, "state_changing_input": False}],
            "linear_bound": {"aggressors": {n: {"u_r:A": v} for n, v in peaks.items()}}}


def _slews(windows, clocks=None):
    return {"_windows": {pin: {"rise": w, "fall": w} for pin, w in windows.items()},
            "_clocks": {"clk": 40 * NS} if clocks is None else clocks}


def test_worst_instant_is_the_largest_in_window_injection_and_others_keep_their_tails():
    case = _case({"a": 0.5, "b": 0.4, "c": 0.3})
    slews = _slews({"u_a/Z": (2 * NS, 3 * NS), "u_b/Z": (2.5 * NS, 4 * NS), "u_c/Z": (10 * NS, 11 * NS)})
    plan, why = glitch.window_alignment(case, _spef("a", "b", "c"), slews)
    assert why is None
    assert plan["instant_s"] == pytest.approx(2.5 * NS) and plan["in_window"] == ["a", "b"]
    assert plan["score"] == pytest.approx(0.9)
    offsets = plan["offsets_s"]
    assert offsets["a"] == 0.0 and offsets["b"] == 0.0
    # c last switched in the previous cycle at its latest arrival: 11 ns - 40 ns, before 2.5 ns
    assert offsets["c"] == pytest.approx((11 - 40 - 2.5) * NS)


def test_window_that_wraps_the_period_and_missing_windows_switch_at_the_instant():
    case = _case({"a": 0.5, "b": 0.6, "port_agg": 0.1})
    slews = _slews({"u_a/Z": (38 * NS, 41 * NS), "u_b/Z": (0.5 * NS, 1.5 * NS)})  # no window for rst_n
    plan, _ = glitch.window_alignment(case, _spef("a", "b"), slews)
    # a's window 38..41 ns recurs as -2..1 ns: it contains b's earliest arrival 0.5 ns
    assert plan["instant_s"] == pytest.approx(0.5 * NS)
    assert plan["in_window"] == ["a", "b"] and plan["unbounded"] == ["port_agg"]
    assert plan["offsets_s"]["port_agg"] == 0.0
    assert plan["score"] == pytest.approx(1.2)


def test_input_port_aggressor_uses_the_port_window_and_the_falling_edge_for_a_high_victim():
    case = _case({"a": 0.5, "port_agg": 0.7}, state="high")
    slews = {"_windows": {"u_a/Z": {"rise": (8 * NS, 9 * NS), "fall": (1 * NS, 2 * NS)},
                          "rst_n": {"rise": (1 * NS, 2 * NS), "fall": (8 * NS, 8 * NS)}},
             "_clocks": {"clk": 40 * NS}}
    plan, _ = glitch.window_alignment(case, _spef("a"), slews)
    assert plan["instant_s"] == pytest.approx(8 * NS) and plan["in_window"] == ["port_agg"]
    assert plan["offsets_s"]["a"] == pytest.approx(-6 * NS)


@pytest.mark.parametrize("slews,peaks,reason", [
    (None, {"a": 1.0}, "no OpenSTA arrival windows"),
    (_slews({"u_a/Z": (1 * NS, 2 * NS)}, {"c1": 10 * NS, "c2": 15 * NS}), {"a": 1.0}, "2 clocks"),
    (_slews({"u_a/Z": (1 * NS, 2 * NS)}, {}), {"a": 1.0}, "0 clocks"),
    (_slews({"u_x/Z": (1 * NS, 2 * NS)}), {"a": 1.0}, "no aggressor has a bounded"),
    (_slews({"u_a/Z": (0.0, 45 * NS)}), {"a": 1.0}, "no aggressor has a bounded"),
])
def test_without_usable_windows_there_is_no_plan(slews, peaks, reason):
    plan, why = glitch.window_alignment(_case(peaks), _spef("a"), slews)
    assert plan is None and reason in why


def test_without_a_linear_peak_for_every_aggressor_there_is_no_plan():
    case = _case({"a": 1.0, "b": 1.0})
    del case["linear_bound"]["aggressors"]["b"]
    plan, why = glitch.window_alignment(case, _spef("a", "b"), _slews({"u_a/Z": (1 * NS, 2 * NS)}))
    assert plan is None and "linear-deck peak" in why


def _aligned(volts):
    return {"receiver_max_v": volts, "receivers_v": {"u_r/A": volts}, "shifts": {"a": -1e-12}}


def test_window_deck_decides_only_an_all_aligned_failure():
    case = _case({"a": 0.5, "b": 0.4})
    slews = _slews({"u_a/Z": (2 * NS, 3 * NS), "u_b/Z": (20 * NS, 21 * NS)})
    calls = []

    def simulate(offsets, shifts):
        calls.append((offsets, shifts))
        return {"receiver_max_v": 0.7, "receivers_v": {"u_r/A": 0.7}}
    passing = _aligned(0.9)
    assert glitch.window_resolve(case, passing, simulate, _spef("a", "b"), slews) is passing and not calls
    result = glitch.window_resolve(case, _aligned(1.3), simulate, _spef("a", "b"), slews)
    assert calls[0][1] == {"a": -1e-12} and calls[0][0]["a"] == 0.0 and calls[0][0]["b"] < 0
    assert result["receivers_v"] == {"u_r/A": 0.7} and result["alignment"]["mode"] == "timing_window"
    assert result["alignment"]["all_aligned"]["receiver_max_v"] == 1.3
    glitch._decide(case, result)
    assert case["verdict"] == "PASS"


def test_all_aligned_failure_stands_without_windows_or_a_complete_window_deck():
    case = _case({"a": 0.5, "b": 0.4})
    failing = _aligned(1.3)
    kept = glitch.window_resolve(case, failing, lambda o, s: pytest.fail("no plan"), _spef("a", "b"), None)
    assert kept["receivers_v"] == failing["receivers_v"] and kept["alignment"]["mode"] == "all_aligned"
    slews = _slews({"u_a/Z": (2 * NS, 3 * NS), "u_b/Z": (20 * NS, 21 * NS)})
    kept = glitch.window_resolve(case, failing, lambda o, s: {"error": "aborted"}, _spef("a", "b"), slews)
    assert kept["receiver_max_v"] == 1.3 and "did not complete: aborted" in kept["alignment"]["reason"]
    glitch._decide(case, kept)
    assert case["verdict"] == "FAIL"
    overlapping = _slews({"u_a/Z": (2 * NS, 3 * NS), "u_b/Z": (2.5 * NS, 21 * NS)})
    kept = glitch.window_resolve(case, failing, lambda o, s: pytest.fail("same as all aligned"),
                                 _spef("a", "b"), overlapping)
    assert kept["receiver_max_v"] == 1.3 and "every aggressor" in kept["alignment"]["reason"]


def test_arrival_window_reads_openSTA_values():
    assert glitch.arrival_window("2.5", "1.5", NS) == pytest.approx((1.5 * NS, 2.5 * NS))
    assert glitch.arrival_window("NA", "1", NS) is None
    assert glitch.arrival_window("-1e+30", "1e+30", NS) is None
    assert glitch.arrival_window("inf", "1", NS) is None


def test_sta_slews_reads_clocks_and_arrival_windows(tmp_path):
    out = ("CLK core_clock_0 40.000000\nARR rst_n 8.000000 8.000000 8.000000 8.000000\n"
           "SLEW u_a/Z 0.1 0.2\nDRV u_a/Z 2 INV\nARR u_a/Z 2.5 3.0 NA NA\n"
           "Found 0 unannotated drivers.\n")
    seen = []

    def run(argv, cwd):
        seen.append(Path(argv[-1]).read_text())
        return SimpleNamespace(returncode=0, stdout=out, stderr="")
    slews = glitch.sta_slews(["a.lib"], "n.v", None, "s.spef", "top", NS, run, tmp_path)
    assert slews["_clocks"] == {"core_clock_0": pytest.approx(40 * NS)}
    assert slews["_windows"]["rst_n"]["rise"] == pytest.approx((8 * NS, 8 * NS))
    assert slews["_windows"]["u_a/Z"]["rise"] == pytest.approx((2.5 * NS, 3 * NS))
    assert slews["_windows"]["u_a/Z"]["fall"] is None
    assert slews["u_a/Z"] == pytest.approx((0.1 * NS, 0.2 * NS))
    tcl = seen[0]
    assert "foreach port [all_inputs] { set v {};" in tcl and "arrival_max_rise" in tcl
    assert re.search(r"^\s+set v \{\}; foreach k", tcl, re.M)  # inside the driver branch, not a braced word
