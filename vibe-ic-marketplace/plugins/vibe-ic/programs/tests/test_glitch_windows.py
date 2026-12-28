"""Timing-window-constrained aggressor alignment of the glitch row (glitch_noise.window_*)."""
import itertools
import math
import random
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch

NS = 1e-9
DT = 0.1 * NS
PERIOD = 4 * NS  # 40 grid steps


def _spef(*aggressors):
    nets = {"v": {"driver": {"inst": "u_v", "pin": "Q", "node": "u_v:Q"}}}
    for name in aggressors:
        nets[name] = {"driver": {"inst": f"u_{name}", "pin": "Z", "node": f"u_{name}:Z"}}
    nets["port_agg"] = {"driver": {"node": "rst_n", "cell": None, "pin": None}}
    return {"nets": nets}


def _case(nets, state="low", margin=1.0):
    return {"net": "v", "state": state, "holding_ohm": 1000.0, "holding_basis": glitch.HOLDING_LABEL,
            "aggressors": [{"net": n, "ramp_s": 1e-13} for n in nets],
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": margin,
                           "bound_v": None, "state_changing_input": False}]}


def _slews(windows, clocks=None):
    clocks = {"clk": PERIOD} if clocks is None else clocks
    return {"_windows": {pin: {"rise": w, "fall": w} for pin, w in windows.items()},
            "_clocks": clocks, "_propagated": set(clocks)}


def _pulse(peak, at, width=3):
    """A response on the grid: rises to `peak` `at` steps after the edge, gone `width` later."""
    n = int(round(PERIOD / DT)) + 1
    return [peak * max(0.0, 1 - abs(i - at) / width) for i in range(n)]


def _waves(pulses):
    return {"dt": DT, "h": {net: {"u_v:Q": [0.0] * len(p), "u_r:A": p} for net, p in pulses.items()}}


def _lag():
    return 1e-13 * math.log(2)


def test_disjoint_windows_bound_below_the_aligned_sum():
    case = _case(["a", "b"])
    waves = _waves({"a": _pulse(0.6, 5), "b": _pulse(0.6, 5)})
    slews = _slews({"u_a/Z": (0.0, 0.2 * NS), "u_b/Z": (2.0 * NS, 2.2 * NS)})
    plan, why = glitch.window_bound(case, _spef("a", "b"), slews, waves, reach=5.0)
    assert why is None
    assert plan["receivers_bound_v"]["u_r/A"] == pytest.approx(glitch.LINEAR_ALLOWANCE * 0.6, rel=1e-6)
    overlapping = _slews({"u_a/Z": (0.0, 0.2 * NS), "u_b/Z": (0.1 * NS, 0.3 * NS)})
    plan, _ = glitch.window_bound(case, _spef("a", "b"), overlapping, waves, reach=5.0)
    assert plan["receivers_bound_v"]["u_r/A"] == pytest.approx(glitch.LINEAR_ALLOWANCE * 1.2, rel=1e-6)
    assert plan["at_own_peak"] == 2


def test_staggered_tails_are_bounded_not_dropped():
    # b's window ends 1 ns before a's starts: a's peak meets b's long tail (b peaks at age 2, tail 0.3 to age 15)
    tail = [0.0, 0.5, 0.8, 0.5] + [0.3] * 12 + [0.0] * 25
    case = _case(["a", "b"])
    waves = _waves({"a": _pulse(0.6, 2, width=1), "b": tail})
    slews = _slews({"u_a/Z": (2.0 * NS, 2.0 * NS), "u_b/Z": (1.0 * NS, 1.0 * NS)})
    plan, _ = glitch.window_bound(case, _spef("a", "b"), slews, waves, reach=5.0)
    assert plan["receivers_bound_v"]["u_r/A"] == pytest.approx(glitch.LINEAR_ALLOWANCE * (0.6 + 0.3), rel=1e-6)
    # the native deck places b one ns earlier than a (its edge's 50 % point), keeping its tail
    assert plan["offsets_s"]["a"] - plan["offsets_s"]["b"] == pytest.approx(1.0 * NS, abs=DT)


def test_window_bound_covers_every_placement_by_brute_force():
    random.seed(7)
    for trial in range(20):
        nets = ["a", "b", "c"]
        pulses = {n: [random.random() * (1 if i < 15 else 0.1) for i in range(41)] for n in nets}
        spans = {}
        for n in nets:
            lo = random.randint(0, 39)
            spans[n] = (lo * DT, (lo + random.randint(0, 8)) * DT)
        case = _case(nets)
        plan, _ = glitch.window_bound(case, _spef(*nets), _slews({f"u_{n}/Z": s for n, s in spans.items()}),
                                      _waves(pulses), reach=50.0)
        older = sum(abs(p[-1]) for p in pulses.values())
        n = 40
        worst = 0.0
        starts = {k: [round((s[0] - _lag()) / DT) + j for j in range(round((s[1] - s[0]) / DT) + 1)]
                  for k, s in spans.items()}
        for placement in itertools.product(*(starts[k] for k in nets)):
            for t in range(n):
                worst = max(worst, sum(pulses[k][(t - s) % n] for k, s in zip(nets, placement)))
        assert plan["receivers_bound_v"]["u_r/A"] >= glitch.LINEAR_ALLOWANCE * worst + older - 1e-9, trial


def test_input_port_aggressor_uses_the_port_window_and_the_falling_edge_for_a_high_victim():
    case = _case(["a", "port_agg"], state="high")
    slews = {"_windows": {"u_a/Z": {"rise": (0.0, 0.0), "fall": (2.0 * NS, 2.0 * NS)},
                          "rst_n": {"rise": (2.0 * NS, 2.0 * NS), "fall": (0.0, 0.0)}},
             "_clocks": {"clk": PERIOD}, "_propagated": {"clk"}}
    found, _ = glitch._window_spans(case, _spef("a"), slews)
    spans, period = found
    assert spans == {"a": (2.0 * NS, 2.0 * NS), "port_agg": (0.0, 0.0)} and period == PERIOD


@pytest.mark.parametrize("slews,reason", [
    (None, "no OpenSTA arrival windows"),
    (_slews({"u_a/Z": (1 * NS, 2 * NS)}, {"c1": 10 * NS, "c2": 10 * NS}), "2 clocks"),
    (_slews({"u_a/Z": (1 * NS, 2 * NS)}, {}), "0 clocks"),
    (_slews({"u_x/Z": (1 * NS, 2 * NS)}), "no aggressor has a bounded"),
    (_slews({"u_a/Z": (0.0, 45 * NS)}), "no aggressor has a bounded"),
])
def test_without_usable_windows_there_is_no_plan(slews, reason):
    found, why = glitch._window_spans(_case(["a"]), _spef("a"), slews)
    assert found is None and reason in why


def _aligned(volts):
    return {"receiver_max_v": volts, "receivers_v": {"u_r/A": volts}, "receivers_level_v": {"u_r/A": volts}, "shifts": {"a": -1e-12}}


def test_window_deck_decides_only_an_all_aligned_failure_and_carries_the_bound():
    case = _case(["a", "b"])
    slews = _slews({"u_a/Z": (0.0, 0.2 * NS), "u_b/Z": (2.0 * NS, 2.2 * NS)})
    waves = _waves({"a": _pulse(0.6, 5), "b": _pulse(0.6, 5)})
    calls = []

    def simulate(offsets, shifts):
        calls.append((offsets, shifts))
        return {"receiver_max_v": 0.55, "receivers_v": {"u_r/A": 0.55}, "receivers_level_v": {"u_r/A": 0.55}}
    passing = _aligned(0.9)
    assert glitch.window_resolve(case, passing, simulate, _spef("a", "b"), slews,
                                 waveforms=lambda p: waves) is passing and not calls
    timing = {}
    result = glitch.window_resolve(case, _aligned(1.3), simulate, _spef("a", "b"), slews,
                                   waveforms=lambda p: waves, reach=5.0, stage_seconds=timing)
    assert timing["window_offset_choice"] >= 0
    assert timing["window_offset_choice_cpu"] >= 0
    assert calls[0][1] == {"a": -1e-12} and set(calls[0][0]) == {"a", "b"}
    assert result["alignment"]["mode"] == "timing_window"
    assert result["alignment"]["all_aligned"]["receiver_max_v"] == 1.3
    assert result["window_bound_v"]["u_r/A"] == pytest.approx(glitch.LINEAR_ALLOWANCE * 0.6, rel=1e-6)
    glitch._decide(case, result)
    assert case["verdict"] == "PASS" and case["bound_exceeded"] == []
    # a window deck above the window bound while within the margin contradicts it
    contradicted = {**result, "receivers_v": {"u_r/A": 0.8}, "receivers_level_v": {"u_r/A": 0.8}, "receiver_max_v": 0.8}
    glitch._decide(case, contradicted)
    assert case["verdict"] == "PASS" and case["bound_exceeded"] == ["u_r/A"]


def test_all_aligned_failure_stands_without_windows_network_or_a_complete_window_deck():
    case = _case(["a", "b"])
    failing = _aligned(1.3)
    waves = _waves({"a": _pulse(0.6, 5), "b": _pulse(0.6, 5)})
    slews = _slews({"u_a/Z": (0.0, 0.2 * NS), "u_b/Z": (2.0 * NS, 2.2 * NS)})
    kept = glitch.window_resolve(case, failing, lambda o, s: pytest.fail("no plan"), _spef("a", "b"), None,
                                 waveforms=lambda p: waves)
    assert kept["receivers_v"] == failing["receivers_v"] and kept["alignment"]["mode"] == "all_aligned"
    no_network = {**case, "holding_basis": "liberty"}
    kept = glitch.window_resolve(no_network, failing, lambda o, s: pytest.fail("no plan"), _spef("a", "b"), slews,
                                 waveforms=lambda p: waves)
    assert "no linear network" in kept["alignment"]["reason"]
    kept = glitch.window_resolve(case, failing, lambda o, s: pytest.fail("no plan"), _spef("a", "b"), slews,
                                 waveforms=lambda p: {"error": "the window linear deck did not complete"})
    assert "did not complete" in kept["alignment"]["reason"]
    assert kept["alignment"]["window_status"] == "NOT_MEASURED"
    glitch._decide(case, kept)
    assert case["verdict"] == "FAIL"
    kept = glitch.window_resolve(case, failing, lambda o, s: {"error": "aborted"}, _spef("a", "b"), slews,
                                 waveforms=lambda p: waves)
    assert kept["receiver_max_v"] == 1.3 and "did not complete: aborted" in kept["alignment"]["reason"]
    assert kept["alignment"]["window_status"] == "NOT_MEASURED"
    glitch._decide(case, kept)
    assert case["verdict"] == "FAIL"


def test_circular_window_max():
    values = [0, 5, 1, 0, 2, 0]
    assert glitch._circular_window_max(values, 0, 0) == values
    assert glitch._circular_window_max(values, 0, 1) == [0, 5, 5, 1, 2, 2]
    assert glitch._circular_window_max(values, 0, 2)[0] == 2  # indices 4, 5, 0


def test_arrival_window_reads_openSTA_values():
    assert glitch.arrival_window("2.5", "1.5", NS) == pytest.approx((1.5 * NS, 2.5 * NS))
    assert glitch.arrival_window("NA", "1", NS) is None
    assert glitch.arrival_window("-1e+30", "1e+30", NS) is None
    assert glitch.arrival_window("inf", "1", NS) is None


