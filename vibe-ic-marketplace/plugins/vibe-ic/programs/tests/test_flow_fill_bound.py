"""Two-sided fill bound for rows 93/94 (leader ruling 2026-12-02).

When metal_density_fill added fill, Step 93 also extracts the layout with that fill as grounded metal and
Step 94 runs its own native steps, timing readers and checks, same limits, on both parasitic sets; the
row passes only if both pass. Without fill nothing changes.
"""
import json
from pathlib import Path

import pytest

import flow_engine as engine
import flow_fill_bound as bound
import flow_native_timing
import timing_corner_coverage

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
NETS 0 ;
END NETS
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


def _cells(boxes):
    return {(x, y) for x1, y1, x2, y2 in boxes for x in range(x1, x2) for y in range(y1, y2)}


@pytest.mark.parametrize("box", [(0, 0, 5, 3), (10, 20, 305, 315), (0, 0, 1, 3), (0, 0, 3, 1), (0, 0, 4, 3), (0, 0, 2, 2)])
def test_storable_boxes_cover_exactly_and_each_box_is_storable(box):
    pieces = bound.storable_boxes(*box)
    assert pieces
    assert _cells(pieces) == _cells([box])
    assert all(not ((x2 - x1) % 2 and (y2 - y1) % 2) for x1, y1, x2, y2 in pieces)
    if not ((box[2] - box[0]) % 2 and (box[3] - box[1]) % 2):
        assert pieces == [box]


def test_a_one_unit_square_cannot_be_stored():
    assert bound.storable_boxes(0, 0, 1, 1) == []


def test_fill_becomes_ground_special_nets_and_odd_boxes_are_covered_exactly():
    text, summary = bound.def_with_ground_fill(DEF, [("met1", 1.0, 2.0, 3.0, 4.5), ("met1", 0.005, 0.005, 0.300, 0.300),
                                                     ("li1", 0.5, 0.5, 1.0, 1.0)])
    assert summary["boxes"] == {"met1": 4, "li1": 1}
    assert summary["odd_by_odd_covered"] == 1 and summary["unstorable"] == 0 and summary["outside_die"] == 0
    assert "SPECIALNETS 4 ;" in text
    assert "- __vibeic_fill_gnd_met1\n  + RECT met1 ( 1000 2000 ) ( 3000 4500 )" in text
    assert "+ RECT li1 ( 500 500 ) ( 1000 1000 )\n  + USE GROUND ;" in text
    assert text.index("__vibeic_fill_gnd_li1") < text.index("END SPECIALNETS") < text.index("NETS 0 ;")


def test_fill_outside_the_die_is_counted_and_a_def_without_special_nets_gets_them_before_nets():
    plain = DEF.replace("SPECIALNETS 2 ;\n- VPWR + USE POWER ;\n- VGND + USE GROUND ;\nEND SPECIALNETS\n", "")
    text, summary = bound.def_with_ground_fill(plain, [("met1", 1, 1, 2, 2), ("met1", 99, 99, 101, 101)])
    assert summary["outside_die"] == 1
    assert text.index("SPECIALNETS 1 ;") < text.index("\nNETS 0 ;")


def _rcx_logs(tmp_path, plain, arm, ignored=0):
    row = tmp_path / "steps/final_geometry_rc_and_pex"
    for corner in ("nom", "max"):
        (row / "openroad_rcx" / corner).mkdir(parents=True, exist_ok=True)
        (row / "openroad_rcx" / corner / "rcx.log").write_text(f"[INFO RCX-0442] 99% of {plain} wires extracted\n")
        (row / "grounded_fill/openroad_rcx" / corner).mkdir(parents=True, exist_ok=True)
        (row / "grounded_fill/openroad_rcx" / corner / "rcx.log").write_text(
            "[WARNING ODB-0465] Ignored RECT with invalid dimensions\n" * ignored
            + f"[INFO RCX-0442] 100% of {arm} wires extracted\n")
    return row


def test_held_boxes_equal_written_boxes(tmp_path):
    assert bound.held_problem(_rcx_logs(tmp_path, 100, 150), 50) is None


def test_boxes_the_database_dropped_make_the_arm_not_measured(tmp_path):
    problem = bound.held_problem(_rcx_logs(tmp_path, 100, 147, ignored=3), 50)
    assert "50 fill boxes written, 47 held" in problem and "3 ignored (ODB-0465)" in problem


RECTS = [("met1", 1, 1, 2, 2), ("met1", 3, 3, 4, 4), ("met2", 1, 1, 2, 2)]


