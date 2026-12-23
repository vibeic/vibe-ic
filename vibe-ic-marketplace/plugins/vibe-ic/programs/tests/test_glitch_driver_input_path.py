"""A switching neighbour that is an input of the held victim's driver also couples through that cell's transistors,
where a hold state lets the pin switch. The calculated ceiling leaves this path out, so such a case never passes on it: it
takes the full-load deck and every hold state. On constructed circuits with little wire coupling the native level was
above the ceiling. No EDA tool runs."""
import pytest

from test_glitch_noise import SPEF, engine, glitch, library, pdk_holding

PORTS = {"inv": ["A", "Y", "VDD", "VSS"], "nand2": ["A", "B", "Y", "VDD", "VSS"],
         "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}


def _cases(tmp_path, load, driver="*3:Y", cell="NAND2"):
    """The victim is driven by `cell` and coupled a thousand times weaker than in SPEF; `load` receives the aggressor."""
    text = SPEF.replace("*I *3:Y O *D INV", f"*I *3:Y O *D {cell}").replace("*1:1 *2:1 0.004", "*1:1 *2:1 0.000004")
    text = text.replace("*2:1 *1:1 0.004", "*2:1 *1:1 0.000004")
    text = text.replace("*I *5:Y O *D INV", f"*I *5:Y O *D INV\n*I {load} I *D {cell}")
    text = text.replace("1 *5:Y *2:1 10", f"1 *5:Y *2:1 10\n2 *2:1 {load} 1").replace("*3:Y", driver)
    path = tmp_path / "gate_path.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]
    spef, cases, _ = glitch.analyze_corner(path, libs, engine, tmp_path / "run", pdk_holding(100.0))
    return spef, libs, {c["state"]: c for c in cases if c["net"] == "victim"}


def _deck(case, spef, libs):
    text, _, _ = glitch.deck(case, spef, libs, "cells.sp", "models.sp", "VDD", "VSS", PORTS, shifts={}, t_switch=6e-9)
    return text


def _driver(text):
    return next(row for row in text.splitlines() if row.startswith("Xvdrv ")).split()


def _stays_on_the_ceiling(case, spef, libs):
    assert "endpoint_gaps" not in case
    assert (case["verdict"], case["reason"]) == ("PASS", "bound")
    text = _deck(case, spef, libs)
    assert _driver(text)[1:3] == ["vdrv_A", "vdrv_B"]  # the plan's constant sources, as before
    assert "Xload" not in text


def test_a_neighbour_with_a_path_through_the_held_driver_never_passes_on_the_ceiling(tmp_path):
    """NAND2 held high, A on the aggressor: B = 0 lets A switch."""
    spef, libs, cases = _cases(tmp_path, "*3:A")
    high = cases["high"]
    assert list(high["endpoint_gaps"]) == ["aggr"] and high["endpoint_gaps"]["aggr"]["terminals"] == ["u_drv:A"]
    # the ceiling is far below every margin, and still decides nothing
    assert high["bound_v"] < 0.01 * min(r["margin_v"] for r in high["receivers"])
    assert (high["verdict"], high["reason"]) == ("NOT_MEASURED", "pending")
    assert glitch.deck_gap(high, spef, libs, PORTS) is None
    wired = [plan for plan, kept in glitch.victim_hold_scenarios(high, spef, libs, PORTS) if kept == ["A"]]
    assert len(wired) == 1 and wired[0]["static"]["B"] == 0
    row = _driver(_deck(dict(high, hold_scenario={"static": wired[0]["static"], "kept": ["A"]}), spef, libs))
    assert row[1] == "n_u_drv_A" and row[2] == "vdrv_B"


def test_an_input_that_cannot_switch_while_the_driver_holds_keeps_ceiling_and_deck(tmp_path):
    """The same NAND2 held low: only A = B = 1 holds it, so A cannot switch and there is no path."""
    spef, libs, cases = _cases(tmp_path, "*3:A")
    _stays_on_the_ceiling(cases["low"], spef, libs)


def test_a_neighbour_that_is_no_input_of_the_driver_keeps_ceiling_and_deck(tmp_path):
    spef, libs, cases = _cases(tmp_path, "*7:A")
    for case in cases.values():
        _stays_on_the_ceiling(case, spef, libs)


def test_a_sequential_driver_gets_the_full_deck(tmp_path):
    """Whether D reaches the held Q is not in the cell's combinational logic: treated as a path."""
    spef, libs, cases = _cases(tmp_path, "*3:D", driver="*3:Q", cell="DFF")
    for case in cases.values():
        assert list(case["endpoint_gaps"]) == ["aggr"]
        assert (case["verdict"], case["reason"]) == ("NOT_MEASURED", "pending")


def _cell(function, inputs="AB", state=None, **output):
    return {"state": state or {}, "pins": {**{p: {"direction": "input"} for p in inputs},
                                           "Y": {"direction": "output", "function": function, **output}}}


@pytest.mark.parametrize("cell, target, ties, path", [
    (_cell("(A|B)"), 1, {}, True),               # B = 1 holds
    (_cell("(A|B)"), 0, {}, False),              # needs A = 0
    (_cell("(A|B)"), 1, {"B": 0}, False),        # the tie leaves only A = 1
    (_cell("(A^B)"), 1, {}, False),              # every input always matters
    (_cell("(A^B)"), 1, {"A": 0, "B": 0}, True),  # the ties leave no holding state
    (None, 1, {}, True),
    (_cell(None), 1, {}, True),
    (_cell("(A|Z)"), 0, {}, True),               # a name that is no pin
    (_cell("(A|B)", three_state="B"), 0, {}, True),
    (_cell("IQ", state={"IQ": {"kind": "ff"}}), 0, {}, True),
    (_cell("(A|B)", state={"_unsupported": "statetable"}), 0, {}, True),
    (_cell("(" + "|".join("ABCDEFGHI") + ")", "ABCDEFGHI"), 0, {}, True),  # nine free inputs
    (_cell("(B|C)", "BC"), 0, {}, True),         # the pin is not in the library cell
])
def test_only_a_known_combinational_cell_can_rule_the_path_out(cell, target, ties, path):
    assert glitch._input_can_switch(cell, "Y", target, "A", ties) is path


def test_a_net_without_neighbours_and_a_port_driver_have_no_such_input():
    inputs = {"u": {"n": [{"pin": "B", "node": "u:B"}]}}
    case = {"net": "n", "state": "low", "driver_inst": "u", "aggressors": []}
    assert glitch._driver_input_gaps(case, inputs, None, None) == {}
    assert glitch._driver_input_gaps({**case, "driver_inst": None, "aggressors": [{"net": "x"}]}, inputs, None, None) == {}
