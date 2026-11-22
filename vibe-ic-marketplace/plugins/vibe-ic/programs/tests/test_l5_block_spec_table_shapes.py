"""Block-spec tables in the shapes design documents actually use.

The L5 generator used to structure a block specification only when the
document wrote it one way: a heading carrying a backticked block identifier
and a `Spec | Target | Range | Unit | Note` table. A specification written as

    ### 3.2 Conversion stage
    | Parameter | Target | Verified by |
    | Resolution | 12 bit; SNR >= 70 dB (11.3 effective bits) | bench |
    | Rate | >= 200 kS/s | timing budget |

yielded nothing, the detected block kept `spec: null`, and the A1 producer
wrote `spec_gap.json` for a block whose numbers were in the input.

Every document here is synthetic. Every assertion is about what a caller
observes: the rows returned, the fields of the L5 document, the content of
`spec.json`.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import phase1_doc_one_shot_runner as P1  # noqa: E402
import analog_real_corner_sweep as ARCS  # noqa: E402

from _analog_producer_fixture import (  # noqa: E402
    A1, GATE_A1, bdir, make_project, read_json, run_prog)


def _blocks(*types):
    return [{"name": t, "type": t, "spec": None, "low_confidence": True}
            for t in types]


def _attach(doc, *types, fname="blocks.md"):
    """(blocks by name, unattached tables) after the shipped attach step."""
    blocks = _blocks(*types)
    unattached = P1._v455_attach_block_specs(blocks, {fname: doc})
    return {b["name"]: b for b in blocks}, unattached


def _rows(block):
    assert block["spec"] is not None, "no table was attached to this block"
    return block["spec"]["specs"]


def _row(block, name):
    hits = [r for r in _rows(block) if r["name"] == name]
    assert len(hits) == 1, (name, [r["name"] for r in _rows(block)])
    return hits[0]


# A table is attached only when one of its rows states a value under a name
# the A-track reads; this row does, for every block type used here.
_BINDS = "| Dropout | 0.2 V |\n"


def _numbers(row):
    return {k: row[k] for k in ("target", "min", "max", "approx") if k in row}


def _generate_l5(tmp_path, doc):
    """Drive the shipped L5 generator and return the document it wrote."""
    (tmp_path / "phase1" / "generated_docs").mkdir(parents=True, exist_ok=True)
    res = P1.gen_l5_adi_spec(tmp_path, {"frontend.md": doc})
    return json.loads(Path(res.path).read_text(encoding="utf-8"))


# ── A. the canonical shape is byte-identical ────────────────────────────────
_CANONICAL = """\
# Analog blocks

## Block A — `delta_sigma` : incremental modulator (×6)
| Spec | Target | Range | Unit | Note |
|---|---|---|---|---|
| OSR | 256 | 64–512 | — | oversampling ratio |
| ENOB | ≥ 14 | ≥ 10 | bit | effective resolution |
| fclk | 1.0 | 0.1–10 | MHz | modulator clock |
| Supply | 3 V typ | — | V | inline unit stays text |

## Block B — `ldo` : low-dropout regulator
Some prose first.

| Spec | Target | Range | Unit | Note |
|---|---|---|---|---|
| Vout | 1.2 | 1.1–1.3 | V | regulated core |
| Dropout | ≤ 0.5 | — | V | headroom |
| PSRR | ≥ 40 | ≥ 40 | dB | supply rejection |

### `bias` - reference current
| Spec | Value |
|---|---|
| Iref | 10 |
"""

# Recorded from the parser BEFORE this change, on the document above.
_CANONICAL_PINNED = (
    '{"delta_sigma": {"specs": [{"name": "OSR", "target_raw": "256", '
    '"range_raw": "64–512", "unit": "—", "note": "oversampling ratio", '
    '"target": 256.0, "min": 64.0, "max": 512.0}, {"name": "ENOB", '
    '"target_raw": "≥ 14", "range_raw": "≥ 10", "unit": "bit", "note": '
    '"effective resolution", "min": 14.0}, {"name": "fclk", "target_raw": '
    '"1.0", "range_raw": "0.1–10", "unit": "MHz", "note": "modulator clock", '
    '"target": 1.0, "min": 0.1, "max": 10.0}, {"name": "Supply", '
    '"target_raw": "3 V typ", "range_raw": "—", "unit": "V", "note": '
    '"inline unit stays text"}], "source": "blocks.md"}, "ldo": {"specs": '
    '[{"name": "Vout", "target_raw": "1.2", "range_raw": "1.1–1.3", "unit": '
    '"V", "note": "regulated core", "target": 1.2, "min": 1.1, "max": 1.3}, '
    '{"name": "Dropout", "target_raw": "≤ 0.5", "range_raw": "—", "unit": '
    '"V", "note": "headroom", "max": 0.5}, {"name": "PSRR", "target_raw": '
    '"≥ 40", "range_raw": "≥ 40", "unit": "dB", "note": "supply rejection", '
    '"min": 40.0}], "source": "blocks.md"}, "bias": {"specs": [{"name": '
    '"Iref", "target_raw": "10", "range_raw": "", "unit": null, "note": null, '
    '"target": 10.0}], "source": "blocks.md"}}')


def test_canonical_shape_parses_byte_identically():
    tables = P1._v455_parse_block_spec_tables({"blocks.md": _CANONICAL})
    assert json.dumps(tables, ensure_ascii=False) == _CANONICAL_PINNED


def test_canonical_shape_attaches_exactly_as_before():
    pinned = json.loads(_CANONICAL_PINNED)
    blocks = [{"name": "adc", "type": "delta_sigma", "spec": None,
               "low_confidence": True},
              {"name": "ldo", "type": "ldo", "spec": None,
               "low_confidence": True},
              {"name": "bandgap", "type": "bandgap", "spec": None,
               "low_confidence": True}]
    P1._v455_attach_block_specs(blocks, {"blocks.md": _CANONICAL})
    assert json.dumps(blocks, ensure_ascii=False) == json.dumps([
        {"name": "adc", "type": "delta_sigma", "spec": pinned["delta_sigma"],
         "low_confidence": False, "spec_extraction": "block_spec_table_v455"},
        {"name": "ldo", "type": "ldo", "spec": pinned["ldo"],
         "low_confidence": False, "spec_extraction": "block_spec_table_v455"},
        {"name": "bandgap", "type": "bandgap", "spec": None,
         "low_confidence": True}], ensure_ascii=False)


# ── the plain-heading shape, end to end ─────────────────────────────────────
_PLAIN = """\
# Measurement front end

## 3. Block specifications

Design targets, one table per block.

### 3.1 Input buffer

| Parameter | Target | Verified by |
| --- | --- | --- |
| Gain | 2, mismatch ≤ 0.2 % | |
| Bandwidth | ≥ 2 MHz | settling |
| Settings | 3, 6, 12 | |

### 3.2 Conversion stage

| Parameter | Target | Verified by |
| --- | --- | --- |
| Type | successive approximation, fully differential | trade study |
| Resolution | 12 bit; SNR ≥ 70 dB (11.3 effective bits); linearity error within ±0.5 LSB, monotonic | bench |
| Rate | ≥ 200 kS/s | timing budget |
| Input range | 1.5 Vpp differential | |
| Reference | external, buffered on chip; tempco ≤ 15 ppm/K | |
| Supply | 3 V analog; core rail 1 V | |
"""


def test_candidate_heading_is_confirmed_by_an_architecture_name_in_its_cells():
    by, unattached = _attach(_PLAIN, "adc", "esd", "por")
    adc = by["adc"]
    assert adc["low_confidence"] is False
    assert adc["spec_extraction"] == "block_spec_table_v455"
    assert adc["spec"]["heading"] == "3.2 Conversion stage"
    # the attachment says what it rested on
    assert "successive approximation" in adc["spec"]["attributed_by"]
    assert by["esd"]["spec"] is None and by["por"]["spec"] is None
    # the other table names no detected block: listed, not attached
    assert [u["heading"] for u in unattached] == ["3.1 Input buffer"]


def test_inline_units_and_several_quantities_in_one_cell():
    adc = _attach(_PLAIN, "adc")[0]["adc"]
    res = _row(adc, "Resolution")
    assert _numbers(res) == {"target": 12.0} and res["unit"] == "bit"
    snr = _row(adc, "SNR")
    assert _numbers(snr) == {"min": 70.0} and snr["unit"] == "dB"
    assert snr["parent"] == "Resolution"
    enob = _row(adc, "effective bits")
    assert _numbers(enob) == {"target": 11.3} and enob["parent"] == "Resolution"
    lin = _row(adc, "linearity error")
    assert _numbers(lin) == {"min": -0.5, "max": 0.5} and lin["unit"] == "LSB"
    assert lin["qualifier"] == "monotonic"
    tempco = _row(adc, "tempco")
    assert _numbers(tempco) == {"max": 15.0} and tempco["unit"] == "ppm/K"
    assert tempco["parent"] == "Reference"
    supply = _row(adc, "Supply")
    assert _numbers(supply) == {"target": 3.0} and supply["unit"] == "V"
    assert supply["qualifier"] == "analog" and "parent" not in supply
    logic = _row(adc, "core rail")
    assert _numbers(logic) == {"target": 1.0} and logic["parent"] == "Supply"
    rng = _row(adc, "Input range")
    assert _numbers(rng) == {"target": 1.5} and rng["unit"] == "Vpp"


def test_text_cells_stay_text_and_no_value_is_invented():
    adc = _attach(_PLAIN, "adc")[0]["adc"]
    for name in ("Type", "Reference"):
        assert _numbers(_row(adc, name)) == {}, name
    assert _row(adc, "Type")["target_raw"] == (
        "successive approximation, fully differential")


def test_every_row_is_traceable_to_its_source():
    adc = _attach(_PLAIN, "adc", fname="frontend.md")[0]["adc"]
    spec = adc["spec"]
    assert spec["source"] == "frontend.md"
    assert spec["header"] == ["Parameter", "Target", "Verified by"]
    lines = _PLAIN.split("\n")
    for row in _rows(adc):
        written = lines[row["source_line"] - 1]
        assert row["target_raw"] in written
        if "cell_raw" in row:
            assert row["cell_raw"] in written and row["target_raw"] != row["cell_raw"]
        assert row.get("name_raw", row.get("parent", row["name"])) in written
    assert _row(adc, "SNR")["cell_raw"].startswith("12 bit; SNR")
    assert "cell_raw" not in _row(adc, "Type")
    assert _row(adc, "Resolution")["verification"] == "bench"
    assert _row(adc, "Resolution")["note"] is None


# ── B. header roles ─────────────────────────────────────────────────────────
def test_header_roles_replace_fixed_words_and_positions():
    doc = """\
## Low-dropout regulator

| Unit | Characteristic | Min | Typ | Max | Conditions |
|---|---|---|---|---|---|
| V | Output voltage | 1.1 | 1.2 | 1.3 | full load |
| dB | Supply rejection | 40 | | | at 1 kHz |
| mV | Dropout | | | 250 | |
"""
    ldo = _attach(doc, "ldo")[0]["ldo"]
    vout = _row(ldo, "Output voltage")
    assert _numbers(vout) == {"target": 1.2, "min": 1.1, "max": 1.3}
    assert vout["unit"] == "V" and vout["note"] == "Conditions: full load"
    assert _numbers(_row(ldo, "Supply rejection")) == {"min": 40.0}
    assert _numbers(_row(ldo, "Dropout")) == {"max": 250.0}
    assert _row(ldo, "Dropout")["unit"] == "mV"


@pytest.mark.parametrize("header", [
    "| Parameter | Specification |", "| Spec | Nominal |",
    "| Characteristics | Limit |", "| Parameter | Requirement |",
    "| Specification | Typical |"])
def test_header_vocabulary(header):
    doc = f"## LDO\n\n{header}\n|---|---|\n| Dropout | ≤ 250 mV |\n"
    ldo = _attach(doc, "ldo")[0]["ldo"]
    assert _numbers(_row(ldo, "Dropout")) == {"max": 250.0}


@pytest.mark.parametrize("header", [
    "| Item | Value |", "| Field | Value |", "| Name | Value |",
    "| Signal | Target |", "| Block | Target | Source |"])
def test_generic_tables_are_not_block_spec_tables(header):
    cols = header.count("|") - 1
    doc = (f"## LDO settings\n\n{header}\n" + "|---" * cols + "|\n"
           + "| Dropout | ≤ 250 mV |" + " x |" * (cols - 2) + "\n")
    by, unattached = _attach(doc, "ldo")
    assert by["ldo"]["spec"] is None
    assert unattached == [], "a generic table is not even a candidate"


@pytest.mark.parametrize("header, row", [
    ("| Parameter | Max | Unit | Min |", "| Output voltage | 1.3 | V | 1.1 |"),
    ("| Spec | Min | Target | Max | Unit |", "| Output voltage | 1.1 | | 1.3 | V |"),
])
def test_backticked_identifier_with_other_columns_reads_by_role(header, row):
    """The second header passed the old word test and was then read by fixed
    position (Min as the target). It stays this heading's table, and a later
    block's table is not taken in its place."""
    sep = "|---" * (header.count("|") - 1) + "|"
    doc = (f"### `ldo` — regulator\n\n{header}\n{sep}\n{row}\n\n"
           "### `bandgap` — reference\n\n"
           "| Spec | Target | Range | Unit | Note |\n|---|---|---|---|---|\n"
           "| Vref | 1.2 | 1.1–1.3 | V | |\n")
    by, unattached = _attach(doc, "ldo", "bandgap")
    out = _row(by["ldo"], "Output voltage")
    assert _numbers(out) == {"min": 1.1, "max": 1.3} and out["unit"] == "V"
    assert [r["name"] for r in _rows(by["bandgap"])] == ["Vref"]
    assert unattached == []


# ── C. attribution rests on token evidence ──────────────────────────────────
_LDO_TABLE = ("| Parameter | Target |\n|---|---|\n"
              "| Dropout | ≤ 250 mV |\n| Reference | from the bandgap |\n")


def test_heading_keyword_from_the_detection_vocabulary_attaches():
    by, unattached = _attach("## 4.1 Core regulator\n\n" + _LDO_TABLE,
                             "ldo", "adc")
    assert _numbers(_row(by["ldo"], "Dropout")) == {"max": 250.0}
    assert by["adc"]["spec"] is None and unattached == []


@pytest.mark.parametrize("btype, architecture", [
    ("adc", "successive approximation"), ("adc", "successive-approximation"),
    ("adc", "SAR, differential"), ("dac", "R-2R ladder"),
    ("dac", "current-steering"),
])
def test_architecture_name_in_a_type_row_is_evidence(btype, architecture):
    doc = ("## Converter\n\n| Parameter | Target |\n|---|---|\n"
           f"| Type | {architecture} |\n| Resolution | 10 bit |\n")
    by, unattached = _attach(doc, btype, "ldo")
    assert _numbers(_row(by[btype], "Resolution")) == {"target": 10.0}
    assert by["ldo"]["spec"] is None and unattached == []


def test_architecture_names_do_not_change_which_blocks_are_detected(tmp_path):
    """They are attribution evidence only: a document that names an
    architecture and never the block class detects what it detected before."""
    l5 = _generate_l5(tmp_path, "# Core\n\nA successive approximation "
                      "register steps the 3 V analog reference.\n")
    assert "adc" not in {b["type"] for b in l5["analog_blocks"]}


def test_heading_decides_when_a_cell_mentions_another_block():
    by, _ = _attach("## LDO\n\n" + _LDO_TABLE, "ldo", "bandgap")
    assert by["ldo"]["spec"] is not None
    assert by["bandgap"]["spec"] is None


def test_block_name_that_is_not_a_vocabulary_word_is_evidence_too():
    blocks = [{"name": "ref_buf", "type": "buffer", "spec": None}]
    P1._v455_attach_block_specs(
        blocks, {"d.md": "## ref_buf\n\n" + _LDO_TABLE})
    assert blocks[0]["spec"] is not None
    blocks = [{"name": "ref_buf", "type": "buffer", "spec": None}]
    P1._v455_attach_block_specs(
        blocks, {"d.md": "## Buffer\n\n" + _LDO_TABLE})
    assert blocks[0]["spec"] is not None
    # one common word with a qualifier in front is only a candidate
    blocks = [{"name": "ref_buf", "type": "buffer", "spec": None}]
    unattached = P1._v455_attach_block_specs(
        blocks, {"d.md": "## Output buffer\n\n" + _LDO_TABLE})
    assert blocks[0]["spec"] is None
    assert "mentions `buffer` among other words" in unattached[0]["reason"]


