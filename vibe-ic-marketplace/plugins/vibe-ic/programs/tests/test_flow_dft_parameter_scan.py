"""A parameter sweep does not declare production-test hardware."""
import pytest

import l20_dft_scan_topology_extract as extractor


SWEEPS = [
    "Clock-period scan across nine signoff corners found a 14 ns minimum.",
    "The frequency scan found the highest operating frequency.",
    "時脈週期掃描得到最小可用週期。",
    "电压扫描覆盖全部工作电压。",
    "14 ns 為以下掃描中所有九個簽核 corner 的 setup 與 hold 均通過的最小量測週期。",
]


def project(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    return tmp_path


@pytest.mark.parametrize("text", SWEEPS)
def test_parameter_scan_is_not_a_dft_mention(tmp_path, text):
    assert extractor.extract_dft_scan_topology(project(tmp_path, text)) is None


@pytest.mark.parametrize("text", SWEEPS)
def test_parameter_scan_does_not_unsettle_a_separate_dft_declaration(tmp_path, text):
    fields = extractor.extract_dft_scan_topology(project(
        tmp_path, "The delivered chip shall include DFT. " + text))
    assert fields["dft_intent_status"] == "REQUIRED"


@pytest.mark.parametrize("text", [
    "The scan strategy remains to be decided.",
    "掃描測試方案待確認。",
    "The scan chain shall operate at a minimum period of 14 ns in every corner.",
    "掃描鏈時序需在所有 corner 達到最小 14 ns 週期。",
])
def test_production_test_mentions_are_preserved(tmp_path, text):
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields is not None
    assert fields["dft_intent_status"] == "UNDETERMINED"


@pytest.mark.parametrize("text", [
    "The frequency scan completes; DFT strategy remains pending.",
    "14 ns 為掃描中所有 corner 通過的最小週期；DFT strategy pending.",
    "The frequency scan completes; scan_in remains undecided.",
    "The frequency scan completes; the scan strategy remains pending.",
])
def test_a_sweep_does_not_hide_a_pending_test_topic_in_the_same_sentence(tmp_path, text):
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_intent_evidence"]


@pytest.mark.parametrize("text", [
    "Clock-period scan chains shall be inserted.",
    "時脈週期掃描鏈必須插入。",
])
def test_a_parameter_modifier_does_not_hide_delivered_scan_chains(tmp_path, text):
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields["dft_intent_status"] == "REQUIRED"
    assert fields["scan_required"] is True


@pytest.mark.parametrize("text", [
    "在掃描中，每個 corner 的最小週期為 14 ns。",
    "本版掃描中，所有 corner 的最小時脈週期必須為 14 ns。",
    "During scan, the minimum period in every corner shall be 14 ns.",
])
def test_scan_mode_timing_is_not_parameter_sweep_evidence(tmp_path, text):
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields is not None
    assert fields["dft_intent_status"] == "UNDETERMINED"
