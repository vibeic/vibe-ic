
import pytest

import l21_doc_supply_rail_synth as rails
import phase1_doc_one_shot_runner as producer


def test_named_buffer_geometry_keeps_both_disagreeing_rows():
    l9 = {}
    producer._v1_6_426_emit_memories(l9, {"spec.md": """
| Buffer | Geometry |
|---|---|
| LINE_BUF | 512 x 12 bits |
| LINE_BUF | 512 x 16 bits |
| RX_BUF | 64 x 8 bits |
"""})
    rows = {row["name"]: row for row in l9["memories"]}
    line = rows["LINE_BUF"]
    assert line["geometry_status"] == "SOURCE_CONFLICT"
    assert line["depth"] is None and line["width"] is None
    assert {(claim["depth"], claim["width"]) for claim in line["geometry_claims"]} == {
        (512, 12), (512, 16)}
    rx = rows["RX_BUF"]
    assert (rx["depth"], rx["width"]) == (64, 8)


def test_supply_expression_is_not_absolute_voltage(tmp_path):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("""# Supplies

| Rail | Nominal | Use |
|---|---|---|
| VDD | 3.3 V | core and pads |
| VHEAD | 24 V | head supply |
| VGATE | VHEAD - 6 V | strobe gate drive |
""")
    claims = {row["rail"]: row for row in rails.derive(tmp_path)["rails"]}
    assert claims["VHEAD"]["voltage_v"] == 24
    assert claims["VGATE"]["voltage_v"] is None
    assert claims["VGATE"]["voltage_expression"] == "VHEAD - 6 V"
    assert claims["VGATE"]["reference_net"] == "VHEAD"


def test_prohibited_prose_and_table_geometries_are_not_admitted():
    claims = producer._merge_named_memory_geometry([], {"spec.md": """
Do not use memory DEBUG_BUF: 512 x 12 bits.
Buffer VALID_BUF is 128 x 8 bits.

| Buffer | Geometry | Status |
|---|---|---|
| SECRET_BUF | 64 x 8 bits | Do not implement |
"""})
    assert claims == []


def test_conflicting_relative_supply_preserves_other_rails(tmp_path):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("""# Supplies

| Rail | Nominal |
|---|---|
| VDD | 3.3 V |
| VGATE | VHEAD - 6 V |
| VGATE | VHEAD - 4 V |
| UNUSED | Do not use VHEAD - 2 V |
""")
    claims = {row["rail"]: row for row in rails.derive(tmp_path)["rails"]}
    assert claims["VDD"]["voltage_v"] == 3.3
    assert "UNUSED" not in claims
    assert claims["VGATE"]["voltage_v"] is None
    assert {row["voltage_expression"] for row in claims["VGATE"]["voltage_conflicts"]} == {
        "VHEAD - 4 V", "VHEAD - 6 V"}



@pytest.mark.parametrize("text", [
    "FIFO BUF has a capacity of 512 x 12 bits.",
    "Do not implement RAM TEST: 64 x 8 bits.",
    "The low-power RAM is optional.",
    "Memory RAM0 is 1024 x 16 bits.",
    "Use two comparators.",
    "Do not instantiate the test comparators.",
    "VHEAD - 6 V is the nominal gate voltage.",
    "The VGATE supply is not 2 V.",
    "Do not exceed 2 V for the output.",
    "Analog bandwidth is 2 MHz.",
])
def test_prose_only_creates_no_new_typed_claim(text):
    assert not producer._merge_named_memory_geometry([], {"spec.md": text})
    assert not rails._tables(text)