@pytest.mark.parametrize("heading, reason", [
    ("## LDO and ADC common targets", "more than one"),
    ("## Miscellaneous targets", "no detected analog block"),
])
def test_ambiguous_or_absent_evidence_attaches_nothing(heading, reason):
    table = "| Parameter | Target |\n|---|---|\n| Dropout | ≤ 250 mV |\n"
    by, unattached = _attach(heading + "\n\n" + table, "ldo", "adc")
    assert by["ldo"]["spec"] is None and by["adc"]["spec"] is None
    assert len(unattached) == 1 and reason in unattached[0]["reason"]


def test_a_cell_that_mentions_a_block_attributes_nothing():
    """The heading makes the candidate. A table whose heading names no block
    stays unattached however often its cells mention one."""
    doc = ("## Shared targets\n\n| Parameter | Target |\n|---|---|\n"
           "| ADC resolution | 12 bit |\n| LDO dropout | ≤ 250 mV |\n")
    by, unattached = _attach(doc, "ldo", "adc")
    assert by["ldo"]["spec"] is None and by["adc"]["spec"] is None
    assert "no detected analog block" in unattached[0]["reason"]
    table = ("| Parameter | Target |\n|---|---|\n"
             "| Type | SAR |\n| Output | 1 Vpp into the ADC |\n")
    by, unattached = _attach("## Stage one\n\n" + table, "adc")
    assert by["adc"]["spec"] is None
    assert [u["heading"] for u in unattached] == ["Stage one"]


def test_a_table_must_sit_directly_under_its_heading():
    table = "| Parameter | Target |\n|---|---|\n| Dropout | ≤ 250 mV |\n"
    near = "## LDO\n\nDesign targets, one table per block.\n\n" + table
    assert _attach(near, "ldo")[0]["ldo"]["spec"] is not None
    far = ("## LDO\n\nFirst paragraph.\n\nSecond paragraph.\n\n" + table)
    by, unattached = _attach(far, "ldo")
    assert by["ldo"]["spec"] is None
    assert "not directly under its heading" in unattached[0]["reason"]


def test_no_block_is_created_and_an_existing_spec_is_kept():
    blocks = _blocks("adc")
    P1._v455_attach_block_specs(blocks, {"d.md": "## LDO\n\n" + _LDO_TABLE})
    assert [b["name"] for b in blocks] == ["adc"] and blocks[0]["spec"] is None
    kept = {"specs": [{"name": "Vout", "target": 1.2}]}
    blocks = [{"name": "ldo", "type": "ldo", "spec": kept}]
    unattached = P1._v455_attach_block_specs(
        blocks, {"d.md": "## LDO\n\n" + _LDO_TABLE})
    assert blocks[0]["spec"] is kept
    assert "already carries a structured spec" in unattached[0]["reason"]


# ── E. comparators, ranges, approximations ──────────────────────────────────
@pytest.mark.parametrize("cell, numbers, unit", [
    ("≥ 60 dB", {"min": 60.0}, "dB"),
    (">= 60 dB", {"min": 60.0}, "dB"),
    ("at least 60 dB", {"min": 60.0}, "dB"),
    ("≤ 2 mV", {"max": 2.0}, "mV"),
    ("<= 2 mV", {"max": 2.0}, "mV"),
    ("at most 2 mV", {"max": 2.0}, "mV"),
    ("up to 40 mA", {"max": 40.0}, "mA"),
    ("max 40 mA", {"max": 40.0}, "mA"),
    ("40 mA max", {"max": 40.0}, "mA"),
    ("min. 2 V", {"min": 2.0}, "V"),
    ("2 V (min)", {"min": 2.0}, "V"),
    ("typ 1.2 V", {"target": 1.2}, "V"),
    ("1.2 V typ", {"target": 1.2}, "V"),
    ("within ±5 %", {"min": -5.0, "max": 5.0}, "%"),
    ("±5 %", {"min": -5.0, "max": 5.0}, "%"),
    ("+/-0.5 LSB", {"min": -0.5, "max": 0.5}, "LSB"),
    ("0.3 to 2.7 V", {"min": 0.3, "max": 2.7}, "V"),
    ("1.1-1.3 V", {"min": 1.1, "max": 1.3}, "V"),
    ("1.1–1.3 V", {"min": 1.1, "max": 1.3}, "V"),
    ("1.1..1.3 V", {"min": 1.1, "max": 1.3}, "V"),
    ("−40 to 125 °C", {"min": -40.0, "max": 125.0}, "°C"),
    ("≤ −60 dB", {"max": -60.0}, "dB"),
    ("30 µA", {"target": 30.0}, "µA"),
    ("about 30 µA", {"target": 30.0, "approx": True}, "µA"),
    ("approximately 30 µA", {"target": 30.0, "approx": True}, "µA"),
    ("~30 µA", {"target": 30.0, "approx": True}, "µA"),
    ("≤ 5 nV/√Hz above 10 kHz", {"max": 5.0}, "nV/√Hz"),
    ("10-bit", {"target": 10.0}, "bit"),
    ("4", {"target": 4.0}, None),
    ("≤ 4 µs to 1 mV", {"max": 4.0}, "µs"),
])
def test_comparator_number_unit(cell, numbers, unit):
    doc = f"## LDO\n\n| Parameter | Target |\n|---|---|\n| Quantity | {cell} |\n" + _BINDS
    row = _row(_attach(doc, "ldo")[0]["ldo"], "Quantity")
    assert _numbers(row) == numbers
    assert row["unit"] == unit, "the unit is kept exactly as written"
    assert row["target_raw"] == cell


@pytest.mark.parametrize("cell", [
    "3, 6, 12",                         # a list of settings
    "0.5 and 2 MHz selectable",         # a list of settings
    "on-chip, bypassed off-chip",       # words
    "3 V-tolerant inputs",              # an adjective
    "down to 0.2 V at the pin",         # a number inside prose
    "uses 3 stages",                    # a number inside prose
    "within 1 % of the final value",    # a number inside prose
    "0 to 4,095 codes",                 # ambiguous digit grouping
    "10 mV to 1 V",                     # two different units
    "type-2 loop",
])
def test_cells_that_state_no_single_value_get_no_number(cell):
    doc = f"## LDO\n\n| Parameter | Target |\n|---|---|\n| Quantity | {cell} |\n" + _BINDS
    rows = _rows(_attach(doc, "ldo")[0]["ldo"])
    assert [r["name"] for r in rows] == ["Quantity", "Dropout"]
    assert _numbers(rows[0]) == {} and rows[0]["target_raw"] == cell


def test_comma_separates_only_before_a_new_labelled_quantity():
    doc = ("## LDO\n\n| Parameter | Target |\n|---|---|\n"
           "| Gain | 2, mismatch ≤ 0.2 % |\n"
           "| Range | 5 to 80 µA in 4 settings, 20 µA at reset |\n" + _BINDS)
    ldo = _attach(doc, "ldo")[0]["ldo"]
    assert _numbers(_row(ldo, "Gain")) == {"target": 2.0}
    err = _row(ldo, "mismatch")
    assert _numbers(err) == {"max": 0.2} and err["parent"] == "Gain"
    rng = _row(ldo, "Range")
    assert _numbers(rng) == {"min": 5.0, "max": 80.0} and rng["unit"] == "µA"
    assert rng["qualifier"] == "in 4 settings, 20 µA at reset"
    assert len(_rows(ldo)) == 4


# ── G. only a row named `Rate` is named by its unit ─────────────────────────
@pytest.mark.parametrize("name, cell", [
    ("Rate", "≥ 200 kS/s"), ("Rate", "2 MSPS"), ("rate", "250 ksps"),
    ("Rate", "1 GSa/s"), ("Rate", "500 S/s"),
])
def test_a_row_named_rate_in_samples_per_second_is_the_sampling_rate(name, cell):
    doc = f"## ADC\n\n| Parameter | Target |\n|---|---|\n| {name} | {cell} |\n"
    row = _row(_attach(doc, "adc")[0]["adc"], "Sampling rate")
    assert row["name_raw"] == name
    assert ARCS.normalize_spec_label(row["name"], "adc") == "fclk"
    assert cell.endswith(row["unit"]), "unit kept as written, not scaled"


@pytest.mark.parametrize("name, cell", [
    ("Slew rate", "5 V/µs"), ("Data rate", "200 kS/s"),
    ("Bit rate", "2 Mbit/s"), ("Frame rate", "30 fps"),
    ("Output rate", "48 kS/s"), ("Decimated output rate", "10 kS/s"),
    ("Symbol rate", "250 ksps"), ("Update rate", "1 MS/s"),
    ("Conversion rate", "250 ksps"), ("Throughput", "2 MSPS"),
    ("Refresh rate", "10 kS/s"), ("Bandwidth", "2 kS/s"),
    ("Speed", "1 GSa/s"), ("Reference", "10 kS/s"),
    ("Sampling frequency", "200 kS/s"),        # already binds: left alone
    ("Rate", "200 kHz"),                       # the unit does not decide
])
def test_every_other_row_keeps_its_name(name, cell):
    doc = (f"## ADC\n\n| Parameter | Target |\n|---|---|\n| {name} | {cell} |\n"
           "| Resolution | 12 bit |\n")
    rows = _rows(_attach(doc, "adc")[0]["adc"])
    assert rows[0]["name"] == name and "name_raw" not in rows[0]
    assert "Sampling rate" not in {r["name"] for r in rows} or name.startswith("Sampl")


def test_another_rate_does_not_take_the_place_of_the_sampling_frequency(tmp_path):
    """A decimated or symbol rate listed first must not bind as the clock."""
    doc = ("## ADC\n\n| Parameter | Value |\n|---|---|\n"
           "| Decimated output rate | 10 kS/s |\n| Symbol rate | 5 kS/s |\n"
           "| Bandwidth | 2 kS/s |\n| Sampling frequency | 1.28 MS/s |\n")
    adc = _attach(doc, "adc")[0]["adc"]
    project = make_project(tmp_path, [adc])
    bound = ARCS.l5_block_specs(project, "adc", "adc")
    assert (bound["fclk"]["value"], bound["fclk"]["unit"]) == (1.28, "MS/s")
    assert bound["fclk"]["raw"]["name"] == "Sampling frequency"


def test_a_clause_inside_another_rows_cell_is_not_named_by_its_unit():
    doc = ("## ADC\n\n| Parameter | Target |\n|---|---|\n"
           "| Resolution | 12 bit |\n"
           "| Power | 5 mW at 1 MS/s; rate 100 kS/s |\n")
    rows = _rows(_attach(doc, "adc")[0]["adc"])
    assert "Sampling rate" not in {r["name"] for r in rows}


def test_the_output_rate_of_an_oversampling_converter_is_not_its_clock():
    doc = ("## Delta-sigma modulator\n\n| Parameter | Target |\n|---|---|\n"
           "| OSR | 128 |\n| Rate | 10 kS/s |\n")
    rows = _rows(_attach(doc, "delta_sigma")[0]["delta_sigma"])
    assert [r["name"] for r in rows] == ["OSR", "Rate"]


# ── D + H. the L5 document and the step that consumes it ────────────────────
_PROJECT_DOC = "The analog front end digitises the sensor with an ADC.\n\n" + _PLAIN


def test_l5_carries_the_spec_and_lists_what_it_did_not_attach(tmp_path):
    l5 = _generate_l5(tmp_path, _PROJECT_DOC)
    adc = next(b for b in l5["analog_blocks"] if b["type"] == "adc")
    assert {r["name"] for r in adc["spec"]["specs"]} >= {
        "Resolution", "Sampling rate", "SNR"}
    listed = l5["unattached_block_spec_tables"]
    assert [(u["source"], u["heading"]) for u in listed] == [
        ("frontend.md", "3.1 Input buffer")]
    entry = listed[0]
    assert entry["rows"] == ["Gain", "Bandwidth", "Settings"]
    assert _PROJECT_DOC.split("\n")[entry["line"] - 1].startswith("| Parameter")
    assert "no detected analog block" in entry["reason"]


def test_l5_without_analog_blocks_gains_no_list(tmp_path):
    l5 = _generate_l5(tmp_path, "# Counter\n\nA 4-bit counter.\n\n## Limits\n\n"
                      "| Parameter | Target |\n|---|---|\n| Width | 4 bit |\n")
    assert l5["analog_blocks"] == []
    assert "unattached_block_spec_tables" not in l5


def test_the_consumer_reads_unit_and_bound_and_writes_spec_json(tmp_path):
    adc = _attach(_PLAIN, "adc")[0]["adc"]
    adc.update(evidence="frontend.md (ADC)", evidence_paragraph="an ADC")
    project = make_project(tmp_path, [adc])

    bound = ARCS.l5_block_specs(project, "adc", "adc")
    assert (bound["fclk"]["value"], bound["fclk"]["bound"],
            bound["fclk"]["unit"]) == (200.0, "min", "kS/s")
    assert (bound["resolution"]["value"], bound["resolution"]["bound"],
            bound["resolution"]["unit"]) == (12.0, "target", "bit")

    assert run_prog(A1, project).returncode == 0
    assert not (bdir(project, "adc") / "spec_gap.json").exists()
    assert run_prog(GATE_A1, project, "--block", "adc").returncode == 0
    specs = {s["name"]: s for s in
             read_json(bdir(project, "adc") / "spec.json")["specs"]}
    rate = specs["fclk"]
    assert rate["min"] == 200.0 and rate["unit"] == "kS/s"
    assert "target" not in rate, "a minimum must not become a target"
    assert rate["l5_name"] == "Sampling rate"
    assert specs["resolution"]["target"] == 12.0
    assert specs["resolution"]["unit"] == "bit"
    assert specs["snr"]["min"] == 70.0 and specs["enob"]["target"] == 11.3
    assert specs["vindiff"]["target"] == 1.5 and specs["vindiff"]["unit"] == "Vpp"
    # Every number in a spec.json row is a spec value: downstream readers scan
    # row values by unit, so a line number must never ride along.
    for row in specs.values():
        numeric = {k for k, v in row.items()
                   if isinstance(v, (int, float)) and not isinstance(v, bool)}
        assert numeric <= {"target", "min", "max"}, row


# ── J + K. heading aliases, and candidates confirmed by the section ─────────
_CONVERTER_ROWS = ("| Parameter | Target |\n|---|---|\n"
                   "| Resolution | 10 bit |\n| Input range | 1 Vpp |\n")


@pytest.mark.parametrize("heading, btype", [
    ("## 2.1 A/D converter", "adc"),
    ("## Analog-digital converter", "adc"),
    ("## Digitizer", "adc"),
    ("## 2.2 D/A converter", "dac"),
    ("## Oversampling converter", "delta_sigma"),
    ("## Supply supervisor", "por"),
    ("## Under-voltage lockout", "por"),
    ("## Reference voltage generator", "bandgap"),
    ("## Frequency synthesizer", "pll"),
    ("## Electrostatic discharge protection", "esd"),
    ("## Voltage doubler", "charge_pump"),
])
def test_heading_alias_of_one_block_type_names_that_block(heading, btype):
    types = ("adc", "dac", "delta_sigma", "por", "bandgap", "pll", "esd",
             "charge_pump")
    by, unattached = _attach(heading + "\n\n" + _CONVERTER_ROWS, *types)
    assert by[btype]["spec"] is not None
    assert all(by[t]["spec"] is None for t in types if t != btype)
    assert unattached == []


@pytest.mark.parametrize("context", [
    "| Type | successive approximation |\n",          # an architecture name
    "| ENOB | ≥ 9.5 bit |\n",                         # a quantity only it has
    "| Linearity | ±1 LSB, no missing codes |\n",
])
def test_bare_converter_is_a_candidate_the_table_rows_confirm(context):
    doc = "## 4. Converter block\n\n" + _CONVERTER_ROWS + context
    by, unattached = _attach(doc, "adc", "dac", "ldo")
    assert _numbers(_row(by["adc"], "Resolution")) == {"target": 10.0}
    assert "`Converter` alone could mean" in by["adc"]["spec"]["attributed_by"]
    assert by["dac"]["spec"] is None and by["ldo"]["spec"] is None
    assert unattached == []


