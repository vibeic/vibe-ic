"""Register FAMILY rows: one table row declaring several registers.

A register map often writes a run of identical registers as ONE row over an
address span, in either of two name forms:

    | 0x0300 to 0x0310 | TAP0 to TAP4       | RW-S | ... |   (trailing index)
    | 0x0140 - 0x0148  | P_ID, P_REV, P_LEN | RO   | ... |   (listed)

Measured before this change, on both sides of
`l4_regmap_declared_register_coverage_check`:

* THE PRODUCER (`_documented_register_ranges.append_documented_ranges`, the
  range reader `gen_l4_regmap` calls) read a range row only when (a) the
  table had a WIDTH column, (b) the span gave one address unit per register,
  (c) the access cell was one of six bare codes, and (d) the range was
  written with `-`, `~` or `..`. A table of 4-byte registers headed
  `Address | Name | Access | Fields`, with `RW-S` access and the word `to`,
  failed all four: none of its family members reached `L4.registers[]`.
* THE DENOMINATOR read the same row's members as UNADDRESSED, because it
  bound the i-th name to `lo + i` only (one address unit per register); it
  read the `to` inside `toggle` as a range separator, so the prose cell
  `no toggle` declared two registers `no` and `ggle`; and a table whose name
  cell lists its registers (`P, Q, R`) lost its name column to the ACCESS
  column, so access codes (`WO`, `RW`) were counted as register names.

Generic vocabulary only; no design, part, vendor or process.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PLUGIN / "programs"))

import _documented_register_ranges as R  # noqa: E402
import l4_regmap_declared_register_coverage_check as G  # noqa: E402

COV_GATE = PLUGIN / "programs" / "l4_regmap_declared_register_coverage_check.py"

_HEAD = "| Address | Name | Access | Fields |\n| --- | --- | --- | --- |\n"

_DOC = """# Widget register map

Every register is one 32-bit word at a word-aligned address.

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0x0000 | CTRL | RW | bit0 enable |
| 0x0004 | STATUS | RO | [3:0] state |
| 0x0300 to 0x0310 | TAP0 to TAP4 | RW | [7:0] weight |
| 0x0314 | TAP_SUM | RO | [11:0] |

## Port block

