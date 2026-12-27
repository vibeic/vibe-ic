"""Transistor stimuli for a clock gate and for two outputs of one physical driver."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as g  # noqa: E402


@pytest.mark.parametrize("target", [0, 1])
def test_enable_before_clock(target):
    cell = {"state": {"_unsupported": "statetable"}, "pins": {
        "T": {"direction": "input", "clock": True},
        "E": {"direction": "input", "arcs": [{"related": "T", "type": t}
                                             for t in ("setup_rising", "hold_rising")]},
        "Q": {"direction": "output", "arcs": [{"related": "T", "type": "combinational"}]}}}
    plan = g.drive_plan(cell, "Q", target, toggle=True)
    assert plan["before"] == {"T": 1 - target, "E": 1}
    assert plan["after"] == {"T": target, "E": 1}
    assert plan["precharge"] == (None if target else "T")
    assert g.drive_plan(cell, "Q", target, toggle=False) is None
    assert g.drive_plan(cell, "Q", target, toggle=True, fixed={"E": 0}) is None
    assert not g._modelled({"cell": "gate", "pin": "Q"}, [{"cells": {"gate": cell}}],
                           None, target, toggle=True, ties={"T": 0})
    case = {"state": "low" if target else "high", "aggressors": [{"net": "a"}]}
    spef = {"nets": {"a": {"driver": {"cell": "gate", "pin": "Q"}}}}
    libs = [{"cells": {"gate": cell}}]
    assert g.stepped_aggressors(case, spef, libs, None) == {"a"}
    assert not g.stepped_aggressors(dict(case, endpoint_gaps=True), spef, libs, None)
    cell["pins"]["E"]["arcs"].clear()
    assert g.drive_plan(cell, "Q", target, toggle=True) is None


@pytest.mark.parametrize("target", [0, 1])
def test_joint_toggle_or_no_deck(target):
    cell = {"state": {}, "pins": {p: {"direction": "input"} for p in "ABC"}}
    cell["pins"].update(P={"direction": "output", "function": "A^B^C"},
                        M={"direction": "output", "function": "(A&B)|(B&C)|(A&C)"})
    plan = g.drive_plan(cell, "P", target, toggle=True, also=("M",))
    assert plan["before"] == dict.fromkeys("ABC", 1 - target)
    assert plan["after"] == dict.fromkeys("ABC", target)
    assert g.drive_plan(cell, "P", target, toggle=True, also=("M",), fixed={"B": 0}) is None
    cell["pins"]["M"]["function"] = "!(A^B^C)"
    assert g.drive_plan(cell, "P", target, toggle=True, also=("M",)) is None


def test_two_couplings_one_instance_and_one_stimulus_time(tmp_path):
    pins = {"I": {"direction": "input", "arcs": []},
            **{p: {"direction": "output", "function": "I", "arcs": []} for p in "XY"}}
    libs = [{"voltage": 1, "cells": {"pair": {"pins": pins, "state": {}}}}]
    ports = {"pair": ["I", "X", "Y"]}
    case = {"endpoint_gaps": True, "net": "v", "state": "low", "aggressors": [{"net": p} for p in "XY"]}
    nets = {p: dict(res=[], caps=[], sinks=[], pairs=[], complete=True, ports=[]) for p in "vXY"}
    nets["v"]["driver"] = {"node": "v", "declared_ohm": {"low": 10}}
    for p in "XY":
        nets[p]["driver"] = {"node": p, "inst": "u", "cell": "pair", "pin": p}
        nets["v"]["pairs"].append(("v", p, p, 1e-15))
    spef = {"nets": nets, "node_net": {}}
    args = (case, spef, libs, "c", "m", "power", "ground", ports)
    assert g.deck_gap(case, spef, libs, ports) is None
    text, _, probes = g.deck(*args, t_switch=6e-9, shifts={})
    assert probes == ["n_X", "n_Y"]
    assert text.count("Xadrv") == 1 and "Xadrv0 adrv0_I n_X n_Y pair" in text
    assert text.count("CC_") == 2 and "asrc_" not in text
    result = g.simulate_case(*args, tmp_path, None, tmp_path, offsets={"X": 1e-9})
    assert result["reason"] == "no_deck"
    pins["Y"]["function"] = "!I"
    assert "no common drive plan" in g.deck_gap(case, spef, libs, ports)


def test_output_skew_is_measured_without_independent_shifts(tmp_path, monkeypatch):
    import re
    from types import SimpleNamespace

    case = {"endpoint_gaps": True, "net": "v", "state": "low", "aggressors": [{"net": p} for p in "XY"]}
    nets = {"v": {"sinks": []}, **{p: {"driver": {"inst": "u", "pin": p}} for p in "XY"}}
    monkeypatch.setattr(g, "deck", lambda *a, **kw: ("* probe", ["v"], ["X", "Y"]))

    def run(argv, cwd):
        wave = Path(re.search(r"wrdata (\S+)", Path(argv[-1]).read_text())[1])
        wave.write_text("0 0 0 0 0\n5e-9 0 0 0 1\n6e-9 0 1 0 2\n7e-9 0 1 1 3\n2e-8 0 1 1 4\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 5\n", stderr="")

    result = g.simulate_case(case, {"nets": nets}, [{"voltage": 1}], None, None, None, None, None,
                             tmp_path, run, tmp_path)
    assert result["shifts"] == {"X": 0, "Y": 0}
    assert result["aggressor_edge_spread_s"] == pytest.approx(1e-9)


@pytest.mark.parametrize("rising", [True, False])
@pytest.mark.parametrize("values,expected", [
    ([0, .5, 0], None), ([0, .5, 0, 1], 2.5), ([0, 1, 0, 1], None),
    ([0, .5, .5, 1], 1), ([0, 1, .5], None), ([1, 0, 1], None)])
def test_new_driver_crossing_requires_a_change_of_side(rising, values, expected):
    rows = [(i, [v if rising else 1 - v]) for i, v in enumerate(values)]
    case = {"aggressors": [{"net": "a"}]}
    hits = g._aggressor_crossings(rows, case, [], 1, 0, interpolate=True, rising=rising, strict={"a"})
    assert hits.get("a") == expected
