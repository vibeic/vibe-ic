"""A switching neighbour that is an input of the held victim's driver also couples through that cell's transistors.
The calculated ceiling leaves this path out, so the case never passes on it: it takes the full-load deck and every hold
state. On constructed circuits with little wire coupling the native level was above the ceiling. No EDA tool runs."""
from test_glitch_noise import SPEF, engine, glitch, library, pdk_holding

PORTS = {"inv": ["A", "Y", "VDD", "VSS"], "nand2": ["A", "B", "Y", "VDD", "VSS"],
         "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}


def _cases(tmp_path, load):
    """The victim is driven by a NAND2 and coupled a thousand times weaker than in SPEF; `load` receives the aggressor."""
    text = SPEF.replace("*I *3:Y O *D INV", "*I *3:Y O *D NAND2").replace("*1:1 *2:1 0.004", "*1:1 *2:1 0.000004")
    text = text.replace("*2:1 *1:1 0.004", "*2:1 *1:1 0.000004")
    text = text.replace("*I *5:Y O *D INV", f"*I *5:Y O *D INV\n*I {load} I *D NAND2")
    text = text.replace("1 *5:Y *2:1 10", f"1 *5:Y *2:1 10\n2 *2:1 {load} 1")
    path = tmp_path / "gate_path.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, report = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0))
    return spef, libs, {c["state"]: c for c in cases if c["net"] == "victim"}, report


def _deck(case, spef, libs):
    text, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", PORTS, shifts={}, t_switch=6e-9)
    return text


def _driver(text):
    return next(row for row in text.splitlines() if row.startswith("Xvdrv ")).split()


def test_a_neighbour_that_is_an_input_of_the_held_driver_never_passes_on_the_ceiling(tmp_path):
    spef, libs, cases, report = _cases(tmp_path, "*3:A")
    for case in cases.values():
        assert case["endpoint_gaps"] == {"aggr": {"reason": "the net is an input of the held victim's driver",
                                                  "terminals": ["u_drv:A"]}}
        # the ceiling is far below every margin, and still decides nothing
        assert case["bound_v"] < 0.01 * min(r["margin_v"] for r in case["receivers"])
        assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "pending")
        assert glitch.deck_gap(case, spef, libs, PORTS) is None
    # held high, B = 0 lets A switch: some hold state has A on its net, in the deck of that state
    high = cases["high"]
    scenarios = glitch.victim_hold_scenarios(high, spef, libs, PORTS)
    wired = [(plan, kept) for plan, kept in scenarios if kept == ["A"]]
    assert len(wired) == 1 and wired[0][0]["static"]["B"] == 0
    row = _driver(_deck(dict(high, hold_scenario={"static": wired[0][0]["static"], "kept": ["A"]}), spef, libs))
    assert row[1] == "n_u_drv_A" and row[2] == "vdrv_B"


def test_a_neighbour_that_is_no_input_of_the_driver_keeps_its_verdict_and_its_deck(tmp_path):
    spef, libs, cases, _ = _cases(tmp_path, "*7:A")
    for case in cases.values():
        assert "endpoint_gaps" not in case
        assert (case["verdict"], case["reason"]) == ("PASS", "bound")
        assert glitch.victim_hold_scenarios(case, spef, libs, PORTS) == []
        text = _deck(case, spef, libs)
        assert _driver(text)[1:3] == ["vdrv_A", "vdrv_B"]  # the plan's constant sources, as before
        assert "Xload" not in text


def test_the_victim_net_as_an_input_of_its_own_driver_and_a_net_without_neighbours():
    inputs = glitch._driver_input_nets({"n": {"sinks": [{"inst": "u", "node": "u:B"}, {"inst": None, "node": "p"}]}})
    assert inputs == {"u": {"n": ["u:B"]}}
    case = {"net": "n", "driver_inst": "u", "aggressors": [{"net": "x"}]}
    assert list(glitch._driver_input_gaps(case, inputs)) == ["n"]
    assert glitch._driver_input_gaps({**case, "aggressors": []}, inputs) == {}
    assert glitch._driver_input_gaps({**case, "driver_inst": None}, inputs) == {}