def test_sta_slews_reads_clocks_and_arrival_windows(tmp_path):
    out = ("CLK_COUNT 1\nCLK core_clock_0 40.000000\nARR rst_n 8.000000 8.000000 8.000000 8.000000\n"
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
    assert 'puts "CLK_COUNT $clock_count"' in tcl
    assert "get_property [sta::get_port_pin $port] $k" in tcl
    assert "arrival_domain [sta::get_port_pin $port]" in tcl
    assert "foreach port [all_inputs] { set v {};" in tcl and "arrival_max_rise" in tcl
    assert re.search(r"^\s+set v \{\}; foreach k", tcl, re.M)  # inside the driver branch, not a braced word


def test_linear_waveforms_resample_each_aggressor_response(tmp_path):
    case = {"net": "v", "state": "low", "holding_ohm": 1100.0, "wire_ohm": 100.0,
            "aggressors": [{"net": "a", "ramp_s": 1e-10, "swing_v": 5.0}],
            "sinks": [{"node": "u_r:A"}]}
    spef = {"nets": {"v": {"driver": {"node": "u_v:Q"}, "res": [("u_v:Q", "u_r:A", 100.0)],
                           "caps": [("u_r:A", 1e-15)], "ground_f": 1e-15, "coupling_f": {"a": 1e-15},
                           "pairs": [("u_r:A", "a:1", "a", 1e-15)]}}}

    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        wave = re.search(r"wrdata (\S+) (.*)", deck)
        stop = float(re.search(r"^tran \S+ (\S+)", deck, re.M)[1])
        columns = wave[2].split()
        assert columns == ["v(c0a0_n_u_v_Q)", "v(c0a0_n_u_r_A)", "vibeic_sample"]
        rows = [f"{t:.9g} {0.0} {1e9 * max(0.0, t - 1e-9):.6g} {i}"
                for i, t in enumerate(stop * j / 100 for j in range(101))]
        Path(wave[1]).write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 101\n", stderr="")
    timing = {"deck_generation": 0.0, "waveform_read": 0.0}
    waves = glitch.linear_waveforms(case, spef, tmp_path, run, 4 * NS, timing=timing)
    assert timing["window_linear_ngspice"] >= 0
    assert timing["window_read_interpolate"] >= timing["waveform_read"]
    assert timing["window_read_interpolate_cpu"] >= 0
    dt = waves["dt"]
    series = waves["h"]["a"]["u_r:A"]
    assert len(series) == int(math.ceil(4 * NS / dt)) + 1
    assert series[10] == pytest.approx(1e9 * 10 * dt, rel=1e-3)


def test_stimulus_corners_on_a_femtosecond_grid():
    # PWM4 nom_ss captured_frame[3]: these two corners 0.05 fs apart stopped ngspice (Gear, Trap, KLU)
    text = ("VS128 a 0 PWL(0 0.0 6.616e-09 0.0 6.98106625e-09 4.5)\n"
            "VS133 b 0 PWL(0 0.0 6.9810663e-09 0.0 7.7407188e-09 4.5)\n"
            "VC c 0 PWL(0 0.0 0.5n 0.0 5.2e-10 4.5)\nVA0 x 0 EXP(0.0 5.0 6.00000000012e-09 1e-11 1 1e-11)")
    out = glitch.on_stimulus_grid(text)
    assert "PWL(0 0.0 6.616e-09 0.0 6.981066e-09 4.5)" in out and "PWL(0 0.0 6.981066e-09 0.0 7.740719e-09 4.5)" in out
    assert "PWL(0 0.0 0.5n 0.0 5.2e-10 4.5)" in out and "EXP(0.0 5.0 6e-09 1e-11 1 1e-11)" in out
    corners = [float(v) for v in re.findall(r"PWL\(([^)]*)\)", out)[0].split()[0::2]]
    assert all(abs(c / glitch.STIMULUS_GRID_S - round(c / glitch.STIMULUS_GRID_S)) < 1e-6 for c in corners)


def _clock(name, end, start="6e-09"):
    return f"VS_{name}_CLK {name}_CLK 0 PWL(0 0.0 0.5n 0.0 5.1e-10 1.8 1.5n 1.8 1.51e-09 0.0 {start} 0.0 {end} 1.8)"


def test_clock_ramps_ending_within_a_thousandth_of_the_ramp_become_one_edge():
    # Subservient IC net987 low, nom_tt: two flop clocks start at 6 ns, their OpenSTA ramps are 71.973 and 71.952 ps
    later, earlier = _clock("adrv0", "6.071973e-09"), _clock("adrv1", "6.071952e-09")
    other = "VS4 adrv2_A 0 PWL(0 0.0 6e-09 0.0 6.04329e-09 1.8)\nVR_x x 0 PWL(0 0 1n 3.3)\nR1 a b 5"
    for text in (f"{later}\n{earlier}\n{other}", f"{earlier}\n{other}\n{later}"):
        out = glitch.merge_close_ramp_ends(text)
        assert out.count("6.071952e-09 1.8)") == 2 and "6.071973e-09" not in out
        assert _clock("adrv0", "6.071952e-09") in out.splitlines() and _clock("adrv1", "6.071952e-09") in out.splitlines()
        assert all(line in out.splitlines() for line in other.splitlines())  # a ramp 43 ps away, a supply ramp, a resistor
        assert glitch.merge_close_ramp_ends(out) == out


def test_clock_ramps_further_apart_than_a_thousandth_stay_byte_for_byte():
    # 100 fs apart on a 72 ps ramp is 0.14 %: separate edges, as are equal ends, other starts and a chain's far end
    for text in (f"{_clock('a', '6.071973e-09')}\n{_clock('b', '6.072073e-09')}",
                 f"{_clock('a', '6.071973e-09')}\n{_clock('b', '6.071973e-09')}",
                 f"{_clock('a', '6.071973e-09')}\n{_clock('b', '6.071952e-09', start='6.0001e-09')}",
                 _clock("a", "6.071973e-09")):
        assert glitch.merge_close_ramp_ends(text) == text
    chain = [_clock(n, e) for n, e in (("a", "6.071952e-09"), ("b", "6.072002e-09"), ("c", "6.072062e-09"))]
    out = glitch.merge_close_ramp_ends("\n".join(chain)).splitlines()
    assert out[1] == _clock("b", "6.071952e-09") and out[2] == chain[2]  # judged against the first end, not stepwise


def test_ramp_end_merge_leaves_missing_damaged_and_degenerate_sources_alone():
    good = _clock("a", "6.071952e-09")
    cases = ["", "R1 a b 5\nC1 a 0 1f",                       # missing: no PWL source, empty deck
             f"{good}\nVS_b_CLK b 0 PWL(0 0.0 6e-09 0.0 6.071973e-09)",  # damaged: odd number of values
             f"{good}\nVS_b_CLK b 0 PWL(0 0.0 6e-09 0.0 soon 1.8)",      # damaged: a corner time that is not a number
             f"{good}\nVS_b_CLK b 0 PWL(0 0.0 6e-09 1.8 6.071973e-09 1.8)",  # flat final segment: no ramp
             f"{good}\nVS_b_CLK b 0 PWL(0 0.0 6.071973e-09 0.0 6.071973e-09 1.8)"]  # zero-width ramp
    for text in cases:
        assert glitch.merge_close_ramp_ends(text) == text


def test_a_clock_the_constraints_do_not_propagate_keeps_the_all_aligned_result():
    slews = _slews({"u_a/Z": (1 * NS, 2 * NS)})
    slews["_propagated"] = set()
    found, why = glitch._window_spans(_case(["a"]), _spef("a"), slews)
    assert found is None and "not propagated" in why
    slews["_propagated"] = None  # no resolved SDC: nothing proves it
    assert glitch._window_spans(_case(["a"]), _spef("a"), slews)[0] is None
    sdc = "create_clock -name core_clock_0 -period 40 [get_ports {clk}]\nset_propagated_clock [get_clocks {core_clock_0}]\n"
    assert glitch.propagated_clocks(sdc, {"core_clock_0": 4e-8}) == {"core_clock_0"}
    assert glitch.propagated_clocks("set_propagated_clock [all_clocks]\n", {"a": 1, "b": 2}) == {"a", "b"}
    assert glitch.propagated_clocks("create_clock -period 40 [get_ports clk]\n", {"clk": 4e-8}) == set()


def _interp(series, u):
    u %= PERIOD
    x = u / DT
    i = int(math.floor(x))
    if i >= len(series) - 1:
        return series[-1]
    return series[i] + (series[i + 1] - series[i]) * (x - i)


def test_native_placement_is_never_short_of_the_worst_exact_window_placement():
    # Sharp responses (rise within about one grid step) and windows off the grid: the placement the
    # native deck simulates must reach at least the worst placement the exact windows allow (a
    # placement clamped into the window after choosing on the padded grid fell up to 4 % short).
    random.seed(11)
    taus = [k * DT / 10 for k in range(int(round(PERIOD / DT)) * 10)]
    for trial in range(12):
        nets = ["a", "b", "c"]
        pulses = {}
        for n in nets:
            amp, rise, fall = random.uniform(0.2, 0.6), random.uniform(0.02, 0.1) * NS, random.uniform(0.15, 0.6) * NS
            pulses[n] = [amp * (math.exp(-i * DT / fall) - math.exp(-i * DT / rise)) for i in range(41)]
        spans = {}
        for n in nets:
            lo = random.uniform(0, 0.6 * NS)
            spans[n] = (lo, lo + random.uniform(0, 0.3 * NS))
        plan, _ = glitch.window_bound(_case(nets), _spef(*nets), _slews({f"u_{n}/Z": s for n, s in spans.items()}),
                                      _waves(pulses), reach=50.0)
        starts = {n: plan["instant_s"] + plan["offsets_s"][n] - _lag() for n in nets}
        placed = max(sum(_interp(pulses[n], t - starts[n]) for n in nets) for t in taus)
        exact = max(sum(max(_interp(pulses[n], t - (lo + (hi - lo) * j / 20 - _lag())) for j in range(21))
                        for n, (lo, hi) in spans.items()) for t in taus)
        assert placed >= exact * (1 - 1e-9), (trial, placed, exact)


def test_input_port_aggressors_are_reported():
    case = _case(["a", "port_agg"])
    slews = _slews({"u_a/Z": (0.2 * NS, 0.4 * NS), "rst_n": (0.8 * NS, 0.8 * NS)})
    plan, _ = glitch.window_bound(case, _spef("a"), slews, _waves({"a": _pulse(0.5, 4), "port_agg": _pulse(0.2, 3)}),
                                  reach=50.0)
    assert plan["port_windows_from_set_input_delay"] == ["port_agg"]


def test_an_exception_in_the_window_plan_keeps_this_case_on_its_all_aligned_result():
    case = _case(["a", "b"])
    slews = _slews({"u_a/Z": (0.0, 0.2 * NS), "u_b/Z": (2.0 * NS, 2.2 * NS)})
    broken = {"dt": DT, "h": {"a": {}}}  # no response for b: window_bound raises
    kept = glitch.window_resolve(case, _aligned(1.3), lambda o, s: pytest.fail("no plan"), _spef("a", "b"), slews,
                                 waveforms=lambda p: broken)
    assert kept["receiver_max_v"] == 1.3 and kept["alignment"]["reason"].startswith("window plan: KeyError")


def _enable_flop():
    """An enable flop as Liberty states it: next_state = (D&DE) | (IQ&!DE), clocked on CLK; plus a
    scan-like pin SX no expression uses."""
    ff = {"kind": "ff", "next_state": "(D&DE) | (IQ&!DE)", "clocked_on": "CLK"}
    pins = {p: {"direction": "input", "capacitance_f": 1e-15, "clock": p == "CLK", "arcs": []}
            for p in ("D", "DE", "CLK", "SX")}
    pins["Q"] = {"direction": "output", "function": "IQ", "arcs": []}
    return {"pins": pins, "state": {"IQ": ff, "IQN": ff, "_names": [["IQ", "IQN"]]}}


def test_a_sequential_pin_counts_only_where_liberty_lets_it_act():
    cell = _enable_flop()
    assert not glitch.sensitised(cell, "D", {"DE": 0, "CLK": 0, "SX": 0})  # D deselected: next_state = IQ
    assert not glitch.sensitised(cell, "D", {"DE": 0, "CLK": 1, "SX": 1})
    assert glitch.sensitised(cell, "D", {"DE": 1, "CLK": 0, "SX": 0})
    # clocked on CLK: with CLK at its active level the master holds, so no data-type pin acts
    assert not glitch.sensitised(cell, "D", {"DE": 1, "CLK": 1, "SX": 0})
    assert not glitch.sensitised(cell, "DE", {"D": 0, "CLK": 1, "SX": 0})
    assert glitch.sensitised(cell, "DE", {"D": 0, "CLK": 0, "SX": 0})  # transparent phase, stored state 1
    falling = _enable_flop()
    falling["state"]["IQ"] = falling["state"]["IQN"] = dict(falling["state"]["IQ"], clocked_on="!CLK")
    assert glitch.sensitised(falling, "D", {"DE": 1, "CLK": 1, "SX": 0})
    assert not glitch.sensitised(falling, "D", {"DE": 1, "CLK": 0, "SX": 0})
    latch = {"pins": {"D": {"direction": "input"}, "G": {"direction": "input"}, "Q": {"direction": "output", "function": "IQ"}},
             "state": {"IQ": {"kind": "latch", "data_in": "D", "enable": "G"}, "_names": [["IQ", "IQN"]]}}
    assert glitch.sensitised(latch, "D", {"G": 1}) and not glitch.sensitised(latch, "D", {"G": 0})
    assert glitch.sensitised(latch, "G", {"D": 1})  # the enable keeps the stored-state rule
    assert glitch.sensitised(cell, "CLK", {"D": 0, "DE": 0, "SX": 0})  # clocked_on names it
    assert not glitch.sensitised(cell, "SX", {"D": 1, "DE": 1, "CLK": 0})  # no expression uses it
    assert glitch.sensitised({"pins": {"A": {"direction": "input"}}, "state": {}}, "A", {})  # combinational
    odd = _enable_flop()
    odd["state"]["IQ"] = dict(odd["state"]["IQ"], next_state="(D&UNKNOWN)")
    assert glitch.sensitised(odd, "D", {"DE": 0, "CLK": 0, "SX": 0})  # cannot evaluate: the curve is kept


def _flop_devices():
    # D drives a static inverter (node d_n); SX drives another (node s_n): both are probed stages.
    devs = [("d_n", "D", "VDD", "p"), ("d_n", "D", "VSS", "n"), ("s_n", "SX", "VDD", "p"), ("s_n", "SX", "VSS", "n")]
    return {"eflop": (["D", "DE", "CLK", "SX", "Q", "VDD", "VSS"], devs)}


def test_a_pin_no_combination_sensitises_has_no_margin_and_says_why(tmp_path):
    libs = [{"voltage": 5.0, "cells": {"eflop": _enable_flop()}, "time_s": 1e-9}]
    run = lambda argv, cwd: pytest.fail("no curve: no deck")  # noqa: E731
    margins, _, detail = glitch.characterize(libs, "c.sp", "m.sp", _flop_devices(), {("eflop", "SX")}, set(),
                                             "VDD", "VSS", tmp_path, run, tmp_path)
    assert margins == {}
    record = detail["pins"]["eflop/SX"]
    assert record["vil"] is None and record["insensitive_vectors"] == 8 and "sensitises" in record["reason"]


def test_negative_control_a_low_threshold_in_a_sensitised_combination_still_sets_the_margin(tmp_path):
    # D with DE=1 is sensitised; its stage switches at 0.2 V: that low margin must stand (and fail a bump).
    libs = [{"voltage": 5.0, "cells": {"eflop": _enable_flop()}, "time_s": 1e-9}]
    decks = []

    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        decks.append(deck)
        for wave, columns in re.findall(r"wrdata (\S+) (.*)", deck):
            n = len(columns.split()) - 1
            rows = []
            for i in range(401):
                x = 5.0 * (400 - i if "dc_down" in wave else i) / 400
                y = 5.0 if x < 0.2 else 0.0  # every probed curve: a sharp switch at 0.2 V
                rows.append(" ".join(f"{v:.6g}" for v in [x, *([y] * n), i]))
            Path(wave).write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 401\n" * 2, stderr="")
    margins, _, detail = glitch.characterize(libs, "c.sp", "m.sp", _flop_devices(), {("eflop", "D")}, set(),
                                             "VDD", "VSS", tmp_path, run, tmp_path)
    assert detail["pins"]["eflop/D"]["insensitive_vectors"] == 6  # DE=0, and CLK=1 (master holding), left out
    assert margins[("eflop", "D", "low")] == pytest.approx(0.1875, abs=0.02)
    assert [len(re.findall(r"^xr\d+ ", deck, re.M)) for deck in decks] == [1, 1]  # only DE=1 with CLK=0 (SX 0/1) was simulated
    case = {"receivers": [{"cell": "eflop", "inst": "u", "pin": "D", "margin_v": margins[("eflop", "D", "low")],
                           "bound_v": None, "state_changing_input": False}]}
    glitch._decide(case, {"receiver_max_v": 0.3, "receivers_v": {"u/D": 0.3}, "receivers_level_v": {"u/D": 0.3}})
    assert case["verdict"] == "FAIL"


def _dc_run(threshold):
    """ngspice standing in for the DC deck: every probed curve switches at `threshold` V."""
    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        for wave, columns in re.findall(r"wrdata (\S+) (.*)", deck):
            n = len(columns.split()) - 1
            down = "dc_down" in wave
            rows = []
            for i in range(401):
                x = 5.0 * (400 - i) / 400 if down else 5.0 * i / 400
                rows.append(" ".join(f"{v:.6g}" for v in [x, *([5.0 if x < threshold else 0.0] * n), i]))
            Path(wave).write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 401\n" * 2, stderr="")
    return run


def _plain_flop():
    cell = _enable_flop()
    del cell["pins"]["SX"]
    return cell


def test_negative_control_the_only_valid_phase_curve_with_a_low_margin_still_fails(tmp_path):
    devices = {"eflop": (["D", "DE", "CLK", "Q", "VDD", "VSS"], _flop_devices()["eflop"][1][:2])}
    libs = [{"voltage": 5.0, "cells": {"eflop": _plain_flop()}, "time_s": 1e-9}]
    margins, _, detail = glitch.characterize(libs, "c.sp", "m.sp", devices, {("eflop", "D")}, set(),
                                             "VDD", "VSS", tmp_path, _dc_run(0.3), tmp_path)
    assert detail["pins"]["eflop/D"]["insensitive_vectors"] == 3  # only DE=1, CLK=0 is the valid phase
    low = margins[("eflop", "D", "low")]
    assert low == pytest.approx(0.2875, abs=0.02)
    case = {"receivers": [{"cell": "eflop", "inst": "u", "pin": "D", "margin_v": low, "bound_v": None,
                           "state_changing_input": False}]}
    glitch._decide(case, {"receiver_max_v": 0.4, "receivers_v": {"u/D": 0.4}, "receivers_level_v": {"u/D": 0.4}})
    assert case["verdict"] == "FAIL"


def test_curves_that_only_jump_at_the_first_sweep_step_give_no_margin(tmp_path):
    devices = {"eflop": (["D", "DE", "CLK", "Q", "VDD", "VSS"], _flop_devices()["eflop"][1][:2])}
    libs = [{"voltage": 5.0, "cells": {"eflop": _plain_flop()}, "time_s": 1e-9}]
    # every curve flips between the first two sweep points of both sweeps: a storage state, not a threshold
    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        for wave, columns in re.findall(r"wrdata (\S+) (.*)", deck):
            n = len(columns.split()) - 1
            down = "dc_down" in wave
            rows = []
            for i in range(401):
                x = 5.0 * (400 - i) / 400 if down else 5.0 * i / 400
                y = (5.0 if i == 0 else 0.0) if not down else (0.0 if i == 0 else 5.0)
                rows.append(" ".join(f"{v:.6g}" for v in [x, *([y] * n), i]))
            Path(wave).write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 401\n" * 2, stderr="")
    margins, _, detail = glitch.characterize(libs, "c.sp", "m.sp", devices, {("eflop", "D")}, set(),
                                             "VDD", "VSS", tmp_path, run, tmp_path)
    record = detail["pins"]["eflop/D"]
    assert ("eflop", "D", "low") not in margins and record["vil"] is None
    assert record["first_step_jumps"] == 2 and "first sweep step" in record["reason"]
    assert glitch.first_step_jump([0, 0.0125, 0.025], [5, 0, 0]) and not glitch.first_step_jump([0, 0.0125, 0.025], [5, 5, 5])


@pytest.mark.parametrize("failure", ["returncode", "truncated", None])
def test_one_failed_combination_deck_fails_its_cell_only(tmp_path, monkeypatch, failure):
    """The decks of all cells share `workers` slots; one bad deck of a cell leaves that cell without a margin."""
    views = tmp_path / "cells.sp"
    views.write_text("")
    monkeypatch.setattr(glitch, "spice_views", lambda *a: (str(views), "m.sp", {}))
    ports, devs = ["D", "DE", "CLK", "Q", "VDD", "VSS"], _flop_devices()["eflop"][1][:2]
    monkeypatch.setattr(glitch, "cell_devices", lambda *a: {"bad": (ports, devs), "good": (ports, devs)})
    # both storage phases are kept without a sequential group: 4 combinations per cell
    cell = {**_plain_flop(), "state": {}}
    libs = [{"voltage": 5.0, "cells": {"bad": cell, "good": cell}, "time_s": 1e-9}]
    lock, running, peak = threading.Lock(), [], []

    def run(argv, cwd):
        with lock:
            running.append(1)
            peak.append(len(running))
        try:
            time.sleep(0.01)
            process = _dc_run(1.0)(argv, cwd)
            if failure and Path(argv[-1]).parent.name == "dc_2" and "bad" in str(argv[-1]).split("/dc/")[-1]:
                if failure == "returncode":
                    process.returncode = 1
                else:
                    wave = Path(argv[-1]).parent / "dc_down.txt"
                    wave.write_text("".join(wave.read_text().splitlines(True)[:-1]))
            return process
        finally:
            with lock:
                running.pop()

    measure = glitch.characterizer(libs, ["c"], "t", "VDD", "VSS", tmp_path / "out", run, 3)
    margins, _, detail = measure({("bad", "D"), ("good", "D")}, set())
    assert len(peak) == 8 and 1 < max(peak) <= 3
    assert margins[("good", "D", "low")] == pytest.approx(0.9875, abs=0.02) and detail["pins"]["good/D"]["curves"] == 8
    assert (("bad", "D", "low") in margins) == (failure is None)
    assert list(detail["cell_errors"]) == (["bad"] if failure else [])


# Closed-world guards of sensitised() (independent review probes).
RV_VDD = 5.0


def _rv_run(curve):
    """Stand-in ngspice: curve(ports_of_instance, xs, down) -> ys for each probed column."""
    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        inst = {line.split()[0]: line.split()[1:-1] for line in deck.splitlines() if line.startswith("xr")}
        for wave, columns in re.findall(r"wrdata (\S+) (.*)", deck):
            cols, down = columns.split()[:-1], "dc_down" in wave
            xs = [RV_VDD * (400 - i) / 400 if down else RV_VDD * i / 400 for i in range(401)]
            ys = [curve(inst[re.match(r"v\((xr\d+)", c).group(1)], xs, down) for c in cols]
            Path(wave).write_text("\n".join(" ".join(f"{v:.6g}" for v in [x, *[y[i] for y in ys], i])
                                            for i, x in enumerate(xs)) + "\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 401\n" * 2, stderr="")
    return run


def _rv_step(th):
    return lambda xs: [RV_VDD if x < th else 0.0 for x in xs]


def _rv_flop(outputs=None, ff=None, extra=()):
    ff = ff or {"kind": "ff", "next_state": "(D&DE) | (IQ&!DE)", "clocked_on": "CLK"}
    names = ("D", "DE", "CLK") + tuple(extra)
    pins = {p: {"direction": "input", "capacitance_f": 1e-15, "clock": p == "CLK", "arcs": []} for p in names}
    pins["Q"] = {"direction": "output", "function": "IQ", "arcs": []}
    for o, f in (outputs or {}).items():
        pins[o] = {"direction": "output", "function": f, "arcs": []}
    return {"pins": pins, "state": {"IQ": ff, "IQN": ff, "_names": [["IQ", "IQN"]]}}, list(names) + ["Q", *(outputs or {})]


def _rv_char(cell, ports, curve, pin="D"):
    devices = {"c": (ports + ["VDD", "VSS"], [("d_n", pin, "VDD", "p"), ("d_n", pin, "VSS", "n")])}
    libs = [{"voltage": RV_VDD, "cells": {"c": cell}, "time_s": 1e-9}]
    return glitch.characterize(libs, "c.sp", "m.sp", devices, {("c", pin)}, set(), "VDD", "VSS",
                               Path(curve[1]), _rv_run(curve[0]), Path(curve[1]))


def _rv_fails(margin, bump):
    case = {"receivers": [{"cell": "c", "inst": "u", "pin": "D", "margin_v": margin, "bound_v": None,
                           "state_changing_input": False}]}
    glitch._decide(case, {"receiver_max_v": bump, "receivers_v": {"u/D": bump}, "receivers_level_v": {"u/D": bump}})
    return case["verdict"] == "FAIL"


def test_genuine_threshold_near_zero_is_kept_by_the_down_sweep(tmp_path):
    """A real (non-hysteretic) stage switching at 0.01 RV_VDD in every sensitised combination:
    the up sweep is a 'first-step jump', the down sweep must still give the low margin."""
    cell, ports = _rv_flop()
    margins, _, _ = _rv_char(cell, ports, (lambda p, xs, down: _rv_step(0.01)(xs), tmp_path))
    low = margins.get(("c", "D", "low"))
    assert low is not None and low <= 0.03 and _rv_fails(low, 0.1)


def test_genuine_low_threshold_in_one_combination_still_sets_the_minimum(tmp_path):
    """SX (in no expression) splits D's sensitised combos: SX=0 real 0.01 RV_VDD, SX=1 real 0.7 RV_VDD."""
    cell, ports = _rv_flop(extra=("SX",))
    curve = lambda p, xs, down: _rv_step(0.01 if p[ports.index("SX")] == "0" else 0.7)(xs)  # noqa: E731
    margins, _, _ = _rv_char(cell, ports, (curve, tmp_path))
    low = margins.get(("c", "D", "low"))
    assert low is not None and low <= 0.03


def test_hysteretic_first_step_pick_is_dropped_and_the_other_combination_sets_the_margin(tmp_path):
    """Rule 3: SX=0 curve = OP picks VDD at x=0, 0 from the
    first step on, and the down sweep never moves (no input control); SX=1 real 0.7 RV_VDD."""
    cell, ports = _rv_flop(extra=("SX",))

    def curve(p, xs, down):
        if p[ports.index("SX")] == "vdd":
            return _rv_step(0.7)(xs)
        return [0.0] * len(xs) if down else [RV_VDD] + [0.0] * (len(xs) - 1)
    margins, _, _ = _rv_char(cell, ports, (curve, tmp_path))
    low = margins.get(("c", "D", "low"))
    assert low is not None and low > 0.6


def test_data_pin_also_in_an_output_function_keeps_the_opaque_phase(tmp_path):
    """Liberty states output Y = D & DE combinationally. With CLK=1 (opaque master) a glitch on D
    still reaches Y, so rule 1 ('or an output') sensitises it; the probed stage switches at 0.1 RV_VDD
    in that phase, 0.7 RV_VDD in the transparent one. Correct margin <= 0.1 (a 0.3 RV_VDD bump FAILs)."""
    cell, ports = _rv_flop(outputs={"Y": "D & DE"})
    curve = lambda p, xs, down: _rv_step(0.1 if p[ports.index("CLK")] == "vdd" else 0.7)(xs)  # noqa: E731
    margins, _, _ = _rv_char(cell, ports, (curve, tmp_path))
    low = margins.get(("c", "D", "low"))
    assert low is not None and low <= 0.11 and _rv_fails(low, 0.3)


def test_clocked_on_also_is_not_silently_given_the_single_clock_phase():
    """Master-slave ff (clocked_on C, clocked_on_also B): the code has no phase model for it, so
    closed-world it must keep the curves (sensitised in both C phases)."""
    ff = {"kind": "ff", "next_state": "D", "clocked_on": "C", "clocked_on_also": "B"}
    cell = {"pins": {p: {"direction": "input"} for p in ("D", "C", "B")} | {"Q": {"direction": "output", "function": "IQ"}},
            "state": {"IQ": ff, "IQN": ff, "_names": [["IQ", "IQN"]]}}
    got = {(c, b): glitch.sensitised(cell, "D", {"C": c, "B": b}) for c in (0, 1) for b in (0, 1)}
    assert all(got.values())


def test_another_flops_clock_does_not_close_this_pins_master():
    """Two ff groups: D feeds IQ1 (clocked_on CK1); IQ2 is clocked by CK2. With CK1=0 D's master is
    transparent whatever CK2 is."""
    ff1 = {"kind": "ff", "next_state": "D", "clocked_on": "CK1"}
    ff2 = {"kind": "ff", "next_state": "E", "clocked_on": "CK2"}
    cell = {"pins": {p: {"direction": "input"} for p in ("D", "E", "CK1", "CK2")}
            | {"Q1": {"direction": "output", "function": "IQ1"}, "Q2": {"direction": "output", "function": "IQ2"}},
            "state": {"IQ1": ff1, "IQN1": ff1, "IQ2": ff2, "IQN2": ff2, "_names": [["IQ1", "IQN1"], ["IQ2", "IQN2"]]}}
    got = glitch.sensitised(cell, "D", {"E": 0, "CK1": 0, "CK2": 1})
    assert got


def test_scan_negative_edge_and_clear_forms_keep_their_phases():
    scan = {"kind": "ff", "next_state": "(D&!SCE) | (SCD&SCE)", "clocked_on": "CLK"}
    cell = {"pins": {p: {"direction": "input"} for p in ("D", "SCD", "SCE", "CLK")} | {"Q": {"direction": "output", "function": "IQ"}},
            "state": {"IQ": scan, "IQN": scan, "_names": [["IQ", "IQN"]]}}
    assert glitch.sensitised(cell, "D", {"SCD": 0, "SCE": 0, "CLK": 0})
    assert not glitch.sensitised(cell, "D", {"SCD": 0, "SCE": 1, "CLK": 0})
    assert not glitch.sensitised(cell, "SCE", {"D": 0, "SCD": 0, "CLK": 0})  # D == SCD: SCE cannot change next_state
    assert glitch.sensitised(cell, "SCE", {"D": 0, "SCD": 1, "CLK": 0})
    postfix = dict(scan, clocked_on="CLK'")
    cell2 = dict(cell, state={"IQ": postfix, "IQN": postfix, "_names": [["IQ", "IQN"]]})
    assert glitch.sensitised(cell2, "D", {"SCD": 0, "SCE": 0, "CLK": 1})
    assert not glitch.sensitised(cell2, "D", {"SCD": 0, "SCE": 0, "CLK": 0})
    rst = {"kind": "ff", "next_state": "D", "clocked_on": "CLK", "clear": "!RESET_B"}
    cell3 = {"pins": {p: {"direction": "input"} for p in ("D", "CLK", "RESET_B")} | {"Q": {"direction": "output", "function": "IQ"}},
             "state": {"IQ": rst, "IQN": rst, "_names": [["IQ", "IQN"]]}}
    assert glitch.sensitised(cell3, "RESET_B", {"D": 0, "CLK": 1})  # clear keeps rule 1 in every phase
    assert glitch.sensitised(cell3, "CLK", {"D": 0, "RESET_B": 1})


def _victim(name):
    return {"net": name, "state": "low", "bound_v": 2.0, "margin_v": 1.0, "verdict": "NOT_MEASURED", "reason": "pending",
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A", "margin_v": 1.0, "bound_v": None,
                           "state_changing_input": False}]}


