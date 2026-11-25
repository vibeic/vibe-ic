"""Silent design documents take the listed fault-coverage convention instead of
handing the question back (leader ruling 2026-11-25): scan_required -> stuck-at
95 % (ESA WDN/PS/700 3.2.1), 98 % when the product is stated automotive /
AEC-Q100; no_dft -> no coverage target with a release note. Stated values,
owner answers, refused statements and an unresolved DFT intent are unchanged."""
from __future__ import annotations

import json

import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import l24_fault_coverage  # noqa: E402
import signoff_inputs  # noqa: E402

_SCAN = "This revision requires production test by full scan of all functional flip-flops.\n"
_NO_SCAN = "This revision has no scan chain and no DFT insertion is requested.\n"


def _phase1(tmp_path, *paragraphs):
    """The documents plus the L24 record Phase 1 writes from them (l24_fault_coverage)."""
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("# Chip\n\n" + "\n".join(paragraphs))
    generated = tmp_path / "phase1/generated_docs"
    generated.mkdir(parents=True)
    (generated / "L24_SIGNOFF.json").write_text(json.dumps({"fields": {
        "fault_coverage_targets": l24_fault_coverage.reviewed_targets(tmp_path)}}))
    return tmp_path


def _coverage(tmp_path, *paragraphs, answers=None):
    _phase1(tmp_path, *paragraphs)
    if answers is not None:
        (tmp_path / "input/step_0_5ic_answers.json").write_text(json.dumps(answers))
    return signoff_inputs.resolve(tmp_path, "ic")["inputs"]["fault_coverage_targets"]


def test_silent_scan_design_takes_95_percent_stuck_at_with_its_source(tmp_path):
    item = _coverage(tmp_path, _SCAN)
    assert item["status"] == "CONVENTION" and not item["pending_models"]
    assert item["value"] == {"stuck_at": 95, "transition": "none_stated",
                             "path_delay": "none_stated", "small_delay": "none_stated"}
    applied = item["convention_models"]["stuck_at"]
    assert applied["dft_intent"] == "scan_required"
    assert "WDN/PS/700" in applied["source"][0]["document"]
    assert item["convention_models"]["transition"]["observation"]["recommended_test_coverage_percent"] == 80


def test_an_automotive_product_takes_98_percent(tmp_path):
    item = _coverage(tmp_path, _SCAN, "The product is an automotive controller qualified to AEC-Q100.\n")
    assert item["value"]["stuck_at"] == 98
    assert item["convention_models"]["stuck_at"]["dft_intent"] == "scan_required_automotive"


def test_a_test_method_citation_or_a_denial_is_not_automotive(tmp_path):
    cited = _coverage(tmp_path / "a", _SCAN, "IDDQ testing follows AEC-Q100-007 Rev-B 6.2.\n")
    denied = _coverage(tmp_path / "b", _SCAN, "This revision claims no AEC-Q100 compliance.\n")
    assert cited["value"]["stuck_at"] == 95 and denied["value"]["stuck_at"] == 95


def test_silent_no_scan_design_has_no_target_and_a_release_note(tmp_path):
    item = _coverage(tmp_path, _NO_SCAN)
    assert item["status"] == "CONVENTION"
    assert set(item["value"].values()) == {"none_stated"}
    assert "No production-test coverage signoff" in item["convention_models"]["stuck_at"]["release_note"]


def test_an_unresolved_dft_intent_stays_a_question(tmp_path):
    item = _coverage(tmp_path, "A two-input adder.\n")
    assert item["status"] == "QUESTION" and set(item["pending_models"]) == {
        "stuck_at", "transition", "path_delay", "small_delay"}


def test_a_document_that_speaks_about_coverage_is_not_silent(tmp_path):
    item = _coverage(tmp_path, _SCAN, "Report the achieved fault coverage. No numeric coverage requirement\nis specified.\n")
    assert item["status"] == "QUESTION" and set(item["pending_models"]) == {
        "stuck_at", "transition", "path_delay", "small_delay"}


