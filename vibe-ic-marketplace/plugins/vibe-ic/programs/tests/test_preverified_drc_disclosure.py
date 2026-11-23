"""Row detail discloses Magic.DRC's pre-verified cells from LibreLane's own metrics (row 40)."""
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