@pytest.mark.parametrize("row", [
    "| Reserved | 32 x 8 bits | active |",
    "| NC | 32 x 8 bits | active |",
    "| unused | 32 x 8 bits | active |",
    "| MEM0 | 2 cycles | active |",
    "| MEM0 | 32 x 8 bits or 64 x 8 bits | active |",
    "| MEM0 | not 32 x 8 bits | active |",
    "| MEM0 | 32 x 8 bits | disabled |",
    "| MEM0 | 32 x 8 bits | do not use |",
    "| test ram | 32 x 8 bits | active |",
    "| MEM0 | 0 x 8 bits | active |",
    "| MEM0` | `32 x 8 bits | active |",
])
def test_memory_table_columns_use_closed_grammar(row):
    text = "# Memory map\n\n| Memory | Geometry | Status |\n|---|---|---|\n" + row
    assert not producer._merge_named_memory_geometry([], {"spec.md": text})


@pytest.mark.parametrize("prefix, separator, suffix", [
    ("<!--\n", "| --- | --- |", "\n-->"),
    ("```md\n", "| --- | --- |", "\n```"),
    ("", "| --- |", ""),
])
def test_geometry_and_rail_tables_require_visible_aligned_headers(prefix, separator, suffix):
    memory = f"{prefix}| Memory | Geometry |\n{separator}\n| RAM_A | 32 x 8 bits |{suffix}"
    supply = f"{prefix}| Rail | Nominal |\n{separator}\n| VGATE | VHEAD - 6 V |{suffix}"
    assert not producer._merge_named_memory_geometry([], {"spec.md": memory})
    assert not any(table["typed_rows"] for table in rails._tables(supply))


def test_unmatched_markdown_quotes_do_not_create_relative_supply(tmp_path):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("""# Supplies

| Rail | Nominal |
|---|---|
| VDD | 3.3 V |
| VGATE` | `VHEAD - 6 V |
""")
    assert {row["rail"] for row in rails.derive(tmp_path)["rails"]} == {"VDD"}


def test_memory_geometry_accepts_complete_spans_and_requires_valid_status():
    rows = producer._merge_named_memory_geometry([], {"spec.md": """
| Memory | Geometry | Status |
|---|---|---|
| ` RX_BUF ` | ` 32 x 8 bits ` | active |
| TX_BUF | 64 x 8 bits | `disabled |
"""})
    row, = rows
    assert (row["name"], row["depth"], row["width"]) == ("RX_BUF", 32, 8)


def test_markdown_italics_do_not_supply_typed_cells():
    text = "| Memory | Geometry |\n| --- | --- |\n| _RAM_A_ | 32 x 8 bits |"
    assert not producer._merge_named_memory_geometry([], {"spec.md": text})


@pytest.mark.parametrize(("geometry", "depth", "width"), [
    ("4294967296 x 8 bits", 4294967296, 8),
    ("4,294,967,296 x 8 bits", 4294967296, 8),
    ("32 x 1048576 bits", 32, 1048576),
])
def test_memory_geometry_keeps_explicit_dimensions(geometry, depth, width):
    text = f"| Buffer | Geometry |\n|---|---|\n| MEM_A | {geometry} |"
    row, = producer._merge_named_memory_geometry([], {"spec.md": text})
    assert (row["depth"], row["width"]) == (depth, width)


@pytest.mark.parametrize("table", [
    "| Buffer | Geometry | Remarks |\n|---|---|---|\n| SCRATCH | 64 x 8 bits | test only |",
    "\n    | Buffer | Geometry |\n    |---|---|\n    | SCRATCH | 64 x 8 bits |",
])
def test_typed_memory_requires_closed_block_level_table(table):
    assert not producer._merge_named_memory_geometry([], {"spec.md": table})


@pytest.mark.parametrize("table", [
    "| Rail | Nominal | Mode |\n|---|---|---|\n| VGATE | VHEAD - 2 V | standby |",
    "| Rail | Nominal | Return |\n|---|---|---|\n| VGATE | VHEAD - 2 V | AGND[3:0] |",
    "\n\t| Rail | Nominal |\n\t|---|---|\n\t| VGATE | VHEAD - 2 V |",
])
def test_typed_supply_expression_requires_closed_table_with_valid_cells(table):
    tables = rails._tables("## Supplies\n\n" + table)
    rows = [row for entry in tables for row in rails._rows_from_table(entry, "spec.md", "supply table")]
    assert all("voltage_expression" not in row for row in rows)
    if "Return" in table:
        assert not rows


