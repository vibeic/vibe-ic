"""Explicit L4 columns and the boundary with free-text descriptions."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from l4_regmap_enumerated_values_typed_check import _check
from phase1_doc_one_shot_runner import _post_emit_pdf_regmap_table_rows, gen_l4_regmap

SUMMARY = """# Register map

| Address | Register | Access | Fields |
| --- | --- | --- | --- |
| 0x10 | CTRL | RW | documented separately |
"""
HEADER = """
| Register | Address | Bits | Field | Access | Reset | Value | Meaning |
| --- | --- | --- | --- | --- | --- | --- | --- |
"""
DECLARATION = "| CTRL | 0x10 | [1:0] | mode | RO | 0x02 | 1 | ACTIVE |"


def produce(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(text)
    result = gen_l4_regmap(tmp_path, {"spec.md": text})
    return json.loads(result.path.read_text())["registers"]


PROSE_CLAIMS = [
    "bit 3 is not used",
    "bit 3 should remain clear",
    "bit 5 remains excluded from the interface",
    "[7:6] Reserved (read as ones, writes ignored)",
    "[1:0] hold_time: 1 microsecond, 2 microseconds",
    "[3:2] settle_delay: 2 cycles",
    "[1:0] mode: 0=IDLE, 1=RUN",
    "Every RW field resets to 0.",
    "All RW registers reset to 0.",
    "[1:0] mode selects the operating mode",
]


@pytest.mark.parametrize("claim", PROSE_CLAIMS)
def test_summary_fields_cell_stays_text(tmp_path, claim):
    rows = produce(tmp_path, SUMMARY.replace("documented separately", claim))
    reg = next(row for row in rows if row["name"] == "CTRL")
    assert reg["description"] == claim
    assert all(f.get("extraction_strategy") != "register_field_columns"
               for f in reg.get("fields", []))
    assert _check(tmp_path, {}) == 2


@pytest.mark.parametrize("claim", PROSE_CLAIMS)
def test_prose_alone_adds_no_typed_item(tmp_path, claim):
    rows = produce(tmp_path, "# Interface policy\n\n" + claim)
    assert not rows


@pytest.mark.parametrize(("row", "field_name", "missing"), [
    ("| CTRL | 0x10 | 3 | Reserved | RW | 0 | 0 | IDLE |", None, ()),
    ("| CTRL | 0x10 | 3 | NC | RW | 0 | 0 | IDLE |", None, ()),
    ("| CTRL | 0x10 | 3 | unused | RW | 0 | 0 | IDLE |", None, ()),
    ("| CTRL | 0x10 | bit 3 should remain clear | bad | RW | 0 | 0 | IDLE |", None, ()),
    ("| CTRL | 0x10 | 3 | remain excluded | RW | 0 | 0 | IDLE |", None, ()),
    ("| CTRL | 0x10 | 3 | mode | not RW | 0 | 0 | IDLE |", "mode", ("access",)),
    ("| CTRL | 0x10 | 3 | mode | RW | after 2 cycles | 0 | IDLE |", "mode", ("reset",)),
    ("| CTRL | 0x10 | 3 | mode | RW | 0 | 2 cycles | IDLE |", "mode", ("encoding",)),
    ("| CTRL | 0x10 | 3 | mode | RW | 0 | 0 | do not use |", "mode", ("encoding",)),
    ("| CTRL | 0x10 | 3 | mode | RW | 0 | 2 | TOO_WIDE |", "mode", ("encoding",)),
])
def test_closed_field_columns(tmp_path, row, field_name, missing):
    reg = next(row for row in produce(tmp_path, SUMMARY + HEADER + row) if row["name"] == "CTRL")
    typed = [f for f in reg.get("fields", []) if f.get("extraction_strategy") == "register_field_columns"]
    assert [f["field_name"] for f in typed] == ([field_name] if field_name else [])
    if typed:
        assert not set(missing) & typed[0].keys()


def test_explicit_field_access_reset_enum_and_source_description(tmp_path):
    header = "\n".join(line + " Description |" if " Register " in line else line + " --- |"
                       if line.startswith("|") else line for line in HEADER.split("\n"))
    rows = produce(tmp_path, SUMMARY + header + DECLARATION
                   + " Do not use value 2'b11 or reset after 2 cycles. |\n"
                   + "| CTRL | 0x10 | 1:0 | mode | RO | 2 | 0 | IDLE | |")
    field = next(row for row in rows if row["name"] == "CTRL")["fields"][0]
    assert (field["field_name"], field["bits"], field["access"], field["reset"]) == ("mode", "1:0", "RO", "2")
    assert field["description"] == "Do not use value 2'b11 or reset after 2 cycles."
    assert {e["pattern"]: e["meaning"] for e in field["encoding"]} == {"00": "IDLE", "01": "ACTIVE"}
    assert _check(tmp_path, {}) == 0


@pytest.mark.parametrize("reversed_order", [False, True])
@pytest.mark.parametrize("address_first", [False, True])
def test_same_file_register_conflicts(tmp_path, reversed_order, address_first):
    claims = [("0x10", "CTRL", "RW", "0x00"), ("0x10", "CTRL", "RO", "0x03")]
    header = ("Address", "Register", "Access", "Reset")
    if not address_first:
        claims = [(n, a, p, r) for a, n, p, r in claims]
        header = ("Register", "Address", "Access", "Reset")
    if reversed_order:
        claims.reverse()
    text = "# Register map\n\n" + "\n".join(
        "| " + " | ".join(cells) + " |" for cells in (header, ("---",) * 4, *claims))
    reg = next(row for row in produce(tmp_path, text) if row["name"] == "CTRL")
    assert reg["access"] == reg["default"] == ""
    assert reg["reset_value"] == "unspecified"
    assert [r["line"] for r in reg["source_conflicts"]] == [5, 6]
    assert all(r["evidence"] == "input/docs/spec.md" for r in reg["source_conflicts"])
    assert _check(tmp_path, {}) == 2


def test_field_access_reset_and_enum_conflicts(tmp_path):
    rows = produce(tmp_path, SUMMARY + HEADER + DECLARATION + "\n"
                   + "| CTRL | 0x10 | 1:0 | mode | WO | 1 | 1 | IDLE |")
    reg = next(row for row in rows if row["name"] == "CTRL")
    field = reg["fields"][0]
    assert not {"access", "reset", "encoding"} & field.keys()
    assert {r["quote"] for r in reg["source_conflicts"]} == {
        DECLARATION, "| CTRL | 0x10 | 1:0 | mode | WO | 1 | 1 | IDLE |"
    }


def test_existing_specific_reset_survives_blanket_text(tmp_path):
    rows = produce(tmp_path, SUMMARY + "\nAll RW registers reset to 0.\n\n"
                   "### CTRL\nReset value: 0x03.\n")
    reg = next(row for row in rows if row["name"] == "CTRL")
    assert reg["reset_value"] == "0x03"


def test_fenced_table_is_source_text(tmp_path):
    rows = produce(tmp_path, SUMMARY + "\n```text\n" + HEADER + DECLARATION + "\n```\n")
    reg = next(row for row in rows if row["name"] == "CTRL")
    assert all(f.get("extraction_strategy") != "register_field_columns"
               for f in reg.get("fields", []))



def test_reordered_summary_post_emit_does_not_duplicate_or_resolve(tmp_path):
    text = """# Register map

