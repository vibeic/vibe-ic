"""IO-cell receiver capacitance for Step 70's screen: measured, minimum taken, and the pad exclusion kept wherever it is
not measured."""
import copy
import re
from pathlib import Path

import glitch_noise as glitch

VDD = 5.0
CELL = ".subckt PADIN A OE Y VDD VSS\nM1 Y A VSS VSS nfet\n.ends\n"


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


def test_the_receiver_capacitance_is_the_least_incremental_capacitance_over_vectors_and_bias(tmp_path):
    # Vector 0 (OE = 0): 10 fF at 0 V rising to 15 fF at VDD; vector 1 (OE = 1) twice that.
    run, calls = _fake_ngspice(lambda k, v: (1 + k) * (10e-15 + 5e-15 * v / VDD))
    found = _measure(tmp_path, run)[("PADIN", "A")]
    assert len(calls) == 4 and found["vectors"] == 2  # a fast and a quasi-static ramp, OE in both states
    assert abs(found["min_f"] - 10.25e-15) < 0.05e-15  # the lowest tenth of the swing, OE = 0
    assert abs(found["max_f"] - 2 * 14.75e-15) < 0.1e-15
    assert abs(found["swing_min_f"] - 12.5e-15) < 0.05e-15 and found["liberty_f"] == 38e-15
    # One-time per content: a second call with the same models and cell reads the cache, no deck.
    again, calls2 = _fake_ngspice(lambda k, v: 1e-12)
    assert _measure(tmp_path, again)[("PADIN", "A")]["min_f"] == found["min_f"] and not calls2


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
    assert "pad_sink_nets" not in next(c for c in cases if c["net"] == "victim")
    assert glitch._pin_capacitance(libs, sink) == 9e-15


def test_the_sta_liberty_copy_is_all_or_nothing(tmp_path):
    lib = tmp_path / "io.lib"
    lib.write_text('library (io) {\n  capacitive_load_unit (1,pf);\n  cell ("PADIN") {\n    pin ("A") {\n'
                   '      direction : "input";\n      rise_capacitance : 0.038;\n'
                   '      rise_capacitance_range(0.036,0.039);\n      capacitance : 0.038;\n'
                   '      internal_power () {\n        capacitance : 0.5;\n      }\n    }\n'
                   '    pin ("OE") {\n      capacitance : 0.09;\n    }\n  }\n}\n')
    libs = _libs()
    paths = glitch.receiver_libraries(libs, [lib], {("PADIN", "A"): 9e-15}, tmp_path / "out")
    text = Path(paths[0]).read_text()
    assert paths[0] != str(lib) and "rise_capacitance : 0.009000;" in text and "capacitance : 0.009000;" in text
    assert "rise_capacitance_range(0.009000,0.009000);" in text and "capacitance : 0.09;" in text
    assert "capacitance : 0.5;" in text  # a nested group keeps its own attribute
    assert libs[0]["cells"]["PADIN"]["pins"]["A"]["receiver_capacitance_f"] == 9e-15
    # A pin the file does not hold: nothing is marked and OpenSTA reads the original files.
    libs = _libs()
    assert glitch.receiver_libraries(libs, [lib], {("PADIN", "A"): 9e-15, ("PADIN", "PD"): 9e-15},
                                     tmp_path / "out2") == [str(lib)]
    assert "receiver_capacitance_f" not in libs[0]["cells"]["PADIN"]["pins"]["A"]