@pytest.mark.parametrize("prefix, suffix, separator", [
    ("\x60\x60\x60\x60md\n\x60\x60\x60\n", "\n\x60\x60\x60\x60", "|---|---|"),
    ("~~~~md\n~~~~still literal\n", "\n~~~~", "|---|---|"),
    ("<pre>\n", "\n</pre>", "|---|---|"),
    ("", "", "|===|===|"),
])
def test_memory_geometry_requires_real_markdown_blocks(prefix, suffix, separator):
    text = f"{prefix}| Buffer | Geometry |\n{separator}\n| SAMPLE_BUF | 32 x 8 bits |{suffix}"
    assert not producer._merge_named_memory_geometry([], {"spec.md": text})


@pytest.mark.parametrize("voltage", ["1.8 V ± 0.1 V", "approximately 1.8 V",
                                    "approx. 1.8 V", "about 1.8 V", "≈ 1.8 V", "~1.8 V"])
def test_source_relative_rail_does_not_remove_legacy_nominal_voltage(tmp_path, voltage):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(f"""## Supplies

| Rail | Nominal |
| --- | --- |
| VDD | {voltage} |
| VOUT | VDD - 200 mV |
""")
    claims = {row["rail"]: row for row in rails.derive(tmp_path)["rails"]}
    assert claims["VDD"]["voltage_v"] == 1.8
    assert claims["VOUT"]["voltage_expression"] == "VDD - 200 mV"


@pytest.mark.parametrize(("headers", "cells", "role", "expected"), [
    ("Memory | Geometry | Size", "MEM_A | 32 x 8 bits | 64 x 8 bits", "geometry",
     [("geometry", "32 x 8 bits"), ("size", "64 x 8 bits")]),
    ("Memory | Buffer | Geometry", "MEM_A | MEM_B | 32 x 8 bits", "name",
     [("memory", "MEM_A"), ("buffer", "MEM_B")]),
])
def test_memory_competing_columns_are_unresolved(headers, cells, role, expected):
    text = f"| {headers} |\n| --- | --- | --- |\n| {cells} |\n"
    rows = producer._merge_named_memory_geometry([], {"spec.md": text})
    names = {"MEM_A", "MEM_B"} if role == "name" else {"MEM_A"}
    assert {row["name"] for row in rows} == names
    for row in rows:
        assert row["geometry_status"] == "SOURCE_CONFLICT"
        assert row["depth"] is None and row["width"] is None
        claim, = row["geometry_claims"]
        assert claim["competing_cells"][role] == expected
        assert claim["source_text"] == f"| {cells} |"


@pytest.mark.parametrize(("headers", "cells", "role", "expected"), [
    ("Rail | Nominal | Voltage", "VGATE | VHEAD - 6 V | VHEAD - 4 V", "voltage",
     [("Nominal", "VHEAD - 6 V"), ("Voltage", "VHEAD - 4 V")]),
    ("Rail | Nominal | Return | Ground", "VGATE | VHEAD - 6 V | GND_A | GND_B", "return",
     [("Return", "GND_A"), ("Ground", "GND_B")]),
])
def test_supply_competing_columns_are_unresolved(tmp_path, headers, cells, role, expected):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    separator = " | ".join("---" for _ in headers.split("|"))
    (docs / "spec.md").write_text(f"| {headers} |\n| {separator} |\n| {cells} |\n")
    row, = rails.derive(tmp_path)["rails"]
    assert row["voltage_v"] is None
    assert "ground_net" not in row
    if role == "return":
        assert row["voltage_expression"] == "VHEAD - 6 V"
        assert "voltage_conflicts" not in row
        claim, = row["ground_conflicts"]
    else:
        assert "voltage_expression" not in row
        claim, = row["voltage_conflicts"]
    assert claim["competing_cells"][role] == expected