| Address | Name | Access | Content |
| --- | --- | --- | --- |
| 0x0080 | KICK | WO | start word |
| 0x0140 - 0x0148 | P_ID, P_REV, P_LEN | RO | port identity |
| 0x014C | PORT_CTRL | RW | bit0 enable |
| 0x0150 to 0x0158 | Q_ID, Q_REV, Q_LEN | no toggle | kept |
"""


def _carried(rows):
    return [(r["name"], r["address_int"], r["access"], r.get("width_bits"))
            for r in rows]


# ── the producer ────────────────────────────────────────────────────────────

def test_a_trailing_index_family_over_a_four_unit_step_reaches_l4():
    rows = []
    R.append_documented_ranges(rows, {"regmap.md": _HEAD + (
        "| 0x0300 to 0x0310 | TAP0 to TAP4 | RW-S | [7:0] weight |\n")})
    assert _carried(rows) == [(f"TAP{i}", 0x300 + 4 * i, "RW-S", None)
                              for i in range(5)]
    assert all("width_bits" not in r for r in rows), (
        "a table without a width column states no width; none is invented")


def test_a_width_column_is_carried_onto_every_member():
    rows = []
    R.append_documented_ranges(rows, {"regmap.md": (
        "| Address | Name | R/W | Width | Description |\n|---|---|---|---|---|\n"
        "| 0x40 to 0x4C | BUF0 ~ BUF3 | RW | 32 each | buffer words |\n")})
    assert _carried(rows) == [(f"BUF{i}", 0x40 + 4 * i, "RW", 32)
                              for i in range(4)]


def test_a_span_up_to_the_last_address_unit_fixes_no_step():
    """`0x40-0x4F` for four names pairs no endpoint with the last name; the
    step it would need (5) is no register step, so nothing is bound — on the
    producer side as on the denominator side."""
    doc = ("| Address | Name | R/W | Width | Description |\n|---|---|---|---|---|\n"
           "| 0x40-0x4F | BUF0 ~ BUF3 | RW | 32 each | buffer words |\n")
    rows = []
    R.append_documented_ranges(rows, {"regmap.md": doc})
    assert rows == []
    bound = [b["address"] for b in G.documentary_bindings(
        G.documentary_declarations(_project(doc, [])))]
    assert bound == [None] * 4


def test_a_listed_family_reaches_l4_in_list_order():
    rows = []
    R.append_documented_ranges(rows, {"regmap.md": _HEAD + (
        "| 0x0140 - 0x0148 | P_ID, P_REV, P_LEN | RO | port identity |\n")})
    assert _carried(rows) == [("P_ID", 0x140, "RO", None),
                              ("P_REV", 0x144, "RO", None),
                              ("P_LEN", 0x148, "RO", None)]


def test_a_span_that_fixes_no_step_declares_no_address():
    rows = []
    R.append_documented_ranges(rows, {"regmap.md": _HEAD + (
        "| 0x10 to 0x1E | SLOT0 to SLOT3 | RW | odd span |\n"
        "| 0x20 to 0x2C | P_A, P_B | RW | step 12 is no register step |\n")})
    assert rows == []


def test_prose_in_the_access_cell_is_not_an_access_code():
    rows = []
    R.append_documented_ranges(rows, {"regmap.md": _HEAD + (
        "| 0x0150 to 0x0158 | Q_ID, Q_REV, Q_LEN | no toggle | kept |\n")})
    assert rows == []


def test_a_binding_another_table_carries_is_not_appended_twice():
    rows = [{"name": "P_REV", "address": "0x144", "address_int": 0x144,
             "access": "RO", "evidence": "input/docs/other.md"}]
    R.append_documented_ranges(rows, {"regmap.md": _HEAD + (
        "| 0x0140 - 0x0148 | P_ID, P_REV, P_LEN | RO | port identity |\n")})
    assert [r["name"] for r in rows] == ["P_REV", "P_ID", "P_LEN"]


def test_one_unit_per_register_is_unchanged():
    rows = []
    R.append_documented_ranges(rows, {"regmap.md": (
        "| Address | Name | R/W | Width | Description |\n|---|---|---|---|---|\n"
        "| 0x30-0x33 | SAMPLE4 ~ SAMPLE7 | W | 16 each | samples |\n")})
    assert _carried(rows) == [(f"SAMPLE{i}", 0x30 + i - 4, "W", 16)
                              for i in range(4, 8)]


# ── the denominator ─────────────────────────────────────────────────────────

def test_the_word_to_inside_a_word_is_not_a_range_separator():
    assert G._parse_name_cell("no toggle") is None
    assert G._parse_name_cell("TAP0 to TAP2") == ["TAP0", "TAP1", "TAP2"]
    assert G._parse_addr_cell("0x10 to 0x1C") == (0x10, 0x1C)


def test_access_codes_are_recognised_and_short_register_names_are_not():
    for code in ("RO", "RW", "WO", "W1C", "RW-S", "R/W", "RO/W1C bit3", "RW／W1C",
                 "WARL", "MRW", "rw"):
        assert G._is_access_cell(code), code
    for name in ("SR", "DR", "CTRL", "KICK", "TAP0", "no toggle"):
        assert not G._is_access_cell(name), name


def test_a_table_of_short_names_keeps_its_name_column():
    rows = G._block_declarations((
        "| Address | Name | Access | Notes |\n| --- | --- | --- | --- |\n"
        "| 0x00 | DR | RW | data |\n| 0x04 | SR | RO | status |\n"
    ).splitlines(), "input/docs/regmap.md")
    assert [r["names"] for r in rows] == [["DR"], ["SR"]]


def test_the_access_column_never_names_registers():
    proj = _project(_DOC, [])
    names = [b["name"] for b in G.documentary_bindings(
        G.documentary_declarations(proj))]
    assert "WO" not in names and "RW" not in names and "RO" not in names
    assert "no" not in names and "ggle" not in names
    assert {"KICK", "P_ID", "P_REV", "P_LEN", "PORT_CTRL",
            "Q_ID", "Q_REV", "Q_LEN"} <= set(names), names


def test_family_members_are_bound_at_the_step_the_span_fixes():
    proj = _project(_DOC, [])
    bound = {b["name"]: b["address"] for b in G.documentary_bindings(
        G.documentary_declarations(proj))}
    assert [bound[f"TAP{i}"] for i in range(5)] == [
        0x300 + 4 * i for i in range(5)]
    assert [bound[n] for n in ("P_ID", "P_REV", "P_LEN")] == [
        0x140, 0x144, 0x148]


def test_a_span_that_fixes_no_step_stays_unaddressed():
    doc = _HEAD + ("| 0x00 | CTRL | RW | x |\n"
                   "| 0x10 to 0x1E | SLOT0 to SLOT3 | RW | odd span |\n")
    bound = {b["name"]: b["address"] for b in G.documentary_bindings(
        G.documentary_declarations(_project(doc, [])))}
    assert bound == {"CTRL": 0, "SLOT0": None, "SLOT1": None,
                     "SLOT2": None, "SLOT3": None}


# ── both sides together, through the shipped generator ──────────────────────

def test_family_rows_through_gen_l4_regmap_pass_the_coverage_gate():
    import phase1_doc_one_shot_runner as P
    proj = _project(_DOC, None)
    res = P.gen_l4_regmap(proj, {"regmap.md": _DOC})
    regs = json.loads(Path(res.path).read_text())["registers"]
    carried = {r["name"]: r.get("address_int") for r in regs}
    for i in range(5):
        assert carried.get(f"TAP{i}") == 0x300 + 4 * i, carried
    for n, a in (("P_ID", 0x140), ("P_REV", 0x144), ("P_LEN", 0x148)):
        assert carried.get(n) == a, carried
    out = proj / "cov.json"
    cp = subprocess.run([sys.executable, str(COV_GATE), str(proj),
                         "--json", str(out)], capture_output=True, text=True)
    summary = json.loads(out.read_text())
    outcomes = {r["name"]: r["outcome"]
                for r in summary["documentary_coverage"]}
    # Q_* are declared only on a row whose access cell is prose; the
    # producer reads no access from it and the gate reports them, by name,
    # as declared and absent. Every other register is covered.
    assert {n for n, o in outcomes.items() if o != "COVERED"} == {
        "Q_ID", "Q_REV", "Q_LEN"}, outcomes
    assert cp.returncode == 1, cp.stdout
    assert "ggle" not in cp.stdout, cp.stdout


def test_family_rows_with_access_codes_pass_the_coverage_gate():
    import phase1_doc_one_shot_runner as P
    doc = _DOC.replace("| 0x0150 to 0x0158 | Q_ID, Q_REV, Q_LEN | no toggle | "
                       "kept |\n", "")
    proj = _project(doc, None)
    P.gen_l4_regmap(proj, {"regmap.md": doc})
    cp = subprocess.run([sys.executable, str(COV_GATE), str(proj)],
                        capture_output=True, text=True)
    assert cp.returncode == 0, cp.stdout
    assert "[PASS]" in cp.stdout, cp.stdout


def _project(doc_text, l4_registers):
    proj = Path(tempfile.mkdtemp())
    (proj / "input" / "docs").mkdir(parents=True)
    (proj / "input" / "docs" / "regmap.md").write_text(doc_text,
                                                       encoding="utf-8")
    if l4_registers is not None:
        gd = proj / "phase1" / "generated_docs"
        gd.mkdir(parents=True)
        (gd / "L4_REGMAP.json").write_text(json.dumps(
            {"schema_version": 2, "doc_class": "regmap",
             "registers": l4_registers}), encoding="utf-8")
    return proj