def test_candidate_is_confirmed_by_the_lead_paragraph_or_the_parent_heading():
    lead = ("## Converter\n\nA successive-approximation core with a "
            "sampling front end.\n\n" + _CONVERTER_ROWS)
    assert _attach(lead, "adc")[0]["adc"]["spec"] is not None
    parent = ("# Analog-to-digital path\n\nOverview.\n\n### Converter\n\n"
              + _CONVERTER_ROWS)
    assert _attach(parent, "adc")[0]["adc"]["spec"] is not None


def test_unconfirmed_candidate_is_not_attached_and_says_why():
    """A step-down converter is a converter too. Nothing in its section says
    analog-to-digital, so the detected ADC does not get its table."""
    doc = ("## 5. Converter\n\n| Parameter | Target |\n|---|---|\n"
           "| Output voltage | 1.2 V |\n| Switching frequency | 2 MHz |\n"
           "| Efficiency | ≥ 85 % |\n")
    by, unattached = _attach(doc, "adc")
    assert by["adc"]["spec"] is None
    assert len(unattached) == 1
    reason = unattached[0]["reason"]
    assert "`Converter` alone could mean" in reason
    assert "nothing in the section" in reason and "confirms `adc`" in reason
    assert unattached[0]["rows"] == ["Output voltage", "Switching frequency",
                                     "Efficiency"]


def test_contradicted_candidate_is_not_attached_and_says_why():
    doc = ("## Converter\n\n| Parameter | Target |\n|---|---|\n"
           "| Type | R-2R ladder |\n| Resolution | 8 bit |\n"
           "| Glitch | ≤ 1 nV·s |\n")
    by, unattached = _attach(doc, "adc")
    assert by["adc"]["spec"] is None
    assert "contradicts `adc`" in unattached[0]["reason"]
    assert "(dac)" in unattached[0]["reason"]
    # the same table belongs to the detected DAC when there is one
    by, unattached = _attach(doc, "adc", "dac")
    assert by["dac"]["spec"] is not None and by["adc"]["spec"] is None
    assert unattached == []


def test_candidate_whose_section_names_two_of_its_types_is_not_attached():
    doc = ("## Converter\n\n| Parameter | Target |\n|---|---|\n"
           "| Type | SAR with a current-steering stage |\n"
           "| Resolution | 8 bit |\n")
    by, unattached = _attach(doc, "adc")
    assert by["adc"]["spec"] is None
    assert "and also" in unattached[0]["reason"]


def test_candidate_wording_with_no_block_of_such_a_type_detected():
    by, unattached = _attach("## Converter\n\n" + _CONVERTER_ROWS, "ldo")
    assert by["ldo"]["spec"] is None
    assert "no analog block of such a type is detected" in unattached[0]["reason"]


def test_candidate_wording_beside_a_named_block_names_two():
    """`<candidate wording> and <named block>` over one table: the section
    confirms the candidate, so the heading names two blocks, not one."""
    rows = _CONVERTER_ROWS + "| Type | SAR |\n"
    by, unattached = _attach("## Converter and bandgap\n\n" + rows,
                             "adc", "bandgap")
    assert by["adc"]["spec"] is None and by["bandgap"]["spec"] is None
    assert "more than one" in unattached[0]["reason"]
    # an unconfirmed candidate does not take the table from the named block
    by, unattached = _attach("## Bandgap for the converter\n\n"
                             "| Parameter | Target |\n|---|---|\n"
                             "| Output voltage | 1.2 V |\n", "adc", "bandgap")
    assert by["bandgap"]["spec"] is not None and by["adc"]["spec"] is None


def test_a_heading_that_names_the_block_outranks_a_candidate_heading():
    doc = ("## Converter\n\n" + _CONVERTER_ROWS + "| Type | SAR |\n\n"
           "## ADC\n\n| Parameter | Target |\n|---|---|\n| Resolution | 12 bit |\n")
    by, unattached = _attach(doc, "adc")
    assert by["adc"]["spec"]["heading"] == "ADC"
    assert "already carries a structured spec" in unattached[0]["reason"]


def test_exclusive_quantities_are_not_read_in_a_heading(tmp_path):
    """They confirm a candidate inside its section; they neither name a block
    in a heading nor change which blocks are detected."""
    by, unattached = _attach("## Aperture budget\n\n" + _CONVERTER_ROWS, "adc")
    assert by["adc"]["spec"] is None and len(unattached) == 1
    l5 = _generate_l5(tmp_path, "# Core\n\nThe 3 V analog path has no "
                      "missing codes and an aperture of 1 ns.\n")
    assert "adc" not in {b["type"] for b in l5["analog_blocks"]}


# ── P. only the converter's table reaches the converter block ───────────────
_SEVERAL_BLOCKS = """\
# Data acquisition path

Readings end up in an ADC.

## 2. Targets per block

### 2.1 Input multiplexer

| Parameter | Target | Verified by |
| --- | --- | --- |
| On resistance | ≤ 120 Ω | bench |
| Leakage | ≤ 2 nA | bench |

### 2.2 Level shifter

| Parameter | Target | Verified by |
| --- | --- | --- |
| Gain | 1 or 3 | |
| Output swing | 0.8 Vpp toward the ADC | range check |
| Bias DAC | 5 bit, ±40 mV | |
| Delay | ≤ 15 ns | |

### 2.3 Converter stage

| Parameter | Target | Verified by |
| --- | --- | --- |
| Type | successive approximation, single-ended | trade study |
| Resolution | 12 bit; SNR ≥ 70 dB (11.3 effective bits) | bench |
| Rate | ≥ 200 kS/s | 16 samples in 80 µs |
| Input range | 1 Vpp | |

### 2.4 Status outputs

| Block | Target | Source |
| --- | --- | --- |
| Indicator | 0 to 3.3 V, 4 bit | bench |

## 3. ADC settings

| Item | Value |
| --- | --- |
| Default gain | 2 |
| Samples | 4 |
"""


def test_only_the_converter_table_reaches_the_converter_block():
    by, unattached = _attach(_SEVERAL_BLOCKS, "adc", "esd", "por")
    assert [r["name"] for r in _rows(by["adc"])] == [
        "Type", "Resolution", "SNR", "effective bits", "Sampling rate",
        "Input range"]
    assert by["esd"]["spec"] is None and by["por"]["spec"] is None
    # the other blocks' tables are visible, the generic ones are not tables
    assert [u["heading"] for u in unattached] == [
        "2.1 Input multiplexer", "2.2 Level shifter"]
    assert all("no detected analog block" in u["reason"] for u in unattached)


def test_the_same_holds_when_the_other_blocks_types_are_detected_too():
    """A DAC row and an ADC mention in the level-shifter table do not make
    that table the DAC's or the ADC's."""
    by, unattached = _attach(_SEVERAL_BLOCKS, "adc", "dac", "opamp")
    assert _rows(by["adc"])[0]["source_line"] == _line_of(
        _SEVERAL_BLOCKS, "| Type | successive approximation")
    assert by["dac"]["spec"] is None and by["opamp"]["spec"] is None
    assert len(unattached) == 2


# ── L. one header alias table; column order does not matter ─────────────────
@pytest.mark.parametrize("header, order", [
    ("| Parameter | Target | Verified by |", (0, 1, 2)),
    ("| Closure | Value | Characteristic |", (2, 1, 0)),
    ("| Nominal | Method | Specification |", (1, 2, 0)),
    ("| Spec | Verification | Requirement |", (0, 2, 1)),
])
def test_alias_header_words_and_column_order_give_the_same_rows(header, order):
    body = [("Resolution", "12 bit; SNR ≥ 70 dB", "noise budget"),
            ("Rate", "≥ 200 kS/s", "16 samples in 80 µs"),
            ("Supply", "3 V analog; core rail 1 V", "")]

    def table(head, cols):
        return "## ADC\n\n" + head + "\n|---|---|---|\n" + "".join(
            "| " + " | ".join(row[c] for c in cols) + " |\n" for row in body)
    reference = _rows(_attach(table("| Parameter | Target | Verified by |",
                                    (0, 1, 2)), "adc")[0]["adc"])
    rows = _rows(_attach(table(header, order), "adc")[0]["adc"])
    assert rows == reference
    assert len(rows) == 5


@pytest.mark.parametrize("header, order", [
    ("| Parameter | Min | Typ | Max | Unit |", (0, 1, 2, 3, 4)),
    ("| Units | Maximum | Characteristic | Nominal | Minimum |", (4, 3, 0, 2, 1)),
    ("| Typical | Unit | Min. | Spec | Max. |", (2, 4, 1, 0, 3)),
])
def test_min_typ_max_unit_columns_in_any_order_give_the_same_rows(header, order):
    body = [("Output voltage", "1.1", "1.2", "1.3", "V"),
            ("Supply rejection", "40", "", "", "dB"),
            ("Dropout", "", "", "250", "mV")]
    doc = "## LDO\n\n" + header + "\n|---|---|---|---|---|\n" + "".join(
        "| " + " | ".join(row[c] for c in order) + " |\n" for row in body)
    rows = _rows(_attach(doc, "ldo")[0]["ldo"])
    assert [(r["name"], _numbers(r), r["unit"]) for r in rows] == [
        ("Output voltage", {"target": 1.2, "min": 1.1, "max": 1.3}, "V"),
        ("Supply rejection", {"min": 40.0}, "dB"),
        ("Dropout", {"max": 250.0}, "mV")]


def test_the_header_alias_table_is_one_structure():
    """Every header wording the reader accepts is a row of one table."""
    roles = P1._V455_HEADER_ROLES
    assert set(roles) == {"name", "value", "min", "max", "range", "unit",
                          "verification"}
    for role, aliases in roles.items():
        for alias in aliases:
            got = P1._v455_header_roles(
                ["Parameter" if role != "name" else alias,
                 alias if role != "name" else "Target", "Target"])
            assert got is not None and role in got, (role, alias)


# ── M. the comparator exactly as written ────────────────────────────────────
@pytest.mark.parametrize("cell, comparator", [
    ("≥ 60 dB", "≥"), (">= 60 dB", ">="), ("at least 60 dB", "at least"),
    ("≤ 2 mV", "≤"), ("<= 2 mV", "<="), ("up to 40 mA", "up to"),
    ("max 40 mA", "max"), ("40 mA max", "max"), ("2 V (min)", "(min)"),
    ("within ±5 %", "within ±"), ("±5 %", "±"), ("+/-0.5 LSB", "+/-"),
    ("~30 µA", "~"), ("about 30 µA", "about"), ("≈ 30 µA", "≈"),
])
def test_comparator_is_kept_as_written_next_to_the_value(cell, comparator):
    doc = f"## LDO\n\n| Parameter | Target |\n|---|---|\n| Quantity | {cell} |\n" + _BINDS
    row = _row(_attach(doc, "ldo")[0]["ldo"], "Quantity")
    assert row["comparator"] == comparator
    assert _numbers(row), "the field sits next to min / max / target"


@pytest.mark.parametrize("cell", ["30 µA", "0.3 to 2.7 V", "10-bit", "typ 1.2 V",
                                  "on-chip"])
def test_a_cell_without_a_comparator_gets_none(cell):
    doc = f"## LDO\n\n| Parameter | Target |\n|---|---|\n| Quantity | {cell} |\n" + _BINDS
    assert "comparator" not in _row(_attach(doc, "ldo")[0]["ldo"], "Quantity")


def test_comparator_of_a_clause_belongs_to_that_clause_only():
    adc = _attach(_PLAIN, "adc")[0]["adc"]
    assert "comparator" not in _row(adc, "Resolution")
    assert _row(adc, "SNR")["comparator"] == "≥"
    assert _row(adc, "linearity error")["comparator"] == "within ±"
    assert _row(adc, "Sampling rate")["comparator"] == "≥"


# ── N. the verification column is its own field ─────────────────────────────
@pytest.mark.parametrize("column", [
    "Closed by", "Closure", "Closing item", "Verified by",
    "Verification", "Verification method", "Method", "Test method",
    "Confirmed by", "Checked by", "Validated by"])
def test_verification_column_is_kept_apart_and_gives_no_number(column):
    doc = (f"## ADC\n\n| Parameter | Target | {column} | Conditions |\n"
           "|---|---|---|---|\n"
           "| Rate | ≥ 200 kS/s | 16 samples in 80 µs | 25 °C |\n"
           "| Latency | | ≤ 3 cycles in simulation | |\n"
           "| Resolution | 12 bit | | |\n")
    adc = _attach(doc, "adc")[0]["adc"]
    rate = _row(adc, "Sampling rate")
    assert rate["verification"] == "16 samples in 80 µs"
    assert _numbers(rate) == {"min": 200.0} and rate["unit"] == "kS/s"
    assert rate["note"] == "Conditions: 25 °C", "notes stay notes"
    latency = _row(adc, "Latency")
    assert _numbers(latency) == {} and latency["unit"] is None
    assert latency["verification"] == "≤ 3 cycles in simulation"
    assert "verification" not in _row(adc, "Resolution")
    values = [v for r in _rows(adc) for v in _numbers(r).values()]
    assert not {16.0, 80.0, 3.0, 25.0} & set(values)


def test_a_column_in_another_wording_stays_note_text():
    doc = ("## ADC\n\n| Parameter | Target | Test conditions | Owner |\n"
           "|---|---|---|---|\n| Resolution | 12 bit | 25 °C | analog |\n")
    row = _row(_attach(doc, "adc")[0]["adc"], "Resolution")
    assert "verification" not in row
    assert row["note"] == "Test conditions: 25 °C; Owner: analog"


# ── O. program first, cited candidates second, program validates ────────────
def _line_of(doc, fragment):
    hits = [i for i, line in enumerate(doc.split("\n"), 1) if fragment in line]
    assert len(hits) == 1, (fragment, hits)
    return hits[0]


def _candidate_project(tmp_path, candidates, *types, doc=_PLAIN):
    by = _attach(doc, *(types or ("adc",)), fname="frontend.md")[0]
    for b in by.values():
        b.update(evidence="frontend.md (keyword)", evidence_paragraph="")
    project = make_project(tmp_path, list(by.values()))
    (project / "input/docs").mkdir(parents=True)
    (project / "input/docs/frontend.md").write_text(doc, encoding="utf-8")
    if candidates is not None:
        path = project / "requirements/base_A1/spec_candidates.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"candidates": candidates},
                                   ensure_ascii=False), encoding="utf-8")
    return project


def _supply_candidate(**changes):
    cand = {"block": "adc", "name": "Supply voltage", "comparator": "",
            "number": 3, "unit": "V",
            "citation": {"document": "frontend.md",
                         "line": _line_of(_PLAIN, "| Supply |"),
                         "quote": "3 V"}}
    citation = {k[5:]: changes.pop(k) for k in list(changes) if k.startswith("cite_")}
    cand["citation"].update(citation)
    cand.update(changes)
    return cand


def test_handoff_lists_what_the_program_recognised_and_could_not_determine(tmp_path):
    project = _candidate_project(tmp_path, None)
    assert run_prog(A1, project).returncode == 0
    handoff = read_json(bdir(project, "adc") / "spec.json")["_provenance"]["ai_handoff"]
    assert handoff["skill"] == "analog-spec-extract"
    assert handoff["candidate_file"] == "requirements/base_A1/spec_candidates.json"
    listed = {(a["name"], a["source_line"]) for a in handoff["ambiguous"]}
    assert listed == {
        ("linearity error", _line_of(_PLAIN, "| Resolution |")),
        ("tempco", _line_of(_PLAIN, "| Reference |")),
        ("Supply", _line_of(_PLAIN, "| Supply |")),
        ("core rail", _line_of(_PLAIN, "| Supply |"))}
    supply = next(a for a in handoff["ambiguous"] if a["name"] == "Supply")
    assert supply["document"] == "frontend.md" and supply["target"] == 3.0
    assert "binds no consumer quantity" in supply["reason"]
    assert handoff["missing"] == []