def test_fill_position_is_measured_against_routed_metal_in_the_def():
    good = {"rects_per_layer": {"met1": 2, "met2": 1}, "def_overlap": {"met1": 0, "met2": 0}, "def_shapes_read": 10}
    bound.position_problem(RECTS, good)
    with pytest.raises(ValueError, match="overlapping routed metal"):
        bound.position_problem(RECTS, {**good, "def_overlap": {"met1": 3, "met2": 0}})
    with pytest.raises(ValueError, match="differ from those KLayout wrote"):
        bound.position_problem(RECTS, {**good, "rects_per_layer": {"met1": 2, "met2": 2}})
    with pytest.raises(ValueError, match="not measured"):
        bound.position_problem(RECTS, {key: value for key, value in good.items() if key != "def_overlap"})
    with pytest.raises(ValueError, match="no routed shape"):
        bound.position_problem(RECTS, {**good, "def_shapes_read": 0})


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


def test_arm_checks_repeat_each_measured_metric_by_name():
    observed = [{"metric": "design__max_cap_violation__count__corner:max_ss", "operator": "<=", "limit": 0,
                 "value": 0, "status": "PASS"},
                {"metric": "timing__hold_vio__count__mode:scan_shift__corner:max_ss", "operator": "<=", "limit": 0,
                 "value": 1, "status": "FAIL"},
                {"metric": "never_measured", "operator": "<=", "limit": 3, "value": None, "status": "NOT_MEASURED"},
                {"metric": "thermal__hottest", "operator": "<=", "limit": 125, "value": 85, "status": "PASS"}]
    metrics = {"design__max_cap_violation__count__corner:max_ss": 0,
               "timing__hold_vio__count__mode:scan_shift__corner:max_ss": 1, "thermal__hottest": 85}
    repeated = bound.arm_checks(observed, metrics, independent={"thermal__hottest"})
    assert [item["metric"] for item in repeated] == [
        "fill_bound:design__max_cap_violation__count__corner:max_ss",
        "fill_bound:timing__hold_vio__count__mode:scan_shift__corner:max_ss"]
    assert all(item["limit"] == 0 and item["operator"] == "<=" and item["arm"] == "grounded_fill"
               and "value" not in item and "status" not in item for item in repeated)


# --- finish_step through the row's real report readers ------------------------------------------------------

CORNERS = ("nom_tt", "max_ss")
MODES = ("functional", "scan_shift", "scan_capture")
GATED = ("timing__setup_vio__count", "timing__hold_vio__count",
         "design__max_slew_violation__count", "design__max_cap_violation__count")
STA_METRICS = {f"{metric}__corner:{corner}": 0 for metric in GATED for corner in CORNERS}


def _row(name):
    return next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == name)


def _features():
    features = engine.design_features(Path("/nonexistent"), {"delivery_target": "shippable_gds"},
                                      engine.read_json(engine.TABLE))
    features.update(ic=False, physical=True, digital_physical=True, analog_physical=False, hard_ip=False,
                    requires_scan=True)
    return features


@pytest.fixture
def readers(monkeypatch):
    """The row's own reader list, with the mode-scene reader answering from the folder it is given."""
    seen, values = [], {}

    def scenes(directory, config, *, project=None):
        directory = Path(directory)
        seen.append(directory)
        arm = bound.ARM_DIRECTORY in directory.parts
        modes = values.get("arm_modes", MODES) if arm else MODES
        hold = values.get("arm_hold", 0) if arm else 0
        return {"metrics": {f"{metric}__mode:{mode}__corner:{corner}": (hold if "hold" in metric else 0)
                            for metric in GATED for mode in modes for corner in CORNERS},
                "native_steps": [{"name": f"OpenROAD.STAPostPNR[{mode}]", "ran": True, "exit_code": 0,
                                  "status": "PASS"} for mode in modes]}

    monkeypatch.setattr(flow_native_timing, "test_mode_scenes", scenes)
    monkeypatch.setattr(flow_native_timing, "hot_carrier_observation", lambda *a, **k: {})
    monkeypatch.setattr(timing_corner_coverage, "corner_report", lambda *a, **k: {})
    import flow_thermal
    monkeypatch.setattr(flow_thermal, "report", lambda *a, **k: {})
    return seen, values


def _finish(tmp_path, *, arm_metrics=None, arm_status="PASS"):
    row = _row("final_electrical_analysis")
    tool = engine.choose_tool(row["tool"], _features())
    assert any(reader["reader"] == "flow_native_timing.test_mode_scenes" for reader in tool["report_readers"])
    calls = [{"name": "OpenROAD.STAPostPNR", "ran": True, "exit_code": 0, "status": "PASS"}]
    native = engine.ToolResult(ran=True, exit_code=0, metrics=dict(STA_METRICS), reports=[], detail="",
                               native_steps=list(calls))
    if arm_metrics is not None:
        arm = engine.ToolResult(ran=True, exit_code=0, metrics=dict(arm_metrics), reports=[], detail="",
                                native_steps=[{**calls[0], "status": arm_status}])
        bound.merge_arm(native, arm)
    (tmp_path / "steps" / row["name"]).mkdir(parents=True, exist_ok=True)
    return engine.finish_step(tmp_path, row, tool, native, {}, _features(), elapsed=0.0, state=FILLED)


