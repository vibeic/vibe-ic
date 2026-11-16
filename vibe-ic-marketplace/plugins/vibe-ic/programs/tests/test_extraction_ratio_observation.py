"""Literal match percentage has no undeclared acceptance floor."""
import json

import pytest

import phase1_doc_one_shot_runner as producer
from test_layer_demand_zero_needs_evidence import _coverage_project


@pytest.mark.parametrize("text,expected_pct", [("0xAB 0xCD", 50.0), ("0xCD", 0.0), ("0xAB", 100.0)])
def test_literal_ratio_is_observed_at_any_value(tmp_path, text, expected_pct):
    project = _coverage_project(tmp_path, with_input_docs=True)
    pct, report = producer.emit_coverage_report(project, {"spec": text}, [])
    assert pct == expected_pct
    assert report["overall"]["pct"] == expected_pct
    assert report["overall"]["status"] == "PASS"
    assert report["overall"]["target_pct"] is None
    assert report["overall"]["percentage_role"] == "observation"
    assert report["overall"]["missing_document_targets"] == ["literal_extraction_coverage_pct"]
    markdown = producer._pl.report_path(project, "extraction_coverage_report.md").read_text()
    assert "target ≥80%" not in markdown
    assert "percentage is an observation" in markdown


def test_low_literal_ratio_does_not_hide_an_unexamined_layer(tmp_path):
    project = _coverage_project(tmp_path, with_input_docs=False)
    pct, report = producer.emit_coverage_report(project, {"spec": "0xCD"}, [])
    assert pct == 0
    assert report["overall"]["layers_zero_unexamined"] == ["L21_POWER_INTENT"]
    assert report["overall"]["status"] == "INCOMPLETE_ZERO_UNEXAMINED"
