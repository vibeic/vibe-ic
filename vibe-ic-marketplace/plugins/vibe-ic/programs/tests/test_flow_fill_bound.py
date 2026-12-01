"""Two-sided fill bound for rows 93/94 (leader ruling 2026-12-02).

When metal_density_fill added fill, Step 93 also extracts the layout with that fill as grounded metal and
Step 94 runs its own checks, same limits, on both parasitic sets; the row passes only if both pass.
Without fill nothing changes.
"""
import json
from pathlib import Path

import pytest

import flow_engine as engine
import flow_fill_bound as bound

FILLED = {"gds": "/work/project/steps/metal_density_fill/klayout_filler/chip.gds"}
UNFILLED = {"gds": "/work/project/steps/seal_ring_and_die_identification/klayout_sealring/chip.gds"}
RCX = {"kind": "librelane", "steps": ["OpenROAD.RCX"]}
STA = {"kind": "librelane", "steps": ["OpenROAD.STAPostPNR", "Checker.MaxCapViolations"]}

TLEF = """
LAYER li1
  TYPE ROUTING ;
  WIDTH 0.17 ;
END li1
LAYER mcon
  TYPE CUT ;
END mcon
LAYER met1
  TYPE ROUTING ;
END met1
VIA M1M2 DEFAULT
  LAYER met1 ;
END M1M2
"""
MAP = "li1 NET 67 20\nli1 PIN 67 16\nmcon VIA 67 44\nmet1 NET 68 20\nmet1 FILL 68 28\n"
DEF = """VERSION 5.8 ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 100000 100000 ) ;
SPECIALNETS 2 ;
- VPWR + USE POWER ;
- VGND + USE GROUND ;
END SPECIALNETS
END DESIGN
"""


def test_applies_only_to_rows_93_94_on_a_filled_librelane_profile():
    assert bound.applies("final_geometry_rc_and_pex", RCX, FILLED)
    assert bound.applies("final_electrical_analysis", STA, FILLED)
    assert not bound.applies("final_geometry_rc_and_pex", RCX, UNFILLED)
    assert not bound.applies("final_geometry_rc_and_pex", {"kind": "adapter", "adapter": "analog"}, FILLED)
    assert not bound.applies("final_geometry_rc_and_pex", {"kind": "adapter", "adapter": "physical_state",
                                                           "steps": ["OpenROAD.RCX"]}, FILLED)
    assert not bound.applies("final_electrical_analysis", RCX, FILLED)
    assert not bound.applies("candidate_parasitic_extraction", RCX, FILLED)
    assert not bound.applies("final_sdf_gate_level_replay", {"kind": "adapter", "adapter": "gls"}, FILLED)
    assert not bound.applies("final_geometry_rc_and_pex", RCX, None)


def test_routing_layers_and_their_gds_numbers():
    routing = bound.routing_layers(TLEF)
    assert routing == ["li1", "met1"]
    assert bound.gds_layer_numbers(MAP, routing) == {67: "li1", 68: "met1"}


def test_fill_becomes_ground_special_nets_in_the_def():
    text, per_layer = bound.def_with_ground_fill(DEF, [("met1", 1.0, 2.0, 3.0, 4.5), ("met1", 5, 5, 6, 6),
                                                       ("li1", 0.5, 0.5, 1.0, 1.0)])
    assert per_layer == {"met1": 2, "li1": 1}
    assert "SPECIALNETS 4 ;" in text
    assert "- __vibeic_fill_gnd_met1\n  + RECT met1 ( 1000 2000 ) ( 3000 4500 )" in text
    assert "+ RECT li1 ( 500 500 ) ( 1000 1000 )\n  + USE GROUND ;" in text
    assert text.index("__vibeic_fill_gnd_li1") < text.index("END SPECIALNETS")
    assert text.startswith(DEF[:DEF.index("SPECIALNETS")])


def test_layout_before_fill_is_the_seal_ring_rows_layout(tmp_path):
    gds = tmp_path / "sealed.gds"
    gds.write_text("x")
    row = tmp_path / "steps/seal_ring_and_die_identification"
    row.mkdir(parents=True)
    (row / "state_out.json").write_text(json.dumps({"gds": str(gds)}))
    assert bound.layout_before_fill(tmp_path) == str(gds)
    assert bound.layout_before_fill(tmp_path / "missing") is None


def test_grounded_fill_def_refuses_without_the_layout_before_fill(tmp_path):
    with pytest.raises(FileNotFoundError):
        bound.grounded_fill_def(tmp_path, {**FILLED, "def": str(tmp_path / "a.def")}, {}, tmp_path / "arm")


def test_arm_checks_repeat_only_measured_checks_with_the_same_limit():
    checks = [{"metric": "design__max_cap_violation__count__corner:*", "operator": "<=", "limit": 0},
              {"metric": "timing__hold_vio__count__corner:*", "operator": "<=", "limit": 0},
              {"metric": "never_measured", "operator": "<=", "limit": 3}]
    metrics = {"design__max_cap_violation__count__corner:max_ss": 0, "timing__hold_vio__count__corner:max_ss": 0,
               "fill_bound:never_measured": 1}
    repeated = bound.arm_checks(checks, metrics)
    assert [item["metric"] for item in repeated] == ["fill_bound:design__max_cap_violation__count__corner:*",
                                                    "fill_bound:timing__hold_vio__count__corner:*"]
    assert all(item["limit"] == 0 and item["operator"] == "<=" and item["arm"] == "grounded_fill" for item in repeated)


