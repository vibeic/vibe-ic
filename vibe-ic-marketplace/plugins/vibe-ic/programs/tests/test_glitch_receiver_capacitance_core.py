"""A measured core receiver can prevent a clearance, without moving the Liberty decision samples."""
import pytest

import glitch_noise as glitch
from test_glitch_screen_speed import _setup


@pytest.mark.parametrize("level,clear", [(0.85, False), (0.45, True)])
def test_measured_network_needs_all_alignment_and_keeps_liberty_offsets(tmp_path, monkeypatch, level, clear):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    spef["nets"]["aggr"]["sinks"].append({"cell": "INV", "pin": "A", "inst": "u_load", "node": "aggr:2"})
    assert ("INV", "A") in glitch.switching_receiver_pins(spef, libs)
    record = {"vdd": 1.8, "min_f": 0.5e-15, "liberty_f": 2e-15,
              "excursion_f": {"low": [1e-15] * 20, "high": [0.8e-15] * 20}}
    libs[0]["receiver_capacitance"] = {("INV", "A"): record}
    guards = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15}
    case["aggressors"][0]["measured_ramp_s"] = 3e-11
    seen = []

    def screen(c, *args, **kwargs):
        measured = "_screen_caps" in c
        seen.append(c["aggressors"][0]["ramp_s"])
        if measured:
            assert c["_screen_caps"]["victim", 0] == 1e-15
            assert c["_screen_caps"]["aggr", 0] == 0.5e-15
        return {"U_all_v": {"root": 0.1, "u_rcv:A": level if measured else 0.4},
                "U_win_v": {"root": 0.1, "u_rcv:A": 0.3},
                "offsets_win_s": {"aggr": 5e-9 if measured else 1e-9}}

    monkeypatch.setattr(glitch, "full_network_screen", screen)
    args = case, spef, libs, ports, {}, tmp_path, None, {"_measured": {"Y": (1, 1)}}, {}, guards, 1.0
    result, cleared = glitch.screen_tier(*args)
    assert cleared is clear
    assert seen == [8e-11, 3e-11]
    assert result["offsets_win_s"] == {"aggr": 1e-9}
    record["excursion_f"]["low"] = [-1e-15] * 20
    assert not glitch.screen_tier(*args)[1]
    libs[0]["receiver_capacitance"].clear()
    result, cleared = glitch.screen_tier(*args)
    assert not cleared and result["unmeasured_receivers"]


def test_old_prepared_round_cannot_clear_on_liberty_alone(tmp_path, monkeypatch):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    assert "receiver_capacitance" not in libs[0]
    stock = {"U_all_v": {"root": 0.1, "u_rcv:A": 0.2}, "offsets_all_s": {"aggr": 2e-10}}
    guards = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15}
    assert glitch.screen_clears(case, stock, guards, 1.0)
    monkeypatch.setattr(glitch, "full_network_screen", lambda *args, **kwargs: stock)
    for slews in ({}, {"_measured": {"Y": (1, 1)}}):
        result, cleared = glitch.screen_tier(case, spef, libs, ports, {}, tmp_path, None, slews, {}, guards, 1.0)
        assert not cleared and result["unmeasured_receivers"]
        assert result["offsets_all_s"] == stock["offsets_all_s"]


IO_SCREEN_FAULTS = (None, "other_corner", "other_tech", "other_pad", "victim_pad", "no_io_sta",
                    "no_full_sta", "missing_pin", "missing_table", "bad_cap",
                    "stock_high", "full_high", "stock_root", "full_root")


@pytest.mark.parametrize("fault", IO_SCREEN_FAULTS)
def test_io_screen_needs_the_measured_group_and_both_all_alignment_bounds(tmp_path, monkeypatch, fault):
    _check_io_case(tmp_path, monkeypatch, fault, "ss_125C_4v50", 4.5, 125)


