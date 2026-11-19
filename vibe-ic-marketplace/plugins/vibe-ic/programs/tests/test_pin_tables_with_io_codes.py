"""Pin tables that mark direction with I/O codes reach L1.pin_table.

Reproduced on a real input set: three specifications (two Word, one PDF)
carry pin tables headed `Pin Name ... I/O`, with I, O, I/O and P codes in
the I/O column. Phase 1 recognised direction words (input, output, inout)
and its markup tables, so L1.pin_table stayed empty and L1 recorded
`no_pin_table_in_input: true`.

chip-AGNOSTIC: synthetic pins.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase1_doc_one_shot_runner import _labelled_pin_table_rows  # noqa: E402

OFFICE_TABLE = "\n".join([
    "Pin Assignments",
    "Pin Name\tPin#\tI/O\tDescription",
    "GND\tA1\tP\tSystem ground",
    "DATA_IO\tB1\tI/O\tBidirectional data",
    "WAKE_IN\tC1\tI*\tWake input",
    "OUT_A\tC2\tO*\tPush-pull output",
    "Note: starred pins have test functions",
])

LAYOUT_TABLE = "\n".join([
    " Pin Name         I/O              Description",
    "",
    "    V_SUP           I      Supply input",
    "                           wrapped description text",
    "   V_LOAD          O      Load output",
    "   BUS_IO         I/O     Communication",
    "    GND                    System ground connection",
    "",
    "  Pin Name           I/O           Description",
    "   AUX_EN             I           Enable input",
])


def names(rows):
    return {name: mode for name, mode, _ in rows}


def test_an_office_table_with_io_codes():
    assert names(_labelled_pin_table_rows(OFFICE_TABLE)) == {
        "GND": "power", "DATA_IO": "inout", "WAKE_IN": "input", "OUT_A": "output"}


def test_a_layout_table_reads_the_code_under_the_io_column():
    assert names(_labelled_pin_table_rows(LAYOUT_TABLE)) == {
        "V_SUP": "input", "V_LOAD": "output", "BUS_IO": "inout", "AUX_EN": "input"}


def test_a_name_and_io_header_alone_is_not_a_pin_table():
    register_table = "Name\tI/O\tReset\nCTRL\tI/O\t0x00"
    assert _labelled_pin_table_rows(register_table) == []


def test_l1_takes_pins_from_design_documents_not_from_references(tmp_path):
    """A reference manual's table describes another device's pins."""
    import json
    import phase1_doc_one_shot_runner as runner
    (tmp_path / "input" / "docs").mkdir(parents=True)
    (tmp_path / "phase1" / "generated_docs").mkdir(parents=True)
    runner.gen_l1_datasheet(tmp_path, {
        "spec.txt": OFFICE_TABLE,
        "references__board_user_manual.txt": LAYOUT_TABLE,
    })
    doc = json.loads((tmp_path / "phase1" / "generated_docs" / "L1_DATASHEET.json").read_text())
    pins = {pin["name"] for pin in doc.get("pin_table") or []}
    assert {"DATA_IO", "WAKE_IN", "OUT_A"} <= pins
    assert not pins & {"V_SUP", "V_LOAD", "BUS_IO", "AUX_EN"}
    assert doc.get("no_pin_table_in_input") is False
