"""A reference document about another device never decides the design's identity.

Reproduced on a real input set: the design documents describe an accessory
identification part, and the same input folder carries the user manuals of the
FPGA board used to prototype it. One of those manuals documents the FPGA's
DDR3 I/O standards, and the board manual lists its SDRAM. Their sections enter
L2 as context, and the protocol detectors read L1 + L2, so Phase 1 stamped the
part's ic_name and top module with the canonical DDR3 SDRAM name.

Reference documents already have a home and a rule: files under
``input/docs/references/`` (and the other reference paths) are never a
primary-clock authority. The same holds for identity.

chip-AGNOSTIC: synthetic prose, no benchmark, part or vendor identity.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ddr_protocol_synth import is_ddr  # noqa: E402
from phase1_doc_one_shot_runner import _identity_corpus_text  # noqa: E402

DDR3_SECTION = ("This DDR3 SDRAM interface programs the mode register MR0 and "
                "issues ACTIVATE and PRECHARGE commands per JEDEC.")
DESIGN_SECTION = "The part answers identification commands on a single-wire bus."


def write_docs(directory, sections):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "L1_DATASHEET.json").write_text(json.dumps(
        {"fields": {"ic_name": None, "pin_table": []}}, indent=2) + "\n")
    (directory / "L2_FRS.json").write_text(json.dumps(
        {"fields": {"frs_sections": [
            {"section": str(i), "title": "t", "content": content, "evidence": evidence}
            for i, (evidence, content) in enumerate(sections)]}}, indent=2) + "\n")


def test_reference_manual_sections_do_not_decide_identity(tmp_path):
    write_docs(tmp_path, [
        ("input/docs/requirements.pdf", DESIGN_SECTION),
        ("input/docs/references/board_user_manual.pdf", DDR3_SECTION),
    ])
    assert is_ddr(_identity_corpus_text(tmp_path)) is False


def test_a_reference_cited_by_its_flattened_name_is_still_a_reference(tmp_path):
    """Phase 1 converts ``references/x.pdf`` to ``references__x.txt`` and
    cites ``input/docs/references__x.pdf``: the folder is in the name."""
    write_docs(tmp_path, [
        ("input/docs/requirements.pdf", DESIGN_SECTION),
        ("input/docs/references__board_user_manual.pdf", DDR3_SECTION),
    ])
    assert is_ddr(_identity_corpus_text(tmp_path)) is False


def test_identifiers_harvested_from_a_reference_do_not_decide_identity(tmp_path):
    """L1 also collects identifiers, pins and evidence from every input
    document, each with its source; a reference's entries are left out too."""
    write_docs(tmp_path, [("input/docs/requirements.pdf", DESIGN_SECTION)])
    (tmp_path / "L1_DATASHEET.json").write_text(json.dumps({"fields": {
        "auto_discovered_identifiers": [
            {"name": name, "source_doc": "references__board_user_manual.pdf"}
            for name in ("MOSI", "MISO", "SCK")],
        "extraction_evidence": {"input/docs/references__board_user_manual.pdf": [
            {"literal": "CPOL and CPHA select the SPI clock format"}]},
    }}, indent=2) + "\n")
    from spi_protocol_synth import is_spi
    assert is_spi(_identity_corpus_text(tmp_path)) is False


def test_the_same_content_in_a_design_document_still_decides_identity(tmp_path):
    write_docs(tmp_path, [
        ("input/docs/requirements.pdf", DESIGN_SECTION),
        ("input/docs/ddr3_controller_spec.pdf", DDR3_SECTION),
    ])
    assert is_ddr(_identity_corpus_text(tmp_path)) is True


def test_without_reference_documents_the_text_is_unchanged(tmp_path):
    write_docs(tmp_path, [
        ("input/docs/requirements.pdf", DESIGN_SECTION),
        ("input/docs/ddr3_controller_spec.pdf", DDR3_SECTION),
    ])
    expected = ((tmp_path / "L1_DATASHEET.json").read_text()
                + (tmp_path / "L2_FRS.json").read_text())
    assert _identity_corpus_text(tmp_path) == expected


def test_comparison_scope_cannot_select_a_protocol_template(tmp_path):
    from phase1_doc_one_shot_runner import _current_protocol_text
    from spi_protocol_synth import is_spi

    fixture = Path(__file__).parent / "fixtures/phase1_typed_fields/transport_comparison.md"
    text = fixture.read_text() + (
        "\n### Timing comparison\n"
        "DDR3 SDRAM mode register timing is shown for reference.\n"
        "\n## Current interface pins\n"
        "| Interface | Status |\n"
        "| --- | --- |\n"
        "| DDR3 SDRAM MR0 | comparison only |\n"
        "| SPI MOSI MISO SCK | current |\n"
    )
    current = _current_protocol_text({"spec.md": text})
    assert is_spi(current)
    assert not is_ddr(current)
    assert "DDR3" not in current

    admitted = text + ("\n## Selected memory interface\n" + DDR3_SECTION)
    current = _current_protocol_text({"spec.md": admitted})
    assert is_spi(current)
    assert is_ddr(current)