@pytest.mark.parametrize("description", ["Gate drive", "Do not use VHEAD - 4 V or 9 V."])
def test_supply_use_column_does_not_bind_voltage(description):
    text = f"""| Rail | Nominal | Use |
|---|---|---|
| VGATE | VHEAD - 6 V | {description} |
"""
    table, = rails._tables(text)
    row, = rails._rows_from_table(table, "spec.md", "supply table")
    assert row["voltage_v"] is None
    assert row["voltage_expression"] == "VHEAD - 6 V"
    assert row["evidence"]["matched_text"].endswith(description)


@pytest.mark.parametrize(("header", "row"), [
    ("Memory | Geometry | Size", "BUF_A | 32 x 8 bits | unknown"),
    ("Memory | Geometry | Geometry | Status", "BUF_A | 32 x 8 bits | 64 x 8 bits | reserved"),
    ("Memory | Buffer | Geometry", "BUF_A | **bad** | 32 x 8 bits"),
])
def test_invalid_memory_cell_cannot_create_a_conflict(header, row):
    separator = " | ".join("---" for _ in header.split("|"))
    text = f"| {header} |\n| {separator} |\n| {row} |\n"
    assert not producer._merge_named_memory_geometry([], {"spec.md": text})


@pytest.mark.parametrize(("header", "row"), [
    ("Rail | Nominal | Voltage", "VGATE | VHEAD - 6 V | unknown"),
    ("Rail | Nominal | Return | Ground", "VGATE | VHEAD - 6 V | GND_A | **bad**"),
    ("Rail | Net | Nominal", "VGATE | **bad** | VHEAD - 6 V"),
])
def test_invalid_supply_cell_cannot_create_a_conflict(header, row):
    separator = " | ".join("---" for _ in header.split("|"))
    text = f"| {header} |\n| {separator} |\n| {row} |\n"
    table, = rails._tables(text)
    assert not rails._rows_from_table(table, "spec.md", "supply table")


@pytest.mark.parametrize(("voltage", "invalid", "field", "expected"), [
    ("11 V", "no 7 V", "voltage_v", 11),
    ("VTOP - 4 V", "unspecified", "voltage_expression", "VTOP - 4 V"),
])
def test_invalid_supply_rows_do_not_hide_valid_rails(tmp_path, voltage, invalid, field, expected):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(
        f"## Supplies\n\n| Rail | Nominal |\n|---|---|\n"
        f"| VB2 | {voltage} |\n| AUX_A | {invalid} |\n| AUX_B | {invalid} |\n"
    )
    row, = rails.derive(tmp_path)["rails"]
    assert row["rail"] == "VB2" and row[field] == expected


@pytest.mark.parametrize(("first", "second", "conflict"), [
    ("VTOP - 4 V", "VTOP - 4000 mV", False),
    ("VTOP − 0.0001 V", "VTOP - 0.1 mV", False),
    ("VTOP - 0.0000000000000000000000000000001 V",
     "VTOP - 0.0000000000000000000000000001 mV", False),
    ("VTOP - 4 V", "VTOP + 4000 mV", True),
    ("VTOP - 4 V", "VOTHER - 4000 mV", True),
    ("VTOP - 4.00000000000000000000000000001 V", "VTOP - 4000 mV", True),
])
def test_relative_voltage_comparison_uses_exact_units(tmp_path, first, second, conflict):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    for filename, value in (("a.md", first), ("b.md", second)):
        (docs / filename).write_text(
            f"| Rail | Nominal |\n|---|---|\n| VB2 | {value} |\n"
        )
    row, = rails.derive(tmp_path)["rails"]
    assert row["evidence"]["matched_text"] == f"VB2 | {first}"
    assert row["also_stated_in"][0]["matched_text"] == f"VB2 | {second}"
    if conflict:
        assert "voltage_expression" not in row
        assert len(row["voltage_conflicts"]) == 2
    else:
        assert row["voltage_expression"] == first
        assert "voltage_conflicts" not in row


