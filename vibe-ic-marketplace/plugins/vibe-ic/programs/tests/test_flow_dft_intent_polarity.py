"""Unbound polarity and administrative objects need expert reading."""
import pytest
import l20_dft_scan_topology_extract as extractor


@pytest.mark.parametrize("text,status", [
    ("本版扫描必须交付；批准的范围同时说不加入DFT。", "UNDETERMINED"),
    ("本次需要scan与ATPG研究；交付范围不包括这些硬件。", "UNDETERMINED"),
    ("The delivered device must never include DFT.", "UNDETERMINED"),
    ("本版必须插入扫描逻辑，且不得影响正常功能。", "REQUIRED"),
    ("DFT可行性报告必须随资料交付。", "UNDETERMINED"),
    ("The DFT feasibility report shall be submitted.", "UNDETERMINED"),
    ("# Examples\n## Production test\nThe design shall include DFT.", "NOT_REQUIRED"),
    ("# Tutorials\n## Production test\nThe design shall include DFT.", "NOT_REQUIRED"),
])
def test_unsettled_polarity_is_not_a_hardware_declaration(tmp_path, text, status):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (True if status == "REQUIRED" else False if status == "NOT_REQUIRED" else None)
    assert fields["dft_intent_evidence"]


def test_noninterference_does_not_declare_scan_absent(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("扫描逻辑不得影响正常功能。")
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


@pytest.mark.parametrize("text", [
    "The delivered device must never include DFT; the chain count is optional.",
    "The DFT implementation shall remove no functional state.",
    "## Hardware\nScan is required.\n## Open decisions\nWe have not decided whether to include it in this delivery.",
])
def test_unrelated_qualifiers_and_formatting_cannot_settle_ambiguous_scope(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


def test_negative_functional_state_is_not_a_test_presence_denial(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("No functional state in the DFT implementation may be removed.")
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


@pytest.mark.parametrize("prefix,status", [
    ("", "UNDETERMINED"),
    ("The chip shall include full scan. ", "REQUIRED"),
])
def test_an_interface_detail_does_not_deny_the_test_implementation(tmp_path, prefix, status):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(prefix + "The scan enable pin is not required.")
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (True if status == "REQUIRED" else None)


def test_a_required_dft_drawing_is_not_required_dft_hardware(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("DFT方塊圖必須交付。")
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


@pytest.mark.parametrize("text,status", [
    ("A drawing of the DFT architecture shall be delivered.", "UNDETERMINED"),
    ("A specification of the DFT implementation is required.", "UNDETERMINED"),
    ("The production specification requires DFT in the chip.", "REQUIRED"),
    ("The production specification for this chip requires DFT.", "REQUIRED"),
])
def test_the_governing_object_distinguishes_document_delivery_from_hardware(tmp_path, text, status):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (True if status == "REQUIRED" else None)


@pytest.mark.parametrize("text", ["DFT_EN allocation remains undecided.", "ATPG_MODE remains under review."])
def test_a_topic_inside_a_control_identifier_is_not_silent(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields is not None
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


@pytest.mark.parametrize("text", ["One option is to include DFT.", "# Options\nThe chip shall include DFT."])
def test_an_unselected_option_is_not_a_delivered_test_declaration(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


@pytest.mark.parametrize("text", [
    "The delivered chip must reject DFT.",
    "The delivered implementation must require rejection of DFT.",
    "The delivered netlist shall use a DFT-free implementation.",
    "A non-DFT implementation is required.",
    "Rejection of DFT is required.",
])
def test_delivery_words_do_not_replace_a_bound_test_requirement(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


@pytest.mark.parametrize("text,status", [
    ("DFT is required to be excluded.", "UNDETERMINED"),
    ("DFT is required for removal.", "UNDETERMINED"),
    ("DFT is required in the delivered chip.", "REQUIRED"),
    ("Scan insertion is mandatory. DFT remains undecided.", "UNDETERMINED"),
    ("Scan insertion is mandatory. Is DFT required?", "UNDETERMINED"),
    ("Scan insertion is mandatory. Whether to include it in this delivery remains open.", "UNDETERMINED"),
])
def test_complete_predicates_and_current_uncertainty_control_the_intent(tmp_path, text, status):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (True if status == "REQUIRED" else None)


@pytest.mark.parametrize("text", [
    "DFT is required for removing scan circuitry.",
    "Scan insertion is mandatory.\n\n## DFT scan topology\n| name | length | scan_in | scan_out | clock |\n| --- | --- | --- | --- | --- |\n| DFT remains undecided |",
])
def test_unparsed_action_and_rejected_table_uncertainty_are_not_settled(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None


@pytest.mark.parametrize("text,status", [
    ("The customer asks for scan support, but the current scope excludes scan logic.", "UNDETERMINED"),
    ("交付清單含掃描測試的晶片，成本單卻要求本次不做DFT。", "UNDETERMINED"),
    ("The status register records whether the door is closed. The design requires full scan.", "REQUIRED"),
    ("狀態暫存器記錄門是否關好。本版必須插入全掃描鏈。", "REQUIRED"),
    ("The specification requires the status register to record whether the door is closed. The design requires full scan.", "REQUIRED"),
    ("本版必須插入全掃描鏈。是否納入仍待定。", "UNDETERMINED"),
    ("The design requires full scan. Include it only if approved.", "UNDETERMINED"),
    ("The design requires full scan. We will implement it pending approval.", "UNDETERMINED"),
])
def test_every_test_clause_is_visible_and_functional_conditions_are_not_intent(tmp_path, text, status):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (True if status == "REQUIRED" else None)


def test_unrelated_pending_language_cannot_silently_cancel_scan(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(
        "The design requires full scan. The CPU supports pending interrupts.")
    fields = extractor.extract_dft_scan_topology(tmp_path)
    assert fields["dft_intent_status"] in {"REQUIRED", "UNDETERMINED"}
    assert fields["dft_present"] is (True if fields["dft_intent_status"] == "REQUIRED" else None)
    assert fields["dft_intent_evidence"]
