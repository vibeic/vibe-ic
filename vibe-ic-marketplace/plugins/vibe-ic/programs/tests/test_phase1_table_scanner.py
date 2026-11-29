"""Only visible, structurally valid pipe tables supply typed L-doc facts."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from phase1_doc_one_shot_runner import _explicit_pad_rows, gen_l4_regmap

REGISTER_SUMMARY = """| Address | Register | Access | Fields |
| --- | --- | --- | --- |
| 0x10 | CTRL | RW | documented separately |

"""
REGISTER_FIELDS = """| Register | Address | Bits | Field | Access |
| --- | --- | --- | --- | --- |
| CTRL | 0x10 | [1:0] | mode | RO |
"""
PADS = """| Pad | Direction | Type |
| --- | --- | --- |
| VREF | input | analog |
"""
EXCLUDED = [
    ("four-backticks", "````md\n```\n", "````\n"),
    ("four-tildes", "~~~~md\n~~~\n", "~~~~\n"),
    ("faux-closer", "~~~~md\n~~~~still literal\n", "~~~~\n"),
    ("raw-pre", "<pre>\n\n", "</pre>\n"),
    ("raw-script", "<script type='text/plain'>\n\n", "</script>\n"),
    ("raw-style", "<style>\n\n", "</style>\n"),
    ("custom-html-block", "<archived-example>\n", "</archived-example>\n"),
    ("list-fence", "- ```md\n", "  ```\n"),
    ("html-block", "<div>\n", "</div>\n"),
    ("comment", "<!--\n\n", "-->\n"),
    ("indented", "", ""),
    ("tab-indented", "", ""),
    ("equals", "", ""),
    ("short-delimiter", "", ""),
]


def _excluded_form(table, kind, prefix, suffix):
    if kind in {"indented", "tab-indented"}:
        indent = "    " if kind == "indented" else "\t"
        table = "".join(indent + line for line in table.splitlines(keepends=True))
    elif kind == "list-fence":
        table = "".join("  " + line for line in table.splitlines(keepends=True))
    elif kind == "equals":
        table = table.replace("---", "===")
    elif kind == "short-delimiter":
        lines = table.splitlines(keepends=True)
        lines[1] = "| --- |\n"
        table = "".join(lines)
    return prefix + table + suffix


@pytest.mark.parametrize("case", EXCLUDED, ids=[case[0] for case in EXCLUDED])
def test_register_extractor_ignores_non_tables(tmp_path, case):
    register_text = REGISTER_SUMMARY + _excluded_form(REGISTER_FIELDS, *case)
    register_path = gen_l4_regmap(tmp_path, {"spec.md": register_text}).path
    registers = json.loads(register_path.read_text())["registers"]
    ctrl = next(register for register in registers if register["name"] == "CTRL")
    assert all(field.get("extraction_strategy") != "register_field_columns"
               for field in ctrl.get("fields", []))


@pytest.mark.parametrize("case", EXCLUDED, ids=[case[0] for case in EXCLUDED])
def test_pad_extractor_ignores_non_tables(case):
    assert list(_explicit_pad_rows({"spec.md": _excluded_form(PADS, *case)})) == []


@pytest.mark.parametrize("case", EXCLUDED, ids=[case[0] for case in EXCLUDED])
def test_neutral_scanner_ignores_non_tables(case):
    from _phase1_table_scanner import iter_pipe_tables

    assert list(iter_pipe_tables(_excluded_form("Signal | Method\n--- | ---\na | b\n", *case))) == []


def test_scanner_keeps_visible_tables_and_exact_source_lines():
    from _phase1_table_scanner import iter_pipe_tables

    text = (
        "````md\n```\n`````  \n"
        "   Signal | Method\n   :- | -:\n"
        "| short |\n"
        "| extra | synchronous | column |\n"
        "   | valid | handshake \\| synchronizer |\n"
        "\n"
        "| Clock | Rate |\n| ---- | --- |\n| core | 7 MHz |\n"
    )
    assert list(iter_pipe_tables(text)) == [
        (["Signal", "Method"], [(8, "   | valid | handshake \\| synchronizer |",
                                 ["valid", "handshake | synchronizer"])]),
        (["Clock", "Rate"], [(12, "| core | 7 MHz |", ["core", "7 MHz"])]),
    ]