def test_mode_scenes_are_timed_and_judged_on_the_fill_arm(tmp_path, readers):
    seen, _ = readers
    result = _finish(tmp_path, arm_metrics=STA_METRICS)
    assert result["status"] == "PASS"
    assert any(bound.ARM_DIRECTORY in path.parts for path in seen)
    arm_modes = {item["metric"] for item in result["metrics"] if item.get("arm") == bound.ARM and "__mode:" in item["metric"]}
    plain_modes = {item["metric"] for item in result["metrics"] if item.get("arm") != bound.ARM and "__mode:" in item["metric"]}
    assert len(plain_modes) == len(MODES) * len(CORNERS) * len(GATED)
    assert arm_modes == {"fill_bound:" + name for name in plain_modes}
    assert bound.SENTENCE in result["detail"]


def test_a_mode_the_fill_arm_did_not_time_is_not_measured_by_name(tmp_path, readers):
    _, values = readers
    values["arm_modes"] = ("functional", "scan_capture")
    result = _finish(tmp_path, arm_metrics=STA_METRICS)
    assert result["status"] == "NOT_MEASURED"
    missing = {item["metric"] for item in result["metrics"] if item["status"] == "NOT_MEASURED"}
    assert "fill_bound:timing__hold_vio__count__mode:scan_shift__corner:max_ss" in missing
    assert not any("functional" in name for name in missing)


def test_a_scan_shift_violation_on_the_fill_arm_fails_the_row_and_names_its_arm(tmp_path, readers):
    _, values = readers
    values["arm_hold"] = 2
    result = _finish(tmp_path, arm_metrics=STA_METRICS)
    assert result["status"] == "FAIL"
    failed = {(item["metric"], item["arm"]) for item in result["metrics"] if item["status"] == "FAIL"}
    assert ("fill_bound:timing__hold_vio__count__mode:scan_shift__corner:max_ss", "grounded_fill") in failed


def test_a_corner_the_fill_arm_did_not_time_is_not_measured_by_name(tmp_path, readers):
    arm = {key: value for key, value in STA_METRICS.items() if not key.endswith("corner:max_ss")}
    result = _finish(tmp_path, arm_metrics=arm)
    assert result["status"] == "NOT_MEASURED"
    assert "fill_bound:design__max_cap_violation__count__corner:max_ss" in {
        item["metric"] for item in result["metrics"] if item["status"] == "NOT_MEASURED"}


def test_a_max_cap_violation_on_the_fill_arm_fails_the_row(tmp_path, readers):
    result = _finish(tmp_path, arm_metrics={**STA_METRICS, "design__max_cap_violation__count__corner:max_ss": 4})
    assert result["status"] == "FAIL"
    failed = [item for item in result["metrics"] if item["status"] == "FAIL"]
    assert [(item["metric"], item["value"], item["limit"]) for item in failed] == [
        ("fill_bound:design__max_cap_violation__count__corner:max_ss", 4, 0)]


def test_without_the_fill_arm_the_row_is_judged_as_before(tmp_path, readers):
    seen, _ = readers
    result = _finish(tmp_path)
    assert result["status"] == "PASS"
    assert not any(str(item["metric"]).startswith("fill_bound:") for item in result["metrics"])
    assert bound.SENTENCE not in result["detail"]
    assert not any(bound.ARM_DIRECTORY in path.parts for path in seen)


def test_an_arm_that_did_not_measure_does_not_claim_the_bound(tmp_path, readers):
    result = _finish(tmp_path, arm_metrics={}, arm_status="NOT_MEASURED")
    assert result["status"] != "PASS"
    assert bound.SENTENCE not in result["detail"]


# --- stale arms -----------------------------------------------------------------------------------------------

def _old_arm(tmp_path):
    arm = tmp_path / "steps/final_geometry_rc_and_pex/grounded_fill"
    arm.mkdir(parents=True)
    (arm / "state_out.json").write_text(json.dumps({"spef": {"nom_*": "/old/layout.spef"}}))
    return arm


