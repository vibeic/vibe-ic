"""The review packet's result summary must agree with its structural proof contract."""
from pathlib import Path
import importlib.util

_contract_path = Path(__file__).with_name("test_review_envelope_contract.py")
_spec = importlib.util.spec_from_file_location("_structural_envelope_contract", _contract_path)
_contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_contract)


def test_structural_only_result_summary_matches_declared_proof(tmp_path):
    requirements = _contract._task(tmp_path)["review_requirements"]
    fail = requirements["semantic_fail_verification_test"]
    # Keep the ordinary result literal and the existing schema; describe the
    # conditional exception alongside it, using an existing instruction string.
    assert "structural_only_override" not in fail
    text = fail["constraints"][0]
    assert "ordinary functional FAIL requirement" in text
    assert "structural-only semantic FAIL" in text
    assert "functional challenge must PASS" in text
    assert "native structural proof must FAIL" in text
    assert "STRUCTURAL_CONTRACT_VIOLATION" in text
    assert "structural_verification prerequisites still apply" in text
    assert text.startswith("derive assertions only from prompt_path")
    # The summary is subordinate to the existing source-bound declaration,
    # never a new standalone proof or a native execution result.
    declaration = requirements["required_envelope"]["structural_verification"]
    assert "verification_test remains required and must PASS" in declaration["_optional_when"]
    assert "must be PASS (except the prompt-only alternative below)" in declaration["_optional_when"]
    assert "must PASS and cover" in declaration["_prompt_only_alternative"]


def test_functional_challenge_and_format_requirements_remain_intact(tmp_path):
    requirements = _contract._task(tmp_path)["review_requirements"]
    fail = requirements["semantic_fail_verification_test"]
    assert fail["required_result_on_reviewed_candidate"] == "FAIL"
    assert fail["required_result_on_repair"] == "PASS"
    assert fail["pass_marker"] == "VIBEIC_AI_CHALLENGE=PASS"
    assert fail["fail_marker"] == "VIBEIC_AI_CHALLENGE=FAIL"
    confirm = requirements["semantic_pass_verification_test"]
    assert confirm["required"] is True
    assert confirm["required_result_on_reviewed_candidate"] == "PASS"
    assert confirm["required_program_coverage"] == "ALL_BLOCKING_OBLIGATIONS"
    assert requirements["semantic_verdicts"] == ["PASS", "FAIL", "NEEDS_CLARIFICATION"]
    assert "holds acceptance" in requirements["semantic_clarification_action"]
    findings = requirements["required_envelope"]["semantic_review"]["findings"]
    assert isinstance(findings, list) and "non-empty" in findings[0]