def test_handoff_lists_a_number_that_could_not_be_read(tmp_path):
    doc = ("## ADC\n\n| Parameter | Target |\n|---|---|\n"
           "| Resolution | 12 bit |\n| Gain steps | 1, 2, 4 |\n"
           "| Input range | 0.2 to 1.8 V in 4 settings, 1 V at reset |\n")
    project = _candidate_project(tmp_path, None, doc=doc)
    assert run_prog(A1, project).returncode == 0
    handoff = read_json(bdir(project, "adc") / "spec.json")["_provenance"]["ai_handoff"]
    reasons = {a["name"]: a["reason"] for a in handoff["ambiguous"]}
    assert "no single value could be read" in reasons["Gain steps"]
    assert "carries a number that was not read" in reasons["Input range"]
    assert "Resolution" not in reasons


def test_handoff_lists_the_quantities_the_next_steps_read_and_do_not_find(tmp_path):
    doc = ("## Delta-sigma modulator\n\n| Parameter | Target |\n|---|---|\n"
           "| OSR | 128 |\n| ENOB | ≥ 12 bit |\n\n"
           "## LDO\n\n| Parameter | Target |\n|---|---|\n| PSRR | ≥ 40 dB |\n")
    project = _candidate_project(tmp_path, None, "delta_sigma", "ldo", doc=doc)
    assert run_prog(A1, project).returncode == 0
    missing = read_json(bdir(project, "delta_sigma") / "spec.json")[
        "_provenance"]["ai_handoff"]["missing"]
    names = {m["quantity"] for m in missing}
    assert {"fclk", "order", "vref"} <= names and not {"osr", "enob"} & names
    assert all("requires_bound" in m["needed_by"] for m in missing)
    # A2 requires nothing bound for an LDO and A4 grades against no plugin
    # default, so nothing is missing and the LDO gets no hand-off.
    assert read_json(bdir(project, "ldo") / "spec.json")[
        "_provenance"]["ai_handoff"] is None


def test_gap_block_hands_the_lists_and_the_candidate_file_over(tmp_path):
    project = _candidate_project(tmp_path, None, "adc", "esd")
    assert run_prog(A1, project).returncode == 0
    handoff = read_json(bdir(project, "esd") / "spec_gap.json")["ai_handoff"]
    assert handoff["candidate_file"] == "requirements/base_A1/spec_candidates.json"
    assert handoff["ambiguous"] == []
    assert handoff["missing"] == []
    assert "citation{document, line, quote}" in handoff["candidate_needs"]


def test_candidate_with_a_correct_citation_is_accepted(tmp_path):
    project = _candidate_project(tmp_path, [_supply_candidate()])
    cp = run_prog(A1, project)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert "1 accepted, 0 rejected" in cp.stdout
    body = read_json(bdir(project, "adc") / "spec.json")
    row = next(s for s in body["specs"] if s["name"] == "vin")
    assert row["target"] == 3.0 and row["unit"] == "V"
    assert row["origin"] == "ai_candidate"
    assert row["proposed_name"] == "Supply voltage"
    cite = row["citation"]
    assert (cite["document"], cite["line"], cite["quote"]) == (
        "frontend.md", _line_of(_PLAIN, "| Supply |"), "3 V")
    assert cite["path"] == "input/docs/frontend.md"
    assert sorted(cite) == ["document", "line", "path", "quote"]
    report = body["_provenance"]["ai_candidates"]
    assert report["accepted"] == ["vin"] and report["rejected"] == []
    assert body["extraction_strategy"].endswith("_and_validated_candidates")
    # the rows the program extracted itself are untouched and carry no origin
    assert next(s for s in body["specs"] if s["name"] == "resolution").get(
        "origin") is None
    # the clause the candidate settled leaves the ambiguous list
    assert "Supply" not in {a["name"] for a in
                            body["_provenance"]["ai_handoff"]["ambiguous"]}
    assert run_prog(GATE_A1, project, "--block", "adc").returncode == 0
    # numbers in a row are spec values only (downstream scans rows by unit)
    assert {k for k, v in row.items() if isinstance(v, (int, float))
            and not isinstance(v, bool)} == {"target"}


def test_accepted_values_are_the_programs_reading_of_the_quote(tmp_path):
    cand = {"block": "adc", "name": "PSRR", "comparator": "≥", "number": 55,
            "unit": "dB", "citation": {"document": "frontend.md", "line": 3,
                                       "quote": "≥ 55 dB"}}
    doc = "## ADC\n\nSupply rejection is ≥ 55 dB at 1 kHz.\n\n" + _CONVERTER_ROWS
    project = _candidate_project(tmp_path, [cand], doc=doc)
    assert run_prog(A1, project).returncode == 0
    row = next(s for s in read_json(bdir(project, "adc") / "spec.json")["specs"]
               if s["name"] == "psrr")
    assert row["min"] == 55.0 and "target" not in row
    assert row["comparator"] == "≥" and row["unit"] == "dB"


@pytest.mark.parametrize("changes, reason", [
    ({"cite_line": 1}, "the quote is not on line 1"),
    ({"cite_quote": "3.3 V"}, "the quote is not on line"),
    ({"cite_document": "other.md"}, "is not an input document of this project"),
    ({"cite_document": "../outside.md"}, "is not an input document of this project"),
    ({"number": 5}, "the quote reads as target 3 V"),
    ({"unit": "mV"}, "the quote reads as target 3 V"),
    ({"comparator": "≥"}, "the quote reads as target 3 V"),
    ({"cite_quote": "3"}, "the quote leaves out the unit `V`"),
    ({"name": "Rail"}, "binds no quantity in the consumer vocabulary"),
    ({"citation": None}, "the citation needs"),
    ({"number": "three"}, "is not a number"),
])
def test_candidate_with_a_wrong_citation_is_rejected_with_the_reason(
        tmp_path, changes, reason):
    project = _candidate_project(tmp_path, [_supply_candidate(**changes)])
    cp = run_prog(A1, project)
    assert cp.returncode == 0 and "0 accepted, 1 rejected" in cp.stdout
    body = read_json(bdir(project, "adc") / "spec.json")
    assert "vin" not in {s["name"] for s in body["specs"]}
    assert all(s.get("origin") is None for s in body["specs"])
    rejected = body["_provenance"]["ai_candidates"]["rejected"]
    assert len(rejected) == 1 and reason in rejected[0]["reason"]
    assert rejected[0]["candidate"]["block"] == "adc"
    assert body["extraction_strategy"] == "l5_structured_bind"


def test_a_quote_that_drops_the_written_comparator_is_rejected(tmp_path):
    cand = {"block": "adc", "name": "Sampling frequency", "comparator": "",
            "number": 200, "unit": "kS/s",
            "citation": {"document": "frontend.md",
                         "line": _line_of(_PLAIN, "| Rate |"),
                         "quote": "200 kS/s"}}
    project = _candidate_project(tmp_path, [cand])
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "adc") / "spec.json")
    rejected = body["_provenance"]["ai_candidates"]["rejected"]
    assert "leaves out `≥`" in rejected[0]["reason"]
    rate = next(s for s in body["specs"] if s["name"] == "fclk")
    assert rate["min"] == 200.0 and rate.get("origin") is None


def test_candidate_that_contradicts_a_program_extracted_row_is_rejected(tmp_path):
    doc = _PLAIN + "\nAn earlier draft asked for 10 bit.\n"
    cand = {"block": "adc", "name": "Resolution", "comparator": "",
            "number": 10, "unit": "bit",
            "citation": {"document": "frontend.md",
                         "line": _line_of(doc, "earlier draft"),
                         "quote": "10 bit"}}
    same = {"block": "adc", "name": "Number of bits", "comparator": "",
            "number": 12, "unit": "bit",
            "citation": {"document": "frontend.md",
                         "line": _line_of(doc, "| Resolution |"),
                         "quote": "12 bit"}}
    project = _candidate_project(tmp_path, [cand, same], doc=doc)
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "adc") / "spec.json")
    res = next(s for s in body["specs"] if s["name"] == "resolution")
    assert res["target"] == 12.0 and res.get("origin") is None
    reasons = [r["reason"] for r in body["_provenance"]["ai_candidates"]["rejected"]]
    assert "contradicts the program-extracted row `resolution`" in reasons[0]
    assert "already binds `resolution` to this value" in reasons[1]


def test_candidate_quoting_the_verification_column_is_rejected(tmp_path):
    doc = ("## ADC\n\n| Parameter | Target | Verified by |\n|---|---|---|\n"
           "| Resolution | 12 bit | bench |\n"
           "| Rate | ≥ 200 kS/s | 16 samples in 80 µs |\n")
    cands = [{"block": "adc", "name": name, "comparator": "", "number": number,
              "unit": unit, "citation": {"document": "frontend.md", "line": 6,
                                         "quote": quote}}
             for name, number, unit, quote in (
                 ("Oversampling ratio", 16, None, "16 samples in 80 µs"),
                 ("Reference voltage", 80, "µs", "80 µs"))]
    project = _candidate_project(tmp_path, cands, doc=doc)
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "adc") / "spec.json")
    assert {s["name"] for s in body["specs"]} == {"fclk", "resolution"}
    reasons = [r["reason"] for r in body["_provenance"]["ai_candidates"]["rejected"]]
    assert len(reasons) == 2 and all("verification column" in r for r in reasons)


def test_candidate_citing_a_row_extracted_for_another_block_is_rejected(tmp_path):
    doc = ("## ADC\n\n| Parameter | Target |\n|---|---|\n| Resolution | 12 bit |\n\n"
           "## LDO\n\n| Parameter | Target |\n|---|---|\n| Supply | 3 V |\n"
           "| Dropout | 0.2 V |\n")
    cand = {"block": "adc", "name": "Supply voltage", "comparator": "",
            "number": 3, "unit": "V",
            "citation": {"document": "frontend.md",
                         "line": _line_of(doc, "| Supply |"), "quote": "3 V"}}
    project = _candidate_project(tmp_path, [cand], "adc", "ldo", doc=doc)
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "adc") / "spec.json")
    assert [s["name"] for s in body["specs"]] == ["resolution"]
    assert "extracted for block `ldo`" in body[
        "_provenance"]["ai_candidates"]["rejected"][0]["reason"]


def test_candidates_alone_give_a_gap_block_its_spec_or_leave_the_gap(tmp_path):
    doc = _PLAIN + "\nThe pad clamp conducts at a forward voltage of 0.7 V.\n"
    line = _line_of(doc, "pad clamp")
    good = {"block": "esd", "name": "Forward voltage", "comparator": "",
            "number": 0.7, "unit": "V",
            "citation": {"document": "frontend.md", "line": line, "quote": "0.7 V"}}
    project = _candidate_project(tmp_path / "good", [good], "adc", "esd", doc=doc)
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "esd") / "spec.json")
    assert [(s["name"], s["target"], s["unit"], s["origin"])
            for s in body["specs"]] == [("vout", 0.7, "V", "ai_candidate")]
    assert not (bdir(project, "esd") / "spec_gap.json").exists()
    assert run_prog(GATE_A1, project, "--block", "esd").returncode == 0

    bad = dict(good, citation=dict(good["citation"], line=line - 1))
    project = _candidate_project(tmp_path / "bad", [bad], "adc", "esd", doc=doc)
    assert run_prog(A1, project).returncode == 0
    assert not (bdir(project, "esd") / "spec.json").exists()
    gap = read_json(bdir(project, "esd") / "spec_gap.json")
    assert gap["spec_json_written"] is False
    assert "the quote is not on line" in gap["ai_candidates"]["rejected"][0]["reason"]


def test_candidate_for_an_undeclared_block_is_reported_not_dropped(tmp_path):
    project = _candidate_project(tmp_path, [_supply_candidate(block="pll")])
    out = tmp_path / "report.json"
    assert run_prog(A1, project, "--json", str(out)).returncode == 0
    report = read_json(out)["ai_candidates"]
    assert report["accepted"] == 0 and report["rejected"] == 0
    assert [c["block"] for c in report["for_no_declared_block"]] == ["pll"]


def test_no_candidate_file_changes_nothing_in_the_emitted_spec(tmp_path):
    project = _candidate_project(tmp_path, None)
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "adc") / "spec.json")
    assert "ai_candidates" not in body["_provenance"]
    assert body["extraction_strategy"] == "l5_structured_bind"
    assert all("origin" not in s and "citation" not in s for s in body["specs"])


def test_comparator_and_verification_reach_spec_json_as_text(tmp_path):
    project = _candidate_project(tmp_path, None)
    assert run_prog(A1, project).returncode == 0
    specs = {s["name"]: s for s in
             read_json(bdir(project, "adc") / "spec.json")["specs"]}
    assert specs["fclk"]["comparator"] == "≥"
    assert specs["fclk"]["verification"] == "timing budget"
    assert "comparator" not in specs["resolution"]
    assert specs["resolution"]["verification"] == "bench"


# ── Q. a sampling rate in samples per second is a frequency downstream ──────
@pytest.mark.parametrize("unit, hz", [
    ("S/s", 1.0), ("kS/s", 1e3), ("MS/s", 1e6), ("GS/s", 1e9),
    ("Sa/s", 1.0), ("kSa/s", 1e3), ("MSa/s", 1e6), ("GSa/s", 1e9),
    ("SPS", 1.0), ("sps", 1.0), ("kSPS", 1e3), ("ksps", 1e3), ("MSPS", 1e6),
    ("Msps", 1e6), ("Hz", 1.0), ("kHz", 1e3), ("MHz", 1e6),
])
def test_samples_per_second_converts_as_the_frequency_it_is(unit, hz):
    import analog_a9_cosim_emit as A9
    import flow_native_analog as FNA
    assert A9._UNIT_HZ[unit.casefold()] == hz
    # a native 2 MHz measurement, stated in the unit the spec declares
    value, error = FNA._source_unit_value(2.0e6, "fclk", {"unit": unit}, "Hz")
    assert error == "" and value == pytest.approx(2.0e6 / hz)


@pytest.mark.parametrize("unit", ["kbit/s", "V/µs", "fps", "kS", "samples"])
def test_other_rate_units_are_still_refused(unit):
    import flow_native_analog as FNA
    value, error = FNA._source_unit_value(2.0e6, "fclk", {"unit": unit}, "Hz")
    assert value is None and "cannot be converted" in error


def test_clock_points_in_samples_per_second_are_run_at_that_frequency():
    import analog_a9_cosim_emit as A9
    row = {"stimulus": {"kind": "clock", "unit": "kS/s", "points": [250, 500]}}
    assert A9._points(row, {}) == [("f0", 250e3, None), ("f1", 500e3, None)]


@pytest.mark.parametrize("declared, admitted", [
    ("MHz", True), ("MS/s", True), ("MSa/s", True), ("Msps", True),
    ("MSPS", True),
    # nothing is scaled at this step, for hertz or for samples
    ("kHz", False), ("kS/s", False), ("V", False),
])
def test_topology_admission_reads_samples_per_second_as_frequency(declared, admitted):
    import analog_a2_topology_emit as A2
    lib = {A2.REQUIRES_BOUND_KEY: {"fclk": {"unit": "MHz", "why": "clock"}}}
    refusals = A2.entry_admission(lib, {"fclk": 1.0}, {"fclk": declared}, {})
    assert (refusals == []) is admitted
    if not admitted:
        assert refusals[0]["requirement"] == "spec_unit"
        assert refusals[0]["declared_unit"] == declared, "reported as written"


def test_the_producer_still_keeps_the_unit_as_written(tmp_path):
    project = _candidate_project(tmp_path, None)
    assert run_prog(A1, project).returncode == 0
    rate = next(s for s in read_json(bdir(project, "adc") / "spec.json")["specs"]
                if s["name"] == "fclk")
    assert (rate["min"], rate["unit"]) == (200.0, "kS/s")


# ═══ second review round ════════════════════════════════════════════════════
def _doc(heading, rows="| Dropout | 0.2 V |\n| Resolution | 12 bit |\n",
         header="| Parameter | Target |", lead=""):
    cols = header.count("|") - 1
    return (f"## {heading}\n\n{lead}{header}\n" + "|---" * cols + "|\n" + rows)


