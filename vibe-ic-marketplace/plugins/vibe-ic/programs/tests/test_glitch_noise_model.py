"""The cell noise model of Step 70: near the transistor deck on a small circuit, and only ever a clear PASS."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch  # noqa: E402
import glitch_noise_model as noise  # noqa: E402

GUARDS = {"g_screen": 0.0, "a_screen_margin_fraction": 0.15, "g_align_margin_fraction": 0.07}
MODELS = """.model n nmos level=1 vto=0.45 kp=250u lambda=0.1 tox=4n cgso=0.3n cgdo=0.3n cj=1m cjsw=0.1n
.model p pmos level=1 vto=-0.45 kp=80u lambda=0.1 tox=4n cgso=0.3n cgdo=0.3n cj=1m cjsw=0.1n
"""
CELLS = """.subckt inv A Y VDD VSS
Mp Y A VDD VDD p w=2u l=0.15u ad=0.6p as=0.6p pd=4u ps=4u
Mn Y A VSS VSS n w=1u l=0.15u ad=0.3p as=0.3p pd=2u ps=2u
.ends
.subckt nand A B Y VDD VSS
Mpa Y A VDD VDD p w=2u l=0.15u ad=0.6p as=0.6p pd=4u ps=4u
Mpb Y B VDD VDD p w=2u l=0.15u ad=0.6p as=0.6p pd=4u ps=4u
Mna Y A m VSS n w=2u l=0.15u ad=0.6p as=0.6p pd=4u ps=4u
Mnb m B VSS VSS n w=2u l=0.15u ad=0.6p as=0.6p pd=4u ps=4u
.ends
"""


def _circuit(state, shared):
    """A victim held by an inverter between two aggressors; with `shared` its load has its other input on one of them."""
    def pin(direction, **more):
        return {"direction": direction, "capacitance_f": 4e-15, "arcs": [], **more}
    libs = [{"voltage": 1.8, "cap_f": 1.0, "time_s": 1.0, "cells": {
        "inv": {"state": {}, "pins": {"A": pin("input"), "Y": pin("output", function="!A")}},
        "nand": {"state": {}, "pins": {"A": pin("input"), "B": pin("input"), "Y": pin("output", function="!(A&B)")}}}}]

    def net(name, cell="inv"):
        return {"driver": {"node": f"{name}:d", "inst": f"u_{name}", "cell": cell, "pin": "Y"}, "ports": [],
                "sinks": [], "complete": True, "pairs": [], "res": [(f"{name}:d", f"{name}:s", 400.0)],
                "caps": [(f"{name}:d", 3e-15), (f"{name}:s", 3e-15)]}
    nets = {name: net(name) for name in ("v", "a", "b")}
    nets["v"]["sinks"] = [{"inst": "load", "pin": "A", "cell": "nand", "node": "v:s"}]
    if shared:
        nets["a"]["sinks"] = [{"inst": "load", "pin": "B", "cell": "nand", "node": "a:s"}]
    nets["v"]["pairs"] = [("v:s", "a:s", "a", 12e-15), ("v:s", "b:s", "b", 9e-15)]
    case = {"net": "v", "state": state, "driver": "inv", "endpoint_gaps": {"a": {}},
            "aggressors": [{"net": "a", "ramp_s": 5e-11}, {"net": "b", "ramp_s": 5e-11}],
            "receivers": [{"inst": "load", "pin": "A", "cell": "nand", "node": "v:s", "margin_v": 0.6}]}
    return case, {"nets": nets, "node_net": {}}, libs


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")
@pytest.mark.parametrize("state", ["low", "high"])
@pytest.mark.parametrize("shared", [False, True])
def test_the_model_follows_the_transistor_deck(tmp_path, state, shared):
    (tmp_path / "models.sp").write_text(MODELS)
    (tmp_path / "cells.sp").write_text(CELLS)
    case, spef, libs = _circuit(state, shared)
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "nand": ["A", "B", "Y", "VDD", "VSS"]}

    def run(argv, cwd):
        return subprocess.run([str(a) for a in argv], cwd=str(cwd), capture_output=True, text=True)
    args = (case, spef, libs, tmp_path / "cells.sp", tmp_path / "models.sp", "VDD", "VSS", ports)
    model, levels = {"noise_model": noise.Model()}, []
    for offsets in ({}, {"a": 4e-10}):
        decks = glitch.simulate_case(*args, tmp_path / "deck", run, tmp_path, offsets=offsets, numerics={
            "tmax": "2p", "options": glitch.REFERENCE_OPTIONS})
        found = glitch.simulate_case(*args, tmp_path / "model", run, tmp_path, offsets=offsets, numerics=model)
        assert found["receivers_level_v"].keys() == decks["receivers_level_v"].keys() == {"load/A"}
        assert found["receiver_level_max_v"] == pytest.approx(decks["receiver_level_max_v"], rel=0.1)
        levels.append(found["receiver_level_max_v"])
    assert levels[0] > 1.2 * levels[1] > 0.05  # aligned edges add up, apart they do not


def _settle(monkeypatch, tmp_path, modelled, pdk="sky130A", driver="x"):
    """settle() of one position: `modelled` is the model's level (an exception is raised); decks measure 0.2."""
    decks = []

    def simulate(case, *args, offsets=None, numerics=None, **options):
        if "noise_model" in (numerics or {}):
            if isinstance(modelled, Exception):
                raise modelled
            level = modelled
        else:
            decks.append(offsets)
            level = 0.2
        return {"receivers_level_v": {"u1/A": level}, "receivers_v": {"u1/A": level}, "receiver_max_v": level,
                "aggressor_crossings_s": offsets or {"a": 0.0, "b": 0.0}, "shifts": {},
                "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False, "ngspice_seconds": 0.0,
                            "parse_seconds": 0.0, "rows": 1, "columns": 1, "waveform_bytes": 1}]}
    screen = {"U_all_v": {"r": 2.0}, "U_win_v": None, "offsets_all_s": {}, "offsets_win_s": {}}
    monkeypatch.setattr(glitch, "declared_guards", lambda: GUARDS)
    monkeypatch.setattr(glitch, "shared_screen_tier", lambda *args, **options: (screen, False))
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "io_pad_aggressors", lambda *args: set())
    monkeypatch.setattr(glitch, "simulate_case", simulate)
    case = {"net": "v", "state": "low", "aggressors": [{"net": "a", "ramp_s": 1e-10}, {"net": "b", "ramp_s": 1e-10}],
            "bound_v": 2.0, "margin_v": 1.0, "endpoint_gaps": {"a": {}}, "driver": driver,
            "receivers": [{"node": "r", "margin_v": 1.0, "inst": "u1", "pin": "A", "cell": "x",
                           "state_changing_input": False}]}
    spef = {"nets": {"v": {"driver": {"node": "root", "cell": "x", "pin": "Y"}, "sinks": []}}}
    libs = [{"voltage": 5.0, "cells": {"x": {"pins": {}, "state": {}}}}]
    glitch.settle([(case, ("key", spef, libs, {}))], cell_sources=[], tech_dir=tmp_path / pdk / "libs.tech" / "ngspice",
                  power="VDD", ground="VSS", folder=tmp_path / "work", run=None, seconds=None, workers=1,
                  prepared_views={"key": (tmp_path, None, None, {})})
    return case, decks