@pytest.mark.parametrize("suffix,voltage,temperature", [
    ("tt_025C_5v00", 5.0, 25), ("ff_n40C_5v50", 5.5, -40), ("ff_125C_5v50", 5.5, 125),
])
@pytest.mark.parametrize("fault", IO_SCREEN_FAULTS)
def test_screen_on_complete_pad_loads(tmp_path, monkeypatch, fault, suffix, voltage, temperature):
    _check_io_case(tmp_path, monkeypatch, fault, suffix, voltage, temperature)


def _io_fixture(tmp_path, fault, suffix, voltage, temperature):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    root = spef["nets"]["victim"]["driver"]["node"]
    case["pad_sink_nets"] = ["aggr"]
    pad = "gf180mcu_fd_io__bi_24t"
    path = tmp_path / ("other" if fault == "other_tech" else "gf180mcuD")
    suffix = f"__{suffix}.lib"
    libs[0].update(path=str(path / ("gf180mcu_fd_sc_mcu7t5v0" + suffix)), voltage=voltage, temperature=temperature)
    libs.append({"path": str(path / ("gf180mcu_fd_io" + suffix)), "voltage": voltage, "temperature": temperature,
                 "cells": {pad: libs[0]["cells"]["INV"]}})
    if fault == "other_corner":
        other = "ff_125C_5v50" if voltage == 4.5 else "ss_125C_4v50"
        libs[1]["path"] = str(path / f"gf180mcu_fd_io__{other}.lib")
    if fault == "victim_pad":
        case["pad_sink_nets"].append(case["net"])
    pin = "OE" if fault == "other_pad" else "A"
    spef["nets"]["aggr"]["sinks"].append({"cell": pad, "pin": pin, "inst": "io", "node": "aggr:2"})
    record = {"vdd": voltage, "min_f": 0.5e-15, "liberty_f": 2e-15,
              "excursion_f": {"low": [1e-15] * 20, "high": [0.8e-15] * 20}}
    io = dict(record)
    if fault == "missing_table":
        del io["excursion_f"]
    if fault == "bad_cap":
        io["min_f"] = -1e-15
    libs[0]["receiver_capacitance"] = {("INV", "A"): record, (pad, pin): io}
    driver = glitch._window_driver_pin("aggr", spef)
    sta = {driver: (1e-10, 1e-10)}
    slews = {**sta, "_io_measured": sta, "_measured": sta}
    if fault == "no_io_sta":
        del slews["_io_measured"]
    if fault == "no_full_sta":
        del slews["_measured"]
    if fault == "missing_pin":
        slews["_io_measured"] = {"other": (1e-10, 1e-10)}

    return case, spef, libs, ports, root, slews


def _check_io_case(tmp_path, monkeypatch, fault, suffix, voltage, temperature):
    case, spef, libs, ports, root, slews = _io_fixture(tmp_path, fault, suffix, voltage, temperature)

    def screen(c, *args, **kwargs):
        mode = "full" if "_screen_caps" in c else "stock"
        level = 0.8 if fault == mode + "_high" else (0.6 if mode == "full" else 0.4)
        return {"io_sink_nets": case["pad_sink_nets"], "stepped": ["padnet"],
                "U_all_v": {root: 1.1 if fault == mode + "_root" else 0.1, "u_rcv:A": level},
                "U_win_v": {root: 0.1, "u_rcv:A": 0.2}, "offsets_win_s": {"aggr": 3e-9}}

    monkeypatch.setattr(glitch, "full_network_screen", screen)
    guards = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15}
    result, cleared = glitch.screen_tier(case, spef, libs, ports, {}, tmp_path, None, slews, {}, guards, 1.0)
    assert cleared is (fault is None)
    assert result["offsets_win_s"] == {"aggr": 3e-9}
    assert glitch.screen_value(result, "u_rcv:A") == (0.6 if cleared else 0.2)


@pytest.mark.parametrize("scenario", [
    "far", "close", "window_only", "root", "error", "missing", "bad", "small", "io", "large_refusal", "large_close"])
