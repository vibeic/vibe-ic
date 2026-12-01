"""Row-detail disclosures: Magic.DRC's pre-verified cells (row 40) and final extraction without dummy fill (rows 93-98)."""
import pytest

import flow_engine as engine
from flow_engine import preverified_drc_disclosure


def test_sentence_states_the_tools_own_numbers_and_references():
    metrics = {"magic__drc_error__count": 37, "magic__drc_preverified_cell__count": 615,
               "magic__drc_preverified_mismatch__count": 0, "magic__drc_preverified_suppressed__count": 150928}
    config = {"MAGIC_DRC_PREVERIFIED_GDS": ["/pdk/sky130A/libs.ref/sky130_fd_io/gds/sky130_ef_io.gds",
                                            "/pdk/sky130A/libs.ref/sky130_fd_io/gds/sky130_fd_io.gds"]}
    assert preverified_drc_disclosure(metrics, config) == (
        "Magic.DRC read 615 cells as pre-verified (geometry-identical to sky130_ef_io.gds, sky130_fd_io.gds; "
        "0 differing cells checked in full); 150928 markers inside them are not reported "
        "(foundry signoff, owner ruling 2026-11-15/16).")


def test_no_sentence_without_the_preverified_metrics():
    assert preverified_drc_disclosure({"magic__drc_error__count": 150965}, {"MAGIC_DRC_PREVERIFIED_GDS": ["a.gds"]}) == ""
    assert preverified_drc_disclosure({}, {}) == ""
    assert preverified_drc_disclosure(None, None) == ""


def test_a_mismatch_is_named_and_a_missing_suppressed_count_is_not_invented():
    text = preverified_drc_disclosure({"magic__drc_preverified_cell__count": 614,
                                       "magic__drc_preverified_mismatch__count": 1}, {})
    assert "614 cells as pre-verified" in text and "1 differing cells checked in full" in text
    assert "the pre-verified reference GDS" in text
    assert "markers inside them are not reported" in text and "None" not in text


# Final RC/timing rows say when their extraction has no dummy metal fill.
#
# metal_density_fill adds its fill to the GDS view only; OpenRCX extracts the routed DEF, so rows
# 93, 94, 96 and the timed replay of 98 are measured without that fill. The row detail says so only
# when the State's GDS is the layout metal_density_fill wrote. Text only: status and checks are unchanged.

ROWS = ["final_geometry_rc_and_pex", "final_electrical_analysis",
        "final_sdf_gate_level_replay", "final_test_pattern_replay"]
FILLED = {
    # gf180mcuD: the PDK KLayout runset output.
    "klayout": "/work/project/steps/metal_density_fill/klayout_filler/chip_top_chip.gds",
    # sky130A: the PDK Magic fill merged by the density top-up.
    "magic": "/work/project/steps/metal_density_fill/vibeic_densitytopup/checked/chip_top_chip.gds",
}
UNFILLED = {
    # Density passed without fill: the State keeps the seal-ring layout.
    "no_fill_needed": "/work/project/steps/seal_ring_and_die_identification/klayout_sealring/chip_top_chip.gds",
    # Hard-IP profile: metal_density_fill is a report of stream_out and adds nothing.
    "hard_ip": "/work/project/steps/stream_out/klayout_streamout/chip_top_chip.klayout.gds",
}
SENTENCE = "without the dummy metal fill that metal_density_fill added to the GDS"


def _row(name):
    return next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == name)


def test_the_disclosed_rows_exist_in_the_table():
    names = {row["name"] for row in engine.read_json(engine.TABLE)["steps"]}
    assert engine.FILL_BLIND_EXTRACTION_ROWS == set(ROWS) <= names


@pytest.mark.parametrize("name", ROWS)
@pytest.mark.parametrize("gds", sorted(FILLED.values()))
def test_sentence_on_a_filled_profile(name, gds):
    assert SENTENCE in engine.fill_extraction_disclosure(name, {"gds": gds}, {"kind": "librelane"})


@pytest.mark.parametrize("name", ROWS)
@pytest.mark.parametrize("gds", sorted(UNFILLED.values()) + [None])
def test_no_sentence_on_a_profile_without_fill(name, gds):
    assert engine.fill_extraction_disclosure(name, {"gds": gds}, {"kind": "librelane"}) == ""


def test_no_sentence_on_other_rows_the_analog_adapter_or_without_state():
    gds = {"gds": FILLED["klayout"]}
    assert engine.fill_extraction_disclosure("candidate_parasitic_extraction", gds) == ""
    assert engine.fill_extraction_disclosure("metal_density_fill", gds) == ""
    assert engine.fill_extraction_disclosure(ROWS[0], gds, {"kind": "adapter", "adapter": "analog"}) == ""
    assert engine.fill_extraction_disclosure(ROWS[0], None) == ""


def _finish(tmp_path, gds):
    row = _row("final_geometry_rc_and_pex")
    tool = {"kind": "librelane", "steps": ["OpenROAD.RCX"]}
    native = engine.ToolResult(ran=True, exit_code=0, metrics={}, reports=[], detail="",
                               native_steps=[{"name": "OpenROAD.RCX", "ran": True, "exit_code": 0,
                                              "status": "PASS"}])
    (tmp_path / "steps" / row["name"]).mkdir(parents=True, exist_ok=True)
    return engine.finish_step(tmp_path, row, tool, native, {}, {"physical": True}, elapsed=0.0,
                              state={"gds": gds})


def test_finish_step_adds_the_line_only_on_the_filled_layout_and_keeps_the_verdict(tmp_path):
    filled = _finish(tmp_path / "filled", FILLED["klayout"])
    unfilled = _finish(tmp_path / "unfilled", UNFILLED["no_fill_needed"])
    assert SENTENCE in filled["detail"]
    assert SENTENCE not in unfilled["detail"]
    assert filled["status"] == unfilled["status"]
    assert filled["metrics"] == unfilled["metrics"]