def test_a_clear_pass_of_the_model_needs_no_transistor_deck(monkeypatch, tmp_path):
    case, decks = _settle(monkeypatch, tmp_path, 1 - 0.07 - noise.MARGIN_FRACTION["sky130A"] - 0.01)
    assert case["verdict"] == "PASS" and not decks
    assert case["simulation"]["numerics"] == case["standard_b"]["decided_by"] == "noise_model"
    assert case["standard_b"]["candidate"]["u1/A"]["band_v"] == noise.MARGIN_FRACTION["sky130A"]


@pytest.mark.parametrize("modelled", [1 - 0.07 - noise.MARGIN_FRACTION["sky130A"] + 0.01, 1.5,
                                      noise.Unsupported("no table"), KeyError("cell")])
def test_everything_else_is_decided_by_the_transistor_decks(monkeypatch, tmp_path, modelled):
    case, decks = _settle(monkeypatch, tmp_path, modelled)
    assert case["verdict"] == "PASS" and decks and case["simulation"]["numerics"] == "REF-B"


def test_a_pdk_without_a_calibration_does_not_ask_the_model(monkeypatch, tmp_path):
    case, decks = _settle(monkeypatch, tmp_path, 0.1, pdk="gf180mcuD")
    assert decks and case["simulation"]["numerics"] != "noise_model"