def test_every_pending_victim_is_judged_whatever_the_run_length():
    # many more victims than workers and a budget already spent: none is dropped as not_reached
    victims = [_victim(f"v{i}") for i in range(9)]
    stats = glitch.resolve([(v, None) for v in victims], 0, lambda case, _: {
        "receiver_max_v": 0.2, "receivers_v": {"u_r/A": 0.2}, "receivers_level_v": {"u_r/A": 0.2}}, 2)
    assert stats["not_reached"] == 0 and stats["simulated_decks"] == 9
    assert {v["verdict"] for v in victims} == {"PASS"}


def test_each_victim_has_its_own_budget_not_a_shared_deadline(monkeypatch, tmp_path):
    import time
    now = [0.0]  # each victim takes 1000 s: a deadline shared by the run (60 s) would stop the later ones
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(glitch, "spice_views", lambda *a, **k: ("c.sp", "m.sp", {}))
    monkeypatch.setattr(glitch, "deck_gap", lambda *a, **k: None)
    budgets = []

    def run(argv, cwd):
        budgets.append(int(argv[3]))  # timeout -k 10 <seconds> ngspice ...
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def simulate_case(case, *args, **kwargs):
        process = args[8](["ngspice", "-b", "deck.sp"], tmp_path)  # run
        assert process.returncode == 0, "the victim's decks were stopped before they started"
        now[0] += 1000
        return {"receiver_max_v": 0.2, "receivers_v": {"u_r/A": 0.2}, "receivers_level_v": {"u_r/A": 0.2}}
    monkeypatch.setattr(glitch, "simulate_case", simulate_case)
    victims = [_victim("v1"), _victim("v2"), _victim("v3")]
    stats = glitch.settle([(v, ("corner", {"nets": {}}, [{"voltage": 5.0}], {})) for v in victims], cell_sources=[], tech_dir="t",
                          power="VDD", ground="VSS", folder=tmp_path, run=run, seconds=60, workers=1)
    assert stats["not_reached"] == 0 and len(budgets) == 3 and all(b > 0 for b in budgets)
    assert {v["verdict"] for v in victims} == {"PASS"}


