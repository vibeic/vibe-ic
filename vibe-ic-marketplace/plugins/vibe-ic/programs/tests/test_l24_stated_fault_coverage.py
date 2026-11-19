"""Program first: L24 reads production fault-coverage floors the documents state plainly."""
import json

import l24_fault_coverage as l24
import pytest
from test_production_replay_without_scan import REVIEW_DOCUMENTS

SIGNOFF = """# Signoff requirements

## Production test

- This revision has no scan chain and no DFT insertion is requested.
- Stuck-at fault test coverage of the test set applied to every delivered die: at least 98 %, counted as test coverage (detected faults divided by modeled faults minus undetectable faults).
  In this revision that test set is the functional pattern set; its coverage is measured by fault-grading those patterns.
  Basis: AEC-Q100-007 Rev-B 6.2.2 (stuck-at test coverage of the test set used for all parts delivered) and 3.13 (test coverage).
- Transition-fault test coverage: reported, no coverage target.
- Path-delay and small-delay fault coverage: no coverage target.
"""


def _project(tmp_path, text, name="signoff_requirements.md"):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / name).write_text(text)
    return tmp_path


def test_stated_floor_and_explicit_none_are_read_with_line_citations(tmp_path):
    project = _project(tmp_path, SIGNOFF)
    targets = l24.reviewed_targets(project)
    assert targets["stuck_at"]["declaration"] == "STATED" and targets["stuck_at"]["value"] == 98
    assert [c["line"] for c in targets["stuck_at"]["citations"]] == [6]
    for model, line in (("transition", 9), ("path_delay", 10), ("small_delay", 10)):
        assert targets[model]["declaration"] == "EXPLICIT_NONE" and "value" not in targets[model]
        assert [c["line"] for c in targets[model]["citations"]] == [line]
    for record in targets.values():
        assert all(c["document"] == "input/docs/signoff_requirements.md" for c in record["citations"])
        assert all(l24.citation_is_current(project, c) for c in record["citations"])


def test_silent_documents_stay_questions(tmp_path):
    project = _project(tmp_path, "The chip multiplies two operands.\n")
    assert all(record["declaration"] == "QUESTION" for record in l24.reviewed_targets(project).values())


READ = {"real_stuck_at": 98, "real_non_scan_functional": 98, "positive_shall": 97, "other_coverage_then_real": 99,
        "duplicate": 92, "heading-no-blank": 98, "heading-with-blank": 98, "r5_setext_no_blank": 98,
        "r5_setext_with_blank": 98}


@pytest.mark.parametrize("name,text", [(name, text) for name, text, _ in REVIEW_DOCUMENTS])
def test_hedged_scoped_or_contradicted_statements_are_left_to_the_expert(tmp_path, name, text):
    project = _project(tmp_path, text, "spec.md")
    stated = l24.stated_targets(project)
    if name in READ:
        assert stated == {"stuck_at": {"declaration": "STATED", "value": READ[name],
                                       "citations": stated["stuck_at"]["citations"]}}
    else:
        assert stated == {}


def test_program_reading_comes_before_the_expert_patch(tmp_path):
    project = _project(tmp_path, SIGNOFF)
    patch = project / "phase1/ai_deep_review_patches.json"
    patch.parent.mkdir(parents=True)
    cite = {"document": "input/docs/signoff_requirements.md", "line": 6, "text": "- Stuck-at fault test coverage"}
    patch.write_text(json.dumps({"fault_coverage_targets": {
        "stuck_at": {"declaration": "STATED", "value": 90, "citations": [cite]}}}))
    assert l24.reviewed_targets(project)["stuck_at"]["value"] == 98
