"""The public guidance identifies the shipped report and the native runtime."""
from pathlib import Path

import flow_engine_frontend

PLUGIN = Path(__file__).resolve().parents[2]


def test_phase1_review_handoff_names_the_shipped_coverage_report():
    runner = (PLUGIN / "programs/phase1_doc_one_shot_runner.py").read_text()
    handoff = runner.split('print("=== AI deep-review handoff ===")')[1].split("#", 1)[0]
    assert "extraction_coverage_report.json" in handoff
    assert "phase1_doc_input_completeness_check.py" not in handoff
    skill = (PLUGIN / "skills/phase1-completeness-deep-review/SKILL.md").read_text()
    assert "reports/phase1/extraction_coverage_report.json" in skill
    assert "phase1_input_vs_generated_completeness.json" not in skill


def test_public_help_identifies_the_librelane_python_requirement():
    help_text = " ".join(flow_engine_frontend.PUBLIC_PARSER.format_help().split())
    assert "PDK library deck and tool-use qualification" in help_text
    assert "LibreLane installed" in help_text
    assert "PDK_ROOT" in help_text
