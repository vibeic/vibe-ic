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