def test_a_coverage_sentence_speaks_for_every_model(tmp_path):
    # A hedged stuck-at sentence is refused by the reader and is not silence for any model.
    hedged = _coverage(tmp_path / "a", _SCAN, "Stuck-at fault test coverage may be at least 98 %.\n")
    assert hedged["status"] == "QUESTION" and not hedged.get("convention_models")
    assert set(hedged["pending_models"]) == {"stuck_at", "transition", "path_delay", "small_delay"}
    # A stated stuck-at floor is read; the other models are not silent either and keep asking.
    stated = _coverage(tmp_path / "b", _SCAN, "Stuck-at fault test coverage must be at least 98 %.\n")
    assert stated["value"] == {"stuck_at": 98} and not stated.get("convention_models")
    assert set(stated["pending_models"]) == {"transition", "path_delay", "small_delay"}


def test_no_phase1_record_or_an_expert_question_keeps_asking(tmp_path):
    docs = tmp_path / "a/input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("# Chip\n\n" + _SCAN)
    item = signoff_inputs.resolve(tmp_path / "a", "ic")["inputs"]["fault_coverage_targets"]
    assert item["status"] == "QUESTION" and len(item["pending_models"]) == 4
    project = _phase1(tmp_path / "b", _SCAN)
    l24 = project / "phase1/generated_docs/L24_SIGNOFF.json"
    record = json.loads(l24.read_text())
    record["fields"]["fault_coverage_targets"]["stuck_at"]["question"] = "What is the production floor?"
    l24.write_text(json.dumps(record))
    item = signoff_inputs.resolve(project, "ic")["inputs"]["fault_coverage_targets"]
    assert set(item["pending_models"]) == {"stuck_at"}


def test_an_owner_answer_wins(tmp_path):
    answers = {"answers": {"signoff_inputs": {"fault_coverage_targets": {"stuck_at": 90}}},
               "answer_provenance": {"signoff_inputs.fault_coverage_targets": {
                   "answered_by": "owner", "citation": "90 % stuck-at is enough"}}}
    item = _coverage(tmp_path, _SCAN, answers=answers)
    assert item["value"]["stuck_at"] == 90 and "stuck_at" not in item.get("convention_models", {})


def test_the_consumer_row_discloses_the_convention(tmp_path):
    _phase1(tmp_path, _SCAN)
    checks, observations = signoff_inputs.missing_declaration_checks(tmp_path, "early_transition_atpg", "ic")
    coverage = [item for item in observations if item["metric"] == "signoff_input:fault_coverage_targets"]
    assert not [check for check in checks if check["metric"] == "signoff_input:fault_coverage_targets"]
    assert coverage[0]["declaration_status"] == "CONVENTION"
    assert coverage[0]["value"] == {"transition": "none_stated"}
    assert coverage[0]["observation"]["recommended_test_coverage_percent"] == 80


@pytest.mark.parametrize("sentence", [
    "SAF coverage must reach 99 %.",
    "Transition coverage shall be at least 85 %.",
    "TDF coverage shall be at least 85 %.",
    "At-speed test coverage shall be at least 90 % and code coverage 100 %.",
    "Test coverage and code coverage targets are TBD.",
    # review r3 (rev-s109 probe/cov3.py, DPPM excluded as a follow-up)
    "The fault grade of the production patterns shall be at least 99 %.",
    "ATPG coverage shall exceed 99 %.",
    "At least 99 % of all faults shall be detected by the production patterns.",
    "Stuck-at faults: 99 % detected.",
    "| Fault model | Target |\n|---|---|\n| SAF | 99 % |\n| TDF | 85 % |",
    "| Metric | Target |\n|---|---|\n| Test coverage | 99 % |",
    "Stuck-at coverage shall be at least 99 % and delay-fault coverage is TBD.",
    "Transition fault coverage shall be at least 80 % and overall test coverage at least 99 %.",
    "Test grade: 99 % minimum.",
    "TDF target: 85 %.",
])
def test_a_coverage_figure_in_other_words_keeps_the_question(tmp_path, sentence):
    item = _coverage(tmp_path, _SCAN, sentence + "\n")
    assert item["status"] == "QUESTION" and not item.get("convention_models")
    assert set(item["pending_models"]) == {"stuck_at", "transition", "path_delay", "small_delay"}


def test_code_or_functional_coverage_alone_is_still_silence(tmp_path):
    item = _coverage(tmp_path, _SCAN, "Code coverage must be at least 98 %. Functional coverage must be 100 %.\n")
    assert item["status"] == "CONVENTION" and item["value"]["stuck_at"] == 95