def _cell(cell, btype="ldo"):
    """The rows read from ONE value cell of a row named `Quantity`."""
    rows = _rows(_attach(_doc(btype.upper(), f"| Quantity | {cell} |\n" + _BINDS),
                         btype)[0][btype])
    return [r for r in rows if r.get("parent", r["name"]) == "Quantity"]


# ── the canonical table keeps its reading wherever base read it ─────────────
_TWO_TABLES = """\
## Block B — `ldo` : regulator

| Parameter | Value |
|---|---|
| Owner | analog team |
| Revision | 3 |

| Spec | Target | Range | Unit | Note |
|---|---|---|---|---|
| Dropout | 200 | 150–250 | mV | at full load |
| Vout | 1.8 | 1.71–1.89 | V | |
"""
# Recorded from the parser BEFORE the block-spec change, on the document above.
_TWO_TABLES_PINNED = (
    '{"ldo": {"specs": [{"name": "Dropout", "target_raw": "200", "range_raw": '
    '"150–250", "unit": "mV", "note": "at full load", "target": 200.0, "min": '
    '150.0, "max": 250.0}, {"name": "Vout", "target_raw": "1.8", "range_raw": '
    '"1.71–1.89", "unit": "V", "note": null, "target": 1.8, "min": 1.71, '
    '"max": 1.89}], "source": "blocks.md"}}')


def test_canonical_table_after_another_table_under_its_heading_is_still_read():
    tables = P1._v455_parse_block_spec_tables({"blocks.md": _TWO_TABLES})
    assert json.dumps(tables, ensure_ascii=False) == _TWO_TABLES_PINNED
    by, unattached = _attach(_TWO_TABLES, "ldo")
    assert by["ldo"]["spec"] == json.loads(_TWO_TABLES_PINNED)["ldo"]
    # the other table is visible, and takes nothing from the block
    assert [u["rows"] for u in unattached] == [["Owner", "Revision"]]


def _under_identifier(header, row="| Dropout | 200 | 150–250 | mV | at full load |"):
    sep = "|---" * (header.count("|") - 1) + "|"
    doc = f"## Block B — `ldo` : regulator\n\n{header}\n{sep}\n{row}\n"
    return _attach(doc, "ldo")[0]["ldo"]["spec"]


@pytest.mark.parametrize("header", [
    "| Spec | Target | Limits | Unit | Note |",
    "| Spec | Target | Allowed range | Unit | Note |",
    "| Spec | Target | Bounds | Unit | Note |",
    "| Spec | Target | Tolerance band | Unit | Note |",
    "| Spec | Target | Acceptance window | Unit | Note |",
    "| Spec | Target | Spec range | Unit | Note |",
    "| Spec | Target | Min / Max | Unit | Note |",
    "| Spec | Target | Min–Max | Unit | Note |",
    "| Spec | Target | Range | UoM | Note |",
    "| Spec | Target | Range | Dimension | Note |",
    "| Spec | Target | Range | SI unit | Note |",
    "| Spec | Target | Range | Unit | Method |",
    "| Item | Target | Range | Unit | Spec note |",
])
def test_headers_the_old_word_test_accepted_are_still_read_by_position(header):
    """Other words in the third, fourth or fifth column changed nothing
    before, and change nothing now: target, range, unit and note are read
    from the same positions, and the rows carry no new field."""
    assert _under_identifier(header) == {"specs": [{
        "name": "Dropout", "target_raw": "200", "range_raw": "150–250",
        "unit": "mV", "note": "at full load", "target": 200.0, "min": 150.0,
        "max": 250.0}], "source": "blocks.md"}


@pytest.mark.parametrize("header, row, numbers", [
    # a recognised word of ANOTHER role in a canonical position: the old
    # positional reading put a minimum in the target / a unit in the range
    ("| Spec | Min | Target | Max | Unit |", "| Dropout | 150 | 200 | 250 | mV |",
     {"target": 200.0, "min": 150.0, "max": 250.0}),
    ("| Spec | Value | Unit |", "| Dropout | 200 | mV |", {"target": 200.0}),
    ("| Spec | Target | Unit | Note |", "| Dropout | 200 | mV | full load |",
     {"target": 200.0}),
])
def test_only_a_contradicting_role_word_switches_to_the_role_reading(
        header, row, numbers):
    spec = _under_identifier(header, row)
    assert spec["header"] == [c.strip() for c in header.strip("|").split("|")]
    (dropout,) = spec["specs"]
    assert _numbers(dropout) == numbers and dropout["unit"] == "mV"


# ── identifier headings: equality, and the heading's own section ────────────
@pytest.mark.parametrize("heading, btype", [
    ("### 4.2 `port_ctrl` - port controller", "por"),
    ("### `broadcast_en` - enable broadcast frames", "adc"),
    ("### `pullup_cfg`: pad pull configuration register", "pull"),
])
def test_an_identifier_that_only_contains_a_block_name_attaches_nothing(
        heading, btype):
    doc = (heading + "\n\n| Parameter | Value | Description |\n|---|---|---|\n"
           "| Clock frequency | 50 MHz | system clock |\n"
           "| Resolution | 8 bit | address width |\n"
           "| Output voltage | 3.3 V | pad level |\n")
    by, unattached = _attach(doc, btype)
    assert by[btype]["spec"] is None and by[btype]["low_confidence"] is True
    assert "names no detected analog block" in unattached[0]["reason"]


def test_a_heading_without_a_table_does_not_take_the_next_sections_table():
    doc = ("## Block A — `adc` : converter\n\nProse only.\n\n"
           "## Block B — `ldo` : regulator\n\n"
           "| Parameter | Min | Max | Unit |\n|---|---|---|---|\n"
           "| Output voltage | 1.7 | 1.9 | V |\n| Dropout | | 200 | mV |\n")
    by, unattached = _attach(doc, "adc", "ldo")
    assert by["adc"]["spec"] is None
    assert by["ldo"]["spec"]["heading"] == "Block B — `ldo` : regulator"
    assert unattached == []
    # ... nor a plain section's table in between
    doc = ("## Block A — `adc` : converter\n\nProse only.\n\n## Pad ring\n\n"
           "| Parameter | Target |\n|---|---|\n| Output voltage | 3.3 V |\n")
    by, unattached = _attach(doc, "adc")
    assert by["adc"]["spec"] is None
    assert [u["heading"] for u in unattached] == ["Pad ring"]


def _long_table(rows):
    return "".join(f"| Aux quantity {i} with a long descriptive name | {i} mV | "
                   "filler filler filler filler filler |\n" for i in range(rows))


def test_a_long_table_under_an_identifier_heading_is_read_to_its_end():
    doc = ("## Block A — `adc` : converter\n\n| Parameter | Value | Note |\n"
           "|---|---|---|\n" + _long_table(60)
           + "| Supply voltage | 3.3 V | analog |\n| Resolution | 10 bit | last |\n")
    assert len(doc) > 4500
    rows = _rows(_attach(doc, "adc")[0]["adc"])
    assert len(rows) == 62
    assert (_numbers(_row(_attach(doc, "adc")[0]["adc"], "Supply voltage")),
            rows[-1]["name"], rows[-1]["target"]) == ({"target": 3.3},
                                                      "Resolution", 10.0)


def test_a_canonical_row_cut_by_the_search_window_is_not_read_as_a_row():
    heading = "## Block A — `adc` :"
    head = (" converter\n| Spec | Target | Range | Unit | Note |\n"
            "|---|---|---|---|---|\n")
    cut = "| Supply voltage | 123"
    pad = 4000 - len(head) - len(cut) - len("| Filler | 1 | — | mV |  |\n")
    doc = (heading + head + "| Filler | 1 | — | mV | " + "x" * pad + " |\n"
           + cut + "4.5 | — | mV | the search window ends inside the number |\n")
    assert doc[len(heading):len(heading) + 4000].endswith(cut)
    rows = P1._v455_parse_block_spec_tables({"d.md": doc})["adc"]["specs"]
    assert [r["name"] for r in rows] == ["Filler"]


# ── heading aliases and qualified words ─────────────────────────────────────
@pytest.mark.parametrize("heading", [
    "Options A to D", "Test modes a-to-d", "Ports D to A mapping"])
def test_letters_a_to_d_alone_are_not_a_converter(heading):
    by, unattached = _attach(_doc(heading), "adc", "dac")
    assert by["adc"]["spec"] is None and by["dac"]["spec"] is None
    assert "names no detected analog block" in unattached[0]["reason"]


def test_a_to_d_with_the_converter_word_is_the_converter():
    by, _ = _attach(_doc("A-to-D converter"), "adc", "dac")
    assert by["adc"]["spec"] is not None and by["dac"]["spec"] is None


@pytest.mark.parametrize("doc", [
    _doc("Boost converter", lead="Supplies the ADC reference buffer.\n\n"),
    "## ADC supply chain\n\nOverview.\n\n" + _doc("DC-DC converter").replace("##", "###"),
    _doc("DC-DC converter", "| Ripple at ADC supply | 5 mV |\n| Resolution | 8 bit |\n"),
    _doc("Level converter", "| Glitch filter | 10 ns |\n| Resolution | 8 bit |\n"),
    _doc("Time-to-digital converter", "| Aperture | 5 ps |\n| Resolution | 8 bit |\n"),
    _doc("Code conversion", "| ENOB | 9 bit |\n"),
])
def test_a_qualified_converter_is_no_candidate_whatever_its_section_says(doc):
    by, unattached = _attach(doc, "adc", "dac", "delta_sigma")
    assert all(b["spec"] is None for b in by.values())
    assert "names no detected analog block" in unattached[0]["reason"]


@pytest.mark.parametrize("heading, btype", [
    ("Converter and its supplies", "adc"), ("4. Converter block", "adc"),
    ("Data converter", "adc"), ("Successive-approximation converter", "adc"),
    ("SAR converter", "adc"), ("Delta-sigma converter", "delta_sigma"),
])
def test_the_unqualified_word_is_still_a_candidate(heading, btype):
    rows = ("| Type | successive approximation |\n| Resolution | 10 bit |\n"
            if btype == "adc" else "| OSR | 128 |\n")
    by, _ = _attach(_doc(heading, rows), btype, "dac")
    assert by[btype]["spec"] is not None and by["dac"]["spec"] is None


# ── a heading names a block only when it is that block's heading ────────────
@pytest.mark.parametrize("heading, btype", [
    ("No ADC in this revision", "adc"), ("Non-ADC paths", "adc"),
    ("PLL-less clocking", "pll"),
    ("Electrical characteristics (LDO bypassed)", "ldo"),
    ("Por defecto", "por"),
])
def test_a_denied_or_differently_cased_word_names_nothing(heading, btype):
    by, unattached = _attach(_doc(heading), btype)
    assert by[btype]["spec"] is None
    assert "names no detected analog block" in unattached[0]["reason"]


@pytest.mark.parametrize("heading, btype", [
    ("Absolute maximum ratings (incl. ESD)", "esd"),
    ("ADC SPI interface timing", "adc"), ("ADC control registers", "adc"),
    ("ADC driver amplifier", "adc"), ("OTA update parameters", "opamp"),
    ("DLL (data link layer) parameters", "pll"),
    ("Magnitude comparator (digital)", "comparator"),
    ("Buck regulator", "ldo"), ("SAR limits", "adc"),
    ("Crystal load requirements", "oscillator"), ("Bias for the ADC", "adc"),
])
def test_a_mention_among_other_words_is_only_a_candidate(heading, btype):
    """The same table under a heading that IS the block's would attach; here
    nothing in the section confirms the block, so nothing is attached."""
    rows = ("| Clock frequency | 50 MHz |\n| Output voltage | 1.2 V |\n"
            "| Resolution | 8 bit |\n")
    by, unattached = _attach(_doc(heading, rows), btype)
    assert by[btype]["spec"] is None and by[btype]["low_confidence"] is True
    reason = unattached[0]["reason"]
    assert "among other words" in reason and f"confirms `{btype}`" in reason


@pytest.mark.parametrize("heading, btype", [
    ("ADC", "adc"), ("Main ADC", "adc"), ("12-bit SAR ADC", "adc"),
    ("3.2 RX ADC specification", "adc"), ("ADC (per channel)", "adc"),
    ("ADC: electrical characteristics", "adc"),
    ("Specifications of the ADC", "adc"), ("Targets for the regulator", "ldo"),
    ("Core regulator", "ldo"), ("Low-dropout regulator", "ldo"),
    ("ESD protection", "esd"), ("Bandgap reference", "bandgap"),
    ("Crystal oscillator", "oscillator"), ("Power-on reset", "por"),
])
def test_a_heading_whose_head_is_the_blocks_wording_names_it(heading, btype):
    rows = "| Output voltage | 1.2 V |\n| Resolution | 8 bit |\n"
    by, unattached = _attach(_doc(heading, rows), btype)
    assert by[btype]["spec"] is not None and unattached == []


def test_a_candidate_mention_is_confirmed_by_its_section():
    rows = "| Type | SAR |\n| Resolution | 8 bit |\n"
    by, _ = _attach(_doc("ADC core and sampling network", rows), "adc")
    assert "among other words" in by["adc"]["spec"]["attributed_by"]
    by, _ = _attach(_doc("Buck regulator", "| Dropout | 0.2 V |\n"), "ldo")
    assert "`Dropout` in the section confirms `ldo`" in by["ldo"]["spec"][
        "attributed_by"]


@pytest.mark.parametrize("lead, other", [
    ("Table 4 lists the LDO that supplies it.\n\n", "ldo"),
    ("**PLL parameters**\n\n", "pll"),
])
def test_a_paragraph_that_introduces_another_blocks_table(lead, other):
    rows = "| Output voltage | 1.8 V |\n| Clock frequency | 48 MHz |\n"
    by, unattached = _attach(_doc("ADC", rows, lead=lead), "adc", other)
    assert by["adc"]["spec"] is None and by[other]["spec"] is None
    assert f"({other}), not `adc`" in unattached[0]["reason"]
    # a paragraph that names the block itself changes nothing
    by, _ = _attach(_doc("ADC", rows, lead="The ADC runs from the LDO.\n\n"),
                    "adc", other)
    assert by["adc"]["spec"] is not None


def test_a_table_of_another_subject_whose_rows_mention_a_block_type():
    """Row names that contain a detected block's word do not make the table
    that block's: the heading names another subject."""
    doc = ("# Signal path\n\nThe path ends in an ADC; a DAC trims the offset.\n\n"
           "## 2.1 Input conditioning (per input)\n\n"
           "| Parameter | Target | Verified by |\n| --- | --- | --- |\n"
           "| Gain | 2 | bench |\n| Offset DAC | 7 bit | bench |\n"
           "| Gain DAC | 5 bit, ±30 mV | bench |\n"
           "| Output swing | 0.8 Vpp toward the ADC | range check |\n\n"
           "## 2.2 Converter\n\n| Parameter | Target | Verified by |\n"
           "| --- | --- | --- |\n| Type | successive approximation | section 1 |\n"
           "| Resolution | 12 bit | bench |\n")
    by, unattached = _attach(doc, "adc", "dac")
    assert by["dac"]["spec"] is None and by["dac"]["low_confidence"] is True
    assert by["adc"]["spec"]["heading"] == "2.2 Converter"
    assert [(u["heading"][:18], "no detected analog block" in u["reason"])
            for u in unattached] == [("2.1 Input conditio", True)]


# ── a table no row of which the A-track reads is not attached ───────────────
_UNBINDABLE = ("# Pad ring\n\nEvery pad carries ESD protection; the core runs "
               "from an LDO.\n\n## 2. LDO\n\n| Parameter | Target |\n|---|---|\n"
               "| Output voltage | 1.8 V |\n\n## 3. ESD protection\n\n"
               "| Parameter | Target |\n|---|---|\n| HBM | ≥ 2 kV |\n"
               "| CDM | ≥ 500 V |\n| Latch-up | ≥ 100 mA |\n")


def _l5_project(tmp_path, doc):
    l5 = _generate_l5(tmp_path, doc)
    return l5, {b["type"]: b for b in l5["analog_blocks"]}


def _gate(tmp_path, name):
    import subprocess
    return subprocess.run(
        [sys.executable, "-B", str(Path(P1.__file__).with_name(name)),
         str(tmp_path)], capture_output=True, text=True)


