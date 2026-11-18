from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine


def si_row():
    return next(row for row in engine.read_json(engine.TABLE)["steps"]
                if row["name"] == "candidate_signal_integrity")


@pytest.mark.parametrize("target", ["gds", "ip_hardmacro"])
def test_routed_si_runs_the_native_si_timer(target, tmp_path):
    features = engine.design_features(tmp_path, {"delivery_target": target},
                                      engine.read_json(engine.TABLE))
    tool = engine.choose_tool(si_row()["tool"], features)
    assert tool["kind"] == "adapter" and tool["adapter"] == "physical_state"
    assert tool["steps"] == ["Vyges.StaSi", "VibeIC.GlitchNoise"]
    assert tool["imports"] == ["vyges_sta_si_step", "flow_ic_checks"]
    assert "from" not in tool
    assert {(c["metric"], c["operator"], c["limit"]) for c in si_row()["checks"]
            if engine.predicate(c.get("when", "always"), features)} == {
                ("vyges__timing__setup__ws", ">=", 0),
                ("vyges__timing__hold__ws", ">=", 0),
                ("glitch__margin_violation__count", "==", 0)}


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


@pytest.mark.parametrize("setup,hold,glitch,status", [(0, 0, 0, "PASS"), (.1, .01, 0, "PASS"),
                                                      (-.001, .1, 0, "FAIL"), (.1, -.001, 0, "FAIL"),
                                                      (.1, .1, 1, "FAIL")])
def test_native_slacks_determine_si_at_original_zero_limits(setup, hold, glitch, status):
    metrics = {"vyges__timing__setup__ws": setup, "vyges__timing__hold__ws": hold,
               "glitch__margin_violation__count": glitch,
               "si_setup_slack_ns": -99, "si_hold_slack_ns": -99}
    observed = engine.measure(si_row()["checks"], metrics, {},
                              {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == status
    assert [item["value"] for item in observed] == [setup, hold, glitch]


def test_miller_numbers_cannot_substitute_for_missing_native_sta():
    observed = engine.measure(si_row()["checks"],
        {"si_setup_slack_ns": .1, "si_hold_slack_ns": .1}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == "NOT_MEASURED"


def test_nominal_sta_cannot_substitute_for_native_si():
    observed = engine.measure(si_row()["checks"],
        {"timing__setup__ws": 1, "timing__hold__ws": 1}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == "NOT_MEASURED"


def test_missing_native_si_import_is_not_measured(tmp_path, monkeypatch):
    import flow_native_analog_die as physical
    import flow_native_adapters as adapters

    def missing(*args, **kwargs):
        raise ImportError("native sta-si unavailable")

    monkeypatch.setattr(physical, "_native", missing)
    tool = engine.choose_tool(si_row()["tool"], {"analog_physical": False,
        "digital_physical": True, "ic": True, "hard_ip": False, "assembly_only": False})
    assert tool.get("adapter") == "physical_state"
    tmp_path.mkdir(exist_ok=True)
    result = adapters.execute(tmp_path, tmp_path, tool, {"delivery_target": "gds"},
                             state={}, config={"DESIGN_NAME": "fixture"})
    assert engine.evaluate(engine.ToolResult(**result), []) == "NOT_MEASURED"
    assert "sta-si unavailable" in result["detail"]


def test_native_si_tool_failure_cannot_pass_from_positive_slack():
    observed = engine.measure(si_row()["checks"],
        {"vyges__timing__setup__ws": 1, "vyges__timing__hold__ws": 1,
         "glitch__margin_violation__count": 0}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    native = engine.ToolResult(ran=True, exit_code=1, native_steps=[
        {"name": "Vyges.StaSi", "ran": True, "exit_code": 1, "status": "FAIL"}])
    assert engine.evaluate(native, observed) == "FAIL"


def test_assembly_si_uses_the_same_native_state_producer():
    tool = engine.choose_tool(si_row()["tool"], {"assembly_only": True,
        "analog_physical": False, "digital_physical": False, "ic": False, "hard_ip": False})
    assert tool.get("adapter") == "physical_state"
    assert tool["steps"] == ["Vyges.StaSi"]
    assert tool["imports"] == ["vyges_sta_si_step"]


def test_unmeasured_glitch_noise_does_not_pass():
    observed = engine.measure(si_row()["checks"],
        {"vyges__timing__setup__ws": 1, "vyges__timing__hold__ws": 1}, {},
        {"always": True, "ic": True, "hard_ip": False, "digital_physical": True, "analog_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == "NOT_MEASURED"
    glitch = next(item for item in observed if item["metric"] == "glitch__margin_violation__count")
    assert "glitch__unresolved__count__reason" in glitch["missing"]
