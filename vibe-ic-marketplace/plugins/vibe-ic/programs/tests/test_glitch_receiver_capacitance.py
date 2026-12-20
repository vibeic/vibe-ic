"""IO-cell receiver capacitance for Step 70's screen: measured, minimum taken, and the pad exclusion kept wherever it is
not measured."""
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
    assert len(calls) == 4 and found["vectors"] == 2  # a fast and a quasi-static ramp, OE in both states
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
    assert found["vectors"] == 1 and len(calls) == 2
    assert all(re.search(r"^X1 p 0 x_Y vdd 0 PADIN$", text, re.M) for text in calls)  # OE = 0: PAD output off


def test_a_pin_that_draws_dc_current_or_an_incomplete_deck_is_not_characterized(tmp_path):
    run, _ = _fake_ngspice(lambda k, v: 10e-15, leak=1e-4)
    assert _measure(tmp_path / "leak", run) == {}
    assert _measure(tmp_path / "failed", lambda argv, cwd: None) == {}


def test_only_a_characterized_pad_pin_leaves_the_screen_and_the_network_takes_its_measured_minimum(tmp_path):
    from test_glitch_noise import SPEF, engine, library, pdk_holding
    text = SPEF.replace("*6 u_ff\n", "*6 u_ff\n*7 u_pad\n")
    text = text.replace("*I *5:Y O *D INV\n", "*I *5:Y O *D INV\n*I *7:A I *D PADIN\n")
    text = text.replace("1 *5:Y *2:1 10\n", "1 *5:Y *2:1 10\n2 *2:1 *7:A 5\n")
    path = tmp_path / "pad_load.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    pad = copy.deepcopy(libs[0]["cells"]["INV"])
    pad["pins"]["A"]["capacitance_f"] = 38e-15
    libs[0]["cells"]["PADIN"] = pad
    sink = {"cell": "PADIN", "pin": "A"}
    # Not measured: still excluded, and the network would carry the Liberty value.
    _, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "a", pdk_holding(100), pads=frozenset({"PADIN"}))
    assert next(c for c in cases if c["net"] == "victim")["pad_sink_nets"] == ["aggr"]
    assert glitch._pin_capacitance(libs, sink) == 38e-15
    # Measured: the screen models the pin at its minimum (never the Liberty or the maximum value).
    pad["pins"]["A"]["receiver_capacitance_f"] = 9e-15
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "b", pdk_holding(100),
                                           pads=frozenset({"PADIN"}))
    victim = next(c for c in cases if c["net"] == "victim")
    assert "pad_sink_nets" not in victim and victim["receiver_cap_nets"] == ["aggr"]
    assert glitch._pin_capacitance(libs, sink) == 9e-15
    # On the victim net a measured IO pin still keeps the case out of the screen.
    assert next(c for c in cases if c["net"] == "aggr")["pad_sink_nets"] == ["aggr"]


def test_a_case_with_a_measured_pad_pin_on_an_aggressor_clears_on_the_aligned_sum_alone():
    screen = {"U_all_v": {"n": 0.9}, "U_win_v": {"n": 0.3}}
    assert glitch.screen_value(screen, "n") == 0.3
    assert glitch.screen_value({**screen, "u_all_only_nets": ["aggr"]}, "n") == 0.9
    case = {"holding_basis": glitch.HOLDING_LABEL, "receivers": [{"node": "n", "margin_v": 1.0}]}
    guards = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15}
    assert glitch.screen_clears(case, screen, guards, 10.0)  # U_win 0.3 + 0.15 is within the margin
    assert not glitch.screen_clears(case, {**screen, "u_all_only_nets": ["aggr"]}, guards, 10.0)