def test_a_table_without_a_bindable_row_leaves_the_block_an_honest_gap(tmp_path):
    l5, by = _l5_project(tmp_path, _UNBINDABLE)
    assert by["esd"]["spec"] is None and by["esd"]["low_confidence"] is True
    assert by["ldo"]["spec"] is not None
    (listed,) = l5["unattached_block_spec_tables"]
    assert listed["heading"] == "3. ESD protection"
    assert listed["rows"] == ["HBM", "CDM", "Latch-up"]
    assert "no row of this table states a value under a name the A-track reads" \
        in listed["reason"]
    # the Phase-1 gate that asks the consumer's own parser still passes
    cp = _gate(tmp_path, "l5_analog_block_spec_actionable_check.py")
    assert cp.returncode == 0, cp.stdout + cp.stderr


@pytest.mark.parametrize("doc, attached", [
    ("", False),
    ("## 2. LDO\n\n| Parameter | Target |\n|---|---|\n| Output voltage | 1.8 V |\n", True),
    ("## 3. ESD protection\n\n| Parameter | Target |\n|---|---|\n| HBM | ≥ 2 kV |\n", False),
    ("## 2. ADC control registers\n\n| Parameter | Value | Description |\n"
     "|---|---|---|\n| Clock frequency | 50 MHz | system clock |\n"
     "| Resolution | 8 bit | register width |\n", False),
])
def test_only_an_attached_table_makes_its_block_an_analog_marker(
        tmp_path, doc, attached):
    """An attached table clears `low_confidence`, and the class profiler reads
    such a block as analog evidence — exactly as it does for the canonical
    shape. A table that is not attached changes nothing."""
    import ic_class_profile as ICP
    lead = ("# Sensor node\n\nThe analog front end has an LDO and ESD protection "
            "on every pad, and digitises with an ADC.\n\n")
    l5, by = _l5_project(tmp_path, lead + doc)
    assert [b["low_confidence"] for b in by.values()].count(False) == int(attached)
    assert ICP.infer_ic_class_uncached(tmp_path)["has_analog"] is attached


@pytest.mark.parametrize("doc, block_types", [
    (_PROJECT_DOC, {"adc"}),                                  # plain heading
    ("The front end has an ADC.\n\n" + _TWO_TABLES, {"ldo"}),    # canonical after a table
])
def test_the_shipped_generator_attaches_the_same_tables(tmp_path, doc, block_types):
    l5, by = _l5_project(tmp_path, doc)
    assert {t for t, b in by.items() if b.get("spec")} == block_types
    assert _gate(tmp_path, "l5_analog_block_spec_actionable_check.py").returncode == 0


# ── header roles ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("header, rows", [
    ("| Spec ID | Parameter | Min | Max | Unit |",
     "| Q-10 | Resolution | 12 | | bit |\n| Q-11 | Rate | 500 | | kS/s |\n"),
    ("| Min | Unit | Parameter | Spec no. | Max |",
     "| 12 | bit | Resolution | Q-10 | |\n| 500 | kS/s | Rate | Q-11 | |\n"),
    ("| Parameter ID | Characteristic | Min | Max | Unit |",
     "| Q-10 | Resolution | 12 | | bit |\n| Q-11 | Rate | 500 | | kS/s |\n"),
])
def test_an_identifier_column_is_not_the_name_column(header, rows):
    adc = _attach(_doc("ADC", rows, header=header), "adc")[0]["adc"]
    assert [(r["name"], _numbers(r), r["unit"]) for r in _rows(adc)] == [
        ("Resolution", {"min": 12.0}, "bit"),
        ("Sampling rate", {"min": 500.0}, "kS/s")]
    assert "Q-10" in _row(adc, "Resolution")["note"]


@pytest.mark.parametrize("header", [
    "| Parameter we discussed | Value judgement | Comment |",
    "| Parameter | Value | Reset |", "| Parameter | Address | Value |",
    "| Parameter | Default | Value | Access |", "| Bits | Parameter | Value |",
])
def test_prose_headers_and_register_tables_are_not_block_spec_tables(header):
    cols = header.count("|") - 1
    doc = _doc("ADC", "| Resolution | 8 bit |" + " x |" * (cols - 2) + "\n",
               header=header)
    by, unattached = _attach(doc, "adc")
    assert by["adc"]["spec"] is None and unattached == []


def test_an_escaped_pipe_or_a_code_span_does_not_split_a_cell():
    rows = ("| Resolution | 12 \\| 14 bit | selectable |\n"
            "| Mode | `a | b` 3 V | code |\n| Supply voltage | 3.3 V | |\n")
    adc = _attach(_doc("ADC", rows, header="| Parameter | Value | Note |"),
                  "adc")[0]["adc"]
    res = _row(adc, "Resolution")
    assert _numbers(res) == {} and res["target_raw"] == "12 | 14 bit"
    assert res["note"] == "selectable"
    assert _row(adc, "Mode")["target_raw"] == "`a | b` 3 V"
    assert _numbers(_row(adc, "Supply voltage")) == {"target": 3.3}


def test_a_fenced_code_block_holds_neither_a_table_nor_a_heading():
    fenced = ("## ADC\n\n```\n| Parameter | Value |\n|---|---|\n"
              "| Resolution | 99 bit |\n```\n")
    by, unattached = _attach(fenced, "adc")
    assert by["adc"]["spec"] is None and unattached == []
    comment = ("## Build\n\n```sh\n# configure the ADC driver\nmake\n```\n\n"
               "| Parameter | Value |\n|---|---|\n| Clock frequency | 48 MHz |\n")
    by, unattached = _attach(comment, "adc")
    assert by["adc"]["spec"] is None
    assert [u["heading"] for u in unattached] == ["Build"]


# ── Range, Min and Max columns are read by the clause grammar ───────────────
def test_the_range_column_of_a_role_table():
    header = "| Parameter | Typ | Range | Unit | Verified by |"
    rows = ("| Supply voltage | 1.8 | 1.62-1.98 | V | bench |\n"
            "| Temperature | 27 | -40-125 | °C | |\n"
            "| Sampling rate | 500 | 400 to 600 | kS/s | 8 runs of 50 kS/s |\n"
            "| Input range | 2 | 10 mV – 4 V | | sim |\n"
            "| SNR | 70 | 1,000 – 2,000 | dB | |\n"
            "| Supply current | — | 1.5-2.5 | mA | |\n")
    adc = _attach(_doc("ADC", rows, header=header), "adc")[0]["adc"]
    assert _numbers(_row(adc, "Supply voltage")) == {
        "target": 1.8, "min": 1.62, "max": 1.98}
    assert _numbers(_row(adc, "Temperature")) == {
        "target": 27.0, "min": -40.0, "max": 125.0}
    assert _numbers(_row(adc, "Sampling rate")) == {
        "target": 500.0, "min": 400.0, "max": 600.0}
    assert _numbers(_row(adc, "Supply current")) == {"min": 1.5, "max": 2.5}
    # two units, and an ambiguous digit group: written, kept, not read
    for name, written in (("Input range", "10 mV – 4 V"), ("SNR", "1,000 – 2,000")):
        row = _row(adc, name)
        assert set(_numbers(row)) == {"target"}
        assert row["qualifier"] == f"Range: {written}"


def test_min_and_max_columns_take_one_whole_quantity_in_the_rows_unit():
    header = "| Parameter | Min | Typ | Max | Unit | Test method |"
    rows = ("| Input high level | 0.7 × VDD | | | V | |\n"
            "| Input low level | | | 0.3 × VDD | V | |\n"
            "| Dropout | | 150 mV | 0.3 V | | |\n"
            "| Quiescent current | | 1.2 mA | 1.5 mA | | |\n"
            "| ENOB | 10.5 (min) | 11 | | bits | |\n"
            "| Settling | ≥ 3 | | ≤ 10 | µs | |\n"
            "| Clock frequency | | 12 000 000 | | Hz | |\n")
    adc = _attach(_doc("ADC", rows, header=header), "adc")[0]["adc"]
    high, low = _row(adc, "Input high level"), _row(adc, "Input low level")
    assert _numbers(high) == {} and high["qualifier"] == "Min: 0.7 × VDD"
    assert _numbers(low) == {} and low["qualifier"] == "Max: 0.3 × VDD"
    dropout = _row(adc, "Dropout")
    assert _numbers(dropout) == {"target": 150.0} and dropout["unit"] == "mV"
    assert dropout["qualifier"] == "Max: 0.3 V", "another unit is not merged"
    assert _numbers(_row(adc, "Quiescent current")) == {"target": 1.2, "max": 1.5}
    assert _numbers(_row(adc, "ENOB")) == {"target": 11.0, "min": 10.5}
    assert _numbers(_row(adc, "Settling")) == {"min": 3.0, "max": 10.0}
    assert _numbers(_row(adc, "Clock frequency")) == {}


# ── a number is read whole, with its unit, or not at all ────────────────────
@pytest.mark.parametrize("cell", [
    # a decimal is not cut at its point
    "2.7V-5.5V", "1.8V/3.3V", "1.8/3.3 V", "0.7VDD", "3.3-V-tolerant", "2.5x",
    "4.7k", "2.5Gbps", "1.000,5 pF",
    # digit groups
    "2 048 fF", "16 384 codes", "1 000 000 Hz", "1'024 fF", "1 000 Hz",
    # mantissas, exponents, ratios, literals
    "2.5×10^-3 A", "2.5 x 10^-3 A", "10^6", "2^14 codes", "1:8", "3'b101",
    "8 × 8", "0.5 × VDD", "0.5*VDD", "0.5 VDD", "500 µm × 300 µm",
    # a range whose far end is no number
    "0 to VDD", "0 V to VDD",
    # a count before a noun, a number with further numbers
    "16 samples in 80 µs", "8 channels at 100 kS/s each",
    "1 conversion every 1.33 µs", "4 settings: 1, 2, 4, 8", "3 steps of 6 dB",
    "min 10, typ 25, max 40 µA", "12 \\| 14 bit",
    # an expression, a verb, a bound that points nowhere, minutes
    "VDD − 0.3 V", "VDD - 0.3 V", "VCC -0.5 V", "Vin − Vout ≤ 200 mV",
    "exceeds 60 dB", "does not exceed 40 µA", "60 dB or better", "15 min",
    # a unit the grammar does not know is not dropped from behind the number
    "12 MegHz", "400 ksamples/s", "0.5 mm2", "5 V¹", "1 nV·s", "10 fJ/conv-step",
])
def test_cells_that_would_have_given_an_invented_value_give_none(cell):
    rows = _cell(cell)
    assert all(_numbers(r) == {} for r in rows), rows
    assert rows[0]["target_raw"] == cell.replace("\\|", "|")


@pytest.mark.parametrize("cell, numbers, unit", [
    ("1.8Vdc", {"target": 1.8}, "Vdc"), ("3.3 VDC", {"target": 3.3}, "VDC"),
    ("32.768 KHz", {"target": 32.768}, "KHz"), ("12 Mhz", {"target": 12.0}, "Mhz"),
    ("12 MHZ", {"target": 12.0}, "MHZ"), ("400 kSps", {"target": 400.0}, "kSps"),
    ("1200 mVDC", {"target": 1200.0}, "mVDC"), ("1200 mv", {"target": 1200.0}, "mv"),
    ("100 nf", {"target": 100.0}, "nf"), ("10 KΩ", {"target": 10.0}, "KΩ"),
    ("4.7 kOhm", {"target": 4.7}, "kOhm"), ("125 degC", {"target": 125.0}, "degC"),
    ("125 ℃", {"target": 125.0}, "℃"), ("0.5 mm²", {"target": 0.5}, "mm²"),
    ("1 pC", {"target": 1.0}, "pC"), ("100 mVpk-pk", {"target": 100.0}, "mVpk-pk"),
    ("20 µVRMS", {"target": 20.0}, "µVRMS"),
    ("8 nV/sqrt(Hz)", {"target": 8.0}, "nV/sqrt(Hz)"),
    ("8 nV/Hz^0.5", {"target": 8.0}, "nV/Hz^0.5"),
    ("-40 to 125 degC", {"min": -40.0, "max": 125.0}, "degC"),
    # ranges written with other marks
    ("1.62~1.98 V", {"min": 1.62, "max": 1.98}, "V"),
    ("2.7 V ~ 5.5 V", {"min": 2.7, "max": 5.5}, "V"),
    ("-40…+125 °C", {"min": -40.0, "max": 125.0}, "°C"),
    ("-40 ... 125 °C", {"min": -40.0, "max": 125.0}, "°C"),
    # the unit after a tolerance is the value's unit; the tolerance stays text
    ("200 ± 20 mV", {"target": 200.0}, "mV"), ("3.3 ± 0.3 V", {"target": 3.3}, "V"),
    ("1.8 V ± 10 %", {"target": 1.8}, "V"),
    # bounds written after the value
    ("400 kS/s or higher", {"min": 400.0}, "kS/s"),
    ("400 kS/s and above", {"min": 400.0}, "kS/s"),
    ("400+ kS/s", {"min": 400.0}, "kS/s"), ("40 µA or less", {"max": 40.0}, "µA"),
    ("=> 60 dB", {"min": 60.0}, "dB"), ("=< 400 kS/s", {"max": 400.0}, "kS/s"),
    ("15 min.", {"min": 15.0}, None), ("2 V min", {"min": 2.0}, "V"),
])
def test_units_and_bounds_as_documents_write_them(cell, numbers, unit):
    (row,) = _cell(cell)
    assert _numbers(row) == numbers and row["unit"] == unit


@pytest.mark.parametrize("cell, comparator", [
    ("=> 60 dB", "=>"), ("=< 400 kS/s", "=<"), ("400+ kS/s", "+"),
    ("400 kS/s or higher", "or higher"), ("40 µA or less", "or less"),
])
def test_further_comparators_are_kept_as_written(cell, comparator):
    assert _cell(cell)[0]["comparator"] == comparator


def test_the_tolerance_of_a_value_stays_in_the_row_as_text():
    (row,) = _cell("200 ± 20 mV")
    assert row["qualifier"] == "± 20 mV" and "comparator" not in row


def test_a_parenthetical_that_names_its_number_keeps_the_unit_as_written():
    adc = _attach(_PLAIN, "adc")[0]["adc"]
    enob = _row(adc, "effective bits")
    assert _numbers(enob) == {"target": 11.3} and enob["unit"] == "bits"
    rows = _cell("10 bit (9.2 ENOB)", "adc")
    assert [(r["name"], r["unit"]) for r in rows] == [("Quantity", "bit"),
                                                      ("ENOB", None)]


@pytest.mark.parametrize("cell", [
    "40 µA (VIN = 5.5 V)", "≤ 200 mV (Iout = 150 mA, Vin = 2.5 V)",
    "70 dB (fs = 1 MS/s)", "≥ 60 dB, Iout = 10 mA", "≥ 60 dB; Iout = 10 mA",
])
def test_a_condition_written_with_an_equals_sign_stays_with_its_value(cell):
    (row,) = _cell(cell)
    assert "=" in row["qualifier"] and len(_numbers(row)) == 1


# ── which row binds ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("rows, key, value, l5_name", [
    ("| Offset stage | resolution 6 bit, range ±40 mV |\n| Resolution | 16 bit |\n",
     "resolution", 16.0, "Resolution"),
    ("| Input buffer | supply voltage 3.3 V; bandwidth ≥ 4 MHz |\n"
     "| Supply voltage | 1.8 V |\n", "vin", 1.8, "Supply voltage"),
    ("| Output rate | 48 kS/s |\n| Modulator clock | 6.144 MHz |\n",
     "fclk", 6.144, "Modulator clock"),
])
def test_the_tables_own_row_binds_before_a_clause_of_another_row(
        tmp_path, rows, key, value, l5_name):
    adc = _attach(_doc("ADC", rows), "adc")[0]["adc"]
    project = make_project(tmp_path, [adc])
    bound = ARCS.l5_block_specs(project, "adc", "adc")
    assert (bound[key]["value"], bound[key]["raw"]["name"]) == (value, l5_name)