def _coupled_spef():
    # lumped victim: 1 fF to ground, 0.5 fF to each aggressor -> each aggressor's charge-sharing term 0.25 x swing
    spef = _spef("a", "b")
    spef["nets"]["v"].update({"res": [], "caps": [("u_v:Q", 1e-15)],
                              "pairs": [("u_v:Q", "u_a:Z", "a", 0.5e-15), ("u_v:Q", "u_b:Z", "b", 0.5e-15)]})
    return spef


def test_a_stepped_aggressor_is_bounded_by_its_charge_sharing_term_and_a_deck_above_it_still_contradicts():
    # spm-dft max_ff_125C net7: the window deck switched four pad-driven aggressors as ~4 ps steps while the
    # window bound used their OpenSTA edges; one step put a 0.38 V spike on the receivers, 0.745 V against a
    # window bound of 0.674 V, and the row stayed NOT_MEASURED (bound_contradicted).
    case = _case(["a", "b"])
    for agg in case["aggressors"]:
        agg["swing_v"] = 1.0
    spef = _coupled_spef()
    slews = _slews({"u_a/Z": (0.0, 0.2 * NS), "u_b/Z": (2.0 * NS, 2.2 * NS)})
    waves = _waves({"a": _pulse(0.6, 5), "b": _pulse(0.1, 5)})
    plan, _ = glitch.window_bound(case, spef, slews, waves, reach=5.0)
    assert plan["receivers_bound_v"]["u_r/A"] == pytest.approx(glitch.LINEAR_ALLOWANCE * 0.6, rel=1e-6)
    plan, _ = glitch.window_bound(case, spef, slews, waves, reach=5.0, stepped={"b"})
    assert plan["receivers_bound_v"]["u_r/A"] == pytest.approx(glitch.LINEAR_ALLOWANCE * 0.6 + 0.25, rel=1e-6)
    # never below the aggressor's own linear peak
    plan, _ = glitch.window_bound(case, spef, slews, _waves({"a": _pulse(0.6, 5), "b": _pulse(0.4, 5)}),
                                  reach=5.0, stepped={"b"})
    assert plan["receivers_bound_v"]["u_r/A"] == pytest.approx(glitch.LINEAR_ALLOWANCE * 1.0, rel=1e-6)

    def deck(volts):
        return lambda offsets, shifts: {"receiver_max_v": volts, "receivers_v": {"u_r/A": volts},
                                        "receivers_level_v": {"u_r/A": volts}}
    spike = glitch.window_resolve(case, _aligned(1.3), deck(0.8), spef, slews, waveforms=lambda p: waves,
                                  reach=5.0, stepped={"b"})
    glitch._decide(case, spike)
    assert case["verdict"] == "PASS" and case["bound_exceeded"] == []
    # without the stepped set (the old bound), the same deck is counted as a contradiction
    old = glitch.window_resolve(case, _aligned(1.3), deck(0.8), spef, slews, waveforms=lambda p: waves, reach=5.0)
    glitch._decide(case, old)
    assert case["bound_exceeded"] == ["u_r/A"]
    # a deck above the stricter bound is still a contradiction, and the row counts it
    above = glitch.window_resolve(case, _aligned(1.3), deck(0.9), spef, slews, waveforms=lambda p: waves,
                                  reach=5.0, stepped={"b"})
    glitch._decide(case, above)
    assert case["verdict"] == "PASS" and case["bound_exceeded"] == ["u_r/A"]
    corner = {"violations": 0, "judged": 1, "bound_exceeded_list": [case]}
    assert glitch.row_verdict([corner]) == (None, {"bound_contradicted": 1})


