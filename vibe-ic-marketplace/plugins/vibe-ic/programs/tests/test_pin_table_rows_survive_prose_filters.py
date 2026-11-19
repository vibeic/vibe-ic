"""A pin declared in a pin table keeps its place in L1.pin_table.

Reproduced on a real input set: a datasheet's pin table listed GPIO, NC and
two short all-caps pins with their I/O codes. The table reader found them,
then two prose filters removed them: a deny list of names seen as narrative
in earlier runs, and the all-caps rule that wants a pipe row, a backtick or
a direction word on the line. A table row with an I/O code is that evidence.

chip-AGNOSTIC: synthetic pins.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import phase1_doc_one_shot_runner as runner  # noqa: E402

TABLE = "\n".join([
    " Pin Name         I/O              Description",
    "",
    "    GPIO           I/O      General purpose pin",
    "     NC            I/O      Test access",
    "     DP             I       Data tap",
    "    ACC_OK          O       Status output",
])


def pins(tmp_path, docs):
    (tmp_path / "input" / "docs").mkdir(parents=True)
    (tmp_path / "phase1" / "generated_docs").mkdir(parents=True)
    runner.gen_l1_datasheet(tmp_path, docs)
    doc = json.loads((tmp_path / "phase1" / "generated_docs" / "L1_DATASHEET.json").read_text())
    return {pin["name"] for pin in doc.get("pin_table") or []}


def test_names_read_from_a_pin_table_reach_l1(tmp_path):
    assert {"GPIO", "NC", "DP", "ACC_OK"} <= pins(tmp_path, {"datasheet.txt": TABLE})


def test_the_same_names_in_prose_are_still_not_pins(tmp_path):
    prose = "The GPIO bank and the NC balls are described in the board guide."
    assert not pins(tmp_path, {"notes.txt": prose}) & {"GPIO", "NC"}
