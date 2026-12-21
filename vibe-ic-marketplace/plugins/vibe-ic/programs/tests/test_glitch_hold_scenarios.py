"""Step 70 transistor decks analyse every logically consistent way the victim driver holds its output while the
case's aggressors switch (hold_scenarios), and the worst one decides. No EDA tool runs."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch  # noqa: E402

DRV = {"pin": "Y", "inst": "u_drv"}
OR2 = {"state": {}, "pins": {"A": {"direction": "input"}, "B": {"direction": "input"},
                             "Y": {"direction": "output", "function": "(A|B)"}}}
OAI31 = {"state": {}, "pins": {"A1": {"direction": "input"}, "A2": {"direction": "input"},
                               "A3": {"direction": "input"}, "B": {"direction": "input"},
                               "Y": {"direction": "output", "function": "!((A1|A2|A3)&B)"}}}


def _vectors(cell, target, chord):
    return [[plan["static"], chord(plan["static"])] for plan in glitch.hold_plans(cell, "Y", target)]


def test_a_two_input_gate_whose_toggling_input_needs_another_hold_than_the_weakest_vector():
    """OR2 held high, B on a switching aggressor net. The weakest holding vector is A = 0, B = 1 (one device); under it
    B cannot switch, so the default plan splits B. The only hold under which B may switch is A = 1: that scenario is
    analysed as well, with B on its net (the gate path into the held output)."""
    vectors = _vectors(OR2, 1, lambda v: 9000.0 if v == {"A": 0, "B": 1} else 4000.0)
    scenarios = glitch.hold_scenarios(OR2, DRV, False, {}, vectors, {"B": "n_b"})
    assert scenarios[0] == ({"static": {"A": 0, "B": 1}, "clock": None}, [])  # the weakest vector, as before
    assert len(scenarios) == 2 and scenarios[1][1] == ["B"] and scenarios[1][0]["static"]["A"] == 1


def test_oai31_held_high_gets_the_three_switching_inputs_scenario():
    """OAI31 held high with A1..A3 on aggressor nets: weakest hold A = 0, B = 1 (three-stack pull-up, A split) and the
    consistent scenario B = 0 with A1..A3 switching; neither bounds the other, both are analysed."""
    vectors = _vectors(OAI31, 1, lambda v: 30000.0 if v["B"] == 1 else 8000.0 + 100 * sum(v.values()))
    pins = {"A1": "n1", "A2": "n2", "A3": "n3"}
    scenarios = glitch.hold_scenarios(OAI31, DRV, False, {}, vectors, pins)
    assert [kept for _, kept in scenarios] == [[], ["A1", "A2", "A3"]]
    assert scenarios[0][0]["static"] == {"A1": 0, "A2": 0, "A3": 0, "B": 1}
    assert scenarios[1][0]["static"]["B"] == 0


def test_no_extra_scenario_when_no_input_can_switch_or_the_default_already_keeps_it():
    pins = {"B": "n_b"}
    # held low: A = B = 0 is the only hold; B can never switch
    assert len(glitch.hold_scenarios(OR2, DRV, True, {}, None, pins)) == 1
    # A tied high: the default plan already keeps B switching; the same scenario is not repeated
    assert glitch.hold_scenarios(OR2, DRV, False, {"A": 1}, None, pins) == [
        ({"static": {"A": 1, "B": 0}, "clock": None}, ["B"])]
    # no in-deck input at all
    assert len(glitch.hold_scenarios(OAI31, DRV, False, {}, None, {})) == 1


def test_the_worse_scenario_decides_each_receiver():
    """Both scenarios exist; each receiver is judged on its highest level over them."""
    def run(levels):
        return {"receivers_v": dict(levels), "receivers_level_v": dict(levels), "simulated_v": max(levels.values()),
                "receiver_max_v": max(levels.values()), "receiver_level_max_v": max(levels.values()),
                "held_v": 4.5, "shifts": {}, "passes": [{"attempt": "aligned"}]}
    scenarios = [({"static": {"A": 0, "B": 1}, "clock": None}, []), ({"static": {"A": 1, "B": 0}, "clock": None}, ["B"])]
    receivers = [{"inst": name, "pin": "", "margin_v": 0.8, "bound_v": None, "cell": "c", "state_changing_input": None}
                 for name in ("r1", "r2")]
    case = {"receivers": receivers, "endpoint_gaps": True}
    good = run({"r1/": 0.30, "r2/": 0.50})
    bad = run({"r1/": 0.90, "r2/": 0.20})
    incomplete = {"error": "x", "passes": []}
    for results, verdict, chosen in [([good, bad], "FAIL", 1), ([good, incomplete], "NOT_MEASURED", 1),
                                     ([incomplete, bad], "FAIL", 1), ([bad], "FAIL", 0)]:
        worst = glitch.worst_hold_scenario(case, scenarios, lambda i, variant: results[i])
        assert worst["hold_scenario_decided"] == chosen
        assert len(worst["hold_scenarios"]) == len(results)
        assert worst["passes"] == [p for item in results for p in item["passes"]]
        probe = dict(case)
        glitch._decide(probe, worst)
        assert probe["verdict"] == verdict