def test_measured_split_uses_all_alignments_or_the_original_deck(tmp_path, monkeypatch, scenario):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    count = glitch.MEASURED_SPLIT_COPIES - (scenario == "small")
    for i in range(2, count):
        name = f"aggr{i}"
        spef["nets"][name] = spef["nets"]["aggr"]
        case["aggressors"].append({**case["aggressors"][0], "net": name})
    case["aggressors"][0]["measured_ramp_s"] = 3e-11
    libs[0]["receiver_capacitance"] = {("INV", "A"): {"vdd": 1.8, "min_f": 0.5e-15, "liberty_f": 2e-15,
                                                        "excursion_f": {"low": [1e-15] * 20}}}
    root = spef["nets"]["victim"]["driver"]["node"]
    stock = {"U_all_v": {root: 0.1, "u_rcv:A": 0.4}, "offsets_all_s": {"aggr": 1e-9}}
    if scenario == "io":
        stock["io_sink_nets"] = ["aggr"]
        monkeypatch.setattr(glitch, "_qualified_io_aggressors", lambda *args: True)
    monkeypatch.setattr(glitch, "_liberty_screen", lambda *args: (stock, True))
    calls = []

    def measure(c, *args, split=False):
        calls.append(split)
        assert c["aggressors"][0]["ramp_s"] == 3e-11
        assert c["_screen_caps"]["victim", 0] == 1e-15
        if not split:
            return {**stock, "U_all_v": {root: 0.1, "u_rcv:A": 0.9}}
        if scenario == "error":
            return {"error": "ngspice did not finish"}
        # The low window value must never be a basis for measured clearance.
        values = {root: 0.97 if scenario == "root" else 0.1,
                  "u_rcv:A": {"window_only": 0.9, "close": 0.75,
                              "large_refusal": 0.9, "large_close": 0.75}.get(scenario, 0.4)}
        if scenario == "bad":
            values["u_rcv:A"] = None
        if scenario == "missing":
            del values["u_rcv:A"]
        return {"U_all_v": values, "U_win_v": {root: 0.1, "u_rcv:A": 0.1},
                **({"screen_decks": "one per aggressor"} if scenario.startswith("large_") else {}),
                "offsets_all_s": {"aggr": 5e-9}}

    monkeypatch.setattr(glitch, "full_network_screen", measure)
    result, cleared = glitch.screen_tier(case, spef, libs, ports, {}, tmp_path, None, {"_measured": {"Y": (1, 1)}},
                                         None, {"g_screen": 0, "a_screen_margin_fraction": 0.15}, 1.0)
    assert cleared is (scenario == "far")
    assert calls == ([True] if cleared else
                     [False] if scenario in ("small", "io") else [True, False])
    assert result["offsets_all_s"] == stock["offsets_all_s"]
    assert result["measured_screen"]["U_all_v"]["u_rcv:A"] == (0.4 if cleared else 0.9)


@pytest.mark.parametrize("fault", ["unselected_bin", "missing_rail", "wrong_voltage", "incomplete",
                                   "aggressor_no_curves", "infinite", "empty", "negative_victim"])
def test_new_pad_groups_require_the_whole_load_curve_before_using_a_positive_bin(tmp_path, fault):
    case, spef, libs, _, _, _ = _setup(tmp_path)
    pad = "gf180mcu_fd_io__bi_24t"
    spef["nets"]["aggr"]["sinks"].append({"cell": pad, "pin": "A", "inst": "io", "node": "aggr:2"})

    def load():
        return {"vdd": 5.0, "excursion_f": {"low": [1e-15] * 20, "high": [1e-15] * 20}}

    record, io = load(), load()
    libs[0].update(voltage=5.0, receiver_capacitance={("INV", "A"): record, (pad, "A"): io})
    screen = {"stepped": ["padnet"]}
    assert glitch._complete_io_loads(case, spef, libs, screen)
    table = record["excursion_f"]["high"]
    if fault == "unselected_bin":
        table[-1] = 0.0
    elif fault == "missing_rail":
        del record["excursion_f"]["low"]
    elif fault == "wrong_voltage":
        record["vdd"] = 5.5
    elif fault == "incomplete":
        table.pop()
    elif fault == "aggressor_no_curves":
        del io["excursion_f"]
    elif fault == "infinite":
        table[0] = float("inf")
    elif fault == "empty":
        table.clear()
    else:
        table[1] = -1e-15
    assert not glitch._complete_io_loads(case, spef, libs, screen)