| Register | Address | Access | Reset |
| --- | --- | --- | --- |
| CTRL | 0x00 | RW | 0x00 |
| CTRL | 0x00 | RO | 0x03 |
"""
    docs = tmp_path / "phase1/input_doc"
    docs.mkdir(parents=True)
    (docs / "spec.txt").write_text(text)
    result = gen_l4_regmap(tmp_path, {"spec.md": text})
    result.path.with_name("L1_DATASHEET.json").write_text("{}")
    _post_emit_pdf_regmap_table_rows(tmp_path)
    reg, = json.loads(result.path.read_text())["registers"]
    assert reg["address"] == "0x00"
    assert reg["access"] == ""
    assert reg["reset_value"] == "unspecified"
    assert len(reg["source_conflicts"]) == 2


def test_incomplete_markdown_cells_do_not_supply_access_reset_or_enum(tmp_path):
    text = SUMMARY + HEADER + "| CTRL | 0x10 | 1:0 | sel | RO` | `1 | `2 | SLEEP` |"
    reg = next(row for row in produce(tmp_path, text) if row["name"] == "CTRL")
    assert all(field.get("field_name") != "sel" for field in reg["fields"])
    assert reg["access"] == "RW"
    assert _check(tmp_path, {}) == 2


def test_explicit_field_reset_must_fit_the_field_width(tmp_path):
    claim = "| CTRL | 0x10 | 0 | sel | RO | 0x04 | 0 | CAPTURE |"
    reg = next(row for row in produce(tmp_path, SUMMARY + HEADER + claim)
               if row["name"] == "CTRL")
    field, = reg["fields"]
    assert "reset" not in field
    assert any(row["quote"] == claim for row in reg["source_conflicts"])


def test_field_conflicts_retain_claims_at_same_line_in_multiple_files(tmp_path):
    first = SUMMARY + HEADER + "| CTRL | 0x10 | 1:0 | sel | RO | 0 | 1 | CAPTURE |"
    second = first.replace("RO | 0 |", "RW | 3 |")
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    sources = {"spec.md": first, "supplement.md": second}
    for name, text in sources.items():
        (docs / name).write_text(text)
    result = gen_l4_regmap(tmp_path, sources)
    reg, = json.loads(result.path.read_text())["registers"]
    field, = reg["fields"]
    assert not {"access", "reset"} & field.keys()
    assert {row["evidence"] for row in reg["source_conflicts"]} == {
        "input/docs/spec.md", "input/docs/supplement.md",
    }



def test_whole_cell_code_spans_and_markup_are_distinct(tmp_path):
    claim = "| `CTRL` | `0x10` | `1:0` | `sel` | `RO` | ` 1 ` | `2` | `SLEEP` |"
    extra = "| CTRL | 0x10 | 2 | limit | RW | `**1**` | 0 | `**CLEAR**` |"
    reg = next(row for row in produce(tmp_path, SUMMARY + HEADER + claim + "\n" + extra)
               if row["name"] == "CTRL")
    sel, limit = reg["fields"]
    assert (sel["access"], sel["reset"]) == ("RO", "1")
    assert sel["encoding"][0]["meaning"] == "SLEEP"
    assert not {"reset", "encoding"} & limit.keys()


@pytest.mark.parametrize("cell", ["_X_", "*X*", "__X__", "~X~", "X_Y", "X__Y__Z", "`sel[1:0]`"])
def test_register_field_and_enum_use_identifier_grammar(tmp_path, cell):
    field_row = f"| CTRL | 0x10 | 1:0 | {cell} | RO | 0 | 1 | ACTIVE |"
    enum_row = f"| CTRL | 0x10 | 3:2 | mode | RO | 0 | 1 | {cell} |"
    registers = produce(tmp_path, SUMMARY + HEADER + field_row + "\n" + enum_row)
    reg = next(row for row in registers if row["name"] == "CTRL")
    fields = {field["field_name"]: field for field in reg["fields"]}
    if cell in {"X_Y", "X__Y__Z"}:
        assert fields[cell]["encoding"][0]["meaning"] == "ACTIVE"
        assert fields["mode"]["encoding"][0]["meaning"] == cell
    else:
        assert set(fields) == {"mode"}
        assert "encoding" not in fields["mode"]
