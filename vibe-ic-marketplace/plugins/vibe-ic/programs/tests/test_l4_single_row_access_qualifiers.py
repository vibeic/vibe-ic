"""Single register rows whose access cell is `RW-S`, `W1C` or `RO/W1C bit N`.

A register table written one register per row,

    | Address | Name | Access | Description |
    | 0x0A4 | TIMER_RELOAD | RW-S | staged reload; applied on commit |

reaches `L4.registers[]` through `gen_l4_regmap`'s grid-row walker
(`_reg_row_re_rst_grid`). Measured before this change, the walker enumerated
its access tokens and the whole cell had to be one of them. A shadowed write
(`RW-S`), a bare write-one-to-clear (`W1C`) and a read-only register with a
write-one-to-clear bit (`RO/W1C`, `RO／W1C bit0`, `RO / W1C bits 7:4`) were
none of them, so such a row was dropped from L4 and from the Phase 2 register
scaffold that reads it, with no diagnostic.

The access string is carried as written (upper-cased, as for every other
token). It is never widened to plain `RW`.

Generic vocabulary only; no design, part, vendor or process.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PLUGIN / "programs"))

import phase1_doc_one_shot_runner as producer  # noqa: E402
import phase2_scaffold_gen as consumer  # noqa: E402

_HEAD = ("# Timer register map\n\n"
         "| Address | Name | Access | Description |\n"
         "| --- | --- | --- | --- |\n")


def _l4(tmp_path, rows):
    (tmp_path / "phase1" / "generated_docs").mkdir(parents=True)
    result = producer.gen_l4_regmap(tmp_path, {"registers.md": _HEAD + rows})
    return json.loads(Path(result.path).read_text())


def _carried(tmp_path, access):
    l4 = _l4(tmp_path, f"| 0x0A4 | TIMER_RELOAD | {access} | staged reload; "
                       "applied on commit |\n")
    by_name = {r["name"]: r for r in l4["registers"]}
    return l4, by_name.get("TIMER_RELOAD")


NEW_ACCESS = ["RW-S", "W1C", "RO/W1C", "RO/W1C bit0", "RO／W1C bit0",
              "RO / W1C bits 7:4"]
EXISTING_ACCESS = ["RW", "RO", "WO", "R/W", "RW1C", "URW", "R", "W"]


@pytest.mark.parametrize("access", NEW_ACCESS + EXISTING_ACCESS)
def test_the_row_reaches_l4_with_its_access_as_written(tmp_path, access):
    _, row = _carried(tmp_path, access)
    assert row is not None, f"a single row with access {access!r} is dropped"
    assert int(row["address"], 16) == 0xA4
    assert row["access"] == access.upper()


@pytest.mark.parametrize("access", NEW_ACCESS)
def test_the_phase2_scaffold_sees_the_register_and_its_access(tmp_path,
                                                             access):
    l4, _ = _carried(tmp_path, access)
    derived = {r["name"]: r for r in consumer.derive_registers(l4, {})}
    assert "TIMER_RELOAD" in derived
    assert int(derived["TIMER_RELOAD"]["offset"], 16) == 0xA4
    assert derived["TIMER_RELOAD"]["access"] == access.lower()


def test_a_table_mixing_the_access_forms_keeps_every_row(tmp_path):
    l4 = _l4(tmp_path,
             "| 0x0A0 | TIMER_CTRL | RW | bit0 run |\n"
             "| 0x0A4 | TIMER_RELOAD | RW-S | staged reload |\n"
             "| 0x0A8 | ALARM_FLAGS | W1C | [3:0] alarm |\n"
             "| 0x0AC | BUS_FAULT | RO/W1C bit0 | bit0 sticky fault |\n"
             "| 0x0B0 | TIMER_COUNT | RO | [31:0] count |\n")
    carried = {(r["name"], int(r["address"], 16), r["access"])
               for r in l4["registers"]}
    assert {("TIMER_CTRL", 0xA0, "RW"), ("TIMER_RELOAD", 0xA4, "RW-S"),
            ("ALARM_FLAGS", 0xA8, "W1C"), ("BUS_FAULT", 0xAC, "RO/W1C BIT0"),
            ("TIMER_COUNT", 0xB0, "RO")} <= carried


@pytest.mark.parametrize("cell", ["Read documentation", "RW-S see note",
                                  "W1C or RO", "RO/W1C bitwise"])
def test_prose_in_the_access_cell_is_not_an_access_token(tmp_path, cell):
    _, row = _carried(tmp_path, cell)
    assert row is None