@pytest.mark.parametrize("stage", ["liberty", "measured"])
@pytest.mark.parametrize("problem", ["error", "root", "margin", "missing", "extra", "bad", "negative",
                                     "pad_changed", "stepped_changed", "wrong_root"])
def test_split_io_refusal_retries_original_offsets(tmp_path, monkeypatch, stage, problem):
    _run_split_io(tmp_path, monkeypatch, stage, problem)


@pytest.mark.parametrize("problem", [None, "small", "bad_cap", "no_io_sta", "other_pad", "victim_pad"])
def test_split_io_keeps_both_passes_and_the_pad_scope(tmp_path, monkeypatch, problem):
    _run_split_io(tmp_path, monkeypatch, None, problem)


def _run_split_io(tmp_path, monkeypatch, stage, problem):
    case, spef, libs, ports, root, slews = _io_fixture(tmp_path, problem, "tt_025C_5v00", 5.0, 25.0)
    for i in range(2, glitch.IO_SPLIT_COPIES - (problem == "small")):
        name = f"aggr{i}"
        spef["nets"][name] = {**spef["nets"]["aggr"], "sinks": []}
        case["aggressors"].append({**case["aggressors"][0], "net": name})
    case["aggressors"][0]["measured_ramp_s"] = 3e-11
    watch = [root] + [s["node"] for s in spef["nets"]["victim"]["sinks"]]
    calls = []

    def run(c, *args, split=False):
        model = "measured" if "_screen_caps" in c else "liberty"
        calls.append((model, split))
        levels = dict.fromkeys(watch, 0.1)
        if model == "measured":
            assert c["aggressors"][0]["ramp_s"] == 3e-11
            assert c["_screen_caps"]["aggr", 0] == 0.5e-15
        levels["u_rcv:A"] = (0.6 if model == "measured" else 0.4) if split else 0.8
        result = {"io_sink_nets": ["aggr"], "stepped": ["padnet"], "U_all_v": levels,
                  "U_win_v": dict.fromkeys(watch, 0.1), "offsets_win_s": {"aggr": 1e-9 if split else 3e-9}}
        if split and stage == model:
            if problem == "error":
                result["error"] = "incomplete transient"
            elif problem == "root":
                levels[root] = 0.97
            elif problem == "margin":
                levels["u_rcv:A"] = 0.75
            elif problem == "missing":
                del levels["u_rcv:A"]
            elif problem == "extra":
                levels["unexpected"] = 0.0
            elif problem == "bad":
                levels[root] = float("nan")
            elif problem == "negative":
                levels[root] = -1.0
            elif problem == "pad_changed":
                result["io_sink_nets"] = []
            elif problem == "stepped_changed":
                result["stepped"] = []
            elif problem == "wrong_root":
                result["U_all_v"] = dict(reversed(list(levels.items())))
        return result

    monkeypatch.setattr(glitch, "full_network_screen", run)
    guards = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15}
    screen, cleared = glitch.screen_tier(case, spef, libs, ports, {}, tmp_path, None, slews, {}, guards, 1.0)
    pair = [("liberty", True), ("measured", True)]
    if problem is None:
        assert calls == pair and cleared and screen["io_all_only"] and screen["U_win_v"] is None
        assert glitch.screen_value(screen, "u_rcv:A") == 0.6
        assert screen["split_band"] == screen["measured_screen"]["split_band"] == glitch.SCREEN_SPLIT_BAND
    else:
        prefix = [] if stage is None else pair[:1] if stage == "liberty" else pair
        assert calls == prefix + [("liberty", False)]
        assert not cleared and screen["offsets_win_s"] == {"aggr": 3e-9}