def test_a_finished_model_decision_holds_only_for_its_own_margins(monkeypatch, tmp_path):
    case, _ = _settle(monkeypatch, tmp_path, 0.5)
    before = {**case, "verdict": "NOT_MEASURED"}
    again, why = glitch.decided_again(before, before, case["simulation"], None, GUARDS, lambda guards: True)
    assert again["standard_b"]["verdict"] == "PASS", why
    wider = {**before, "receivers": [{**case["receivers"][0], "margin_v": 1.1}]}
    again, why = glitch.decided_again(wider, before, case["simulation"], None, GUARDS, lambda guards: True)
    assert again is None and "margins" in why
    stricter = {**GUARDS, "g_align_margin_fraction": 0.4}
    again, why = glitch.decided_again(before, before, case["simulation"], None, stricter, lambda guards: True)
    assert again is None


LATCH = """.subckt latch D G Q VDD VSS
Xg G gb VDD VSS inv
Mpi m gb D VDD p w=1u l=0.15u
Mni m G D VSS n w=1u l=0.15u
Xa m mb VDD VSS inv
Mpk m mb r VDD p w=0.5u l=0.15u
Mnk m mb s VSS n w=0.3u l=0.15u
Mpf r G VDD VDD p w=0.5u l=0.15u
Mnf s gb VSS VSS n w=0.3u l=0.15u
Xq mb Q VDD VSS inv
.ends
"""


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")
@pytest.mark.parametrize("state", [0, 1])
def test_a_register_holds_what_the_deck_loaded(tmp_path, state):
    (tmp_path / "models.sp").write_text(MODELS)
    (tmp_path / "cells.sp").write_text(CELLS + LATCH)

    def run(argv, cwd):
        return subprocess.run([str(a) for a in argv], cwd=str(cwd), capture_output=True, text=True)
    files, ports = (tmp_path / "cells.sp", tmp_path / "models.sp"), ["D", "G", "Q", "VDD", "VSS"]
    loading = {"D": f"PWL(0 {1.8 * state} 1.5n {1.8 * state} 1.55n {1.8 * (1 - state)})",
               "G": "PWL(0 0 0.5n 0 0.55n 1.8 1n 1.8 1.05n 0)"}
    cell = noise.Cell("latch", ports, "Q", {"D": 0, "G": 0}, [], 1.8, not state, files, ("VDD", "VSS"), loading)
    driver = noise.Cell("inv", ["A", "Y", "VDD", "VSS"], "Y", {"A": 1 - state}, [], 1.8, not state, files, ("VDD", "VSS"))
    (volts, found), (at, expected) = cell.weakest(run, tmp_path), driver.weakest(run, tmp_path)
    import numpy as np
    assert np.interp(volts, at, expected) == pytest.approx(found, abs=0.02 * abs(expected).max())
    assert cell.capacitance(run, tmp_path) == pytest.approx(driver.capacitance(run, tmp_path), rel=0.3)
