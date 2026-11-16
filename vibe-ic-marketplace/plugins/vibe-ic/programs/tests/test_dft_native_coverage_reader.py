"""Structural exclusion estimates do not replace native Fault coverage."""
import pytest

import dft_atpg_coverage_check as gate
from test_issue603_dft_test_coverage import tc, WIDE_FRAME, WF_COVERAGE, LIBERTY


@pytest.mark.parametrize("native,estimate,target,exit_code,expected", [
    (60, 100, 80, 0, "FAIL"),
    (90, 50, 80, 0, "PASS"),
    (80, 100, 80, 0, "PASS"),
    (None, 100, 80, 0, "NOT_MEASURED"),
    (99, 100, 80, 1, "FAIL"),
])
def test_only_native_coverage_decides(native, estimate, target, exit_code, expected):
    report = {"test_coverage_pct": estimate, "atpg_exit": exit_code}
    if native is not None:
        report["coverage_pct"] = native
    result = gate.evaluate(report, None, target)
    assert result["verdict"] == expected
    assert result["measured_is_test_coverage"] is False
    if native is not None:
        assert result["measured_coverage_pct"] == native


@pytest.mark.parametrize("target,expected", [(80, "FAIL"), (33.33332, "PASS"),
                                             (33.33334, "FAIL")])
def test_real_structural_helper_keeps_native_ratio_authoritative(tmp_path, target, expected):
    net, coverage, library = [tmp_path / name for name in ("cut.v", "coverage.yml", "cells.lib")]
    net.write_text(WIDE_FRAME)
    # Four detections in twelve native polarity faults; the unused frame is
    # structurally excluded by the helper, not classified redundant by Fault.
    coverage.write_text(WF_COVERAGE.replace("4.0e-1", repr(4 / 12)))
    library.write_text(LIBERTY)
    report = tc.compute(net, coverage, [str(library)])
    assert report["test_coverage_pct"] == 100
    assert report["untestable_faults_excluded"] == 8
    result = gate.evaluate(report, None, target)
    assert result["verdict"] == expected
    assert result["measured_source"] == "fault_reported_ratio_pct"
    assert result["measured_is_test_coverage"] is False
    assert report["fault_reported_ratio_pct"] == (4 / 12) * 100
    assert report["raw_coverage_pct"] == (4 / 12) * 100