@pytest.mark.parametrize("split_peak,combined_peak,clear,expected_calls", [
    (0.8501, 0.8499, True, [True, False]),   # original defect: near refusal may clear combined
    (0.8499, 0.8501, False, [True, False]),  # near clearance must not bypass combined
    (0.90, 0.91, False, [True, False]),      # no proved reverse bound; even far refusal falls through
    (0.80, 0.79, True, [True]),              # pre-existing widened clearance still qualifies
])
def test_large_measured_split_preserves_original_combined_decision(
        tmp_path, monkeypatch, split_peak, combined_peak, clear, expected_calls):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    case["receivers"][0]["margin_v"] = 1.0
    for i in range(2, glitch.MEASURED_SPLIT_COPIES):
        name = f"aggr{i}"
        spef["nets"][name] = spef["nets"]["aggr"]
        case["aggressors"].append({**case["aggressors"][0], "net": name})
    case["aggressors"][0]["measured_ramp_s"] = 3e-11
    libs[0]["receiver_capacitance"] = {("INV", "A"): {"vdd": 1.8, "min_f": 0.5e-15,
        "liberty_f": 2e-15, "excursion_f": {"low": [1e-15] * 20}}}
    root = spef["nets"]["victim"]["driver"]["node"]
    stock = {"U_all_v": {root: 0.1, "u_rcv:A": 0.4}, "offsets_all_s": {"aggr": 1e-9}}
    monkeypatch.setattr(glitch, "_liberty_screen", lambda *args: (stock, True))
    calls = []

    def measure(c, *args, split=False):
        calls.append(split)
        return {**stock, "U_all_v": {root: 0.1, "u_rcv:A": split_peak if split else combined_peak},
                **({"screen_decks": "one per aggressor"} if split else {})}

    monkeypatch.setattr(glitch, "full_network_screen", measure)
    result, cleared = glitch.screen_tier(case, spef, libs, ports, {}, tmp_path, None,
        {"_measured": {"Y": (1, 1)}}, None, {"g_screen": 0, "a_screen_margin_fraction": 0.15}, 1.0)
    assert cleared is clear
    assert calls == expected_calls
    assert result["offsets_all_s"] == stock["offsets_all_s"]
    assert result["measured_screen"]["U_all_v"]["u_rcv:A"] == (
        split_peak if expected_calls == [True] else combined_peak)


@pytest.mark.parametrize("solver", ["sparse", "klu"])
def test_measured_combined_receives_explicit_backend_without_changing_split(tmp_path, monkeypatch, solver):
    case, spef, libs, ports, _, _ = _setup(tmp_path)
    for i in range(2, glitch.MEASURED_SPLIT_COPIES):
        name = f"aggr{i}"
        spef["nets"][name] = spef["nets"]["aggr"]
        case["aggressors"].append({**case["aggressors"][0], "net": name})
    case["aggressors"][0]["measured_ramp_s"] = 3e-11
    libs[0]["receiver_capacitance"] = {("INV", "A"): {"vdd": 1.8, "min_f": 0.5e-15,
        "liberty_f": 2e-15, "excursion_f": {"low": [1e-15] * 20}}}
    root = spef["nets"]["victim"]["driver"]["node"]
    stock = {"U_all_v": {root: 0.1, "u_rcv:A": 0.4}, "offsets_all_s": {"aggr": 1e-9}}
    options = []
    def liberty(*a, **kw):
        options.append(("liberty", kw.get("large_combined_solver", "sparse")))
        return stock, True
    def measured(*a, split=False, **kw):
        options.append(("split" if split else "combined", kw.get("large_combined_solver", "sparse")))
        return {**stock, "U_all_v": {root: 0.1, "u_rcv:A": 0.90 if split else 0.91}}
    monkeypatch.setattr(glitch, "_liberty_screen", liberty)
    monkeypatch.setattr(glitch, "full_network_screen", measured)
    result, cleared = glitch.screen_tier(case, spef, libs, ports, {}, tmp_path, None,
        {"_measured": {"Y": (1, 1)}}, None, {"g_screen": 0, "a_screen_margin_fraction": 0.15}, 1.0,
        large_combined_solver=solver)
    assert not cleared
    assert options == [("liberty", solver), ("split", "sparse"), ("combined", solver)]
    assert result["offsets_all_s"] == stock["offsets_all_s"]