def _row(name):
    return next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == name)


def _finish(tmp_path, metrics, *, arm_metrics=None, arm_status="PASS"):
    row = _row("final_electrical_analysis")
    tool = {"kind": "librelane", "steps": ["OpenROAD.STAPostPNR"]}
    calls = [{"name": "OpenROAD.STAPostPNR", "ran": True, "exit_code": 0, "status": "PASS"}]
    native = engine.ToolResult(ran=True, exit_code=0, metrics=dict(metrics), reports=[], detail="",
                               native_steps=calls)
    if arm_metrics is not None:
        arm = engine.ToolResult(ran=True, exit_code=0, metrics=dict(arm_metrics), reports=[], detail="",
                                native_steps=[{**calls[0], "status": arm_status}])
        bound.merge_arm(native, arm)
    (tmp_path / "steps" / row["name"]).mkdir(parents=True, exist_ok=True)
    features = engine.design_features(Path("/nonexistent"), {"delivery_target": "shippable_gds"},
                                      engine.read_json(engine.TABLE))
    features.update(ic=False, physical=True, digital_physical=True, analog_physical=False, hard_ip=False)
    return engine.finish_step(tmp_path, row, tool, native, {}, features, elapsed=0.0, state=FILLED)


CLEAN = {"timing__setup_vio__count__corner:max_ss": 0, "timing__hold_vio__count__corner:max_ss": 0,
         "design__max_cap_violation__count__corner:max_ss": 0, "design__max_slew_violation__count__corner:max_ss": 0}


def test_both_arms_clean_pass_and_both_are_reported(tmp_path):
    result = _finish(tmp_path, CLEAN, arm_metrics=CLEAN)
    assert result["status"] == "PASS"
    arm = [item for item in result["metrics"] if item.get("arm") == "grounded_fill"]
    plain = [item for item in result["metrics"] if item.get("arm") != "grounded_fill"]
    assert len(arm) == len(plain) == 4
    assert {item["metric"] for item in arm} == {"fill_bound:" + item["metric"] for item in plain}
    assert bound.SENTENCE in result["detail"]
    assert "without the dummy metal fill" not in result["detail"]
    assert any(step["name"] == "OpenROAD.STAPostPNR (grounded fill)" for step in result["native_steps"])


def test_a_violation_in_the_fill_arm_fails_the_row_and_names_its_arm(tmp_path):
    result = _finish(tmp_path, CLEAN, arm_metrics={**CLEAN, "design__max_cap_violation__count__corner:max_ss": 4})
    assert result["status"] == "FAIL"
    failed = [item for item in result["metrics"] if item["status"] == "FAIL"]
    assert [(item["metric"], item["value"], item["limit"], item["arm"]) for item in failed] == [
        ("fill_bound:design__max_cap_violation__count__corner:max_ss", 4, 0, "grounded_fill")]


def test_a_fill_arm_that_did_not_measure_is_not_a_pass(tmp_path):
    result = _finish(tmp_path, CLEAN, arm_metrics={})
    assert result["status"] != "PASS"


def test_without_the_fill_arm_the_row_is_judged_as_before(tmp_path):
    result = _finish(tmp_path, {**CLEAN, "design__max_cap_violation__count__corner:max_ss": 0})
    assert result["status"] == "PASS"
    assert not any(str(item["metric"]).startswith("fill_bound:") for item in result["metrics"])
    assert bound.SENTENCE not in result["detail"]


def test_native_chain_runs_the_arm_on_grounded_fill_and_keeps_the_no_fill_state(tmp_path, monkeypatch):
    pytest.importorskip("librelane", reason="NativeChain State overrides need LibreLane")
    from librelane.state import DesignFormat, State
    chain = engine.NativeChain(tmp_path, {"delivery_target": "gds"})
    kept = State({DesignFormat.DEF: str(tmp_path / "routed.def"), DesignFormat.GDS: FILLED["gds"]})
    chain.state = kept
    fill_def = tmp_path / "grounded_fill.def"
    monkeypatch.setattr(bound, "grounded_fill_def",
                        lambda project, state, config, directory: (directory.mkdir(parents=True, exist_ok=True)
                                                                   or fill_def, {"rectangles": 7}))
    seen = {}

    def fake_execute(directory, tool):
        seen["def"], seen["tool"], seen["directory"] = chain.state[DesignFormat.DEF], tool, directory
        return engine.ToolResult(ran=True, exit_code=0, metrics={"m": 1}, reports=[], detail="",
                                 native_steps=[{"name": "OpenROAD.RCX", "ran": True, "exit_code": 0, "status": "PASS"}])

    monkeypatch.setattr(chain, "execute", fake_execute)
    result = engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="", native_steps=[])
    directory = tmp_path / "steps/final_geometry_rc_and_pex"
    chain.measure_fill_arm(directory, RCX, result)
    assert seen["def"] == str(fill_def) and seen["tool"]["fill_arm"] is True
    assert seen["directory"] == directory / "grounded_fill"
    assert chain.state is kept
    assert result.metrics == {"fill_bound:m": 1}
    assert [step["name"] for step in result.native_steps] == ["KLayout fill-shape difference (grounded fill)",
                                                             "OpenROAD.RCX (grounded fill)"]