@pytest.mark.parametrize("header,rows,expected", [
    ("Rail | Nominal | Limit", ["VIO | 1.8 V | ", "SPI_MAX | unspecified | 5 V"], {"VIO": 1.8}),
    ("Rail | Nominal", ["VACTUAL | 1.8 V", "VINVALID | 2.5 V or 3.3 V",
                        "NO_A | unspecified", "NO_B | unspecified", "NO_C | unspecified"], {"VACTUAL": 1.8}),
    ("Rail | Nominal", ["VIO | " + "9" * 320 + " V", "NO_A | na", "NO_B | na"], {}),
    ("Item | Nominal voltage", ["VIO | 1.8 V"], {"VIO": 1.8}),
])
def test_supply_voltage_authority_and_finite_literal(tmp_path, header, rows, expected):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    separator = " | ".join("---" for _ in header.split("|"))
    lines = ["## Supplies", "", f"| {header} |", f"| {separator} |"]
    (docs / "spec.md").write_text("\n".join(lines + [f"| {row} |" for row in rows]))
    assert {row["rail"]: row["voltage_v"] for row in rails.derive(tmp_path)["rails"]} == expected


def test_invalid_return_cannot_compete_with_relative_supply(tmp_path):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "a.md").write_text("| Rail | Nominal |\n|---|---|\n| VREF | VTOP - 4 V |\n")
    (docs / "b.md").write_text(
        "| Rail | Nominal | Return |\n|---|---|---|\n| VREF | 6 V | VSS or VSSA |\n")
    row, = rails.derive(tmp_path)["rails"]
    assert row["voltage_expression"] == "VTOP - 4 V"
    assert "ground_net" not in row and "voltage_conflicts" not in row


def test_annotated_rail_names_keep_absolute_supply_levels(tmp_path):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("""## Supplies

| Rail | Voltage |
| --- | --- |
| VPAD (pad domain) | 1.8 V |
| VCORE (core; regulated copy) | 1.2 V |
""")
    assert {row["rail"]: row["voltage_v"] for row in rails.derive(tmp_path)["rails"]} == {
        "VPAD": 1.8, "VCORE": 1.2,
    }


def test_historical_memory_example_does_not_declare_current_geometry():
    doc = """## Current design

It uses no historical buffers.

## Historical design example

| Buffer | Geometry |
| --- | --- |
| HIST_BUF | 128 x 16 bits |
"""
    assert not producer._merge_named_memory_geometry([], {"spec.md": doc})


@pytest.mark.parametrize("spec, expected", [
    ("~~~md\n| Rail | Nominal |\n|---|---|\n| VIO | VTOP - 4 V |\n"
     "| AUX_A | na |\n| AUX_B | na |\n~~~", {}),
    ("| Rail | Nominal |\n|---|---|\n| VIO | VTOP - 4 V | extra |\n"
     "| AUX_A | na |\n| AUX_B | na |", {}),
    ("| Rail | Requirement |\n|---|---|\n| VIO | Never apply 5 V |\n"
     "| ZZ_A | na |\n| ZZ_B | na |", {}),
    ("| Rail | Nominal |\n|---|---|\n| VREF | VTOP - 04 V |", {}),
    ("| Rail | Nominal | Voltage |\n|---|---|---|\n| VIO | 1.8 V | VTOP - 04 V |",
     {"VIO": 1.8}),
    ("| Rail | Nominal | Return | Ground |\n|---|---|---|---|\n| VIO | 1.8 V | VSSA | VSSA |",
     {"VIO": 1.8}),
    ("| Rail | Nominal |\n|---|---|\n| VIO | nominally 1.8 V |", {"VIO": 1.8}),
    ("## Historical design example\n### Parts\n\n| Rail | Nominal |\n|---|---|\n"
     "| VOLD | VTOP - 4 V |\n\n## Current design\n\n| Rail | Nominal |\n|---|---|\n"
     "| VIO | 1.8 V |", {"VIO": 1.8}),
])
def test_review_supply_projection_preserves_cell_authority(tmp_path, spec, expected):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(spec)
    rows = rails.derive(tmp_path)["rails"]
    assert {row["rail"]: row["voltage_v"] for row in rows} == expected


