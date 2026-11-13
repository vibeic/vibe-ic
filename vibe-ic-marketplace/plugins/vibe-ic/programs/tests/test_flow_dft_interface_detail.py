"""Declared test-mode controls do not reopen settled scan inclusion."""
import pytest

import l20_dft_scan_topology_extract as extractor


def read_intent(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    return extractor.extract_dft_scan_topology(tmp_path)


@pytest.mark.parametrize("detail", [
    "The `SCAN_SEL` pin selects scan shift mode.",
    "The `test_select` port controls DFT mode.",
    "The `shift_i` signal enables scan capture mode.",
    "The `TEST` pin controls scan mode in test operation.",
    "The `TEST` pin controls scan mode during test operation.",
    "The `TEST` pin controls scan mode in scan operation.",
    "The `TEST` pin controls scan mode during scan operation.",
])
@pytest.mark.parametrize("required", [False, True])
def test_interface_control_preserves_the_declared_inclusion(tmp_path, detail, required):
    declaration = "The delivered chip requires full scan. Provide one serial scan chain. " if required else ""
    fields = read_intent(tmp_path, declaration + detail)
    assert fields["dft_intent_status"] == ("REQUIRED" if required else "UNDETERMINED")
    assert fields["dft_present"] is (True if required else None)
    assert fields["scan_required"] is (True if required else None)
    assert any(detail in item["literal"] for item in fields["dft_intent_evidence"])


@pytest.mark.parametrize("detail", [
    "The `SCAN_SEL` pin selects scan shift mode if this revision includes scan.",
    "Whether the `test_select` port controls DFT mode remains undecided.",
    "The `shift_i` signal never enables scan capture mode.",
    "DFT is required for removing scan circuitry.",
    "The `TEST` pin controls scan mode during test operation if this revision includes scan.",
    "The `TEST` pin controls scan mode in test operation unless scan is excluded.",
    "Whether production scan is included remains undecided. The `TEST` pin controls scan mode during scan operation.",
    "Production scan is not included. The `TEST` pin controls scan mode during test operation.",
])
def test_unsettled_presence_still_needs_expert_reading(tmp_path, detail):
    fields = read_intent(tmp_path, "The delivered chip requires full scan. " + detail)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None and fields["scan_required"] is None