def _stepped_setup():
    # (review r1) a: PDK-driven, window 0..0.2 ns, linear peak 0.3. b: stepped (no PDK cell), window 2.0..2.2 ns,
    # linear peak 0.6. The windows are disjoint, so a and b can never peak together.
    case = _case(["a", "b"], margin=0.8)
    for agg in case["aggressors"]:
        agg["swing_v"] = 1.0
    slews = _slews({"u_a/Z": (0.0, 0.2 * NS), "u_b/Z": (2.0 * NS, 2.2 * NS)})
    pulses = {"a": _pulse(0.3, 5), "b": _pulse(0.6, 5)}
    return case, _coupled_spef(), slews, pulses


def _stepped_deck(pulses, step_gain=1.5):
    """A deck whose receiver bump is a's linear response plus b's STEP response (step_gain x its linear
    response), at the ages where the plan's offsets put them."""
    def simulate(offsets, shifts):
        volts = 0.0
        for net, gain in (("a", 1.0), ("b", step_gain)):
            age = int(round((_lag() - offsets[net]) / DT))
            series = pulses[net]
            volts += gain * (series[age] if 0 <= age < len(series) else 0.0)
        return {"receiver_max_v": volts, "receivers_v": {"u_r/A": volts}, "receivers_level_v": {"u_r/A": volts}}
    return simulate


def test_the_stepped_term_does_not_move_the_deciding_deck():
    case, spef, slews, pulses = _stepped_setup()
    waves = _waves(pulses)
    old, _ = glitch.window_bound(case, spef, slews, waves, reach=5.0)
    new, _ = glitch.window_bound(case, spef, slews, waves, reach=5.0, stepped={"b"})
    assert new["receivers_bound_v"]["u_r/A"] >= old["receivers_bound_v"]["u_r/A"]
    assert new["instant_s"] == pytest.approx(old["instant_s"])
    assert new["worst_receiver"] == old["worst_receiver"]
    assert new["offsets_s"] == pytest.approx(old["offsets_s"])


def test_a_case_that_fails_on_main_does_not_pass_with_the_stepped_term():
    case, spef, slews, pulses = _stepped_setup()
    waves = _waves(pulses)
    simulate = _stepped_deck(pulses)
    main = glitch.window_resolve(case, _aligned(1.3), simulate, spef, slews, waveforms=lambda p: waves, reach=5.0)
    glitch._decide(case, main)
    assert case["verdict"] == "FAIL"  # b's step at its peak: 0.9 V > 0.8 V
    head = glitch.window_resolve(case, _aligned(1.3), simulate, spef, slews, waveforms=lambda p: waves,
                                 reach=5.0, stepped={"b"})
    glitch._decide(case, head)
    assert case["verdict"] == "FAIL", (head["receiver_max_v"], head["alignment"]["instant_s"])


def test_trimmed_models_keep_what_the_cells_reach_and_every_parameter(tmp_path):
    tech = tmp_path / "tech"
    (tech / "corners").mkdir(parents=True)
    (tech / "all.lib").write_text(".lib tt\n.param mc=0\n.include \"corners/tt.spice\"\n.endl tt\n"
                                  ".lib ff\n.include \"corners/ff.spice\"\n.endl ff\n")
    (tech / "corners" / "tt.spice").write_text(
        "* tt\n.option scale=1.0u\n.param\n+ nf_vth = 0.4\n"
        ".subckt nfet d g s b l=1 w=1\nmnfet d g s b nfet__model l={l} w={w}\n.ends nfet\n"
        ".model nfet__model.0 nmos vth0={nf_vth}\n+ u0=0.03\n.model nfet__model.1 nmos vth0={nf_vth}\n"
        ".subckt hvfet d g s b\nmhv d g s b hvfet__model\n.ends hvfet\n.model hvfet__model.0 nmos vth0=0.9\n")
    models = tmp_path / "models.sp"
    models.write_text(f"* models\n.lib {tech}/all.lib tt\n.temp 25\n")
    cells = ".subckt inv A Y VDD VSS\nX0 Y A VSS VSS nfet w=0.65 l=0.15\n.ends inv\n"
    out = glitch.trimmed_models(models, cells, tmp_path / "used.sp")
    text = Path(out).read_text()
    assert out == str(tmp_path / "used.sp")
    for kept in (".param mc=0", "+ nf_vth = 0.4", ".option scale=1.0u", ".subckt nfet", "nfet__model.0 nmos",
                 "+ u0=0.03", "nfet__model.1 nmos", ".temp 25"):
        assert kept in text
    assert "hvfet" not in text and "ff.spice" not in text
    # a form it does not expand leaves the model file as it is
    models.write_text(f"* models\n.lib {tech}/all.lib tt extra\n")
    assert glitch.trimmed_models(models, cells, tmp_path / "used2.sp") == models
    models.write_text(f"* models\n.lib {tech}/all.lib ss\n")
    assert glitch.trimmed_models(models, cells, tmp_path / "used3.sp") == models


@pytest.mark.parametrize("damage", [
    "missing", "empty", "bad_number", "nan_value", "nan_time", "infinite_value",
    "short_row", "missing_middle", "duplicate_row", "duplicate_replaces_peak", "out_of_order", "missing_native_count",
    "duplicate_native_count", "missing_start", "truncated_stop", "stale", "other_project", "other_instance",
])
def test_tier2_rejects_incomplete_or_unowned_waveform(tmp_path, monkeypatch, damage):
    receiver = {"inst": "u", "pin": "A", "node": "x", "cell": "BUF", "margin_v": 0.3,
            "bound_v": 1.0, "state_changing_input": None}
    case = {"net": "victim", "state": "low", "aggressors": [{"net": "agg"}], "receivers": [receiver]}
    spef = {"nets": {"victim": {"sinks": [receiver]}}}
    folder = tmp_path / "current_project" / "current_case"
    folder.mkdir(parents=True)
    waveform = folder / "aligned.txt"
    monkeypatch.setattr(glitch, "deck", lambda *args, **kwargs: ("", [glitch._node("x")], ["a"]))
    # Two distinct native samples can have the same printed timestamp.
    samples = ["0 0 0 0", "5e-9 0 0 1", "6e-9 0.01 1.8 2", "8e-9 0.02 1.8 3",
               "8e-9 0.8 1.8 4", "2e-8 0 1.8 5"]

    def run(argv, cwd):
        waveform.write_text("\n".join(samples) + "\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 6\n", stderr="")

    def simulate(execute):
        result = glitch.simulate_case(case, spef, [{"voltage": 1.8}], None, None,
                                      None, None, None, folder, execute, tmp_path, ideal=True)
        glitch._decide(case, result)

    simulate(run)
    assert case["verdict"] == "FAIL" and case["simulation"]["receiver_level_max_v"] == 0.8

    def damaged(argv, cwd):
        saved = samples.copy()
        if damage in {"missing", "stale", "other_project", "other_instance"}:
            return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 6\n", stderr="")
        replacement = {"bad_number": "8e-9 corrupt 1.8 4", "nan_value": "8e-9 nan 1.8 4",
                       "nan_time": "nan 0.8 1.8 4", "infinite_value": "8e-9 inf 1.8 4",
                       "short_row": "8e-9 1.8 4", "duplicate_replaces_peak": saved[3],
                       "out_of_order": "5e-9 0.01 1.8 4"}
        if damage in replacement:
            saved[4] = replacement[damage]
        elif damage == "empty":
            saved.clear()
        elif damage == "missing_middle":
            saved.pop(4)
        elif damage == "duplicate_row":
            saved.insert(3, saved[3])
        elif damage == "missing_start":
            saved[0] = "1e-12 0 0 0"
        elif damage == "truncated_stop":
            saved[-1] = "1.9e-8 0 1.8 5"
        count = {"missing_native_count": "", "duplicate_native_count": "No. of Data Rows : 6\n" * 2}.get(
            damage, "No. of Data Rows : 6\n")
        waveform.write_text("\n".join(saved) + "\n" if saved else "")
        return SimpleNamespace(returncode=0, stdout=count, stderr="")

    if damage != "stale":
        waveform.unlink()
    if damage in {"other_project", "other_instance"}:
        foreign = (tmp_path / "other_project" / "current_case" if damage == "other_project"
                   else folder.parent / "other_case")
        foreign.mkdir(parents=True)
        (foreign / waveform.name).write_text("\n".join(samples).replace("0.8", "0.01") + "\n")
    simulate(damaged)
    assert case["verdict"] == "NOT_MEASURED" and case["reason"] == "deck_incomplete"


@pytest.mark.parametrize("completed, failures, count, reasons", [
    (0, 0, None, {"spot_check_incomplete": 10}),
    (9, 0, None, {"spot_check_incomplete": 1}),
    (10, 0, 0, {}),
    (3, 3, 3, {"spot_check_incomplete": 7}),
])
def test_incomplete_spot_checks_do_not_clear_the_row(
    tmp_path, monkeypatch, completed, failures, count, reasons,
):
    cases = [
        {"net": str(i), "state": "low", "driver": {}, "aggressors": [], "peak_v": 0.2,
         "bound_v": 0.2, "holding_ohm": 100.0, "wire_ohm": 20.0,
         "receivers": [{"inst": "rx", "pin": "A", "bound_v": 0.2}]}
        for i in range(10)
    ]
    spef = {"nets": {c["net"]: {"driver": {"declared_ohm": 80}, "sinks": [{"cell": "INV", "pin": "A"}]}
                     for c in cases}}
    libs = [{"cells": {"INV": {}}}]
    monkeypatch.setattr(glitch, "spice_views", lambda *args: ("cells", "models", {"inv": ["A", "Y"]}))
    monkeypatch.setattr(glitch, "choose_samples", lambda cases, *args: [(case, "bound") for case in cases])
    monkeypatch.setattr(glitch, "simulate_case", lambda case, *args: (
        {"receivers_v": {"rx/A": 0.1}} if int(case["net"]) < completed else {"reason": "deck_incomplete"}
    ))
    report = glitch.correlate(spef, cases, libs, [], tmp_path, "VDD", "VSS", tmp_path, None)
    assert (report["decks"], report["simulated"], report["not_measured"]) == (10, completed, 10 - completed)
    assert glitch.row_verdict([{"violations": failures, "judged": 10}], report) == (count, reasons)


