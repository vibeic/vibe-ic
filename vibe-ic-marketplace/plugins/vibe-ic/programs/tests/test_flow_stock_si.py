from pathlib import Path
import sys
from types import SimpleNamespace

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
    import sdc_environment

    native_state = pytest.importorskip("librelane.state")
    sdc = tmp_path / "candidate.sdc"
    sdc.write_text("# Input drivers already resolved\n")

    def missing(*args, **kwargs):
        raise ImportError("native sta-si unavailable")

    monkeypatch.setattr(sdc_environment, "complete_input_drivers", lambda *args: str(sdc))
    monkeypatch.setattr(physical, "_native", missing)
    tool = engine.choose_tool(si_row()["tool"], {"analog_physical": False,
        "digital_physical": True, "ic": True, "hard_ip": False, "assembly_only": False})
    assert tool.get("adapter") == "physical_state"
    tmp_path.mkdir(exist_ok=True)
    result = adapters.execute(tmp_path, tmp_path, tool, {"delivery_target": "gds"},
                             state=native_state.State(), config={"DESIGN_NAME": "fixture"})
    assert engine.evaluate(engine.ToolResult(**result), []) == "NOT_MEASURED"
    assert "sta-si unavailable" in result["detail"]


def test_input_driver_resolution_rejects_an_sdc_for_another_top(tmp_path):
    from sdc_environment import complete_input_drivers

    state = pytest.importorskip("librelane.state")
    native_path = pytest.importorskip("librelane.common").Path
    sdc = tmp_path / "candidate.sdc"
    sdc.write_text("current_design other_top\n")
    netlist = tmp_path / "candidate.v"
    netlist.write_text("module candidate(); endmodule\n")
    native = state.State(overrides={state.DesignFormat.SDC: native_path(str(sdc)),
                                    state.DesignFormat.NETLIST: native_path(str(netlist))})
    toolbox = SimpleNamespace(get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None))

    def run(_argv):
        (tmp_path / "input_driver_resolved.sdc").write_text("current_design candidate\n")
        return SimpleNamespace(returncode=0, stdout="INPUT_DRIVER_PORTS_COMPLETE\n", stderr=(
            "Warning 347: candidate.sdc line 1, current_design for other than top cell not supported.\n"
        ))

    with pytest.raises(ValueError, match="different top design"):
        complete_input_drivers(native, {"DEFAULT_CORNER": "nom", "DESIGN_NAME": "candidate"},
                               toolbox, tmp_path, SimpleNamespace(run=run))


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


@pytest.mark.parametrize("repeat_fails", [True, False])
def test_repeated_si_corner_keeps_independent_case_results(tmp_path, monkeypatch, repeat_fails):
    pytest.importorskip("librelane")
    import glitch_noise as glitch
    from flow_ic_checks import DesignFormat, GlitchNoise

    corner = "nominal"
    tech = tmp_path / "test_pdk" / "libs.tech" / "ngspice"
    tech.mkdir(parents=True)
    owner = SimpleNamespace(
        step_dir=tmp_path / "step",
        config={"PDK_ROOT": tmp_path, "PDK": "test_pdk", "DEFAULT_CORNER": corner,
                "STA_CORNERS": [corner, corner], "CELL_SPICE_MODELS": ["cells.sp"],
                "VDD_PIN": "VDD", "GND_PIN": "VSS"},
        toolbox=SimpleNamespace(
            get_timing_files_categorized=lambda *_: (None, ["cells.lib"], None, None),
            filter_views=lambda *_: ["design.spef"],
        ),
    )
    owner.step_dir.mkdir()
    owner.measure = GlitchNoise.measure.__get__(owner)

    def analyze(*args, **kwargs):
        return {}, [{"reason": "pending"}], {"stage_seconds": {"openroad": 0}, "linear": {"seconds": 0}}

    def settle(pending, **kwargs):
        first, repeated = [case for case, _ in pending]
        # One of the two same-name corners fails; whichever it is, its summary must not be replaced by
        # the other one's PASS (03_corner_prestage_r5_duplicate_corner_reverse.json).
        failing, passing = (repeated, first) if repeat_fails else (first, repeated)
        failing.update(verdict="FAIL", reason="simulated")
        passing.update(verdict="PASS", reason="simulated")
        return {}

    def summary(cases, voltage):
        return {"violations": sum(c["verdict"] == "FAIL" for c in cases), "judged": len(cases),
                "simulated": len(cases), "victims": 1, "peak_max_v": 0.7, "state_changing_violations": 0,
                "observed": 0, "observed_by_scope": {}, "uncoupled": 0, "safe_by_bound": 0,
                "not_measured": 0}

    monkeypatch.setattr(glitch, "read_liberty", lambda path: {"path": path, "cells": {}, "voltage": 1.8})
    monkeypatch.setattr(glitch, "analyze_corner", analyze)
    monkeypatch.setattr(glitch, "settle", settle)
    monkeypatch.setattr(glitch, "correlate", lambda *args, **kwargs: {})
    monkeypatch.setattr(glitch, "contradicted_nets", lambda *args: set())
    monkeypatch.setattr(glitch, "reopen_bound_passes", lambda *args: [])
    monkeypatch.setattr(glitch, "summary", summary)

    _, metrics = GlitchNoise.run(owner, {DesignFormat.SPEF: {corner: "design.spef"}})
    assert metrics["glitch__margin_violation__count"] == 1