def test_a_failed_fill_difference_clears_the_old_arm_and_row_94_never_times_it(tmp_path, monkeypatch):
    arm = _old_arm(tmp_path)
    chain = engine.NativeChain(tmp_path, {"delivery_target": "gds"})
    chain.state = dict(FILLED)
    chain.fill_arm_extracted_here = True

    def fails(*args, **kwargs):
        raise ValueError("KLayout fill-shape difference failed (exit 1)")

    monkeypatch.setattr(bound, "grounded_fill_def", fails)
    monkeypatch.setattr(chain, "execute", lambda *a, **k: pytest.fail("no arm may run"))
    extraction = engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="", native_steps=[])
    chain.measure_fill_arm(tmp_path / "steps/final_geometry_rc_and_pex", RCX, extraction, {})
    assert not arm.exists()
    assert extraction.native_steps[-1]["status"] == "NOT_MEASURED"
    timing = engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="", native_steps=[])
    _old_arm(tmp_path)  # even if an old arm were still on disk
    chain.measure_fill_arm(tmp_path / "steps/final_electrical_analysis", STA, timing, {})
    assert timing.native_steps[-1]["status"] == "NOT_MEASURED"
    assert "no grounded-fill parasitics for this run" in timing.native_steps[-1]["detail"]


def test_a_resumed_timing_row_reads_only_the_arm_row_93_left(tmp_path):
    chain = engine.NativeChain(tmp_path, {"delivery_target": "gds"})
    assert bound.bound_spefs(tmp_path) is None
    _old_arm(tmp_path)
    assert bound.bound_spefs(tmp_path) == {"nom_*": "/old/layout.spef"}
    bound.clear(tmp_path / "steps/final_geometry_rc_and_pex")
    assert bound.bound_spefs(tmp_path) is None
    assert chain.fill_arm_extracted_here is False


def test_native_chain_runs_the_arm_on_grounded_fill_and_keeps_the_no_fill_state(tmp_path, monkeypatch):
    pytest.importorskip("librelane", reason="NativeChain State overrides need LibreLane")
    from librelane.state import DesignFormat, State
    chain = engine.NativeChain(tmp_path, {"delivery_target": "gds"})
    from librelane.common import Path as NativePath
    for name in ("routed.def", "chip.gds", "arm.spef"):
        (tmp_path / name).write_text("x")
    filled_gds = tmp_path / "steps/metal_density_fill/klayout_filler/chip.gds"
    filled_gds.parent.mkdir(parents=True)
    filled_gds.write_text("x")
    kept = State({DesignFormat.DEF: NativePath(str(tmp_path / "routed.def")),
                  DesignFormat.GDS: NativePath(str(filled_gds))}, metrics={"no_fill_only": 1})
    kept.validate()
    chain.state = kept
    # What NativeChain.execute does when the extraction row starts in this chain (execute is faked below).
    chain.fill_arm_spefs, chain.fill_arm_extracted_here = None, True
    fill_def = tmp_path / "grounded_fill.def"
    fill_def.write_text("x")
    summary = {"rectangles": 7, "boxes": {"met1": 7}, "odd_by_odd_covered": 0, "unmapped_added": {}, "removed": 0}
    monkeypatch.setattr(bound, "grounded_fill_def",
                        lambda project, state, config, directory: (directory.mkdir(parents=True, exist_ok=True)
                                                                   or fill_def, summary))
    monkeypatch.setattr(bound, "held_problem", lambda directory, written: None)
    seen = {}

    def fake_execute(directory, tool):
        chain.state.validate()  # the State the arm's native steps receive must be a valid LibreLane State
        seen["def"], seen["metrics"] = chain.state[DesignFormat.DEF], dict(chain.state.metrics)
        seen["tool"], seen["directory"] = tool, directory
        chain.state = State(chain.state, overrides={DesignFormat.SPEF: {"nom_*": NativePath(str(tmp_path / "arm.spef"))}})
        return engine.ToolResult(ran=True, exit_code=0, metrics={"m": 1}, reports=[], detail="",
                                 native_steps=[{"name": "OpenROAD.RCX", "ran": True, "exit_code": 0, "status": "PASS"}])

    monkeypatch.setattr(chain, "execute", fake_execute)
    result = engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="", native_steps=[])
    directory = tmp_path / "steps/final_geometry_rc_and_pex"
    chain.measure_fill_arm(directory, RCX, result, {})
    assert seen["def"] == str(fill_def) and isinstance(seen["def"], NativePath)
    assert seen["tool"]["fill_arm"] is True and seen["metrics"] == {}
    assert seen["directory"] == directory / "grounded_fill"
    assert chain.state is kept
    assert result.metrics == {"fill_bound:m": 1}
    assert chain.fill_arm_spefs == {"nom_*": str(tmp_path / "arm.spef")}

    # Row 94 of the same chain times exactly that arm, with a valid State.
    timing_seen = {}

    def timing_execute(directory, tool):
        chain.state.validate()
        timing_seen["spef"] = dict(chain.state[DesignFormat.SPEF])
        return engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="", native_steps=[])

    monkeypatch.setattr(chain, "execute", timing_execute)
    timing = engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="", native_steps=[])
    chain.measure_fill_arm(tmp_path / "steps/final_electrical_analysis", STA, timing, {})
    assert timing_seen["spef"] == {"nom_*": str(tmp_path / "arm.spef")}