@pytest.mark.parametrize("source, missing", [
    ("", "INV"),
    (".subckt FILL VDD VSS\n.ends\n", "INV"),
    (".subckt INV A Y VDD VSS\n.ends\n", "DIODE"),
    (".subckt INV A Y VDD VSS\n.ends\n.subckt diode VDD VSS\n.ends\n", "DIODE/P"),
    (".subckt INV A Y VDD VSS\n.ends\n.subckt diode p VDD VSS\n.ends\n", "DIODE/P"),
], ids=["empty", "fill_only", "missing_load", "missing_load_pin", "unconnected_lowercase_pin"])
def test_direct_spot_keeps_both_states_when_a_victim_model_is_missing(tmp_path, source, missing):
    spef = _spef("a")
    spef["nets"]["v"] = {"driver": {"declared_ohm": 1000},
                         "sinks": [{"cell": "INV", "pin": "A", "node": "u_r:A"},
                                   {"cell": "DIODE", "pin": "P", "node": "load:P"}]}
    libs = [{"cells": {"INV": {}, "DIODE": {}}, "supplies": {"VDD": 1.8, "VSS": 0},
             "path": "tt.lib", "temperature": 25}]
    cases = [dict(_case(["a"], state), reason="bound", driver={}, peak_v=0.1, bound_v=0.2,
                  margin_v=1.0, wire_ohm=20) for state in ("low", "high")]
    cell = tmp_path / "cell.spice"
    cell.write_text(source)
    report = glitch.correlate(spef, cases, libs, [cell], tmp_path, "VDD", "VSS", tmp_path / "spot", None)
    assert [(r["net"], r["state"]) for r in report["rows"]] == [("v", "low"), ("v", "high")]
    assert all(f"receiver {missing}" in r["error"] for r in report["rows"])
    assert (report["decks"], report["simulated"], report["not_measured"]) == (2, 0, 2)
    assert glitch.row_verdict([{"violations": 0, "judged": 2}], report) == (None, {"spot_check_incomplete": 2})


def _direct_driver_spot(tmp_path, pins):
    spef = _spef("a")
    spef["node_net"] = {"u_v:Q": "v", "u_r:A": "v"}
    spef["nets"]["v"]["driver"]["cell"] = "BUF"
    spef["nets"]["v"]["sinks"] = [{"cell": "INV", "pin": "A", "node": "u_r:A"}]
    buf = {"state": {}, "pins": {"A": {"direction": "input"}, "Q": {"direction": "output", "function": "A"}}}
    libs = [{"cells": {"BUF": buf, "INV": {}}, "supplies": {"VDD": 1.8, "VSS": 0},
             "path": "tt.lib", "temperature": 25}]
    cases = [dict(_case(["a"], state), reason="bound", driver="BUF", peak_v=0.1, bound_v=0.2,
                  margin_v=1.0, wire_ohm=20) for state in ("low", "high")]
    cell = tmp_path / "cell.spice"
    cell.write_text(f".subckt BUF {pins} VDD VSS\n.ends\n.subckt INV A Y VDD VSS\n.ends\n")
    return glitch.correlate(spef, cases, libs, [cell], tmp_path, "VDD", "VSS", tmp_path / "spot", None)


@pytest.mark.parametrize("output", ["", "q"], ids=["missing", "unconnected_lowercase"])
def test_direct_spot_needs_the_held_output_on_the_wire(tmp_path, output):
    report = _direct_driver_spot(tmp_path, f"A {output}")
    assert [(r["net"], r["state"]) for r in report["rows"]] == [("v", "low"), ("v", "high")]
    assert all("victim driver BUF/Q" in r["error"] for r in report["rows"])
    assert (report["decks"], report["simulated"], report["not_measured"]) == (2, 0, 2)
    assert glitch.row_verdict([{"violations": 0, "judged": 2}], report) == (None, {"spot_check_incomplete": 2})


@pytest.mark.parametrize("source_pin", ["", "a"], ids=["missing", "lowercase"])
def test_direct_spot_needs_the_held_driver_input(tmp_path, source_pin):
    report = _direct_driver_spot(tmp_path, f"{source_pin} Q")
    assert [(r["net"], r["state"]) for r in report["rows"]] == [("v", "low"), ("v", "high")]
    assert all("victim driver BUF/A" in r["error"] for r in report["rows"])
    assert (report["decks"], report["simulated"], report["not_measured"]) == (2, 0, 2)
    assert glitch.row_verdict([{"violations": 0, "judged": 2}], report) == (None, {"spot_check_incomplete": 2})


@pytest.mark.parametrize("side", ["", "b"], ids=["missing", "lowercase"])
def test_direct_spot_needs_the_aggressor_side_input(tmp_path, side):
    spef = _spef("a")
    spef["node_net"] = {"u_a:Z": "a", "u_r:A": "v"}
    spef["nets"]["v"] = {"driver": {"declared_ohm": 1000}, "sinks": [{"cell": "INV", "pin": "A"}]}
    spef["nets"]["a"]["driver"]["cell"] = "XOR"
    xor = {"state": {}, "pins": {"A": {"direction": "input"}, "B": {"direction": "input"},
                                  "Z": {"direction": "output", "function": "(A&!B) | (!A&B)"}}}
    libs = [{"cells": {"XOR": xor, "INV": {}}, "supplies": {"VDD": 1.8, "VSS": 0},
             "path": "tt.lib", "temperature": 25}]
    cases = [dict(_case(["a"], state), reason="bound", driver={}, peak_v=0.1, bound_v=0.2,
                  margin_v=1.0, wire_ohm=20) for state in ("low", "high")]
    cell = tmp_path / "cell.spice"
    cell.write_text(f".subckt XOR A {side} Z VDD VSS\n.ends\n.subckt INV A Y VDD VSS\n.ends\n")
    report = glitch.correlate(spef, cases, libs, [cell], tmp_path, "VDD", "VSS", tmp_path / "spot", None)
    assert [(r["net"], r["state"]) for r in report["rows"]] == [("v", "low"), ("v", "high")]
    assert all("aggressor driver XOR/B" in r["error"] for r in report["rows"])
    assert (report["decks"], report["simulated"], report["not_measured"]) == (2, 0, 2)
    assert glitch.row_verdict([{"violations": 0, "judged": 2}], report) == (None, {"spot_check_incomplete": 2})


@pytest.mark.parametrize("source", ["", ".subckt FILL VDD VSS\n.ends\n", ".subckt BUF A Y\n.ends\n"],
                         ids=["empty", "fill_only", "missing_receiver"])
def test_sharded_spot_keeps_the_required_victim_when_its_receiver_is_missing(tmp_path, source):
    from glitch_shards import GlitchShards

    spef = _spef("a")
    spef["nets"]["v"] = {"driver": {"declared_ohm": 1000}, "sinks": [{"cell": "INV"}]}
    spef["nets"]["w"] = {"driver": {"declared_ohm": 500}, "sinks": [{"cell": "BUF"}]}
    libs = [{"cells": {"INV": {}, "BUF": {}}, "supplies": {"VDD": 1.8, "VSS": 0},
             "path": "tt.lib", "temperature": 25}]
    worst = dict(_case(["a"]), reason="bound", driver={}, peak_v=0.1, bound_v=0.2, margin_v=1.0, wire_ohm=20)
    other = dict(worst, net="w", bound_v=0.1, wire_ohm=10, holding_ohm=500,
                 receivers=[dict(worst["receivers"][0], cell="BUF")])
    cell = tmp_path / "cell.spice"
    cell.write_text(source)
    shards = GlitchShards(tmp_path / "shards")
    shards.save({"spice_available": True, "settings": {"cell_sources": [str(cell)]}})
    cell.rename(tmp_path / "gone")
    sources = shards.spot_sources(shards.load())
    report = glitch.correlate(spef, [worst, other], libs, sources, tmp_path, "VDD", "VSS",
                              tmp_path / "spot", None, count=1, sharded=True)
    assert [row["net"] for row in report["rows"]] == ["v"]
    assert "receiver INV" in report["rows"][0]["error"]
    assert (report["decks"], report["simulated"], report["not_measured"]) == (1, 0, 1)
    assert glitch.row_verdict([{"violations": 0, "judged": 2}], report) == (None, {"spot_check_incomplete": 1})


@pytest.mark.parametrize("original, expected", [
    (None, None),
    ("option klu", "option klu\nset num_threads=1\n"),
    ("set num_threads = 12 ; workers\noption klu\n", "set num_threads = 1 ; workers\noption klu\n"),
])
def test_spice_views_preserves_other_startup_settings(tmp_path, monkeypatch, original, expected):
    import path_spice_tool

    startup = tmp_path / ".spiceinit"
    if original is not None:
        startup.write_text(original)
    cells = tmp_path / "cells_folded.spice"
    cells.write_text("")
    monkeypatch.setattr(path_spice_tool, "fold_subckts", lambda *args: {"path": cells})
    monkeypatch.setattr(path_spice_tool, "model_file", lambda *args: {"path": "models.sp"})
    monkeypatch.setattr(glitch, "trimmed_models", lambda *args: "models.sp")
    libs = [{"path": "cells.lib", "supplies": {}, "temperature": 25}]
    for _ in range(2):
        glitch.spice_views(libs, [], tmp_path, "VDD", "VSS", tmp_path)
        assert (startup.read_text() if startup.is_file() else None) == expected


@pytest.mark.parametrize("explicit, expected", [([], 3), (["--workers", "2"], 2)])
def test_glitch_cli_uses_the_container_cpu_grant(tmp_path, monkeypatch, explicit, expected):
    import flow_native_adapters

    class ReachedEngine(Exception):
        pass

    def quota(*, thread_budget):
        assert not explicit and thread_budget is False
        return 3

    def analyze(*args, workers, **kwargs):
        assert workers == expected
        raise ReachedEngine

    monkeypatch.setattr(flow_native_adapters, "container_cpus", quota)
    monkeypatch.setattr(glitch, "read_liberty", lambda path: {"path": path})
    monkeypatch.setattr(glitch, "analyze_corner", analyze)
    with pytest.raises(ReachedEngine):
        glitch.main(["--spef", "input.spef", "--lib", "cells.lib", "--out", str(tmp_path), *explicit])


def test_probe_is_parsed_once_and_its_peak_still_decides(tmp_path, monkeypatch):
    receiver = {"inst": "rx", "pin": "A", "node": "x", "cell": "BUF", "margin_v": 0.3,
                "bound_v": 1.0, "state_changing_input": False}
    case = {"net": "v", "state": "low", "aggressors": [{"net": "a"}], "receivers": [receiver]}
    spef = {"nets": {"v": {"sinks": [receiver]}}}
    monkeypatch.setattr(glitch, "deck", lambda *args, **kwargs: ("", [glitch._node("x")], ["a"]))
    reads = []
    original = Path.open

    def open_wave(path, mode="r", *args, **kwargs):
        if path.suffix == ".txt" and mode == "r":
            reads.append(path)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_wave)

    def run(argv, cwd):
        (tmp_path / "probe.txt").write_text("0 0 0 0\n5e-9 0 0 1\n6e-9 0.8 1.8 2\n2e-8 0 1.8 3\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 4\n", stderr="")

    result = glitch.simulate_case(case, spef, [{"voltage": 1.8}], None, None, None, None,
                                  None, tmp_path, run, tmp_path)
    glitch._decide(case, result)
    assert case["verdict"] == "FAIL"
    assert reads == [tmp_path / "probe.txt"]
    assert [(p["attempt"], p["rows"], p["reused_probe"]) for p in result["passes"]] == [
        ("probe", 4, False), ("aligned", 4, True),
    ]


