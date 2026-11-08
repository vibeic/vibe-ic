from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine


def si_row():
    return next(row for row in engine.read_json(engine.TABLE)["steps"]
                if row["name"] == "candidate_signal_integrity")


def test_routed_si_reuses_native_postroute_sta(tmp_path):
    features = engine.design_features(tmp_path, {"delivery_target": "gds"},
                                      engine.read_json(engine.TABLE))
    tool = engine.choose_tool(si_row()["tool"], features)
    assert tool["kind"] == "native_report"
    assert tool["from"] == "post_route_timing_repair"
    assert "steps" not in tool
    assert {(c["metric"], c["operator"], c["limit"]) for c in si_row()["checks"]
            if engine.predicate(c.get("when", "always"), features)} == {
                ("timing__setup__ws", ">=", 0), ("timing__hold__ws", ">=", 0)}


def test_pure_analog_si_keeps_analog_adapter_and_own_checks():
    features = {"analog_physical": True, "digital_physical": False,
                "ic": True, "hard_ip": False, "assembly_only": False}
    tool = engine.choose_tool(si_row()["tool"], features)
    assert tool["kind"] == "adapter"
    assert tool["adapter"] == "analog"
    assert tool["step"] == "candidate_signal_integrity"
    assert "from" not in tool
    assert {c["metric"] for c in si_row()["checks"]
            if engine.predicate(c.get("when", "always"), features)} == {
                "coupling_noise_delay_bounds"}


@pytest.mark.parametrize("setup,hold,status", [(0, 0, "PASS"), (.1, .01, "PASS"),
                                               (-.001, .1, "FAIL"), (.1, -.001, "FAIL")])
def test_native_slacks_determine_si_at_original_zero_limits(setup, hold, status):
    metrics = {"timing__setup__ws": setup, "timing__hold__ws": hold,
               "si_setup_slack_ns": -99, "si_hold_slack_ns": -99}
    observed = engine.measure(si_row()["checks"], metrics, {},
                              {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == status
    assert [item["value"] for item in observed] == [setup, hold]


def test_miller_numbers_cannot_substitute_for_missing_native_sta():
    observed = engine.measure(si_row()["checks"],
        {"si_setup_slack_ns": .1, "si_hold_slack_ns": .1}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == "NOT_MEASURED"
