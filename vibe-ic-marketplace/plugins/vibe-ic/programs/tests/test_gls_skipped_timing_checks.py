"""Icarus skips conditioned $setuphold/$recrem declarations (sky130 cell and pad models); the GLS row names them."""
import pytest

from flow_native_verification import _skipped_timing_check_note, skipped_conditioned_timing_checks

SKY130 = "/pdk/sky130_fd_sc_hd.v"
LOG = (f"{SKY130}:1160: warning: Choosing typ expression.\n"
       f"{SKY130}:50842: warning: $setuphold timestamp/timecheck conditions are not currently supported; skipping this timing check.\n"
       f"{SKY130}:50843: warning: $setuphold timestamp/timecheck conditions are not currently supported; skipping this timing check.\n"
       f"{SKY130}:50842: warning: $setuphold timestamp/timecheck conditions are not currently supported; skipping this timing check.\n"
       "/pdk/sky130_fd_io.v:6384: warning: $recrem timestamp/timecheck conditions are not currently supported; skipping this timing check.\n")


def test_skipped_declarations_are_named_once_and_every_warning_is_counted():
    found = skipped_conditioned_timing_checks(LOG)
    assert found["warnings"] == 4
    assert found["declarations"] == ["/pdk/sky130_fd_io.v:6384 $recrem",
                                     f"{SKY130}:50842 $setuphold", f"{SKY130}:50843 $setuphold"]


def test_no_skipped_check_leaves_the_row_unchanged():
    assert skipped_conditioned_timing_checks("compile ok\n") is None
    assert _skipped_timing_check_note([{"status": "PASS"}]) == ""


@pytest.mark.parametrize("ending", ["\n", "\r\n", ""])
def test_skipped_check_preserves_colons_in_the_model_path(ending):
    model = "/work/models/rev:12: warning: gf180:slow.v"
    diagnostic = ("warning: $setuphold timestamp/timecheck conditions are not "
                  "currently supported; skipping this timing check.")
    log = f"unrelated output\n{model}:34: {diagnostic}{ending}"
    assert skipped_conditioned_timing_checks(log) == {
        "warnings": 1,
        "declarations": [f"{model}:34 $setuphold"],
    }


def test_row_note_names_the_skipped_declarations():
    note = _skipped_timing_check_note([{"skipped_conditioned_timing_checks": skipped_conditioned_timing_checks(LOG)}])
    assert "did not evaluate 3 timing-check declarations" in note and "50843 $setuphold" in note


def test_native_timing_summary_fails_closed_for_incomplete_populations():
    from flow_native_verification import gls_dynamic_timing

    for transcript in (
        "", "TCHK SUMMARY: built=2 exec", "TCHK SUMMARY: built=0 executed=0\n",
        "TCHK SUMMARY: built=1 executed=2\n",
        "TCHK SUMMARY: built=1 executed=1\nTCHK SUMMARY: built=2 executed=2\n",
        "TCHK SUMMARY: built=1 executed=1\nTCHK SUMMARY: built=2 exec",
    ):
        assert gls_dynamic_timing(transcript, 0, required=True, compile_failed=False)["status"] == "NOT_MEASURED"
    observed = gls_dynamic_timing("TCHK SUMMARY: built=2 executed=2\n", 0, required=True, compile_failed=False)
    assert (observed["status"], observed["built"], observed["executed"]) == ("OBSERVED", 2, 2)
    skipped = gls_dynamic_timing("TCHK SUMMARY: built=2 executed=2\n", 1, required=True, compile_failed=False)
    assert skipped["reason"] == "gls_timing_checks_skipped"
