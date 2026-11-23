"""Icarus skips conditioned $setuphold/$recrem declarations (sky130 cell and pad models); the GLS row names them."""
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


def test_row_note_names_the_skipped_declarations():
    note = _skipped_timing_check_note([{"skipped_conditioned_timing_checks": skipped_conditioned_timing_checks(LOG)}])
    assert "did not evaluate 3 timing-check declarations" in note and "50843 $setuphold" in note