def test_a_clause_of_a_row_that_is_no_quantity_is_listed_not_bound(tmp_path):
    rows = ("| Resolution | 12 bit; SNR ≥ 70 dB |\n"
            "| Offset stage | resolution 8 bit; ENOB 7.5 bit |\n")
    project = _candidate_project(tmp_path, None, doc=_doc("ADC", rows))
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "adc") / "spec.json")
    specs = {s["name"]: s for s in body["specs"]}
    # the clause of a row that IS a quantity of the block binds
    assert specs["snr"]["min"] == 70.0 and specs["resolution"]["target"] == 12.0
    assert "enob" not in specs
    reasons = {(a["name"], a["parent"]): a["reason"]
               for a in body["_provenance"]["ai_handoff"]["ambiguous"]}
    assert "already bound" in reasons[("resolution", "Offset stage")]
    assert "not itself a quantity of this block" in reasons[("ENOB", "Offset stage")]


def test_spec_json_says_where_each_row_came_from(tmp_path):
    project = _candidate_project(tmp_path, None)
    assert run_prog(A1, project).returncode == 0
    specs = {s["name"]: s for s in
             read_json(bdir(project, "adc") / "spec.json")["specs"]}
    assert specs["fclk"]["l5_trace"] == {
        "name_raw": "Rate", "source_line": _line_of(_PLAIN, "| Rate |"),
        "target_raw": "≥ 200 kS/s"}
    trace = specs["snr"]["l5_trace"]
    assert trace["parent"] == "Resolution" and trace["target_raw"] == "SNR ≥ 70 dB"
    assert trace["cell_raw"].startswith("12 bit; SNR")
    assert specs["vindiff"]["l5_trace"]["qualifier"] == "differential"
    for row in specs.values():           # a line number is never a spec value
        assert all(isinstance(v, bool) or not isinstance(v, (int, float))
                   or k in ("target", "min", "max") for k, v in row.items())


def test_canonical_rows_reach_spec_json_without_new_fields(tmp_path):
    blocks = [{"name": "ldo", "type": "ldo", "spec": None, "low_confidence": True,
               "evidence": "blocks.md", "evidence_paragraph": ""}]
    P1._v455_attach_block_specs(blocks, {"blocks.md": _CANONICAL})
    project = make_project(tmp_path, blocks)
    assert run_prog(A1, project).returncode == 0
    for row in read_json(bdir(project, "ldo") / "spec.json")["specs"]:
        assert "l5_trace" not in row and "comparator" not in row


def test_a_typed_target_with_its_unit_in_the_cell_is_not_a_declared_no_bound():
    """`12 bit` with target 12 is the same statement as a bare `12`: a number
    the acceptance step could not use as a bound, not the input declaring in
    words that no bound applies."""
    import analog_acceptance_tb_gen as ACC
    plain = _attach(_doc("ADC", "| Resolution | 12 bit |\n| Gain steps | 1, 2, 4 |\n"),
                    "adc")[0]["adc"]
    canonical = [{"name": "adc", "type": "adc", "spec": None}]
    P1._v455_attach_block_specs(canonical, {"d.md": (
        "## Block A — `adc` : converter\n| Spec | Target | Range | Unit | Note |\n"
        "|---|---|---|---|---|\n| Resolution | 12 | — | bit | |\n")})
    assert ACC._declared_bound_cells(_row(plain, "Resolution")) \
        == ACC._declared_bound_cells(canonical[0]["spec"]["specs"][0]) == []
    assert ACC._declared_bound_cells(_row(plain, "Gain steps")) == ["1, 2, 4"]


# ── cited candidates: the quote is the whole quantity, on a line of the block ─
@pytest.mark.parametrize("line, quote, reason", [
    ("| Output voltage | -5 V | bench |", "5 V", "leaves out the sign"),
    ("| Output voltage | −5 V | bench |", "5 V", "leaves out the sign"),
    ("| Crosstalk | ≤ −60 dB | note 6 |", "60 dB", "leaves out the sign"),
    ("| Crosstalk | ≤ −60 dB | note 6 |", "−60 dB", "leaves out `≤`"),
    ("| Level | 1.2e3 Hz | x |", "3 Hz", "cuts a number in two"),
    ("| Level | 1.2e3 Hz | x |", "1.2", "only part of the quantity"),
    ("| Clock | 12 000 000 Hz | x |", "12", "only part of the quantity"),
    ("| Clock | 12 000 000 Hz | x |", "000 Hz", "cuts a number in two"),
    ("| Level | 10^6 Hz | x |", "6 Hz", "part of an expression"),
    ("| Level | 1/2 LSB | x |", "2 LSB", "part of an expression"),
    ("| Gain | 2.5x | x |", "2.5", "only part of the quantity"),
    ("| Level | 0.7 × VDD | x |", "0.7", "only part of the quantity"),
    ("| Supply | 2.7…5.5 V | bench |", "5.5 V", "cuts a range in two"),
    ("| Supply | 5, 10 or 15 V | bench |", "15 V", "one value of a list"),
    ("| Supply | 3 V analog | bench |", "3", "leaves out the unit `V`"),
    ("| Rate | 8 channels at 100 kS/s each | x |", "8", "only part of the quantity"),
])
def test_a_quote_that_is_a_fragment_of_the_written_quantity_is_refused(
        line, quote, reason):
    fields, why = P1._v455_cited_quantity(line, quote)
    assert fields == {} and reason in why


@pytest.mark.parametrize("line, quote, numbers, unit", [
    ("| Output voltage | -5 V | bench |", "-5 V", {"target": -5.0}, "V"),
    ("| Crosstalk | ≤ −60 dB | note 6 |", "≤ −60 dB", {"max": -60.0}, "dB"),
    ("| Supply | 3 V analog; core rail 1 V | |", "3 V", {"target": 3.0}, "V"),
    ("The reference is 2.5 V and settles fast.", "2.5 V", {"target": 2.5}, "V"),
    ("| Supply | 2.7…5.5 V | bench |", "2.7…5.5 V", {"min": 2.7, "max": 5.5}, "V"),
])
def test_a_quote_that_is_the_whole_quantity_is_read(line, quote, numbers, unit):
    fields, why = P1._v455_cited_quantity(line, quote)
    assert why == "" and _numbers(fields) == numbers and fields["unit"] == unit


def test_fragment_quotes_do_not_reach_spec_json(tmp_path):
    doc = (_doc("ADC", "| Resolution | 12 bit |\n")
           + "\nThe converter reference is -2.5 V in this mode.\n"
           "The master clock is 1.2e3 kHz.\nIt divides 12 000 000 Hz.\n")
    cands = [{"block": "adc", "name": name, "comparator": "", "number": number,
              "unit": unit, "citation": {"document": "frontend.md",
                                         "line": _line_of(doc, where),
                                         "quote": quote}}
             for name, number, unit, where, quote in (
                 ("Reference voltage", 2.5, "V", "converter reference", "2.5 V"),
                 ("Modulator clock", 3, "kHz", "master clock", "3 kHz"),
                 ("Supply voltage", 12, None, "divides", "12"))]
    project = _candidate_project(tmp_path, cands, doc=doc)
    cp = run_prog(A1, project)
    assert "0 accepted, 3 rejected" in cp.stdout
    body = read_json(bdir(project, "adc") / "spec.json")
    assert [s["name"] for s in body["specs"]] == ["resolution"]


def test_candidate_citing_a_table_the_program_attached_to_no_block(tmp_path):
    """Which block a table belongs to is the program's attribution or the
    owner's approved amendment, never a candidate's."""
    cands = [{"block": "adc", "name": name, "comparator": comparator,
              "number": number, "unit": unit,
              "citation": {"document": "frontend.md",
                           "line": _line_of(_PLAIN, where), "quote": quote}}
             for name, comparator, number, unit, where, quote in (
                 ("Bandwidth", "≥", 2, "MHz", "| Bandwidth |", "≥ 2 MHz"),
                 ("Oversampling ratio", "", 2, None, "| Gain |", "2"))]
    project = _candidate_project(tmp_path, cands)
    assert "0 accepted, 2 rejected" in run_prog(A1, project).stdout
    body = read_json(bdir(project, "adc") / "spec.json")
    assert all(s.get("origin") is None for s in body["specs"])
    for rejected in body["_provenance"]["ai_candidates"]["rejected"]:
        assert "`3.1 Input buffer`" in rejected["reason"]
        assert "did not attribute to block `adc`" in rejected["reason"]
        assert "electrical_row_attribution.json" in rejected["reason"]


def test_candidate_citing_a_canonical_row_of_another_block(tmp_path):
    doc = ("## ADC\n\n| Parameter | Target |\n|---|---|\n| Resolution | 12 bit |\n\n"
           "## Block B — `ldo` : regulator\n| Spec | Target | Range | Unit | Note |\n"
           "|---|---|---|---|---|\n| Vout | 1.2 | 1.1–1.3 | V | core |\n")
    cand = {"block": "adc", "name": "Reference voltage", "comparator": "",
            "number": 1.2, "unit": None,
            "citation": {"document": "frontend.md",
                         "line": _line_of(doc, "| Vout |"), "quote": "1.2"}}
    project = _candidate_project(tmp_path, [cand], "adc", "ldo", doc=doc)
    assert run_prog(A1, project).returncode == 0
    body = read_json(bdir(project, "adc") / "spec.json")
    assert [s["name"] for s in body["specs"]] == ["resolution"]
    assert "extracted for block `ldo`" in body[
        "_provenance"]["ai_candidates"]["rejected"][0]["reason"]


@pytest.mark.parametrize("page_break", ["", "\x0c", "\x0b", " "])
def test_lines_are_counted_one_way_whatever_the_document_contains(
        tmp_path, page_break):
    """The table reader and the citation reader count lines on "\\n". A form
    feed in the document shifts neither, so the verification column stays
    refused and a correct citation stays accepted."""
    doc = ("# Front end\n\nIntroduction." + page_break + "\n\n## ADC\n\n"
           "| Parameter | Target | Verified by |\n|---|---|---|\n"
           "| Resolution | 12 bit | bench |\n"
           "| Rate | ≥ 200 kS/s | 16 samples in 80 µs |\n"
           "| Supply | 3 V | |\n")
    rate_line = doc.split("\n").index(
        "| Rate | ≥ 200 kS/s | 16 samples in 80 µs |") + 1
    cands = [{"block": "adc", "name": "Oversampling ratio", "comparator": "",
              "number": 16, "unit": None,
              "citation": {"document": "frontend.md", "line": rate_line,
                           "quote": "16 samples in 80 µs"}},
             {"block": "adc", "name": "Supply voltage", "comparator": "",
              "number": 3, "unit": "V",
              "citation": {"document": "frontend.md", "line": rate_line + 1,
                           "quote": "3 V"}}]
    project = _candidate_project(tmp_path, cands, doc=doc)
    assert "1 accepted, 1 rejected" in run_prog(A1, project).stdout
    body = read_json(bdir(project, "adc") / "spec.json")
    specs = {s["name"]: s for s in body["specs"]}
    assert specs["fclk"]["l5_trace"]["source_line"] == rate_line
    assert specs["vin"]["origin"] == "ai_candidate" and "osr" not in specs
    assert "verification column" in body[
        "_provenance"]["ai_candidates"]["rejected"][0]["reason"]


def test_the_amendments_citation_words_are_accepted_for_a_candidate(tmp_path):
    cand = _supply_candidate()
    cand["citation"] = {"path": "input/docs/frontend.md",
                        "line": cand["citation"]["line"], "literal": "3 V"}
    project = _candidate_project(tmp_path, [cand])
    assert "1 accepted, 0 rejected" in run_prog(A1, project).stdout


@pytest.mark.parametrize("candidates, counted", [
    ([{"block": ["adc"], "name": "Supply voltage"}], "1 for no declared block"),
    ([{"block": {"n": "adc"}, "name": "Supply voltage"}], "1 for no declared block"),
    (["not an object", 7], "2 for no declared block"),
    ([dict(_supply_candidate(), name=["Supply voltage"])], "1 rejected"),
    ([dict(_supply_candidate(), unit=["V"])], "1 rejected"),
])
def test_a_malformed_candidate_is_counted_and_never_crashes(
        tmp_path, candidates, counted):
    project = _candidate_project(tmp_path, candidates)
    cp = run_prog(A1, project)
    assert cp.returncode == 0 and "Traceback" not in cp.stderr
    assert "0 accepted" in cp.stdout and counted in cp.stdout
    body = read_json(bdir(project, "adc") / "spec.json")
    assert all(s.get("origin") is None for s in body["specs"])


def test_an_unreadable_candidate_file_is_said_on_the_summary_line(tmp_path):
    project = _candidate_project(tmp_path, [])
    (project / "requirements/base_A1/spec_candidates.json").write_text(
        "[1, 2", encoding="utf-8")
    cp = run_prog(A1, project)
    assert cp.returncode == 0 and "FILE NOT READ" in cp.stdout


def test_candidates_for_a_block_whose_spec_is_anothers_are_listed(tmp_path):
    project = _candidate_project(
        tmp_path, [_supply_candidate(), _supply_candidate(cite_line=1)])
    (bdir(project, "adc")).mkdir(parents=True)
    kept = {"block": "adc", "specs": [{"name": "vin", "target": 3.0}],
            "_provenance": {"producer": "someone else"}}
    (bdir(project, "adc") / "spec.json").write_text(json.dumps(kept))
    out = tmp_path / "report.json"
    cp = run_prog(A1, project, "--json", str(out))
    assert cp.returncode == 0 and "2 not evaluated" in cp.stdout
    assert read_json(bdir(project, "adc") / "spec.json") == kept
    listed = read_json(out)["ai_candidates"]["not_evaluated"]
    assert len(listed) == 2
    assert all("another producer" in entry["reason"] for entry in listed)


def test_the_run_report_names_every_block_that_carries_a_handoff(tmp_path):
    project = _candidate_project(tmp_path, None, "adc", "esd")
    out = tmp_path / "report.json"
    assert run_prog(A1, project, "--json", str(out)).returncode == 0
    report = read_json(out)
    assert report["ai_handoff_blocks"] == ["adc", "esd"]
    assert report["suggested_skill"] == "analog-spec-extract"
    assert {r["block"]: r["action"] for r in report["records"]} == {
        "adc": "emitted", "esd": "gap"}


def test_the_handoff_carries_the_tables_attached_to_no_block(tmp_path):
    l5 = _generate_l5(tmp_path, _PROJECT_DOC)
    (tmp_path / "input/docs").mkdir(parents=True)
    (tmp_path / "input/docs/frontend.md").write_text(_PROJECT_DOC, encoding="utf-8")
    assert run_prog(A1, tmp_path).returncode == 0
    handoff = read_json(bdir(tmp_path, "adc") / "spec.json")[
        "_provenance"]["ai_handoff"]
    assert handoff["unattached_tables"] == l5["unattached_block_spec_tables"]
    assert [t["heading"] for t in handoff["unattached_tables"]] == ["3.1 Input buffer"]
    assert "electrical_row_attribution.json" in handoff["unattached_tables_note"]


def test_a_candidate_file_is_no_new_gate_condition(tmp_path):
    """With an approved attribution in force the gate re-derives the
    attributed rows, as it always did. A candidate file that yields no
    accepted candidate does not turn that gate red."""
    from test_analog_a1_spec_emit import attribution_case
    project = tmp_path
    attribution_case(project)
    assert run_prog(A1, project).returncode == 0
    block = next(p.parent.name for p in (project / "phase3/analog").glob("*/spec.json"))
    assert run_prog(GATE_A1, project, "--block", block).returncode == 0
    path = project / "requirements/base_A1/spec_candidates.json"
    path.write_text(json.dumps({"candidates": [{"block": block, "name": "PSRR"}]}))
    assert run_prog(GATE_A1, project, "--block", block).returncode == 0
    assert run_prog(A1, project).returncode == 0
    assert run_prog(GATE_A1, project, "--block", block).returncode == 0