@pytest.mark.parametrize("damage", [
    "missing", "empty", "bad", "nan", "short", "duplicate", "last", "stale",
    "missing_native_count", "duplicate_native_count", "foreign",
])
@pytest.mark.parametrize("target", ["window_linear.txt", "dc.txt", "dc_down.txt", "hold.txt"])
def test_wrdata_rejects_incomplete_native_output(tmp_path, damage, target):
    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        matches = re.findall(r"wrdata (\S+) (.*)", deck)
        tran = re.search(r"^tran \S+ (\S+)", deck, re.M)
        counts = []
        for destination, columns in matches:
            wave = Path(destination)
            vectors = columns.split()
            indexed = vectors[-1] == "vibeic_sample"
            count = 401 if tran is None else 4
            end = float(tran[1].replace("n", "e-9")) if tran else 5.0
            rows = []
            for i in range(count):
                x = end * i / (count - 1)
                if wave.name == "dc_down.txt":
                    x = end - x
                y = -0.0001 if wave.name == "hold.txt" else (5.0 if x < 0.3 else 0.0)
                values = [x, *([y] * (len(vectors) - int(indexed)))]
                if indexed:
                    values.append(i)
                rows.append(" ".join(map(str, values)))
            marker = f"No. of Data Rows : {count}"
            if wave.name != target or damage != "missing_native_count":
                counts.append(marker)
            if wave.name == target:
                if damage == "duplicate_native_count":
                    counts.append(marker)
                if damage == "stale":
                    assert not wave.exists(), "leftover output was not removed"
                    continue
                if damage == "missing":
                    continue
                if damage == "foreign":
                    foreign = wave.parent / "other-project" / wave.name
                    foreign.parent.mkdir(exist_ok=True)
                    foreign.write_text("".join(row + "\n" for row in rows))
                    continue
                if damage == "empty":
                    rows = []
                elif damage == "bad":
                    rows[1] = "bad row"
                elif damage == "nan":
                    parts = rows[1].split()
                    parts[1] = "NaN"
                    rows[1] = " ".join(parts)
                elif damage == "short":
                    del rows[1]
                elif damage == "duplicate":
                    rows[1] = rows[0]
                elif damage == "last":
                    rows = rows[-1:]
            wave.write_text("".join(row + "\n" for row in rows))
        return SimpleNamespace(returncode=0, stdout="\n".join(counts), stderr="")

    directory = tmp_path
    if damage == "stale":
        stale = directory / ("dc_0" if target.startswith("dc") else "") / target
        stale.parent.mkdir(exist_ok=True)
        stale.write_text("previous attempt\n")
    libs = [{"voltage": 5.0, "cells": {"eflop": _enable_flop()}, "time_s": 1e-9}]
    if target == "window_linear.txt":
        case = {"net": "v", "state": "low", "holding_ohm": 1100.0, "wire_ohm": 0.0,
                "aggressors": [{"net": "a", "ramp_s": 1e-10, "swing_v": 5.0}], "sinks": []}
        spef = {"nets": {"v": {"driver": {"node": "v"}, "res": [], "caps": [("v", 1e-15)],
                               "ground_f": 1e-15, "coupling_f": {"a": 1e-15},
                               "pairs": [("v", "a", "a", 1e-15)]}}}
        assert "error" in glitch.linear_waveforms(case, spef, directory, run, 4 * NS)
    elif target == "hold.txt":
        libs[0]["cells"]["TIEL"] = {"pins": {"Y": {"direction": "output", "function": "0", "arcs": []}}, "state": {}}
        devices = {"tiel": (["Y", "VDD", "VSS"], [])}
        with pytest.raises(RuntimeError):
            glitch.hold_resistance(libs, "c.sp", "m.sp", devices, {("TIEL", "Y", "low")},
                                   "VDD", "VSS", directory, run, directory)
    else:
        with pytest.raises(RuntimeError):
            glitch.characterize(libs, "c.sp", "m.sp", _flop_devices(), {("eflop", "D")}, set(),
                               "VDD", "VSS", directory, run, directory)


@pytest.mark.parametrize("rows,rising,falling", [
    ([(6.591e-9, [0.89869954]), (6.593e-9, [0.90127900])], {"a": 6.593e-9}, {}),
    ([(6.157e-9, [0.91586802]), (6.159e-9, [0.89878510])], {}, {"a": 6.159e-9}),
    ([(6.545e-9, [0.89873744]), (6.547e-9, [0.90134845])], {"a": 6.547e-9}, {}),
    ([(6.54456e-9, [1.8]), (6.54656e-9, [1.8])], {}, {}),
], ids=["inverting", "noninverting", "opposite", "no_crossing"])
def test_direct_spot_aggressor_output_crossing(rows, rising, falling):
    # Adjacent ngspice output samples. The XOR input falls in all three switching cases.
    case = _case(["a"])
    assert glitch._aggressor_crossings(rows, case, [], 1.8, 3e-9, interpolate=False, rising=True) == rising
    assert glitch._aggressor_crossings(rows, case, [], 1.8, 3e-9, interpolate=False, rising=False) == falling
    assert glitch._aggressor_crossings(rows, case, [], 1.8, 3e-9, interpolate=False) == (rising or falling)


@pytest.mark.parametrize("interpolate,fall", [(False, 4.0), (True, 3.0)])
def test_first_crossing_after_repeated_boundary_time(interpolate, fall):
    case = {"aggressors": [{"net": net} for net in ("fall", "rise", "flat")]}
    # wrdata can print the same time twice. Keep the last boundary sample as the left endpoint.
    rows = [(0.0, [0, 0, 2, 1]), (2.0, [0, 2, 2, 1]), (2.0, [0, 2, 0, 1]),
            (4.0, [0, 0, 0, 1]), (4.0, [0, 2, 2, 1]), (6.0, [0, 0, 0, 1])]
    assert glitch._aggressor_crossings(rows, case, ["v"], 2.0, 2.0, interpolate=interpolate) == {
        "fall": fall, "rise": 4.0}
    assert glitch._aggressor_crossings([], case, ["v"], 2.0, 2.0, interpolate=interpolate) == {}


@pytest.mark.parametrize("same_crossing,stops", [(False, True), (True, True), (False, False)])
def test_probe_prefix_only_supplies_shifts(tmp_path, monkeypatch, same_crossing, stops):
    case = {"net": "v", "state": "low", "aggressors": [{"net": "a"}, {"net": "b"}]}
    spef = {"nets": {"v": {"sinks": [{"inst": "u_rx", "pin": "A", "node": "rx"}]}}}
    args = (spef, [{"voltage": 5.0}], None, None, None, None, None)
    aligned_deck = ".option method=gear\n* shifted"

    def make_deck(*args, shifts, **kwargs):
        text = aligned_deck if any(shifts.values()) else ".option method=gear\n* unshifted"
        return text, ["n_rx"], ["a", "b"]

    monkeypatch.setattr(glitch, "deck", make_deck)
    end_rows = [(0.0, 0, 0, 0), (5.0e-9, 0, 0, 0), (6.0e-9, 0.4, 0, 0),
                (6.1e-9, 0.2, 5, 5 if same_crossing else 0), (6.2e-9, 0.15, 5, 5),
                (13e-9, 0.8, 5, 5), (20e-9, 0, 5, 5)]
    names = []

    def run(argv, cwd):
        path = Path(argv[-1])
        names.append(path.name)
        text = path.read_text()
        wave = Path(re.search(r"wrdata (\S+)", text)[1])
        prefix = path.name == "probe_prefix.sp"
        if prefix:
            assert "stop when v(a) gt 2.5 when v(b) gt 2.5 when 6e-09 lt time" in text
        rows = end_rows[:5] if prefix and stops else end_rows
        wave.write_text("".join(" ".join(map(str, (*row, i))) + "\n" for i, row in enumerate(rows)))
        output = f"vibeic_probe_rows {len(rows)}\n" if prefix else ""
        if not prefix or not stops:
            output += f"No. of Data Rows : {len(rows)}\n"
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    numerics = {"tmax": "2p", "options": glitch.REFERENCE_OPTIONS}
    main = glitch.simulate_case(case, *args, tmp_path / "main", run, tmp_path, numerics=numerics)
    names.clear()
    head = glitch.simulate_case(case, *args, tmp_path / "head", run, tmp_path, numerics=numerics,
                                stop_probe=True)
    assert names == ["probe_prefix.sp", "probe.sp" if same_crossing else "aligned.sp"]
    assert head["passes"][-1]["reused_probe"] is same_crossing
    assert main["receiver_max_v"] == head["receiver_max_v"] == 0.8
    assert {key: value for key, value in main.items() if key != "passes"} == {
        key: value for key, value in head.items() if key != "passes"}


# ------------------------------------------- standard B: the window sample is a legal alignment, periodically
# Standard B's linear_worst_window sample is a legal alignment, judged periodically in the clock period.
#
# Arrival windows repeat every clock period, so an alignment is legal when one shift T puts every aggressor's crossing
# inside its own window in some cycle: (crossing + T - lo) mod period <= hi - lo for every aggressor. The window sample
# places every windowed aggressor inside its window; one whose window lies further from the worst instant than its
# response is long is placed at an allowed position (never at the instant), by the nearest legal placement.
WL_DT = 1e-12


def _wl_case(nets, margin=1.0):
    return {"net": "v", "state": "low", "endpoint_gaps": {nets[0]: {}}, "aggressors": [{"net": n} for n in nets],
            "holding_ohm": 100, "wire_ohm": 10, "holding_basis": glitch.HOLDING_LABEL,
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "r", "margin_v": margin,
                           "bound_v": None, "state_changing_input": False}]}


def _wl_views(spans, period):
    """spans {net: (lo, hi) or None}: None leaves the net without an arrival window (unbounded)."""
    spef = {"nets": {net: {"driver": {"node": net}} for net in spans}}
    slews = {"_windows": {net: {"rise": span} for net, span in spans.items() if span is not None},
             "_clocks": {"clk": period}, "_propagated": {"clk"}}
    return spef, slews


def _wl_pulse(peak_at, length, height, tail=0.0):
    """A response at the receiver: rises to `height` at `peak_at` samples, falls to `tail` by the end."""
    return [height * min(i / peak_at, max(0.0, 1 - (i - peak_at) / (length - peak_at - 1))) + tail * (i >= peak_at)
            if i else 0.0 for i in range(length)]


def _wl_screen(case, spans, period, responses, lag=None):
    spef, slews = _wl_views(spans, period)
    h = {net: {"d": [0.0] * len(series), "r": series} for net, series in responses.items()}
    return glitch._screen_values(case, spef, slews, h, WL_DT, lag or {net: 0.0 for net in responses}, "d", {})


def _wl_inside(offsets, spans, period):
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
    period = 100 * WL_DT
    spans = {"a": (20 * WL_DT, 22 * WL_DT), "b": (60 * WL_DT, 62 * WL_DT)}
    case = _wl_case(["a", "b"])
    out = _wl_screen(case, spans, period, {"a": _wl_pulse(2, 10, 0.5), "b": _wl_pulse(3, 10, 0.3, tail=0.01)})
    offsets = out["offsets_win_s"]
    assert _wl_inside(offsets, spans, period)
    # b is one period earlier or later than its response could reach a's peak: the nearer of the two, not 60 ps away
    assert max(offsets.values()) - min(offsets.values()) <= period / 2


def test_a_contributing_aggressor_keeps_its_worst_age_inside_the_window():
    period = 100 * WL_DT
    spans = {"a": (19.5 * WL_DT, 22.5 * WL_DT), "b": (14.5 * WL_DT, 30.5 * WL_DT)}
    case = _wl_case(["a", "b"])
    out = _wl_screen(case, spans, period, {"a": _wl_pulse(2, 40, 0.5), "b": _wl_pulse(6, 40, 0.4)})
    offsets = out["offsets_win_s"]
    assert _wl_inside(offsets, spans, period)
    # both peaks meet: b's edge leads a's by 4 steps, which b's window allows
    assert offsets["a"] - offsets["b"] == pytest.approx(4 * WL_DT)


def test_an_unbounded_aggressor_stays_at_its_peak_and_legality_stays_unknown():
    period = 100 * WL_DT
    spans = {"a": (19.5 * WL_DT, 22.5 * WL_DT), "b": (59.5 * WL_DT, 62.5 * WL_DT), "c": None}
    case = _wl_case(["a", "b", "c"])
    out = _wl_screen(case, spans, period, {"a": _wl_pulse(2, 10, 0.5), "b": _wl_pulse(3, 10, 0.3), "c": _wl_pulse(4, 10, 0.2)})
    offsets = out["offsets_win_s"]
    assert _wl_inside({n: offsets[n] for n in ("a", "b")}, spans, period)
    assert offsets["a"] - offsets["c"] == pytest.approx(2 * WL_DT)  # c at its own peak, with a's
    spef, slews = _wl_views(spans, period)
    legal, mode = glitch._legality(case, spef, slews)
    assert legal({"aggressor_crossings_s": {n: 1e-9 + o for n, o in offsets.items()}}) is None
    assert mode == "arrival windows incomplete: legality unknown"