def test_review_memory_types_conflict_across_files():
    rows = producer._merge_named_memory_geometry([], {
        "a.md": "| ROM | Geometry |\n|---|---|\n| TILE | 64 x 8 bits |",
        "b.md": "| FIFO | Geometry |\n|---|---|\n| TILE | 64 x 8 bits |",
    })
    row, = rows
    assert row["geometry_status"] == "SOURCE_CONFLICT"
    assert row["kind"] is None and row["type"] is None
    assert {(claim["source"], claim["memory_type"]) for claim in row["geometry_claims"]} == {
        ("a.md", "rom"), ("b.md", "fifo"),
    }


def test_review_nested_historical_memory_is_excluded():
    text = ("## Historical design example\n### Parts\n\n| Buffer | Geometry |\n|---|---|\n"
            "| PAST | 64 x 8 bits |\n\n## Current design\n\n| Buffer | Geometry |\n|---|---|\n"
            "| LIVE | 32 x 8 bits |")
    rows = producer._merge_named_memory_geometry([], {"spec.md": text})
    assert [row["name"] for row in rows] == ["LIVE"]


@pytest.mark.parametrize("table, expected", [
    ("| Rail | Nominal | Voltage | Return |\n|---|---|---|---|\n"
     "| VIO | 1.8 V | 2.5 V | VSSA |", [(None, "VSSA", True)]),
    ("| Rail | Nominal | Voltage |\n|---|---|---|\n"
     "| VIO | 1.8 V | 01.8 V |", [(1.8, None, False)]),
    ("| Rail | Nominal |\n|---|---|\n| VIO | 01.8 V |\n"
     "| C1 | na |\n| C2 | na |", []),
    ("| Rail | Nominal |\n|---|---|\n| VIO (not a supply rail) | 1.8 V |\n"
     "| C1 | na |\n| C2 | na |", []),
    ("| Rail | Nominal | Voltage |\n|---|---|---|\n"
     "| VIO | about 1.8 V | 1.8 V |", [(None, None, True)]),
    ("| Rail | Nominal |\n|---|---|\n| **VIO** | 1.8 V |", [(1.8, None, False)]),
], ids=["return-survives", "invalid-alias", "leading-zero", "negated-name",
        "same-voltage-grammar", "bold-name"])
def test_review_r2_rail_claims_are_independent(tmp_path, table, expected):
    docs = tmp_path / "input" / "docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text("## Supplies\n\n" + table)
    rows = rails.derive(tmp_path)["rails"]
    assert [(row["voltage_v"], row.get("ground_net"), bool(row.get("voltage_conflicts")))
            for row in rows] == expected


def test_review_r2_named_memory_prose_conflict():
    text = ("The dual-port SRAM named TILE has 64 x 8 bits.\n\n"
            "| ROM | Geometry |\n|---|---|\n| TILE | 64 x 8 bits |")
    l9 = {}
    producer._v1_6_426_emit_memories(l9, {"spec.md": text})
    tile, = [row for row in l9["memories"] if row["name"] == "TILE"]
    assert tile["geometry_status"] == "SOURCE_CONFLICT"
    assert {claim["memory_type"] for claim in tile["geometry_claims"]} == {"rom", "sram"}


def test_review_r2_setext_history_does_not_supply_memory():
    text = ("Historical timing example\n-------------------------\n\n"
            "| Buffer | Geometry |\n|---|---|\n| DEMO | 64 x 8 bits |\n\n"
            "Current design\n--------------\n\n"
            "| Buffer | Geometry |\n|---|---|\n| LIVE | 64 x 8 bits |")
    rows = producer._merge_named_memory_geometry([], {"spec.md": text})
    assert [row["name"] for row in rows] == ["LIVE"]


