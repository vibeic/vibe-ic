"""The consumer must identify a plugin-computed tolerance honestly."""
import pytest

import path_spice_tool as pst
import spice_correlation_check as sc


@pytest.mark.parametrize("verdict,kind,passed", [
    ("PASS", "CORRELATED", True), ("FAIL", "MISMATCH", False),
])
def test_current_consumer_labels_plugin_tolerance(tmp_path, monkeypatch, verdict, kind, passed):
    from test_spice_declared_period import declare
    declare(tmp_path, 2.0 if passed else 1.0)
    reports = sc._pl.reports_dir(tmp_path) / "phase3"
    reports.mkdir(parents=True)
    (reports / "spice_correlation.current.json").write_text("{}")
    row = {"status": "MEASURED", "sta_ns": 1.0, "spice_ns": 1.02,
           "tolerance_pct": 7.5, "verdict": kind}
    product = {"verdict": verdict, "detail": {"ngspice": {"base": {"paths": [row]}}}}
    monkeypatch.setattr(pst, "validate_current_step30", lambda project: product)
    monkeypatch.setattr(sc, "check_analog_coverage", lambda project, findings: {})
    result = sc.run_audit(tmp_path)
    finding, = [f for f in result.findings if f.rule == "SPICE_STA_" + kind]
    assert "plugin-derived Liberty-grid tolerance=7.5%" in finding.message
    assert "native tolerance=" not in finding.message
    assert result.passed is passed
    assert finding.severity == "INFO"