# ── the clock rate reaches the co-simulation step in samples per second ─────
def test_a_rate_in_samples_per_second_is_planned_and_run_as_a_clock(tmp_path):
    import shutil
    import analog_a9_cosim_emit as A9
    import l22_analog_verification_plan_emit as L22
    project = tmp_path / "proj"
    shutil.copytree(Path(__file__).resolve().parent / "fixtures"
                    / "a9_cosim_scenarios", project)
    l5_path = project / "phase1/generated_docs/L5_ADI_SPEC.json"
    l5 = json.loads(l5_path.read_text(encoding="utf-8"))
    rows = [s for b in l5.get("fields", l5)["analog_blocks"]
            for s in (b.get("spec") or {}).get("specs", []) if s["name"] == "fclk"]
    assert len(rows) == 1 and rows[0]["unit"] == "MHz"
    rows[0]["unit"] = "MS/s"
    l5_path.write_text(json.dumps(l5, ensure_ascii=False), encoding="utf-8")
    assert L22.run(project)["status"] == "OK"
    plan = json.loads((project / "phase1/generated_docs/"
                       "L22_VERIFICATION_PLAN.json").read_text())
    clocks = [r for r in plan["fields"]["verification_plan"]["cosim_scenarios"]
              if r["stimulus"].get("kind") == "clock"]
    assert len(clocks) == 1 and clocks[0]["stimulus"]["unit"] == "MS/s"
    hertz = [f for _, f, _ in A9._points(clocks[0], {})]
    assert hertz == pytest.approx([p * 1e6 for p in clocks[0]["stimulus"]["points"]])


# ═══ third review round ═════════════════════════════════════════════════════
# ── further cells that state no single value of their own ───────────────────
@pytest.mark.parametrize("cell", [
    # a sized literal, whatever its digits are
    "8'hFF", "4'd10", "16'sd5",
    # the unit stands behind an entity, a stray mark or a bracket
    "5&nbsp;V", "5. V", "3.3 [V]", "3.3 (V)",
    # a comparison chain, a quotient, a level relative to a named node
    "2.7 V ≤ VIN ≤ 5.5 V", "−40 °C ≤ T ≤ 125 °C", "40 MHz ÷ 4",
    "0.2 V below AVDD", "0.3 V above the VSS", "1 V < VIN < 2 V",
])
def test_further_cells_that_give_no_number(cell):
    rows = _cell(cell)
    assert all(_numbers(r) == {} for r in rows), rows
    assert rows[0]["target_raw"] == cell


@pytest.mark.parametrize("cell, numbers, unit", [
    # ... while a remark or a condition after a whole quantity changes nothing
    ("60 dB above 1 kHz", {"target": 60.0}, "dB"),
    ("1.2 V over temperature", {"target": 1.2}, "V"),
    ("12 (default)", {"target": 12.0}, None),
    ("5 V (see note 3)", {"target": 5.0}, "V"),
    ("1.8 V<sup>1</sup>", {"target": 1.8}, "V"),
])
def test_a_remark_after_a_whole_quantity_is_still_only_a_remark(cell, numbers, unit):
    (row,) = _cell(cell)
    assert _numbers(row) == numbers and row["unit"] == unit


@pytest.mark.parametrize("cell, comparator", [("ca. 3.3 V", "ca."),
                                              ("circa 3.3 V", "circa")])
def test_an_approximate_marker_in_another_wording_is_kept_too(cell, comparator):
    (row,) = _cell(cell)
    assert _numbers(row) == {"target": 3.3, "approx": True}
    assert (row["name"], row["comparator"], row["unit"]) == (
        "Quantity", comparator, "V")


# ── headings: a word that is taken back, a block behind a preposition ───────
@pytest.mark.parametrize("heading", ["Removed: ADC", "Deprecated ADC",
                                     "ADC (removed)", "Obsolete: the ADC"])
def test_a_class_word_the_heading_takes_back_names_nothing(heading):
    rows = "| Clock frequency | 50 MHz |\n| Resolution | 8 bit |\n"
    by, unattached = _attach(_doc(heading, rows), "adc")
    assert by["adc"]["spec"] is None and by["adc"]["low_confidence"] is True
    assert len(unattached) == 1


@pytest.mark.parametrize("heading", [
    "Digital filter after the ADC", "Buffer driving the ADC",
    "Multiplexer before the ADC", "Isolation between the ADC and the logic",
])
def test_a_block_behind_a_preposition_is_only_a_candidate(heading):
    rows = "| Clock frequency | 50 MHz |\n| Resolution | 8 bit |\n"
    by, unattached = _attach(_doc(heading, rows), "adc")
    assert by["adc"]["spec"] is None
    assert "among other words" in unattached[0]["reason"]


# ── a table the canonical word test accepts stays its identifier's table ────
def test_a_role_read_table_keeps_the_token_rule_of_its_identifier():
    """`Spec | Value | Unit` passed the canonical word test and was attached
    by the identifier's token, then read by position (the unit landed in the
    range). It is still attached by that token — also where the identifier
    only contains the block name, as for the canonical shape — and its cells
    are read by role."""
    doc = ("## Block B — `ldo_core` : supply for the logic\n\n"
           "| Spec | Value | Unit |\n|---|---|---|\n"
           "| Vout | 1.8 | V |\n| Rate | 200 | kS/s |\n")
    by, unattached = _attach(doc, "ldo")
    spec = by["ldo"]["spec"]
    assert unattached == [] and spec["header"] == ["Spec", "Value", "Unit"]
    assert [(r["name"], _numbers(r), r["unit"]) for r in spec["specs"]] == [
        ("Vout", {"target": 1.8}, "V"), ("Sampling rate", {"target": 200.0}, "kS/s")]
    # ... and it is still listed under its identifier
    assert list(P1._v455_parse_block_spec_tables({"blocks.md": doc})) == ["ldo_core"]


def test_the_first_table_of_an_identifier_is_its_table_whatever_its_reading():
    doc = ("## Block B — `ldo` : regulator\n\n| Spec | Value | Unit |\n"
           "|---|---|---|\n| Vout | 1.8 | V |\n\n"
           "## Block B, again — `ldo` : regulator\n\n"
           "| Spec | Target | Range | Unit | Note |\n|---|---|---|---|---|\n"
           "| Vout | 3.3 | 3.0–3.6 | V | |\n")
    by, unattached = _attach(doc, "ldo")
    assert _numbers(_row(by["ldo"], "Vout")) == {"target": 1.8}
    assert ["an earlier table already carries" in u["reason"]
            for u in unattached] == [True]


def test_a_role_read_table_is_not_taken_by_an_earlier_heading_without_a_table():
    doc = ("## Block A — `adc` : converter\n\nProse only.\n\n"
           "## Block B — `ldo` : regulator\n\n| Spec | Value | Unit |\n"
           "|---|---|---|\n| Vout | 1.8 | V |\n")
    by, unattached = _attach(doc, "adc", "ldo")
    assert by["adc"]["spec"] is None and unattached == []
    assert by["ldo"]["spec"]["heading"] == "Block B — `ldo` : regulator"


# ── cited candidates: an expression, and a value behind its label ───────────
@pytest.mark.parametrize("line, quote, reason", [
    ("The output swing reaches VDD − 0.3 V at full load.", "0.3 V",
     "part of an expression"),
    ("| Output swing | VDD - 0.3 V | bench |", "0.3 V", "part of an expression"),
    ("| Level | 0.2 V below AVDD | x |", "0.2 V", "only part of the quantity"),
    ("| Supply | 2.7 V ≤ VIN ≤ 5.5 V | x |", "2.7 V", "only part of the quantity"),
    ("| Clock | 40 MHz ÷ 4 | x |", "40 MHz", "only part of the quantity"),
    ("| Supply | 5&nbsp;V | x |", "5", "only part of the quantity"),
    ("| Word | 8'hFF | x |", "8", "only part of the quantity"),
    ("| Ratio | 1:8 V | x |", "8 V", "part of an expression"),
    ("| Offset | - 5 mV | bench |", "5 mV", "leaves out the sign"),
    ("| Offset | − 5 mV | bench |", "5 mV", "leaves out the sign"),
    ("The release is v1.2.", "1.2", "starts inside a word"),
])
def test_further_fragment_quotes_are_refused(line, quote, reason):
    fields, why = P1._v455_cited_quantity(line, quote)
    assert fields == {} and reason in why


@pytest.mark.parametrize("line, quote, numbers, unit", [
    ("Resolution: 12 bit (4096 codes)", "12 bit", {"target": 12.0}, "bit"),
    ("- Core supply: 1.8 V", "1.8 V", {"target": 1.8}, "V"),
    ("| Supply | 2.7 V ≤ VIN ≤ 5.5 V | x |", "≤ 5.5 V", {"max": 5.5}, "V"),
])
def test_a_value_behind_its_label_is_a_whole_quantity(line, quote, numbers, unit):
    fields, why = P1._v455_cited_quantity(line, quote)
    assert why == "" and _numbers(fields) == numbers and fields["unit"] == unit


# ── the unit a column header declares is the unit of the cells under it ─────
@pytest.mark.parametrize("header, row, numbers, unit", [
    ("| Parameter | Value [mV] |", "| Dropout | 200 |", {"target": 200.0}, "mV"),
    ("| Parameter | Value (mV) |", "| Dropout | ≤ 200 |", {"max": 200.0}, "mV"),
    ("| Parameter | Min (V) | Typ (V) | Max (V) |", "| Dropout | 0.1 | 0.2 | 0.3 |",
     {"target": 0.2, "min": 0.1, "max": 0.3}, "V"),
    ("| Max [mV] | Parameter | Min [mV] |", "| 300 | Dropout | 100 |",
     {"min": 100.0, "max": 300.0}, "mV"),
    # the cell's own unit is what the document wrote for that value
    ("| Parameter | Value [mV] |", "| Dropout | 0.2 V |", {"target": 0.2}, "V"),
    # a bracket that holds no unit declares none
    ("| Parameter | Value (typical) |", "| Dropout | 200 |", {"target": 200.0}, None),
])
def test_a_unit_in_the_column_header_is_kept_with_the_value(header, row, numbers, unit):
    doc = _doc("LDO", row + "\n", header=header)
    dropout = _row(_attach(doc, "ldo")[0]["ldo"], "Dropout")
    assert _numbers(dropout) == numbers and dropout["unit"] == unit


def test_column_headers_that_declare_two_units_are_not_merged():
    doc = _doc("LDO", "| Dropout | 100 | 0.3 |\n| Output voltage | 1.7 | 1.9 |\n",
               header="| Parameter | Min (mV) | Max (V) |")
    ldo = _attach(doc, "ldo")[0]["ldo"]
    dropout = _row(ldo, "Dropout")
    assert _numbers(dropout) == {"min": 100.0} and dropout["unit"] == "mV"
    assert dropout["qualifier"] == "Max (V): 0.3"


def test_a_header_unit_reaches_spec_json(tmp_path):
    doc = _doc("LDO", "| Dropout | 200 |\n| Output voltage | 1800 |\n",
               header="| Parameter | Value [mV] |")
    project = _candidate_project(tmp_path, None, "ldo", doc=doc)
    assert run_prog(A1, project).returncode == 0
    specs = {s["name"]: s for s in read_json(bdir(project, "ldo") / "spec.json")["specs"]}
    assert (specs["dropout"]["target"], specs["dropout"]["unit"]) == (200.0, "mV")
    assert (specs["vout"]["target"], specs["vout"]["unit"]) == (1800.0, "mV")


# ── the same document gives the same L5 text in every process ───────────────
def test_the_rows_of_a_range_column_are_written_in_one_order():
    """The same document gives the same L5 text in every process, whatever
    the interpreter's string-hash seed (set iteration order)."""
    import os
    import subprocess
    code = (
        "import json, sys; sys.path.insert(0, sys.argv[1]);"
        "import phase1_doc_one_shot_runner as P1;"
        "b = [{'name': 'ldo', 'type': 'ldo', 'spec': None}];"
        "P1._v455_attach_block_specs(b, {'d.md': sys.argv[2]});"
        "print(json.dumps(b[0]['spec']))")
    doc = _doc("LDO", "| Output voltage | 1.8 | 1.7 to 1.9 | V |\n"
                      "| Dropout | | ±0.2 | V |\n",
               header="| Parameter | Typ | Range | Unit |")
    texts = {subprocess.run(
        [sys.executable, "-B", "-c", code, str(Path(P1.__file__).parent), doc],
        env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True,
        text=True, check=True).stdout for seed in ("0", "3", "5", "11")}
    assert len(texts) == 1
    (row,) = [r for r in json.loads(texts.pop())["specs"]
              if r["name"] == "Output voltage"]
    assert [k for k in row if k in ("target", "min", "max")] == [
        "target", "min", "max"]


# ── a candidate cites design input only, and the gate re-derives it ─────────
@pytest.mark.parametrize("citation", [
    {"document": "../../requirements/base_A1/ai_notes.md"},
    {"document": "requirements/base_A1/ai_notes.md"},
    {"path": "requirements/base_A1/ai_notes.md"},
    {"document": "notes_link.md"},
])
def test_a_citation_of_a_file_outside_the_input_documents_is_refused(
        tmp_path, citation):
    """A note written during the run (here by the same hand that proposes the
    candidate) is not design input, whether named directly, through `..` or
    through a symlink placed under input/docs/."""
    project = _candidate_project(tmp_path, None)
    notes = project / "requirements/base_A1/ai_notes.md"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text("Supply 3.3 V\n", encoding="utf-8")
    (project / "input/docs/notes_link.md").symlink_to(notes)
    cand = _supply_candidate(number=3.3)
    cand["citation"] = {**citation, "line": 1, "quote": "3.3 V"}
    (project / "requirements/base_A1/spec_candidates.json").write_text(
        json.dumps({"candidates": [cand]}), encoding="utf-8")
    cp = run_prog(A1, project)
    assert cp.returncode == 0 and "0 accepted, 1 rejected" in cp.stdout
    body = read_json(bdir(project, "adc") / "spec.json")
    assert all(s.get("origin") != "ai_candidate" for s in body["specs"])
    rejected = body["_provenance"]["ai_candidates"]["rejected"]
    assert "not an input document" in rejected[0]["reason"]


def test_a_hand_inserted_candidate_row_is_refused_under_an_approved_amendment(tmp_path):
    """Under an approved attribution the gate compares the whole emitted list
    with the whole re-derived one; a row tagged `ai_candidate` that no cited
    candidate produces is a changed output like any other."""
    from test_analog_a1_spec_emit import attribution_case
    project = tmp_path
    attribution_case(project)
    assert run_prog(A1, project).returncode == 0
    path = next((project / "phase3/analog").glob("*/spec.json"))
    block = path.parent.name
    assert run_prog(GATE_A1, project, "--block", block).returncode == 0
    body = read_json(path)
    body["specs"].append({"name": "psrr", "min": 60.0, "unit": "dB",
                          "source": "input_document", "origin": "ai_candidate"})
    path.write_text(json.dumps(body), encoding="utf-8")
    cp = run_prog(GATE_A1, project, "--block", block)
    assert cp.returncode != 0
    assert "A1_ATTRIBUTION_OUTPUT_CHANGED" in cp.stdout + cp.stderr


def test_an_accepted_candidate_passes_the_gate_until_its_line_changes(tmp_path):
    """A candidate the producer accepted is re-validated by the gate: it
    passes while its cited line still says it, and refuses once it does not."""
    from test_analog_a1_spec_emit import attribution_case
    project = tmp_path
    attribution_case(project)
    doc = project / "input/docs/extra.md"
    doc.write_text("PSRR 60 dB min\n", encoding="utf-8")
    cand = {"block": "regulator_alpha", "name": "PSRR", "comparator": "min",
            "number": 60, "unit": "dB",
            "citation": {"document": "extra.md", "line": 1, "quote": "60 dB min"}}
    (project / "requirements/base_A1/spec_candidates.json").write_text(
        json.dumps({"candidates": [cand]}), encoding="utf-8")
    assert run_prog(A1, project).returncode == 0
    path = next((project / "phase3/analog").glob("*/spec.json"))
    assert [s["name"] for s in read_json(path)["specs"]
            if s.get("origin") == "ai_candidate"] == ["psrr"]
    assert run_prog(GATE_A1, project, "--block", path.parent.name).returncode == 0
    doc.write_text("PSRR 40 dB min\n", encoding="utf-8")
    assert run_prog(GATE_A1, project, "--block", path.parent.name).returncode != 0