def test_the_sta_liberty_copy_is_all_or_nothing(tmp_path):
    lib = tmp_path / "io.lib"
    lib.write_text('library (io) {\n  capacitive_load_unit (1,pf);\n  cell ("PADIN") {\n    pin ("A") {\n'
                   '      direction : "input";\n      rise_capacitance : 0.038;\n'
                   '      rise_capacitance_range(0.036,0.039);\n      capacitance : 0.038;\n'
                   '      internal_power () {\n        capacitance : 0.5;\n      }\n    }\n'
                   '    pin ("OE") {\n      capacitance : 0.09;\n    }\n  }\n}\n')
    libs = _libs()
    paths, marked = glitch.receiver_libraries(libs, [lib], {("PADIN", "A"): 9e-15}, tmp_path / "out")
    text = Path(paths[0]).read_text()
    assert paths[0] != str(lib) and "rise_capacitance : 0.009000;" in text and "capacitance : 0.009000;" in text
    assert "rise_capacitance_range(0.009000,0.009000);" in text and "capacitance : 0.09;" in text
    assert "capacitance : 0.5;" in text  # a nested group keeps its own attribute
    assert marked[0]["cells"]["PADIN"]["pins"]["A"]["receiver_capacitance_f"] == 9e-15
    # A pin the file does not hold: nothing is marked and OpenSTA reads the original files.
    libs = _libs()
    paths, marked = glitch.receiver_libraries(libs, [lib], {("PADIN", "A"): 9e-15, ("PADIN", "PD"): 9e-15},
                                              tmp_path / "out2")
    assert paths == [str(lib)] and marked == libs
    assert "receiver_capacitance_f" not in libs[0]["cells"]["PADIN"]["pins"]["A"]


def test_a_pin_group_on_one_line_is_not_marked_while_opensta_keeps_its_liberty_value(tmp_path):
    lib = tmp_path / "io.lib"
    lib.write_text('library (io) {\n  cell ("PADIN") {\n    pin("A") { direction : "input"; capacitance : 0.038; }\n'
                   '  }\n}\n')
    assert glitch.liberty_receiver_copy(lib, {("PADIN", "A"): 9e-15}, 1e-12, tmp_path / "copy.lib") is None
    libs = _libs()
    paths, marked = glitch.receiver_libraries(libs, [lib], {("PADIN", "A"): 9e-15}, tmp_path / "out")
    assert paths == [str(lib)] and not glitch._receiver_characterized(marked, {"cell": "PADIN", "pin": "A"})


def test_a_corner_group_sharing_the_io_liberty_keeps_its_own_marks(tmp_path):
    # Two corner groups read the same parsed IO Liberty; only the first has a measurement.
    lib = tmp_path / "io.lib"
    lib.write_text('library (io) {\n  cell ("PADIN") {\n    pin ("A") {\n      capacitance : 0.038;\n    }\n  }\n}\n')
    parsed = _libs()
    sink = {"cell": "PADIN", "pin": "A"}
    _, first = glitch.receiver_libraries(parsed, [lib], {("PADIN", "A"): 9e-15}, tmp_path / "g0")
    paths, second = glitch.receiver_libraries(parsed, [lib], {}, tmp_path / "g1")
    assert glitch._pin_capacitance(first, sink) == 9e-15 and glitch._receiver_characterized(first, sink)
    assert paths == [str(lib)] and glitch._pin_capacitance(second, sink) == 38e-15
    assert not glitch._receiver_characterized(second, sink) and not glitch._receiver_characterized(parsed, sink)


def test_the_arrival_windows_span_the_measured_and_the_liberty_run():
    measured = {"_windows": {"u1/Y": {"rise": (1.0e-9, 2.0e-9), "fall": (1.0e-9, 2.0e-9)}, "u2/Y": {"rise": None}},
                "_clocks": {"clk": 10e-9}, "_propagated": {"clk"}, "u1/A": (1e-10, 1e-10)}
    liberty = {"_windows": {"u1/Y": {"rise": (1.1e-9, 2.6e-9), "fall": None}, "u2/Y": {"rise": (1e-9, 2e-9)}},
               "_unbounded_arrival_pins": {"u3/Y"}}
    out = glitch.union_windows(measured, liberty)
    assert out["_windows"]["u1/Y"] == {"rise": (1.0e-9, 2.6e-9), "fall": None}  # only the Liberty run reaches 2.6 ns
    assert out["_windows"]["u2/Y"]["rise"] is None and out["_unbounded_arrival_pins"] == {"u3/Y"}
    assert out["u1/A"] == (1e-10, 1e-10)  # the slews stay the measured run's
    spef = {"nets": {"aggr": {"driver": {"inst": "u1", "pin": "Y"}}}}
    case = {"state": "low", "aggressors": [{"net": "aggr"}]}
    assert glitch._window_spans(case, spef, out)[0][0]["aggr"] == (1.0e-9, 2.6e-9)
    # No Liberty-run windows: no window is used (legality: every placement; no window-limited sum).
    assert glitch.union_windows(measured, {})["_windows"] is None
    assert glitch._window_spans(case, spef, glitch.union_windows(measured, {}))[0] is None