def test_the_placement_stays_inside_when_the_period_is_not_a_whole_number_of_steps():
    """The grid step does not divide the period (dt = response window / 3000): a placement wrapped on the grid
    instead of the period moved by period - n x dt, up to 0.3 step outside a window. Shapes from the review."""
    rnd = random.Random(5)
    for _ in range(3000):
        period = (rnd.choice([60, 100, 200]) + rnd.choice([0.3, 0.45, -0.3, -0.45])) * WL_DT
        lo_a, lo_b = rnd.uniform(0, period), rnd.uniform(0, period)
        spans = {"a": (lo_a, lo_a), "b": (lo_b, lo_b + (rnd.randint(1, 8) + rnd.random()) * WL_DT)}
        length = rnd.choice([30, 2000])
        peak = rnd.randint(2, 20)
        h = {"a": [max(0.0, 1 - abs(i - peak) / 10) for i in range(length)],
             "b": rnd.choice([[i * 1e-3 for i in range(length)], [max(0.0, 1 - i / length) for i in range(length)]])}
        offsets = glitch._window_offsets(h, spans, period, WL_DT, {"a": 0.0, "b": 0.0})
        assert _wl_inside(offsets, spans, period), (period / WL_DT, spans, offsets)


# ------------------------------------------------------------------ the legality test
def test_a_pair_legal_across_the_period_boundary_is_legal():
    """a switches late in one cycle, b early in the next: one shift puts both inside their windows."""
    period = 40e-9
    spans = {"a": (38e-9, 39.5e-9), "b": (0.5e-9, 1.5e-9)}
    case = _wl_case(["a", "b"])
    spef, slews = _wl_views(spans, period)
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
    case = _wl_case(["a", "b", "c"])
    spef, slews = _wl_views(spans, period)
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


def test_the_distributed_window_route_judges_legality_on_the_period_too():
    """An aligned sample legal only across the period boundary, above the margin, is a FAIL on the aligned sample
    itself; the non-periodic test sent it on to the window-centre sample."""
    period = 40e-9
    spans = {"a": (38e-9, 39.5e-9), "b": (0.5e-9, 1.5e-9)}
    case = _wl_case(["a", "b"], margin=0.4)
    spef, slews = _wl_views(spans, period)

    def deck(offsets, shifts=None):
        crossings = {"a": 39e-9, "b": 41e-9} if not offsets else {n: 7e-9 + offsets.get(n, 0.0) for n in spans}
        return {"receiver_max_v": 0.5, "receivers_v": {"u_r/A": 0.5}, "receivers_level_v": {"u_r/A": 0.5},
                "shifts": {}, "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}],
                "aggressor_crossings_s": crossings}
    result = glitch.window_resolve(case, deck({}), deck, spef, slews, waveforms=lambda _: {})
    assert result["alignment"]["mode"] == "all_aligned"
    assert result["aggressor_crossings_s"] == {"a": 39e-9, "b": 41e-9}


# ------------------------------------------------------------------ the recorded flag
def _wl_decision(case, spans, period, screen, level=0.5):
    """Main's route then the decision tier; every deck's crossings are a common instant plus its offsets."""
    spef, slews = _wl_views(spans, period)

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
    period = (rnd.choice([60, 200, 1000]) + rnd.choice([0.0, 0.3, -0.45])) * WL_DT  # not always whole steps
    nets = ["a", "b", "c", "d"][:rnd.randint(2, 4)]
    spans = {}
    for k, net in enumerate(nets):
        # Some windows start past one period (arrivals later than a cycle); one may be a single instant (two cannot
        # both be met in floating point, by any placement), others narrower than the grid step.
        lo = rnd.uniform(0, 1.5 * period)
        spans[net] = (lo, lo + rnd.choice([0.0 if k == 0 else 0.3 * WL_DT, 0.3 * WL_DT, rnd.uniform(1, 0.4 * period / WL_DT) * WL_DT]))
    length = rnd.choice([20, 50, 80])
    responses = {net: [rnd.uniform(-0.05, 0.4) * math.exp(-i / rnd.uniform(3, 20)) * min(1, i / 3)
                       for i in range(length)] for net in nets}
    lag = {net: rnd.uniform(0, 4) * WL_DT for net in nets}
    case = _wl_case(nets)
    screen = _wl_screen(case, spans, period, responses, lag)
    assert _wl_inside(screen["offsets_win_s"], spans, period)
    record = _wl_decision(case, spans, period, screen)
    flags = {s["sample"]: s["legal"] for s in record["samples"]}
    assert flags.get("linear_worst_window", True) is True  # absent only when it repeats an earlier sample


def test_multiclock_windows_follow_the_aggressors_not_the_clock_count(tmp_path):
    import glitch_legal_search as search

    case, spef = _case(["a", "port_agg"]), _spef("a")
    out = ("CLK_COUNT 2\nCLK other 10\nCLK launch 4\nARR u_a/Z 0 1 0 1\nARR rst_n 2 3 2 3\n"
           "DOMAIN u_a/Z launch\nDOMAIN rst_n launch\n")

    def run(argv, cwd):
        (cwd / "glitch_resolved.sdc").write_text("set_propagated_clock [get_clocks {launch}]\n")
        return SimpleNamespace(returncode=0, stdout=out)

    slews = glitch.sta_slews([], "n.v", "n.sdc", "n.spef", "top", NS, run, tmp_path)
    slews["_clock_uncertainty_s"] = 0
    found, why = search.box(case, spef, slews)
    assert why is None
    spans, period = found
    assert period == PERIOD and spans["port_agg"] == (2 * NS, 3 * NS)
    assert not glitch._windows_admit(spans, period, {"a": 0, "port_agg": 0})

    slews["_clocks"]["other"] = PERIOD
    slews["_propagated"].add("other")
    for source in ("other", None):
        slews["_arrival_clocks"]["rst_n"] = source
        assert search.box(case, spef, slews)[0] is None

    slews["_arrival_clocks"]["rst_n"] = "launch"
    slews["_measured"] = {**slews, "_arrival_clocks": {"rst_n": "other", "u_a/Z": "other"}}
    assert search.box(case, spef, slews)[0] is None


@pytest.mark.parametrize("target,other,domain", [
    ("other_all_clocks", "other_all_clocks 10", "launch"),
    ("launch:aux", "launch:aux 10", "launch"),
    ("launch", "other clock 10", ""),
    ("launch", "other invalid", "launch"),
])
def test_windows_require_exact_propagation_and_complete_clocks(tmp_path, target, other, domain):
    import glitch_legal_search as search

    def run(argv, cwd):
        (cwd / "glitch_resolved.sdc").write_text(f"set_propagated_clock [get_clocks {{{target}}}]\n")
        out = (f"CLK_COUNT 2\nCLK launch 4\nCLK {other}\nARR u_a/Z 0 1 0 1\nARR rst_n 2 3 2 3\n"
               f"DOMAIN u_a/Z launch\nDOMAIN rst_n {domain}\n")
        return SimpleNamespace(returncode=0, stdout=out)

    slews = glitch.sta_slews([], "n.v", "n.sdc", "n.spef", "top", NS, run, tmp_path)
    assert search.box(_case(["a", "port_agg"]), _spef("a"), slews)[0] is None
    if other == "other clock 10":
        assert slews["_clocks"]["other clock"] == 10 * NS


@pytest.mark.parametrize("key", ["_measured", "_io_measured"])
def test_windows_keep_one_time_base_across_capacitance_runs(key):
    import glitch_legal_search as search

    case, spef = _case(["a", "b"]), _spef("a", "b")
    primary = _slews({"u_a/Z": (0, 0), "u_b/Z": (2 * NS, 2 * NS)})
    primary["_clock_uncertainty_s"] = 0
    other = {"u_a/Z": (0, 0), "u_b/Z": (3 * NS, 3 * NS)}
    primary[key] = _slews(other)
    assert search.box(case, spef, primary) == (({"a": (0, 0), "b": (2 * NS, 3 * NS)}, PERIOD), None)
    for clocks in ({"clk": 3 * NS}, {"other": PERIOD}, {"clk": PERIOD, "other": PERIOD}):
        primary[key] = _slews(other, clocks)
        assert search.box(case, spef, primary)[0] is None


@pytest.mark.parametrize("last, verdict", [(0.4, "PASS"), (1.1, "FAIL"), (None, "NOT_MEASURED")])
@pytest.mark.parametrize("equal", [False, True])
def test_decision_shared_launch_retains_each_peak_and_measured_skew(last, verdict, equal):
    case = _wl_case(["a", "b", "c"])
    span = (2e-9, 5e-9)
    spef, slews = _wl_views({"a": span if equal else (1e-9, 5e-9), "b": span if equal else (3e-9, 6e-9),
                             "c": (0, 1e-9)}, 20e-9)
    for net in ("a", "b"):
        spef["nets"][net]["driver"].update(inst="pair", pin=net)
        slews["_windows"]["pair/" + net] = slews["_windows"].pop(net)
    calls = []

    def deck(offsets, shifts=None):
        if offsets.get("a", 0) != offsets.get("b", 0):
            return {"error": "shared driver outputs require one stimulus time", "reason": "no_deck", "passes": []}
        calls.append(offsets)
        level = last if abs(offsets.get("a", 0) - (4e-9 if equal else 4.5e-9)) < 1e-15 else 0.4
        if level is None:
            return {"error": "missing waveform", "passes": []}
        return {"receivers_level_v": {"u_r/A": level}, "receivers_v": {"u_r/A": level}, "shifts": {},
                "passes": [], "aggressor_crossings_s": {
                    n: 7e-9 + offsets.get(n, 0) - (1e-9 if n == "a" else 0) for n in "abc"}}

    aligned = deck({})
    unresolved = glitch._distributed_window(case, aligned, deck, spef, slews)
    result = glitch.standard_b_decision(case, aligned, unresolved, deck, spef, slews,
                                        {"offsets_all_s": {"a": 2e-9, "b": 2e-9 if equal else 4.5e-9, "c": 0}},
                                        {"g_align_v": 0.05})["standard_b"]
    assert result["verdict"] == verdict
    expected = {3000, 3500, 4000, 2000} if equal else {3500, 4000, 3000, 4500}
    assert {round(x["a"] * 1e12) for x in calls[1:]} >= expected
    assert all(x["a"] == x["b"] for x in calls[1:])
    assert [x["offsets_s"] for x in result["samples"]] == calls


@pytest.mark.parametrize("same_ends,threshold", [(False, 2.5), (True, 2.5), (False, 4.9)])
def test_storage_dc_recrossings_need_a_continuous_transfer(tmp_path, same_ends, threshold):
    """Spurious DC state flips near a rail, including a sweep ending back where it started."""
    devices = {"eflop": (["D", "DE", "CLK", "Q", "VDD", "VSS"], _flop_devices()["eflop"][1][:2])}
    libs = [{"voltage": 5.0, "cells": {"eflop": _plain_flop()}, "time_s": 1e-9}]

    def run(argv, cwd):
        deck = Path(argv[-1]).read_text()
        waves = re.findall(r"wrdata (\S+) (.*)", deck)
        for wave, columns in waves:
            rows = []
            if "tran " in deck:
                down = "down" in wave
                for i in range(405):
                    x = 5 * max(0, i - 4) / 400
                    if down:
                        x = 5 - x
                    rows.append([i * 2.5e-9, x, 5 if x < threshold else 0, i])
            else:
                for i in range(401):
                    x = 5 * (400 - i if "down" in wave else i) / 400
                    rows.append([x, 5 if (not same_ends and x < 2.5) or 4.8 <= x < 4.95 else 0, i])
            Path(wave).write_text("".join(" ".join(map(str, row)) + "\n" for row in rows))
        counts = f"No. of Data Rows : {len(rows)}\n" * len(waves)
        return SimpleNamespace(returncode=0, stdout=counts, stderr="")

    margins, _, _ = glitch.characterize(libs, "c.sp", "m.sp", devices, {("eflop", "D")}, set(),
                                        "VDD", "VSS", tmp_path, run, tmp_path, points=400)
    assert margins["eflop", "D", "high"] == pytest.approx(5 - threshold, abs=0.03)