@pytest.mark.parametrize(("header", "row"), [
    ("Rail | Nominal", "*VIO* | 1.8 V"),
    ("Rail | Nominal", "VIO | 1.8 V +/- 0.1 V"),
    ("Item | Value (V)", "VIO | 1.8 V"),
    ("Rail | Nominal | Voltage | Return | Ground", "VIO | 1.8 V | 01.8 V | VSSA | VSSA"),
])
def test_review_r3_retains_main_nominal(tmp_path, header, row):
    separator = " | ".join("---" for _ in header.split("|"))
    (tmp_path / "spec.md").write_text(f"## Supplies\n\n| {header} |\n| {separator} |\n| {row} |")
    claim, = rails.derive(tmp_path, ["*.md"])["rails"]
    assert claim["rail"] == "VIO"
    assert claim["voltage_v"] == 1.8
    if "Ground" in header:
        conflict, = claim["ground_conflicts"]
        assert conflict["competing_cells"]["return"] == [("Return", "VSSA"), ("Ground", "VSSA")]


@pytest.mark.parametrize("heading", ["## Historical design example", "Historical design example\n-------------------------"])
def test_review_r3_historical_absolute_supply_cannot_conflict(tmp_path, heading):
    table = "| Rail | Nominal |\n|---|---|\n"
    (tmp_path / "a.md").write_text("## Supplies\n\n" + table + "| VIO | VBASE - 2 V |")
    (tmp_path / "b.md").write_text(heading + "\n\n" + table + "| VIO | 5 V |")
    claim, = rails.derive(tmp_path, ["*.md"])["rails"]
    assert claim["voltage_expression"] == "VBASE - 2 V"
    assert "voltage_conflicts" not in claim


def test_review_r3_signal_only_is_not_supply(tmp_path):
    (tmp_path / "spec.md").write_text(
        "## Supplies\n\n| Rail | Nominal |\n|---|---|\n"
        "| VIO (signal only) | 1.8 V |\n| AUX | na |\n| DUMMY | na |")
    assert not rails.derive(tmp_path, ["*.md"])["rails"]


@pytest.mark.parametrize("single_first", [True, False])
def test_review_r3_return_conflict_includes_single_claim(tmp_path, single_first):
    single = "| Rail | Nominal | Return |\n|---|---|---|\n| VIO | 1.8 V | VSSA |"
    competing = ("| Rail | Nominal | Return | Ground |\n|---|---|---|---|\n"
                 "| VIO | 1.8 V | VSSB | VSSC |")
    for name, table in zip(("a.md", "b.md"), (single, competing) if single_first else (competing, single)):
        (tmp_path / name).write_text(table)
    claim, = rails.derive(tmp_path, ["*.md"])["rails"]
    assert claim["voltage_v"] == 1.8 and "ground_net" not in claim
    assert {item["ground_net"] for item in claim["ground_conflicts"] if "ground_net" in item} == {"VSSA"}
    assert {item["evidence"]["file"] for item in claim["ground_conflicts"]} == {"a.md", "b.md"}


def test_review_r3_same_name_memory_columns_keep_both_types():
    row, = producer._merge_named_memory_geometry([], {
        "spec.md": "| ROM | FIFO | Geometry |\n|---|---|---|\n| BANK | BANK | 64 x 8 bits |",
    })
    assert row["geometry_status"] == "SOURCE_CONFLICT"
    assert row["type"] is None and row["kind"] is None
    assert {claim["memory_type"] for claim in row["geometry_claims"]} == {"rom", "fifo"}


@pytest.mark.parametrize(("prose", "header", "expected_type"), [
    ("The string `SRAM named TILE.` is printed.", "ROM", "rom"),
    ("Use ROM named TILE or SRAM named TILE.", "ROM", "rom"),
    ("An SRAM named TILE is required.", "RAM", "sram"),
])
def test_review_r3_only_explicit_incompatible_memory_types_conflict(prose, header, expected_type):
    row, = producer._merge_named_memory_geometry([], {
        "spec.md": f"{prose}\n\n| {header} | Geometry |\n|---|---|\n| TILE | 64 x 8 bits |",
    })
    assert row["geometry_status"] == "RESOLVED"
    assert row["type"] == expected_type
    assert (row["depth"], row["width"]) == (64, 8)
