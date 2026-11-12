"""Governing qualifiers survive punctuation before a test declaration."""
import pytest
import l20_dft_scan_topology_extract as extractor


@pytest.mark.parametrize("text,status", [
    ("For example, the chip shall include DFT.", "NOT_REQUIRED"),
    ("Optionally, include scan chains.", "NOT_REQUIRED"),
    ("If the customer selects it, scan chains shall be included.", "UNDETERMINED"),
])
def test_leading_qualifier_keeps_its_scope(tmp_path, text, status):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (False if status == "NOT_REQUIRED" else None)
    assert fields["dft_intent_evidence"][0]["literal"] == text


def test_a_question_is_not_a_delivered_test_declaration(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("Must the delivered design include DFT?")
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


def test_prior_optional_implementation_detail_does_not_cancel_dft(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("The chain count is optional; the chip shall include DFT.")
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "REQUIRED"
    assert fields["dft_present"] is True
